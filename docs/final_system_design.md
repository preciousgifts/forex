# Multi-Agent Forex Trading Platform — Final System Design Specification

> **Status:** Approved & Closed Out (2026-12-25) — Entering Phase 0 Implementation  
> **Architecture:** Event-Driven Microservices (Python 3.12 + Redis 7 Streams + PostgreSQL 16/TimescaleDB + FastAPI + Telegram Bot + React/Vite Web Dashboard)  
> **Initial Autonomy Mode:** `paper_auto` (autonomous paper trading with human approval gate for Performance Analyst changes)  
> **Phase 6 Live Broker Priority:** `cTrader` → `IBKR` → `MT5 Bridge` (all behind identical `BrokerAdapter` protocol)

---

## 1. Locked-In Decisions Summary

| # | Area | Locked Decision |
|---|---|---|
| 1 | **Architecture** | Event-driven microservices |
| 2 | **Timeframe & Universe** | `H4` primary (`D1` macro context, optional `H1` structure), 7 Core Majors (`EUR/USD`, `GBP/USD`, `USD/JPY`, `USD/CHF`, `AUD/USD`, `USD/CAD`, `NZD/USD`), London–NY entry window (`07:00–20:00 UTC`) |
| 3 | **Broker Targets** | Built-in Paper Simulator (Phase 1) + **MT5**, **cTrader**, **IBKR** adapters (multi-broker interface) |
| 4 | **Agent Orchestration** | Custom typed Python DAG + Pydantic v2 contracts (no heavy agent framework) |
| 5 | **LLM Providers** | Multi-provider gateway (Gemini, OpenAI, Anthropic, optional OpenAI-compatible) with per-agent model routing & fallbacks |
| 6 | **Database** | PostgreSQL 16 (with TimescaleDB extension for OHLCV/spread time-series) |
| 7 | **User Interfaces** | Telegram Bot + REST/WebSocket API **and** Web Dashboard |
| 8 | **Risk Policy** | Conservative defaults, DB-versioned & configurable, bounded by immutable hard ceilings in code |
| 9 | **Autonomy & Governance** | `paper_auto` first; human approval required for all Performance Analyst strategy/prompt/risk updates |

---

## 2. Microservices Topology

Nine focused services share one typed contract package (`packages/forex_core`), communicating asynchronously via **Redis 7 Streams** (durable consumer groups + DLQ) for workflows and **Redis Pub/Sub** for real-time UI/WebSocket fanout.

> **Why Redis Streams over Kafka/NATS?** Delivers durable streams, consumer groups, message acks/retries, pending-entry recovery, distributed locks, idempotency keys, and WebSocket fanout inside a single lightweight container with minimal ops overhead. Event envelopes are broker-agnostic so migrating to NATS JetStream or Kafka later only swaps the transport adapter.

```mermaid
flowchart TD
    subgraph External["External Data & Execution"]
        FEED["Broker Feeds / Quotes"]
        CAL["Economic Calendar & News APIs"]
        LLMS["LLM Providers (Gemini / OpenAI / Anthropic)"]
        BROKERS["Brokers (Paper / MT5 Bridge / cTrader / IBKR)"]
        TG["Telegram API"]
        USER["Trader (Browser)"]
    end

    subgraph Core["Event-Driven Microservices"]
        MD["market-data-svc"]
        NC["news-calendar-svc"]
        ORCH["cycle-orchestrator-svc"]
        AN["agent-analysts-svc (Market, Trend, News)"]
        PR["portfolio-risk-svc (PM + Deterministic Risk)"]
        EX["execution-svc (Broker Adapters + Reconciliation)"]
        PA["performance-analyst-svc (Daily / Weekly + Replay)"]
        API["api-gateway-svc (FastAPI REST + WS)"]
        BOT["telegram-bot-svc"]
        WEB["web-dashboard (React + Vite + TS)"]
    end

    subgraph Infra["Stateful Infrastructure"]
        BUS[("Redis 7 Streams + PubSub + Locks")]
        DB[("PostgreSQL 16 + TimescaleDB")]
    end

    FEED --> MD
    CAL --> NC
    MD --> BUS
    MD --> DB
    NC --> BUS
    NC --> DB

    BUS <--> ORCH
    BUS <--> AN
    BUS <--> PR
    BUS <--> EX
    BUS <--> PA

    AN --> LLMS
    PR --> LLMS
    PA --> LLMS

    EX --> BROKERS
    EX --> DB
    ORCH --> DB
    AN --> DB
    PR --> DB
    PA --> DB

    BUS --> API
    DB --> API
    API <--> WEB
    USER --> WEB

    BUS --> BOT
    API <--> BOT
    BOT <--> TG
```

