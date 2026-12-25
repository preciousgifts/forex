"""Pure deterministic technical indicator engine (zero external C dependencies).

All inputs are chronological (oldest candle first). Indicator outputs are computed
outside LLMs so analysts consume verified structured facts.
"""

from collections.abc import Sequence
from decimal import Decimal
from statistics import median

from forex_core.contracts.market import Candle, PairSpec


def _to_float_list(values: Sequence[Decimal | float]) -> list[float]:
    return [float(v) for v in values]


def ema(values: Sequence[Decimal | float], period: int) -> list[float | None]:
    """Compute standard Exponential Moving Average (seeded with first SMA)."""
    if period <= 0:
        raise ValueError("EMA period must be > 0")
    data = _to_float_list(values)
    out: list[float | None] = [None] * len(data)
    if len(data) < period:
        return out

    multiplier = 2.0 / (period + 1)
    prev = sum(data[:period]) / period
    out[period - 1] = prev
    for idx in range(period, len(data)):
        prev = (data[idx] - prev) * multiplier + prev
        out[idx] = prev
    return out


def rsi(closes: Sequence[Decimal | float], period: int = 14) -> list[float | None]:
    """Compute Wilder's Relative Strength Index (0..100)."""
    if period <= 0:
        raise ValueError("RSI period must be > 0")
    data = _to_float_list(closes)
    out: list[float | None] = [None] * len(data)
    if len(data) <= period:
        return out

    gains: list[float] = []
    losses: list[float] = []
    for idx in range(1, period + 1):
        delta = data[idx] - data[idx - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    out[period] = 100.0 if avg_loss == 0.0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))

    for idx in range(period + 1, len(data)):
        delta = data[idx] - data[idx - 1]
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss == 0.0:
            out[idx] = 100.0
        else:
            rs = avg_gain / avg_loss
            out[idx] = 100.0 - (100.0 / (1.0 + rs))
    return out


def _true_ranges(candles: Sequence[Candle]) -> list[float]:
    trs: list[float] = []
    for idx, candle in enumerate(candles):
        high = float(candle.high)
        low = float(candle.low)
        if idx == 0:
            trs.append(high - low)
        else:
            prev_close = float(candles[idx - 1].close)
            trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    return trs


def atr(candles: Sequence[Candle], period: int = 14) -> list[float | None]:
    """Compute Wilder's Average True Range."""
    if period <= 0:
        raise ValueError("ATR period must be > 0")
    out: list[float | None] = [None] * len(candles)
    if len(candles) < period:
        return out

    trs = _true_ranges(candles)
    prev = sum(trs[:period]) / period
    out[period - 1] = prev
    for idx in range(period, len(trs)):
        prev = (prev * (period - 1) + trs[idx]) / period
        out[idx] = prev
    return out


