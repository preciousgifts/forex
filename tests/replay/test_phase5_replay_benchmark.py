"""Phase 5 tests: historical replay engine, EMA baseline benchmark, & PA proposal sandbox."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from services.performance_analyst_svc.replay import evaluate_proposal_in_sandbox

from forex_core.config_loader import load_pairs_config, load_risk_config
from forex_core.contracts import Candle, EconomicEvent, ImprovementProposal
from forex_core.contracts.enums import ImpactLevel, Timeframe
from forex_core.replay import (
    EmaTrendBaselineStrategy,
    HistoricalReplayEngine,
    compare_vs_baseline,
)

CONFIG_DIR = Path(__file__).resolve().parents[2] / "configs"


def _build_regime_series(pair: str = "EUR/USD") -> list[Candle]:
    """Generate a deterministic 120-bar H4 series with down-leg followed by strong up-leg."""
    start = datetime(2026, 10, 5, 8, 0, tzinfo=UTC)  # Monday
    candles: list[Candle] = []
    price = 1.1000
    for idx in range(120):
        # Skip weekend timestamps so replay exercises realistic Mon-Fri entry windows
        ts = start + timedelta(hours=4 * idx)
        while ts.weekday() >= 5:
            ts += timedelta(days=2)
        step = -0.0007 if idx < 58 else 0.0012
        open_p = price
        close_p = price + step
        high_p = max(open_p, close_p) + 0.0006
        low_p = min(open_p, close_p) - 0.0006
        candles.append(
            Candle(
                pair=pair,
                timeframe=Timeframe.H4,
                ts=ts,
                open=Decimal(f"{open_p:.5f}"),
                high=Decimal(f"{high_p:.5f}"),
                low=Decimal(f"{low_p:.5f}"),
                close=Decimal(f"{close_p:.5f}"),
                volume=1600,
                spread_pips=Decimal("0.8"),
            )
        )
        price = close_p
    return candles


async def test_historical_replay_baseline_and_proposal_sandbox() -> None:
    pairs_cfg = load_pairs_config(CONFIG_DIR)
    specs = {p.symbol: p for p in pairs_cfg.pairs}
    risk_cfg = load_risk_config(CONFIG_DIR)
    candles = _build_regime_series("EUR/USD")

    # Place a high-impact event right after bar 60 to test blackout filtering during replay
    nfp_event = EconomicEvent(
        event_uid="nfp-replay",
        currency="USD",
        title="NFP",
        impact=ImpactLevel.HIGH,
        scheduled_at=candles[62].ts,
    )

    strategy = EmaTrendBaselineStrategy()
    report = await HistoricalReplayEngine(specs, risk_cfg).run(
        candles_by_pair={"EUR/USD": candles},
        strategy=strategy,
        strategy_name="ema_20_50_baseline",
        events=[nfp_event],
    )
    assert report.bars_processed == 120
    assert report.signals_generated >= 1
    assert report.orders_filled >= 1
    assert len(report.closed_trades) == report.orders_filled
    assert len(report.equity_curve) > 0

    # Compare against itself -> zero delta
    diff = compare_vs_baseline(report, report)
    assert diff["pnl_delta"] == 0.0

    # Evaluate a candidate ImprovementProposal in the sandbox
    prop = ImprovementProposal(
        proposal_id="ip_replay_01",
        target_scope="risk_config",
        hypothesis="Increase risk_per_trade_pct from 0.5% to 0.75%",
        expected_impact="Higher return with slightly larger drawdown",
        diff_patch={"risk_per_trade_pct": "0.75"},
    )
    evaluated = await evaluate_proposal_in_sandbox(
        proposal=prop,
        base_risk_config=risk_cfg,
        pair_specs=specs,
        candles_by_pair={"EUR/USD": candles},
        strategy=strategy,
        events=[nfp_event],
    )
    assert "candidate" in evaluated.backtest_metrics
    assert "baseline" in evaluated.backtest_metrics
    assert "comparison" in evaluated.backtest_metrics