### Service Responsibilities

| Service | Scale / Instances | Primary Ownership |
|---|---|---|
| `market-data-svc` | 1 active (leader-locked) | Ingests OHLCV (`H1`/`H4`/`D1`) + live bid/ask/spread; computes deterministic indicators (EMA, ATR, ADX, RSI, S/R, median spread); stores hypertables; emits candle-close & spread-anomaly events. |
| `news-calendar-svc` | 1 active | Polls economic calendar & headlines; classifies impact (`low`/`med`/`high`); maintains exact per-currency blackout windows; emits calendar & blackout events. |
| `cycle-orchestrator-svc` | 1–N (stateless + DB state) | Triggers cycles on `H4` candle close (active session) or manual/replay request; snapshots immutable `CycleContext` (`run_id`); dispatches analyst tasks; enforces timeouts; hands off to Portfolio Manager. |
| `agent-analysts-svc` | 1–N (consumer group) | Runs **Market Analyst**, **Trend Analyst**, and **Forex News Analyst** via typed Pydantic DAG; validates JSON outputs; retries/repairs malformed LLM responses; logs tokens/latency/cost. |
| `portfolio-risk-svc` | 1 active (serialized per account) | Runs **Portfolio Manager** LLM synthesis + **Deterministic Risk Engine** (hard non-LLM guardrails, lot sizing, net currency exposure, drawdown halts, news/spread/weekend checks). **Sole authority** emitting `risk.order_approved`. |
| `execution-svc` | 1 active per broker account (leader-locked) | Executes orders via `BrokerAdapter`; enforces idempotency keys & order state machine; manages OCO SL/TP; runs continuous position reconciliation; executes emergency kill-switch (`flatten_all`). |
| `performance-analyst-svc` | 1 active (scheduled + worker) | Runs Daily Digest & Weekly Deep Review; computes attribution, calibration & missed-opportunity metrics; runs replay/backtest sandbox on candidate tweaks; creates versioned `ImprovementProposal` records. |
| `api-gateway-svc` | 1–N | FastAPI REST + WebSocket gateway for dashboard & bot; JWT/RBAC auth; serves trades, candles, cycle lineage, config versioning, approval actions, replay triggers, and kill-switch. |
| `telegram-bot-svc` | 1 active | Sends real-time fills, rejections, risk alerts, Daily/Weekly digests; handles inline Approve/Reject buttons (proposals & semi-auto orders); commands (`/status`, `/positions`, `/pause`, `/kill`, `/resume`, `/digest`). |
| `web-dashboard` | Static SPA served via Nginx/Caddy | React + Vite + TypeScript + Tailwind + TradingView Lightweight Charts: overview KPIs, live chart w/ markers, cycle audit inspector, Performance Analyst review & proposal diff/approval UI, risk config editor, kill-switch. |

---

## 3. Event Architecture & Complete Cycle Flow

### Standard Event Envelope (`EventEnvelope[T]`)
Every Redis Stream message carries a uniform JSON envelope:
```json
{
  "event_id": "01J...",
  "event_type": "market.candle_closed",
  "schema_version": "1.0",
  "run_id": "cyc_20261228_1200_EURUSD",
  "account_id": "paper_main",
  "config_version": "v1.4.0",
  "correlation_id": "01J...",
  "causation_id": "01J...",
  "occurred_at": "2026-12-28T12:00:02.145Z",
  "source": "market-data-svc",
  "idempotency_key": "candle:EURUSD:H4:2026-12-28T12:00:00Z",
  "payload": {}
}
```

### Redis Streams Event Catalog

