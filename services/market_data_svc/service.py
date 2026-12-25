"""Market data ingestion service: indicators, TimescaleDB upsert, and event emission."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from forex_core.contracts.enums import EventStream, Timeframe
from forex_core.contracts.events import EventEnvelope
from forex_core.contracts.market import Candle, PairsConfig, PairSpec
from forex_core.contracts.risk_config import RiskConfig
from forex_core.db.models import CandleModel
from forex_core.events.bus import EventPublisher
from forex_core.indicators import compute_indicator_snapshot
from services.market_data_svc.providers import MarketDataProvider

SERVICE_NAME = "market-data-svc"


def _json_safe_indicators(
    indicators: dict[str, Decimal | float | str | None],
) -> dict[str, Any]:
    return {k: float(v) if isinstance(v, Decimal) else v for k, v in indicators.items()}


class MarketDataService:
    """Fetches candles, enriches deterministic indicators, persists, and emits events."""

    def __init__(
        self,
        provider: MarketDataProvider,
        publisher: EventPublisher,
        pairs_config: PairsConfig,
        risk_config: RiskConfig,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self._provider = provider
        self._publisher = publisher
        self._pairs_config = pairs_config
        self._risk_config = risk_config
        self._session_factory = session_factory
        self._last_emitted: dict[tuple[str, Timeframe], str] = {}
        self._log = structlog.get_logger(SERVICE_NAME)

    async def _persist_candle(self, candle: Candle) -> None:
        if self._session_factory is None:
            return
        safe_ind = _json_safe_indicators(candle.indicators)
        stmt = (
            pg_insert(CandleModel)
            .values(
                ts=candle.ts,
                pair=candle.pair,
                timeframe=candle.timeframe.value,
                open=candle.open,
                high=candle.high,
                low=candle.low,
                close=candle.close,
                volume=candle.volume,
                spread_pips=candle.spread_pips,
                indicators=safe_ind,
            )
            .on_conflict_do_update(
                index_elements=["ts", "pair", "timeframe"],
                set_={
                    "open": candle.open,
                    "high": candle.high,
                    "low": candle.low,
                    "close": candle.close,
                    "volume": candle.volume,
                    "spread_pips": candle.spread_pips,
                    "indicators": safe_ind,
                },
            )
        )
        async with self._session_factory() as session:
            await session.execute(stmt)
            await session.commit()

    def _is_spread_anomaly(
        self,
        pair_spec: PairSpec,
        latest: Candle,
        median_spread: float | None,
    ) -> tuple[bool, float]:
        spread = float(latest.spread_pips)
        cap = float(pair_spec.max_spread_pips)
        if spread > cap:
            return True, cap
        if median_spread is not None and median_spread > 0:
            dynamic_cap = median_spread * float(self._risk_config.max_spread_multiplier)
            if spread > dynamic_cap:
                return True, round(dynamic_cap, 3)
        return False, cap

    async def process_pair_timeframe(
        self,
        pair_spec: PairSpec,
        timeframe: Timeframe,
        limit: int = 220,
    ) -> Candle | None:
        """Fetch latest bars for a pair/TF, enrich indicators, and emit candle_closed if new."""
        candles = await self._provider.fetch_candles(pair_spec, timeframe, limit=limit)
        if not candles:
            return None
        return await self.ingest_candle_series(pair_spec, candles)

    async def ingest_candle_series(
        self,
        pair_spec: PairSpec,
        candles: Sequence[Candle],
    ) -> Candle | None:
        """Enrich and publish the latest candle from an already-fetched chronological series."""
        if not candles:
            return None
        ordered = sorted(candles, key=lambda c: c.ts)
        latest = ordered[-1]
        indicators = compute_indicator_snapshot(ordered, pair_spec)
        enriched = latest.model_copy(update={"indicators": indicators})

        await self._persist_candle(enriched)

        bar_key = (enriched.pair, enriched.timeframe)
        ts_iso = enriched.ts.isoformat()
        if self._last_emitted.get(bar_key) == ts_iso:
            return enriched

        closed_event = EventEnvelope(
            event_type="market.candle_closed",
            config_version=self._risk_config.version,
            source=SERVICE_NAME,
            idempotency_key=f"candle:{enriched.pair}:{enriched.timeframe.value}:{ts_iso}",
            payload=enriched.model_dump(mode="json"),
        )
        await self._publisher.publish(EventStream.MARKET, closed_event)
        self._last_emitted[bar_key] = ts_iso

        raw_median = indicators.get("median_spread_pips")
        median_spread = float(raw_median) if isinstance(raw_median, (int, float, Decimal)) else None
        is_anomaly, limit_pips = self._is_spread_anomaly(pair_spec, enriched, median_spread)
        if is_anomaly:
            alert_event = EventEnvelope(
                event_type="market.spread_alert",
                config_version=self._risk_config.version,
                source=SERVICE_NAME,
                idempotency_key=f"spread:{enriched.pair}:{enriched.timeframe.value}:{ts_iso}",
                payload={
                    "pair": enriched.pair,
                    "timeframe": enriched.timeframe.value,
                    "ts": ts_iso,
                    "spread_pips": float(enriched.spread_pips),
                    "limit_pips": limit_pips,
                    "median_spread_pips": median_spread,
                },
            )
            await self._publisher.publish(EventStream.MARKET, alert_event)
            self._log.warning(
                "spread_alert_emitted",
                pair=enriched.pair,
                spread_pips=float(enriched.spread_pips),
                limit_pips=limit_pips,
            )

        return enriched

    async def run_once(self) -> int:
        """Poll all enabled pairs across primary and context timeframes once."""
        timeframes = [self._pairs_config.primary_timeframe, *self._pairs_config.context_timeframes]
        processed = 0
        for pair_spec in self._pairs_config.enabled_pairs():
            for tf in timeframes:
                result = await self.process_pair_timeframe(pair_spec, tf)
                if result is not None:
                    processed += 1
        return processed
