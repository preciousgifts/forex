"""Broker adapter request/response models and account state schemas."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from forex_core.contracts.enums import BrokerType, OrderSide, OrderState, OrderType


class AccountState(BaseModel):
    model_config = ConfigDict(frozen=True)

    account_id: str
    broker_type: BrokerType
    base_currency: str = "USD"
    balance: Decimal
    equity: Decimal
    margin_used: Decimal = Decimal("0")
    free_margin: Decimal = Decimal("0")
    unrealized_pnl: Decimal = Decimal("0")
    realized_daily_pnl: Decimal = Decimal("0")
    realized_weekly_pnl: Decimal = Decimal("0")
    daily_drawdown_pct: Decimal = Decimal("0")
    weekly_drawdown_pct: Decimal = Decimal("0")
    updated_at: datetime


class Position(BaseModel):
    model_config = ConfigDict(frozen=True)

    position_id: str
    account_id: str
    pair: str
    side: OrderSide
    units: Decimal = Field(..., gt=0)
    entry_price: Decimal = Field(..., gt=0)
    current_price: Decimal | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    unrealized_pnl: Decimal = Decimal("0")
    swap_total: Decimal = Decimal("0")
    opened_at: datetime


class OrderRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    idempotency_key: str
    account_id: str
    risk_decision_id: str
    pair: str
    side: OrderSide
    order_type: OrderType = OrderType.MARKET
    units: Decimal = Field(..., gt=0)
    entry_price: Decimal | None = None
    stop_loss: Decimal = Field(..., gt=0)
    take_profit: Decimal = Field(..., gt=0)
    comment: str = ""


class OrderResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    idempotency_key: str
    broker_order_id: str | None = None
    broker_position_id: str | None = None
    state: OrderState
    fill_price: Decimal | None = None
    spread_pips: Decimal | None = None
    slippage_pips: Decimal | None = None
    commission: Decimal = Decimal("0")
    error_message: str | None = None
    executed_at: datetime
