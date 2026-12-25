import asyncio

from services._worker import run_service_stub

if __name__ == "__main__":
    asyncio.run(
        run_service_stub(
            "telegram_bot_svc", "Phase 4 — Telegram alerts, inline approvals, kill-switch"
        )
    )
