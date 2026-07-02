/**
 * REST API client for the ScalpSignal backend.
 */

const BASE = "/api/v1";

async function get<T = any>(path: string): Promise<T> {
  const res = await fetch(`${BASE}${path}`);
  if (!res.ok) throw new Error(`API ${path}: ${res.status}`);
  return res.json();
}

export const api = {
  symbols: () => get("/markets/symbols"),
  orderbook: (symbol: string, depth = 20) =>
    get(`/markets/orderbook/${symbol}?depth=${depth}`),
  metrics: (symbol: string) => get(`/markets/metrics/${symbol}`),
  lastTrade: (symbol: string) => get(`/markets/trades/${symbol}/last`),
  lastKline: (symbol: string, interval = "1m") =>
    get(`/markets/klines/${symbol}/last?interval=${interval}`),
  /** Historical OHLCV klines (fetched from Binance REST, cached in Redis). */
  klines: (symbol: string, interval = "1m", limit = 500) =>
    get(`/markets/klines/${symbol}?interval=${interval}&limit=${limit}`),
  // --- analytics ---
  orderBlocks: (symbol: string, unmitigated = false) =>
    get(`/analytics/orderblocks/${symbol}${unmitigated ? "?unmitigated=true" : ""}`),
  liquidity: (symbol: string, unswept = false) =>
    get(`/analytics/liquidity/${symbol}${unswept ? "?unswept=true" : ""}`),
  volumeProfile: (symbol: string) => get(`/analytics/volumeprofile/${symbol}`),
  /** Combined confluence: order blocks + liquidity zones + CVD + POC/VAH/VAL + indicators. */
  confluence: (symbol: string) => get(`/analytics/confluence/${symbol}`),
  status: () => get("/markets/status"),
  health: () => fetch("/health").then((r) => r.json()),
  recentSignals: (limit = 20) => get(`/signals/recent?limit=${limit}`),
  activeSignals: (symbol?: string) =>
    get(`/signals/active${symbol ? `?symbol=${symbol}` : ""}`),
  // --- screener ---
  screenerScan: (params?: {
    min_density_usd?: number;
    min_correlation?: number;
    side?: string;
    limit?: number;
  }) => {
    const q = new URLSearchParams();
    if (params?.min_density_usd != null)
      q.set("min_density_usd", String(params.min_density_usd));
    if (params?.min_correlation != null)
      q.set("min_correlation", String(params.min_correlation));
    if (params?.side) q.set("side", params.side);
    if (params?.limit != null) q.set("limit", String(params.limit));
    const qs = q.toString();
    return get(`/screener/scan${qs ? `?${qs}` : ""}`);
  },
  screenerSymbol: (symbol: string) => get(`/screener/${symbol}`),
  // --- papertrade ---
  papertradeResults: () => get("/papertrade/results"),
  papertradeTrades: (limit = 50, symbol?: string) => {
    const q = new URLSearchParams({ limit: String(limit) });
    if (symbol) q.set("symbol", symbol);
    return get(`/papertrade/trades?${q.toString()}`);
  },
};

export interface OrderBook {
  symbol: string;
  ts: number;
  bids: [number, number][];
  asks: [number, number][];
}

export interface Metrics {
  symbol: string;
  ts: number;
  mid: number;
  spread: number;
  best_bid: number;
  best_ask: number;
  bid_volume: number;
  ask_volume: number;
  imbalance: number;
  walls: { price: number; size: number; side: string }[];
}

export interface Kline {
  open_time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  close_time?: number;
  closed?: boolean;
  change_pct?: number;
}

export interface KlinesResponse {
  symbol: string;
  interval: string;
  candles: Kline[];
  count?: number;
  fetched_at?: number;
  error?: string;
}

export interface OrderBlock {
  symbol: string;
  ob_type: "bullish_ob" | "bearish_ob";
  high: number;
  low: number;
  formed_at: number;
  strength: number;
  mitigated: boolean;
  mitigated_at: number | null;
  price_at_mitigation: number | null;
}

export interface LiquidityZone {
  symbol: string;
  side: "bsl" | "ssl";
  price: number;
  touches: number;
  swept: boolean;
  swept_at: number | null;
}

export interface VolumeProfile {
  symbol: string;
  poc: number | null;
  vah: number | null;
  val: number | null;
  rows?: { price: number; volume: number }[];
}

export interface Confluence {
  symbol: string;
  order_blocks: OrderBlock[];
  liquidity_zones: LiquidityZone[];
  cvd?: number;
  candle_delta?: number;
  poc?: number | null;
  vah?: number | null;
  val?: number | null;
  indicators?: Record<string, number>;
}
