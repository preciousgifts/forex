"""Phase 1 tests: deterministic indicators, news blackout machine, and data/news services."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from services.market_data_svc.providers import HistoricalFileProvider, SyntheticFeedProvider
from services.market_data_svc.service import MarketDataService
from services.news_calendar_svc.service import NewsCalendarService

from forex_core.config_loader import load_pairs_config, load_risk_config
from forex_core.contracts import Candle, EconomicEvent, EventEnvelope
from forex_core.contracts.enums import BlackoutStatus, EventStream, ImpactLevel, Timeframe
from forex_core.indicators import (
    adx,
    atr,
    compute_indicator_snapshot,
    ema,
    rolling_median_spread,
    rsi,
    support_resistance_levels,
)
from forex_core.news import StaticCalendarFeed, evaluate_blackout_status

CONFIG_DIR = Path(__file__).resolve().parents[2] / "configs"


class FakeEventBus:
    """In-memory EventPublisher capturing emitted stream events."""

    def __init__(self) -> None:
        self.published: list[tuple[EventStream, EventEnvelope[Any]]] = []

    async def publish(self, stream: EventStream, envelope: EventEnvelope[Any]) -> str:
        self.published.append((stream, envelope))
        return f"{len(self.published)}-0"


def _make_trend_candles(
    count: int = 80,
    start_price: float = 1.0800,
    step: float = 0.0008,
    spread_pips: float = 0.8,
) -> list[Candle]:
    base_ts = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    candles: list[Candle] = []
    price = start_price
    for idx in range(count):
        open_p = price
        close_p = price + step
        high_p = max(open_p, close_p) + abs(step) * 0.6
        low_p = min(open_p, close_p) - abs(step) * 0.6
        candles.append(
            Candle(
                pair="EUR/USD",
                timeframe=Timeframe.H4,
                ts=base_ts + timedelta(hours=4 * idx),
                open=Decimal(f"{open_p:.5f}"),
                high=Decimal(f"{high_p:.5f}"),
                low=Decimal(f"{low_p:.5f}"),
                close=Decimal(f"{close_p:.5f}"),
                volume=1500,
                spread_pips=Decimal(str(spread_pips)),
            )
        )
        price = close_p
    return candles


def test_ema_rsi_atr_adx_and_median_spread() -> None:
    uptrend = _make_trend_candles(count=80, step=0.0010)
    closes = [c.close for c in uptrend]

    ema20 = ema(closes, 20)
    assert all(v is None for v in ema20[:19])
    assert ema20[-1] is not None and ema20[-1] > ema20[19]  # type: ignore[operator]

    rsi14 = rsi(closes, 14)
    assert rsi14[-1] is not None and rsi14[-1] > 90.0

    atr14 = atr(uptrend, 14)
    assert atr14[-1] is not None and atr14[-1] > 0.0

    adx14, plus_di, minus_di = adx(uptrend, 14)
    assert adx14[-1] is not None and adx14[-1] > 40.0
    assert plus_di[-1] is not None and minus_di[-1] is not None
    assert plus_di[-1] > minus_di[-1]

    med = rolling_median_spread([Decimal("0.8"), Decimal("0.9"), Decimal("10.0")])
    assert med == pytest.approx(0.9)


def test_support_resistance_and_indicator_snapshot() -> None:
    pairs = load_pairs_config(CONFIG_DIR)
    eurusd = pairs.enabled_pairs()[0]
    candles = _make_trend_candles(count=210, step=0.0005)

    snapshot = compute_indicator_snapshot(candles, eurusd)
    assert snapshot["ema_20"] is not None
    assert snapshot["ema_50"] is not None
    assert snapshot["ema_200"] is not None
    assert snapshot["trend_bias"] == "bullish"
    assert snapshot["atr_14_pips"] is not None
    assert snapshot["median_spread_pips"] == pytest.approx(0.8)

    supports, resistances = support_resistance_levels(candles, eurusd.pip_size)
    assert isinstance(supports, list) and isinstance(resistances, list)


def test_blackout_state_machine_transitions() -> None:
    nfp_time = datetime(2026, 12, 4, 13, 30, tzinfo=UTC)
    events = [
        EconomicEvent(
            event_uid="nfp-2026-12",
            currency="USD",
            title="Non-Farm Payrolls",
            impact=ImpactLevel.HIGH,
            scheduled_at=nfp_time,
        ),
        EconomicEvent(
            event_uid="jpy-low-2026-12",
            currency="JPY",
            title="Minor Survey",
            impact=ImpactLevel.LOW,
            scheduled_at=nfp_time,
        ),
    ]

    clear_early = evaluate_blackout_status(events, ("EUR", "USD"), nfp_time - timedelta(hours=3))
    assert clear_early.status == BlackoutStatus.CLEAR

    caution = evaluate_blackout_status(events, ("EUR", "USD"), nfp_time - timedelta(minutes=60))
    assert caution.status == BlackoutStatus.CAUTION
    assert caution.minutes_to_next_event == pytest.approx(60.0)

    blackout_pre = evaluate_blackout_status(
        events, ("EUR", "USD"), nfp_time - timedelta(minutes=30)
    )
    assert blackout_pre.status == BlackoutStatus.BLACKOUT
    assert len(blackout_pre.active_events) == 1

    blackout_post = evaluate_blackout_status(
        events, ("EUR", "USD"), nfp_time + timedelta(minutes=30)
    )
    assert blackout_post.status == BlackoutStatus.BLACKOUT

    clear_after = evaluate_blackout_status(events, ("EUR", "USD"), nfp_time + timedelta(minutes=31))
    assert clear_after.status == BlackoutStatus.CLEAR

    # Unrelated pair ignores USD NFP
    eurgbp = evaluate_blackout_status(events, ("EUR", "GBP"), nfp_time)
    assert eurgbp.status == BlackoutStatus.CLEAR


async def test_market_data_service_emits_enriched_candle_and_spread_alert() -> None:
    pairs = load_pairs_config(CONFIG_DIR)
    risk = load_risk_config(CONFIG_DIR)
    eurusd = pairs.enabled_pairs()[0]
    bus = FakeEventBus()

    svc = MarketDataService(
        provider=SyntheticFeedProvider(seed=7),
        publisher=bus,
        pairs_config=pairs,
        risk_config=risk,
    )

    candles = _make_trend_candles(count=60, spread_pips=0.8)
    wide_last = candles[-1].model_copy(update={"spread_pips": Decimal("3.5")})
    candles[-1] = wide_last

    enriched = await svc.ingest_candle_series(eurusd, candles)
    assert enriched is not None
    assert enriched.indicators["ema_20"] is not None

    event_types = [env.event_type for _, env in bus.published]
    assert event_types == ["market.candle_closed", "market.spread_alert"]
    assert all(stream == EventStream.MARKET for stream, _ in bus.published)

    # Re-ingesting the same bar timestamp does not emit duplicate events
    await svc.ingest_candle_series(eurusd, candles)
    assert len(bus.published) == 2


async def test_historical_file_provider_csv_roundtrip(tmp_path: Path) -> None:
    pairs = load_pairs_config(CONFIG_DIR)
    eurusd = pairs.enabled_pairs()[0]
    csv_file = tmp_path / "EURUSD_H4.csv"
    csv_file.write_text(
        "ts,open,high,low,close,volume,spread_pips\n"
        "2026-12-24T08:00:00+00:00,1.0800,1.0840,1.0790,1.0825,1200,0.8\n"
        "2026-12-24T12:00:00+00:00,1.0825,1.0860,1.0815,1.0850,1400,0.9\n",
        encoding="utf-8",
    )
    provider = HistoricalFileProvider(tmp_path)
    bars = await provider.fetch_candles(eurusd, Timeframe.H4, limit=10)
    assert len(bars) == 2
    assert bars[-1].close == Decimal("1.0850")


async def test_news_calendar_service_dedupes_and_emits_transitions() -> None:
    pairs = load_pairs_config(CONFIG_DIR)
    risk = load_risk_config(CONFIG_DIR)
    bus = FakeEventBus()

    ev_time = datetime(2026, 12, 26, 14, 0, tzinfo=UTC)
    event = EconomicEvent(
        event_uid="cpi-usd-dec",
        currency="USD",
        title="US CPI YoY",
        impact=ImpactLevel.HIGH,
        scheduled_at=ev_time,
    )
    svc = NewsCalendarService(
        feed=StaticCalendarFeed([event]),
        publisher=bus,
        pairs_config=pairs,
        risk_config=risk,
    )

    # First poll 4h before: 1 event_updated, 0 blackout transitions (all clear)
    u1, t1 = await svc.poll_once(as_of=ev_time - timedelta(hours=4))
    assert (u1, t1) == (1, 0)

    # Repeated poll with identical data: 0 updates, 0 transitions
    u2, t2 = await svc.poll_once(as_of=ev_time - timedelta(hours=3, minutes=59))
    assert (u2, t2) == (0, 0)

    # 1h before: USD enters caution
    u3, t3 = await svc.poll_once(as_of=ev_time - timedelta(minutes=60))
    assert (u3, t3) == (0, 1)
    assert bus.published[-1][1].payload["status"] == "caution"

    # 15m before: USD enters blackout
    u4, t4 = await svc.poll_once(as_of=ev_time - timedelta(minutes=15))
    assert (u4, t4) == (0, 1)
    assert bus.published[-1][1].payload["status"] == "blackout"
    assert svc.check_pair_blackout("EUR/USD", ev_time - timedelta(minutes=15)).status == (
        BlackoutStatus.BLACKOUT
    )

    # 45m after: USD returns to clear
    u5, t5 = await svc.poll_once(as_of=ev_time + timedelta(minutes=45))
    assert (u5, t5) == (0, 1)
    assert bus.published[-1][1].payload["status"] == "clear"
