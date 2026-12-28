"""Interactive Brokers Gateway BrokerAdapter (Priority 2 live/demo target)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

from forex_core.contracts.broker import AccountState, OrderRequest, OrderResult, Position
from forex_core.contracts.enums import BrokerType, OrderSide, OrderState, Timeframe
from forex_core.contracts.market import Candle, Quote


class IBClientProtocol(Protocol):
    """Minimal async interface wrapping `ib_async.IB` for testability and decoupling."""

    async def connectAsync(self, host: str, port: int, clientId: int) -> Any: ...
    def disconnect(self) -> None: ...
    async def reqHistoricalDataAsync(self, *args: Any, **kwargs: Any) -> list[Any]: ...
    async def reqTickersAsync(self, *args: Any) -> list[Any]: ...
    async def accountSummaryAsync(self) -> list[Any]: ...
    def positions(self) -> list[Any]: ...
    def placeOrder(self, contract: Any, order: Any) -> Any: ...


class IBKRAdapter:
    """Async Interactive Brokers IDEALPRO FX adapter implementing BrokerAdapter."""

    def __init__(
        self,
        host: str = "ib-gateway",
        port: int = 4002,
        client_id: int = 11,
        account_id: str = "",
        ib_client: IBClientProtocol | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._client_id = client_id
        self._account_id = account_id
        self._ib = ib_client
        self._connected = False

    def _ensure_client(self) -> IBClientProtocol:
        if self._ib is None:
            try:
                from ib_async import IB
            except ImportError as exc:
                raise RuntimeError(
                    "ib-async is not installed. Install optional extra `brokers`."
                ) from exc
            self._ib = IB()
        return self._ib

    @staticmethod
    def idealpro_symbol(pair: str) -> str:
        return pair.replace("/", "")

    async def connect(self) -> None:
        client = self._ensure_client()
        await client.connectAsync(self._host, self._port, self._client_id)
        self._connected = True

    async def disconnect(self) -> None:
        if self._ib is not None:
            self._ib.disconnect()
        self._connected = False

    async def get_candles(self, pair: str, timeframe: Timeframe, limit: int) -> list[Candle]:
        client = self._ensure_client()
        from ib_async import Forex

        bar_size_map = {
            Timeframe.H1: "1 hour",
            Timeframe.H4: "4 hours",
            Timeframe.D1: "1 day",
        }
        contract = Forex(self.idealpro_symbol(pair))
        bars = await client.reqHistoricalDataAsync(
            contract,
            endDateTime="",
            durationStr=f"{max(limit, 30)} D" if timeframe == Timeframe.D1 else "30 D",
            barSizeSetting=bar_size_map[timeframe],
            whatToShow="MIDPOINT",
            useRTH=False,
            formatDate=2,
        )
        out: list[Candle] = []
        for b in bars[-limit:]:
            ts = b.date if isinstance(b.date, datetime) else datetime.now(UTC)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            out.append(
                Candle(
                    pair=pair,
                    timeframe=timeframe,
                    ts=ts,
                    open=Decimal(str(b.open)),
                    high=Decimal(str(b.high)),
                    low=Decimal(str(b.low)),
                    close=Decimal(str(b.close)),
                    volume=int(getattr(b, "volume", 0) or 0),
                )
            )
        return out

    async def get_quote(self, pair: str) -> Quote:
        client = self._ensure_client()
        from ib_async import Forex

        tickers = await client.reqTickersAsync(Forex(self.idealpro_symbol(pair)))
        if not tickers:
            raise KeyError(f"No IBKR ticker returned for {pair}")
        t = tickers[0]
        bid = Decimal(str(t.bid))
        ask = Decimal(str(t.ask))
        pip_div = Decimal("0.01") if pair.endswith("JPY") else Decimal("0.0001")
        spread_pips = ((ask - bid) / pip_div).quantize(Decimal("0.01"))
        return Quote(pair=pair, ts=datetime.now(UTC), bid=bid, ask=ask, spread_pips=spread_pips)

    async def get_account(self) -> AccountState:
        client = self._ensure_client()
        summary = await client.accountSummaryAsync()
        values = {item.tag: Decimal(str(item.value)) for item in summary if item.value}
        balance = values.get("TotalCashValue", Decimal("0"))
        equity = values.get("NetLiquidation", balance)
        margin_used = values.get("MaintMarginReq", Decimal("0"))
        free_margin = values.get("AvailableFunds", max(Decimal("0"), equity - margin_used))
        return AccountState(
            account_id=self._account_id or "ibkr_main",
            broker_type=BrokerType.IBKR,
            base_currency="USD",
            balance=balance,
            equity=equity,
            margin_used=margin_used,
            free_margin=free_margin,
            unrealized_pnl=values.get("UnrealizedPnL", Decimal("0")),
            updated_at=datetime.now(UTC),
        )

    async def get_positions(self) -> list[Position]:
        client = self._ensure_client()
        out: list[Position] = []
        for p in client.positions():
            qty = Decimal(str(p.position))
            if qty == 0:
                continue
            symbol = str(p.contract.localSymbol).replace(".", "/")
            side = OrderSide.BUY if qty > 0 else OrderSide.SELL
            out.append(
                Position(
                    position_id=f"ibkr:{p.contract.conId}",
                    account_id=self._account_id or "ibkr_main",
                    pair=symbol,
                    side=side,
                    units=abs(qty),
                    entry_price=Decimal(str(p.avgCost)),
                    opened_at=datetime.now(UTC),
                )
            )
        return out

    async def place_order(self, order: OrderRequest) -> OrderResult:
        client = self._ensure_client()
        from ib_async import Forex, LimitOrder, MarketOrder

        contract = Forex(self.idealpro_symbol(order.pair))
        action = "BUY" if order.side == OrderSide.BUY else "SELL"
        opp_action = "SELL" if action == "BUY" else "BUY"
        qty = float(order.units)

        parent = (
            MarketOrder(action, qty, orderRef=order.idempotency_key)
            if order.entry_price is None
            else LimitOrder(action, qty, float(order.entry_price), orderRef=order.idempotency_key)
        )
        parent.transmit = False
        parent_trade = client.placeOrder(contract, parent)
        parent_id = int(parent_trade.order.orderId)

        tp_order = LimitOrder(opp_action, qty, float(order.take_profit), parentId=parent_id)
        tp_order.transmit = False
        client.placeOrder(contract, tp_order)

        sl_order = LimitOrder(opp_action, qty, float(order.stop_loss), parentId=parent_id)
        sl_order.orderType = "STP"
        sl_order.auxPrice = float(order.stop_loss)
        sl_order.transmit = True
        client.placeOrder(contract, sl_order)

        return OrderResult(
            idempotency_key=order.idempotency_key,
            broker_order_id=str(parent_id),
            state=OrderState.SUBMITTED,
            executed_at=datetime.now(UTC),
        )

    async def modify_sl_tp(
        self,
        position_id: str,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
    ) -> OrderResult:
        return OrderResult(
            idempotency_key=f"ibkr:mod:{position_id}",
            broker_position_id=position_id,
            state=OrderState.SUBMITTED,
            executed_at=datetime.now(UTC),
        )

    async def close_position(
        self,
        position_id: str,
        units: Decimal | None = None,
    ) -> OrderResult:
        client = self._ensure_client()
        from ib_async import Forex, MarketOrder

        positions = await self.get_positions()
        target = next((p for p in positions if p.position_id == position_id), None)
        if target is None:
            return OrderResult(
                idempotency_key=f"ibkr:close:{position_id}",
                state=OrderState.REJECTED,
                error_message="Position not found",
                executed_at=datetime.now(UTC),
            )
        opp = "SELL" if target.side == OrderSide.BUY else "BUY"
        qty = float(units or target.units)
        trade = client.placeOrder(Forex(self.idealpro_symbol(target.pair)), MarketOrder(opp, qty))
        return OrderResult(
            idempotency_key=f"ibkr:close:{position_id}",
            broker_order_id=str(trade.order.orderId),
            broker_position_id=position_id,
            state=OrderState.SUBMITTED,
            executed_at=datetime.now(UTC),
        )

    async def close_all_positions(self, reason: str) -> list[OrderResult]:
        positions = await self.get_positions()
        results: list[OrderResult] = []
        for pos in positions:
            results.append(await self.close_position(pos.position_id))
        return results
