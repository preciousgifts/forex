"""Cycle Orchestrator: pre-LLM gating, parallel analysts, PM synthesis, & risk gate handoff."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict, Field

from forex_core.contracts.agents import (
    MarketRegimeReport,
    NewsMacroReport,
    PortfolioProposal,
    RiskDecision,
    TrendHypothesis,
)
from forex_core.contracts.broker import AccountState, Position
from forex_core.contracts.enums import BlackoutStatus, CycleStatus, EventStream, Timeframe
from forex_core.contracts.events import EventEnvelope
from forex_core.contracts.market import Candle, EconomicEvent, PairSpec, Quote
from forex_core.contracts.risk_config import RiskConfig
from forex_core.events.bus import EventPublisher
from forex_core.llm import LLMUsageRecord
from forex_core.news.blackout import BlackoutState
from forex_core.risk import compute_currency_risk_exposure
from services.agent_analysts_svc.service import AnalystInput, AnalystSuiteService
from services.portfolio_risk_svc.manager import PortfolioManagerAgent
from services.portfolio_risk_svc.service import PortfolioRiskGateService

SERVICE_NAME = "cycle-orchestrator-svc"


class CycleSnapshot(BaseModel):
    """Immutable snapshot anchoring one complete auditable decision cycle."""

    model_config = ConfigDict(frozen=True)

    pair: str
    timeframe: Timeframe
    as_of: datetime
    latest_candle: Candle
    mtf_indicators: dict[str, dict[str, Any]] = Field(default_factory=dict)
    quote: Quote
    median_spread_pips: Decimal | None = None
    blackout_state: BlackoutState | None = None
    upcoming_events: list[EconomicEvent] = Field(default_factory=list)
    headlines: list[str] = Field(default_factory=list)
    intermarket_context: dict[str, Any] = Field(default_factory=dict)
    account: AccountState
    open_positions: list[Position] = Field(default_factory=list)


class CycleRecord(BaseModel):
    """Full auditable lineage for a single orchestrated trading cycle."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    pair: str
    timeframe: Timeframe
    status: CycleStatus
    skip_reason: str | None = None
    market_report: MarketRegimeReport | None = None
    trend_hypothesis: TrendHypothesis | None = None
    news_report: NewsMacroReport | None = None
    proposal: PortfolioProposal | None = None
    risk_decisions: list[RiskDecision] = Field(default_factory=list)
    llm_usage: list[LLMUsageRecord] = Field(default_factory=list)
    total_cost_usd: Decimal = Decimal("0")


