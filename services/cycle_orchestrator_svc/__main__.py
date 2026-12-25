import asyncio

from services._worker import run_service_stub

if __name__ == "__main__":
    asyncio.run(
        run_service_stub(
            "cycle_orchestrator_svc", "Phase 3 — CycleContext snapshotter & typed DAG coordinator"
        )
    )
