import { FormEvent, useEffect, useState } from "react";
import {
  Activity,
  AlertOctagon,
  BarChart3,
  CandlestickChart as ChartIcon,
  CheckCircle2,
  PauseCircle,
  Play,
  PlayCircle,
  Settings as SettingsIcon,
  ShieldAlert
} from "lucide-react";
import { api, getWebSocketUrl } from "./api";
import { CandlestickChart } from "./components/CandlestickChart";
import { EquityCurveChart } from "./components/EquityCurveChart";
import type {
  Account,
  BlackoutItem,
  CandlePoint,
  ConfigVersion,
  CycleDetail,
  CycleSummary,
  EquityPoint,
  ImprovementProposal,
  MetaInfo,
  NewsEvent,
  PendingApproval,
  PerformanceReview,
  Position,
  ReplaySummary
} from "./types";

type Tab = "overview" | "charts" | "cycles" | "performance" | "config";
const CURRENCIES = ["USD", "EUR", "GBP", "JPY", "CHF", "AUD", "CAD", "NZD"];

export function App() {
  const [token, setToken] = useState<string | null>(api.getToken());
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);

  const [tab, setTab] = useState<Tab>("overview");
  const [meta, setMeta] = useState<MetaInfo | null>(null);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [equityPoints, setEquityPoints] = useState<EquityPoint[]>([]);
  const [positions, setPositions] = useState<Position[]>([]);
  const [blackouts, setBlackouts] = useState<BlackoutItem[]>([]);
  const [newsEvents, setNewsEvents] = useState<NewsEvent[]>([]);
  const [approvals, setApprovals] = useState<PendingApproval[]>([]);

  const [selectedPair, setSelectedPair] = useState("EUR/USD");
  const [selectedTf, setSelectedTf] = useState("H4");
  const [candles, setCandles] = useState<CandlePoint[]>([]);
  const [cycles, setCycles] = useState<CycleSummary[]>([]);
  const [selectedCycle, setSelectedCycle] = useState<CycleDetail | null>(null);

  const [reviews, setReviews] = useState<PerformanceReview[]>([]);
  const [proposals, setProposals] = useState<ImprovementProposal[]>([]);
  const [replayResult, setReplayResult] = useState<ReplaySummary | null>(null);

  const [activeCfg, setActiveCfg] = useState<ConfigVersion | null>(null);
  const [cfgVersions, setCfgVersions] = useState<ConfigVersion[]>([]);
  const [riskDraft, setRiskDraft] = useState<Record<string, string>>({});
  const [wsConnected, setWsConnected] = useState(false);
  const [killModalOpen, setKillModalOpen] = useState(false);
  const [statusBanner, setStatusBanner] = useState<string | null>(null);

  async function loadAll() {
    try {
      const [m, accs, pos, cycs, revs, props, cfg, vers, blk, evs, apprs] = await Promise.all([
        api.meta(),
        api.accounts(),
        api.positions("open"),
        api.cycles(),
        api.reviews(),
        api.proposals(),
        api.activeConfig(),
        api.configVersions(),
        api.newsBlackouts(),
        api.newsEvents(),
        api.pendingApprovals()
      ]);
      setMeta(m);
      setAccounts(accs);
      setPositions(pos);
      setCycles(cycs);
      setReviews(revs);
      setProposals(props);
      setActiveCfg(cfg);
      setCfgVersions(vers);
      setBlackouts(blk);
      setNewsEvents(evs);
      setApprovals(apprs);

      if (accs[0]) {
        const curve = await api.equityCurve(accs[0].account_id);
        setEquityPoints(curve);
      }

      const rp = cfg.risk_params ?? {};
      setRiskDraft({
        risk_per_trade_pct: String(rp.risk_per_trade_pct ?? "0.5"),
        max_net_currency_risk_pct: String(rp.max_net_currency_risk_pct ?? "1.5"),
        max_open_positions: String(rp.max_open_positions ?? "4"),
        daily_drawdown_halt_pct: String(rp.daily_drawdown_halt_pct ?? "-2.0"),
        weekly_drawdown_halt_pct: String(rp.weekly_drawdown_halt_pct ?? "-5.0"),
        min_risk_reward_ratio: String(rp.min_risk_reward_ratio ?? "1.5"),
        max_spread_multiplier: String(rp.max_spread_multiplier ?? "2.0"),
        news_blackout_before_min: String(rp.news_blackout_before_min ?? "30"),
        news_blackout_after_min: String(rp.news_blackout_after_min ?? "30")
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to load data";
      if (msg.startsWith("401")) {
        api.setToken(null);
        setToken(null);
      } else {
        setStatusBanner(msg);
      }
    }
  }

  useEffect(() => {
    if (!token) return;
    void loadAll();
  }, [token]);

  useEffect(() => {
    if (!token) return;
    void api.candles(selectedPair, selectedTf).then(setCandles).catch(() => setCandles([]));
  }, [token, selectedPair, selectedTf]);

  useEffect(() => {
    if (!token) return;
    const ws = new WebSocket(getWebSocketUrl());
    ws.onopen = () => setWsConnected(true);
    ws.onclose = () => setWsConnected(false);
    ws.onmessage = () => void loadAll();
    return () => ws.close();
  }, [token]);

  async function handleLogin(e: FormEvent) {
    e.preventDefault();
    setAuthError(null);
    try {
      const res = await api.login(username, password);
      api.setToken(res.access_token);
      setToken(res.access_token);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Login failed");
    }
  }

  async function handleSaveRisk(e: FormEvent) {
    e.preventDefault();
    setStatusBanner(null);
    try {
      await api.updateRiskConfig({
        risk_per_trade_pct: riskDraft.risk_per_trade_pct,
        max_net_currency_risk_pct: riskDraft.max_net_currency_risk_pct,
        max_open_positions: Number(riskDraft.max_open_positions),
        daily_drawdown_halt_pct: riskDraft.daily_drawdown_halt_pct,
        weekly_drawdown_halt_pct: riskDraft.weekly_drawdown_halt_pct,
        min_risk_reward_ratio: riskDraft.min_risk_reward_ratio,
        max_spread_multiplier: riskDraft.max_spread_multiplier,
        news_blackout_before_min: Number(riskDraft.news_blackout_before_min),
        news_blackout_after_min: Number(riskDraft.news_blackout_after_min)
      });
      setStatusBanner("Risk configuration updated and promoted as new active version.");
      await loadAll();
    } catch (err) {
      setStatusBanner(err instanceof Error ? err.message : "Failed to update risk config");
    }
  }

  if (!token) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 p-4">
        <form
          onSubmit={handleLogin}
          className="w-full max-w-sm space-y-4 rounded-xl border border-slate-800 bg-slate-900 p-6 shadow-xl"
        >
          <h1 className="text-xl font-semibold text-white">Forex Multi-Agent Desk</h1>
          <p className="text-xs text-slate-400">Sign in to inspect cycles, risk, and live positions.</p>
          {authError && (
            <div className="rounded bg-red-950/70 px-3 py-2 text-xs text-red-300">{authError}</div>
          )}
          <input
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder="Username"
          />
          <input
            type="password"
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="Password"
          />
          <button
            type="submit"
            className="w-full rounded-lg bg-emerald-600 py-2 text-sm font-medium text-white hover:bg-emerald-500"
          >
            Sign In
          </button>
        </form>
      </div>
    );
  }

  const primaryAcc = accounts[0];
  const pairPositions = positions.filter((p) => p.pair === selectedPair);
  const latestCurvePoint = equityPoints[equityPoints.length - 1];
  const currentDd = Math.abs(Number(latestCurvePoint?.drawdown_pct ?? "0"));
  const dailyLimit = Math.abs(Number(activeCfg?.risk_params?.daily_drawdown_halt_pct ?? 2.0));
  const weeklyLimit = Math.abs(Number(activeCfg?.risk_params?.weekly_drawdown_halt_pct ?? 5.0));

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-800 bg-slate-900/70 px-6 py-3">
        <div className="flex items-center gap-3">
          <Activity className="h-5 w-5 text-emerald-400" />
          <span className="font-semibold tracking-tight">Forex Multi-Agent Desk</span>
          <span className="rounded-full bg-slate-800 px-2.5 py-0.5 text-xs text-slate-300">
            {meta?.autonomy_mode ?? "paper_auto"}
          </span>
          <span
            className={`rounded-full px-2 py-0.5 text-xs ${
              wsConnected ? "bg-emerald-950 text-emerald-300" : "bg-slate-800 text-slate-400"
            }`}
          >
            {wsConnected ? "WS Live" : "WS Offline"}
          </span>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={() => void api.pause("dashboard_pause").then(loadAll)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-700/60 bg-amber-950/50 px-3 py-1.5 text-xs font-medium text-amber-200 hover:bg-amber-900/60"
          >
            <PauseCircle className="h-4 w-4" /> Pause
          </button>
          <button
            onClick={() => void api.resume("dashboard_resume").then(loadAll)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-700/60 bg-emerald-950/50 px-3 py-1.5 text-xs font-medium text-emerald-200 hover:bg-emerald-900/60"
          >
            <PlayCircle className="h-4 w-4" /> Resume
          </button>
          <button
            onClick={() => setKillModalOpen(true)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-red-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-500"
          >
            <AlertOctagon className="h-4 w-4" /> Kill Switch
          </button>
        </div>
      </header>

      <nav className="flex gap-1 border-b border-slate-800 bg-slate-900/40 px-6 py-2">
        {(
          [
            ["overview", "Overview", Activity],
            ["charts", "Chart & Signals", ChartIcon],
            ["cycles", "Cycle Inspector", ShieldAlert],
            ["performance", "Performance Lab", BarChart3],
            ["config", "Config & Ops", SettingsIcon]
          ] as const
        ).map(([id, label, Icon]) => (
          <button
            key={id}
            onClick={() => setTab(id)}
            className={`inline-flex items-center gap-2 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
              tab === id
                ? "bg-slate-800 text-white"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <Icon className="h-3.5 w-3.5" /> {label}
          </button>
        ))}
      </nav>

      {statusBanner && (
        <div className="mx-6 mt-4 rounded-lg border border-amber-700 bg-amber-950/50 px-4 py-2 text-xs text-amber-200">
          {statusBanner}
        </div>
      )}

      <main className="mx-auto max-w-7xl space-y-6 p-6">
        {tab === "overview" && (
          <div className="space-y-6">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <KpiCard title="Equity" value={`$${primaryAcc?.equity ?? "0.00"}`} />
              <KpiCard title="Balance" value={`$${primaryAcc?.balance ?? "0.00"}`} />
              <KpiCard title="Open Positions" value={String(positions.length)} />
              <KpiCard
                title="System Status"
                value={primaryAcc?.halted ? "HALTED" : "ACTIVE"}
                highlight={primaryAcc?.halted ? "red" : "green"}
              />
            </div>

            <div className="grid gap-4 lg:grid-cols-3">
              <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-2">
                <h2 className="mb-3 text-sm font-semibold text-slate-200">Equity Curve</h2>
                <EquityCurveChart points={equityPoints} />
              </section>
              <section className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
                <h2 className="text-sm font-semibold text-slate-200">Drawdown Gauges</h2>
                <GaugeBar label="Daily Drawdown" current={currentDd} limit={dailyLimit} />
                <GaugeBar label="Weekly Drawdown" current={currentDd} limit={weeklyLimit} />
                <div className="pt-2">
                  <h3 className="mb-2 text-xs font-semibold text-slate-300">
                    Currency Blackout Status
                  </h3>
                  <div className="grid grid-cols-4 gap-1.5 text-[11px]">
                    {blackouts.map((b) => (
                      <div
                        key={b.currency}
                        className={`rounded border px-2 py-1 text-center font-mono ${
                          b.status === "blackout"
                            ? "border-red-700 bg-red-950/60 text-red-300"
                            : b.status === "caution"
                            ? "border-amber-700 bg-amber-950/60 text-amber-300"
                            : "border-slate-800 bg-slate-950 text-emerald-400"
                        }`}
                      >
                        {b.currency}: {b.status}
                      </div>
                    ))}
                  </div>
                </div>
              </section>
            </div>

            {approvals.length > 0 && (
              <section className="rounded-xl border border-amber-800/60 bg-amber-950/20 p-4">
                <h2 className="mb-3 text-sm font-semibold text-amber-300">
                  Pending Semi-Auto Trade Approvals
                </h2>
                <div className="space-y-2 text-xs">
                  {approvals.map((a) => (
                    <div
                      key={a.id}
                      className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950 p-3"
                    >
                      <div>
                        <span className="font-mono font-semibold">{a.ref_id}</span>{" "}
                        <span className="text-slate-400">({a.kind})</span>
                      </div>
                      <div className="flex gap-2">
                        <button
                          onClick={() => void api.resolveApproval(a.id, true).then(loadAll)}
                          className="rounded bg-emerald-600 px-2.5 py-1 text-white hover:bg-emerald-500"
                        >
                          Approve
                        </button>
                        <button
                          onClick={() => void api.resolveApproval(a.id, false).then(loadAll)}
                          className="rounded bg-slate-800 px-2.5 py-1 text-slate-200 hover:bg-slate-700"
                        >
                          Reject
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              </section>
            )}

            <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <h2 className="mb-3 text-sm font-semibold text-slate-200">
                Currency Exposure Universe
              </h2>
              <div className="grid grid-cols-4 gap-2 sm:grid-cols-8">
                {CURRENCIES.map((ccy) => {
                  const count = positions.filter((p) => p.pair.includes(ccy)).length;
                  return (
                    <div
                      key={ccy}
                      className="rounded-lg border border-slate-800 bg-slate-950 p-3 text-center"
                    >
                      <div className="text-xs font-semibold text-slate-300">{ccy}</div>
                      <div className="mt-1 text-sm font-mono text-emerald-400">{count} pos</div>
                    </div>
                  );
                })}
              </div>
            </section>

            <section className="grid gap-4 lg:grid-cols-2">
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
                <h2 className="mb-3 text-sm font-semibold text-slate-200">Open Positions</h2>
                {positions.length === 0 ? (
                  <p className="text-xs text-slate-400">No open positions.</p>
                ) : (
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-800 text-slate-400">
                        <tr>
                          <th className="py-2">Pair</th>
                          <th>Side</th>
                          <th>Units</th>
                          <th>Entry</th>
                          <th>SL</th>
                          <th>TP</th>
                        </tr>
                      </thead>
                      <tbody>
                        {positions.map((p) => (
                          <tr key={p.position_id} className="border-b border-slate-800/60">
                            <td className="py-2 font-medium">{p.pair}</td>
                            <td className="uppercase">{p.side}</td>
                            <td className="font-mono">{p.units}</td>
                            <td className="font-mono">{p.entry_price}</td>
                            <td className="font-mono text-red-400">{p.sl ?? "-"}</td>
                            <td className="font-mono text-emerald-400">{p.tp ?? "-"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
                <h2 className="mb-3 text-sm font-semibold text-slate-200">
                  Upcoming Economic Calendar
                </h2>
                {newsEvents.length === 0 ? (
                  <p className="text-xs text-slate-400">No upcoming calendar events ingested.</p>
                ) : (
                  <div className="max-h-60 overflow-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-800 text-slate-400">
                        <tr>
                          <th className="py-2">CCY</th>
                          <th>Impact</th>
                          <th>Event</th>
                          <th>Scheduled (UTC)</th>
                        </tr>
                      </thead>
                      <tbody>
                        {newsEvents.map((ev) => (
                          <tr key={ev.event_uid} className="border-b border-slate-800/60">
                            <td className="py-2 font-mono font-semibold">{ev.currency}</td>
                            <td className="uppercase">{ev.impact}</td>
                            <td>{ev.title}</td>
                            <td className="font-mono text-slate-400">{ev.scheduled_at}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </section>
          </div>
        )}

        {tab === "charts" && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center gap-3">
              <select
                value={selectedPair}
                onChange={(e) => setSelectedPair(e.target.value)}
                className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs"
              >
                {(meta?.enabled_pairs ?? ["EUR/USD"]).map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>
              <select
                value={selectedTf}
                onChange={(e) => setSelectedTf(e.target.value)}
                className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs"
              >
                {["H1", "H4", "D1"].map((tf) => (
                  <option key={tf} value={tf}>
                    {tf}
                  </option>
                ))}
              </select>
            </div>
            <CandlestickChart candles={candles} positions={pairPositions} />
          </div>
        )}

        {tab === "cycles" && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <div className="text-xs text-slate-300">
                Manually dispatch an agent decision cycle for {selectedPair} ({selectedTf}).
              </div>
              <button
                onClick={() =>
                  void api
                    .triggerCycle(selectedPair, selectedTf)
                    .then((res) => {
                      setStatusBanner(`Queued manual cycle: ${res.run_id}`);
                      return loadAll();
                    })
                }
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500"
              >
                <Play className="h-3.5 w-3.5" /> Trigger Cycle
              </button>
            </div>

            <div className="grid gap-4 lg:grid-cols-3">
              <div className="space-y-2 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
                <h2 className="text-sm font-semibold">Recent Cycles</h2>
                {cycles.length === 0 ? (
                  <p className="text-xs text-slate-400">No cycles recorded yet.</p>
                ) : (
                  cycles.map((c) => (
                    <button
                      key={c.run_id}
                      onClick={() => void api.cycleDetail(c.run_id).then(setSelectedCycle)}
                      className="block w-full rounded-lg border border-slate-800 bg-slate-950 p-2.5 text-left text-xs hover:border-slate-600"
                    >
                      <div className="font-mono text-slate-200">{c.run_id}</div>
                      <div className="mt-1 text-slate-400">
                        {c.pair} ({c.timeframe}) — {c.status}
                      </div>
                    </button>
                  ))
                )}
              </div>
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-2">
                <h2 className="mb-3 text-sm font-semibold">Cycle Audit Detail</h2>
                {!selectedCycle ? (
                  <p className="text-xs text-slate-400">Select a cycle to inspect agent outputs.</p>
                ) : (
                  <pre className="max-h-[480px] overflow-auto rounded-lg bg-slate-950 p-3 text-xs text-slate-300">
                    {JSON.stringify(selectedCycle, null, 2)}
                  </pre>
                )}
              </div>
            </div>
          </div>
        )}

        {tab === "performance" && (
          <div className="space-y-6">
            <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h2 className="text-sm font-semibold">Baseline Historical Replay Benchmark</h2>
                  <p className="text-xs text-slate-400">
                    Run EMA(20/50) baseline replay through the active Risk Engine & Paper Simulator.
                  </p>
                </div>
                <button
                  onClick={() =>
                    void api.runReplay(selectedPair, selectedTf).then(setReplayResult)
                  }
                  className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
                >
                  <Play className="h-3.5 w-3.5" /> Run Replay ({selectedPair} {selectedTf})
                </button>
              </div>
              {replayResult && (
                <div className="mt-4 grid gap-3 sm:grid-cols-4 text-xs">
                  <KpiCard
                    title="Total Trades"
                    value={String(replayResult.metrics.total_trades ?? 0)}
                  />
                  <KpiCard
                    title="Win Rate"
                    value={`${replayResult.metrics.win_rate_pct ?? 0}%`}
                  />
                  <KpiCard
                    title="Profit Factor"
                    value={String(replayResult.metrics.profit_factor ?? 0)}
                  />
                  <KpiCard
                    title="Total P&L"
                    value={`$${replayResult.metrics.total_pnl ?? 0}`}
                  />
                </div>
              )}
            </section>

            <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <h2 className="mb-3 text-sm font-semibold">Improvement Proposals (Human Gate)</h2>
              {proposals.length === 0 ? (
                <p className="text-xs text-slate-400">No improvement proposals yet.</p>
              ) : (
                <div className="space-y-3">
                  {proposals.map((prop) => (
                    <div
                      key={prop.proposal_id}
                      className="rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs"
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-slate-200">
                          {prop.proposal_id} ({prop.target_scope})
                        </span>
                        <span className="rounded bg-slate-800 px-2 py-0.5">{prop.status}</span>
                      </div>
                      <p className="mt-1 text-slate-300">{prop.hypothesis}</p>
                      <pre className="mt-2 rounded bg-slate-900 p-2 text-[11px] text-slate-400">
                        {JSON.stringify(prop.diff_patch)}
                      </pre>
                      {prop.status === "pending_review" && (
                        <div className="mt-2 flex gap-2">
                          <button
                            onClick={() => void api.approveProposal(prop.proposal_id).then(loadAll)}
                            className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-white hover:bg-emerald-500"
                          >
                            <CheckCircle2 className="h-3.5 w-3.5" /> Approve & Promote
                          </button>
                          <button
                            onClick={() => void api.rejectProposal(prop.proposal_id).then(loadAll)}
                            className="rounded bg-slate-800 px-2.5 py-1 text-slate-200 hover:bg-slate-700"
                          >
                            Reject
                          </button>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </section>

            <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <h2 className="mb-3 text-sm font-semibold">Performance Reviews</h2>
              {reviews.length === 0 ? (
                <p className="text-xs text-slate-400">No daily/weekly reviews generated yet.</p>
              ) : (
                reviews.map((r) => (
                  <div key={r.id} className="mb-3 rounded-lg bg-slate-950 p-3 text-xs">
                    <div className="font-semibold uppercase text-emerald-400">{r.period_type}</div>
                    <p className="mt-1 text-slate-300">{r.summary_md}</p>
                  </div>
                ))
              )}
            </section>
          </div>
        )}

        {tab === "config" && (
          <div className="grid gap-4 lg:grid-cols-2">
            <form
              onSubmit={handleSaveRisk}
              className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4"
            >
              <h2 className="text-sm font-semibold">
                Risk Config Editor ({activeCfg?.version_id})
              </h2>
              <p className="text-xs text-slate-400">
                Server enforces immutable hard ceilings (e.g., risk/trade &lt;= 2.0%).
              </p>
              <div className="grid gap-3 sm:grid-cols-2 text-xs">
                {Object.entries(riskDraft).map(([key, val]) => (
                  <label key={key} className="block space-y-1">
                    <span className="text-slate-400">{key}</span>
                    <input
                      value={val}
                      onChange={(e) => setRiskDraft((prev) => ({ ...prev, [key]: e.target.value }))}
                      className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-slate-100"
                    />
                  </label>
                ))}
              </div>
              <button
                type="submit"
                className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500"
              >
                Validate & Promote New Version
              </button>
            </form>

            <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
              <h2 className="mb-2 text-sm font-semibold">Config Version History</h2>
              <div className="space-y-2 text-xs">
                {cfgVersions.map((cv) => (
                  <div
                    key={cv.version_id}
                    className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950 p-2.5"
                  >
                    <div>
                      <span className="font-mono font-semibold">{cv.version_id}</span>{" "}
                      <span className="text-slate-400">({cv.status})</span>
                    </div>
                    {cv.status !== "active" && (
                      <button
                        onClick={() => void api.rollbackConfig(cv.version_id).then(loadAll)}
                        className="rounded bg-slate-800 px-2.5 py-1 hover:bg-slate-700"
                      >
                        Rollback
                      </button>
                    )}
                  </div>
                ))}
              </div>
            </section>
          </div>
        )}
      </main>

      {killModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div className="w-full max-w-md rounded-xl border border-red-800 bg-slate-900 p-6">
            <h3 className="text-base font-semibold text-red-400">Confirm Emergency Kill Switch</h3>
            <p className="mt-2 text-xs text-slate-300">
              This will immediately halt all new trading cycles, cancel pending entries, and
              dispatch flatten-all to the active broker adapter.
            </p>
            <div className="mt-4 flex justify-end gap-2">
              <button
                onClick={() => setKillModalOpen(false)}
                className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs text-slate-200"
              >
                Cancel
              </button>
              <button
                onClick={() => {
                  setKillModalOpen(false);
                  void api.killSwitch("web_dashboard_emergency").then(loadAll);
                }}
                className="rounded-lg bg-red-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-red-500"
              >
                Confirm Flatten & Halt
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function GaugeBar({ label, current, limit }: { label: string; current: number; limit: number }) {
  const pct = limit > 0 ? Math.min(100, (current / limit) * 100) : 0;
  return (
    <div className="space-y-1 text-xs">
      <div className="flex justify-between text-slate-300">
        <span>{label}</span>
        <span className="font-mono">
          -{current.toFixed(2)}% / -{limit.toFixed(2)}%
        </span>
      </div>
      <div className="h-2 w-full overflow-hidden rounded-full bg-slate-800">
        <div
          className={`h-full ${pct > 75 ? "bg-red-500" : pct > 40 ? "bg-amber-500" : "bg-emerald-500"}`}
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}

function KpiCard({
  title,
  value,
  highlight
}: {
  title: string;
  value: string;
  highlight?: "green" | "red";
}) {
  const color =
    highlight === "red"
      ? "text-red-400"
      : highlight === "green"
      ? "text-emerald-400"
      : "text-white";
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
      <div className="text-xs text-slate-400">{title}</div>
      <div className={`mt-1 text-xl font-semibold font-mono ${color}`}>{value}</div>
    </div>
  );
}
