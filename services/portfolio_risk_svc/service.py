"""Portfolio Risk Gate: enforces DeterministicRiskEngine and publishes risk decision events."""

from datetime import datetime
from decimal import Decimal
from uuid import uuid4

import structlog

from forex_core.contracts.agents import PortfolioProposal, RiskDecision
from forex_core.contracts.broker import AccountState, Position
from forex_core.contracts.enums import (
    AutonomyMode,
    EventStream,
    OrderSide,
    RiskDecisionStatus,
    TradeDirection,
)
from forex_core.contracts.events import EventEnvelope
from forex_core.contracts.market import PairsConfig, Quote
from forex_core.contracts.risk_config import RiskConfig
from forex_core.events.bus import EventPublisher
from forex_core.news.blackout import BlackoutState
from forex_core.risk import DeterministicRiskEngine, RiskEvaluationContext

SERVICE_NAME = "portfolio-risk-svc"


class PortfolioRiskGateService:
    """Sole authority allowed to emit `risk.order_approved` events to execution-svc."""

    def __init__(
        self,
        risk_config: RiskConfig,
        pairs_config: PairsConfig,
        publisher: EventPublisher,
        autonomy_mode: AutonomyMode = AutonomyMode.PAPER_AUTO,
    ) -> None:
        self._pair_specs = {p.symbol: p for p in pairs_config.pairs}
        self._engine = DeterministicRiskEngine(risk_config, self._pair_specs)
        self._publisher = publisher
        self._autonomy_mode = autonomy_mode
        self._halted = False
        self._log = structlog.get_logger(SERVICE_NAME)

    @property
    def risk_engine(self) -> DeterministicRiskEngine:
        return self._engine

    @property
    def halted(self) -> bool:
        return self._halted

    def set_halted(self, halted: bool) -> None:
        self._halted = halted

    async def process_proposal(
        self,
        proposal: PortfolioProposal,
        account: AccountState,
        open_positions: list[Position],
        quotes: dict[str, Quote],
        as_of: datetime,
        median_spreads: dict[str, Decimal] | None = None,
        blackout_states: dict[str, BlackoutState] | None = None,
    ) -> list[RiskDecision]:
        """Evaluate every intent in a PortfolioProposal and publish decision events."""
        cfg = self._engine.config
        if not self._halted and (
            account.daily_drawdown_pct <= cfg.daily_drawdown_halt_pct
            or account.weekly_drawdown_pct <= cfg.weekly_drawdown_halt_pct
        ):
            self._halted = True
            halt_reason = (
                "weekly_drawdown_halt"
                if account.weekly_drawdown_pct <= cfg.weekly_drawdown_halt_pct
                else "daily_drawdown_halt"
            )
            await self._publisher.publish(
                EventStream.DECISIONS,
                EventEnvelope(
                    event_type="risk.halt_triggered",
                    run_id=proposal.run_id,
                    account_id=account.account_id,
                    config_version=cfg.version,
                    source=SERVICE_NAME,
                    idempotency_key=f"halt:{account.account_id}:{halt_reason}:{as_of.isoformat()}",
                    payload={
                        "reason": halt_reason,
                        "daily_drawdown_pct": str(account.daily_drawdown_pct),
                        "weekly_drawdown_pct": str(account.weekly_drawdown_pct),
                    },
                ),
            )
            self._log.warning("risk_halt_triggered", reason=halt_reason)

        decisions: list[RiskDecision] = []
        running_positions = list(open_positions)

        for idx, intent in enumerate(proposal.intents):
            quote = quotes.get(intent.pair)
            if quote is None:
                continue
            proposal_id = f"prop_{uuid4().hex[:12]}"
            ctx = RiskEvaluationContext(
                account=account,
                open_positions=running_positions,
                quote=quote,
                median_spread_pips=(median_spreads or {}).get(intent.pair),
                blackout_state=(blackout_states or {}).get(intent.pair),
                as_of=as_of,
                halted=self._halted,
                degraded_news_context=proposal.degraded_news_context,
            )
            decision = self._engine.evaluate_intent(intent, proposal_id, proposal.run_id, ctx)
            decisions.append(decision)

            if decision.status in (RiskDecisionStatus.APPROVED, RiskDecisionStatus.RESIZED):
                side = OrderSide.BUY if intent.direction == TradeDirection.LONG else OrderSide.SELL
                decision_id = f"rdec_{uuid4().hex[:12]}"
                idem_key = f"ord:{proposal.run_id}:{intent.pair}:{idx}"
                payload = {
                    "risk_decision_id": decision_id,
                    "proposal_id": proposal_id,
                    "idempotency_key": idem_key,
                    "account_id": account.account_id,
                    "pair": intent.pair,
                    "side": side.value,
                    "order_type": intent.order_type.value,
                    "units": str(decision.approved_units),
                    "entry_price": str(intent.entry_price),
                    "stop_loss": str(intent.stop_loss),
                    "take_profit": str(intent.take_profit),
                    "computed_risk_pct": str(decision.computed_risk_pct),
                    "decision_status": decision.status.value,
                    "rule_checks": [rc.model_dump(mode="json") for rc in decision.rule_checks],
                }
                event_type = (
                    "approval.requested"
                    if self._autonomy_mode == AutonomyMode.LIVE_SEMI_AUTO
                    else "risk.order_approved"
                )
                await self._publisher.publish(
                    EventStream.DECISIONS,
                    EventEnvelope(
                        event_type=event_type,
                        run_id=proposal.run_id,
                        account_id=account.account_id,
                        config_version=cfg.version,
                        source=SERVICE_NAME,
                        idempotency_key=f"dec:{idem_key}",
                        payload=payload,
                    ),
                )
                running_positions.append(
                    Position(
                        position_id=f"pending:{decision_id}",
                        account_id=account.account_id,
                        pair=intent.pair,
                        side=side,
                        units=decision.approved_units,
                        entry_price=intent.entry_price,
                        stop_loss=intent.stop_loss,
                        take_profit=intent.take_profit,
                        opened_at=as_of,
                    )
                )
            else:
                await self._publisher.publish(
                    EventStream.DECISIONS,
                    EventEnvelope(
                        event_type="risk.order_rejected",
                        run_id=proposal.run_id,
                        account_id=account.account_id,
                        config_version=cfg.version,
                        source=SERVICE_NAME,
                        idempotency_key=f"rej:{proposal.run_id}:{intent.pair}:{idx}",
                        payload=decision.model_dump(mode="json"),
                    ),
                )
        return decisions