def adx(
    candles: Sequence[Candle], period: int = 14
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """Compute Wilder's ADX, +DI, and -DI series."""
    if period <= 0:
        raise ValueError("ADX period must be > 0")
    n = len(candles)
    adx_out: list[float | None] = [None] * n
    plus_di_out: list[float | None] = [None] * n
    minus_di_out: list[float | None] = [None] * n
    if n < period * 2:
        return adx_out, plus_di_out, minus_di_out

    trs = _true_ranges(candles)
    plus_dm: list[float] = [0.0]
    minus_dm: list[float] = [0.0]
    for idx in range(1, n):
        up_move = float(candles[idx].high) - float(candles[idx - 1].high)
        down_move = float(candles[idx - 1].low) - float(candles[idx].low)
        plus_dm.append(up_move if (up_move > down_move and up_move > 0.0) else 0.0)
        minus_dm.append(down_move if (down_move > up_move and down_move > 0.0) else 0.0)

    smooth_tr = sum(trs[1 : period + 1])
    smooth_plus = sum(plus_dm[1 : period + 1])
    smooth_minus = sum(minus_dm[1 : period + 1])

    dx_values: list[tuple[int, float]] = []
    for idx in range(period, n):
        if idx > period:
            smooth_tr = smooth_tr - (smooth_tr / period) + trs[idx]
            smooth_plus = smooth_plus - (smooth_plus / period) + plus_dm[idx]
            smooth_minus = smooth_minus - (smooth_minus / period) + minus_dm[idx]

        plus_di = 0.0 if smooth_tr == 0.0 else 100.0 * (smooth_plus / smooth_tr)
        minus_di = 0.0 if smooth_tr == 0.0 else 100.0 * (smooth_minus / smooth_tr)
        plus_di_out[idx] = plus_di
        minus_di_out[idx] = minus_di

        di_sum = plus_di + minus_di
        dx = 0.0 if di_sum == 0.0 else 100.0 * abs(plus_di - minus_di) / di_sum
        dx_values.append((idx, dx))

    if len(dx_values) >= period:
        seed_slice = dx_values[:period]
        prev_adx = sum(val for _, val in seed_slice) / period
        adx_out[seed_slice[-1][0]] = prev_adx
        for idx, dx in dx_values[period:]:
            prev_adx = (prev_adx * (period - 1) + dx) / period
            adx_out[idx] = prev_adx

    return adx_out, plus_di_out, minus_di_out


def rolling_median_spread(spreads: Sequence[Decimal | float], window: int = 48) -> float | None:
    """Return rolling median spread over the last `window` observations."""
    if not spreads:
        return None
    sample = _to_float_list(spreads[-window:])
    return float(median(sample))


def _cluster_levels(levels: list[float], tolerance: float) -> list[float]:
    if not levels:
        return []
    sorted_levels = sorted(levels)
    clusters: list[list[float]] = [[sorted_levels[0]]]
    for price in sorted_levels[1:]:
        cluster_avg = sum(clusters[-1]) / len(clusters[-1])
        if abs(price - cluster_avg) <= tolerance:
            clusters[-1].append(price)
        else:
            clusters.append([price])
    return [round(sum(c) / len(c), 6) for c in clusters]


def support_resistance_levels(
    candles: Sequence[Candle],
    pip_size: Decimal,
    lookback: int = 60,
    swing_window: int = 2,
    cluster_tolerance_pips: float = 12.0,
    max_levels_per_side: int = 3,
) -> tuple[list[float], list[float]]:
    """Detect clustered swing support and resistance relative to latest close."""
    recent = candles[-lookback:]
    if len(recent) < swing_window * 2 + 1:
        return [], []

    swing_highs: list[float] = []
    swing_lows: list[float] = []
    for idx in range(swing_window, len(recent) - swing_window):
        high = float(recent[idx].high)
        low = float(recent[idx].low)
        neighbors = list(range(idx - swing_window, idx)) + list(
            range(idx + 1, idx + swing_window + 1)
        )
        if all(high >= float(recent[j].high) for j in neighbors):
            swing_highs.append(high)
        if all(low <= float(recent[j].low) for j in neighbors):
            swing_lows.append(low)

    tolerance = float(pip_size) * cluster_tolerance_pips
    current_close = float(recent[-1].close)

    supports = [lvl for lvl in _cluster_levels(swing_lows, tolerance) if lvl <= current_close]
    resistances = [lvl for lvl in _cluster_levels(swing_highs, tolerance) if lvl >= current_close]
    # Closest levels first for analyst ergonomics
    supports_sorted = sorted(supports, key=lambda x: current_close - x)[:max_levels_per_side]
    resistances_sorted = sorted(resistances, key=lambda x: x - current_close)[:max_levels_per_side]
    return supports_sorted, resistances_sorted


def _round_opt(value: float | None, digits: int = 6) -> float | None:
    return None if value is None else round(value, digits)


def compute_indicator_snapshot(
    candles: Sequence[Candle],
    pair_spec: PairSpec,
) -> dict[str, Decimal | float | str | None]:
    """Compute a complete JSON-safe deterministic indicator snapshot for the latest bar."""
    if not candles:
        return {}

    closes = [c.close for c in candles]
    spreads = [c.spread_pips for c in candles]
    pip = float(pair_spec.pip_size)

    ema20_val = ema(closes, 20)[-1]
    ema50_val = ema(closes, 50)[-1]
    ema200_val = ema(closes, 200)[-1]
    rsi14_val = rsi(closes, 14)[-1]
    atr_series = atr(candles, 14)
    atr14_val = atr_series[-1]
    adx_s, plus_di_s, minus_di_s = adx(candles, 14)
    adx14_val = adx_s[-1]
    plus_di_val = plus_di_s[-1]
    minus_di_val = minus_di_s[-1]
    median_spread = rolling_median_spread(spreads, window=48)

    supports, resistances = support_resistance_levels(candles, pair_spec.pip_size)

    # Simple deterministic trend bias label from EMA alignment
    trend_bias = "neutral"
    if ema20_val is not None and ema50_val is not None:
        if ema20_val > ema50_val and (ema200_val is None or ema50_val >= ema200_val):
            trend_bias = "bullish"
        elif ema20_val < ema50_val and (ema200_val is None or ema50_val <= ema200_val):
            trend_bias = "bearish"

    atr_values = [v for v in atr_series[-48:] if v is not None]
    volatility_ratio: float | None = None
    if atr14_val is not None and atr_values:
        baseline_atr = median(atr_values)
        if baseline_atr > 0:
            volatility_ratio = round(atr14_val / baseline_atr, 3)

    return {
        "ema_20": _round_opt(ema20_val, 6),
        "ema_50": _round_opt(ema50_val, 6),
        "ema_200": _round_opt(ema200_val, 6),
        "rsi_14": _round_opt(rsi14_val, 2),
        "atr_14": _round_opt(atr14_val, 6),
        "atr_14_pips": None if atr14_val is None else round(atr14_val / pip, 2),
        "adx_14": _round_opt(adx14_val, 2),
        "plus_di_14": _round_opt(plus_di_val, 2),
        "minus_di_14": _round_opt(minus_di_val, 2),
        "median_spread_pips": _round_opt(median_spread, 3),
        "volatility_ratio": volatility_ratio,
        "trend_bias": trend_bias,
        "nearest_support": supports[0] if supports else None,
        "nearest_resistance": resistances[0] if resistances else None,
        "support_levels": ",".join(str(x) for x in supports) if supports else None,
        "resistance_levels": ",".join(str(x) for x in resistances) if resistances else None,
    }
