export interface Account {
  account_id: string;
  broker_type: string;
  mode: string;
  base_currency: string;
  balance: string;
  equity: string;
  halted: boolean;
  status: string;
  updated_at: string;
}

export interface EquityPoint {
  ts: string;
  account_id: string;
  balance: string;
  equity: string;
  margin_used: string;
  drawdown_pct: string;
}

export interface Position {
  position_id: string;
  account_id: string;
  pair: string;
  side: string;
  units: string;
  entry_price: string;
  sl: string | null;
  tp: string | null;
  realized_pnl: string;
  status: string;
  opened_at: string;
}

export interface CandlePoint {
  ts: string;
  pair: string;
  timeframe: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  spread_pips: number;
}

export interface NewsEvent {
  event_uid: string;
  currency: string;
  title: string;
  impact: string;
  scheduled_at: string;
  actual: string | null;
  forecast: string | null;
  previous: string | null;
}

export interface BlackoutItem {
  currency: string;
  status: string;
  minutes_to_next_event: number | null;
  next_event_title: string | null;
}

export interface PendingApproval {
  id: string;
  kind: string;
  ref_id: string;
  status: string;
  requested_at: string;
  expires_at: string;
}

export interface CycleSummary {
  run_id: string;
  account_id: string;
  pair: string;
  timeframe: string;
  config_version: string;
  status: string;
  started_at: string;
  completed_at: string | null;
}

export interface CycleDetail {
  run_id: string;
  pair: string;
  timeframe: string;
  status: string;
  config_version: string;
  agent_runs: Array<{
    agent_name: string;
    provider: string;
    model_used: string;
    output_json: Record<string, unknown> | null;
    cost_usd: string;
    latency_ms: number;
    status: string;
  }>;
  proposals: Array<{
    id: string;
    action: string;
    direction: string | null;
    rationale: string;
    dissent_notes: string[];
  }>;
  risk_decisions: Array<{
    id: string;
    decision: string;
    approved_units: string;
    rule_checks: Array<{
      rule: string;
      passed: boolean;
      actual: string;
      limit: string;
    }>;
    rejection_reason: string | null;
  }>;
}

export interface PerformanceReview {
  id: string;
  period_type: string;
  period_start: string;
  period_end: string;
  metrics: Record<string, number>;
  attribution: Record<string, unknown>;
  calibration: Record<string, unknown>;
  summary_md: string;
}

export interface ImprovementProposal {
  proposal_id: string;
  target_scope: string;
  hypothesis: string;
  diff_patch: Record<string, unknown>;
  backtest_metrics: Record<string, unknown>;
  status: string;
  reviewed_by: string | null;
  promoted_version: string | null;
}

export interface ReplaySummary {
  strategy_name: string;
  bars_processed: number;
  signals_generated: number;
  orders_filled: number;
  rejected_signals: number;
  metrics: Record<string, number>;
  equity_curve: Array<{ ts: string; equity: string }>;
}

export interface ConfigVersion {
  version_id: string;
  scope: string;
  risk_params: Record<string, unknown>;
  status: string;
  approved_by: string | null;
}

export interface MetaInfo {
  version: string;
  autonomy_mode: string;
  display_timezone: string;
  primary_timeframe: string;
  enabled_pairs: string[];
  risk_config_version: string;
}
