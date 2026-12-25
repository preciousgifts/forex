"""Execution microservice: broker execution, drift reconciliation, and kill-switch."""

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import structlog

from forex_core.brokers import BrokerAdapter
from forex_core.contracts.broker import OrderRequest, OrderResult, Position
from forex_core.contracts.enums import EventStream, OrderSide, OrderState, OrderType
from forex_core.contracts.events import EventEnvelope
from forex_core.events.bus import EventPublisher

SERVICE_NAME = "execution-svc"
_APPROVED_DECISIONS = frozenset({"approved", "resized"})


class ExecutionService:
    """Sole component holding broker execution authority; never bypasses RiskDecision."""

    def __init__(
        self,
        broker: BrokerAdapter,
        publisher: EventPublisher,
        account_id: str,
    ) -> None:
        self._broker = broker
        self._publisher = publisher
        self._account_id = account_id
        self._halted = False
        self._log = structlog.get_logger(SERVICE_NAME)

    @property
    def halted(self) -> bool:
        return self._halted

    async def handle_approved_event(
        self,
        envelope: EventEnvelope[dict[str, Any]],
    ) -> OrderResult | None:
        """Execute a verified `risk.order_approved` event via the configured BrokerAdapter."""
        if envelope.event_type != "risk.order_approved":
            self._log.warning("ignored_non_approved_event", event_type=envelope.event_type)
            return None

        payload = envelope.payload
        status = str(payload.get("decision_status", ""))
        if status not in _APPROVED_DECISIONS:
            self._log.error("refused_unapproved_risk_decision", status=status)
            return None

        if self._halted:
            self._log.warning("execution_blocked_halted", idempotency_key=envelope.idempotency_key)
            return None

        units = Decimal(str(payload["units"]))
        if units <= 0:
            self._log.error("refused_zero_units", idempotency_key=envelope.idempotency_key)
            return None

        order_req = OrderRequest(
            idempotency_key=str(payload["idempotency_key"]),
            account_id=str(payload.get("account_id", self._account_id)),
            risk_decision_id=str(payload["risk_decision_id"]),
            pair=str(payload["pair"]),
            side=OrderSide(str(payload["side"])),
            order_type=OrderType(str(payload.get("order_type", "market"))),
            units=units,
            entry_price=Decimal(str(payload["entry_price"]))
            if payload.get("entry_price") is not None
            else None,
            stop_loss=Decimal(str(payload["stop_loss"])),
            take_profit=Decimal(str(payload["take_profit"])),
        )
        result = await self._broker.place_order(order_req)

        event_type = "order.filled" if result.state == OrderState.FILLED else "order.failed"
        await self._publisher.publish(
            EventStream.EXECUTION,
            EventEnvelope(
                event_type=event_type,
                run_id=envelope.run_id,
                account_id=self._account_id,
                config_version=envelope.config_version,
                correlation_id=envelope.correlation_id,
                causation_id=envelope.event_id,
                source=SERVICE_NAME,
                idempotency_key=f"exec:{order_req.idempotency_key}:{result.state.value}",
                payload=result.model_dump(mode="json"),
            ),
        )
        return result

    async def reconcile_positions(self, expected_positions: Sequence[Position]) -> list[str]:
        """Compare internal expected positions against broker truth; halt on drift."""
        actual_positions = await self._broker.get_positions()
        expected_map = {p.position_id: p for p in expected_positions}
        actual_map = {p.position_id: p for p in actual_positions}

        drifts: list[str] = []
        for pid in sorted(set(expected_map) | set(actual_map)):
            exp = expected_map.get(pid)
            act = actual_map.get(pid)
            if exp is None:
                drifts.append(f"unexpected_broker_position:{pid}")
            elif act is None:
                drifts.append(f"missing_broker_position:{pid}")
            elif exp.units != act.units or exp.side != act.side:
                drifts.append(f"position_mismatch:{pid}")

        if drifts:
            self._halted = True
            await self._publisher.publish(
                EventStream.EXECUTION,
                EventEnvelope(
                    event_type="reconcile.drift_detected",
                    account_id=self._account_id,
                    source=SERVICE_NAME,
                    idempotency_key=f"drift:{self._account_id}:{datetime.now(UTC).isoformat()}",
                    payload={"drifts": drifts},
                ),
            )
            self._log.error("reconcile_drift_detected", drifts=drifts)
        return drifts

    async def trigger_kill_switch(
        self,
        reason: str,
        flatten: bool = True,
    ) -> list[OrderResult]:
        """Immediately halt new execution and optionally flatten all open positions."""
        self._halted = True
        results: list[OrderResult] = []
        if flatten:
            results = await self._broker.close_all_positions(reason=f"kill_switch:{reason}")
        await self._publisher.publish(
            EventStream.EXECUTION,
            EventEnvelope(
                event_type="system.kill_switch",
                account_id=self._account_id,
                source=SERVICE_NAME,
                idempotency_key=f"kill:{self._account_id}:{datetime.now(UTC).isoformat()}",
                payload={
                    "reason": reason,
                    "flattened_count": len(results),
                    "halted": True,
                },
            ),
        )
        self._log.warning("kill_switch_activated", reason=reason, flattened_count=len(results))
        return results
