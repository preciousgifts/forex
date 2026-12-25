"""Realistic paper-trading BrokerAdapter modeling bid/ask, slippage, commission, swap, and OCO."""

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from forex_core.contracts.broker import AccountState, OrderRequest, OrderResult, Position
from forex_core.contracts.enums import BrokerType, OrderSide, OrderState, Timeframe
from forex_core.contracts.market import Candle, PairSpec, Quote
from forex_core.risk.sizing import quote_to_account_rate


class ClosedTradeRecord(BaseModel):
    """Completed trade emitted when a position closes via SL, TP, manual close, or kill-switch."""

    model_config = ConfigDict(frozen=True)

    position_id: str
    account_id: str
    pair: str
    side: OrderSide
    units: Decimal
    entry_price: Decimal
    exit_price: Decimal
    stop_loss: Decimal | None
    take_profit: Decimal | None
    realized_pnl: Decimal
    swap_total: Decimal
    commission_total: Decimal
    reason: str
    opened_at: datetime
    closed_at: datetime


class _InternalPosition:
    def __init__(
        self,
        position_id: str,
        account_id: str,
        pair: str,
        side: OrderSide,
        units: Decimal,
        entry_price: Decimal,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
        commission_paid: Decimal,
        opened_at: datetime,
    ) -> None:
        self.position_id = position_id
        self.account_id = account_id
        self.pair = pair
        self.side = side
        self.units = units
        self.entry_price = entry_price
        self.current_price = entry_price
        self.stop_loss = stop_loss
        self.take_profit = take_profit
        self.unrealized_pnl = Decimal("0")
        self.swap_total = Decimal("0")
        self.commission_total = commission_paid
        self.opened_at = opened_at

    def to_contract(self) -> Position:
        return Position(
            position_id=self.position_id,
            account_id=self.account_id,
            pair=self.pair,
            side=self.side,
            units=self.units,
            entry_price=self.entry_price,
            current_price=self.current_price,
            stop_loss=self.stop_loss,
            take_profit=self.take_profit,
            unrealized_pnl=self.unrealized_pnl,
            swap_total=self.swap_total,
            opened_at=self.opened_at,
        )


