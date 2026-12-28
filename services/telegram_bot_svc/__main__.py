"""Entrypoint for telegram-bot-svc."""

import asyncio
import contextlib
import signal

import structlog
from redis.asyncio import Redis

from forex_core.db import create_engine, create_session_factory
from forex_core.events import RedisEventBus
from forex_core.observability import configure_logging
from forex_core.settings import Settings
from services.api_gateway_svc.store import PostgresGatewayStore
from services.telegram_bot_svc.service import (
    SERVICE_NAME,
    TelegramBotService,
    parse_allowed_chat_ids,
)


async def main() -> None:
    settings = Settings()
    configure_logging(SERVICE_NAME, settings.log_level)
    log = structlog.get_logger(SERVICE_NAME)

    redis = Redis.from_url(settings.redis_url)
    bus = RedisEventBus(redis)
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    store = PostgresGatewayStore(session_factory, settings)

    bot = TelegramBotService(
        bot_token=settings.telegram_bot_token,
        allowed_chat_ids=parse_allowed_chat_ids(settings.telegram_allowed_chat_ids),
        store=store,
        publisher=bus,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    log.info("service_started", token_configured=bool(settings.telegram_bot_token))
    try:
        while not stop_event.is_set():
            try:
                await bot.poll_once()
            except Exception as exc:
                log.exception("telegram_poll_failed", error=str(exc))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_event.wait(), timeout=5.0)
            if not settings.telegram_bot_token:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_event.wait(), timeout=30.0)
    finally:
        await bot.close()
        await redis.aclose()
        await engine.dispose()
        log.info("service_stopped")


if __name__ == "__main__":
    asyncio.run(main())
