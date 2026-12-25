# Web Dashboard (Phase 4)

Stack locked in from the approved design specification:
- **React + Vite + TypeScript + Tailwind CSS**
- **TradingView Lightweight Charts** (candlesticks, entry/SL/TP overlays, fills, regime shading)
- Connected to `services/api_gateway_svc` (`/api/v1` REST + `/ws/live` WebSocket)

Planned views:
1. Overview (equity, DD gauges, currency exposure heatmap, blackouts, kill-switch)
2. Chart & Signals
3. Cycle Inspector (`run_id` audit trail)
4. Performance Lab (daily/weekly reviews, attribution, calibration, proposal diffs/approvals)
5. Config & Operations (versioned risk settings, LLM routing/cost, broker health, DLQ)
