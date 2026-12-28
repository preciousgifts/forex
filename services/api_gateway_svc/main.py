"""Full FastAPI REST + WebSocket gateway for dashboard and bot integration."""

import contextlib
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel

from forex_core import __version__
from forex_core.config_loader import load_pairs_config, load_risk_config
from forex_core.contracts.enums import EventStream
from forex_core.contracts.events import EventEnvelope
from forex_core.events.bus import EventPublisher
from forex_core.observability import configure_logging
from forex_core.settings import Settings
from services.api_gateway_svc.auth import (
    AuthenticatedUser,
    TokenPair,
    create_token_pair,
    decode_token,
    get_current_user,
    get_settings,
    require_admin,
)
from services.api_gateway_svc.store import GatewayStore, InMemoryGatewayStore

settings = Settings()
configure_logging("api-gateway-svc", settings.log_level)

_default_store = InMemoryGatewayStore(settings)


class _NoOpPublisher:
    async def publish(self, stream: EventStream, envelope: EventEnvelope[Any]) -> str:
        return "0-0"


_default_publisher: EventPublisher = _NoOpPublisher()


def get_store() -> GatewayStore:
    return _default_store


def get_publisher() -> EventPublisher:
    return _default_publisher


class LiveWebSocketHub:
    """Manages active `/ws/live` dashboard subscribers."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._connections.discard(ws)

    async def broadcast(self, message: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.discard(ws)


ws_hub = LiveWebSocketHub()


class LoginRequest(BaseModel):
    username: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class ResolveActionRequest(BaseModel):
    approved: bool
    note: str = ""


class SystemControlRequest(BaseModel):
    reason: str = "operator_request"
    flatten: bool = True


class TriggerCycleRequest(BaseModel):
    pair: str = "EUR/USD"
    timeframe: str = "H4"


app = FastAPI(
    title="Forex Multi-Agent Trading API",
    version=__version__,
    description="Event-driven multi-agent forex trading platform gateway.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "api-gateway-svc", "version": __version__}


@app.get("/readyz")
async def readyz() -> dict[str, str]:
    return {
        "status": "ready",
        "mode": settings.autonomy_mode.value,
        "broker": settings.active_broker.value,
    }


@app.get("/metrics")
async def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/api/v1/meta")
async def meta(cfg: Annotated[Settings, Depends(get_settings)]) -> dict[str, object]:
    pairs_cfg = load_pairs_config(cfg.config_dir)
    risk_cfg = load_risk_config(cfg.config_dir)
    return {
        "version": __version__,
        "autonomy_mode": cfg.autonomy_mode.value,
        "display_timezone": cfg.display_timezone,
        "primary_timeframe": pairs_cfg.primary_timeframe.value,
        "enabled_pairs": [p.symbol for p in pairs_cfg.enabled_pairs()],
        "risk_config_version": risk_cfg.version,
    }


@app.post("/api/v1/auth/login", response_model=TokenPair)
async def login(
    body: LoginRequest,
    store: Annotated[GatewayStore, Depends(get_store)],
    cfg: Annotated[Settings, Depends(get_settings)],
) -> TokenPair:
    user = await store.authenticate_user(body.username, body.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password"
        )
    return create_token_pair(user, cfg)


@app.post("/api/v1/auth/refresh", response_model=TokenPair)
async def refresh_token(
    body: RefreshRequest,
    cfg: Annotated[Settings, Depends(get_settings)],
) -> TokenPair:
    user = decode_token(body.refresh_token, cfg, expected_type="refresh")
    return create_token_pair(user, cfg)


@app.get("/api/v1/auth/me", response_model=AuthenticatedUser)
async def me(user: Annotated[AuthenticatedUser, Depends(get_current_user)]) -> AuthenticatedUser:
    return user


@app.get("/api/v1/accounts")
async def accounts(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> list[dict[str, Any]]:
    return await store.list_accounts()


@app.get("/api/v1/accounts/{account_id}/equity-curve")
async def equity_curve(
    account_id: str,
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
    limit: int = Query(default=200, ge=1, le=2000),
) -> list[dict[str, Any]]:
    return await store.get_equity_curve(account_id, limit=limit)


@app.get("/api/v1/positions")
async def positions(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
    status_filter: str | None = Query(default=None, alias="status"),
) -> list[dict[str, Any]]:
    return await store.list_positions(status_filter=status_filter)


@app.get("/api/v1/orders")
async def orders(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    return await store.list_orders(limit=limit)


@app.get("/api/v1/fills")
async def fills(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    return await store.list_fills(limit=limit)


@app.get("/api/v1/candles")
async def candles(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
    pair: str = Query(default="EUR/USD"),
    tf: str = Query(default="H4"),
    limit: int = Query(default=200, ge=1, le=1000),
) -> list[dict[str, Any]]:
    return await store.list_candles(pair=pair, timeframe=tf, limit=limit)


@app.get("/api/v1/news/events")
async def news_events(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    return await store.list_news_events(limit=limit)


@app.get("/api/v1/news/blackouts")
async def news_blackouts(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
    cfg: Annotated[Settings, Depends(get_settings)],
) -> list[dict[str, Any]]:
    from forex_core.contracts.market import EconomicEvent
    from forex_core.news import evaluate_blackout_status

    raw_events = await store.list_news_events(limit=200)
    events = [EconomicEvent.model_validate(e) for e in raw_events]
    risk_cfg = load_risk_config(cfg.config_dir)
    now = datetime.now(UTC)
    currencies = ["USD", "EUR", "GBP", "JPY", "CHF", "AUD", "CAD", "NZD"]
    out: list[dict[str, Any]] = []
    for ccy in currencies:
        state = evaluate_blackout_status(
            events=events,
            currencies=(ccy,),
            as_of=now,
            before_min=risk_cfg.news_blackout_before_min,
            after_min=risk_cfg.news_blackout_after_min,
        )
        out.append(
            {
                "currency": ccy,
                "status": state.status.value,
                "minutes_to_next_event": state.minutes_to_next_event,
                "next_event_title": (
                    state.next_high_impact_event.title if state.next_high_impact_event else None
                ),
            }
        )
    return out


@app.get("/api/v1/cycles")
async def list_cycles(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict[str, Any]]:
    return await store.list_cycles(limit=limit)


@app.get("/api/v1/cycles/{run_id}")
async def cycle_detail(
    run_id: str,
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> dict[str, Any]:
    detail = await store.get_cycle_detail(run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Cycle not found")
    return detail


@app.post("/api/v1/cycles/trigger")
async def trigger_cycle(
    body: TriggerCycleRequest,
    user: Annotated[AuthenticatedUser, Depends(require_admin)],
    publisher: Annotated[EventPublisher, Depends(get_publisher)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> dict[str, str]:
    now = datetime.now(UTC)
    run_id = f"manual_{now.strftime('%Y%m%d_%H%M%S')}_{body.pair.replace('/', '')}"
    await publisher.publish(
        EventStream.CYCLES,
        EventEnvelope(
            event_type="cycle.manual_requested",
            run_id=run_id,
            source="api-gateway-svc",
            idempotency_key=f"manual:{run_id}",
            payload={"pair": body.pair, "timeframe": body.timeframe, "actor": user.username},
        ),
    )
    await store.record_audit(user.username, "cycle.trigger", run_id, body.model_dump())
    return {"status": "queued", "run_id": run_id}


@app.get("/api/v1/approvals/pending")
async def pending_approvals(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> list[dict[str, Any]]:
    return await store.list_pending_approvals()


@app.post("/api/v1/approvals/{approval_id}/resolve")
async def resolve_approval(
    approval_id: str,
    body: ResolveActionRequest,
    user: Annotated[AuthenticatedUser, Depends(require_admin)],
    store: Annotated[GatewayStore, Depends(get_store)],
    publisher: Annotated[EventPublisher, Depends(get_publisher)],
) -> dict[str, Any]:
    res = await store.resolve_approval(approval_id, body.approved, user.username)
    if res is None:
        raise HTTPException(status_code=404, detail="Approval not found")
    await publisher.publish(
        EventStream.DECISIONS,
        EventEnvelope(
            event_type="approval.resolved",
            source="api-gateway-svc",
            idempotency_key=f"appr:{approval_id}:{res['status']}",
            payload={"approval_id": approval_id, "approved": body.approved, "actor": user.username},
        ),
    )
    await ws_hub.broadcast({"type": "approval.resolved", "data": res})
    return res


@app.get("/api/v1/reviews")
async def list_reviews(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> list[dict[str, Any]]:
    return await store.list_reviews()


@app.get("/api/v1/proposals")
async def list_proposals(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
    status_filter: str | None = Query(default=None, alias="status"),
) -> list[dict[str, Any]]:
    return await store.list_proposals(status_filter=status_filter)


@app.post("/api/v1/proposals/{proposal_id}/approve")
async def approve_proposal(
    proposal_id: str,
    user: Annotated[AuthenticatedUser, Depends(require_admin)],
    store: Annotated[GatewayStore, Depends(get_store)],
    publisher: Annotated[EventPublisher, Depends(get_publisher)],
) -> dict[str, Any]:
    res = await store.resolve_proposal(proposal_id, True, user.username)
    if res is None:
        raise HTTPException(status_code=404, detail="Proposal not found")
    await publisher.publish(
        EventStream.PERFORMANCE,
        EventEnvelope(
            event_type="config.promoted",
            source="api-gateway-svc",
            idempotency_key=f"promote:{proposal_id}",
            payload=res,
        ),
    )
    await ws_hub.broadcast({"type": "config.promoted", "data": res})
    return res


@app.post("/api/v1/proposals/{proposal_id}/reject")
async def reject_proposal(
    proposal_id: str,
    user: Annotated[AuthenticatedUser, Depends(require_admin)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> dict[str, Any]:
    res = await store.resolve_proposal(proposal_id, False, user.username)
    if res is None:
        raise HTTPException(status_code=404, detail="Proposal not found")
    return res


@app.get("/api/v1/config/active")
async def active_config(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> dict[str, Any]:
    return await store.get_active_config()


@app.get("/api/v1/config/versions")
async def config_versions(
    _user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> list[dict[str, Any]]:
    return await store.list_config_versions()


@app.put("/api/v1/config/risk")
async def update_risk_config(
    body: dict[str, Any],
    user: Annotated[AuthenticatedUser, Depends(require_admin)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> dict[str, Any]:
    from pydantic import ValidationError

    try:
        res = await store.update_risk_config(body, user.username)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    await ws_hub.broadcast({"type": "config.updated", "data": res})
    return res


@app.post("/api/v1/replay/run")
async def run_replay(
    body: TriggerCycleRequest,
    user: Annotated[AuthenticatedUser, Depends(require_admin)],
    cfg: Annotated[Settings, Depends(get_settings)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> dict[str, Any]:
    from forex_core.contracts.enums import Timeframe
    from forex_core.replay import EmaTrendBaselineStrategy, HistoricalReplayEngine
    from services.market_data_svc.providers import SyntheticFeedProvider

    pairs_cfg = load_pairs_config(cfg.config_dir)
    specs = {p.symbol: p for p in pairs_cfg.pairs}
    if body.pair not in specs:
        raise HTTPException(status_code=404, detail=f"Unknown pair: {body.pair}")
    tf = Timeframe(body.timeframe)
    candles = await SyntheticFeedProvider(seed=42).fetch_candles(specs[body.pair], tf, limit=160)
    risk_cfg = load_risk_config(cfg.config_dir)
    report = await HistoricalReplayEngine(specs, risk_cfg).run(
        candles_by_pair={body.pair: candles},
        strategy=EmaTrendBaselineStrategy(),
        strategy_name="ema_20_50_baseline",
    )
    await store.record_audit(user.username, "replay.run", body.pair, report.metrics)
    return {
        "strategy_name": report.strategy_name,
        "bars_processed": report.bars_processed,
        "signals_generated": report.signals_generated,
        "orders_filled": report.orders_filled,
        "rejected_signals": report.rejected_signals,
        "metrics": report.metrics,
        "equity_curve": report.equity_curve[-60:],
    }


@app.post("/api/v1/config/rollback/{version_id}")
async def rollback_config(
    version_id: str,
    user: Annotated[AuthenticatedUser, Depends(require_admin)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> dict[str, Any]:
    res = await store.rollback_config(version_id, user.username)
    if res is None:
        raise HTTPException(status_code=404, detail="Config version not found")
    return res


@app.post("/api/v1/system/pause")
async def pause_system(
    body: SystemControlRequest,
    user: Annotated[AuthenticatedUser, Depends(require_admin)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> dict[str, Any]:
    res = await store.set_system_halted(True, body.reason, user.username)
    await ws_hub.broadcast({"type": "system.paused", "data": res})
    return res


@app.post("/api/v1/system/resume")
async def resume_system(
    body: SystemControlRequest,
    user: Annotated[AuthenticatedUser, Depends(require_admin)],
    store: Annotated[GatewayStore, Depends(get_store)],
) -> dict[str, Any]:
    res = await store.set_system_halted(False, body.reason, user.username)
    await ws_hub.broadcast({"type": "system.resumed", "data": res})
    return res


@app.post("/api/v1/system/kill-switch")
async def kill_switch(
    body: SystemControlRequest,
    user: Annotated[AuthenticatedUser, Depends(require_admin)],
    store: Annotated[GatewayStore, Depends(get_store)],
    publisher: Annotated[EventPublisher, Depends(get_publisher)],
    x_confirm_kill_switch: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    if x_confirm_kill_switch != "CONFIRM":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing X-Confirm-Kill-Switch: CONFIRM header",
        )
    res = await store.set_system_halted(True, f"kill_switch:{body.reason}", user.username)
    await publisher.publish(
        EventStream.EXECUTION,
        EventEnvelope(
            event_type="system.kill_switch",
            source="api-gateway-svc",
            idempotency_key=f"kill:api:{datetime.now(UTC).isoformat()}",
            payload={"reason": body.reason, "flatten": body.flatten, "actor": user.username},
        ),
    )
    await ws_hub.broadcast({"type": "system.kill_switch", "data": res})
    return res


@app.websocket("/ws/live")
async def websocket_live(ws: WebSocket) -> None:
    await ws_hub.connect(ws)
    try:
        while True:
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_json({"type": "pong", "ts": datetime.now(UTC).isoformat()})
    except WebSocketDisconnect:
        ws_hub.disconnect(ws)
    except Exception:
        with contextlib.suppress(Exception):
            ws_hub.disconnect(ws)
