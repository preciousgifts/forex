"""Entrypoint for running api-gateway-svc directly."""

import uvicorn

from forex_core.settings import Settings

if __name__ == "__main__":
    cfg = Settings()
    uvicorn.run("services.api_gateway_svc.main:app", host=cfg.api_host, port=cfg.api_port)
