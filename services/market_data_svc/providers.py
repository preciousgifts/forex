"""Market data source providers: synthetic dev feed and historical CSV/JSON replay loader."""

import csv
import json
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from forex_core.contracts.enums import Timeframe
from forex_core.contracts.market import Candle, PairSpec

_TIMEFRAME_DELTAS: dict[Timeframe, timedelta] = {
    Timeframe.H1: timedelta(hours=1),
    Timeframe.H4: timedelta(hours=4),
    Timeframe.D1: timedelta(days=1),
}

_BASE_PRICES: dict[str, float] = {
    "EUR/USD": 1.0850,
    "GBP/USD": 1.2650,
    "USD/JPY": 152.50,
    "USD/CHF": 0.8850,
    "AUD/USD": 0.6550,
    "USD/CAD": 1.3850,
    "NZD/USD": 0.5950,
}


class MarketDataProvider(Protocol):
    """Protocol implemented by historical loaders, synthetic feeds, and broker adapters."""

    async def fetch_candles(
        self,
        pair_spec: PairSpec,
        timeframe: Timeframe,
        limit: int,
    ) -> list[Candle]: ...


class HistoricalFileProvider:
    """Loads OHLCV candles from CSV or JSON files for deterministic replay & backtesting."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir

    def _resolve_path(self, pair: str, timeframe: Timeframe, ext: str) -> Path:
        slug = pair.replace("/", "")
        return self._data_dir / f"{slug}_{timeframe.value}.{ext}"

    async def fetch_candles(
        self,
        pair_spec: PairSpec,
        timeframe: Timeframe,
        limit: int,
    ) -> list[Candle]:
        json_path = self._resolve_path(pair_spec.symbol, timeframe, "json")
        if json_path.exists():
            raw = json.loads(json_path.read_text(encoding="utf-8"))
            candles = [Candle.model_validate(item) for item in raw]
            return sorted(candles, key=lambda c: c.ts)[-limit:]

        csv_path = self._resolve_path(pair_spec.symbol, timeframe, "csv")
        if not csv_path.exists():
            raise FileNotFoundError(f"No historical candle file found for {pair_spec.symbol}")

        candles = []
        with csv_path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                ts = datetime.fromisoformat(row["ts"])
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
                candles.append(
                    Candle(
                        pair=pair_spec.symbol,
                        timeframe=timeframe,
                        ts=ts,
                        open=Decimal(row["open"]),
                        high=Decimal(row["high"]),
                        low=Decimal(row["low"]),
                        close=Decimal(row["close"]),
                        volume=int(row.get("volume", "0")),
                        spread_pips=Decimal(
                            row.get("spread_pips", str(pair_spec.default_spread_pips))
                        ),
                    )
                )
        return sorted(candles, key=lambda c: c.ts)[-limit:]


class SyntheticFeedProvider:
    """Seeded deterministic OHLCV generator for local development and smoke testing."""

    def __init__(self, seed: int = 42, end_time: datetime | None = None) -> None:
        self._seed = seed
        self._end_time = end_time or datetime(2026, 12, 25, 16, 0, tzinfo=UTC)

    async def fetch_candles(
        self,
        pair_spec: PairSpec,
        timeframe: Timeframe,
        limit: int,
    ) -> list[Candle]:
        rng = random.Random(f"{self._seed}:{pair_spec.symbol}:{timeframe.value}")
        delta = _TIMEFRAME_DELTAS[timeframe]
        pip = float(pair_spec.pip_size)
        base_spread = float(pair_spec.default_spread_pips)
        digits = 3 if pair_spec.quote == "JPY" else 5

        price = _BASE_PRICES.get(pair_spec.symbol, 1.0)
        vol_pips = (
            18.0 if timeframe == Timeframe.H1 else 32.0 if timeframe == Timeframe.H4 else 60.0
        )
        start_ts = self._end_time - delta * (limit - 1)

        candles: list[Candle] = []
        for idx in range(limit):
            ts = start_ts + delta * idx
            open_p = price
            drift = rng.gauss(0.0, vol_pips * pip)
            close_p = max(pip * 10, open_p + drift)
            wick_up = abs(rng.gauss(0.0, vol_pips * 0.45 * pip))
            wick_dn = abs(rng.gauss(0.0, vol_pips * 0.45 * pip))
            high_p = max(open_p, close_p) + wick_up
            low_p = max(pip * 5, min(open_p, close_p) - wick_dn)
            spread = max(0.1, round(base_spread + rng.uniform(-0.2, 0.3), 2))
            candles.append(
                Candle(
                    pair=pair_spec.symbol,
                    timeframe=timeframe,
                    ts=ts,
                    open=Decimal(f"{open_p:.{digits}f}"),
                    high=Decimal(f"{high_p:.{digits}f}"),
                    low=Decimal(f"{low_p:.{digits}f}"),
                    close=Decimal(f"{close_p:.{digits}f}"),
                    volume=rng.randint(800, 4500),
                    spread_pips=Decimal(str(spread)),
                )
            )
            price = close_p
        return candles
