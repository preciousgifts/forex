"""Pluggable economic calendar feed adapters."""

import json
from datetime import datetime
from pathlib import Path
from typing import Protocol

import httpx

from forex_core.contracts.market import EconomicEvent


class CalendarFeed(Protocol):
    """Source adapter supplying scheduled macroeconomic events."""

    async def fetch_events(self, start_utc: datetime, end_utc: datetime) -> list[EconomicEvent]: ...


class StaticCalendarFeed:
    """In-memory or JSON-file economic calendar feed for replay, dev, and tests."""

    def __init__(self, events: list[EconomicEvent]) -> None:
        self._events = list(events)

    @classmethod
    def from_json_file(cls, path: Path) -> "StaticCalendarFeed":
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError(f"Expected JSON array of economic events in {path}")
        return cls([EconomicEvent.model_validate(item) for item in raw])

    async def fetch_events(self, start_utc: datetime, end_utc: datetime) -> list[EconomicEvent]:
        return [ev for ev in self._events if start_utc <= ev.scheduled_at <= end_utc]


class HttpJsonCalendarFeed:
    """Generic HTTP JSON calendar adapter configured via endpoint URL and optional bearer token."""

    def __init__(
        self,
        url: str,
        api_key: str = "",
        timeout_s: float = 15.0,
    ) -> None:
        self._url = url
        self._api_key = api_key
        self._timeout_s = timeout_s

    async def fetch_events(self, start_utc: datetime, end_utc: datetime) -> list[EconomicEvent]:
        headers: dict[str, str] = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        params = {
            "from": start_utc.isoformat(),
            "to": end_utc.isoformat(),
        }
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            resp = await client.get(self._url, headers=headers, params=params)
            resp.raise_for_status()
            data = resp.json()
        if not isinstance(data, list):
            raise ValueError("Calendar endpoint must return a JSON list of events")
        return [EconomicEvent.model_validate(item) for item in data]
