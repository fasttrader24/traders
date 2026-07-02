import { useEffect, useRef, useState, useCallback } from "react";
import { api } from "../api/rest";
import { wsClient } from "../api/ws";
import { fmtPrice } from "../utils/format";

/* ------------------------------------------------------------------ types */

interface DailyStats {
  date: string;
  total_trades: number;
  wins: number;
  losses: number;
  timeouts: number;
  win_rate: number;
  total_pnl_usd: number;
  total_pnl_pct: number;
  best_trade_usd: number;
  worst_trade_usd: number;
  avg_trade_usd: number;
}

interface Trade {
  trade_id: string;
  signal_id: string;
  symbol: string;
  side: string;
  entry_price: number;
  stop_loss: number;
  take_profits: number[];
  margin_usd: number;
  leverage: number;
  position_size_usd: number;
  status: string;
  exit_price: number;
  pnl_usd: number;
  pnl_pct: number;
  opened_at: number;
  closed_at: number;
  strategy: string;
}

interface Results {
  today: DailyStats;
  all_time: DailyStats;
  daily_history: DailyStats[];
  open_trades: Trade[];
  open_count: number;
  unrealized_pnl_usd: number;
  config: {
    margin_per_trade: number;
    leverage: number;
    position_size: number;
  };
  updated_at: number;
}

interface TradeUpdate {
  type: string;
  trade: Trade;
  open_count: number;
  closed_count: number;
  timestamp: number;
}

/* ------------------------------------------------------------------ helpers */

function fmtUSD(v: number): string {
  const sign = v > 0 ? "+" : "";
  return `${sign}$${v.toFixed(2)}`;
}

function fmtPct(v: number): string {
  const sign = v > 0 ? "+" : "";
  return `${sign}${v.toFixed(1)}%`;
}

