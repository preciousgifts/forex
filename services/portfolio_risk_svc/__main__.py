import asyncio

from services._worker import run_service_stub

if __name__ == "__main__":
    asyncio.run(
        run_service_stub(
            "portfolio_risk_svc", "Phase 2/3 — Portfolio Manager & deterministic Risk Engine gate"
        )
    )
