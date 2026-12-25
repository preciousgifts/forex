"""Typed Pydantic v2 contracts for all 5 AI agents and the deterministic risk gate."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from forex_core.contracts.enums import (
    BlackoutStatus,
    MarketRegime,
    OrderType,
    PortfolioAction,
    PositionManagementAction,
    ProposalStatus,
    RiskDecisionStatus,
    SetupType,
    Timeframe,
    TradeDirection,
    VolatilityState,
)
from forex_core.contracts.market import EconomicEvent


class PriceZone(BaseModel):
    model_config = ConfigDict(frozen=True)

    low: Decimal = Field(..., gt=0)
    high: Decimal = Field(..., gt=0)


class MarketRegimeReport(BaseModel):
    """Output contract for Agent 1: Market Analyst."""

    model_config = ConfigDict(frozen=True)

    pair: str
    timeframe: Timeframe
    as_of: datetime
    regime: MarketRegime
    volatility_state: VolatilityState
    spread_quality: str = Field(..., description="tight | normal | wide | abnormal")
    support_levels: list[Decimal] = Field(default_factory=list)
    resistance_levels: list[Decimal] = Field(default_factory=list)
    intermarket_bias: str = Field(..., description="Concise DXY/yields/risk-sentiment summary")
    tradeability_score: int = Field(..., ge=0, le=100)
    summary: str
    evidence_refs: list[str] = Field(default_factory=list)


class MTFAlignment(BaseModel):
    model_config = ConfigDict(frozen=True)

    d1: TradeDirection
    h4: TradeDirection
    h1: TradeDirection


class TrendHypothesis(BaseModel):
    """Output contract for Agent 2: Trend Analyst."""

    model_config = ConfigDict(frozen=True)

    pair: str
    as_of: datetime
    direction: TradeDirection
    mtf_alignment: MTFAlignment
    setup_type: SetupType = SetupType.NONE
    entry_zone: PriceZone | None = None
    invalidation_sl: Decimal | None = Field(default=None, gt=0)
    tp1: Decimal | None = Field(default=None, gt=0)
    tp2: Decimal | None = Field(default=None, gt=0)
    expected_rr: Decimal | None = Field(default=None, gt=0)
    conviction: float = Field(..., ge=0.0, le=1.0)
    expires_at: datetime
    summary: str
    evidence_refs: list[str] = Field(default_factory=list)


class NewsMacroReport(BaseModel):
    """Output contract for Agent 3: Forex News Analyst."""

    model_config = ConfigDict(frozen=True)

    as_of: datetime
    affected_currencies: list[str]
    blackout_status: BlackoutStatus
    upcoming_events: list[EconomicEvent] = Field(default_factory=list)
    central_bank_bias: dict[str, str] = Field(default_factory=dict)
    sentiment_score: float = Field(..., ge=-1.0, le=1.0)
    narrative_summary: str
    degraded: bool = False
    evidence_refs: list[str] = Field(default_factory=list)


class TradeIntent(BaseModel):
    model_config = ConfigDict(frozen=True)

    pair: str
    direction: TradeDirection
    order_type: OrderType = OrderType.MARKET
    entry_price: Decimal = Field(..., gt=0)
    stop_loss: Decimal = Field(..., gt=0)
    take_profit: Decimal = Field(..., gt=0)
    target_risk_pct: Decimal = Field(..., gt=0)
    priority: int = Field(default=1, ge=1, le=5)
    rationale: str
    dissent_notes: list[str] = Field(default_factory=list)
    confidence: float = Field(..., ge=0.0, le=1.0)


class PositionAction(BaseModel):
    model_config = ConfigDict(frozen=True)

    position_id: str
    pair: str
    action: PositionManagementAction
    new_stop_loss: Decimal | None = Field(default=None, gt=0)
    close_fraction: Decimal | None = Field(default=None, gt=0, le=1)
    rationale: str


class PortfolioProposal(BaseModel):
    """Output contract for Agent 4: Portfolio Manager."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    as_of: datetime
    action: PortfolioAction
    intents: list[TradeIntent] = Field(default_factory=list)
    position_actions: list[PositionAction] = Field(default_factory=list)
    no_trade_reason: str | None = None
    correlation_notes: str = ""
    degraded_news_context: bool = False


class RuleCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    rule: str
    passed: bool
    actual: str
    limit: str
    note: str = ""


class RiskDecision(BaseModel):
    """Non-LLM output contract from the deterministic Risk Engine."""

    model_config = ConfigDict(frozen=True)

    proposal_id: str
    run_id: str
    pair: str
    status: RiskDecisionStatus
    approved_units: Decimal = Field(default=Decimal("0"), ge=0)
    computed_risk_pct: Decimal = Field(default=Decimal("0"), ge=0)
    rule_checks: list[RuleCheckResult] = Field(default_factory=list)
    rejection_reason: str | None = None
    decided_at: datetime


class ImprovementProposal(BaseModel):
    """Versioned improvement candidate produced by Agent 5 (requires human approval)."""

    model_config = ConfigDict(frozen=True)

    proposal_id: str
    target_scope: str = Field(..., description="prompt | risk_config | filter | session | llm")
    hypothesis: str
    expected_impact: str
    diff_patch: dict[str, Any]
    backtest_metrics: dict[str, Any] = Field(default_factory=dict)
    status: ProposalStatus = ProposalStatus.PENDING_REVIEW


class PerformanceReview(BaseModel):
    """Output contract for Agent 5: Performance Analyst."""

    model_config = ConfigDict(frozen=True)

    period_type: str = Field(..., pattern=r"^(daily|weekly)$")
    period_start: datetime
    period_end: datetime
    metrics: dict[str, Any]
    attribution: dict[str, Any]
    calibration: dict[str, Any]
    missed_opportunity_audit: dict[str, Any] = Field(default_factory=dict)
    summary_md: str
    proposals: list[ImprovementProposal] = Field(default_factory=list)
