"""Deterministic non-LLM Risk Engine enforcing configurable policies and hard ceilings."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from forex_core.contracts.agents import RiskDecision, RuleCheckResult, TradeIntent
from forex_core.contracts.broker import AccountState, Position
from forex_core.contracts.enums import (
    BlackoutStatus,
    DegradedNewsPolicy,
    RiskDecisionStatus,
    TradeDirection,
)
from forex_core.contracts.market import PairSpec, Quote
from forex_core.contracts.risk_config import RiskConfig
from forex_core.news.blackout import BlackoutState
from forex_core.risk.sizing import (
    calculate_position_units,
    compute_currency_risk_exposure,
    quote_to_account_rate,
)


class RiskEvaluationContext(BaseModel):
    """Snapshot of market, news, and account truth supplied to the Risk Engine."""

    model_config = ConfigDict(frozen=True)

    account: AccountState
    open_positions: list[Position] = Field(default_factory=list)
    quote: Quote
    median_spread_pips: Decimal | None = None
    blackout_state: BlackoutState | None = None
    as_of: datetime
    halted: bool = False
    degraded_news_context: bool = False
    fx_rates: dict[str, Decimal] = Field(default_factory=dict)


class DeterministicRiskEngine:
    """Hard guardrail gate between Portfolio Manager proposals and broker execution."""

    def __init__(
        self,
        config: RiskConfig,
        pair_specs: Mapping[str, PairSpec],
    ) -> None:
        self._config = config
        self._pair_specs = dict(pair_specs)

    @property
    def config(self) -> RiskConfig:
        return self._config

    def update_config(self, new_config: RiskConfig) -> None:
        self._config = new_config

    def _reject(
        self,
        proposal_id: str,
        run_id: str,
        pair: str,
        checks: list[RuleCheckResult],
        reason: str,
        decided_at: datetime,
    ) -> RiskDecision:
        return RiskDecision(
            proposal_id=proposal_id,
            run_id=run_id,
            pair=pair,
            status=RiskDecisionStatus.REJECTED,
            approved_units=Decimal("0"),
            computed_risk_pct=Decimal("0"),
            rule_checks=checks,
            rejection_reason=reason,
            decided_at=decided_at,
        )

    def _check_session_and_friday(self, as_of: datetime) -> tuple[bool, bool, str]:
        utc_dt = as_of.astimezone(UTC)
        weekday = utc_dt.weekday()  # Mon=0 .. Sun=6
        tod = utc_dt.time()
        in_window = (
            weekday < 5
            and self._config.entry_window_start_utc <= tod <= self._config.entry_window_end_utc
        )
        friday_ok = not (weekday == 4 and tod >= self._config.friday_no_new_entries_utc)
        return in_window, friday_ok, f"{utc_dt.strftime('%a %H:%M')} UTC"

    def _remaining_currency_budget(
        self,
        direction: TradeDirection,
        pair_spec: PairSpec,
        exposure: dict[str, Decimal],
    ) -> tuple[Decimal, str]:
        cap = self._config.max_net_currency_risk_pct
        base = pair_spec.base.upper()
        quote = pair_spec.quote.upper()
        sign = Decimal("1") if direction == TradeDirection.LONG else Decimal("-1")

        # For each affected currency, adding risk increases |current + sign * r|
        # only when pushing further in the same net direction.
        limits: list[tuple[Decimal, str]] = []
        for ccy, delta_sign in ((base, sign), (quote, -sign)):
            current = exposure.get(ccy, Decimal("0"))
            same_direction_used = current * delta_sign
            if same_direction_used < 0:
                # Trade hedges existing exposure -> effectively allows full cap + hedge relief
                remaining = cap + abs(same_direction_used)
            else:
                remaining = max(Decimal("0"), cap - same_direction_used)
            limits.append((remaining, f"{ccy} net={current:+.2f}%"))

        min_remaining, detail = min(limits, key=lambda item: item[0])
        return min_remaining, detail

    def evaluate_intent(
        self,
        intent: TradeIntent,
        proposal_id: str,
        run_id: str,
        ctx: RiskEvaluationContext,
    ) -> RiskDecision:
        """Validate, resize if safe, or reject a single TradeIntent deterministically."""
        checks: list[RuleCheckResult] = []
        cfg = self._config
        pair_spec = self._pair_specs.get(intent.pair)
        if pair_spec is None or not pair_spec.enabled:
            checks.append(
                RuleCheckResult(
                    rule="pair_supported",
                    passed=False,
                    actual=intent.pair,
                    limit="enabled universe",
                )
            )
            return self._reject(
                proposal_id, run_id, intent.pair, checks, "Pair not enabled", ctx.as_of
            )

        # 1. Halt / kill-switch check
        not_halted = not ctx.halted
        checks.append(
            RuleCheckResult(
                rule="system_not_halted",
                passed=not_halted,
                actual=str(ctx.halted),
                limit="False",
            )
        )
        if not not_halted:
            return self._reject(
                proposal_id, run_id, intent.pair, checks, "System is halted", ctx.as_of
            )

        # 2. Daily & weekly drawdown halts
        daily_ok = ctx.account.daily_drawdown_pct > cfg.daily_drawdown_halt_pct
        checks.append(
            RuleCheckResult(
                rule="daily_drawdown_limit",
                passed=daily_ok,
                actual=f"{ctx.account.daily_drawdown_pct:.2f}%",
                limit=f"> {cfg.daily_drawdown_halt_pct:.2f}%",
            )
        )
        weekly_ok = ctx.account.weekly_drawdown_pct > cfg.weekly_drawdown_halt_pct
        checks.append(
            RuleCheckResult(
                rule="weekly_drawdown_limit",
                passed=weekly_ok,
                actual=f"{ctx.account.weekly_drawdown_pct:.2f}%",
                limit=f"> {cfg.weekly_drawdown_halt_pct:.2f}%",
            )
        )
        if not daily_ok:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                "Daily drawdown limit breached",
                ctx.as_of,
            )
        if not weekly_ok:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                "Weekly drawdown limit breached",
                ctx.as_of,
            )

        # 3. Session window & Friday cutoff
        in_window, friday_ok, time_label = self._check_session_and_friday(ctx.as_of)
        checks.append(
            RuleCheckResult(
                rule="session_entry_window",
                passed=in_window,
                actual=time_label,
                limit=(
                    f"Mon-Fri {cfg.entry_window_start_utc.strftime('%H:%M')}-"
                    f"{cfg.entry_window_end_utc.strftime('%H:%M')} UTC"
                ),
            )
        )
        checks.append(
            RuleCheckResult(
                rule="friday_cutoff",
                passed=friday_ok,
                actual=time_label,
                limit=f"Fri < {cfg.friday_no_new_entries_utc.strftime('%H:%M')} UTC",
            )
        )
        if not in_window:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                "Outside active entry session window",
                ctx.as_of,
            )
        if not friday_ok:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                "Past Friday new-entry cutoff",
                ctx.as_of,
            )

        # 4. News blackout & degraded news policy
        blackout_status = (
            ctx.blackout_state.status if ctx.blackout_state is not None else BlackoutStatus.CLEAR
        )
        news_ok = blackout_status != BlackoutStatus.BLACKOUT
        if ctx.degraded_news_context and cfg.degraded_news_policy == DegradedNewsPolicy.SKIP_TRADE:
            news_ok = False
        checks.append(
            RuleCheckResult(
                rule="news_blackout",
                passed=news_ok,
                actual=f"{blackout_status.value} (degraded={ctx.degraded_news_context})",
                limit="!= blackout",
            )
        )
        if not news_ok:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                "Blocked by news blackout or degraded news context",
                ctx.as_of,
            )

        # 5. Spread filter
        spread = ctx.quote.spread_pips
        max_allowed_spread = pair_spec.max_spread_pips
        if ctx.median_spread_pips is not None and ctx.median_spread_pips > 0:
            dynamic_cap = ctx.median_spread_pips * cfg.max_spread_multiplier
            max_allowed_spread = min(max_allowed_spread, dynamic_cap)
        spread_ok = spread <= max_allowed_spread
        checks.append(
            RuleCheckResult(
                rule="spread_filter",
                passed=spread_ok,
                actual=f"{spread:.2f} pips",
                limit=f"<= {max_allowed_spread:.2f} pips",
            )
        )
        if not spread_ok:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                f"Spread {spread:.2f} pips exceeds limit {max_allowed_spread:.2f}",
                ctx.as_of,
            )

        # 6. Position counts
        total_open = len(ctx.open_positions)
        pair_open = sum(1 for p in ctx.open_positions if p.pair == intent.pair)
        max_pos_ok = total_open < cfg.max_open_positions
        pair_pos_ok = pair_open < cfg.max_positions_per_pair
        checks.append(
            RuleCheckResult(
                rule="max_open_positions",
                passed=max_pos_ok,
                actual=str(total_open),
                limit=f"< {cfg.max_open_positions}",
            )
        )
        checks.append(
            RuleCheckResult(
                rule="max_positions_per_pair",
                passed=pair_pos_ok,
                actual=str(pair_open),
                limit=f"< {cfg.max_positions_per_pair}",
            )
        )
        if not max_pos_ok:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                "Max open positions reached",
                ctx.as_of,
            )
        if not pair_pos_ok:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                f"Max positions for {intent.pair} reached",
                ctx.as_of,
            )

        # 7. SL/TP geometry & R:R ratio
        if intent.direction == TradeDirection.LONG:
            geom_ok = intent.stop_loss < intent.entry_price < intent.take_profit
        elif intent.direction == TradeDirection.SHORT:
            geom_ok = intent.take_profit < intent.entry_price < intent.stop_loss
        else:
            geom_ok = False
        checks.append(
            RuleCheckResult(
                rule="valid_sl_tp_geometry",
                passed=geom_ok,
                actual=(
                    f"dir={intent.direction.value} e={intent.entry_price} "
                    f"sl={intent.stop_loss} tp={intent.take_profit}"
                ),
                limit="strict directional SL < entry < TP",
            )
        )
        if not geom_ok:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                "Invalid SL/TP geometry for trade direction",
                ctx.as_of,
            )

        risk_dist = abs(intent.entry_price - intent.stop_loss)
        reward_dist = abs(intent.take_profit - intent.entry_price)
        rr_ratio = (reward_dist / risk_dist).quantize(Decimal("0.01"))
        rr_ok = rr_ratio >= cfg.min_risk_reward_ratio
        checks.append(
            RuleCheckResult(
                rule="min_risk_reward_ratio",
                passed=rr_ok,
                actual=f"{rr_ratio}R",
                limit=f">= {cfg.min_risk_reward_ratio}R",
            )
        )
        if not rr_ok:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                f"R:R {rr_ratio} below minimum {cfg.min_risk_reward_ratio}",
                ctx.as_of,
            )

        # 8. Risk budget clamping & currency correlation exposure cap
        resized = False
        effective_risk_pct = min(intent.target_risk_pct, cfg.risk_per_trade_pct)
        if effective_risk_pct < intent.target_risk_pct:
            resized = True

        exposure = compute_currency_risk_exposure(
            ctx.open_positions,
            self._pair_specs,
            ctx.account.equity,
            fx_rates=ctx.fx_rates,
            fallback_risk_pct=cfg.risk_per_trade_pct,
        )
        remaining_ccy_risk, ccy_detail = self._remaining_currency_budget(
            intent.direction, pair_spec, exposure
        )
        corr_ok = remaining_ccy_risk > 0
        checks.append(
            RuleCheckResult(
                rule="currency_correlation_cap",
                passed=corr_ok,
                actual=f"remaining={remaining_ccy_risk:.2f}% ({ccy_detail})",
                limit=f"<= {cfg.max_net_currency_risk_pct:.2f}% net per currency",
            )
        )
        if not corr_ok:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                f"Net currency exposure cap reached ({ccy_detail})",
                ctx.as_of,
            )
        if remaining_ccy_risk < effective_risk_pct:
            effective_risk_pct = remaining_ccy_risk
            resized = True

        # 9. Exact Decimal position sizing
        rate = quote_to_account_rate(
            pair_spec,
            intent.entry_price,
            account_currency=ctx.account.base_currency,
            fx_rates=ctx.fx_rates,
        )
        units, actual_risk_pct = calculate_position_units(
            equity=ctx.account.equity,
            target_risk_pct=effective_risk_pct,
            entry_price=intent.entry_price,
            stop_loss=intent.stop_loss,
            pair_spec=pair_spec,
            quote_to_acct_rate=rate,
            free_margin=ctx.account.free_margin,
            max_leverage=cfg.max_leverage,
        )
        sizing_ok = units >= pair_spec.lot_step
        checks.append(
            RuleCheckResult(
                rule="position_sizing",
                passed=sizing_ok,
                actual=f"{units} units ({actual_risk_pct:.4f}%)",
                limit=f">= {pair_spec.lot_step} units",
            )
        )
        if not sizing_ok:
            return self._reject(
                proposal_id,
                run_id,
                intent.pair,
                checks,
                "Computed size below broker minimum lot step",
                ctx.as_of,
            )

        status = RiskDecisionStatus.RESIZED if resized else RiskDecisionStatus.APPROVED
        return RiskDecision(
            proposal_id=proposal_id,
            run_id=run_id,
            pair=intent.pair,
            status=status,
            approved_units=units,
            computed_risk_pct=actual_risk_pct,
            rule_checks=checks,
            decided_at=ctx.as_of,
        )

    def evaluate_portfolio(
        self,
        intents: Sequence[TradeIntent],
        proposal_id: str,
        run_id: str,
        ctx: RiskEvaluationContext,
    ) -> list[RiskDecision]:
        """Evaluate multiple intents sequentially while accounting for newly approved risk."""
        decisions: list[RiskDecision] = []
        running_positions = list(ctx.open_positions)

        for intent in intents:
            step_ctx = ctx.model_copy(update={"open_positions": running_positions})
            decision = self.evaluate_intent(intent, proposal_id, run_id, step_ctx)
            decisions.append(decision)
            if decision.status in (RiskDecisionStatus.APPROVED, RiskDecisionStatus.RESIZED):
                from forex_core.contracts.enums import OrderSide

                side = OrderSide.BUY if intent.direction == TradeDirection.LONG else OrderSide.SELL
                running_positions.append(
                    Position(
                        position_id=f"pending:{intent.pair}:{len(running_positions)}",
                        account_id=ctx.account.account_id,
                        pair=intent.pair,
                        side=side,
                        units=decision.approved_units,
                        entry_price=intent.entry_price,
                        stop_loss=intent.stop_loss,
                        take_profit=intent.take_profit,
                        opened_at=ctx.as_of,
                    )
                )
        return decisions
