"""Phase 3 tests: LLM gateway routing/repair/fallback, all 5 agents, orchestrator, & PA metrics."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from services.agent_analysts_svc.service import AnalystInput, AnalystSuiteService
from services.cycle_orchestrator_svc.service import CycleOrchestratorService, CycleSnapshot
from services.execution_svc.service import ExecutionService
from services.performance_analyst_svc.metrics import (
    compute_attribution,
    compute_conviction_calibration,
    compute_missed_opportunity_audit,
    compute_performance_metrics,
)
from services.performance_analyst_svc.service import PerformanceAnalystService
from services.portfolio_risk_svc.manager import PortfolioManagerAgent
from services.portfolio_risk_svc.service import PortfolioRiskGateService

from forex_core.brokers import ClosedTradeRecord, PaperSimulatorAdapter
from forex_core.config_loader import (
    ModelSpec,
    load_llm_routing_config,
    load_pairs_config,
    load_risk_config,
)
from forex_core.contracts import (
    Candle,
    EventEnvelope,
    Quote,
    RiskDecision,
    RuleCheckResult,
)
from forex_core.contracts.enums import (
    AgentName,
    AutonomyMode,
    BlackoutStatus,
    CycleStatus,
    EventStream,
    LLMProvider,
    OrderSide,
    OrderState,
    ProposalStatus,
    RiskDecisionStatus,
    Timeframe,
)
from forex_core.llm import (
    LLMBudgetExceededError,
    LLMCompletionResult,
    LLMUsageRecord,
    MultiProviderLLMGateway,
)
from forex_core.news import BlackoutState

CONFIG_DIR = Path(__file__).resolve().parents[2] / "configs"
ACTIVE_TIME = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)  # Tuesday 12:00 UTC


class FakeEventBus:
    def __init__(self) -> None:
        self.published: list[tuple[EventStream, EventEnvelope[Any]]] = []

    async def publish(self, stream: EventStream, envelope: EventEnvelope[Any]) -> str:
        self.published.append((stream, envelope))
        return f"{len(self.published)}-0"


class ScriptedProviderClient:
    """Deterministic fake ProviderClient returning queued responses or raising errors."""

    def __init__(self, responses: list[str | Exception], cost: Decimal = Decimal("0.01")) -> None:
        self._responses = list(responses)
        self._cost = cost
        self.calls = 0

    async def complete_json(
        self,
        spec: ModelSpec,
        system_prompt: str,
        user_payload: str,
        json_schema: dict[str, Any],
    ) -> LLMCompletionResult:
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return LLMCompletionResult(
            parsed_json=item,
            usage=LLMUsageRecord(
                provider=spec.provider,
                model=spec.model,
                input_tokens=500,
                output_tokens=200,
                cost_usd=self._cost,
                latency_ms=120,
            ),
        )


def _market_json() -> str:
    return json.dumps(
        {
            "pair": "EUR/USD",
            "timeframe": "H4",
            "as_of": ACTIVE_TIME.isoformat(),
            "regime": "trending_up",
            "volatility_state": "normal",
            "spread_quality": "tight",
            "support_levels": ["1.0760"],
            "resistance_levels": ["1.0920"],
            "intermarket_bias": "DXY soft",
            "tradeability_score": 84,
            "summary": "Clean bullish H4 trend.",
            "evidence_refs": ["ema_20", "adx_14"],
        }
    )


def _trend_json() -> str:
    return json.dumps(
        {
            "pair": "EUR/USD",
            "as_of": ACTIVE_TIME.isoformat(),
            "direction": "long",
            "mtf_alignment": {"d1": "long", "h4": "long", "h1": "long"},
            "setup_type": "pullback",
            "entry_zone": {"low": "1.0790", "high": "1.0810"},
            "invalidation_sl": "1.0750",
            "tp1": "1.0900",
            "tp2": "1.0950",
            "expected_rr": "2.0",
            "conviction": 0.82,
            "expires_at": (ACTIVE_TIME + timedelta(hours=4)).isoformat(),
            "summary": "Bullish pullback aligned across D1/H4/H1.",
            "evidence_refs": ["ema_50"],
        }
    )


def _news_json(blackout: str = "clear") -> str:
    return json.dumps(
        {
            "as_of": ACTIVE_TIME.isoformat(),
            "affected_currencies": ["EUR", "USD"],
            "blackout_status": blackout,
            "upcoming_events": [],
            "central_bank_bias": {"EUR": "neutral", "USD": "dovish"},
            "sentiment_score": 0.4,
            "narrative_summary": "Macro tailwind favors EUR/USD.",
            "evidence_refs": ["calendar"],
        }
    )


def _pm_json(run_id: str = "cyc_placeholder") -> str:
    return json.dumps(
        {
            "run_id": run_id,
            "as_of": ACTIVE_TIME.isoformat(),
            "action": "open",
            "intents": [
                {
                    "pair": "EUR/USD",
                    "direction": "long",
                    "order_type": "market",
                    "entry_price": "1.0800",
                    "stop_loss": "1.0750",
                    "take_profit": "1.0900",
                    "target_risk_pct": "0.5",
                    "priority": 1,
                    "rationale": "All three analysts align bullish.",
                    "dissent_notes": [],
                    "confidence": 0.8,
                }
            ],
            "correlation_notes": "USD net exposure is flat.",
        }
    )


def _sample_candle_and_quote() -> tuple[Candle, Quote]:
    candle = Candle(
        pair="EUR/USD",
        timeframe=Timeframe.H4,
        ts=ACTIVE_TIME,
        open=Decimal("1.0785"),
        high=Decimal("1.0815"),
        low=Decimal("1.0780"),
        close=Decimal("1.0800"),
        volume=1800,
        spread_pips=Decimal("0.8"),
        indicators={"ema_20": 1.0775, "adx_14": 28.4},
    )
    quote = Quote(
        pair="EUR/USD",
        ts=ACTIVE_TIME,
        bid=Decimal("1.0799"),
        ask=Decimal("1.0801"),
        spread_pips=Decimal("0.8"),
    )
    return candle, quote


async def test_llm_gateway_schema_repair_fallback_and_budget_cap() -> None:
    routing = load_llm_routing_config(CONFIG_DIR)
    # 1. Schema repair succeeds on 2nd attempt with markdown fence stripping
    gemini_bad_then_good = ScriptedProviderClient(
        [
            '{"pair": "EUR/USD"}',  # invalid schema
            f"```json\n{_market_json()}\n```",
        ]
    )
    gw = MultiProviderLLMGateway(routing, {LLMProvider.GEMINI: gemini_bad_then_good})
    from forex_core.contracts import MarketRegimeReport

    report, _ = await gw.generate_structured(
        AgentName.MARKET_ANALYST, "sys", "user", MarketRegimeReport
    )
    assert report.pair == "EUR/USD"
    assert gemini_bad_then_good.calls == 2

    # 2. Primary outage falls back seamlessly to OpenAI secondary
    gemini_down = ScriptedProviderClient([RuntimeError("timeout")])
    openai_ok = ScriptedProviderClient([_market_json()])
    gw_fb = MultiProviderLLMGateway(
        routing,
        {LLMProvider.GEMINI: gemini_down, LLMProvider.OPENAI: openai_ok},
    )
    fb_report, usage = await gw_fb.generate_structured(
        AgentName.MARKET_ANALYST, "sys", "user", MarketRegimeReport
    )
    assert fb_report.tradeability_score == 84
    assert usage.provider == LLMProvider.OPENAI

    # 3. Daily cost budget cap blocks further LLM calls
    tiny_routing = routing.model_copy(update={"max_daily_cost_usd": Decimal("0.01")})
    gw_cap = MultiProviderLLMGateway(
        tiny_routing,
        {LLMProvider.GEMINI: ScriptedProviderClient([_market_json(), _market_json()])},
    )
    await gw_cap.generate_structured(AgentName.MARKET_ANALYST, "sys", "user", MarketRegimeReport)
    with pytest.raises(LLMBudgetExceededError):
        await gw_cap.generate_structured(
            AgentName.MARKET_ANALYST, "sys", "user", MarketRegimeReport
        )


async def test_news_analyst_cannot_downgrade_blackout_and_degrades_safely() -> None:
    routing = load_llm_routing_config(CONFIG_DIR)
    candle, quote = _sample_candle_and_quote()
    analyst_in = AnalystInput(
        run_id="cyc_blk",
        pair="EUR/USD",
        timeframe=Timeframe.H4,
        as_of=ACTIVE_TIME,
        latest_candle=candle,
        quote=quote,
        blackout_status=BlackoutStatus.BLACKOUT,
    )
    # LLM tries to output "clear" during blackout -> enforced back to BLACKOUT
    gemini = ScriptedProviderClient([_news_json(blackout="clear")])
    suite = AnalystSuiteService(MultiProviderLLMGateway(routing, {LLMProvider.GEMINI: gemini}))
    report, _ = await suite.run_news_analyst(analyst_in)
    assert report.blackout_status == BlackoutStatus.BLACKOUT

    # If News Analyst fails while Market & Trend succeed -> safe degraded fallback
    class _SelectiveGateway:
        async def generate_structured(
            self, agent: AgentName, system_prompt: str, user_payload: str, response_model: Any
        ) -> Any:
            usage = LLMUsageRecord(
                provider=LLMProvider.GEMINI,
                model="mock",
                input_tokens=10,
                output_tokens=10,
                cost_usd=Decimal("0.001"),
                latency_ms=10,
            )
            if agent == AgentName.MARKET_ANALYST:
                return response_model.model_validate_json(_market_json()), usage
            if agent == AgentName.TREND_ANALYST:
                return response_model.model_validate_json(_trend_json()), usage
            raise RuntimeError("news provider down")

    degraded_suite = AnalystSuiteService(_SelectiveGateway())
    bundle = await degraded_suite.run_parallel(analyst_in)
    assert bundle.news_report.degraded is True
    assert bundle.news_report.blackout_status == BlackoutStatus.BLACKOUT


async def test_full_five_agent_cycle_to_paper_fill_and_pre_llm_skip() -> None:
    pairs = load_pairs_config(CONFIG_DIR)
    specs = {p.symbol: p for p in pairs.pairs}
    risk_cfg = load_risk_config(CONFIG_DIR)
    bus = FakeEventBus()

    sim = PaperSimulatorAdapter("paper_main", specs)
    await sim.connect()
    candle, quote = _sample_candle_and_quote()
    sim.on_quote(quote)

    class _MockGateway:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_structured(
            self, agent: AgentName, system_prompt: str, user_payload: str, response_model: Any
        ) -> Any:
            self.calls += 1
            usage = LLMUsageRecord(
                provider=LLMProvider.GEMINI,
                model="mock-tier",
                input_tokens=100,
                output_tokens=50,
                cost_usd=Decimal("0.005"),
                latency_ms=50,
            )
            mapping = {
                AgentName.MARKET_ANALYST: _market_json(),
                AgentName.TREND_ANALYST: _trend_json(),
                AgentName.NEWS_ANALYST: _news_json("clear"),
                AgentName.PORTFOLIO_MANAGER: _pm_json(),
            }
            return response_model.model_validate_json(mapping[agent]), usage

    gw = _MockGateway()
    analysts = AnalystSuiteService(gw)
    pm = PortfolioManagerAgent(gw)
    gate = PortfolioRiskGateService(risk_cfg, pairs, bus, autonomy_mode=AutonomyMode.PAPER_AUTO)
    executor = ExecutionService(sim, bus, "paper_main")
    orchestrator = CycleOrchestratorService(
        analysts=analysts,
        portfolio_manager=pm,
        risk_gate=gate,
        publisher=bus,
        risk_config=risk_cfg,
        pair_specs=specs,
    )

    # 1. Pre-LLM skip during off-session hours (0 LLM calls!)
    off_snapshot = CycleSnapshot(
        pair="EUR/USD",
        timeframe=Timeframe.H4,
        as_of=datetime(2026, 12, 22, 3, 0, tzinfo=UTC),
        latest_candle=candle,
        quote=quote,
        account=await sim.get_account(),
    )
    skipped = await orchestrator.run_cycle(off_snapshot)
    assert skipped.status == CycleStatus.SKIPPED
    assert skipped.skip_reason == "outside_entry_session"
    assert gw.calls == 0

    # 2. Pre-LLM skip during hard news blackout (0 LLM calls!)
    blk_snapshot = off_snapshot.model_copy(
        update={
            "as_of": ACTIVE_TIME,
            "blackout_state": BlackoutState(
                as_of=ACTIVE_TIME,
                currencies=["EUR", "USD"],
                status=BlackoutStatus.BLACKOUT,
            ),
        }
    )
    blk_rec = await orchestrator.run_cycle(blk_snapshot)
    assert blk_rec.status == CycleStatus.SKIPPED
    assert blk_rec.skip_reason == "news_blackout"
    assert gw.calls == 0

    # 3. Full active cycle: 4 LLM calls -> Risk approved -> Paper fill!
    active_snapshot = off_snapshot.model_copy(update={"as_of": ACTIVE_TIME})
    record = await orchestrator.run_cycle(active_snapshot)
    assert record.status == CycleStatus.COMPLETED
    assert gw.calls == 4
    assert record.total_cost_usd == Decimal("0.020")
    assert record.risk_decisions[0].status == RiskDecisionStatus.APPROVED

    approved_events = [env for _, env in bus.published if env.event_type == "risk.order_approved"]
    assert len(approved_events) == 1
    fill = await executor.handle_approved_event(approved_events[0])
    assert fill is not None and fill.state == OrderState.FILLED
    assert len(await sim.get_positions()) == 1


async def test_performance_analyst_metrics_and_safety_enforcement() -> None:
    risk_cfg = load_risk_config(CONFIG_DIR)
    bus = FakeEventBus()

    trades = [
        ClosedTradeRecord(
            position_id="t1",
            account_id="paper_main",
            pair="EUR/USD",
            side=OrderSide.BUY,
            units=Decimal("10000"),
            entry_price=Decimal("1.0800"),
            exit_price=Decimal("1.0900"),
            stop_loss=Decimal("1.0750"),
            take_profit=Decimal("1.0900"),
            realized_pnl=Decimal("93.00"),
            swap_total=Decimal("0"),
            commission_total=Decimal("0.70"),
            reason="take_profit",
            opened_at=datetime(2026, 12, 21, 13, 0, tzinfo=UTC),
            closed_at=datetime(2026, 12, 22, 10, 0, tzinfo=UTC),
        ),
        ClosedTradeRecord(
            position_id="t2",
            account_id="paper_main",
            pair="GBP/USD",
            side=OrderSide.SELL,
            units=Decimal("10000"),
            entry_price=Decimal("1.2600"),
            exit_price=Decimal("1.2650"),
            stop_loss=Decimal("1.2650"),
            take_profit=Decimal("1.2500"),
            realized_pnl=Decimal("-50.70"),
            swap_total=Decimal("-0.50"),
            commission_total=Decimal("0.70"),
            reason="stop_loss",
            opened_at=datetime(2026, 12, 22, 8, 0, tzinfo=UTC),
            closed_at=datetime(2026, 12, 22, 16, 0, tzinfo=UTC),
        ),
    ]
    metrics = compute_performance_metrics(trades)
    assert metrics["total_trades"] == 2
    assert metrics["win_rate_pct"] == pytest.approx(50.0)
    assert metrics["profit_factor"] == pytest.approx(1.834, rel=0.01)
    assert metrics["expectancy_r"] == pytest.approx(0.5)

    attr = compute_attribution(trades)
    assert attr["by_session"]["overlap"]["wins"] == 1
    assert attr["by_session"]["london"]["trades"] == 1

    cal = compute_conviction_calibration([(0.82, Decimal("93")), (0.55, Decimal("-50"))])
    assert cal["high_0.7_1.0"]["wins"] == 1
    assert cal["mid_0.5_0.7"]["wins"] == 0

    missed = compute_missed_opportunity_audit(
        [
            RiskDecision(
                proposal_id="p1",
                run_id="r1",
                pair="EUR/USD",
                status=RiskDecisionStatus.REJECTED,
                rule_checks=[
                    RuleCheckResult(
                        rule="news_blackout", passed=False, actual="blackout", limit="!= blackout"
                    )
                ],
                decided_at=ACTIVE_TIME,
            )
        ]
    )
    assert missed["by_rule"]["news_blackout"] == 1

    # LLM proposes 1 safe tweak (status tried as "promoted") + 1 unsafe ceiling-violating tweak
    pa_response = json.dumps(
        {
            "period_type": "weekly",
            "period_start": (ACTIVE_TIME - timedelta(days=7)).isoformat(),
            "period_end": ACTIVE_TIME.isoformat(),
            "metrics": {},
            "attribution": {},
            "calibration": {},
            "summary_md": "Positive expectancy driven by overlap session.",
            "proposals": [
                {
                    "proposal_id": "ip_safe",
                    "target_scope": "risk_config",
                    "hypothesis": "Tighten max spread multiplier to 1.8x",
                    "expected_impact": "Lower slippage on entries",
                    "diff_patch": {"max_spread_multiplier": "1.8"},
                    "status": "promoted",
                },
                {
                    "proposal_id": "ip_unsafe",
                    "target_scope": "risk_config",
                    "hypothesis": "Increase risk per trade to 5%",
                    "expected_impact": "Faster growth",
                    "diff_patch": {"risk_per_trade_pct": "5.0"},
                    "status": "pending_review",
                },
            ],
        }
    )

    class _PAGateway:
        async def generate_structured(
            self, agent: AgentName, system_prompt: str, user_payload: str, response_model: Any
        ) -> Any:
            return (
                response_model.model_validate_json(pa_response),
                LLMUsageRecord(
                    provider=LLMProvider.ANTHROPIC,
                    model="mock-sonnet",
                    input_tokens=500,
                    output_tokens=200,
                    cost_usd=Decimal("0.01"),
                    latency_ms=200,
                ),
            )

    pa = PerformanceAnalystService(_PAGateway(), bus, risk_cfg)
    review, _, proposals = await pa.generate_review(
        period_type="weekly",
        period_start=ACTIVE_TIME - timedelta(days=7),
        period_end=ACTIVE_TIME,
        trades=trades,
    )
    assert review.metrics["total_trades"] == 2
    assert len(proposals) == 1
    assert proposals[0].proposal_id == "ip_safe"
    # Even if LLM output "promoted", service strictly forces PENDING_REVIEW
    assert proposals[0].status == ProposalStatus.PENDING_REVIEW
