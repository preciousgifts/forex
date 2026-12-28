"""cTrader Open API BrokerAdapter (Priority 1 live/demo target)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from forex_core.contracts.broker import AccountState, OrderRequest, OrderResult, Position
from forex_core.contracts.enums import BrokerType, OrderSide, OrderState, Timeframe
from forex_core.contracts.market import Candle, Quote


class CTraderAdapter:
    """Async cTrader Open API adapter implementing the BrokerAdapter protocol."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        access_token: str,
        account_id: str,
        env: str = "demo",
        base_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._access_token = access_token
        self._account_id = account_id
        self._env = env
        default_url = (
            "https://demo.ctraderapi.com/v2" if env == "demo" else "https://live.ctraderapi.com/v2"
        )
        self._base_url = (base_url or default_url).rstrip("/")
        self._http = http_client or httpx.AsyncClient(timeout=20.0)
        self._owns_client = http_client is None
        self._connected = False

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
            "X-Account-Id": self._account_id,
        }

    @staticmethod
    def _normalize_symbol(pair: str) -> str:
        return pair.replace("/", "")

    @staticmethod
    def units_to_ctrader_volume(units: Decimal) -> int:
        """cTrader represents volume in cents of base unit (1 unit = 100)."""
        return int((units * Decimal("100")).to_integral_value())

    async def refresh_access_token(self, refresh_token: str) -> str:
        resp = await self._http.post(
            "https://openapi.ctrader.com/apps/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        self._access_token = str(data["accessToken"])
        return self._access_token

    async def connect(self) -> None:
        if not self._access_token or not self._account_id:
            raise ValueError("cTrader access_token and account_id are required")
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False
        if self._owns_client:
            await self._http.aclose()

    async def get_candles(self, pair: str, timeframe: Timeframe, limit: int) -> list[Candle]:
        sym = self._normalize_symbol(pair)
        resp = await self._http.get(
            f"{self._base_url}/accounts/{self._account_id}/candles",
            headers=self._headers(),
            params={"symbol": sym, "period": timeframe.value, "count": limit},
        )
        resp.raise_for_status()
        items = resp.json().get("candles", [])
        return [
            Candle(
                pair=pair,
                timeframe=timeframe,
                ts=datetime.fromisoformat(item["ts"]),
                open=Decimal(str(item["open"])),
                high=Decimal(str(item["high"])),
                low=Decimal(str(item["low"])),
                close=Decimal(str(item["close"])),
                volume=int(item.get("volume", 0)),
                spread_pips=Decimal(str(item.get("spread_pips", "0"))),
            )
            for item in items
        ]

    async def get_quote(self, pair: str) -> Quote:
        sym = self._normalize_symbol(pair)
        resp = await self._http.get(
            f"{self._base_url}/accounts/{self._account_id}/quotes/{sym}",
            headers=self._headers(),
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
        resp = await self._http.get(
            f"{self._base_url}/accounts/{self._account_id}",
            headers=self._headers(),
        )
        resp.raise_for_status()
        d = resp.json()
        return AccountState(
            account_id=self._account_id,
            broker_type=BrokerType.CTRADER,
            base_currency=str(d.get("depositCurrency", "USD")),
            balance=Decimal(str(d["balance"])),
            equity=Decimal(str(d["equity"])),
            margin_used=Decimal(str(d.get("marginUsed", "0"))),
            free_margin=Decimal(str(d.get("freeMargin", "0"))),
            unrealized_pnl=Decimal(str(d.get("unrealizedPnl", "0"))),
            updated_at=datetime.now(UTC),
        )

    async def get_positions(self) -> list[Position]:
        resp = await self._http.get(
            f"{self._base_url}/accounts/{self._account_id}/positions",
            headers=self._headers(),
        )
        resp.raise_for_status()
        items = resp.json().get("positions", [])
        return [
            Position(
                position_id=str(p["positionId"]),
                account_id=self._account_id,
                pair=str(p["pair"]),
                side=OrderSide(str(p["side"]).lower()),
                units=Decimal(str(p["volume"])) / Decimal("100"),
                entry_price=Decimal(str(p["entryPrice"])),
                current_price=Decimal(str(p["currentPrice"]))
                if p.get("currentPrice") is not None
                else None,
                stop_loss=Decimal(str(p["stopLoss"])) if p.get("stopLoss") is not None else None,
                take_profit=Decimal(str(p["takeProfit"]))
                if p.get("takeProfit") is not None
                else None,
                unrealized_pnl=Decimal(str(p.get("unrealizedPnl", "0"))),
                swap_total=Decimal(str(p.get("swap", "0"))),
                opened_at=datetime.fromisoformat(p["openedAt"]),
            )
            for p in items
        ]

    async def place_order(self, order: OrderRequest) -> OrderResult:
        payload: dict[str, Any] = {
            "clientOrderId": order.idempotency_key,
            "symbol": self._normalize_symbol(order.pair),
            "tradeSide": "BUY" if order.side == OrderSide.BUY else "SELL",
            "orderType": order.order_type.value.upper(),
            "volume": self.units_to_ctrader_volume(order.units),
            "stopLoss": str(order.stop_loss),
            "takeProfit": str(order.take_profit),
            "comment": order.comment or order.risk_decision_id,
        }
        if order.entry_price is not None:
            payload["limitPrice"] = str(order.entry_price)

        resp = await self._http.post(
            f"{self._base_url}/accounts/{self._account_id}/orders",
            headers=self._headers(),
            json=payload,
        )
        resp.raise_for_status()
        d = resp.json()
        return OrderResult(
            idempotency_key=order.idempotency_key,
            broker_order_id=str(d.get("orderId", "")),
            broker_position_id=str(d.get("positionId", "")),
            state=OrderState(str(d.get("state", "filled")).lower()),
            fill_price=Decimal(str(d["fillPrice"])) if d.get("fillPrice") is not None else None,
            spread_pips=Decimal(str(d["spreadPips"])) if d.get("spreadPips") is not None else None,
            slippage_pips=Decimal(str(d["slippagePips"]))
            if d.get("slippagePips") is not None
            else None,
            commission=Decimal(str(d.get("commission", "0"))),
            executed_at=datetime.now(UTC),
        )

    async def modify_sl_tp(
        self,
        position_id: str,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
    ) -> OrderResult:
        body: dict[str, Any] = {}
        if stop_loss is not None:
            body["stopLoss"] = str(stop_loss)
        if take_profit is not None:
            body["takeProfit"] = str(take_profit)
        resp = await self._http.patch(
            f"{self._base_url}/accounts/{self._account_id}/positions/{position_id}",
            headers=self._headers(),
            json=body,
        )
        resp.raise_for_status()
        return OrderResult(
            idempotency_key=f"mod:{position_id}",
            broker_position_id=position_id,
            state=OrderState.FILLED,
            executed_at=datetime.now(UTC),
        )

    async def close_position(
        self,
        position_id: str,
        units: Decimal | None = None,
    ) -> OrderResult:
        body: dict[str, Any] = {}
        if units is not None:
            body["volume"] = self.units_to_ctrader_volume(units)
        resp = await self._http.post(
            f"{self._base_url}/accounts/{self._account_id}/positions/{position_id}/close",
            headers=self._headers(),
            json=body,
        )
        resp.raise_for_status()
        d = resp.json()
        return OrderResult(
            idempotency_key=f"close:{position_id}",
            broker_position_id=position_id,
            state=OrderState.FILLED,
            fill_price=Decimal(str(d["fillPrice"])) if d.get("fillPrice") is not None else None,
            executed_at=datetime.now(UTC),
        )

    async def close_all_positions(self, reason: str) -> list[OrderResult]:
        positions = await self.get_positions()
        results: list[OrderResult] = []
        for pos in positions:
            results.append(await self.close_position(pos.position_id))
        return results
