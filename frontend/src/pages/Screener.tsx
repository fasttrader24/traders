/**
 * Screener page — multi-coin density scanner.
 *
 * Shows ALL scanned Binance USDT pairs in a sortable table with:
 *   - Symbol, price, 24h change%
 *   - S LONG / S SHORT (largest bid/ask wall value in USD) with visual bars
 *   - Density count + lifetime (min)
 *   - Corrosion time estimate (min)
 *   - BTC correlation (-1..1)
 *   - Passing volume (5-min max over 30 min)
 *   - Last 5 candles (mini sparkline)
 *
 * Data flows in two ways:
 *   1. REST poll every 5s (fallback / initial load)
 *   2. WebSocket `screener.scan` channel (real-time push, ~1s scan loop)
 *
 * Filters: min density USD, min correlation, side, search text.
 * Per-coin settings stored in localStorage.
 *
 * UI features:
 *   - Live stats bar (total coins, densities, top wall, scan rate)
 *   - Price flash animation on change
 *   - Density bars (visual S LONG / S SHORT)
 *   - Live pulse indicator
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/rest";
import { wsClient } from "../api/ws";
import { fmtPrice } from "../utils/format";

// ---------------------------------------------------------------- types
interface Density {
  side: string;
  price: number;
  size: number;
  value_usd: number;
  first_seen: number;
  last_seen: number;
  peak_size: number;
  lifetime_min: number;
}

interface CoinRow {
  symbol: string;
  price: number;
  change_pct: number;
  s_long: number;
  s_short: number;
  densities: Density[];
  density_count: number;
  density_lifetime_min: number;
  corrosion_time_min: number;
  btc_correlation: number;
  passing_volume_usd: number;
  candles: { open: number; high: number; low: number; close: number; volume: number }[];
  updated_at: number;
}

interface ScanResult {
  coins: CoinRow[];
  total_coins: number;
  returned: number;
  scanned_at: number;
}

type SortKey =
  | "symbol"
  | "price"
  | "change_pct"
  | "s_long"
  | "s_short"
  | "density_count"
  | "density_lifetime_min"
  | "corrosion_time_min"
  | "btc_correlation"
  | "passing_volume_usd";

// ---------------------------------------------------------------- helpers
function fmtUSD(v: number): string {
  if (!v || v === 0) return "—";
  if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `$${(v / 1_000).toFixed(1)}K`;
  return `$${v.toFixed(0)}`;
}

function fmtPct(v: number): string {
  if (v == null || isNaN(v)) return "—";
  return `${v >= 0 ? "+" : ""}${v.toFixed(2)}%`;
}

function fmtMin(v: number): string {
  if (!v || v <= 0) return "—";
  if (v < 60) return `${v.toFixed(1)}m`;
  return `${(v / 60).toFixed(1)}h`;
}

function fmtCorr(v: number): string {
  if (v == null || isNaN(v)) return "—";
  return `${(v * 100).toFixed(0)}%`;
}

/** Correlation color: green for positive, red for negative. */
function corrColor(v: number): string {
  if (v == null || isNaN(v)) return "text-muted";
  if (v > 0.5) return "text-bull";
  if (v > 0.2) return "text-bull/70";
  if (v < -0.5) return "text-bear";
  if (v < -0.2) return "text-bear/70";
  return "text-muted";
}

