"""Market data, pair specifications, and economic calendar contracts."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from forex_core.contracts.enums import ImpactLevel, Timeframe


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamps must be timezone-aware UTC datetimes")
    return dt


class PairSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str = Field(..., pattern=r"^[A-Z]{3}/[A-Z]{3}$")
    base: str = Field(..., min_length=3, max_length=3)
    quote: str = Field(..., min_length=3, max_length=3)
    pip_size: Decimal = Field(..., gt=0)
    lot_step: Decimal = Field(..., gt=0)
    contract_size: Decimal = Field(default=Decimal("100000"), gt=0)
    default_spread_pips: Decimal = Field(..., ge=0)
    max_spread_pips: Decimal = Field(..., gt=0)
    commission_per_lot_usd: Decimal = Field(default=Decimal("7.0"), ge=0)
    swap_long_pips_per_day: Decimal = Decimal("0")
    swap_short_pips_per_day: Decimal = Decimal("0")
    enabled: bool = True


class PairsConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    primary_timeframe: Timeframe = Timeframe.H4
    context_timeframes: list[Timeframe] = Field(
        default_factory=lambda: [Timeframe.D1, Timeframe.H1]
    )
    pairs: list[PairSpec] = Field(..., min_length=1)

    def enabled_pairs(self) -> list[PairSpec]:
        return [pair for pair in self.pairs if pair.enabled]


class Candle(BaseModel):
    model_config = ConfigDict(frozen=True)

    pair: str
    timeframe: Timeframe
    ts: datetime
    open: Decimal = Field(..., gt=0)
    high: Decimal = Field(..., gt=0)
    low: Decimal = Field(..., gt=0)
    close: Decimal = Field(..., gt=0)
    volume: int = Field(default=0, ge=0)
    spread_pips: Decimal = Field(default=Decimal("0"), ge=0)
    indicators: dict[str, Decimal | float | str | None] = Field(default_factory=dict)

    _check_utc = field_validator("ts")(_ensure_utc)


class Quote(BaseModel):
    model_config = ConfigDict(frozen=True)

    pair: str
    ts: datetime
    bid: Decimal = Field(..., gt=0)
    ask: Decimal = Field(..., gt=0)
    spread_pips: Decimal = Field(..., ge=0)

    _check_utc = field_validator("ts")(_ensure_utc)

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")


class EconomicEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    event_uid: str
    currency: str = Field(..., min_length=3, max_length=3)
    title: str
    impact: ImpactLevel
    scheduled_at: datetime
    actual: str | None = None
    forecast: str | None = None
    previous: str | None = None

    _check_utc = field_validator("scheduled_at")(_ensure_utc)
