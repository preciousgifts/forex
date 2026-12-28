"""Telegram Bot service: allowlisted commands, inline approvals, alerts, and /kill."""

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog

from forex_core.contracts.enums import EventStream
from forex_core.contracts.events import EventEnvelope
from forex_core.events.bus import EventPublisher
from services.api_gateway_svc.store import GatewayStore

SERVICE_NAME = "telegram-bot-svc"


def parse_allowed_chat_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned:
            ids.add(int(cleaned))
    return ids


class TelegramBotService:
    """Async Telegram Bot API controller enforcing strict chat_id allowlisting."""

    def __init__(
        self,
        bot_token: str,
        allowed_chat_ids: Iterable[int],
        store: GatewayStore,
        publisher: EventPublisher,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._token = bot_token
        self._allowed = set(allowed_chat_ids)
        self._store = store
        self._publisher = publisher
        self._http = http_client or httpx.AsyncClient(timeout=30.0)
        self._owns_client = http_client is None
        self._offset = 0
        self._log = structlog.get_logger(SERVICE_NAME)

    async def close(self) -> None:
        if self._owns_client:
            await self._http.aclose()

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self._token}/{method}"

    async def send_message(
        self,
        chat_id: int,
        text: str,
        inline_keyboard: list[list[dict[str, str]]] | None = None,
    ) -> None:
        if not self._token:
            return
        body: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if inline_keyboard is not None:
            body["reply_markup"] = {"inline_keyboard": inline_keyboard}
        resp = await self._http.post(self._api_url("sendMessage"), json=body)
        resp.raise_for_status()

    async def broadcast_alert(
        self,
        text: str,
        inline_keyboard: list[list[dict[str, str]]] | None = None,
    ) -> None:
        for chat_id in sorted(self._allowed):
            await self.send_message(chat_id, text, inline_keyboard=inline_keyboard)

    async def _answer_callback(self, callback_id: str, text: str) -> None:
        if not self._token:
            return
        resp = await self._http.post(
            self._api_url("answerCallbackQuery"),
            json={"callback_query_id": callback_id, "text": text},
        )
        resp.raise_for_status()

    async def handle_command(self, chat_id: int, text: str) -> str:
        """Process a slash command from an allowlisted chat."""
        if chat_id not in self._allowed:
            self._log.warning("unauthorized_telegram_chat", chat_id=chat_id)
            return "Unauthorized chat."

        cmd = text.strip().split()[0].lower()
        if cmd == "/status":
            accounts = await self._store.list_accounts()
            positions = await self._store.list_positions(status_filter="open")
            cfg = await self._store.get_active_config()
            acc = accounts[0] if accounts else {}
            reply = (
                f"Account: {acc.get('account_id', 'n/a')} ({acc.get('status', 'unknown')})\n"
                f"Equity: ${acc.get('equity', '0')} | Balance: ${acc.get('balance', '0')}\n"
                f"Open Positions: {len(positions)} | Config: {cfg.get('version_id', 'n/a')}"
            )
            await self.send_message(chat_id, reply)
            return reply

        if cmd == "/positions":
            positions = await self._store.list_positions(status_filter="open")
            if not positions:
                reply = "No open positions."
            else:
                lines = [
                    f"- {p['pair']} {p['side'].upper()} {p['units']} @ {p['entry_price']}"
                    for p in positions
                ]
                reply = "Open Positions:\n" + "\n".join(lines)
            await self.send_message(chat_id, reply)
            return reply

        if cmd == "/risk":
            cfg = await self._store.get_active_config()
            rp = cfg.get("risk_params", {})
            reply = (
                f"Risk Policy ({cfg.get('version_id')}):\n"
                f"Risk/trade: {rp.get('risk_per_trade_pct')}% | "
                f"Max ccy: {rp.get('max_net_currency_risk_pct')}%\n"
                f"Daily halt: {rp.get('daily_drawdown_halt_pct')}% | "
                f"Weekly halt: {rp.get('weekly_drawdown_halt_pct')}%"
            )
            await self.send_message(chat_id, reply)
            return reply

        if cmd == "/digest":
            reviews = await self._store.list_reviews(limit=1)
            reply = (
                f"Latest Review ({reviews[-1]['period_type']}):\n{reviews[-1]['summary_md']}"
                if reviews
                else "No performance reviews recorded yet."
            )
            await self.send_message(chat_id, reply)
            return reply

        if cmd == "/proposals":
            pending = await self._store.list_proposals(status_filter="pending_review")
            if not pending:
                reply = "No pending improvement proposals."
                await self.send_message(chat_id, reply)
                return reply
            for prop in pending[:5]:
                pid = prop["proposal_id"]
                msg = (
                    f"Proposal {pid} ({prop['target_scope']}):\n"
                    f"{prop['hypothesis']}\nPatch: {prop['diff_patch']}"
                )
                kb = [
                    [
                        {"text": "Approve", "callback_data": f"approve_prop:{pid}"},
                        {"text": "Reject", "callback_data": f"reject_prop:{pid}"},
                    ]
                ]
                await self.send_message(chat_id, msg, inline_keyboard=kb)
            return f"Sent {min(len(pending), 5)} pending proposals."

        if cmd == "/pause":
            await self._store.set_system_halted(True, "telegram_pause", f"tg:{chat_id}")
            reply = "System PAUSED. New entries halted."
            await self.send_message(chat_id, reply)
            return reply

        if cmd == "/resume":
            await self._store.set_system_halted(False, "telegram_resume", f"tg:{chat_id}")
            reply = "System RESUMED."
            await self.send_message(chat_id, reply)
            return reply

        if cmd == "/kill":
            kb = [
                [
                    {"text": "CONFIRM FLATTEN ALL", "callback_data": "confirm_kill"},
                    {"text": "Cancel", "callback_data": "cancel_kill"},
                ]
            ]
            reply = "Confirm EMERGENCY KILL SWITCH (halts & flattens all open positions)?"
            await self.send_message(chat_id, reply, inline_keyboard=kb)
            return reply

        reply = (
            "Available commands: /status, /positions, /risk, /digest, "
            "/proposals, /pause, /resume, /kill"
        )
        await self.send_message(chat_id, reply)
        return reply

    async def handle_callback(self, chat_id: int, callback_id: str, data: str) -> str:
        """Process inline keyboard callbacks (approvals, proposals, kill-switch confirm)."""
        if chat_id not in self._allowed:
            return "Unauthorized chat."

        actor = f"tg:{chat_id}"
        if data == "confirm_kill":
            await self._store.set_system_halted(True, "telegram_kill_switch", actor)
            await self._publisher.publish(
                EventStream.EXECUTION,
                EventEnvelope(
                    event_type="system.kill_switch",
                    source=SERVICE_NAME,
                    idempotency_key=f"kill:tg:{chat_id}:{datetime.now(UTC).isoformat()}",
                    payload={"reason": "telegram_kill_switch", "flatten": True, "actor": actor},
                ),
            )
            msg = "KILL SWITCH ACTIVATED. System halted & flatten dispatched."
            await self._answer_callback(callback_id, "Kill switch activated")
            await self.send_message(chat_id, msg)
            return msg

        if data == "cancel_kill":
            await self._answer_callback(callback_id, "Cancelled")
            await self.send_message(chat_id, "Kill switch cancelled.")
            return "Kill switch cancelled."

        if ":" in data:
            action, ref_id = data.split(":", 1)
            if action in ("approve_prop", "reject_prop"):
                approved = action == "approve_prop"
                res = await self._store.resolve_proposal(ref_id, approved, actor)
                status_str = res["status"] if res else "not_found"
                if approved and res is not None:
                    await self._publisher.publish(
                        EventStream.PERFORMANCE,
                        EventEnvelope(
                            event_type="config.promoted",
                            source=SERVICE_NAME,
                            idempotency_key=f"promote:{ref_id}",
                            payload=res,
                        ),
                    )
                await self._answer_callback(callback_id, f"Proposal {status_str}")
                await self.send_message(chat_id, f"Proposal {ref_id}: {status_str}")
                return f"Proposal {ref_id}: {status_str}"

            if action in ("approve_trade", "reject_trade"):
                approved = action == "approve_trade"
                res = await self._store.resolve_approval(ref_id, approved, actor)
                status_str = res["status"] if res else "not_found"
                if res is not None:
                    await self._publisher.publish(
                        EventStream.DECISIONS,
                        EventEnvelope(
                            event_type="approval.resolved",
                            source=SERVICE_NAME,
                            idempotency_key=f"appr:{ref_id}:{status_str}",
                            payload={"approval_id": ref_id, "approved": approved, "actor": actor},
                        ),
                    )
                await self._answer_callback(callback_id, f"Trade {status_str}")
                await self.send_message(chat_id, f"Approval {ref_id}: {status_str}")
                return f"Approval {ref_id}: {status_str}"

        await self._answer_callback(callback_id, "Unknown action")
        return "Unknown action"

    async def process_update(self, update: dict[str, Any]) -> str | None:
        if "message" in update:
            msg = update["message"]
            chat_id = int(msg["chat"]["id"])
            text = str(msg.get("text", ""))
            if text.startswith("/"):
                return await self.handle_command(chat_id, text)
        elif "callback_query" in update:
            cq = update["callback_query"]
            chat_id = int(cq["message"]["chat"]["id"])
            return await self.handle_callback(chat_id, str(cq["id"]), str(cq.get("data", "")))
        return None

    async def poll_once(self) -> int:
        if not self._token:
            return 0
        resp = await self._http.get(
            self._api_url("getUpdates"),
            params={"offset": self._offset, "timeout": 20},
        )
        resp.raise_for_status()
        updates = resp.json().get("result", [])
        for upd in updates:
            self._offset = max(self._offset, int(upd["update_id"]) + 1)
            await self.process_update(upd)
        return len(updates)
