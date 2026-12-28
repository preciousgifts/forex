"""Phase 4 tests: FastAPI REST/WS gateway, JWT RBAC, config promotion, and Telegram Bot."""

from typing import Any

import httpx
from fastapi.testclient import TestClient
from services.api_gateway_svc.main import app, get_publisher, get_store
from services.api_gateway_svc.store import InMemoryGatewayStore
from services.telegram_bot_svc.service import TelegramBotService

from forex_core.contracts import EventEnvelope
from forex_core.contracts.enums import EventStream, ProposalStatus
from forex_core.settings import Settings


class FakeEventBus:
    def __init__(self) -> None:
        self.published: list[tuple[EventStream, EventEnvelope[Any]]] = []

    async def publish(self, stream: EventStream, envelope: EventEnvelope[Any]) -> str:
        self.published.append((stream, envelope))
        return f"{len(self.published)}-0"


def _setup_app() -> tuple[TestClient, InMemoryGatewayStore, FakeEventBus]:
    settings = Settings()
    store = InMemoryGatewayStore(settings)
    store.proposals["ip_001"] = {
        "proposal_id": "ip_001",
        "target_scope": "risk_config",
        "hypothesis": "Reduce max_spread_multiplier to 1.8x",
        "diff_patch": {"max_spread_multiplier": "1.8"},
        "backtest_metrics": {"expectancy_r": 0.42},
        "status": ProposalStatus.PENDING_REVIEW.value,
        "reviewed_by": None,
        "promoted_version": None,
    }
    bus = FakeEventBus()
    app.dependency_overrides[get_store] = lambda: store
    app.dependency_overrides[get_publisher] = lambda: bus
    return TestClient(app), store, bus


def test_api_gateway_jwt_rbac_proposal_promotion_and_kill_switch() -> None:
    client, _store, bus = _setup_app()
    try:
        # Unauthenticated request rejected
        assert client.get("/api/v1/accounts").status_code == 401

        # Viewer login & RBAC check
        v_resp = client.post(
            "/api/v1/auth/login",
            json={"username": "viewer", "password": "viewer-dev-pass"},
        )
        assert v_resp.status_code == 200
        v_token = v_resp.json()["access_token"]
        v_headers = {"Authorization": f"Bearer {v_token}"}

        assert client.get("/api/v1/accounts", headers=v_headers).status_code == 200
        # Viewer cannot approve proposals or trigger kill-switch
        assert client.post("/api/v1/proposals/ip_001/approve", headers=v_headers).status_code == 403

        # Admin login & refresh
        a_resp = client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "admin-dev-pass"},
        )
        assert a_resp.status_code == 200
        tokens = a_resp.json()
        a_headers = {"Authorization": f"Bearer {tokens['access_token']}"}

        ref_resp = client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": tokens["refresh_token"]},
        )
        assert ref_resp.status_code == 200

        # Approve & promote proposal -> creates new active config version
        promo = client.post("/api/v1/proposals/ip_001/approve", headers=a_headers)
        assert promo.status_code == 200
        assert promo.json()["status"] == "promoted"
        active = client.get("/api/v1/config/active", headers=a_headers).json()
        assert active["version_id"] == "v1.0.1"
        assert active["risk_params"]["max_spread_multiplier"] == "1.8"

        # Rollback to v1.0.0
        rb = client.post("/api/v1/config/rollback/v1.0.0", headers=a_headers)
        assert rb.status_code == 200
        assert (
            client.get("/api/v1/config/active", headers=a_headers).json()["version_id"] == "v1.0.0"
        )

        # Live Risk Config Editor: rejects hard-ceiling violation (422), accepts safe update
        bad_risk = client.put(
            "/api/v1/config/risk",
            headers=a_headers,
            json={"risk_per_trade_pct": "5.0"},
        )
        assert bad_risk.status_code == 422

        ok_risk = client.put(
            "/api/v1/config/risk",
            headers=a_headers,
            json={"risk_per_trade_pct": "0.75"},
        )
        assert ok_risk.status_code == 200
        assert ok_risk.json()["risk_params"]["risk_per_trade_pct"] == "0.75"

        # News blackouts across 8 currencies
        blk = client.get("/api/v1/news/blackouts", headers=a_headers)
        assert blk.status_code == 200
        assert len(blk.json()) == 8

        # On-demand Replay Benchmark
        rep = client.post(
            "/api/v1/replay/run",
            headers=a_headers,
            json={"pair": "EUR/USD", "timeframe": "H4"},
        )
        assert rep.status_code == 200
        assert rep.json()["bars_processed"] == 160

        # Kill-switch requires confirmation header
        bad_kill = client.post(
            "/api/v1/system/kill-switch",
            headers=a_headers,
            json={"reason": "test", "flatten": True},
        )
        assert bad_kill.status_code == 400

        ok_kill = client.post(
            "/api/v1/system/kill-switch",
            headers={**a_headers, "X-Confirm-Kill-Switch": "CONFIRM"},
            json={"reason": "test_emergency", "flatten": True},
        )
        assert ok_kill.status_code == 200
        assert ok_kill.json()["halted"] is True
        assert any(env.event_type == "system.kill_switch" for _, env in bus.published)

        # WebSocket live ping/pong
        with client.websocket_connect("/ws/live") as ws:
            ws.send_text("ping")
            pong = ws.receive_json()
            assert pong["type"] == "pong"
    finally:
        app.dependency_overrides.clear()


async def test_telegram_bot_allowlist_commands_and_callbacks() -> None:
    settings = Settings()
    store = InMemoryGatewayStore(settings)
    store.proposals["ip_tg_1"] = {
        "proposal_id": "ip_tg_1",
        "target_scope": "risk_config",
        "hypothesis": "Tighten risk_per_trade_pct to 0.4%",
        "diff_patch": {"risk_per_trade_pct": "0.4"},
        "status": ProposalStatus.PENDING_REVIEW.value,
    }
    bus = FakeEventBus()

    sent_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_payloads.append({"url": str(request.url), "body": request.content.decode("utf-8")})
        return httpx.Response(200, json={"ok": True, "result": True})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    bot = TelegramBotService(
        bot_token="12345:TEST_TOKEN",
        allowed_chat_ids=[999001],
        store=store,
        publisher=bus,
        http_client=http,
    )
    try:
        # Unauthorized chat blocked
        unauth = await bot.handle_command(888888, "/status")
        assert "Unauthorized" in unauth
        assert len(sent_payloads) == 0

        # Authorized /status and /risk
        status_reply = await bot.handle_command(999001, "/status")
        assert "paper_main" in status_reply
        risk_reply = await bot.handle_command(999001, "/risk")
        assert "Risk Policy" in risk_reply

        # Approve proposal via inline callback
        cb_reply = await bot.handle_callback(999001, "cb_1", "approve_prop:ip_tg_1")
        assert "promoted" in cb_reply

        # 2-step /kill -> confirm_kill
        kill_prompt = await bot.handle_command(999001, "/kill")
        assert "Confirm" in kill_prompt
        kill_exec = await bot.handle_callback(999001, "cb_2", "confirm_kill")
        assert "KILL SWITCH ACTIVATED" in kill_exec
        assert store.halted is True
        assert any(env.event_type == "system.kill_switch" for _, env in bus.published)
    finally:
        await http.aclose()
