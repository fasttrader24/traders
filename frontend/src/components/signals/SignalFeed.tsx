/**
 * Live signal feed — shows scalping signals with entry/SL/TP and confidence.
 * Subscribes to the "signals" channel (free tier = delayed).
 * Also loads recent signals on mount via REST for immediate display.
 */

import { useEffect, useState } from "react";
import { wsClient } from "../../api/ws";
import { api } from "../../api/rest";
import { fmtPrice } from "../../utils/format";

interface Signal {
  id: string;
  symbol: string;
  side: "long" | "short";
  entry_low: number;
  entry_high: number;
  stop_loss: number;
  take_profits: number[];
  confidence: number;
  risk_reward: number;
  agreement: number;
  factors: string[];
  strategies: string[];
  timeframe: string;
  status: string;
  created_at: number;
  expires_at: number;
  entry_price?: number;
  exit_price?: number;
  pnl_pct?: number;
  hit_tp?: number;
}

function statusBadge(status: string): { label: string; cls: string } {
  switch (status) {
    case "active":
      return { label: "ACTIVE", cls: "bg-blue-500/20 text-blue-400" };
    case "triggered":
      return { label: "ENTERED", cls: "bg-cyan-500/20 text-cyan-400" };
    case "hit_tp1":
      return { label: "TP1 HIT", cls: "bg-green-500/20 text-green-400" };
    case "hit_tp2":
      return { label: "TP2 HIT", cls: "bg-green-500/20 text-green-400" };
    case "hit_tp3":
      return { label: "TP3 HIT", cls: "bg-green-500/20 text-green-400" };
    case "closed_win":
      return { label: "WIN", cls: "bg-bull/20 text-bull" };
    case "hit_sl":
      return { label: "LOSS", cls: "bg-bear/20 text-bear" };
    case "expired":
      return { label: "EXPIRED", cls: "bg-gray-500/20 text-gray-400" };
    default:
      return { label: status.toUpperCase(), cls: "bg-bg-hover text-muted" };
  }
}

export default function SignalFeed() {
  const [signals, setSignals] = useState<Signal[]>([]);
  const [loading, setLoading] = useState(true);

  // load recent signals on mount
  useEffect(() => {
    api
      .recentSignals(20)
      .then((data) => {
        if (data.signals?.length) setSignals(data.signals);
      })
      .catch(() => {})
      .finally(() => setLoading(false));
  }, []);

  // subscribe to live signals
  useEffect(() => {
    wsClient.connect();
    const handler = (data: Signal) => {
      setSignals((prev) => {
        // Update existing signal if already in list (status change)
        const idx = prev.findIndex((s) => s.id === data.id);
        if (idx >= 0) {
          const updated = [...prev];
          updated[idx] = data;
          return updated;
        }
        // New signal — add to front
        return [data, ...prev].slice(0, 50);
      });
    };
    wsClient.subscribe("signals", handler);
    return () => wsClient.unsubscribe("signals", handler);
  }, []);

  return (
    <div className="panel h-full flex flex-col">
      <div className="px-3 py-2 border-b border-edge flex items-center justify-between">
        <span className="font-semibold text-sm">Signals</span>
        <span className="chip bg-yellow-500/20 text-yellow-400">FREE = 60s delayed</span>
      </div>
      <div className="flex-1 overflow-y-auto min-h-0 p-2 space-y-2">
        {loading && (
          <div className="text-muted text-center py-8 text-sm">Loading signals…</div>
        )}
        {!loading && signals.length === 0 && (
          <div className="text-muted text-center py-8 text-sm">
            No signals yet. Signals appear when strategies align.
          </div>
        )}
        {signals.map((s) => {
          const badge = statusBadge(s.status);
          const isResolved = ["hit_sl", "closed_win", "expired"].includes(s.status);
          const pnl = s.pnl_pct ?? 0;
          return (
          <div
            key={s.id}
            className={`bg-bg-card border rounded-lg p-3 hover:border-accent transition-colors ${
              isResolved
                ? s.status === "closed_win" || s.status.startsWith("hit_tp")
                  ? "border-green-500/30"
                  : s.status === "hit_sl"
                  ? "border-red-500/30"
                  : "border-edge opacity-60"
                : "border-edge"
            }`}
          >
            <div className="flex items-center justify-between mb-2">
              <div className="flex items-center gap-2">
                <span
                  className={`chip ${
                    s.side === "long"
                      ? "bg-bull/20 text-bull"
                      : "bg-bear/20 text-bear"
                  }`}
                >
                  {s.side.toUpperCase()}
                </span>
                <span className="font-semibold text-sm">{s.symbol}</span>
                <span className="chip bg-bg-hover text-muted">{s.timeframe}</span>
                <span className={`chip ${badge.cls}`}>{badge.label}</span>
              </div>
              <span className="text-xs text-muted">
                {new Date(s.created_at).toLocaleTimeString()}
              </span>
            </div>
            <div className="grid grid-cols-3 gap-2 text-xs font-mono">
              <div>
                <div className="text-muted">Entry</div>
                <div>
                  {s.entry_price
                    ? fmtPrice(s.entry_price)
                    : `${fmtPrice(s.entry_low)}${s.entry_high !== s.entry_low ? ` - ${fmtPrice(s.entry_high)}` : ""}`}
                </div>
              </div>
              <div>
                <div className="text-muted">SL</div>
                <div className="text-bear">{fmtPrice(s.stop_loss)}</div>
              </div>
              <div>
                <div className="text-muted">TP</div>
                <div className="text-bull">{s.take_profits.map(fmtPrice).join(" / ")}</div>
              </div>
            </div>
            {/* P&L result for resolved signals */}
            {isResolved && s.exit_price ? (
              <div className="mt-2 flex items-center justify-between text-xs font-mono">
                <span className="text-muted">
                  Exit: {fmtPrice(s.exit_price)}
                </span>
                <span className={pnl >= 0 ? "text-bull" : "text-bear"}>
                  {pnl >= 0 ? "+" : ""}{pnl.toFixed(2)}%
                </span>
              </div>
            ) : null}
            <div className="mt-2 flex items-center gap-2">
              <div className="flex-1 h-1.5 bg-bg-hover rounded-full overflow-hidden">
                <div
                  className="h-full bg-accent rounded-full"
                  style={{ width: `${s.confidence}%` }}
                />
              </div>
              <span className="text-xs font-mono text-accent">{s.confidence}%</span>
              <span className="text-xs font-mono text-muted">RR {s.risk_reward}</span>
            </div>
            <div className="mt-2 flex flex-wrap gap-1">
              {s.strategies.map((strat, i) => (
                <span key={`s${i}`} className="chip bg-accent/20 text-accent">
                  {strat}
                </span>
              ))}
              {s.factors.map((f, i) => (
                <span key={`f${i}`} className="chip bg-bg-hover text-muted">
                  {f}
                </span>
              ))}
            </div>
          </div>
          );
        })}
      </div>
    </div>
  );
}
