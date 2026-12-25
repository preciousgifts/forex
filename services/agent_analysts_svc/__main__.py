import asyncio

from services._worker import run_service_stub

if __name__ == "__main__":
    asyncio.run(
        run_service_stub(
            "agent_analysts_svc", "Phase 3 — Market, Trend, and Forex News Analyst runners"
        )
    )
