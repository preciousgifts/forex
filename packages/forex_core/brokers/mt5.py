"""MT5 Bridge client adapter (Priority 3 — talks to isolated Windows/Wine MT5 host)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from forex_core.contracts.broker import AccountState, OrderRequest, OrderResult, Position
from forex_core.contracts.enums import BrokerType, OrderSide, OrderState, Timeframe
from forex_core.contracts.market import Candle, Quote


class MT5BridgeAdapter:
    """Async client calling the isolated MT5 Windows/Wine REST bridge."""

    def __init__(
        self,
        bridge_url: str,
        api_key: str,
        account_id: str = "mt5_main",
        symbol_suffix: str = "",
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = bridge_url.rstrip("/")
        self._api_key = api_key
        self._account_id = account_id
        self._suffix = symbol_suffix
        self._http = http_client or httpx.AsyncClient(timeout=20.0)
        self._owns_client = http_client is None
        self._connected = False

    def _headers(self) -> dict[str, str]:
        return {"X-API-Key": self._api_key, "Content-Type": "application/json"}

    def _broker_symbol(self, pair: str) -> str:
        return f"{pair.replace('/', '')}{self._suffix}"

    async def connect(self) -> None:
        resp = await self._http.get(f"{self._url}/health", headers=self._headers())
        resp.raise_for_status()
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False
        if self._owns_client:
            await self._http.aclose()

    async def get_candles(self, pair: str, timeframe: Timeframe, limit: int) -> list[Candle]:
        resp = await self._http.get(
            f"{self._url}/candles",
            headers=self._headers(),
            params={
                "symbol": self._broker_symbol(pair),
                "timeframe": timeframe.value,
                "limit": limit,
            },
        )
        resp.raise_for_status()
        return [
            Candle(
                pair=pair,
                timeframe=timeframe,
                ts=datetime.fromisoformat(c["ts"]),
                open=Decimal(str(c["open"])),
                high=Decimal(str(c["high"])),
                low=Decimal(str(c["low"])),
                close=Decimal(str(c["close"])),
                volume=int(c.get("volume", 0)),
                spread_pips=Decimal(str(c.get("spread_pips", "0"))),
            )
            for c in resp.json().get("candles", [])
        ]

    async def get_quote(self, pair: str) -> Quote:
        resp = await self._http.get(
            f"{self._url}/quote",
            headers=self._headers(),
            params={"symbol": self._broker_symbol(pair)},
        )
        resp.raise_for_status()
        d = resp.json()
        return Quote(
            pair=pair,
            ts=datetime.fromisoformat(d["ts"]),
            bid=Decimal(str(d["bid"])),
            ask=Decimal(str(d["ask"])),
            spread_pips=Decimal(str(d["spread_pips"])),
        )

    async def get_account(self) -> AccountState:
        resp = await self._http.get(f"{self._url}/account", headers=self._headers())
        resp.raise_for_status()
        d = resp.json()
        return AccountState(
            account_id=self._account_id,
            broker_type=BrokerType.MT5,
            base_currency=str(d.get("currency", "USD")),
            balance=Decimal(str(d["balance"])),
            equity=Decimal(str(d["equity"])),
            margin_used=Decimal(str(d.get("margin", "0"))),
            free_margin=Decimal(str(d.get("margin_free", "0"))),
            unrealized_pnl=Decimal(str(d.get("profit", "0"))),
            updated_at=datetime.now(UTC),
        )

    async def get_positions(self) -> list[Position]:
        resp = await self._http.get(f"{self._url}/positions", headers=self._headers())
        resp.raise_for_status()
        return [
            Position(
                position_id=str(p["ticket"]),
                account_id=self._account_id,
                pair=str(p["pair"]),
                side=OrderSide(str(p["side"]).lower()),
                units=Decimal(str(p["lots"])) * Decimal("100000"),
                entry_price=Decimal(str(p["price_open"])),
                current_price=Decimal(str(p["price_current"]))
                if p.get("price_current") is not None
                else None,
                stop_loss=Decimal(str(p["sl"])) if p.get("sl") else None,
                take_profit=Decimal(str(p["tp"])) if p.get("tp") else None,
                unrealized_pnl=Decimal(str(p.get("profit", "0"))),
                swap_total=Decimal(str(p.get("swap", "0"))),
                opened_at=datetime.fromisoformat(p["opened_at"]),
            )
            for p in resp.json().get("positions", [])
        ]

    async def place_order(self, order: OrderRequest) -> OrderResult:
        lots = float((order.units / Decimal("100000")).quantize(Decimal("0.01")))
        body: dict[str, Any] = {
            "idempotency_key": order.idempotency_key,
            "symbol": self._broker_symbol(order.pair),
            "side": order.side.value,
            "order_type": order.order_type.value,
            "lots": lots,
            "sl": float(order.stop_loss),
            "tp": float(order.take_profit),
            "comment": order.risk_decision_id,
        }
        if order.entry_price is not None:
            body["price"] = float(order.entry_price)

        resp = await self._http.post(f"{self._url}/orders", headers=self._headers(), json=body)
        resp.raise_for_status()
        d = resp.json()
        return OrderResult(
            idempotency_key=order.idempotency_key,
            broker_order_id=str(d.get("order", "")),
            broker_position_id=str(d.get("deal", d.get("order", ""))),
            state=OrderState(str(d.get("state", "filled")).lower()),
            fill_price=Decimal(str(d["price"])) if d.get("price") is not None else None,
            executed_at=datetime.now(UTC),
        )

    async def modify_sl_tp(
        self,
        position_id: str,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
    ) -> OrderResult:
        resp = await self._http.patch(
            f"{self._url}/positions/{position_id}/sltp",
            headers=self._headers(),
            json={
                "sl": float(stop_loss) if stop_loss is not None else None,
                "tp": float(take_profit) if take_profit is not None else None,
            },
        )
        resp.raise_for_status()
        return OrderResult(
            idempotency_key=f"mt5:mod:{position_id}",
            broker_position_id=position_id,
            state=OrderState.FILLED,
            executed_at=datetime.now(UTC),
        )

    async def close_position(
        self,
        position_id: str,
        units: Decimal | None = None,
    ) -> OrderResult:
        lots = (
            float((units / Decimal("100000")).quantize(Decimal("0.01")))
            if units is not None
            else None
        )
        resp = await self._http.post(
            f"{self._url}/positions/{position_id}/close",
            headers=self._headers(),
            json={"lots": lots},
        )
        resp.raise_for_status()
        d = resp.json()
        return OrderResult(
            idempotency_key=f"mt5:close:{position_id}",
            broker_position_id=position_id,
            state=OrderState.FILLED,
            fill_price=Decimal(str(d["price"])) if d.get("price") is not None else None,
            executed_at=datetime.now(UTC),
        )

    async def close_all_positions(self, reason: str) -> list[OrderResult]:
        resp = await self._http.post(
            f"{self._url}/positions/close-all",
            headers=self._headers(),
            json={"reason": reason},
        )
        resp.raise_for_status()
        return [
            OrderResult(
                idempotency_key=f"mt5:flatten:{item.get('ticket', '')}",
                broker_position_id=str(item.get("ticket", "")),
                state=OrderState.FILLED,
                executed_at=datetime.now(UTC),
            )
            for item in resp.json().get("closed", [])
        ]