function fmtTime(ts: number): string {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleTimeString("en-US", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function fmtDuration(opened: number, closed: number): string {
  const end = closed || Date.now() / 1000;
  const sec = Math.max(0, end - opened);
  if (sec < 60) return `${Math.round(sec)}s`;
  if (sec < 3600) return `${Math.floor(sec / 60)}m ${Math.round(sec % 60)}s`;
  return `${Math.floor(sec / 3600)}h ${Math.floor((sec % 3600) / 60)}m`;
}

function pnlColor(v: number): string {
  if (v > 0) return "text-bull";
  if (v < 0) return "text-bear";
  return "text-muted";
}

function statusBadge(status: string): string {
  switch (status) {
    case "win":
      return "bg-bull/15 text-bull border-bull/30";
    case "loss":
      return "bg-bear/15 text-bear border-bear/30";
    case "timeout":
      return "bg-accent/15 text-accent border-accent/30";
    case "open":
      return "bg-muted/15 text-muted border-muted/30";
    default:
      return "bg-muted/15 text-muted border-muted/30";
  }
}

function sideBadge(side: string): string {
  return side === "long"
    ? "bg-bull/15 text-bull border-bull/30"
    : "bg-bear/15 text-bear border-bear/30";
}

/* ------------------------------------------------------------------ components */

function StatCard({
  label,
  value,
  sub,
  valueClass = "",
}: {
  label: string;
  value: string;
  sub?: string;
  valueClass?: string;
}) {
  return (
    <div className="bg-bg-card border border-edge rounded-lg p-3 flex flex-col gap-1">
      <span className="text-[11px] uppercase tracking-wide text-muted">{label}</span>
      <span className={`text-xl font-bold tabular-nums ${valueClass}`}>{value}</span>
      {sub && <span className="text-[11px] text-muted">{sub}</span>}
    </div>
  );
}

function DailyBar({ day }: { day: DailyStats }) {
  const maxAbs = Math.max(
    Math.abs(day.total_pnl_usd),
    ...Array.from({ length: 1 }, () => 1),
  );
  const heightPct = Math.min(100, (Math.abs(day.total_pnl_usd) / maxAbs) * 100);
  const isWin = day.total_pnl_usd >= 0;
  const dateLabel = new Date(day.date + "T00:00:00Z").toLocaleDateString(
    "en-US",
    { month: "short", day: "numeric" },
  );

  return (
    <div className="flex flex-col items-center gap-1 flex-1 min-w-0">
      <span className={`text-[10px] tabular-nums font-medium ${pnlColor(day.total_pnl_usd)}`}>
        {day.total_pnl_usd >= 0 ? "+" : ""}{day.total_pnl_usd.toFixed(2)}
      </span>
      <div className="w-full h-20 flex items-end justify-center relative">
        <div
          className={`w-7 max-w-full rounded-t ${isWin ? "bg-bull/60" : "bg-bear/60"}`}
          style={{ height: `${Math.max(4, heightPct)}%` }}
        />
      </div>
      <span className="text-[10px] text-muted">{dateLabel}</span>
      <span className="text-[9px] text-muted">{day.total_trades} trades</span>
    </div>
  );
}

function TradeRow({ t }: { t: Trade }) {
  const isOpen = t.status === "open";
  return (
    <tr className="border-b border-edge/50 hover:bg-bg-hover transition-colors">
      <td className="px-2 py-2">
        <div className="flex items-center gap-1.5">
          <span className="font-medium text-sm">{t.symbol}</span>
        </div>
      </td>
      <td className="px-2 py-2">
        <span className={`text-[10px] px-1.5 py-0.5 rounded border ${sideBadge(t.side)}`}>
          {t.side.toUpperCase()}
        </span>
      </td>
      <td className="px-2 py-2 text-right tabular-nums text-sm">{fmtPrice(t.entry_price)}</td>
      <td className="px-2 py-2 text-right tabular-nums text-sm">
        {isOpen ? "—" : fmtPrice(t.exit_price)}
      </td>
      <td className="px-2 py-2 text-right tabular-nums text-sm">
        {fmtPrice(t.stop_loss)}
      </td>
      <td className="px-2 py-2 text-right tabular-nums text-sm text-muted">
        {t.take_profits.map((tp) => fmtPrice(tp)).join(" / ")}
      </td>
      <td className="px-2 py-2 text-right">
        <span className={`tabular-nums text-sm font-medium ${pnlColor(t.pnl_usd)}`}>
          {isOpen ? "—" : fmtUSD(t.pnl_usd)}
        </span>
      </td>
      <td className="px-2 py-2 text-right">
        <span className={`tabular-nums text-xs ${pnlColor(t.pnl_pct)}`}>
          {isOpen ? "—" : fmtPct(t.pnl_pct)}
        </span>
      </td>
      <td className="px-2 py-2 text-center">
        <span className={`text-[10px] px-1.5 py-0.5 rounded border ${statusBadge(t.status)}`}>
          {t.status.toUpperCase()}
        </span>
      </td>
      <td className="px-2 py-2 text-right text-xs text-muted">{t.strategy}</td>
      <td className="px-2 py-2 text-right text-xs text-muted tabular-nums">
        {fmtTime(t.opened_at)}
      </td>
      <td className="px-2 py-2 text-right text-xs text-muted tabular-nums">
        {isOpen ? fmtDuration(t.opened_at, 0) : fmtDuration(t.opened_at, t.closed_at)}
      </td>
    </tr>
  );
}

/* ------------------------------------------------------------------ main */

export default function PaperTrade() {
  const [results, setResults] = useState<Results | null>(null);
  const [trades, setTrades] = useState<Trade[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdate, setLastUpdate] = useState<number>(0);
  const [filter, setFilter] = useState<"all" | "open" | "closed">("all");
  const pollRef = useRef<number | null>(null);

  const fetchResults = useCallback(async () => {
    try {
      const [r, t] = await Promise.all([
        api.papertradeResults(),
        api.papertradeTrades(50),
      ]);
      setResults(r);
      setTrades(Array.isArray(t?.trades) ? t.trades : Array.isArray(t) ? t : []);
      setLastUpdate(Date.now());
      setError(null);
    } catch (e: any) {
      setError(e?.message || "Failed to fetch paper trade data");
    }
  }, []);

  // REST polling
  useEffect(() => {
    fetchResults();
    pollRef.current = window.setInterval(fetchResults, 5000);
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
  }, [fetchResults]);

  // WebSocket real-time updates
  useEffect(() => {
    wsClient.connect();
    const handler = (payload: TradeUpdate) => {
      if (!payload || !payload.trade) return;
      const trade = payload.trade;
      setTrades((prev) => {
        if (trade.status === "open") {
          // new open trade — add to front if not already present
          if (prev.some((t) => t.trade_id === trade.trade_id)) return prev;
          return [trade, ...prev];
        }
        // closed trade — update or prepend
        const exists = prev.some((t) => t.trade_id === trade.trade_id);
        if (exists) {
          return prev.map((t) => (t.trade_id === trade.trade_id ? trade : t));
        }
        return [trade, ...prev];
      });
      // also refresh full results to update stats
      fetchResults();
    };
    wsClient.subscribe("papertrade.updates", handler);
    return () => {
      wsClient.unsubscribe("papertrade.updates", handler);
    };
  }, [fetchResults]);

  const today = results?.today;
  const allTime = results?.all_time;
  const config = results?.config;
  const dailyHistory = results?.daily_history || [];
  const openTrades = results?.open_trades || [];

  const filteredTrades = trades.filter((t) => {
    if (filter === "open") return t.status === "open";
    if (filter === "closed") return t.status !== "open";
    return true;
  });

  return (
    <div className="h-full overflow-y-auto bg-bg text-gray-100">
      {/* Header */}
      <div className="bg-bg-panel border-b border-edge px-4 py-3 flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-3">
          <h1 className="text-lg font-bold">📊 Paper Trading</h1>
          {config && (
            <div className="flex items-center gap-2 text-xs text-muted">
              <span className="chip">${config.margin_per_trade}/trade</span>
              <span className="chip">{config.leverage}x leverage</span>
              <span className="chip">${config.position_size} position</span>
            </div>
          )}
        </div>
        <div className="flex items-center gap-2 text-xs text-muted">
          {error ? (
            <span className="text-bear">● Disconnected</span>
          ) : (
            <span className="text-bull">● Live</span>
          )}
          {lastUpdate > 0 && (
            <span>Updated {new Date(lastUpdate).toLocaleTimeString("en-US")}</span>
          )}
        </div>
      </div>

      <div className="p-4 space-y-4 max-w-[1600px] mx-auto">
        {error && (
          <div className="bg-bear/10 border border-bear/30 rounded-lg p-3 text-sm text-bear">
            ⚠ {error}
          </div>
        )}

        {/* Today's Summary */}
        <div>
          <h2 className="text-sm font-semibold text-muted uppercase tracking-wide mb-2">
            Today's Performance
          </h2>
          <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-2">
            <StatCard
              label="Net P&L"
              value={fmtUSD(today?.total_pnl_usd ?? 0)}
              sub={fmtPct(today?.total_pnl_pct ?? 0)}
              valueClass={pnlColor(today?.total_pnl_usd ?? 0)}
            />
            <StatCard
              label="Total Trades"
              value={String(today?.total_trades ?? 0)}
              sub={`${today?.wins ?? 0}W / ${today?.losses ?? 0}L / ${today?.timeouts ?? 0}T`}
            />
            <StatCard
              label="Win Rate"
              value={`${(today?.win_rate ?? 0).toFixed(1)}%`}
            />
            <StatCard
              label="Best Trade"
              value={fmtUSD(today?.best_trade_usd ?? 0)}
              valueClass="text-bull"
            />
            <StatCard
              label="Worst Trade"
              value={fmtUSD(today?.worst_trade_usd ?? 0)}
              valueClass="text-bear"
            />
            <StatCard
              label="Avg Trade"
              value={fmtUSD(today?.avg_trade_usd ?? 0)}
              valueClass={pnlColor(today?.avg_trade_usd ?? 0)}
            />
          </div>
        </div>

        {/* All-time + Open positions + Daily chart */}
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
          {/* All-time stats */}
          <div className="panel p-3">
            <h3 className="text-xs font-semibold text-muted uppercase tracking-wide mb-3">
              All-Time Stats
            </h3>
            <div className="space-y-2 text-sm">
              <div className="flex justify-between">
                <span className="text-muted">Total Trades</span>
                <span className="tabular-nums font-medium">{allTime?.total_trades ?? 0}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted">Wins / Losses</span>
                <span className="tabular-nums">
                  <span className="text-bull">{allTime?.wins ?? 0}</span>
                  {" / "}
                  <span className="text-bear">{allTime?.losses ?? 0}</span>
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted">Win Rate</span>
                <span className="tabular-nums font-medium">{(allTime?.win_rate ?? 0).toFixed(1)}%</span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted">Total P&L</span>
                <span className={`tabular-nums font-bold ${pnlColor(allTime?.total_pnl_usd ?? 0)}`}>
                  {fmtUSD(allTime?.total_pnl_usd ?? 0)}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted">Return on Margin</span>
                <span className={`tabular-nums ${pnlColor(allTime?.total_pnl_pct ?? 0)}`}>
                  {fmtPct(allTime?.total_pnl_pct ?? 0)}
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted">Best / Worst</span>
                <span className="tabular-nums text-xs">
                  <span className="text-bull">{fmtUSD(allTime?.best_trade_usd ?? 0)}</span>
                  {" / "}
                  <span className="text-bear">{fmtUSD(allTime?.worst_trade_usd ?? 0)}</span>
                </span>
              </div>
            </div>
          </div>

          {/* Open positions */}
          <div className="panel p-3">
            <div className="flex items-center justify-between mb-3">
              <h3 className="text-xs font-semibold text-muted uppercase tracking-wide">
                Open Positions
              </h3>
              <span className="chip">{results?.open_count ?? 0}</span>
            </div>
            {openTrades.length === 0 ? (
              <p className="text-sm text-muted py-4 text-center">No open positions</p>
            ) : (
              <div className="space-y-2 max-h-48 overflow-y-auto">
                {openTrades.map((t) => (
                  <div
                    key={t.trade_id}
                    className="flex items-center justify-between bg-bg-card border border-edge rounded p-2 text-sm"
                  >
                    <div className="flex items-center gap-2">
                      <span className={`text-[10px] px-1 py-0.5 rounded border ${sideBadge(t.side)}`}>
                        {t.side.toUpperCase()}
                      </span>
                      <span className="font-medium">{t.symbol}</span>
                    </div>
                    <div className="flex items-center gap-3 text-xs tabular-nums">
                      <span className="text-muted">@ {fmtPrice(t.entry_price)}</span>
                      <span className="text-muted">{fmtDuration(t.opened_at, 0)}</span>
                    </div>
                  </div>
                ))}
              </div>
            )}
            {results && (
              <div className="mt-3 pt-2 border-t border-edge flex justify-between text-sm">
                <span className="text-muted">Unrealized P&L</span>
                <span className={`tabular-nums font-bold ${pnlColor(results.unrealized_pnl_usd)}`}>
                  {fmtUSD(results.unrealized_pnl_usd)}
                </span>
              </div>
            )}
          </div>

          {/* 7-day daily history chart */}
          <div className="panel p-3">
            <h3 className="text-xs font-semibold text-muted uppercase tracking-wide mb-3">
              7-Day History
            </h3>
            {dailyHistory.length === 0 ? (
              <p className="text-sm text-muted py-4 text-center">No history yet</p>
            ) : (
              <div className="flex items-end gap-1 h-32">
                {dailyHistory
                  .slice()
                  .reverse()
                  .map((d) => (
                    <DailyBar key={d.date} day={d} />
                  ))}
              </div>
            )}
          </div>
        </div>

        {/* Trades table */}
        <div className="panel">
          <div className="flex items-center justify-between px-3 py-2 border-b border-edge">
            <h3 className="text-sm font-semibold">Trade History</h3>
            <div className="flex items-center gap-1">
              {(["all", "open", "closed"] as const).map((f) => (
                <button
                  key={f}
                  onClick={() => setFilter(f)}
                  className={`px-2 py-1 text-xs rounded transition-colors ${
                    filter === f
                      ? "bg-accent text-white"
                      : "text-muted hover:text-gray-200 hover:bg-bg-hover"
                  }`}
                >
                  {f.charAt(0).toUpperCase() + f.slice(1)}
                </button>
              ))}
            </div>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left">
              <thead>
                <tr className="text-[10px] uppercase tracking-wide text-muted border-b border-edge">
                  <th className="px-2 py-2">Symbol</th>
                  <th className="px-2 py-2">Side</th>
                  <th className="px-2 py-2 text-right">Entry</th>
                  <th className="px-2 py-2 text-right">Exit</th>
                  <th className="px-2 py-2 text-right">SL</th>
                  <th className="px-2 py-2 text-right">TPs</th>
                  <th className="px-2 py-2 text-right">P&L</th>
                  <th className="px-2 py-2 text-right">P&L %</th>
                  <th className="px-2 py-2 text-center">Status</th>
                  <th className="px-2 py-2 text-right">Strategy</th>
                  <th className="px-2 py-2 text-right">Opened</th>
                  <th className="px-2 py-2 text-right">Duration</th>
                </tr>
              </thead>
              <tbody>
                {filteredTrades.length === 0 ? (
                  <tr>
                    <td colSpan={12} className="px-2 py-8 text-center text-muted text-sm">
                      No trades yet. Signals will automatically open paper trades.
                    </td>
                  </tr>
                ) : (
                  filteredTrades.map((t) => <TradeRow key={t.trade_id} t={t} />)
                )}
              </tbody>
            </table>
          </div>
        </div>

        {/* Footer info */}
        <div className="text-center text-xs text-muted py-2">
          Paper trading simulates each signal with ${config?.margin_per_trade ?? 10} margin
          {" "}at {config?.leverage ?? 20}x leverage (${config?.position_size ?? 200} position size).
          {" "}Results update in real-time as trades open and close.
        </div>
      </div>
    </div>
  );
}
