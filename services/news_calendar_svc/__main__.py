import asyncio

from services._worker import run_service_stub

if __name__ == "__main__":
    asyncio.run(
        run_service_stub(
            "news_calendar_svc", "Phase 1 — Economic calendar, headlines, blackout state machine"
        )
    )
