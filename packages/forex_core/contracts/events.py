"""Uniform EventEnvelope schema for all Redis Streams messages."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


class EventEnvelope[PayloadT: BaseModel | dict[str, Any]](BaseModel):
    """Standard wrapper carried by every message on the event bus."""

    model_config = ConfigDict(frozen=True)

    event_id: str = Field(default_factory=lambda: uuid4().hex)
    event_type: str
    schema_version: str = "1.0"
    run_id: str | None = None
    account_id: str | None = None
    config_version: str | None = None
    correlation_id: str = Field(default_factory=lambda: uuid4().hex)
    causation_id: str | None = None
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    source: str
    idempotency_key: str
    payload: PayloadT

    def to_stream_fields(self) -> dict[str, str]:
        return {"envelope": self.model_dump_json()}

    @classmethod
    def from_stream_fields(cls, fields: dict[str, str]) -> "EventEnvelope[dict[str, Any]]":
        raw = fields.get("envelope")
        if raw is None:
            raise ValueError("Missing 'envelope' field in stream message")
        return EventEnvelope[dict[str, Any]].model_validate_json(raw)
