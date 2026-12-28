"""Deterministic historical replay engine & baseline benchmark strategy."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field
from services.performance_analyst_svc.metrics import (
    compute_attribution,
    compute_performance_metrics,
)

from forex_core.brokers.paper import ClosedTradeRecord, PaperSimulatorAdapter
from forex_core.contracts.agents import TradeIntent
from forex_core.contracts.broker import AccountState, OrderRequest, Position
from forex_core.contracts.enums import (
    OrderSide,
    OrderState,
    RiskDecisionStatus,
    TradeDirection,
)
from forex_core.contracts.market import Candle, EconomicEvent, PairSpec, Quote
from forex_core.contracts.risk_config import RiskConfig
from forex_core.indicators import atr, ema
from forex_core.news.blackout import BlackoutState, evaluate_blackout_status, pair_currencies
from forex_core.risk import DeterministicRiskEngine, RiskEvaluationContext


class SignalStrategy(Protocol):
    """Strategy interface evaluated bar-by-bar during historical replay."""

    async def evaluate_bar(
        self,
        pair: str,
        history: Sequence[Candle],
        quote: Quote,
        account: AccountState,
        open_positions: Sequence[Position],
        blackout: BlackoutState | None,
    ) -> TradeIntent | None: ...


class EmaTrendBaselineStrategy:
    """Deterministic EMA(20/50) crossover + ATR(14) stop/target benchmark strategy."""

    def __init__(
        self,
        fast_period: int = 20,
        slow_period: int = 50,
        atr_sl_mult: Decimal = Decimal("1.5"),
        rr_mult: Decimal = Decimal("2.0"),
        risk_pct: Decimal = Decimal("0.5"),
    ) -> None:
        self._fast = fast_period
        self._slow = slow_period
        self._atr_sl_mult = atr_sl_mult
        self._rr_mult = rr_mult
        self._risk_pct = risk_pct

    async def evaluate_bar(
        self,
        pair: str,
        history: Sequence[Candle],
        quote: Quote,
        account: AccountState,
        open_positions: Sequence[Position],
        blackout: BlackoutState | None,
    ) -> TradeIntent | None:
        if len(history) < self._slow + 2:
            return None
        if any(p.pair == pair for p in open_positions):
            return None

        closes = [c.close for c in history]
        fast_series = ema(closes, self._fast)
        slow_series = ema(closes, self._slow)
        atr_series = atr(history, 14)

        f_prev, f_curr = fast_series[-2], fast_series[-1]
        s_prev, s_curr = slow_series[-2], slow_series[-1]
        atr_val = atr_series[-1]
        if (
            f_prev is None
            or f_curr is None
            or s_prev is None
            or s_curr is None
            or atr_val is None
            or atr_val <= 0
        ):
            return None

        sl_dist = Decimal(str(round(atr_val, 6))) * self._atr_sl_mult
        tp_dist = sl_dist * self._rr_mult

        if f_prev <= s_prev and f_curr > s_curr:
            entry = quote.ask
            return TradeIntent(
                pair=pair,
                direction=TradeDirection.LONG,
                entry_price=entry,
                stop_loss=entry - sl_dist,
                take_profit=entry + tp_dist,
                target_risk_pct=self._risk_pct,
                rationale="Baseline EMA20/50 bullish crossover",
                confidence=0.65,
            )

        if f_prev >= s_prev and f_curr < s_curr:
            entry = quote.bid
            return TradeIntent(
                pair=pair,
                direction=TradeDirection.SHORT,
                entry_price=entry,
                stop_loss=entry + sl_dist,
                take_profit=entry - tp_dist,
                target_risk_pct=self._risk_pct,
                rationale="Baseline EMA20/50 bearish crossover",
                confidence=0.65,
            )

        return None


class ReplayReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    strategy_name: str
    risk_config_version: str
    bars_processed: int
    signals_generated: int
    orders_filled: int
    rejected_signals: int
    metrics: dict[str, Any]
    attribution: dict[str, Any]
    equity_curve: list[dict[str, str]] = Field(default_factory=list)
    closed_trades: list[ClosedTradeRecord] = Field(default_factory=list)


class HistoricalReplayEngine:
    """Replays chronological candles through RiskEngine + PaperSimulatorAdapter."""

    def __init__(
        self,
        pair_specs: Mapping[str, PairSpec],
        risk_config: RiskConfig,
        initial_balance: Decimal = Decimal("10000"),
    ) -> None:
        self._pair_specs = dict(pair_specs)
        self._risk_config = risk_config
        self._initial_balance = initial_balance

    async def run(
        self,
        candles_by_pair: Mapping[str, Sequence[Candle]],
        strategy: SignalStrategy,
        strategy_name: str,
        events: Sequence[EconomicEvent] = (),
        warmup_bars: int = 55,
    ) -> ReplayReport:
        sim = PaperSimulatorAdapter(
            account_id="replay_sim",
            pair_specs=self._pair_specs,
            initial_balance=self._initial_balance,
        )
        await sim.connect()
        engine = DeterministicRiskEngine(self._risk_config, self._pair_specs)

        # Build chronological timeline across all pairs
        timeline: list[tuple[datetime, str, int]] = []
        ordered_by_pair: dict[str, list[Candle]] = {}
        for pair, bars in candles_by_pair.items():
            ordered = sorted(bars, key=lambda c: c.ts)
            ordered_by_pair[pair] = ordered
            for idx, bar in enumerate(ordered):
                timeline.append((bar.ts, pair, idx))
        timeline.sort(key=lambda item: (item[0], item[1]))

        signals_generated = 0
        orders_filled = 0
        rejected_signals = 0
        equity_curve: list[dict[str, str]] = []
        last_day: str | None = None
        last_week: str | None = None

        for ts, pair, idx in timeline:
            day_key = ts.strftime("%Y-%m-%d")
            week_key = ts.strftime("%Y-%W")
            if last_day is not None and day_key != last_day:
                sim.reset_daily()
            if last_week is not None and week_key != last_week:
                sim.reset_weekly()
            last_day = day_key
            last_week = week_key

            bar = ordered_by_pair[pair][idx]
            sim.on_candle(bar)
            if idx < warmup_bars:
                continue

            quote = await sim.get_quote(pair)
            account = await sim.get_account()
            open_positions = await sim.get_positions()
            base, q_ccy = pair_currencies(pair)
            blackout = evaluate_blackout_status(
                events=events,
                currencies=(base, q_ccy),
                as_of=ts,
                before_min=self._risk_config.news_blackout_before_min,
                after_min=self._risk_config.news_blackout_after_min,
            )

            history = ordered_by_pair[pair][: idx + 1]
            intent = await strategy.evaluate_bar(
                pair=pair,
                history=history,
                quote=quote,
                account=account,
                open_positions=open_positions,
                blackout=blackout,
            )
            if intent is not None:
                signals_generated += 1
                ctx = RiskEvaluationContext(
                    account=account,
                    open_positions=open_positions,
                    quote=quote,
                    blackout_state=blackout,
                    as_of=ts,
                )
                run_id = f"replay_{pair.replace('/', '')}_{idx}"
                decision = engine.evaluate_intent(intent, f"prop_{idx}", run_id, ctx)
                if decision.status in (RiskDecisionStatus.APPROVED, RiskDecisionStatus.RESIZED):
                    side = (
                        OrderSide.BUY if intent.direction == TradeDirection.LONG else OrderSide.SELL
                    )
                    res = await sim.place_order(
                        OrderRequest(
                            idempotency_key=f"replay:{run_id}",
                            account_id="replay_sim",
                            risk_decision_id=f"rdec_{idx}",
                            pair=pair,
                            side=side,
                            order_type=intent.order_type,
                            units=decision.approved_units,
                            entry_price=intent.entry_price,
                            stop_loss=intent.stop_loss,
                            take_profit=intent.take_profit,
                        )
                    )
                    if res.state == OrderState.FILLED:
                        orders_filled += 1
                else:
                    rejected_signals += 1

            snap = await sim.get_account()
            equity_curve.append({"ts": ts.isoformat(), "equity": str(snap.equity)})

        # Close remaining open positions at final bar for complete period accounting
        await sim.close_all_positions("replay_end")
        closed = sim.closed_trades
        return ReplayReport(
            strategy_name=strategy_name,
            risk_config_version=self._risk_config.version,
            bars_processed=len(timeline),
            signals_generated=signals_generated,
            orders_filled=orders_filled,
            rejected_signals=rejected_signals,
            metrics=compute_performance_metrics(closed, starting_equity=self._initial_balance),
            attribution=compute_attribution(closed),
            equity_curve=equity_curve,
            closed_trades=closed,
        )


def compare_vs_baseline(candidate: ReplayReport, baseline: ReplayReport) -> dict[str, Any]:
    """Compare a candidate strategy/config replay against a baseline benchmark."""
    c_m = candidate.metrics
    b_m = baseline.metrics
    return {
        "candidate": candidate.strategy_name,
        "baseline": baseline.strategy_name,
        "pnl_delta": round(float(c_m["total_pnl"]) - float(b_m["total_pnl"]), 2),
        "expectancy_r_delta": round(float(c_m["expectancy_r"]) - float(b_m["expectancy_r"]), 3),
        "profit_factor_delta": round(float(c_m["profit_factor"]) - float(b_m["profit_factor"]), 3),
        "max_drawdown_delta_pct": round(
            float(c_m["max_drawdown_pct"]) - float(b_m["max_drawdown_pct"]), 2
        ),
        "candidate_trades": c_m["total_trades"],
        "baseline_trades": b_m["total_trades"],
    }
