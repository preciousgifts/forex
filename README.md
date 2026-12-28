# Multi-Agent Forex Trading Platform

Event-driven microservices platform coordinating five specialized AI agents with a deterministic risk engine and multi-broker execution layer.

See the approved design specification in [`docs/final_system_design.md`](docs/final_system_design.md).

## Agents
1. **Market Analyst** — regime, volatility, liquidity/spread quality, S/R, inter-market bias
2. **Trend Analyst** — multi-timeframe alignment (`D1`/`H4`/`H1`), trade setups & invalidation levels
3. **Forex News Analyst** — macro bias, headline sentiment, central-bank tone, calendar context
4. **Portfolio Manager** — cross-agent synthesis, correlation awareness, trade & position proposals
5. **Performance Analyst** — daily digests, weekly deep reviews, attribution, calibration, backtested `ImprovementProposal` generation (human-approved promotion only)

**Non-LLM control plane:** Deterministic Risk Engine (hard ceilings, sizing, correlation caps, drawdown halts, news blackout, spread filter) + Execution Engine (`BrokerAdapter` for Paper, cTrader, IBKR, and isolated MT5 Windows/Wine bridge).

## Phase Status
- [x] Design & architecture locked and approved
- [x] **Phase 0: Foundation** — monorepo, Docker Compose, configs, `forex_core` contracts/events/DB/broker protocol, service skeletons, tests
- [x] **Phase 1: Data, indicators & news blackout** — pure deterministic indicator engine, `market-data-svc`, `news-calendar-svc`, calendar blackout state machine
- [x] **Phase 2: Risk gate & Paper execution** — exact `Decimal` sizing, correlation caps, 11-rule `DeterministicRiskEngine`, realistic `PaperSimulatorAdapter`, `portfolio-risk-svc`, `execution-svc`, reconciliation & kill-switch
- [x] **Phase 3: Multi-provider LLM & all 5 agents** — Gemini/OpenAI/Anthropic/compat router with repair & fallback, versioned prompts, `cycle-orchestrator-svc`, `agent-analysts-svc`, `PortfolioManagerAgent`, `performance-analyst-svc` + quant metrics
- [x] **Phase 4: Interfaces** — `api-gateway-svc` (REST/WS + JWT RBAC), `telegram-bot-svc` (allowlisted commands, inline approvals, 2-step `/kill`), React + Vite + Tailwind + Lightweight Charts Web Dashboard
- [x] **Phase 5: Historical replay & benchmark** — `HistoricalReplayEngine`, `EmaTrendBaselineStrategy` benchmark, `compare_vs_baseline`, PA proposal replay sandbox
- [x] **Phase 6: Live broker drivers** — `CTraderAdapter` (Priority 1), `IBKRAdapter` (Priority 2), `MT5BridgeAdapter` + isolated `bridges/mt5_windows_bridge/app.py` (Priority 3), `create_broker_adapter` factory

## Quick Start (Phase 0)
```bash
cp .env.example .env
uv sync --extra dev
make check          # ruff lint/format + mypy + pytest
make infra          # starts TimescaleDB (Postgres 16) + Redis 7
make migrate        # applies Alembic migrations
```

Full stack (when ready to run containers):
```bash
docker compose --profile services up -d --build
```
Optional Prometheus + Grafana observability:
```bash
docker compose -f docker-compose.yml -f docker-compose.observability.yml --profile observability up -d
```

> **Note:** All internal timestamps are strictly **UTC**. Display timezone defaults to `Africa/Lagos` (WAT) and is configurable via `DISPLAY_TIMEZONE`.