/** Mini candle sparkline — 5 candles rendered as vertical bars. */
function CandleSpark({ candles }: { candles: CoinRow["candles"] }) {
  if (!candles || candles.length === 0) return <span className="text-muted text-xs">—</span>;
  // Only show last 8 candles in the inline sparkline (full chart shown on hover)
  const recent = candles.slice(-8);
  const all = recent.flatMap((c) => [c.high, c.low]);
  const min = Math.min(...all);
  const max = Math.max(...all);
  const range = max - min || 1;
  return (
    <div className="flex items-end gap-0.5 h-6">
      {recent.map((c, i) => {
        const isUp = c.close >= c.open;
        const top = ((max - c.high) / range) * 100;
        const bot = ((max - c.low) / range) * 100;
        const openY = ((max - c.open) / range) * 100;
        const closeY = ((max - c.close) / range) * 100;
        const bodyTop = Math.min(openY, closeY);
        const bodyH = Math.max(Math.abs(closeY - openY), 2);
        return (
          <div key={i} className="relative w-1.5 h-full" title={`O:${c.open} H:${c.high} L:${c.low} C:${c.close}`}>
            {/* wick */}
            <div
              className="absolute left-1/2 -translate-x-1/2 w-px"
              style={{ top: `${top}%`, height: `${bot - top}%`, background: isUp ? "#22c55e80" : "#ef444480" }}
            />
            {/* body */}
            <div
              className="absolute left-0 w-full rounded-sm"
              style={{
                top: `${bodyTop}%`,
                height: `${bodyH}%`,
                background: isUp ? "#22c55e" : "#ef4444",
                opacity: 0.4 + 0.6 * (Math.abs(c.close - c.open) / range),
              }}
            />
          </div>
        );
      })}
    </div>
  );
}

/**
 * Hover mini-chart — larger candle chart with density wall overlays.
 * Shows proximity to high-demand areas (large limit orders / liquidity zones).
 * Appears as a floating tooltip when hovering over a screener row.
 *
 * Renders last 30 candles as candlesticks with:
 *   - Green dashed lines for bid-side density walls (support / demand below)
 *   - Red dashed lines for ask-side density walls (resistance / supply above)
 *   - Amber dotted line for current price
 *   - Proximity indicator showing distance to nearest wall
 */
