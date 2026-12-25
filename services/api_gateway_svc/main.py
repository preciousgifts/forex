"""FastAPI REST & WebSocket gateway (Phase 0 skeleton)."""

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from forex_core import __version__
from forex_core.config_loader import load_pairs_config, load_risk_config
from forex_core.observability import configure_logging
from forex_core.settings import Settings

settings = Settings()
configure_logging("api-gateway-svc", settings.log_level)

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
async def meta() -> dict[str, object]:
    pairs_cfg = load_pairs_config(settings.config_dir)
    risk_cfg = load_risk_config(settings.config_dir)
    return {
        "version": __version__,
        "autonomy_mode": settings.autonomy_mode.value,
        "display_timezone": settings.display_timezone,
        "primary_timeframe": pairs_cfg.primary_timeframe.value,
        "enabled_pairs": [p.symbol for p in pairs_cfg.enabled_pairs()],
        "risk_config_version": risk_cfg.version,
    }