| Stream | Event Types | Producer | Consumers | Retention / Policy |
|---|---|---|---|---|
| `stream:market` | `market.candle_closed`, `market.quote_snapshot`, `market.spread_alert` | `market-data-svc` | `cycle-orchestrator-svc`, `execution-svc` (paper fills), `api-gateway-svc` | Capped (`MAXLEN ~ 50k`), candle replay from DB |
| `stream:news` | `news.event_updated`, `news.headline_ingested`, `news.blackout_changed` | `news-calendar-svc` | `cycle-orchestrator-svc`, `agent-analysts-svc`, `portfolio-risk-svc`, `telegram-bot-svc` | Capped (`MAXLEN ~ 20k`) |
| `stream:cycles` | `cycle.started`, `cycle.analyst_requested`, `cycle.analyst_completed`, `cycle.analyst_failed`, `cycle.ready_for_pm`, `cycle.completed` | `cycle-orchestrator-svc`, `agent-analysts-svc` | `cycle-orchestrator-svc`, `agent-analysts-svc`, `portfolio-risk-svc`, `api-gateway-svc` | Persistent audit in Postgres |
| `stream:decisions` | `pm.proposal_created`, `risk.order_approved`, `risk.order_rejected`, `risk.halt_triggered`, `approval.requested`, `approval.resolved` | `portfolio-risk-svc`, `api-gateway-svc`, `telegram-bot-svc` | `execution-svc`, `telegram-bot-svc`, `api-gateway-svc`, `performance-analyst-svc` | Strictly acked; never auto-dropped |
| `stream:execution` | `order.submitted`, `order.filled`, `order.modified`, `order.cancelled`, `order.failed`, `position.closed`, `reconcile.drift_detected`, `system.kill_switch` | `execution-svc`, `api-gateway-svc`, `telegram-bot-svc` | `execution-svc`, `portfolio-risk-svc`, `performance-analyst-svc`, `telegram-bot-svc`, `api-gateway-svc` | Strictly acked; `system.kill_switch` high-priority |
| `stream:performance` | `performance.daily_digest`, `performance.weekly_review`, `performance.proposal_created`, `performance.proposal_backtested`, `config.promoted` | `performance-analyst-svc`, `api-gateway-svc`, `telegram-bot-svc` | `api-gateway-svc`, `telegram-bot-svc`, `cycle-orchestrator-svc`, `portfolio-risk-svc` | Persistent in Postgres |
| `stream:dlq` | `dlq.dead_letter` | Any consumer (after max retries) | `api-gateway-svc`, `telegram-bot-svc` | Manual inspection + replay endpoint |

**Reliability rules:** Exponential backoff retries (max 3 for transient, 0 for schema/hard-rule rejections), dead-letter routing to `stream:dlq` + Telegram alert, consumer-group `XAUTOCLAIM` recovery on restart, and DB-backed `idempotency_key` unique constraints on every write and order submission.

### End-to-End H4 Trading Cycle Sequence

```mermaid
sequenceDiagram
    participant MD as market-data-svc
    participant BUS as Redis Streams
    participant ORCH as cycle-orchestrator-svc
    participant AN as agent-analysts-svc
    participant PR as portfolio-risk-svc
    participant EX as execution-svc
    participant TG as telegram-bot-svc / Web

    MD->>BUS: market.candle_closed (H4, pair, indicators)
    BUS->>ORCH: Consume candle_closed
    Note over ORCH: Skip if outside 07-20 UTC, halted, or holiday
    ORCH->>BUS: cycle.started + 3x cycle.analyst_requested (run_id)
    par Parallel Analyst Execution
        BUS->>AN: Market Analyst -> MarketRegimeReport
        BUS->>AN: Trend Analyst -> TrendHypothesis
        BUS->>AN: News Analyst -> NewsMacroReport
    end
    AN->>BUS: 3x cycle.analyst_completed
    ORCH->>BUS: cycle.ready_for_pm (all reports + account snapshot)
    BUS->>PR: Consume ready_for_pm
    Note over PR: 1. Portfolio Manager LLM -> PortfolioProposal<br/>2. Deterministic Risk Engine -> RiskDecision
    alt Risk Approved (paper_auto or live_auto)
        PR->>BUS: risk.order_approved (exact lots, SL, TP, idempotency_key)
        BUS->>EX: Execute order via BrokerAdapter
        EX->>BUS: order.filled
        BUS->>TG: Notify fill + risk metrics
    else Semi-Auto Mode
        PR->>BUS: approval.requested (expires in 15m)
        BUS->>TG: Inline Approve / Reject buttons
        TG->>BUS: approval.resolved
        BUS->>EX: Execute if approved & still valid
    else Risk Rejected or No Trade
        PR->>BUS: risk.order_rejected (rule reasons)
        BUS->>TG: Log & show in dashboard (optional digest alert)
    end
```

---

## 4. Database Schema (PostgreSQL 16 + TimescaleDB)