function HoverMiniChart({ coin }: { coin: CoinRow }) {
  const candles = coin.candles;
  if (!candles || candles.length === 0) {
    return (
      <div className="bg-bg-panel border border-edge rounded-lg shadow-xl p-3 w-[296px]">
        <div className="flex items-center justify-between mb-1">
          <span className="font-mono font-bold text-sm text-accent">{coin.symbol}</span>
          <span className="font-mono text-xs text-muted">{fmtPrice(coin.price)}</span>
        </div>
        <div className="text-xs text-muted text-center py-8">No candle data</div>
      </div>
    );
  }

  // Use last 30 candles for the mini chart
  const recent = candles.slice(-30);

  // Compute price range including density prices and current price
  const allPrices = [
    ...recent.flatMap((c) => [c.high, c.low]),
    ...coin.densities.map((d) => d.price),
    coin.price,
  ];
  const min = Math.min(...allPrices);
  const max = Math.max(...allPrices);
  const range = max - min || 1;

  // Find nearest density to current price
  const nearestDensity = coin.densities
    .map((d) => ({ ...d, dist: Math.abs(d.price - coin.price) / coin.price }))
    .sort((a, b) => a.dist - b.dist)[0];
  const proximityPct = nearestDensity ? nearestDensity.dist * 100 : null;

  const W = 280;
  const H = 140;
  const pad = 4;
  const candleW = (W - pad * 2) / recent.length;

  const yOf = (price: number) => pad + ((max - price) / range) * (H - pad * 2);

  return (
    <div className="bg-bg-panel border border-edge rounded-lg shadow-xl p-2 w-[296px]">
      {/* header */}
      <div className="flex items-center justify-between mb-1 px-1">
        <span className="font-mono font-bold text-sm text-accent">{coin.symbol}</span>
        <div className="flex items-center gap-2">
          <span className="font-mono text-xs text-muted">{fmtPrice(coin.price)}</span>
          <span className={`text-xs ${coin.change_pct >= 0 ? "text-bull" : "text-bear"}`}>
            {fmtPct(coin.change_pct)}
          </span>
        </div>
      </div>

      {/* chart */}
      <svg width={W} height={H} className="block rounded">
        {/* density wall lines */}
        {coin.densities.map((d, i) => {
          const y = yOf(d.price);
          const color = d.side === "bid" ? "#22c55e" : "#ef4444";
          return (
            <g key={`d${i}`}>
              <line
                x1={pad}
                y1={y}
                x2={W - pad}
                y2={y}
                stroke={color}
                strokeWidth={1}
                strokeDasharray="4,2"
                opacity={0.6}
              />
              <text
                x={pad + 2}
                y={y - 3}
                fill={color}
                fontSize={8}
                fontFamily="monospace"
                opacity={0.9}
              >
                {d.side === "bid" ? "B" : "A"} {fmtPrice(d.price)}
              </text>
            </g>
          );
        })}

        {/* current price line */}
        <line
          x1={pad}
          y1={yOf(coin.price)}
          x2={W - pad}
          y2={yOf(coin.price)}
          stroke="#f59e0b"
          strokeWidth={1}
          strokeDasharray="1,1"
          opacity={0.8}
        />
        <text
          x={W - pad - 2}
          y={yOf(coin.price) - 3}
          fill="#f59e0b"
          fontSize={8}
          fontFamily="monospace"
          textAnchor="end"
          opacity={0.9}
        >
          NOW
        </text>

        {/* candles */}
        {recent.map((c, i) => {
          const x = pad + i * candleW;
          const isUp = c.close >= c.open;
          const color = isUp ? "#22c55e" : "#ef4444";
          const wickX = x + candleW / 2;
          const bodyW = Math.max(candleW * 0.6, 1);
          const bodyX = x + (candleW - bodyW) / 2;
          const yHigh = yOf(c.high);
          const yLow = yOf(c.low);
          const yOpen = yOf(c.open);
          const yClose = yOf(c.close);
          const bodyY = Math.min(yOpen, yClose);
          const bodyH = Math.max(Math.abs(yClose - yOpen), 1);
          return (
            <g key={`c${i}`}>
              <line x1={wickX} y1={yHigh} x2={wickX} y2={yLow} stroke={color} strokeWidth={0.5} opacity={0.6} />
              <rect x={bodyX} y={bodyY} width={bodyW} height={bodyH} fill={color} opacity={0.85} />
            </g>
          );
        })}
      </svg>

      {/* proximity indicator */}
      <div className="flex items-center justify-between mt-1 px-1 text-xs">
        <div className="flex items-center gap-2">
          <span className="text-bull">━ BID</span>
          <span className="text-bear">━ ASK</span>
          <span className="text-amber-500">━ Price</span>
        </div>
        {proximityPct != null ? (
          <span
            className={`font-mono font-bold ${
              proximityPct < 0.3 ? "text-accent" : proximityPct < 0.8 ? "text-bull" : "text-muted"
            }`}
          >
            {proximityPct.toFixed(2)}% {nearestDensity.side === "bid" ? "↑" : "↓"}
          </span>
        ) : (
          <span className="text-muted">No walls</span>
        )}
      </div>

      {/* density summary */}
      {coin.densities.length > 0 && (
        <div className="mt-1 px-1 text-[10px] text-muted">
          {coin.densities.length} active wall{coin.densities.length > 1 ? "s" : ""} · nearest:{" "}
          {fmtPrice(nearestDensity.price)} ({fmtUSD(nearestDensity.value_usd)})
        </div>
      )}
    </div>
  );
}

/** Density badge — shows count + dominant side. */
function DensityBadge({ row }: { row: CoinRow }) {
  if (row.density_count === 0) return <span className="text-muted text-xs">—</span>;
  const longD = row.densities.filter((d) => d.side === "bid").length;
  const shortD = row.densities.filter((d) => d.side === "ask").length;
  return (
    <div className="flex items-center gap-1">
      <span className="text-xs font-mono">{row.density_count}</span>
      {longD > 0 && <span className="text-bull text-[10px]">▲{longD}</span>}
      {shortD > 0 && <span className="text-bear text-[10px]">▼{shortD}</span>}
    </div>
  );
}

/**
 * S LONG / S SHORT bar — visual horizontal bar showing relative wall size.
 * The bar width is proportional to the value relative to a reference max.
 */
