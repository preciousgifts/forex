"""Deterministic economic calendar blackout state machine.

Prevents new entries inside high-impact release windows without relying on LLM latency.
"""

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field

from forex_core.contracts.enums import BlackoutStatus, ImpactLevel
from forex_core.contracts.market import EconomicEvent


class BlackoutState(BaseModel):
    """Evaluated blackout status for a set of currencies at a UTC timestamp."""

    model_config = ConfigDict(frozen=True)

    as_of: datetime
    currencies: list[str]
    status: BlackoutStatus
    active_events: list[EconomicEvent] = Field(default_factory=list)
    caution_events: list[EconomicEvent] = Field(default_factory=list)
    next_high_impact_event: EconomicEvent | None = None
    minutes_to_next_event: float | None = None


def pair_currencies(pair: str) -> tuple[str, str]:
    """Split a forex pair symbol like 'EUR/USD' into ('EUR', 'USD')."""
    parts = pair.upper().split("/")
    if len(parts) != 2 or not all(len(p) == 3 for p in parts):
        raise ValueError(f"Invalid pair symbol: {pair!r}")
    return parts[0], parts[1]


def evaluate_blackout_status(
    events: Sequence[EconomicEvent],
    currencies: Iterable[str],
    as_of: datetime,
    before_min: int = 30,
    after_min: int = 30,
    caution_lead_min: int = 120,
) -> BlackoutState:
    """Evaluate blackout/caution status for `currencies` at UTC instant `as_of`."""
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware UTC")

    target_ccys = sorted({c.upper() for c in currencies})
    target_set = set(target_ccys)
    before_td = timedelta(minutes=before_min)
    after_td = timedelta(minutes=after_min)
    caution_td = timedelta(minutes=max(caution_lead_min, before_min))

    active_events: list[EconomicEvent] = []
    caution_events: list[EconomicEvent] = []
    future_high: list[tuple[float, EconomicEvent]] = []

    for event in events:
        if event.currency.upper() not in target_set:
            continue

        window_start = event.scheduled_at - before_td
        window_end = event.scheduled_at + after_td
        caution_start = event.scheduled_at - caution_td

        if event.impact == ImpactLevel.HIGH:
            if window_start <= as_of <= window_end:
                active_events.append(event)
            elif caution_start <= as_of < window_start:
                caution_events.append(event)

            if event.scheduled_at >= as_of:
                mins_until = (event.scheduled_at - as_of).total_seconds() / 60.0
                future_high.append((mins_until, event))
        elif event.impact == ImpactLevel.MEDIUM and window_start <= as_of <= window_end:
            caution_events.append(event)

    if active_events:
        status = BlackoutStatus.BLACKOUT
    elif caution_events:
        status = BlackoutStatus.CAUTION
    else:
        status = BlackoutStatus.CLEAR

    next_event: EconomicEvent | None = None
    mins_to_next: float | None = None
    if future_high:
        future_high.sort(key=lambda item: item[0])
        mins_to_next, next_event = future_high[0]
        mins_to_next = round(mins_to_next, 2)

    return BlackoutState(
        as_of=as_of,
        currencies=target_ccys,
        status=status,
        active_events=sorted(active_events, key=lambda e: e.scheduled_at),
        caution_events=sorted(caution_events, key=lambda e: e.scheduled_at),
        next_high_impact_event=next_event,
        minutes_to_next_event=mins_to_next,
    )
