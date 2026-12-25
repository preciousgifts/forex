"""Shared enumerations across contracts, events, risk engine, and DB models."""

from enum import StrEnum


class AutonomyMode(StrEnum):
    BACKTEST = "backtest"
    PAPER_AUTO = "paper_auto"
    LIVE_SEMI_AUTO = "live_semi_auto"
    LIVE_AUTO = "live_auto"


class BrokerType(StrEnum):
    PAPER = "paper"
    CTRADER = "ctrader"
    IBKR = "ibkr"
    MT5 = "mt5"


class Timeframe(StrEnum):
    H1 = "H1"
    H4 = "H4"
    D1 = "D1"


class TradeDirection(StrEnum):
    LONG = "long"
    SHORT = "short"
    NEUTRAL = "neutral"


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"


class OrderState(StrEnum):
    CREATED = "created"
    PENDING_SUBMIT = "pending_submit"
    SUBMITTED = "submitted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"


class MarketRegime(StrEnum):
    TRENDING_UP = "trending_up"
    TRENDING_DOWN = "trending_down"
    RANGING = "ranging"
    HIGH_VOL_CHOP = "high_vol_chop"
    ILLIQUID = "illiquid"


class VolatilityState(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    ELEVATED = "elevated"
    EXTREME = "extreme"


class SetupType(StrEnum):
    PULLBACK = "pullback"
    BREAKOUT = "breakout"
    CONTINUATION = "continuation"
    REVERSAL = "reversal"
    NONE = "none"


class ImpactLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class BlackoutStatus(StrEnum):
    CLEAR = "clear"
    CAUTION = "caution"
    BLACKOUT = "blackout"


class PortfolioAction(StrEnum):
    NO_TRADE = "no_trade"
    OPEN = "open"
    MANAGE = "manage"


class PositionManagementAction(StrEnum):
    HOLD = "hold"
    TIGHTEN_SL = "tighten_sl"
    PARTIAL_CLOSE = "partial_close"
    CLOSE = "close"


class RiskDecisionStatus(StrEnum):
    APPROVED = "approved"
    RESIZED = "resized"
    REJECTED = "rejected"


class AgentName(StrEnum):
    MARKET_ANALYST = "market_analyst"
    TREND_ANALYST = "trend_analyst"
    NEWS_ANALYST = "news_analyst"
    PORTFOLIO_MANAGER = "portfolio_manager"
    PERFORMANCE_ANALYST = "performance_analyst"


class LLMProvider(StrEnum):
    GEMINI = "gemini"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    OPENAI_COMPAT = "openai_compat"


class CycleStatus(StrEnum):
    STARTED = "started"
    ANALYSTS_RUNNING = "analysts_running"
    READY_FOR_PM = "ready_for_pm"
    DECIDED = "decided"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    FAILED = "failed"


class ProposalStatus(StrEnum):
    PENDING_REVIEW = "pending_review"
    BACKTESTING = "backtesting"
    APPROVED = "approved"
    REJECTED = "rejected"
    PROMOTED = "promoted"


class DegradedNewsPolicy(StrEnum):
    SKIP_TRADE = "skip_trade"
    ALLOW_WITH_BLACKOUT_ONLY = "allow_with_blackout_only"


class WeekendPolicy(StrEnum):
    HOLD_WITH_SL = "hold_with_sl"
    FLATTEN_FRIDAY = "flatten_friday"


class EventStream(StrEnum):
    MARKET = "stream:market"
    NEWS = "stream:news"
    CYCLES = "stream:cycles"
    DECISIONS = "stream:decisions"
    EXECUTION = "stream:execution"
    PERFORMANCE = "stream:performance"
    DLQ = "stream:dlq"
