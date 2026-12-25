"""Entrypoint for news-calendar-svc."""

import asyncio
import contextlib
import signal

import structlog
from redis.asyncio import Redis

from forex_core.config_loader import load_pairs_config, load_risk_config
from forex_core.db import create_engine, create_session_factory
from forex_core.events import RedisEventBus
from forex_core.news import StaticCalendarFeed
from forex_core.observability import configure_logging
from forex_core.settings import Settings
from services.news_calendar_svc.service import SERVICE_NAME, NewsCalendarService


async def main() -> None:
    settings = Settings()
    configure_logging(SERVICE_NAME, settings.log_level)
    log = structlog.get_logger(SERVICE_NAME)

    pairs_cfg = load_pairs_config(settings.config_dir)
    risk_cfg = load_risk_config(settings.config_dir)
    redis = Redis.from_url(settings.redis_url)
    bus = RedisEventBus(redis)
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)

    # Defaults to empty static calendar until external feed endpoint/key is configured.
    service = NewsCalendarService(
        feed=StaticCalendarFeed([]),
        publisher=bus,
        pairs_config=pairs_cfg,
        risk_config=risk_cfg,
        session_factory=session_factory,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    log.info("service_started", currencies=service.tracked_currencies())
    try:
        while not stop_event.is_set():
            try:
                updates, transitions = await service.poll_once()
                log.info(
                    "calendar_poll_completed",
                    events_updated=updates,
                    blackout_transitions=transitions,
                )
            except Exception as exc:
                log.exception("calendar_poll_failed", error=str(exc))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=60.0)
    finally:
        await redis.aclose()
        await engine.dispose()
        log.info("service_stopped")


if __name__ == "__main__":
    asyncio.run(main())
