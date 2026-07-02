/**
 * Live trade tape — recent prints with aggressor side coloring.
 */

import { useMarket } from "../../store/market";
import { fmtPrice } from "../../utils/format";

function fmtSize(s: number): string {
  if (s >= 1000) return (s / 1000).toFixed(2) + "k";
  return s.toFixed(4);
}

export default function TradeTape() {
  const trades = useMarket((s) => s.trades);
  const symbol = useMarket((s) => s.symbol);

  return (
    <div className="panel h-full flex flex-col">
      <div className="px-3 py-2 border-b border-edge flex items-center justify-between">
        <span className="font-semibold text-sm">Time & Sales</span>
        <span className="chip bg-bg-card text-muted">{symbol}</span>
      </div>
      <div className="grid grid-cols-3 px-3 py-1 text-xs text-muted border-b border-edge">
        <span>Price</span>
        <span className="text-right">Size</span>
        <span className="text-right">Side</span>
      </div>
      <div className="flex-1 overflow-y-auto min-h-0 font-mono text-xs">
        {trades.length === 0 && (
          <div className="px-3 py-4 text-muted text-center">Waiting for trades…</div>
        )}
        {trades.map((t, i) => (
          <div key={i} className="grid grid-cols-3 px-3 py-0.5 hover:bg-bg-hover">
            <span className={t.side === "buy" ? "text-bull" : "text-bear"}>
              {fmtPrice(t.price)}
            </span>
            <span className="text-right">{fmtSize(t.size)}</span>
            <span className={`text-right ${t.side === "buy" ? "text-bull" : "text-bear"}`}>
              {t.side === "buy" ? "BUY" : "SELL"}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
