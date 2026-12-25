import asyncio

from services._worker import run_service_stub

if __name__ == "__main__":
    asyncio.run(
        run_service_stub(
            "market_data_svc", "Phase 1 — OHLCV, live quotes, indicators, candle-close events"
        )
    )