```mermaid
erDiagram
    ACCOUNTS ||--o{ ORDERS : places
    ACCOUNTS ||--o{ POSITIONS : holds
    ACCOUNTS ||--o{ EQUITY_SNAPSHOTS : records
    CYCLES ||--o{ AGENT_RUNS : contains
    CYCLES ||--o{ PROPOSALS : produces
    PROPOSALS ||--o{ RISK_DECISIONS : evaluated_by
    RISK_DECISIONS ||--o| ORDERS : authorizes
    ORDERS ||--o{ FILLS : executes_as
    CONFIG_VERSIONS ||--o{ CYCLES : governs
    PERFORMANCE_REVIEWS ||--o{ IMPROVEMENT_PROPOSALS : suggests
    IMPROVEMENT_PROPOSALS }o--o| CONFIG_VERSIONS : promoted_to

    CANDLES {
        timestamptz ts PK
        text pair PK
        text timeframe PK
        numeric open
        numeric high
        numeric low
        numeric close
        bigint volume
        numeric spread_pips
        jsonb indicators
    }
    ACCOUNTS {
        text account_id PK
        text broker_type
        text mode
        text base_currency
        numeric balance
        numeric equity
        text status
    }
    CONFIG_VERSIONS {
        text version_id PK
        text scope
        jsonb risk_params
        jsonb prompt_bundle
        text status
        text approved_by
        timestamptz promoted_at
    }
    CYCLES {
        text run_id PK
        text account_id FK
        text pair
        text timeframe
        text config_version FK
        jsonb market_snapshot
        text status
        timestamptz started_at
        timestamptz completed_at
    }
    AGENT_RUNS {
        uuid id PK
        text run_id FK
        text agent_name
        text model_used
        text provider
        jsonb output_json
        int input_tokens
        int output_tokens
        numeric cost_usd
        int latency_ms
        text status
    }
    PROPOSALS {
        uuid id PK
        text run_id FK
        text pair
        text action
        text direction
        numeric entry_price
        numeric stop_loss
        numeric take_profit
        numeric target_risk_pct
        text rationale
        jsonb dissent_notes
    }
    RISK_DECISIONS {
        uuid id PK
        uuid proposal_id FK
        text decision
        numeric approved_units
        jsonb rule_checks
        text rejection_reason
        timestamptz decided_at
    }
    ORDERS {
        uuid id PK
        text idempotency_key UK
        text account_id FK
        uuid risk_decision_id FK
        text broker_order_id
        text pair
        text side
        text order_type
        numeric units
        numeric sl
        numeric tp
        text state
    }
    FILLS {
        uuid id PK
        uuid order_id FK
        numeric fill_price
        numeric spread_pips
        numeric slippage_pips
        numeric commission
        numeric swap
        timestamptz filled_at
    }
    POSITIONS {
        uuid id PK
        text account_id FK
        text broker_position_id
        text pair
        text side
        numeric units
        numeric entry_price
        numeric sl
        numeric tp
        numeric realized_pnl
        numeric swap_total
        text status
        timestamptz opened_at
        timestamptz closed_at
    }
    EQUITY_SNAPSHOTS {
        timestamptz ts PK
        text account_id PK
        numeric balance
        numeric equity
        numeric margin_used
        numeric drawdown_pct
    }
    ECONOMIC_EVENTS {
        text event_uid PK
        text currency
        text title
        text impact
        timestamptz scheduled_at
        text actual
        text forecast
        text previous
    }
    PERFORMANCE_REVIEWS {
        uuid id PK
        text period_type
        timestamptz period_start
        timestamptz period_end
        jsonb metrics
        jsonb attribution
        jsonb calibration
        text summary_md
    }
    IMPROVEMENT_PROPOSALS {
        uuid id PK
        uuid review_id FK
        text target_scope
        text hypothesis
        jsonb diff_patch
        jsonb backtest_metrics
        text status
        text reviewed_by
        text promoted_version FK
    }
```

- **TimescaleDB Hypertables:** `CANDLES`, `EQUITY_SNAPSHOTS`, and `QUOTE_TICKS` (optional, short 30-day retention).
- **Additional Operational Tables:** `USERS` (RBAC), `APPROVALS` (semi-auto & PA gates with TTL), `AUDIT_LOGS`, `IDEMPOTENCY_KEYS`, `TRADE_OUTCOMES` (links `run_id` → realized R-multiple, MFE/MAE, slippage).
- **Migrations:** Alembic managed from a single migration entrypoint.

---

## 5. Multi-Broker Adapter Architecture

All brokers sit behind one async `BrokerAdapter` protocol inside `packages/forex_core`:

