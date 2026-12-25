"""Redis 7 Streams event bus wrapper with consumer groups and DLQ support."""

from typing import Any, Protocol

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from forex_core.contracts.enums import EventStream
from forex_core.contracts.events import EventEnvelope


class EventPublisher(Protocol):
    async def publish(self, stream: EventStream, envelope: EventEnvelope[Any]) -> str: ...


STREAM_MAXLEN: dict[EventStream, int | None] = {
    EventStream.MARKET: 50_000,
    EventStream.NEWS: 20_000,
    EventStream.CYCLES: None,
    EventStream.DECISIONS: None,
    EventStream.EXECUTION: None,
    EventStream.PERFORMANCE: None,
    EventStream.DLQ: None,
}


class RedisEventBus:
    """Thin durable event-bus adapter over Redis Streams."""

    def __init__(self, client: Redis) -> None:
        self._redis = client

    async def ping(self) -> bool:
        return bool(await self._redis.ping())

    async def ensure_group(self, stream: EventStream, group: str) -> None:
        try:
            await self._redis.xgroup_create(stream.value, group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def publish(self, stream: EventStream, envelope: EventEnvelope[Any]) -> str:
        maxlen = STREAM_MAXLEN.get(stream)
        fields: dict[
            bytes | bytearray | memoryview[int] | str | int | float,
            bytes | bytearray | memoryview[int] | str | int | float,
        ] = {"envelope": envelope.model_dump_json()}
        message_id: str = await self._redis.xadd(
            stream.value,
            fields,
            maxlen=maxlen,
            approximate=maxlen is not None,
        )
        return message_id

    async def read_group(
        self,
        stream: EventStream,
        group: str,
        consumer: str,
        count: int = 10,
        block_ms: int = 2000,
    ) -> list[tuple[str, EventEnvelope[dict[str, Any]]]]:
        raw = await self._redis.xreadgroup(
            groupname=group,
            consumername=consumer,
            streams={stream.value: ">"},
            count=count,
            block=block_ms,
        )
        results: list[tuple[str, EventEnvelope[dict[str, Any]]]] = []
        for _stream_name, messages in raw or []:
            for message_id, fields in messages:
                decoded = {
                    (k.decode() if isinstance(k, bytes) else str(k)): (
                        v.decode() if isinstance(v, bytes) else str(v)
                    )
                    for k, v in fields.items()
                }
                results.append((message_id, EventEnvelope.from_stream_fields(decoded)))
        return results

    async def ack(self, stream: EventStream, group: str, message_id: str) -> None:
        await self._redis.xack(stream.value, group, message_id)

    async def send_to_dlq(
        self,
        source_stream: EventStream,
        original_message_id: str,
        envelope: EventEnvelope[Any],
        error: str,
        service: str,
    ) -> str:
        dlq_event: EventEnvelope[dict[str, Any]] = EventEnvelope(
            event_type="dlq.dead_letter",
            run_id=envelope.run_id,
            account_id=envelope.account_id,
            config_version=envelope.config_version,
            correlation_id=envelope.correlation_id,
            causation_id=envelope.event_id,
            source=service,
            idempotency_key=f"dlq:{source_stream.value}:{original_message_id}",
            payload={
                "source_stream": source_stream.value,
                "original_message_id": original_message_id,
                "error": error,
                "original_event": envelope.model_dump(mode="json"),
            },
        )
        return await self.publish(EventStream.DLQ, dlq_event)
