"""Configurable risk policy bounded by immutable hard safety ceilings."""

from datetime import time
from decimal import Decimal
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from forex_core.contracts.enums import DegradedNewsPolicy, WeekendPolicy


class RiskHardCeilings:
    """Immutable code-level ceilings that neither LLMs nor DB patches may exceed."""

    MAX_RISK_PER_TRADE_PCT: ClassVar[Decimal] = Decimal("2.0")
    MAX_NET_CURRENCY_RISK_PCT: ClassVar[Decimal] = Decimal("4.0")
    MAX_OPEN_POSITIONS: ClassVar[int] = 10
    MAX_POSITIONS_PER_PAIR: ClassVar[int] = 2
    MAX_LEVERAGE: ClassVar[Decimal] = Decimal("50.0")
    WORST_DAILY_DRAWDOWN_HALT_PCT: ClassVar[Decimal] = Decimal("-5.0")
    WORST_WEEKLY_DRAWDOWN_HALT_PCT: ClassVar[Decimal] = Decimal("-10.0")
    MIN_RISK_REWARD_RATIO: ClassVar[Decimal] = Decimal("1.0")
    MAX_SPREAD_MULTIPLIER: ClassVar[Decimal] = Decimal("4.0")
    MIN_NEWS_BLACKOUT_MIN: ClassVar[int] = 5


class RiskConfig(BaseModel):
    """Versioned risk configuration enforced by the deterministic Risk Engine."""

    model_config = ConfigDict(frozen=True)

    version: str = "v1.0.0"

    risk_per_trade_pct: Decimal = Field(default=Decimal("0.5"), gt=0)
    max_net_currency_risk_pct: Decimal = Field(default=Decimal("1.5"), gt=0)
    max_open_positions: int = Field(default=4, ge=1)
    max_positions_per_pair: int = Field(default=1, ge=1)
    max_leverage: Decimal = Field(default=Decimal("30.0"), gt=0)

    daily_drawdown_halt_pct: Decimal = Field(default=Decimal("-2.0"), lt=0)
    weekly_drawdown_halt_pct: Decimal = Field(default=Decimal("-5.0"), lt=0)

    min_risk_reward_ratio: Decimal = Field(default=Decimal("1.5"), gt=0)
    max_spread_multiplier: Decimal = Field(default=Decimal("2.0"), gt=0)

    news_blackout_before_min: int = Field(default=30, ge=0)
    news_blackout_after_min: int = Field(default=30, ge=0)
    degraded_news_policy: DegradedNewsPolicy = DegradedNewsPolicy.SKIP_TRADE

    entry_window_start_utc: time = time(7, 0)
    entry_window_end_utc: time = time(20, 0)
    friday_no_new_entries_utc: time = time(19, 0)
    weekend_policy: WeekendPolicy = WeekendPolicy.HOLD_WITH_SL

    max_daily_llm_cost_usd: Decimal = Field(default=Decimal("10.00"), gt=0)
    approval_ttl_min: int = Field(default=15, ge=1, le=240)

    @model_validator(mode="after")
    def enforce_hard_ceilings(self) -> "RiskConfig":
        ceil = RiskHardCeilings
        errors: list[str] = []

        if self.risk_per_trade_pct > ceil.MAX_RISK_PER_TRADE_PCT:
            errors.append(
                f"risk_per_trade_pct ({self.risk_per_trade_pct}) exceeds hard ceiling "
                f"({ceil.MAX_RISK_PER_TRADE_PCT})"
            )
        if self.max_net_currency_risk_pct > ceil.MAX_NET_CURRENCY_RISK_PCT:
            errors.append(
                f"max_net_currency_risk_pct ({self.max_net_currency_risk_pct}) exceeds "
                f"hard ceiling ({ceil.MAX_NET_CURRENCY_RISK_PCT})"
            )
        if self.max_open_positions > ceil.MAX_OPEN_POSITIONS:
            errors.append(
                f"max_open_positions ({self.max_open_positions}) exceeds hard ceiling "
                f"({ceil.MAX_OPEN_POSITIONS})"
            )
        if self.max_positions_per_pair > ceil.MAX_POSITIONS_PER_PAIR:
            errors.append(
                f"max_positions_per_pair ({self.max_positions_per_pair}) exceeds hard ceiling "
                f"({ceil.MAX_POSITIONS_PER_PAIR})"
            )
        if self.max_leverage > ceil.MAX_LEVERAGE:
            errors.append(
                f"max_leverage ({self.max_leverage}) exceeds hard ceiling ({ceil.MAX_LEVERAGE})"
            )
        if self.daily_drawdown_halt_pct < ceil.WORST_DAILY_DRAWDOWN_HALT_PCT:
            errors.append(
                f"daily_drawdown_halt_pct ({self.daily_drawdown_halt_pct}) breaches hard floor "
                f"({ceil.WORST_DAILY_DRAWDOWN_HALT_PCT})"
            )
        if self.weekly_drawdown_halt_pct < ceil.WORST_WEEKLY_DRAWDOWN_HALT_PCT:
            errors.append(
                f"weekly_drawdown_halt_pct ({self.weekly_drawdown_halt_pct}) breaches hard floor "
                f"({ceil.WORST_WEEKLY_DRAWDOWN_HALT_PCT})"
            )
        if self.weekly_drawdown_halt_pct >= self.daily_drawdown_halt_pct:
            errors.append("weekly_drawdown_halt_pct must be stricter than daily_drawdown_halt_pct")
        if self.min_risk_reward_ratio < ceil.MIN_RISK_REWARD_RATIO:
            errors.append(
                f"min_risk_reward_ratio ({self.min_risk_reward_ratio}) below hard floor "
                f"({ceil.MIN_RISK_REWARD_RATIO})"
            )
        if self.max_spread_multiplier > ceil.MAX_SPREAD_MULTIPLIER:
            errors.append(
                f"max_spread_multiplier ({self.max_spread_multiplier}) exceeds hard ceiling "
                f"({ceil.MAX_SPREAD_MULTIPLIER})"
            )
        if self.news_blackout_before_min < ceil.MIN_NEWS_BLACKOUT_MIN:
            errors.append(
                f"news_blackout_before_min ({self.news_blackout_before_min}) below hard floor "
                f"({ceil.MIN_NEWS_BLACKOUT_MIN})"
            )
        if self.news_blackout_after_min < ceil.MIN_NEWS_BLACKOUT_MIN:
            errors.append(
                f"news_blackout_after_min ({self.news_blackout_after_min}) below hard floor "
                f"({ceil.MIN_NEWS_BLACKOUT_MIN})"
            )
        if self.entry_window_start_utc >= self.entry_window_end_utc:
            errors.append("entry_window_start_utc must be earlier than entry_window_end_utc")

        if errors:
            raise ValueError("; ".join(errors))
        return self