function WallBar({ value, max, side }: { value: number; max: number; side: "long" | "short" }) {
  if (!value || value <= 0) return <span className="text-muted text-xs">—</span>;
  const pct = max > 0 ? Math.min((value / max) * 100, 100) : 0;
  const color = side === "long" ? "bg-bull" : "bg-bear";
  return (
    <div className="flex items-center gap-1.5 justify-end">
      <div className="w-16 h-2 bg-bg-card rounded-full overflow-hidden">
        <div
          className={`h-full ${color} rounded-full transition-all duration-500 ${value > 100000 ? "density-bar" : ""}`}
          style={{ width: `${pct}%` }}
        />
      </div>
      <span className={`font-mono text-xs ${side === "long" ? "text-bull" : "text-bear"} w-12 text-right`}>
        {fmtUSD(value)}
      </span>
    </div>
  );
}

/** Price cell with flash animation on change. */
function PriceCell({ symbol, price }: { symbol: string; price: number }) {
  const prevRef = useRef<number>(price);
  const [flashClass, setFlashClass] = useState("");

  useEffect(() => {
    if (price !== prevRef.current) {
      setFlashClass(price > prevRef.current ? "flash-up" : "flash-down");
      prevRef.current = price;
      const t = setTimeout(() => setFlashClass(""), 800);
      return () => clearTimeout(t);
    }
  }, [price]);

  return (
    <td className={`px-3 py-2 text-right font-mono rounded ${flashClass}`}>
      {fmtPrice(price)}
    </td>
  );
}