class PaperSimulatorAdapter:
    """In-memory realistic forex simulator conforming to the BrokerAdapter protocol."""

    def __init__(
        self,
        account_id: str,
        pair_specs: Mapping[str, PairSpec],
        initial_balance: Decimal = Decimal("10000"),
        base_currency: str = "USD",
        leverage: Decimal = Decimal("30"),
        base_slippage_pips: Decimal = Decimal("0.2"),
    ) -> None:
        self._account_id = account_id
        self._pair_specs = dict(pair_specs)
        self._base_currency = base_currency
        self._leverage = leverage
        self._base_slippage_pips = base_slippage_pips

        self._balance = initial_balance
        self._day_start_equity = initial_balance
        self._week_start_equity = initial_balance
        self._realized_daily_pnl = Decimal("0")
        self._realized_weekly_pnl = Decimal("0")
        self._connected = False

        self._quotes: dict[str, Quote] = {}
        self._candles: dict[tuple[str, Timeframe], list[Candle]] = {}
        self._positions: dict[str, _InternalPosition] = {}
        self._orders_by_key: dict[str, OrderResult] = {}
        self._closed_trades: list[ClosedTradeRecord] = []
        self._last_rollover_date: str | None = None

    @property
    def closed_trades(self) -> list[ClosedTradeRecord]:
        return list(self._closed_trades)

    async def connect(self) -> None:
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False

    def reset_daily(self) -> None:
        self._day_start_equity = self._compute_equity()
        self._realized_daily_pnl = Decimal("0")

    def reset_weekly(self) -> None:
        self._week_start_equity = self._compute_equity()
        self._realized_weekly_pnl = Decimal("0")

    def _pair_spec(self, pair: str) -> PairSpec:
        spec = self._pair_specs.get(pair)
        if spec is None:
            raise ValueError(f"Unknown pair: {pair}")
        return spec

    def _pnl_in_account(
        self,
        pair_spec: PairSpec,
        side: OrderSide,
        units: Decimal,
        entry_price: Decimal,
        exit_price: Decimal,
    ) -> Decimal:
        diff = (exit_price - entry_price) if side == OrderSide.BUY else (entry_price - exit_price)
        rate = quote_to_account_rate(pair_spec, exit_price, account_currency=self._base_currency)
        return (diff * units * rate).quantize(Decimal("0.01"))

    def _margin_used(self) -> Decimal:
        total = Decimal("0")
        for pos in self._positions.values():
            spec = self._pair_spec(pos.pair)
            rate = quote_to_account_rate(
                spec, pos.current_price, account_currency=self._base_currency
            )
            base_to_acct = (
                Decimal("1")
                if spec.base.upper() == self._base_currency
                else pos.current_price * rate
            )
            notional = pos.units * base_to_acct
            total += notional / self._leverage
        return total.quantize(Decimal("0.01"))

    def _compute_unrealized(self) -> Decimal:
        return sum((p.unrealized_pnl for p in self._positions.values()), Decimal("0"))

    def _compute_equity(self) -> Decimal:
        return (self._balance + self._compute_unrealized()).quantize(Decimal("0.01"))

    def _mark_to_market(self, pos: _InternalPosition, quote: Quote) -> None:
        spec = self._pair_spec(pos.pair)
        exit_px = quote.bid if pos.side == OrderSide.BUY else quote.ask
        pos.current_price = exit_px
        pos.unrealized_pnl = self._pnl_in_account(
            spec, pos.side, pos.units, pos.entry_price, exit_px
        )

    def _close_internal(
        self,
        position_id: str,
        exit_price: Decimal,
        reason: str,
        closed_at: datetime,
        units_to_close: Decimal | None = None,
    ) -> ClosedTradeRecord:
        pos = self._positions[position_id]
        spec = self._pair_spec(pos.pair)
        close_units = pos.units if units_to_close is None else min(pos.units, units_to_close)

        gross_pnl = self._pnl_in_account(spec, pos.side, close_units, pos.entry_price, exit_price)
        lots = close_units / spec.contract_size
        exit_commission = (spec.commission_per_lot_usd * lots * Decimal("0.5")).quantize(
            Decimal("0.01")
        )
        net_pnl = gross_pnl - exit_commission

        self._balance = (self._balance + net_pnl).quantize(Decimal("0.01"))
        self._realized_daily_pnl = (self._realized_daily_pnl + net_pnl).quantize(Decimal("0.01"))
        self._realized_weekly_pnl = (self._realized_weekly_pnl + net_pnl).quantize(Decimal("0.01"))

        record = ClosedTradeRecord(
            position_id=pos.position_id,
            account_id=pos.account_id,
            pair=pos.pair,
            side=pos.side,
            units=close_units,
            entry_price=pos.entry_price,
            exit_price=exit_price,
            stop_loss=pos.stop_loss,
            take_profit=pos.take_profit,
            realized_pnl=net_pnl,
            swap_total=pos.swap_total,
            commission_total=pos.commission_total + exit_commission,
            reason=reason,
            opened_at=pos.opened_at,
            closed_at=closed_at,
        )
        self._closed_trades.append(record)

        remaining = pos.units - close_units
        if remaining <= 0:
            del self._positions[position_id]
        else:
            pos.units = remaining
            pos.commission_total += exit_commission
        return record

    def _apply_rollover_swap_if_due(self, ts: datetime) -> None:
        utc_ts = ts.astimezone(UTC)
        date_key = utc_ts.strftime("%Y-%m-%d")
        if utc_ts.hour < 21 or self._last_rollover_date == date_key:
            return
        self._last_rollover_date = date_key
        # Forex triple-swap rollover occurs on Wednesday (weekday == 2)
        multiplier = Decimal("3") if utc_ts.weekday() == 2 else Decimal("1")
        for pos in self._positions.values():
            spec = self._pair_spec(pos.pair)
            swap_pips = (
                spec.swap_long_pips_per_day
                if pos.side == OrderSide.BUY
                else spec.swap_short_pips_per_day
            )
            rate = quote_to_account_rate(
                spec, pos.current_price, account_currency=self._base_currency
            )
            swap_value = (swap_pips * spec.pip_size * pos.units * rate * multiplier).quantize(
                Decimal("0.01")
            )
            pos.swap_total += swap_value
            self._balance = (self._balance + swap_value).quantize(Decimal("0.01"))
            self._realized_daily_pnl = (self._realized_daily_pnl + swap_value).quantize(
                Decimal("0.01")
            )
            self._realized_weekly_pnl = (self._realized_weekly_pnl + swap_value).quantize(
                Decimal("0.01")
            )

    def on_quote(self, quote: Quote) -> list[ClosedTradeRecord]:
        """Update live bid/ask quote, apply swap if due, mark-to-market, and trigger OCO SL/TP."""
        self._quotes[quote.pair] = quote
        self._apply_rollover_swap_if_due(quote.ts)
        spec = self._pair_spec(quote.pair)
        slip = self._base_slippage_pips * spec.pip_size
        closed: list[ClosedTradeRecord] = []

        for pid, pos in list(self._positions.items()):
            if pos.pair != quote.pair:
                continue
            self._mark_to_market(pos, quote)
            if pos.side == OrderSide.BUY:
                if pos.stop_loss is not None and quote.bid <= pos.stop_loss:
                    closed.append(
                        self._close_internal(pid, quote.bid - slip, "stop_loss", quote.ts)
                    )
                elif pos.take_profit is not None and quote.bid >= pos.take_profit:
                    closed.append(self._close_internal(pid, quote.bid, "take_profit", quote.ts))
            else:
                if pos.stop_loss is not None and quote.ask >= pos.stop_loss:
                    closed.append(
                        self._close_internal(pid, quote.ask + slip, "stop_loss", quote.ts)
                    )
                elif pos.take_profit is not None and quote.ask <= pos.take_profit:
                    closed.append(self._close_internal(pid, quote.ask, "take_profit", quote.ts))
        return closed

    def on_candle(self, candle: Candle) -> list[ClosedTradeRecord]:
        """Feed an OHLC candle into simulator history and evaluate conservative intrabar OCO."""
        key = (candle.pair, candle.timeframe)
        self._candles.setdefault(key, []).append(candle)
        spec = self._pair_spec(candle.pair)
        half_spread = (candle.spread_pips * spec.pip_size) / Decimal("2")
        quote = Quote(
            pair=candle.pair,
            ts=candle.ts,
            bid=candle.close - half_spread,
            ask=candle.close + half_spread,
            spread_pips=candle.spread_pips,
        )
        self._quotes[candle.pair] = quote
        self._apply_rollover_swap_if_due(candle.ts)
        slip = self._base_slippage_pips * spec.pip_size
        closed: list[ClosedTradeRecord] = []

        for pid, pos in list(self._positions.items()):
            if pos.pair != candle.pair:
                continue
            # Conservative replay order: check SL before TP if both touched in same bar
            if pos.side == OrderSide.BUY:
                if pos.stop_loss is not None and candle.low - half_spread <= pos.stop_loss:
                    closed.append(
                        self._close_internal(pid, pos.stop_loss - slip, "stop_loss", candle.ts)
                    )
                elif pos.take_profit is not None and candle.high - half_spread >= pos.take_profit:
                    closed.append(
                        self._close_internal(pid, pos.take_profit, "take_profit", candle.ts)
                    )
                else:
                    self._mark_to_market(pos, quote)
            else:
                if pos.stop_loss is not None and candle.high + half_spread >= pos.stop_loss:
                    closed.append(
                        self._close_internal(pid, pos.stop_loss + slip, "stop_loss", candle.ts)
                    )
                elif pos.take_profit is not None and candle.low + half_spread <= pos.take_profit:
                    closed.append(
                        self._close_internal(pid, pos.take_profit, "take_profit", candle.ts)
                    )
                else:
                    self._mark_to_market(pos, quote)
        return closed

    async def get_candles(self, pair: str, timeframe: Timeframe, limit: int) -> list[Candle]:
        return self._candles.get((pair, timeframe), [])[-limit:]

    async def get_quote(self, pair: str) -> Quote:
        if pair not in self._quotes:
            raise KeyError(f"No quote available yet for {pair}")
        return self._quotes[pair]

    async def get_account(self) -> AccountState:
        equity = self._compute_equity()
        margin = self._margin_used()
        daily_dd = (
            ((equity - self._day_start_equity) / self._day_start_equity * Decimal("100")).quantize(
                Decimal("0.01")
            )
            if self._day_start_equity > 0
            else Decimal("0")
        )
        weekly_dd = (
            (
                (equity - self._week_start_equity) / self._week_start_equity * Decimal("100")
            ).quantize(Decimal("0.01"))
            if self._week_start_equity > 0
            else Decimal("0")
        )
        return AccountState(
            account_id=self._account_id,
            broker_type=BrokerType.PAPER,
            base_currency=self._base_currency,
            balance=self._balance,
            equity=equity,
            margin_used=margin,
            free_margin=max(Decimal("0"), equity - margin),
            unrealized_pnl=self._compute_unrealized(),
            realized_daily_pnl=self._realized_daily_pnl,
            realized_weekly_pnl=self._realized_weekly_pnl,
            daily_drawdown_pct=daily_dd,
            weekly_drawdown_pct=weekly_dd,
            updated_at=datetime.now(UTC),
        )

    async def get_positions(self) -> list[Position]:
        return [pos.to_contract() for pos in self._positions.values()]

    async def place_order(self, order: OrderRequest) -> OrderResult:
        if order.idempotency_key in self._orders_by_key:
            return self._orders_by_key[order.idempotency_key]

        quote = self._quotes.get(order.pair)
        now = quote.ts if quote is not None else datetime.now(UTC)
        if quote is None:
            result = OrderResult(
                idempotency_key=order.idempotency_key,
                state=OrderState.REJECTED,
                error_message=f"No quote available for {order.pair}",
                executed_at=now,
            )
            self._orders_by_key[order.idempotency_key] = result
            return result

        spec = self._pair_spec(order.pair)
        slip = self._base_slippage_pips * spec.pip_size
        fill_price = (quote.ask + slip) if order.side == OrderSide.BUY else (quote.bid - slip)
        lots = order.units / spec.contract_size
        entry_commission = (spec.commission_per_lot_usd * lots * Decimal("0.5")).quantize(
            Decimal("0.01")
        )
        self._balance = (self._balance - entry_commission).quantize(Decimal("0.01"))
        self._realized_daily_pnl = (self._realized_daily_pnl - entry_commission).quantize(
            Decimal("0.01")
        )
        self._realized_weekly_pnl = (self._realized_weekly_pnl - entry_commission).quantize(
            Decimal("0.01")
        )

        pos_id = f"paper_pos_{uuid4().hex[:12]}"
        order_id = f"paper_ord_{uuid4().hex[:12]}"
        pos = _InternalPosition(
            position_id=pos_id,
            account_id=order.account_id,
            pair=order.pair,
            side=order.side,
            units=order.units,
            entry_price=fill_price,
            stop_loss=order.stop_loss,
            take_profit=order.take_profit,
            commission_paid=entry_commission,
            opened_at=now,
        )
        self._mark_to_market(pos, quote)
        self._positions[pos_id] = pos

        result = OrderResult(
            idempotency_key=order.idempotency_key,
            broker_order_id=order_id,
            broker_position_id=pos_id,
            state=OrderState.FILLED,
            fill_price=fill_price,
            spread_pips=quote.spread_pips,
            slippage_pips=self._base_slippage_pips,
            commission=entry_commission,
            executed_at=now,
        )
        self._orders_by_key[order.idempotency_key] = result
        return result

    async def modify_sl_tp(
        self,
        position_id: str,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
    ) -> OrderResult:
        pos = self._positions.get(position_id)
        now = datetime.now(UTC)
        if pos is None:
            return OrderResult(
                idempotency_key=f"mod:{position_id}:missing",
                state=OrderState.REJECTED,
                error_message=f"Position {position_id} not found",
                executed_at=now,
            )
        if stop_loss is not None:
            pos.stop_loss = stop_loss
        if take_profit is not None:
            pos.take_profit = take_profit
        return OrderResult(
            idempotency_key=f"mod:{position_id}:{now.timestamp()}",
            broker_position_id=position_id,
            state=OrderState.FILLED,
            executed_at=now,
        )

    async def close_position(
        self,
        position_id: str,
        units: Decimal | None = None,
    ) -> OrderResult:
        pos = self._positions.get(position_id)
        now = datetime.now(UTC)
        if pos is None:
            return OrderResult(
                idempotency_key=f"close:{position_id}:missing",
                state=OrderState.REJECTED,
                error_message=f"Position {position_id} not found",
                executed_at=now,
            )
        quote = self._quotes.get(pos.pair)
        exit_ts = quote.ts if quote is not None else now
        exit_px = (
            (quote.bid if pos.side == OrderSide.BUY else quote.ask)
            if quote is not None
            else pos.current_price
        )
        rec = self._close_internal(
            position_id, exit_px, "manual_close", exit_ts, units_to_close=units
        )
        return OrderResult(
            idempotency_key=f"close:{position_id}:{exit_ts.isoformat()}",
            broker_position_id=position_id,
            state=OrderState.FILLED,
            fill_price=rec.exit_price,
            executed_at=exit_ts,
        )

    async def close_all_positions(self, reason: str) -> list[OrderResult]:
        results: list[OrderResult] = []
        for pid in list(self._positions.keys()):
            pos = self._positions[pid]
            quote = self._quotes.get(pos.pair)
            exit_ts = quote.ts if quote is not None else datetime.now(UTC)
            exit_px = (
                (quote.bid if pos.side == OrderSide.BUY else quote.ask)
                if quote is not None
                else pos.current_price
            )
            rec = self._close_internal(pid, exit_px, reason, exit_ts)
            results.append(
                OrderResult(
                    idempotency_key=f"flatten:{pid}:{reason}",
                    broker_position_id=pid,
                    state=OrderState.FILLED,
                    fill_price=rec.exit_price,
                    executed_at=exit_ts,
                )
            )
        return results
