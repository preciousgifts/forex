"""Entrypoint for execution-svc: consumes approved decisions, executes, and reconciles."""

import asyncio
import contextlib
import signal

import structlog
from redis.asyncio import Redis

from forex_core.brokers import create_broker_adapter
from forex_core.config_loader import load_pairs_config
from forex_core.contracts.enums import EventStream
from forex_core.events import RedisEventBus
from forex_core.observability import configure_logging
from forex_core.settings import Settings
from services.execution_svc.service import SERVICE_NAME, ExecutionService


async def main() -> None:
    settings = Settings()
    configure_logging(SERVICE_NAME, settings.log_level)
    log = structlog.get_logger(SERVICE_NAME)

    pairs_cfg = load_pairs_config(settings.config_dir)
    pair_specs = {p.symbol: p for p in pairs_cfg.pairs}
    broker = create_broker_adapter(settings, pair_specs)
    await broker.connect()

    redis = Redis.from_url(settings.redis_url)
    bus = RedisEventBus(redis)
    await bus.ensure_group(EventStream.DECISIONS, SERVICE_NAME)
    service = ExecutionService(broker, bus, settings.default_account_id)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    log.info("service_started", broker=settings.active_broker.value)
    try:
        while not stop_event.is_set():
            messages = await bus.read_group(
                EventStream.DECISIONS, SERVICE_NAME, consumer=f"{SERVICE_NAME}-1", block_ms=2000
            )
            for msg_id, envelope in messages:
                try:
                    if envelope.event_type == "risk.order_approved":
                        await service.handle_approved_event(envelope)
                    await bus.ack(EventStream.DECISIONS, SERVICE_NAME, msg_id)
                except Exception as exc:
                    log.exception("execution_event_failed", msg_id=msg_id, error=str(exc))
                    await bus.send_to_dlq(
                        EventStream.DECISIONS, msg_id, envelope, str(exc), SERVICE_NAME
                    )
                    await bus.ack(EventStream.DECISIONS, SERVICE_NAME, msg_id)
    finally:
        await broker.disconnect()
        await redis.aclose()
        log.info("service_stopped")


if __name__ == "__main__":
    asyncio.run(main())