```python
class BrokerAdapter(Protocol):
    async def connect(self) -> None: ...
    async def get_candles(self, pair: str, tf: Timeframe, limit: int) -> list[Candle]: ...
    async def get_quote(self, pair: str) -> Quote: ...
    async def get_account(self) -> AccountState: ...
    async def get_positions(self) -> list[Position]: ...
    async def place_order(self, order: OrderRequest) -> OrderResult: ...
    async def modify_sl_tp(self, position_id: str, sl: Decimal | None, tp: Decimal | None) -> OrderResult: ...
    async def close_position(self, position_id: str, units: Decimal | None = None) -> OrderResult: ...
    async def close_all_positions(self, reason: str) -> list[OrderResult]: ...
```

| Adapter | Deployment / Connectivity | Key Engineering Details |
|---|---|---|
| **PaperSimulatorAdapter** *(Phase 1)* | In-process inside `execution-svc`, fed by live `market-data-svc` quotes | Uses **bid/ask** (not mid!), configurable slippage (baseline + volatility/news multiplier), commission per lot, and daily 21:00 UTC triple-Wed rollover swap. Exact same interface as live brokers. |
| **CTraderAdapter** *(Live Target A)* | Native Linux container over cTrader Open API (WebSocket / Protobuf or JSON) | Automated OAuth2 token refresh, heartbeat management, volume normalized in cents of base unit (`1 lot = 100_000 units`), native server-side SL/TP. |
| **IBKRAdapter** *(Live Target B)* | Sidecar **IB Gateway** container (with IBC auto-login) + `ib_async` Python driver | Handles `IDEALPRO` FX spot contracts, bracket/OCO orders, reconnect state resync, and IBKR minimum lot/precision rules. |
| **MT5Adapter** *(Live Target C)* | **Isolated Windows/Wine Bridge Node** running official `MetaTrader5` Python lib behind authenticated mTLS/gRPC or REST *(or optional MetaApi cloud bridge)* | Keeps Windows/MT5 terminal quirks completely isolated from the Linux microservices cluster. Maps symbol suffixes (e.g., `EURUSD.m`), filling modes (`IOC`/`FOK`), and ticket IDs. |

**Order State Machine:** `created` → `pending_submit` → `submitted` → (`partially_filled` | `filled` | `cancelled` | `rejected` | `expired`). Every execution cycle reconciles internal `positions` vs. broker truth every 60 seconds and emits `reconcile.drift_detected` (+ Telegram alert + pause new entries) on any mismatch.

---

## 6. Multi-Provider LLM Gateway & Agent Contracts

### Provider-Agnostic Routing (`packages/forex_core/llm`)
- Supports **Gemini**, **OpenAI**, **Anthropic**, and any **OpenAI-compatible** endpoint (for future local models or proxies).
- Configured declaratively via `llm_routing` config (no code changes to swap models):

| Agent | Default Model Tier | Fallback Chain | Timeout | Temperature |
|---|---|---|---|---|
| **Market Analyst** | Fast / structured (e.g., Gemini Flash / GPT-4o-mini / Haiku) | Secondary provider fast tier | 20s | `0.1` |
| **Trend Analyst** | Fast / structured | Secondary provider fast tier | 20s | `0.1` |
| **Forex News Analyst** | Fast / structured | Secondary provider fast tier | 20s | `0.1` |
| **Portfolio Manager** | Reasoning tier (e.g., Gemini Pro / Claude Sonnet / OpenAI reasoning) | Secondary provider reasoning tier | 45s | `0.15` |
| **Performance Analyst** | Reasoning tier | Secondary provider reasoning tier | 90s | `0.2` |

- **Strict Validation:** Uses structured JSON schema output; if Pydantic validation fails, triggers **1 automated schema-repair retry** before marking the agent run `failed`.
- **Degraded Policy:** If `News Analyst` fails, deterministic calendar blackout rules still run and PM flags `degraded_news_context` (configurable: `skip_trade` by default for safety). If `Market` or `Trend` analyst fails, cycle aborts safely with `no_trade`.
- **Cost & Token Guardrail:** Daily USD budget cap per environment tracked in `AGENT_RUNS`; exceeding cap alerts Telegram and pauses LLM cycles.

