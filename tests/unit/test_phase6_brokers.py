"""Phase 6 tests: cTrader, MT5 Bridge, IBKR adapters, and broker factory."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from forex_core.brokers import (
    CTraderAdapter,
    IBKRAdapter,
    MT5BridgeAdapter,
    PaperSimulatorAdapter,
    create_broker_adapter,
)
from forex_core.config_loader import load_pairs_config
from forex_core.contracts import OrderRequest
from forex_core.contracts.enums import BrokerType, OrderSide, OrderState
from forex_core.settings import Settings

CONFIG_DIR = Path(__file__).resolve().parents[2] / "configs"


def test_broker_factory_selects_configured_adapter() -> None:
    specs = {p.symbol: p for p in load_pairs_config(CONFIG_DIR).pairs}
    assert isinstance(
        create_broker_adapter(Settings(active_broker=BrokerType.PAPER), specs),
        PaperSimulatorAdapter,
    )
    assert isinstance(
        create_broker_adapter(Settings(active_broker=BrokerType.CTRADER), specs),
        CTraderAdapter,
    )
    assert isinstance(
        create_broker_adapter(Settings(active_broker=BrokerType.IBKR), specs),
        IBKRAdapter,
    )
    assert isinstance(
        create_broker_adapter(Settings(active_broker=BrokerType.MT5), specs),
        MT5BridgeAdapter,
    )


async def test_ctrader_adapter_account_positions_and_order_flow() -> None:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC).isoformat()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/accounts/ct_123"):
            return httpx.Response(
                200,
                json={"depositCurrency": "USD", "balance": "10000", "equity": "10050"},
            )
        if request.method == "GET" and path.endswith("/positions"):
            return httpx.Response(
                200,
                json={
                    "positions": [
                        {
                            "positionId": "pos_1",
                            "pair": "EUR/USD",
                            "side": "BUY",
                            "volume": 1000000,  # 10,000 units in cents
                            "entryPrice": "1.0800",
                            "openedAt": now,
                        }
                    ]
                },
            )
        if request.method == "POST" and path.endswith("/orders"):
            body = json.loads(request.content.decode("utf-8"))
            assert body["volume"] == 1000000
            return httpx.Response(
                200,
                json={
                    "orderId": "ord_9",
                    "positionId": "pos_9",
                    "state": "filled",
                    "fillPrice": "1.0802",
                },
            )
        if request.method == "POST" and path.endswith("/close"):
            return httpx.Response(200, json={"fillPrice": "1.0850"})
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = CTraderAdapter("cid", "csec", "tok", "ct_123", http_client=http)
    await adapter.connect()
    try:
        acc = await adapter.get_account()
        assert acc.broker_type == BrokerType.CTRADER
        assert acc.equity == Decimal("10050")

        res = await adapter.place_order(
            OrderRequest(
                idempotency_key="k1",
                account_id="ct_123",
                risk_decision_id="rd1",
                pair="EUR/USD",
                side=OrderSide.BUY,
                units=Decimal("10000"),
                stop_loss=Decimal("1.0750"),
                take_profit=Decimal("1.0900"),
            )
        )
        assert res.state == OrderState.FILLED
        assert res.fill_price == Decimal("1.0802")

        closed = await adapter.close_all_positions("e2e")
        assert len(closed) == 1
        assert closed[0].fill_price == Decimal("1.0850")
    finally:
        await adapter.disconnect()


async def test_mt5_bridge_adapter_flow() -> None:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC).isoformat()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-API-Key") == "secret_key"
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/account":
            return httpx.Response(200, json={"currency": "USD", "balance": 5000, "equity": 5025})
        if path == "/positions":
            return httpx.Response(
                200,
                json={
                    "positions": [
                        {
                            "ticket": 42,
                            "pair": "EUR/USD",
                            "side": "buy",
                            "lots": 0.1,
                            "price_open": 1.08,
                            "opened_at": now,
                        }
                    ]
                },
            )
        if path == "/orders":
            return httpx.Response(
                200, json={"order": 77, "deal": 78, "price": 1.0801, "state": "filled"}
            )
        if path == "/positions/close-all":
            return httpx.Response(200, json={"closed": [{"ticket": 42}]})
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = MT5BridgeAdapter("http://mt5-bridge:8090", "secret_key", http_client=http)
    await adapter.connect()
    try:
        acc = await adapter.get_account()
        assert acc.broker_type == BrokerType.MT5
        pos = await adapter.get_positions()
        assert pos[0].units == Decimal("10000.0")
        res = await adapter.place_order(
            OrderRequest(
                idempotency_key="mt5_k1",
                account_id="mt5_main",
                risk_decision_id="rd2",
                pair="EUR/USD",
                side=OrderSide.BUY,
                units=Decimal("10000"),
                stop_loss=Decimal("1.0750"),
                take_profit=Decimal("1.0900"),
            )
        )
        assert res.broker_order_id == "77"
        flat = await adapter.close_all_positions("kill")
        assert len(flat) == 1
    finally:
        await adapter.disconnect()


async def test_ibkr_adapter_account_and_positions() -> None:
    class FakeIBClient:
        async def connectAsync(self, host: str, port: int, clientId: int) -> None:
            return None

        def disconnect(self) -> None:
            return None

        async def reqHistoricalDataAsync(self, *args: Any, **kwargs: Any) -> list[Any]:
            return []

        async def reqTickersAsync(self, *args: Any) -> list[Any]:
            return []

        async def accountSummaryAsync(self) -> list[Any]:
            return [
                SimpleNamespace(tag="TotalCashValue", value="25000"),
                SimpleNamespace(tag="NetLiquidation", value="25100"),
            ]

        def positions(self) -> list[Any]:
            return [
                SimpleNamespace(
                    position=10000,
                    avgCost=1.081,
                    contract=SimpleNamespace(conId=12087792, localSymbol="EUR.USD"),
                )
            ]

        def placeOrder(self, contract: Any, order: Any) -> Any:
            return SimpleNamespace(order=SimpleNamespace(orderId=1))

    adapter = IBKRAdapter(ib_client=FakeIBClient(), account_id="DU12345")
    await adapter.connect()
    acc = await adapter.get_account()
    assert acc.broker_type == BrokerType.IBKR
    assert acc.equity == Decimal("25100")
    pos = await adapter.get_positions()
    assert len(pos) == 1
    assert pos[0].pair == "EUR/USD"
    await adapter.disconnect()
