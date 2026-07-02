/**
 * Top header — brand, symbol selector, connection status, upgrade CTA.
 */

import { useMarket } from "../../store/market";
import { fmtPrice } from "../../utils/format";

export default function Header() {
  const symbol = useMarket((s) => s.symbol);
  const symbols = useMarket((s) => s.symbols);
  const setSymbol = useMarket((s) => s.setSymbol);
  const connected = useMarket((s) => s.connected);
  const metrics = useMarket((s) => s.metrics);

  const price = metrics?.mid ?? 0;
  const change = metrics?.imbalance ?? 0;

  return (
    <header className="bg-bg-panel border-b border-edge px-3 py-2 flex items-center justify-between gap-3 flex-wrap">
      <div className="flex items-center gap-3">
        <div className="flex items-center gap-2">
          <div className="w-7 h-7 rounded-md bg-accent flex items-center justify-center font-bold text-white text-sm">
            S
          </div>
          <span className="font-bold text-base hidden sm:inline">ScalpSignal</span>
        </div>
        <div className="h-6 w-px bg-edge" />
        <select
          value={symbol}
          onChange={(e) => setSymbol(e.target.value)}
          className="bg-bg-card border border-edge rounded-md px-2 py-1 text-sm focus:outline-none focus:border-accent"
        >
          {symbols.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
        {price > 0 && (
          <div className="flex items-center gap-2">
            <span className="font-mono text-sm">
              {fmtPrice(price)}
            </span>
            <span className={`text-xs ${change >= 0 ? "text-bull" : "text-bear"}`}>
              {(change * 100).toFixed(1)}%
            </span>
          </div>
        )}
      </div>

      <div className="flex items-center gap-2">
        <span
          className={`chip ${connected ? "bg-bull/20 text-bull" : "bg-bear/20 text-bear"}`}
        >
          ● {connected ? "LIVE" : "OFFLINE"}
        </span>
        <a href="/pricing" className="btn-primary text-xs">Upgrade</a>
      </div>
    </header>
  );
}