### Core Agent Output Contracts (Pydantic v2)
- **`MarketRegimeReport`**: `pair`, `timeframe`, `regime` (`trending_up` | `trending_down` | `ranging` | `high_vol_chop` | `illiquid`), `volatility_state`, `spread_quality`, `key_levels`, `intermarket_bias`, `tradeability_score` (`0..100`), `evidence_refs`.
- **`TrendHypothesis`**: `pair`, `direction` (`long` | `short` | `neutral`), `mtf_alignment` (`d1`, `h4`, `h1`), `setup_type`, `entry_zone`, `invalidation_sl`, `targets` (`tp1`, `tp2`), `expected_rr`, `conviction` (`0.0..1.0`), `expires_at`, `evidence_refs`.
- **`NewsMacroReport`**: `affected_currencies`, `blackout_status` (`clear` | `caution` | `blackout`), `upcoming_events`, `central_bank_bias`, `sentiment_score` (`-1.0..1.0`), `narrative_summary`, `evidence_refs`.
- **`PortfolioProposal`**: `action` (`no_trade` | `open` | `manage`), list of `TradeIntent` / `PositionAction` items with `pair`, `direction`, `order_type`, `entry`, `sl`, `tp`, `target_risk_pct`, `priority`, `rationale`, `dissent_notes`, `confidence`.
- **`RiskDecision`**: (Non-LLM) `status` (`approved` | `resized` | `rejected`), `approved_units`, `computed_risk_pct`, `rule_checks` (list of `{rule, passed, actual, limit, note}`), `rejection_reason`.
- **`PerformanceReview` & `ImprovementProposal`**: Period metrics (expectancy in R, profit factor, win rate, Sharpe/Sortino, max DD, avg slippage), attribution slices (pair / session / regime / setup), agent conviction calibration, missed-opportunity audit on rejected signals, and versioned `diff_patch` proposals validated via replay sandbox.

---

## 7. Configurable Deterministic Risk Engine

Defaults are loaded from the active `CONFIG_VERSIONS` row in PostgreSQL and **bounded by immutable hard ceilings** in Python code (even a bad DB patch or approved proposal cannot exceed the hard ceiling without a code deploy):

| Parameter | Configurable Default | Immutable Hard Ceiling |
|---|---|---|
| `risk_per_trade_pct` | `0.5%` | `<= 2.0%` |
| `max_net_currency_risk_pct` | `1.5%` | `<= 4.0%` |
| `max_open_positions` | `4` | `<= 10` |
| `max_positions_per_pair` | `1` | `<= 2` |
| `daily_drawdown_halt_pct` | `-2.0%` | `>= -5.0%` |
| `weekly_drawdown_halt_pct` | `-5.0%` | `>= -10.0%` |
| `min_risk_reward_ratio` | `1.5` | `>= 1.0` |
| `max_spread_multiplier` | `2.0x` rolling 24h median | `<= 4.0x` |
| `news_blackout_before_min` / `after_min` | `30m` / `30m` | `>= 5m` each |
| `entry_window_utc` | `07:00–20:00` (Mon–Fri) | Configurable |
| `friday_no_new_entries_utc` | `19:00` | Configurable |
| `weekend_policy` | `hold_with_sl` (or `flatten_friday`) | Configurable |
| `max_daily_llm_cost_usd` | `$10.00` (configurable) | Configurable |

**Position sizing formula (non-LLM, exact `Decimal` math):**
$$\text{Units} = \left\lfloor \frac{\text{Equity} \times \text{risk\_pct}}{\text{SL Distance (in quote currency)} \times \text{Quote-to-Account Conversion Rate}} \right\rfloor$$
rounded down to the broker's exact `lot_step` and clamped by `max_leverage` and `free_margin`.

---

## 8. API, WebSocket, Telegram & Web Dashboard Spec

### REST API (`api-gateway-svc` — `/api/v1`)
- **Auth:** `POST /auth/login`, `POST /auth/refresh`, `GET /auth/me` (JWT + role: `admin` / `viewer`)
- **Dashboard & Portfolio:** `GET /accounts`, `GET /accounts/{id}/equity-curve`, `GET /positions`, `GET /orders`, `GET /fills`
- **Market & News:** `GET /candles?pair=&tf=&from=&to=`, `GET /news/events`, `GET /news/blackouts`
- **Cycles & Audit:** `GET /cycles`, `GET /cycles/{run_id}` (full snapshot + all agent JSONs + risk checks + outcome), `POST /cycles/trigger`, `POST /replay/start`
- **Approvals & Governance:** `GET /approvals/pending`, `POST /approvals/{id}/resolve`, `GET /reviews`, `GET /proposals`, `POST /proposals/{id}/approve`, `POST /proposals/{id}/reject`
- **Config & Safety:** `GET /config/active`, `GET /config/versions`, `POST /config/rollback/{version_id}`, `POST /system/pause`, `POST /system/resume`, `POST /system/kill-switch` (requires confirmation header/token)
- **Realtime WS:** `WS /ws/live` (streams quotes, open P&L ticks, cycle status, alerts, and approval events)
- **Health:** `GET /healthz`, `GET /readyz`, `GET /metrics` (Prometheus)

