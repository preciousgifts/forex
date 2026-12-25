"""Phase 0 foundation tests: configs, risk ceilings, contracts, ORM schema, API health."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from services.api_gateway_svc.main import app

from forex_core.config_loader import (
    load_llm_routing_config,
    load_pairs_config,
    load_risk_config,
)
from forex_core.contracts import (
    EventEnvelope,
    MarketRegimeReport,
    MTFAlignment,
    NewsMacroReport,
    PortfolioProposal,
    RiskConfig,
    RiskDecision,
    TradeIntent,
    TrendHypothesis,
)
from forex_core.contracts.enums import (
    BlackoutStatus,
    MarketRegime,
    PortfolioAction,
    RiskDecisionStatus,
    SetupType,
    Timeframe,
    TradeDirection,
    VolatilityState,
)
from forex_core.db.models import Base

CONFIG_DIR = Path(__file__).resolve().parents[2] / "configs"


def test_yaml_configs_load_and_validate() -> None:
    pairs = load_pairs_config(CONFIG_DIR)
    risk = load_risk_config(CONFIG_DIR)
    routing = load_llm_routing_config(CONFIG_DIR)

    assert len(pairs.enabled_pairs()) == 7
    assert pairs.primary_timeframe == Timeframe.H4
    assert risk.risk_per_trade_pct == Decimal("0.5")
    assert risk.daily_drawdown_halt_pct == Decimal("-2.0")
    assert risk.weekly_drawdown_halt_pct == Decimal("-5.0")
    assert len(routing.routes) == 5


@pytest.mark.parametrize(
    "override",
    [
        {"risk_per_trade_pct": Decimal("2.5")},
        {"max_net_currency_risk_pct": Decimal("5.0")},
        {"max_open_positions": 12},
        {"daily_drawdown_halt_pct": Decimal("-6.0")},
        {"weekly_drawdown_halt_pct": Decimal("-12.0")},
        {"weekly_drawdown_halt_pct": Decimal("-1.5")},
        {"min_risk_reward_ratio": Decimal("0.8")},
        {"news_blackout_before_min": 2},
    ],
)
def test_risk_hard_ceilings_reject_unsafe_values(override: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RiskConfig.model_validate(override)


def test_event_envelope_stream_roundtrip() -> None:
    now = datetime.now(UTC)
    report = MarketRegimeReport(
        pair="EUR/USD",
        timeframe=Timeframe.H4,
        as_of=now,
        regime=MarketRegime.TRENDING_UP,
        volatility_state=VolatilityState.NORMAL,
        spread_quality="tight",
        support_levels=[Decimal("1.0800")],
        resistance_levels=[Decimal("1.0920")],
        intermarket_bias="DXY softening; US10Y drifting lower",
        tradeability_score=82,
        summary="Clean bullish structure above 1.0800.",
        evidence_refs=["candle:EURUSD:H4:latest"],
    )
    env = EventEnvelope(
        event_type="cycle.analyst_completed",
        run_id="cyc_test_001",
        account_id="paper_main",
        config_version="v1.0.0",
        source="agent-analysts-svc",
        idempotency_key="analyst:market:cyc_test_001",
        payload=report,
    )
    fields = env.to_stream_fields()
    decoded = EventEnvelope.from_stream_fields(fields)
    assert decoded.event_id == env.event_id
    assert decoded.payload["pair"] == "EUR/USD"
    parsed_report = MarketRegimeReport.model_validate(decoded.payload)
    assert parsed_report.tradeability_score == 82


def test_agent_and_risk_contracts_validate() -> None:
    now = datetime.now(UTC)
    trend = TrendHypothesis(
        pair="EUR/USD",
        as_of=now,
        direction=TradeDirection.LONG,
        mtf_alignment=MTFAlignment(
            d1=TradeDirection.LONG,
            h4=TradeDirection.LONG,
            h1=TradeDirection.NEUTRAL,
        ),
        setup_type=SetupType.PULLBACK,
        invalidation_sl=Decimal("1.0780"),
        tp1=Decimal("1.0940"),
        expected_rr=Decimal("2.0"),
        conviction=0.76,
        expires_at=now + timedelta(hours=4),
        summary="Bullish H4 pullback into demand zone.",
    )
    news = NewsMacroReport(
        as_of=now,
        affected_currencies=["EUR", "USD"],
        blackout_status=BlackoutStatus.CLEAR,
        central_bank_bias={"EUR": "neutral", "USD": "dovish"},
        sentiment_score=0.35,
        narrative_summary="No high-impact events inside blackout window.",
    )
    proposal = PortfolioProposal(
        run_id="cyc_test_001",
        as_of=now,
        action=PortfolioAction.OPEN,
        intents=[
            TradeIntent(
                pair="EUR/USD",
                direction=TradeDirection.LONG,
                entry_price=Decimal("1.0840"),
                stop_loss=Decimal("1.0780"),
                take_profit=Decimal("1.0960"),
                target_risk_pct=Decimal("0.5"),
                rationale="Aligned regime, trend, and macro bias.",
                confidence=0.74,
            )
        ],
    )
    decision = RiskDecision(
        proposal_id="prop_001",
        run_id="cyc_test_001",
        pair="EUR/USD",
        status=RiskDecisionStatus.APPROVED,
        approved_units=Decimal("8000"),
        computed_risk_pct=Decimal("0.48"),
        decided_at=now,
    )
    assert trend.conviction == pytest.approx(0.76)
    assert news.blackout_status == BlackoutStatus.CLEAR
    assert len(proposal.intents) == 1
    assert decision.status == RiskDecisionStatus.APPROVED


def test_orm_metadata_contains_all_core_tables() -> None:
    expected = {
        "accounts",
        "config_versions",
        "candles",
        "equity_snapshots",
        "cycles",
        "agent_runs",
        "proposals",
        "risk_decisions",
        "orders",
        "fills",
        "positions",
        "economic_events",
        "performance_reviews",
        "improvement_proposals",
        "approvals",
        "users",
        "audit_logs",
        "idempotency_keys",
        "trade_outcomes",
    }
    assert expected.issubset(set(Base.metadata.tables.keys()))


def test_api_gateway_health_and_meta() -> None:
    client = TestClient(app)
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["broker"] == "paper"

    meta = client.get("/api/v1/meta")
    assert meta.status_code == 200
    body = meta.json()
    assert len(body["enabled_pairs"]) == 7
    assert body["primary_timeframe"] == "H4"