class CycleOrchestratorService:
    """Coordinates one typed, replayable DAG cycle across all trading agents & Risk Gate."""

    def __init__(
        self,
        analysts: AnalystSuiteService,
        portfolio_manager: PortfolioManagerAgent,
        risk_gate: PortfolioRiskGateService,
        publisher: EventPublisher,
        risk_config: RiskConfig,
        pair_specs: dict[str, PairSpec],
    ) -> None:
        self._analysts = analysts
        self._pm = portfolio_manager
        self._risk_gate = risk_gate
        self._publisher = publisher
        self._risk_config = risk_config
        self._pair_specs = pair_specs
        self._log = structlog.get_logger(SERVICE_NAME)

    def _pre_llm_skip_reason(self, snapshot: CycleSnapshot) -> str | None:
        if self._risk_gate.halted:
            return "system_halted"
        utc_dt = snapshot.as_of.astimezone(UTC)
        tod = utc_dt.time()
        if utc_dt.weekday() >= 5:
            return "weekend_closed"
        if not (
            self._risk_config.entry_window_start_utc
            <= tod
            <= self._risk_config.entry_window_end_utc
        ):
            return "outside_entry_session"
        if utc_dt.weekday() == 4 and tod >= self._risk_config.friday_no_new_entries_utc:
            return "friday_cutoff"
        if (
            snapshot.blackout_state is not None
            and snapshot.blackout_state.status == BlackoutStatus.BLACKOUT
        ):
            return "news_blackout"
        return None

    async def run_cycle(self, snapshot: CycleSnapshot) -> CycleRecord:
        slug = snapshot.pair.replace("/", "")
        ts_str = snapshot.as_of.astimezone(UTC).strftime("%Y%m%d_%H%M")
        run_id = f"cyc_{ts_str}_{slug}_{snapshot.timeframe.value}"

        skip_reason = self._pre_llm_skip_reason(snapshot)
        if skip_reason is not None:
            await self._publisher.publish(
                EventStream.CYCLES,
                EventEnvelope(
                    event_type="cycle.completed",
                    run_id=run_id,
                    account_id=snapshot.account.account_id,
                    config_version=self._risk_config.version,
                    source=SERVICE_NAME,
                    idempotency_key=f"cycle:skip:{run_id}",
                    payload={"status": CycleStatus.SKIPPED.value, "reason": skip_reason},
                ),
            )
            return CycleRecord(
                run_id=run_id,
                pair=snapshot.pair,
                timeframe=snapshot.timeframe,
                status=CycleStatus.SKIPPED,
                skip_reason=skip_reason,
            )

        await self._publisher.publish(
            EventStream.CYCLES,
            EventEnvelope(
                event_type="cycle.started",
                run_id=run_id,
                account_id=snapshot.account.account_id,
                config_version=self._risk_config.version,
                source=SERVICE_NAME,
                idempotency_key=f"cycle:start:{run_id}",
                payload={"pair": snapshot.pair, "timeframe": snapshot.timeframe.value},
            ),
        )

        blackout_status = (
            snapshot.blackout_state.status
            if snapshot.blackout_state is not None
            else BlackoutStatus.CLEAR
        )
        analyst_input = AnalystInput(
            run_id=run_id,
            pair=snapshot.pair,
            timeframe=snapshot.timeframe,
            as_of=snapshot.as_of,
            latest_candle=snapshot.latest_candle,
            mtf_indicators=snapshot.mtf_indicators,
            quote=snapshot.quote,
            blackout_status=blackout_status,
            upcoming_events=snapshot.upcoming_events,
            headlines=snapshot.headlines,
            intermarket_context=snapshot.intermarket_context,
        )

        try:
            bundle = await self._analysts.run_parallel(analyst_input)
        except Exception as exc:
            await self._publisher.publish(
                EventStream.CYCLES,
                EventEnvelope(
                    event_type="cycle.analyst_failed",
                    run_id=run_id,
                    account_id=snapshot.account.account_id,
                    config_version=self._risk_config.version,
                    source=SERVICE_NAME,
                    idempotency_key=f"cycle:fail:{run_id}",
                    payload={"error": str(exc)},
                ),
            )
            self._log.error("cycle_aborted_analyst_failure", run_id=run_id, error=str(exc))
            return CycleRecord(
                run_id=run_id,
                pair=snapshot.pair,
                timeframe=snapshot.timeframe,
                status=CycleStatus.FAILED,
                skip_reason=str(exc),
            )

        await self._publisher.publish(
            EventStream.CYCLES,
            EventEnvelope(
                event_type="cycle.ready_for_pm",
                run_id=run_id,
                account_id=snapshot.account.account_id,
                config_version=self._risk_config.version,
                source=SERVICE_NAME,
                idempotency_key=f"cycle:pm:{run_id}",
                payload={"pair": snapshot.pair, "degraded_news": bundle.news_report.degraded},
            ),
        )

        exposure = compute_currency_risk_exposure(
            snapshot.open_positions,
            self._pair_specs,
            snapshot.account.equity,
            fallback_risk_pct=self._risk_config.risk_per_trade_pct,
        )
        proposal, pm_usage = await self._pm.synthesize(
            run_id=run_id,
            as_of=snapshot.as_of,
            market_report=bundle.market_report,
            trend_hypothesis=bundle.trend_hypothesis,
            news_report=bundle.news_report,
            account=snapshot.account,
            open_positions=snapshot.open_positions,
            currency_exposure=exposure,
        )

        median_spreads = (
            {snapshot.pair: snapshot.median_spread_pips}
            if snapshot.median_spread_pips is not None
            else None
        )
        blackouts = (
            {snapshot.pair: snapshot.blackout_state}
            if snapshot.blackout_state is not None
            else None
        )
        decisions = await self._risk_gate.process_proposal(
            proposal=proposal,
            account=snapshot.account,
            open_positions=snapshot.open_positions,
            quotes={snapshot.pair: snapshot.quote},
            as_of=snapshot.as_of,
            median_spreads=median_spreads,
            blackout_states=blackouts,
        )

        all_usage = [*bundle.usage, pm_usage]
        total_cost = sum((u.cost_usd for u in all_usage), Decimal("0"))

        await self._publisher.publish(
            EventStream.CYCLES,
            EventEnvelope(
                event_type="cycle.completed",
                run_id=run_id,
                account_id=snapshot.account.account_id,
                config_version=self._risk_config.version,
                source=SERVICE_NAME,
                idempotency_key=f"cycle:done:{run_id}",
                payload={
                    "status": CycleStatus.COMPLETED.value,
                    "action": proposal.action.value,
                    "decisions": [d.status.value for d in decisions],
                    "total_cost_usd": str(total_cost),
                },
            ),
        )
        return CycleRecord(
            run_id=run_id,
            pair=snapshot.pair,
            timeframe=snapshot.timeframe,
            status=CycleStatus.COMPLETED,
            market_report=bundle.market_report,
            trend_hypothesis=bundle.trend_hypothesis,
            news_report=bundle.news_report,
            proposal=proposal,
            risk_decisions=decisions,
            llm_usage=all_usage,
            total_cost_usd=total_cost,
        )
