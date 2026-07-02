/**
 * Live orderbook ladder.
 * Renders top bids/asks with depth bars and wall highlighting.
 */

import { useMemo } from "react";
import { useMarket } from "../../store/market";
import { fmtPrice } from "../../utils/format";

function fmtSize(s: number): string {
  if (s >= 1000) return (s / 1000).toFixed(2) + "k";
  return s.toFixed(3);
}

export default function Ladder() {
  const orderbook = useMarket((s) => s.orderbook);
  const metrics = useMarket((s) => s.metrics);
  const symbol = useMarket((s) => s.symbol);

  const { asks, bids, maxSize, wallPrices } = useMemo(() => {
    const ob = orderbook;
    if (!ob) return { asks: [], bids: [], maxSize: 1, wallPrices: new Set<string>() };
    const asks = [...(ob.asks || [])].slice(0, 12);
    const bids = [...(ob.bids || [])].slice(0, 12);
    const all = [...asks, ...bids];
    const maxSize = Math.max(1, ...all.map((l) => l[1]));
    const wallPrices = new Set<string>();
    metrics?.walls?.forEach((w) => wallPrices.add(w.price.toString()));
    return { asks, bids, maxSize, wallPrices };
  }, [orderbook, metrics]);

  const spread = metrics ? metrics.spread : 0;
  const mid = metrics ? metrics.mid : 0;
  const imbalance = metrics ? metrics.imbalance : 0;

  return (
    <div className="panel h-full flex flex-col">
      <div className="px-3 py-2 border-b border-edge">
        <div className="flex items-center justify-between">
          <span className="font-semibold text-sm">Order Book</span>
          <span className="chip bg-bg-card text-muted">{symbol}</span>
        </div>
      </div>

      {/* header */}
      <div className="grid grid-cols-3 px-3 py-1 text-xs text-muted border-b border-edge">
        <span>Price</span>
        <span className="text-right">Size</span>
        <span className="text-right">Total</span>
      </div>

      {/* asks (reversed so best ask is at bottom near spread) */}
      <div className="flex-1 overflow-y-auto min-h-0 font-mono text-xs">
        {asks.slice().reverse().map(([price, size], i) => {
          const pct = (size / maxSize) * 100;
          const isWall = wallPrices.has(price.toString());
          return (
            <div
              key={`a${i}`}
              className="relative grid grid-cols-3 px-3 py-0.5 hover:bg-bg-hover"
            >
              <div
                className="absolute right-0 top-0 h-full bg-bear/10"
                style={{ width: `${pct}%` }}
              />
              <span className="relative text-bear">{fmtPrice(price)}</span>
              <span className="relative text-right">{fmtSize(size)}</span>
              <span className="relative text-right text-muted">
                {isWall && <span className="text-yellow-400">●</span>} {fmtSize(size * price)}
              </span>
            </div>
          );
        })}
      </div>

      {/* spread / mid */}
      <div className="px-3 py-1.5 border-y border-edge bg-bg-card flex items-center justify-between text-xs">
        <span className={imbalance >= 0 ? "text-bull" : "text-bear"}>
          {mid > 0 ? fmtPrice(mid) : "—"}
        </span>
        <span className="text-muted">
          spread {spread > 0 ? spread.toFixed(2) : "—"}
        </span>
        <span className={imbalance >= 0 ? "text-bull" : "text-bear"}>
          {(imbalance * 100).toFixed(0)}%
        </span>
      </div>

      {/* bids */}
      <div className="flex-1 overflow-y-auto min-h-0 font-mono text-xs">
        {bids.map(([price, size], i) => {
          const pct = (size / maxSize) * 100;
          const isWall = wallPrices.has(price.toString());
          return (
            <div
              key={`b${i}`}
              className="relative grid grid-cols-3 px-3 py-0.5 hover:bg-bg-hover"
            >
              <div
                className="absolute right-0 top-0 h-full bg-bull/10"
                style={{ width: `${pct}%` }}
              />
              <span className="relative text-bull">{fmtPrice(price)}</span>
              <span className="relative text-right">{fmtSize(size)}</span>
              <span className="relative text-right text-muted">
                {isWall && <span className="text-yellow-400">●</span>} {fmtSize(size * price)}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}
