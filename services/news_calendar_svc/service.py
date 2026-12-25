"""News calendar microservice: event ingestion, DB upsert, and blackout transition events."""

import hashlib
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from forex_core.contracts.enums import BlackoutStatus, EventStream
from forex_core.contracts.events import EventEnvelope
from forex_core.contracts.market import EconomicEvent, PairsConfig
from forex_core.contracts.risk_config import RiskConfig
from forex_core.db.models import EconomicEventModel
from forex_core.events.bus import EventPublisher
from forex_core.news import (
    BlackoutState,
    CalendarFeed,
    evaluate_blackout_status,
    pair_currencies,
)

SERVICE_NAME = "news-calendar-svc"


def _event_fingerprint(ev: EconomicEvent) -> tuple[str | None, ...]:
    return (
        ev.currency,
        ev.title,
        ev.impact.value,
        ev.scheduled_at.isoformat(),
        ev.actual,
        ev.forecast,
        ev.previous,
    )


class NewsCalendarService:
    """Tracks macroeconomic calendar events and emits deterministic blackout transitions."""

    def __init__(
        self,
        feed: CalendarFeed,
        publisher: EventPublisher,
        pairs_config: PairsConfig,
        risk_config: RiskConfig,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self._feed = feed
        self._publisher = publisher
        self._pairs_config = pairs_config
        self._risk_config = risk_config
        self._session_factory = session_factory
        self._known_fingerprints: dict[str, tuple[str | None, ...]] = {}
        self._cached_events: list[EconomicEvent] = []
        self._last_blackout: dict[str, BlackoutStatus] = {}
        self._log = structlog.get_logger(SERVICE_NAME)

    def tracked_currencies(self) -> list[str]:
        ccys: set[str] = set()
        for pair in self._pairs_config.enabled_pairs():
            ccys.add(pair.base.upper())
            ccys.add(pair.quote.upper())
        return sorted(ccys)

    async def _persist_event(self, ev: EconomicEvent) -> None:
        if self._session_factory is None:
            return
        stmt = (
            pg_insert(EconomicEventModel)
            .values(
                event_uid=ev.event_uid,
                currency=ev.currency,
                title=ev.title,
                impact=ev.impact.value,
                scheduled_at=ev.scheduled_at,
                actual=ev.actual,
                forecast=ev.forecast,
                previous=ev.previous,
            )
            .on_conflict_do_update(
                index_elements=["event_uid"],
                set_={
                    "currency": ev.currency,
                    "title": ev.title,
                    "impact": ev.impact.value,
                    "scheduled_at": ev.scheduled_at,
                    "actual": ev.actual,
                    "forecast": ev.forecast,
                    "previous": ev.previous,
                },
            )
        )
        async with self._session_factory() as session:
            await session.execute(stmt)
            await session.commit()

    def check_pair_blackout(self, pair: str, as_of: datetime) -> BlackoutState:
        """Query deterministic blackout state for a specific currency pair."""
        base, quote = pair_currencies(pair)
        return evaluate_blackout_status(
            events=self._cached_events,
            currencies=(base, quote),
            as_of=as_of,
            before_min=self._risk_config.news_blackout_before_min,
            after_min=self._risk_config.news_blackout_after_min,
        )

    async def poll_once(self, as_of: datetime | None = None) -> tuple[int, int]:
        """Fetch calendar window, publish updated events, and emit blackout state changes."""
        now = as_of or datetime.now(UTC)
        events = await self._feed.fetch_events(
            start_utc=now - timedelta(hours=6),
            end_utc=now + timedelta(days=7),
        )
        self._cached_events = events

        updates_emitted = 0
        for ev in events:
            fp = _event_fingerprint(ev)
            if self._known_fingerprints.get(ev.event_uid) == fp:
                continue
            await self._persist_event(ev)
            self._known_fingerprints[ev.event_uid] = fp
            digest = hashlib.sha256("|".join(str(x) for x in fp).encode("utf-8")).hexdigest()[:16]
            envelope = EventEnvelope(
                event_type="news.event_updated",
                config_version=self._risk_config.version,
                source=SERVICE_NAME,
                idempotency_key=f"news:{ev.event_uid}:{digest}",
                payload=ev.model_dump(mode="json"),
            )
            await self._publisher.publish(EventStream.NEWS, envelope)
            updates_emitted += 1

        transitions_emitted = 0
        for ccy in self.tracked_currencies():
            state = evaluate_blackout_status(
                events=events,
                currencies=(ccy,),
                as_of=now,
                before_min=self._risk_config.news_blackout_before_min,
                after_min=self._risk_config.news_blackout_after_min,
            )
            prev = self._last_blackout.get(ccy)
            if prev != state.status:
                self._last_blackout[ccy] = state.status
                # Emit transitions (always emit non-clear initial state or any change)
                if prev is not None or state.status != BlackoutStatus.CLEAR:
                    change_env = EventEnvelope(
                        event_type="news.blackout_changed",
                        config_version=self._risk_config.version,
                        source=SERVICE_NAME,
                        idempotency_key=f"blackout:{ccy}:{state.status.value}:{now.isoformat()}",
                        payload={
                            "currency": ccy,
                            "previous_status": prev.value if prev is not None else "clear",
                            "status": state.status.value,
                            "as_of": now.isoformat(),
                            "active_events": [e.title for e in state.active_events],
                            "caution_events": [e.title for e in state.caution_events],
                            "minutes_to_next_event": state.minutes_to_next_event,
                        },
                    )
                    await self._publisher.publish(EventStream.NEWS, change_env)
                    transitions_emitted += 1
                    self._log.info(
                        "blackout_transition",
                        currency=ccy,
                        previous=prev.value if prev else "clear",
                        current=state.status.value,
                    )

        return updates_emitted, transitions_emitted
