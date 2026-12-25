"""Deterministic quantitative performance, attribution, and calibration analytics."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from forex_core.brokers.paper import ClosedTradeRecord
from forex_core.contracts.agents import RiskDecision


def classify_session(ts: datetime) -> str:
    """Map UTC timestamp into major forex trading sessions."""
    hour = ts.astimezone(UTC).hour
    if 12 <= hour < 16:
        return "overlap"
    if 7 <= hour < 12:
        return "london"
    if 16 <= hour < 21:
        return "ny"
    return "asian"


def _compute_r_multiple(trade: ClosedTradeRecord) -> float | None:
    if trade.stop_loss is None or trade.units <= 0:
        return None
    sl_dist = abs(float(trade.entry_price) - float(trade.stop_loss))
    if sl_dist <= 0:
        return None
    move = (
        float(trade.exit_price) - float(trade.entry_price)
        if trade.side.value == "buy"
        else float(trade.entry_price) - float(trade.exit_price)
    )
    return round(move / sl_dist, 3)


def compute_performance_metrics(
    trades: Sequence[ClosedTradeRecord],
    starting_equity: Decimal = Decimal("10000"),
) -> dict[str, Any]:
    """Compute core trading performance metrics from closed trades."""
    total = len(trades)
    if total == 0:
        return {
            "total_trades": 0,
            "win_rate_pct": 0.0,
            "profit_factor": 0.0,
            "expectancy_r": 0.0,
            "total_pnl": 0.0,
            "total_swap": 0.0,
            "total_commission": 0.0,
            "max_drawdown_pct": 0.0,
        }

    wins = [t for t in trades if t.realized_pnl > 0]
    losses = [t for t in trades if t.realized_pnl <= 0]
    gross_profit = sum((float(t.realized_pnl) for t in wins), 0.0)
    gross_loss = abs(sum((float(t.realized_pnl) for t in losses), 0.0))
    profit_factor = round(gross_profit / gross_loss, 3) if gross_loss > 0 else 999.0

    r_values = [r for r in (_compute_r_multiple(t) for t in trades) if r is not None]
    expectancy_r = round(sum(r_values) / len(r_values), 3) if r_values else 0.0

    # Equity curve max drawdown
    equity = float(starting_equity)
    peak = equity
    max_dd_pct = 0.0
    for trade in sorted(trades, key=lambda t: t.closed_at):
        equity += float(trade.realized_pnl)
        peak = max(peak, equity)
        if peak > 0:
            dd = ((equity - peak) / peak) * 100.0
            max_dd_pct = min(max_dd_pct, dd)

    return {
        "total_trades": total,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round((len(wins) / total) * 100.0, 2),
        "profit_factor": profit_factor,
        "expectancy_r": expectancy_r,
        "total_pnl": round(sum((float(t.realized_pnl) for t in trades), 0.0), 2),
        "total_swap": round(sum((float(t.swap_total) for t in trades), 0.0), 2),
        "total_commission": round(sum((float(t.commission_total) for t in trades), 0.0), 2),
        "max_drawdown_pct": round(max_dd_pct, 2),
    }


def compute_attribution(trades: Sequence[ClosedTradeRecord]) -> dict[str, Any]:
    """Slice P&L and win rate by pair, side, session, and close reason."""
    by_pair: dict[str, dict[str, Any]] = defaultdict(lambda: {"trades": 0, "wins": 0, "pnl": 0.0})
    by_session: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"trades": 0, "wins": 0, "pnl": 0.0}
    )
    by_reason: dict[str, int] = defaultdict(int)

    for trade in trades:
        is_win = 1 if trade.realized_pnl > 0 else 0
        pnl = float(trade.realized_pnl)
        session = classify_session(trade.opened_at)

        p_bucket = by_pair[trade.pair]
        p_bucket["trades"] += 1
        p_bucket["wins"] += is_win
        p_bucket["pnl"] = round(p_bucket["pnl"] + pnl, 2)

        s_bucket = by_session[session]
        s_bucket["trades"] += 1
        s_bucket["wins"] += is_win
        s_bucket["pnl"] = round(s_bucket["pnl"] + pnl, 2)

        by_reason[trade.reason] += 1

    return {
        "by_pair": dict(by_pair),
        "by_session": dict(by_session),
        "by_close_reason": dict(by_reason),
    }


def compute_missed_opportunity_audit(
    rejected_decisions: Sequence[RiskDecision],
) -> dict[str, Any]:
    """Count rejections grouped by failed deterministic risk guardrail."""
    counts: dict[str, int] = defaultdict(int)
    for decision in rejected_decisions:
        failed = [rc.rule for rc in decision.rule_checks if not rc.passed]
        if not failed:
            counts["unknown"] += 1
        else:
            for rule in failed:
                counts[rule] += 1
    return {
        "total_rejected": len(rejected_decisions),
        "by_rule": dict(counts),
    }


def compute_conviction_calibration(
    samples: Sequence[tuple[float, Decimal]],
) -> dict[str, dict[str, Any]]:
    """Bucket (conviction, realized_pnl) pairs to measure agent confidence calibration."""
    buckets: dict[str, dict[str, Any]] = {
        "low_0.0_0.5": {"trades": 0, "wins": 0, "pnl": 0.0},
        "mid_0.5_0.7": {"trades": 0, "wins": 0, "pnl": 0.0},
        "high_0.7_1.0": {"trades": 0, "wins": 0, "pnl": 0.0},
    }
    for conv, pnl in samples:
        key = "low_0.0_0.5" if conv < 0.5 else "mid_0.5_0.7" if conv < 0.7 else "high_0.7_1.0"
        b = buckets[key]
        b["trades"] += 1
        b["wins"] += 1 if pnl > 0 else 0
        b["pnl"] = round(b["pnl"] + float(pnl), 2)
    return buckets
