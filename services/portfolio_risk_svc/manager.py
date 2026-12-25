"""Portfolio Manager agent: synthesizes Analysts 1-3 into a typed PortfolioProposal."""

import json
from datetime import datetime
from decimal import Decimal

from forex_core.contracts.agents import (
    MarketRegimeReport,
    NewsMacroReport,
    PortfolioProposal,
    TrendHypothesis,
)
from forex_core.contracts.broker import AccountState, Position
from forex_core.contracts.enums import AgentName
from forex_core.llm import LLMGateway, LLMUsageRecord
from services.agent_analysts_svc.service import load_prompt


class PortfolioManagerAgent:
    """Agent 4: weighs analyst reports, exposure, and conflicts before deterministic risk checks."""

    def __init__(self, llm_gateway: LLMGateway) -> None:
        self._llm = llm_gateway
        self._system_prompt = load_prompt("portfolio_manager.md")

    async def synthesize(
        self,
        run_id: str,
        as_of: datetime,
        market_report: MarketRegimeReport,
        trend_hypothesis: TrendHypothesis,
        news_report: NewsMacroReport,
        account: AccountState,
        open_positions: list[Position],
        currency_exposure: dict[str, Decimal],
    ) -> tuple[PortfolioProposal, LLMUsageRecord]:
        payload = json.dumps(
            {
                "run_id": run_id,
                "as_of": as_of.isoformat(),
                "market_report": market_report.model_dump(mode="json"),
                "trend_hypothesis": trend_hypothesis.model_dump(mode="json"),
                "news_report": news_report.model_dump(mode="json"),
                "account": account.model_dump(mode="json"),
                "open_positions": [p.model_dump(mode="json") for p in open_positions],
                "signed_currency_exposure_pct": {k: str(v) for k, v in currency_exposure.items()},
            }
        )
        proposal, usage = await self._llm.generate_structured(
            AgentName.PORTFOLIO_MANAGER,
            self._system_prompt,
            payload,
            PortfolioProposal,
        )
        # Always enforce authoritative metadata from the orchestrator snapshot
        if proposal.run_id != run_id or proposal.degraded_news_context != news_report.degraded:
            proposal = proposal.model_copy(
                update={
                    "run_id": run_id,
                    "degraded_news_context": news_report.degraded,
                }
            )
        return proposal, usage
