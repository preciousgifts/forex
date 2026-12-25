"""Analyst suite executing Market, Trend, and Forex News Analysts in parallel."""

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import structlog
from pydantic import BaseModel, ConfigDict, Field

from forex_core.contracts.agents import (
    MarketRegimeReport,
    NewsMacroReport,
    TrendHypothesis,
)
from forex_core.contracts.enums import AgentName, BlackoutStatus, Timeframe
from forex_core.contracts.market import Candle, EconomicEvent, Quote
from forex_core.llm import LLMGateway, LLMUsageRecord
from forex_core.news.blackout import pair_currencies

SERVICE_NAME = "agent-analysts-svc"
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


def load_prompt(filename: str) -> str:
    return (PROMPTS_DIR / filename).read_text(encoding="utf-8")


class AnalystInput(BaseModel):
    """Pre-computed structured facts supplied to the 3 parallel analyst agents."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    pair: str
    timeframe: Timeframe
    as_of: datetime
    latest_candle: Candle
    mtf_indicators: dict[str, dict[str, Any]] = Field(default_factory=dict)
    quote: Quote
    blackout_status: BlackoutStatus = BlackoutStatus.CLEAR
    upcoming_events: list[EconomicEvent] = Field(default_factory=list)
    headlines: list[str] = Field(default_factory=list)
    intermarket_context: dict[str, Any] = Field(default_factory=dict)


class AnalystBundleResult(BaseModel):
    """Combined outputs and LLM usage records for one cycle's analyst stage."""

    model_config = ConfigDict(frozen=True)

    market_report: MarketRegimeReport
    trend_hypothesis: TrendHypothesis
    news_report: NewsMacroReport
    usage: list[LLMUsageRecord] = Field(default_factory=list)


class AnalystSuiteService:
    """Runs Market, Trend, and News Analysts with typed Pydantic outputs & degraded safety."""

    def __init__(self, llm_gateway: LLMGateway) -> None:
        self._llm = llm_gateway
        self._market_prompt = load_prompt("market_analyst.md")
        self._trend_prompt = load_prompt("trend_analyst.md")
        self._news_prompt = load_prompt("news_analyst.md")
        self._log = structlog.get_logger(SERVICE_NAME)

    async def run_market_analyst(
        self, ctx: AnalystInput
    ) -> tuple[MarketRegimeReport, LLMUsageRecord]:
        payload = json.dumps(
            {
                "run_id": ctx.run_id,
                "pair": ctx.pair,
                "timeframe": ctx.timeframe.value,
                "as_of": ctx.as_of.isoformat(),
                "quote": ctx.quote.model_dump(mode="json"),
                "latest_candle": ctx.latest_candle.model_dump(mode="json"),
                "intermarket_context": ctx.intermarket_context,
            }
        )
        return await self._llm.generate_structured(
            AgentName.MARKET_ANALYST, self._market_prompt, payload, MarketRegimeReport
        )

    async def run_trend_analyst(self, ctx: AnalystInput) -> tuple[TrendHypothesis, LLMUsageRecord]:
        payload = json.dumps(
            {
                "run_id": ctx.run_id,
                "pair": ctx.pair,
                "timeframe": ctx.timeframe.value,
                "as_of": ctx.as_of.isoformat(),
                "latest_candle": ctx.latest_candle.model_dump(mode="json"),
                "mtf_indicators": ctx.mtf_indicators,
            }
        )
        return await self._llm.generate_structured(
            AgentName.TREND_ANALYST, self._trend_prompt, payload, TrendHypothesis
        )

    async def run_news_analyst(self, ctx: AnalystInput) -> tuple[NewsMacroReport, LLMUsageRecord]:
        base, quote = pair_currencies(ctx.pair)
        payload = json.dumps(
            {
                "run_id": ctx.run_id,
                "pair": ctx.pair,
                "currencies": [base, quote],
                "as_of": ctx.as_of.isoformat(),
                "deterministic_blackout_status": ctx.blackout_status.value,
                "upcoming_events": [e.model_dump(mode="json") for e in ctx.upcoming_events],
                "headlines": ctx.headlines,
            }
        )
        report, usage = await self._llm.generate_structured(
            AgentName.NEWS_ANALYST, self._news_prompt, payload, NewsMacroReport
        )
        # Never allow an LLM to downgrade a deterministic blackout status
        if ctx.blackout_status == BlackoutStatus.BLACKOUT and (
            report.blackout_status != BlackoutStatus.BLACKOUT
        ):
            report = report.model_copy(update={"blackout_status": BlackoutStatus.BLACKOUT})
        return report, usage

    async def run_parallel(self, ctx: AnalystInput) -> AnalystBundleResult:
        """Execute all 3 analysts concurrently with safe degraded fallback for News Analyst."""
        results = await asyncio.gather(
            self.run_market_analyst(ctx),
            self.run_trend_analyst(ctx),
            self.run_news_analyst(ctx),
            return_exceptions=True,
        )
        market_res, trend_res, news_res = results

        if isinstance(market_res, BaseException):
            raise RuntimeError(f"Market Analyst failed: {market_res}") from market_res
        if isinstance(trend_res, BaseException):
            raise RuntimeError(f"Trend Analyst failed: {trend_res}") from trend_res

        market_report, market_usage = market_res
        trend_hypothesis, trend_usage = trend_res
        usage_records = [market_usage, trend_usage]

        if isinstance(news_res, BaseException):
            base, quote = pair_currencies(ctx.pair)
            self._log.warning("news_analyst_degraded_fallback", error=str(news_res))
            news_report = NewsMacroReport(
                as_of=ctx.as_of,
                affected_currencies=[base, quote],
                blackout_status=ctx.blackout_status,
                upcoming_events=ctx.upcoming_events,
                sentiment_score=0.0,
                narrative_summary="News Analyst unavailable; deterministic calendar rules active.",
                degraded=True,
            )
        else:
            news_report, news_usage = news_res
            usage_records.append(news_usage)

        return AnalystBundleResult(
            market_report=market_report,
            trend_hypothesis=trend_hypothesis,
            news_report=news_report,
            usage=usage_records,
        )