### Telegram Bot Commands (`telegram-bot-svc`)
- Authorized chat ID allowlist only (ignores all unauthorized senders).
- Commands: `/status`, `/positions`, `/risk`, `/digest`, `/proposals`, `/pause`, `/resume`, `/kill` (2-step confirm inline button for flatten-all).
- Interactive inline keyboards for:
  - Semi-auto trade approvals (`Approve` / `Reject` with auto-expiry timer)
  - Performance Analyst `ImprovementProposal` reviews (`View Diff` / `Approve` / `Reject`)

### Web Dashboard Views (`web-dashboard` — Standalone Vite / Vercel / Netlify SPA)
- Configured via `VITE_API_BASE_URL` and `VITE_WS_URL` (with `vite.config.ts` local proxy + `vercel.json` SPA rewrites) and JWT login backed by DB-seeded `admin` user on `api-gateway-svc` startup.
1. **Overview:** Account equity/balance, **equity curve area chart**, **daily/weekly drawdown gauges** vs. limits, open positions, active currency exposure heatmap (`USD`, `EUR`, `GBP`, `JPY`, `CHF`, `AUD`, `CAD`, `NZD`), **pending semi-auto trade approval queue**, **news blackout & economic calendar table**, and kill-switch button.
2. **Chart & Signals:** TradingView Lightweight Charts candlestick view (`H1`/`H4`/`D1`) overlaid with entry/SL/TP levels, past fills, and regime shading.
3. **Cycle Inspector:** Filterable timeline of every `run_id` showing raw inputs, Market/Trend/News outputs side-by-side, PM rationale + dissent notes, Risk Engine rule-by-rule checklist, and **Manual Trigger Cycle** control.
4. **Performance Lab:** Daily/Weekly review reports, R-multiple histogram, profit factor, attribution charts, **Run Replay/Backtest** trigger (`POST /api/v1/replay/run`), and `ImprovementProposal` diff + Approve/Reject controls.
5. **Config & Operations:** **Live Risk Config parameter editor** (validated against `RiskHardCeilings` to create a new active version), version history & rollback, pause/resume controls.

---

## 9. Security & Reliability Guardrails

- **Secrets:** Environment variables / Docker secrets only; broker credentials encrypted at rest in DB if multi-account. Never logged or sent to LLMs.
- **Zero Direct LLM-to-Broker Path:** Only `execution-svc` holds broker trading credentials, and it only executes events carrying a valid `risk_decision_id` verified against PostgreSQL (`decision IN ('approved', 'resized')`).
- **Fail-Safe Defaults:** Network disconnect, stale quotes (> 2× timeframe threshold), broker drift, DB unreachable, or unhandled exception → **halt new entries** immediately and alert Telegram (existing server-side SL/TP remain live at the broker).
- **Kill-Switch Dual Path:** Accessible via both Web Dashboard and Telegram Bot, sets a durable `halted=true` flag in Postgres + Redis immediately, cancels pending entry orders, and optionally flattens open positions.

---

## 10. Proposed Monorepo Layout

```text
forex-agents/
├── docker-compose.yml              # Full local stack (Postgres+Timescale, Redis, all services)
├── docker-compose.observability.yml# Optional Prometheus + Grafana profile
├── .env.example
├── pyproject.toml                  # Shared tooling (ruff, mypy, pytest)
├── packages/
│   └── forex_core/                 # Shared contracts, events, LLM gateway, risk math, broker protocol, DB models
│       ├── contracts/              # Pydantic v2 agent & domain schemas
│       ├── events/                 # Redis Streams transport, envelopes, DLQ helpers
│       ├── llm/                    # Multi-provider router (Gemini/OpenAI/Anthropic/compat) + cost tracker
│       ├── indicators/             # Pure deterministic TA (EMA, ATR, ADX, RSI, S/R, median spread)
│       ├── risk/                   # Pure deterministic risk rules, correlation & sizing math
│       ├── brokers/                # BrokerAdapter Protocol + PaperSimulatorAdapter
│       ├── db/                     # SQLAlchemy 2.0 async models + Alembic migrations
│       └── observability/          # Structured logging, run_id context, Prometheus metrics
├── services/
│   ├── market_data_svc/
│   ├── news_calendar_svc/
│   ├── cycle_orchestrator_svc/
│   ├── agent_analysts_svc/         # Market, Trend, News Analyst runners + versioned prompts
│   ├── portfolio_risk_svc/         # Portfolio Manager runner + Risk Engine gate
│   ├── execution_svc/              # Paper, cTrader, IBKR, MT5-bridge client + reconciler
│   ├── performance_analyst_svc/    # Daily/Weekly review + attribution + replay sandbox
│   ├── api_gateway_svc/            # FastAPI REST + WebSocket
│   └── telegram_bot_svc/           # Bot commands + inline approvals + alerts
├── bridges/
│   └── mt5_windows_bridge/         # Isolated MT5 gRPC/REST bridge (runs on Windows/Wine host)
├── apps/
│   └── web_dashboard/              # React + Vite + TypeScript + Tailwind + Lightweight Charts
├── configs/
│   ├── default_risk.yaml
│   ├── default_llm_routing.yaml
│   └── pairs.yaml
└── tests/
    ├── unit/
    ├── integration/                # Redis Streams + Postgres end-to-end tests
    └── replay/                     # Deterministic historical cycle replay & baseline benchmark
```

