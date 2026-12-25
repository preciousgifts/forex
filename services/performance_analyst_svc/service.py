"""Performance Analyst service: daily/weekly reviews & safe human-gated proposals."""

import json
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

import structlog
from pydantic import ValidationError

from forex_core.brokers.paper import ClosedTradeRecord
from forex_core.contracts.agents import ImprovementProposal, PerformanceReview, RiskDecision
from forex_core.contracts.enums import AgentName, EventStream, ProposalStatus
from forex_core.contracts.events import EventEnvelope
from forex_core.contracts.risk_config import RiskConfig
from forex_core.events.bus import EventPublisher
from forex_core.llm import LLMGateway, LLMUsageRecord
from services.agent_analysts_svc.service import load_prompt
from services.performance_analyst_svc.metrics import (
    compute_attribution,
    compute_conviction_calibration,
    compute_missed_opportunity_audit,
    compute_performance_metrics,
)

SERVICE_NAME = "performance-analyst-svc"


class PerformanceAnalystService:
    """Agent 5: evaluates trading periods and produces human-approved improvement proposals."""

    def __init__(
        self,
        llm_gateway: LLMGateway,
        publisher: EventPublisher,
        active_risk_config: RiskConfig,
    ) -> None:
        self._llm = llm_gateway
        self._publisher = publisher
        self._active_risk_config = active_risk_config
        self._system_prompt = load_prompt("performance_analyst.md")
        self._log = structlog.get_logger(SERVICE_NAME)

    def _validate_proposal_safety(self, proposal: ImprovementProposal) -> tuple[bool, str]:
        """Reject any risk_config patch violating immutable RiskHardCeilings."""
        if proposal.target_scope != "risk_config":
            return True, ""
        merged = self._active_risk_config.model_dump(mode="python")
        merged.update(proposal.diff_patch)
        try:
            RiskConfig.model_validate(merged)
        except ValidationError as exc:
            return False, f"Proposed risk_config violates hard safety ceiling: {exc}"
        return True, ""

    async def generate_review(
        self,
        period_type: str,
        period_start: datetime,
        period_end: datetime,
        trades: Sequence[ClosedTradeRecord],
        rejected_decisions: Sequence[RiskDecision] = (),
        conviction_samples: Sequence[tuple[float, Decimal]] = (),
        starting_equity: Decimal = Decimal("10000"),
    ) -> tuple[PerformanceReview, LLMUsageRecord, list[ImprovementProposal]]:
        """Run deterministic analytics + LLM synthesis; enforce pending_review & hard ceilings."""
        metrics = compute_performance_metrics(trades, starting_equity=starting_equity)
        attribution = compute_attribution(trades)
        calibration = compute_conviction_calibration(conviction_samples)
        missed = compute_missed_opportunity_audit(rejected_decisions)

        payload = json.dumps(
            {
                "period_type": period_type,
                "period_start": period_start.isoformat(),
                "period_end": period_end.isoformat(),
                "metrics": metrics,
                "attribution": attribution,
                "calibration": calibration,
                "missed_opportunity_audit": missed,
                "active_risk_config": self._active_risk_config.model_dump(mode="json"),
            }
        )
        review, usage = await self._llm.generate_structured(
            AgentName.PERFORMANCE_ANALYST,
            self._system_prompt,
            payload,
            PerformanceReview,
        )

        # Force deterministic metrics and safe PENDING_REVIEW status on every proposal
        safe_proposals: list[ImprovementProposal] = []
        for prop in review.proposals:
            ok, reason = self._validate_proposal_safety(prop)
            if not ok:
                self._log.warning(
                    "dropped_unsafe_improvement_proposal",
                    proposal_id=prop.proposal_id,
                    reason=reason,
                )
                continue
            safe_proposals.append(prop.model_copy(update={"status": ProposalStatus.PENDING_REVIEW}))

        normalized = review.model_copy(
            update={
                "period_type": period_type,
                "period_start": period_start,
                "period_end": period_end,
                "metrics": metrics,
                "attribution": attribution,
                "calibration": calibration,
                "missed_opportunity_audit": missed,
                "proposals": safe_proposals,
            }
        )

        event_type = (
            "performance.daily_digest" if period_type == "daily" else "performance.weekly_review"
        )
        await self._publisher.publish(
            EventStream.PERFORMANCE,
            EventEnvelope(
                event_type=event_type,
                config_version=self._active_risk_config.version,
                source=SERVICE_NAME,
                idempotency_key=f"review:{period_type}:{period_end.isoformat()}",
                payload=normalized.model_dump(mode="json"),
            ),
        )
        for prop in safe_proposals:
            await self._publisher.publish(
                EventStream.PERFORMANCE,
                EventEnvelope(
                    event_type="performance.proposal_created",
                    config_version=self._active_risk_config.version,
                    source=SERVICE_NAME,
                    idempotency_key=f"improp:{prop.proposal_id}",
                    payload=prop.model_dump(mode="json"),
                ),
            )
        return normalized, usage, safe_proposals
