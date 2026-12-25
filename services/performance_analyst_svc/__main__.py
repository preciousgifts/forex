import asyncio

from services._worker import run_service_stub

if __name__ == "__main__":
    asyncio.run(
        run_service_stub(
            "performance_analyst_svc", "Phase 3 — Daily/Weekly reviews, attribution, replay sandbox"
        )
    )
