import asyncio

from services._worker import run_service_stub

if __name__ == "__main__":
    asyncio.run(
        run_service_stub(
            "execution_svc", "Phase 2/6 — BrokerAdapter execution, PaperSimulator, reconciler"
        )
    )
