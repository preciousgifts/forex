"""Exact Decimal position sizing and correlated currency exposure calculations."""

from collections.abc import Mapping, Sequence
from decimal import ROUND_DOWN, Decimal

from forex_core.contracts.broker import Position
from forex_core.contracts.enums import OrderSide
from forex_core.contracts.market import PairSpec


def quote_to_account_rate(
    pair_spec: PairSpec,
    entry_price: Decimal,
    account_currency: str = "USD",
    fx_rates: Mapping[str, Decimal] | None = None,
) -> Decimal:
    """Convert 1 unit of quote currency into account currency."""
    acct = account_currency.upper()
    quote = pair_spec.quote.upper()
    base = pair_spec.base.upper()

    if quote == acct:
        return Decimal("1")
    if base == acct and entry_price > 0:
        return Decimal("1") / entry_price

    if fx_rates:
        direct_key = f"{quote}/{acct}"
        inverse_key = f"{acct}/{quote}"
        if direct_key in fx_rates and fx_rates[direct_key] > 0:
            return fx_rates[direct_key]
        if inverse_key in fx_rates and fx_rates[inverse_key] > 0:
            return Decimal("1") / fx_rates[inverse_key]

    raise ValueError(
        f"Cannot convert quote currency {quote} to account currency {acct} "
        f"for {pair_spec.symbol}; provide fx_rates."
    )


def calculate_position_units(
    equity: Decimal,
    target_risk_pct: Decimal,
    entry_price: Decimal,
    stop_loss: Decimal,
    pair_spec: PairSpec,
    quote_to_acct_rate: Decimal,
    free_margin: Decimal,
    max_leverage: Decimal,
    base_to_acct_rate: Decimal | None = None,
) -> tuple[Decimal, Decimal]:
    """Compute exact lot-step-floored position units and actual risk percent.

    Formula:
        units = floor((equity * risk_pct/100) / (|entry - sl| * quote_to_acct_rate))
    clamped by available free_margin * max_leverage.
    """
    sl_distance = abs(entry_price - stop_loss)
    if equity <= 0 or target_risk_pct <= 0 or sl_distance <= 0 or quote_to_acct_rate <= 0:
        return Decimal("0"), Decimal("0")

    risk_amount = equity * (target_risk_pct / Decimal("100"))
    loss_per_unit_acct = sl_distance * quote_to_acct_rate
    raw_units = risk_amount / loss_per_unit_acct

    # Margin cap in base units
    if base_to_acct_rate is None:
        base_to_acct_rate = (
            entry_price * quote_to_acct_rate if pair_spec.base.upper() != "USD" else Decimal("1")
        )
    if free_margin > 0 and max_leverage > 0 and base_to_acct_rate > 0:
        max_notional_acct = free_margin * max_leverage
        max_units_by_margin = max_notional_acct / base_to_acct_rate
        raw_units = min(raw_units, max_units_by_margin)
    else:
        return Decimal("0"), Decimal("0")

    step = pair_spec.lot_step
    steps = (raw_units / step).to_integral_value(rounding=ROUND_DOWN)
    units = steps * step
    if units < step:
        return Decimal("0"), Decimal("0")

    actual_risk_acct = units * loss_per_unit_acct
    actual_risk_pct = ((actual_risk_acct / equity) * Decimal("100")).quantize(Decimal("0.0001"))
    return units, actual_risk_pct


def compute_position_risk_pct(
    pos: Position,
    pair_spec: PairSpec,
    equity: Decimal,
    fx_rates: Mapping[str, Decimal] | None = None,
    fallback_risk_pct: Decimal = Decimal("0.5"),
) -> Decimal:
    """Compute a live position's risk % to SL (falls back conservatively if SL is unset)."""
    if equity <= 0 or pos.stop_loss is None:
        return fallback_risk_pct
    sl_distance = abs(pos.entry_price - pos.stop_loss)
    if sl_distance <= 0:
        return Decimal("0")
    try:
        rate = quote_to_account_rate(pair_spec, pos.entry_price, fx_rates=fx_rates)
    except ValueError:
        return fallback_risk_pct
    risk_acct = pos.units * sl_distance * rate
    return ((risk_acct / equity) * Decimal("100")).quantize(Decimal("0.0001"))


def compute_currency_risk_exposure(
    positions: Sequence[Position],
    pair_specs: Mapping[str, PairSpec],
    equity: Decimal,
    fx_rates: Mapping[str, Decimal] | None = None,
    fallback_risk_pct: Decimal = Decimal("0.5"),
) -> dict[str, Decimal]:
    """Return signed net risk % exposure per currency (+long, -short).

    Example:
        Long EUR/USD (0.5%) -> EUR: +0.5%, USD: -0.5%
        Long GBP/USD (0.5%) -> GBP: +0.5%, USD: -0.5%
        Net USD exposure    -> -1.0% (short USD)
    """
    exposure: dict[str, Decimal] = {}
    for pos in positions:
        spec = pair_specs.get(pos.pair)
        if spec is None:
            continue
        risk_pct = compute_position_risk_pct(
            pos, spec, equity, fx_rates=fx_rates, fallback_risk_pct=fallback_risk_pct
        )
        sign = Decimal("1") if pos.side == OrderSide.BUY else Decimal("-1")
        base = spec.base.upper()
        quote = spec.quote.upper()
        exposure[base] = exposure.get(base, Decimal("0")) + sign * risk_pct
        exposure[quote] = exposure.get(quote, Decimal("0")) - sign * risk_pct
    return exposure
