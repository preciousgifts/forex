"""Phase 2 tests: Decimal sizing, correlation caps, RiskEngine, PaperSimulator, and execution."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from services.execution_svc.service import ExecutionService
from services.portfolio_risk_svc.service import PortfolioRiskGateService

from forex_core.brokers import PaperSimulatorAdapter
from forex_core.config_loader import load_pairs_config, load_risk_config
from forex_core.contracts import (
    AccountState,
    EconomicEvent,
    EventEnvelope,
    OrderRequest,
    PortfolioProposal,
    Position,
    Quote,
    TradeIntent,
)
from forex_core.contracts.enums import (
    AutonomyMode,
    BlackoutStatus,
    BrokerType,
    EventStream,
    ImpactLevel,
    OrderSide,
    OrderState,
    PortfolioAction,
    RiskDecisionStatus,
    TradeDirection,
)
from forex_core.news import BlackoutState
from forex_core.risk import (
    DeterministicRiskEngine,
    RiskEvaluationContext,
    calculate_position_units,
    compute_currency_risk_exposure,
    quote_to_account_rate,
)

CONFIG_DIR = Path(__file__).resolve().parents[2] / "configs"
ACTIVE_TIME = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)  # Tuesday 12:00 UTC


class FakeEventBus:
    def __init__(self) -> None:
        self.published: list[tuple[EventStream, EventEnvelope[Any]]] = []

    async def publish(self, stream: EventStream, envelope: EventEnvelope[Any]) -> str:
        self.published.append((stream, envelope))
        return f"{len(self.published)}-0"


def _account(
    equity: Decimal = Decimal("10000"),
    daily_dd: Decimal = Decimal("0"),
    weekly_dd: Decimal = Decimal("0"),
) -> AccountState:
    return AccountState(
        account_id="paper_main",
        broker_type=BrokerType.PAPER,
        base_currency="USD",
        balance=equity,
        equity=equity,
        free_margin=equity,
        daily_drawdown_pct=daily_dd,
        weekly_drawdown_pct=weekly_dd,
        updated_at=ACTIVE_TIME,
    )


def _quote(
    pair: str, bid: str, ask: str, spread_pips: str = "0.8", ts: datetime = ACTIVE_TIME
) -> Quote:
    return Quote(
        pair=pair,
        ts=ts,
        bid=Decimal(bid),
        ask=Decimal(ask),
        spread_pips=Decimal(spread_pips),
    )


def _intent(
    pair: str = "EUR/USD",
    direction: TradeDirection = TradeDirection.LONG,
    entry: str = "1.0800",
    sl: str = "1.0750",
    tp: str = "1.0900",
    risk_pct: str = "0.5",
) -> TradeIntent:
    return TradeIntent(
        pair=pair,
        direction=direction,
        entry_price=Decimal(entry),
        stop_loss=Decimal(sl),
        take_profit=Decimal(tp),
        target_risk_pct=Decimal(risk_pct),
        rationale="Test trade intent",
        confidence=0.8,
    )


def test_exact_decimal_position_sizing_eurusd_and_usdjpy() -> None:
    specs = {p.symbol: p for p in load_pairs_config(CONFIG_DIR).pairs}

    # EUR/USD: $10,000 * 0.5% = $50 risk; SL dist = 0.0050 (50 pips) -> 10,000 units exact
    eur_spec = specs["EUR/USD"]
    eur_rate = quote_to_account_rate(eur_spec, Decimal("1.0800"))
    units, risk_pct = calculate_position_units(
        equity=Decimal("10000"),
        target_risk_pct=Decimal("0.5"),
        entry_price=Decimal("1.0800"),
        stop_loss=Decimal("1.0750"),
        pair_spec=eur_spec,
        quote_to_acct_rate=eur_rate,
        free_margin=Decimal("10000"),
        max_leverage=Decimal("30"),
    )
    assert units == Decimal("10000")
    assert risk_pct == Decimal("0.5000")

    # USD/JPY: quote conversion uses 1/entry_price
    jpy_spec = specs["USD/JPY"]
    jpy_rate = quote_to_account_rate(jpy_spec, Decimal("150.00"))
    jpy_units, jpy_risk = calculate_position_units(
        equity=Decimal("10000"),
        target_risk_pct=Decimal("0.5"),
        entry_price=Decimal("150.00"),
        stop_loss=Decimal("149.25"),
        pair_spec=jpy_spec,
        quote_to_acct_rate=jpy_rate,
        free_margin=Decimal("10000"),
        max_leverage=Decimal("30"),
    )
    assert jpy_units == Decimal("10000")
    assert jpy_risk == Decimal("0.5000")


def test_correlation_cap_blocks_fourth_short_usd_bet() -> None:
    specs = {p.symbol: p for p in load_pairs_config(CONFIG_DIR).pairs}
    risk_cfg = load_risk_config(CONFIG_DIR)
    engine = DeterministicRiskEngine(risk_cfg, specs)

    # Three open 0.5% short-USD positions -> net USD exposure = -1.5% (at cap!)
    open_positions = [
        Position(
            position_id="p1",
            account_id="paper_main",
            pair="EUR/USD",
            side=OrderSide.BUY,
            units=Decimal("10000"),
            entry_price=Decimal("1.0800"),
            stop_loss=Decimal("1.0750"),
            opened_at=ACTIVE_TIME,
        ),
        Position(
            position_id="p2",
            account_id="paper_main",
            pair="GBP/USD",
            side=OrderSide.BUY,
            units=Decimal("10000"),
            entry_price=Decimal("1.2600"),
            stop_loss=Decimal("1.2550"),
            opened_at=ACTIVE_TIME,
        ),
        Position(
            position_id="p3",
            account_id="paper_main",
            pair="USD/CHF",
            side=OrderSide.SELL,
            units=Decimal("8800"),
            entry_price=Decimal("0.8800"),
            stop_loss=Decimal("0.8850"),
            opened_at=ACTIVE_TIME,
        ),
    ]
    exposure = compute_currency_risk_exposure(open_positions, specs, Decimal("10000"))
    assert exposure["USD"] <= Decimal("-1.5")

    # 4th short-USD trade (long AUD/USD) MUST be rejected
    ctx = RiskEvaluationContext(
        account=_account(),
        open_positions=open_positions,
        quote=_quote("AUD/USD", "0.6549", "0.6551"),
        as_of=ACTIVE_TIME,
    )
    decision = engine.evaluate_intent(
        _intent("AUD/USD", TradeDirection.LONG, "0.6550", "0.6500", "0.6650"),
        "prop_4",
        "run_corr",
        ctx,
    )
    assert decision.status == RiskDecisionStatus.REJECTED
    assert "currency" in (decision.rejection_reason or "").lower()


@pytest.mark.parametrize(
    ("case", "expected_rule"),
    [
        ("halted", "system_not_halted"),
        ("daily_dd", "daily_drawdown_limit"),
        ("weekly_dd", "weekly_drawdown_limit"),
        ("off_session", "session_entry_window"),
        ("friday_cutoff", "friday_cutoff"),
        ("blackout", "news_blackout"),
        ("degraded_news", "news_blackout"),
        ("wide_spread", "spread_filter"),
        ("bad_geometry", "valid_sl_tp_geometry"),
        ("low_rr", "min_risk_reward_ratio"),
    ],
)
def test_risk_engine_guardrails_reject_violations(case: str, expected_rule: str) -> None:
    specs = {p.symbol: p for p in load_pairs_config(CONFIG_DIR).pairs}
    engine = DeterministicRiskEngine(load_risk_config(CONFIG_DIR), specs)

    account = _account(
        daily_dd=Decimal("-2.5") if case == "daily_dd" else Decimal("0"),
        weekly_dd=Decimal("-5.5") if case == "weekly_dd" else Decimal("0"),
    )
    as_of = ACTIVE_TIME
    if case == "off_session":
        as_of = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
    elif case == "friday_cutoff":
        as_of = datetime(2026, 12, 25, 19, 30, tzinfo=UTC)

    blackout = None
    if case == "blackout":
        blackout = BlackoutState(
            as_of=as_of,
            currencies=["EUR", "USD"],
            status=BlackoutStatus.BLACKOUT,
            active_events=[
                EconomicEvent(
                    event_uid="nfp",
                    currency="USD",
                    title="NFP",
                    impact=ImpactLevel.HIGH,
                    scheduled_at=as_of + timedelta(minutes=10),
                )
            ],
        )

    quote = _quote(
        "EUR/USD", "1.0799", "1.0801", spread_pips="4.0" if case == "wide_spread" else "0.8"
    )
    intent = _intent()
    if case == "bad_geometry":
        intent = _intent(entry="1.0800", sl="1.0850", tp="1.0900")
    elif case == "low_rr":
        intent = _intent(entry="1.0800", sl="1.0750", tp="1.0850")  # 1.0R < 1.5R

    ctx = RiskEvaluationContext(
        account=account,
        quote=quote,
        blackout_state=blackout,
        as_of=as_of,
        halted=(case == "halted"),
        degraded_news_context=(case == "degraded_news"),
    )
    decision = engine.evaluate_intent(intent, "prop_1", "run_1", ctx)
    assert decision.status == RiskDecisionStatus.REJECTED
    failed_rules = [rc.rule for rc in decision.rule_checks if not rc.passed]
    assert expected_rule in failed_rules


def test_risk_engine_resizes_excessive_llm_risk_request() -> None:
    specs = {p.symbol: p for p in load_pairs_config(CONFIG_DIR).pairs}
    engine = DeterministicRiskEngine(load_risk_config(CONFIG_DIR), specs)
    ctx = RiskEvaluationContext(
        account=_account(),
        quote=_quote("EUR/USD", "1.0799", "1.0801"),
        as_of=ACTIVE_TIME,
    )
    # LLM asks for 1.5%, engine clamps down to configured 0.5% and marks RESIZED
    decision = engine.evaluate_intent(_intent(risk_pct="1.5"), "prop_r", "run_r", ctx)
    assert decision.status == RiskDecisionStatus.RESIZED
    assert decision.approved_units == Decimal("10000")
    assert decision.computed_risk_pct == Decimal("0.5000")


async def test_paper_simulator_bid_ask_commission_oco_swap_and_idempotency() -> None:
    specs = {p.symbol: p for p in load_pairs_config(CONFIG_DIR).pairs}
    sim = PaperSimulatorAdapter(
        account_id="paper_main",
        pair_specs=specs,
        initial_balance=Decimal("10000"),
        base_slippage_pips=Decimal("0.2"),
    )
    await sim.connect()

    wed_ts = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)  # Wednesday
    sim.on_quote(_quote("EUR/USD", "1.0799", "1.0801", ts=wed_ts))

    req = OrderRequest(
        idempotency_key="ord:test:1",
        account_id="paper_main",
        risk_decision_id="rdec_1",
        pair="EUR/USD",
        side=OrderSide.BUY,
        units=Decimal("10000"),
        stop_loss=Decimal("1.0750"),
        take_profit=Decimal("1.0900"),
    )
    res1 = await sim.place_order(req)
    res2 = await sim.place_order(req)
    assert res1.state == OrderState.FILLED
    # BUY fills at ask (1.0801) + slippage (0.00002) = 1.08012
    assert res1.fill_price == Decimal("1.08012")
    # Idempotent resubmit returns identical result & never double-opens
    assert res2.broker_order_id == res1.broker_order_id
    assert len(await sim.get_positions()) == 1

    # Wednesday rollover at 21:00 UTC applies triple swap (-0.65 * 3 pips on 10k = -$1.95)
    sim.on_quote(
        _quote("EUR/USD", "1.0820", "1.0822", ts=datetime(2026, 12, 23, 21, 5, tzinfo=UTC))
    )
    pos = (await sim.get_positions())[0]
    assert pos.swap_total == Decimal("-1.95")

    # Hit TP on bid >= 1.0900
    closed = sim.on_quote(
        _quote("EUR/USD", "1.0905", "1.0907", ts=datetime(2026, 12, 24, 10, 0, tzinfo=UTC))
    )
    assert len(closed) == 1
    assert closed[0].reason == "take_profit"
    assert closed[0].realized_pnl > Decimal("0")
    assert len(await sim.get_positions()) == 0


async def test_gate_to_execution_end_to_end_reconcile_and_kill_switch() -> None:
    pairs = load_pairs_config(CONFIG_DIR)
    specs = {p.symbol: p for p in pairs.pairs}
    risk_cfg = load_risk_config(CONFIG_DIR)
    bus = FakeEventBus()

    sim = PaperSimulatorAdapter("paper_main", specs)
    await sim.connect()
    sim.on_quote(_quote("EUR/USD", "1.0799", "1.0801"))

    gate = PortfolioRiskGateService(risk_cfg, pairs, bus, autonomy_mode=AutonomyMode.PAPER_AUTO)
    executor = ExecutionService(sim, bus, "paper_main")

    proposal = PortfolioProposal(
        run_id="cyc_e2e_1",
        as_of=ACTIVE_TIME,
        action=PortfolioAction.OPEN,
        intents=[_intent()],
    )
    decisions = await gate.process_proposal(
        proposal=proposal,
        account=await sim.get_account(),
        open_positions=await sim.get_positions(),
        quotes={"EUR/USD": await sim.get_quote("EUR/USD")},
        as_of=ACTIVE_TIME,
    )
    assert decisions[0].status == RiskDecisionStatus.APPROVED

    approved_env = bus.published[-1][1]
    assert approved_env.event_type == "risk.order_approved"
    fill = await executor.handle_approved_event(approved_env)
    assert fill is not None and fill.state == OrderState.FILLED
    assert len(await sim.get_positions()) == 1

    # Tampered/unapproved event is strictly refused by ExecutionService
    tampered = approved_env.model_copy(
        update={"payload": {**approved_env.payload, "decision_status": "rejected"}}
    )
    assert await executor.handle_approved_event(tampered) is None

    # Drift detection halts execution when expected list mismatches broker truth
    drifts = await executor.reconcile_positions([])
    assert len(drifts) == 1
    assert executor.halted is True

    # Kill-switch flattens all open positions immediately
    flattened = await executor.trigger_kill_switch("manual_emergency", flatten=True)
    assert len(flattened) == 1
    assert len(await sim.get_positions()) == 0
    assert any(env.event_type == "system.kill_switch" for _, env in bus.published)