/** Live stats bar — shows aggregate screener statistics. */
function StatsBar({ data }: { data: ScanResult | null }) {
  const stats = useMemo(() => {
    if (!data?.coins) return null;
    const coins = data.coins;
    const totalDensities = coins.reduce((s, c) => s + c.density_count, 0);
    const topWall = coins.reduce(
      (m, c) => Math.max(m, c.s_long || 0, c.s_short || 0),
      0,
    );
    const totalPassVol = coins.reduce((s, c) => s + (c.passing_volume_usd || 0), 0);
    const coinsWithDensities = coins.filter((c) => c.density_count > 0).length;
    return { totalDensities, topWall, totalPassVol, coinsWithDensities };
  }, [data]);

  if (!stats) {
    return (
      <div className="bg-bg-panel border-b border-edge px-4 py-1.5 flex items-center gap-4 text-xs text-muted">
        <span>Calculating stats…</span>
      </div>
    );
  }

  return (
    <div className="bg-bg-panel border-b border-edge px-4 py-1.5 flex items-center gap-4 text-xs flex-wrap">
      <div className="flex items-center gap-1.5">
        <span className="w-2 h-2 rounded-full bg-bull pulse-dot" />
        <span className="text-muted">Live</span>
      </div>
      <div className="h-3 w-px bg-edge" />
      <div className="flex items-center gap-1">
        <span className="text-muted">Coins:</span>
        <span className="font-mono text-accent">{data?.total_coins ?? 0}</span>
      </div>
      <div className="h-3 w-px bg-edge" />
      <div className="flex items-center gap-1">
        <span className="text-muted">With Densities:</span>
        <span className="font-mono text-bull">{stats.coinsWithDensities}</span>
      </div>
      <div className="h-3 w-px bg-edge" />
      <div className="flex items-center gap-1">
        <span className="text-muted">Total Densities:</span>
        <span className="font-mono">{stats.totalDensities}</span>
      </div>
      <div className="h-3 w-px bg-edge" />
      <div className="flex items-center gap-1">
        <span className="text-muted">Top Wall:</span>
        <span className="font-mono text-accent">{fmtUSD(stats.topWall)}</span>
      </div>
      <div className="h-3 w-px bg-edge" />
      <div className="flex items-center gap-1">
        <span className="text-muted">Pass Vol:</span>
        <span className="font-mono">{fmtUSD(stats.totalPassVol)}</span>
      </div>
      <div className="h-3 w-px bg-edge" />
      <div className="flex items-center gap-1">
        <span className="text-muted">Scan Rate:</span>
        <span className="font-mono text-bull">1s</span>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- component
export default function Screener() {
  const [data, setData] = useState<ScanResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdate, setLastUpdate] = useState(0);

  // filters
  const [minDensity, setMinDensity] = useState("");
  const [minCorrelation, setMinCorrelation] = useState("");
  const [sideFilter, setSideFilter] = useState("both");
  const [search, setSearch] = useState("");

  // sorting
  const [sortKey, setSortKey] = useState<SortKey>("s_long");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc");

  // selected coin detail
  const [selected, setSelected] = useState<CoinRow | null>(null);

  // hovered coin for mini-chart tooltip
  const [hoveredCoin, setHoveredCoin] = useState<CoinRow | null>(null);
  const tooltipRef = useRef<HTMLDivElement>(null);

  // Update tooltip position via direct DOM manipulation (no re-render on mousemove)
  const handleRowMouseMove = useCallback((e: React.MouseEvent) => {
    if (!tooltipRef.current) return;
    const W = 312;
    const H = 240;
    const left = e.clientX + 16 > window.innerWidth - W ? e.clientX - W - 16 : e.clientX + 16;
    const top = e.clientY + 16 > window.innerHeight - H ? e.clientY - H - 16 : e.clientY + 16;
    tooltipRef.current.style.left = `${left}px`;
    tooltipRef.current.style.top = `${top}px`;
  }, []);

  const pollRef = useRef<number | null>(null);

  // --- fetch from REST ---
  const fetchScan = useCallback(async () => {
    try {
      const params: Record<string, any> = { limit: 200 };
      if (minDensity) params.min_density_usd = parseFloat(minDensity);
      if (minCorrelation) params.min_correlation = parseFloat(minCorrelation);
      if (sideFilter !== "both") params.side = sideFilter;
      const result = await api.screenerScan(params);
      setData(result);
      setLastUpdate(Date.now());
      setError(null);
    } catch (e: any) {
      setError(e.message || "Failed to fetch screener data");
    } finally {
      setLoading(false);
    }
  }, [minDensity, minCorrelation, sideFilter]);

  // --- initial load + polling ---
  useEffect(() => {
    fetchScan();
    pollRef.current = window.setInterval(fetchScan, 5000);
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
  }, [fetchScan]);

  // --- WebSocket real-time updates ---
  useEffect(() => {
    wsClient.connect();
    const handler = (payload: ScanResult) => {
      if (payload && payload.coins) {
        setData(payload);
        setLastUpdate(Date.now());
        setError(null);
      }
    };
    wsClient.subscribe("screener.scan", handler);
    return () => {
      wsClient.unsubscribe("screener.scan", handler);
    };
  }, []);

  // --- sorting + filtering (client-side on top of server filter) ---
  const sortedCoins = useMemo(() => {
    if (!data?.coins) return [];
    let coins = [...data.coins];
    // client-side search
    if (search.trim()) {
      const q = search.trim().toUpperCase();
      coins = coins.filter((c) => c.symbol.includes(q));
    }
    // sort
    coins.sort((a, b) => {
      const av = (a as any)[sortKey] ?? 0;
      const bv = (b as any)[sortKey] ?? 0;
      if (typeof av === "string" && typeof bv === "string") {
        return sortDir === "asc" ? av.localeCompare(bv) : bv.localeCompare(av);
      }
      return sortDir === "asc" ? av - bv : bv - av;
    });
    return coins;
  }, [data, search, sortKey, sortDir]);

  // compute max wall value for bar scaling
  const maxWall = useMemo(() => {
    if (!sortedCoins.length) return 1;
    return Math.max(
      ...sortedCoins.map((c) => Math.max(c.s_long || 0, c.s_short || 0)),
      1,
    );
  }, [sortedCoins]);

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setSortDir("desc");
    }
  };

  const sortArrow = (key: SortKey) => (sortKey === key ? (sortDir === "asc" ? " ↑" : " ↓") : "");

  // --- render ---
  return (
    <div className="h-full flex flex-col bg-bg">
      {/* header bar */}
      <div className="bg-bg-panel border-b border-edge px-4 py-2 flex items-center justify-between gap-3 flex-wrap">
        <div className="flex items-center gap-3">
          <div className="w-7 h-7 rounded-md bg-accent flex items-center justify-center font-bold text-white text-sm">
            S
          </div>
          <h1 className="font-bold text-base">Screener</h1>
          <span className="text-xs text-muted">
            {data ? `${data.returned}/${data.total_coins} coins` : "loading…"}
          </span>
          {lastUpdate > 0 && (
            <span className="text-xs text-muted">
              · updated {new Date(lastUpdate).toLocaleTimeString()}
            </span>
          )}
        </div>
      </div>

      {/* live stats bar */}
      <StatsBar data={data} />

      {/* filter bar */}
      <div className="bg-bg-panel border-b border-edge px-4 py-2 flex items-center gap-2 flex-wrap">
        <input
          type="text"
          placeholder="Search symbol…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="bg-bg-card border border-edge rounded-md px-2 py-1 text-sm w-32 focus:outline-none focus:border-accent"
        />
        <div className="h-5 w-px bg-edge" />
        <label className="text-xs text-muted flex items-center gap-1">
          Min Density:
          <input
            type="number"
            placeholder="USD"
            value={minDensity}
            onChange={(e) => setMinDensity(e.target.value)}
            className="bg-bg-card border border-edge rounded-md px-2 py-1 text-sm w-20 focus:outline-none focus:border-accent"
          />
        </label>
        <label className="text-xs text-muted flex items-center gap-1">
          Min Corr:
          <input
            type="number"
            step="0.1"
            placeholder="-1..1"
            value={minCorrelation}
            onChange={(e) => setMinCorrelation(e.target.value)}
            className="bg-bg-card border border-edge rounded-md px-2 py-1 text-sm w-20 focus:outline-none focus:border-accent"
          />
        </label>
        <select
          value={sideFilter}
          onChange={(e) => setSideFilter(e.target.value)}
          className="bg-bg-card border border-edge rounded-md px-2 py-1 text-sm focus:outline-none focus:border-accent"
        >
          <option value="both">Both Sides</option>
          <option value="long">Long Only (bid walls)</option>
          <option value="short">Short Only (ask walls)</option>
        </select>
        <button onClick={fetchScan} className="btn-ghost text-xs">↻ Refresh</button>
      </div>

      {/* error banner */}
      {error && (
        <div className="bg-bear/10 border-b border-bear/30 px-4 py-1.5 text-xs text-bear">
          ⚠ {error}
        </div>
      )}

      {/* table */}
      <div className="flex-1 min-h-0 overflow-auto">
        {loading && !data ? (
          <div className="flex items-center justify-center h-full text-muted text-sm">
            Loading screener data…
          </div>
        ) : sortedCoins.length === 0 ? (
          <div className="flex flex-col items-center justify-center h-full text-muted text-sm gap-2">
            <span className="text-3xl">📡</span>
            <p>No coins match the current filters.</p>
            <p className="text-xs">The screener scans all Binance USDT pairs every 1 second via WebSocket.</p>
            <p className="text-xs">If no data appears, the backend may be unable to reach Binance (network/proxy issue).</p>
          </div>
        ) : (
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-bg-panel border-b border-edge z-10">
              <tr className="text-xs text-muted">
                <th className="text-left px-3 py-2 cursor-pointer hover:text-accent" onClick={() => toggleSort("symbol")}>
                  Symbol{sortArrow("symbol")}
                </th>
                <th className="text-right px-3 py-2 cursor-pointer hover:text-accent" onClick={() => toggleSort("price")}>
                  Price{sortArrow("price")}
                </th>
                <th className="text-right px-3 py-2 cursor-pointer hover:text-accent" onClick={() => toggleSort("change_pct")}>
                  24h%{sortArrow("change_pct")}
                </th>
                <th className="text-right px-3 py-2 cursor-pointer hover:text-accent text-bull" onClick={() => toggleSort("s_long")}>
                  S LONG{sortArrow("s_long")}
                </th>
                <th className="text-right px-3 py-2 cursor-pointer hover:text-accent text-bear" onClick={() => toggleSort("s_short")}>
                  S SHORT{sortArrow("s_short")}
                </th>
                <th className="text-center px-3 py-2 cursor-pointer hover:text-accent" onClick={() => toggleSort("density_count")}>
                  Densities{sortArrow("density_count")}
                </th>
                <th className="text-right px-3 py-2 cursor-pointer hover:text-accent" onClick={() => toggleSort("density_lifetime_min")}>
                  Lifetime{sortArrow("density_lifetime_min")}
                </th>
                <th className="text-right px-3 py-2 cursor-pointer hover:text-accent" onClick={() => toggleSort("corrosion_time_min")}>
                  Corrosion{sortArrow("corrosion_time_min")}
                </th>
                <th className="text-right px-3 py-2 cursor-pointer hover:text-accent" onClick={() => toggleSort("btc_correlation")}>
                  BTC Corr{sortArrow("btc_correlation")}
                </th>
                <th className="text-right px-3 py-2 cursor-pointer hover:text-accent" onClick={() => toggleSort("passing_volume_usd")}>
                  Pass Vol 5m{sortArrow("passing_volume_usd")}
                </th>
                <th className="text-center px-3 py-2">Candles</th>
              </tr>
            </thead>
            <tbody>
              {sortedCoins.map((coin) => (
                <tr
                  key={coin.symbol}
                  onClick={() => setSelected(coin)}
                  onMouseEnter={() => setHoveredCoin(coin)}
                  onMouseMove={handleRowMouseMove}
                  onMouseLeave={() => setHoveredCoin(null)}
                  className="border-b border-edge/50 hover:bg-bg-hover cursor-pointer transition-colors"
                >
                  <td className="px-3 py-2 font-mono font-medium text-accent">{coin.symbol}</td>
                  <PriceCell symbol={coin.symbol} price={coin.price} />
                  <td className={`px-3 py-2 text-right font-mono ${coin.change_pct >= 0 ? "text-bull" : "text-bear"}`}>
                    {fmtPct(coin.change_pct)}
                  </td>
                  <td className="px-3 py-2">
                    <WallBar value={coin.s_long} max={maxWall} side="long" />
                  </td>
                  <td className="px-3 py-2">
                    <WallBar value={coin.s_short} max={maxWall} side="short" />
                  </td>
                  <td className="px-3 py-2 text-center">
                    <DensityBadge row={coin} />
                  </td>
                  <td className="px-3 py-2 text-right font-mono text-xs">
                    {fmtMin(coin.density_lifetime_min)}
                  </td>
                  <td className="px-3 py-2 text-right font-mono text-xs">
                    {fmtMin(coin.corrosion_time_min)}
                  </td>
                  <td className={`px-3 py-2 text-right font-mono text-xs ${corrColor(coin.btc_correlation)}`}>
                    {fmtCorr(coin.btc_correlation)}
                  </td>
                  <td className="px-3 py-2 text-right font-mono text-xs">
                    {fmtUSD(coin.passing_volume_usd)}
                  </td>
                  <td className="px-3 py-2 text-center">
                    <CandleSpark candles={coin.candles} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* hover mini-chart tooltip */}
      {hoveredCoin && (
        <div
          ref={tooltipRef}
          className="fixed z-40 pointer-events-none"
          style={{ left: 0, top: 0 }}
        >
          <HoverMiniChart coin={hoveredCoin} />
        </div>
      )}

      {/* detail drawer */}
      {selected && (
        <div
          className="fixed inset-0 bg-black/50 z-50 flex items-end sm:items-center justify-center p-4"
          onClick={() => setSelected(null)}
        >
          <div
            className="bg-bg-panel border border-edge rounded-lg max-w-2xl w-full max-h-[80vh] overflow-auto"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between px-4 py-3 border-b border-edge">
              <h2 className="font-bold text-lg font-mono text-accent">{selected.symbol}</h2>
              <button onClick={() => setSelected(null)} className="text-muted hover:text-white text-xl leading-none">
                ×
              </button>
            </div>
            <div className="p-4 space-y-3">
              {/* price row */}
              <div className="flex items-center gap-4">
                <div>
                  <div className="text-xs text-muted">Price</div>
                  <div className="font-mono text-xl">{fmtPrice(selected.price)}</div>
                </div>
                <div>
                  <div className="text-xs text-muted">24h Change</div>
                  <div className={`font-mono ${selected.change_pct >= 0 ? "text-bull" : "text-bear"}`}>
                    {fmtPct(selected.change_pct)}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-muted">BTC Correlation</div>
                  <div className={`font-mono ${corrColor(selected.btc_correlation)}`}>
                    {fmtCorr(selected.btc_correlation)}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-muted">Pass Vol 5m</div>
                  <div className="font-mono">{fmtUSD(selected.passing_volume_usd)}</div>
                </div>
              </div>

              {/* density summary */}
              <div className="grid grid-cols-2 gap-2">
                <div className="bg-bg-card rounded-md p-3 border border-edge">
                  <div className="text-xs text-bull mb-1">S LONG (bid walls)</div>
                  <div className="font-mono text-lg text-bull">{fmtUSD(selected.s_long)}</div>
                </div>
                <div className="bg-bg-card rounded-md p-3 border border-edge">
                  <div className="text-xs text-bear mb-1">S SHORT (ask walls)</div>
                  <div className="font-mono text-lg text-bear">{fmtUSD(selected.s_short)}</div>
                </div>
              </div>

              <div className="grid grid-cols-3 gap-2">
                <div className="bg-bg-card rounded-md p-2 border border-edge text-center">
                  <div className="text-xs text-muted">Densities</div>
                  <div className="font-mono">{selected.density_count}</div>
                </div>
                <div className="bg-bg-card rounded-md p-2 border border-edge text-center">
                  <div className="text-xs text-muted">Lifetime</div>
                  <div className="font-mono">{fmtMin(selected.density_lifetime_min)}</div>
                </div>
                <div className="bg-bg-card rounded-md p-2 border border-edge text-center">
                  <div className="text-xs text-muted">Corrosion</div>
                  <div className="font-mono">{fmtMin(selected.corrosion_time_min)}</div>
                </div>
              </div>

              {/* density list */}
              {selected.densities && selected.densities.length > 0 && (
                <div>
                  <h3 className="text-sm font-medium mb-2">Active Densities</h3>
                  <div className="space-y-1">
                    {selected.densities.map((d, i) => (
                      <div
                        key={i}
                        className="flex items-center justify-between bg-bg-card rounded-md px-3 py-2 border border-edge text-sm"
                      >
                        <div className="flex items-center gap-2">
                          <span className={`chip ${d.side === "bid" ? "bg-bull/20 text-bull" : "bg-bear/20 text-bear"}`}>
                            {d.side === "bid" ? "BID" : "ASK"}
                          </span>
                          <span className="font-mono">{fmtPrice(d.price)}</span>
                        </div>
                        <div className="flex items-center gap-4 text-xs font-mono">
                          <span className="text-muted">Size: {d.size.toFixed(2)}</span>
                          <span className="text-accent">{fmtUSD(d.value_usd)}</span>
                          <span className="text-muted">Peak: {d.peak_size.toFixed(2)}</span>
                          <span className="text-muted">{fmtMin(d.lifetime_min)}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* candles */}
              {selected.candles && selected.candles.length > 0 && (
                <div>
                  <h3 className="text-sm font-medium mb-2">Last 5 Candles (1m)</h3>
                  <div className="flex gap-2">
                    {selected.candles.map((c, i) => {
                      const isUp = c.close >= c.open;
                      return (
                        <div
                          key={i}
                          className={`flex-1 bg-bg-card rounded-md p-2 border border-edge text-xs font-mono ${
                            isUp ? "border-bull/30" : "border-bear/30"
                          }`}
                        >
                          <div className={isUp ? "text-bull" : "text-bear"}>
                            {isUp ? "▲" : "▼"} {fmtPrice(c.close)}
                          </div>
                          <div className="text-muted mt-1">
                            H: {fmtPrice(c.high)}<br />
                            L: {fmtPrice(c.low)}<br />
                            V: {c.volume.toFixed(0)}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