---

## 11. Phased Implementation Roadmap & Exit Criteria

| Phase | Scope | Exit Criteria (Definition of Done) |
|---|---|---|
| **Phase 0: Foundation** | Monorepo scaffold, Docker Compose (`Postgres+Timescale`, `Redis`), `forex_core` setup, CI checks (`ruff`, `mypy`, `pytest`). | `docker compose up` healthy; Alembic migrates cleanly; smoke test passes. |
| **Phase 1: Data, Events & Contracts** | Event bus layer, typed Pydantic contracts, `market-data-svc` (historical loader + indicator engine), `news-calendar-svc` (calendar + blackout state machine). | Candles & indicators populate TimescaleDB; `market.candle_closed` and `news.blackout_changed` flow end-to-end with DLQ verified. |
| **Phase 2: Risk Engine & Paper Execution** | Deterministic `portfolio-risk-svc` (risk gate), `execution-svc` with `PaperSimulatorAdapter` (spread/slippage/swap/OCO), reconciler, kill-switch. | Unit & integration tests prove LLMs cannot bypass risk caps, correlated USD bets are capped, daily/weekly halts trigger, and kill-switch flattens safely. |
| **Phase 3: Multi-Provider LLM & All 5 Agents** | LLM gateway (Gemini/OpenAI/Anthropic routing + fallback + cost tracker), `cycle-orchestrator-svc`, `agent-analysts-svc` (1–3), PM inside `portfolio-risk-svc`, `performance-analyst-svc` (daily/weekly + replay sandbox). | Full simulated `H4` cycle completes deterministically with persisted lineage (`run_id`), Daily/Weekly reviews produce valid `ImprovementProposal` records. |
| **Phase 4: Interfaces (API, Telegram, Web)** | `api-gateway-svc` (REST + WS + JWT), `telegram-bot-svc` (alerts + inline approvals + `/kill`), `web-dashboard` (all 5 views). | Live end-to-end flow controllable from both Browser and Telegram; approvals promote config versions; charts display fills & levels. |
| **Phase 5: Historical Replay & Benchmark** | Multi-month out-of-sample replay across trending & ranging regimes vs. simple baseline (e.g., EMA crossover / buy-and-hold). | Reproducible evaluation report verifying agent value-add, cost/trade, drawdown profile, and calibrated risk limits before forward testing. |
| **Phase 6: Live Broker Drivers & Forward Paper** | Build & certify adapters in order chosen (**cTrader** / **IBKR** / **MT5 bridge**), run **4–8+ weeks** live-feed `paper_auto`, then graduate to `live_semi_auto`. | Clean reconciliation (<0 drift), verified slippage parity vs. simulator, and signed-off readiness checklist before live capital. |

---

## 12. Final Pre-Build Sign-Off

The design is ready to close out. Only **3 tiny implementation defaults** to confirm (or accept as shown):

1. **Event Bus:** `Redis 7 Streams` *(recommended default above)* or `NATS JetStream`?
2. **Web Dashboard Stack:** `React + Vite + TypeScript + Tailwind + Lightweight Charts` *(recommended)* or `Next.js`?
3. **Phase 6 Live Broker Order:** Which live adapter should we prioritize **first** after Paper Simulator — `cTrader`, `IBKR`, or `MT5 Bridge`? *(All three share the exact same `BrokerAdapter` interface.)*

Reply **"Approved"** (plus any tweaks to the 3 defaults above, if desired) and we will close out the design and kick off **Phase 0**.
