"""Shared worker lifecycle helper for headless microservices."""

import asyncio
import contextlib
import signal

import structlog

from forex_core.observability import configure_logging
from forex_core.settings import Settings


async def run_service_stub(service_name: str, phase: str) -> None:
    """Keep a Phase 0 service skeleton alive until SIGINT/SIGTERM."""
    settings = Settings()
    configure_logging(service_name, settings.log_level)
    log = structlog.get_logger(service_name)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    log.info("service_started", phase_target=phase, autonomy_mode=settings.autonomy_mode.value)
    await stop_event.wait()
    log.info("service_stopped")
