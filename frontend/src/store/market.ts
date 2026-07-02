/**
 * Market data store (Zustand).
 * Holds the active symbol, interval, orderbook, metrics, trades, klines,
 * and analytics confluence (order blocks + liquidity zones).
 */

import { create } from "zustand";
import { wsClient } from "../api/ws";
import { api, type Metrics, type OrderBook, type Confluence, type Kline } from "../api/rest";

interface Trade {
  price: number;
  size: number;
  side: "buy" | "sell";
  ts: number;
}

interface MarketState {
  symbol: string;
  interval: string;
  symbols: string[];
  orderbook: OrderBook | null;
  metrics: Metrics | null;
  trades: Trade[];
  klines: Kline[];
  confluence: Confluence | null;
  connected: boolean;

  setSymbol: (s: string) => void;
  setInterval: (tf: string) => void;
  loadSymbols: () => Promise<void>;
  loadKlines: () => Promise<void>;
  loadAnalytics: () => Promise<void>;
  initFeeds: () => void;
  stopFeeds: () => void;
}

const MAX_TRADES = 60;

export const useMarket = create<MarketState>((set, get) => ({
  symbol: "BTCUSDT",
  interval: "1m",
  symbols: ["BTCUSDT", "ETHUSDT", "SOLUSDT"],
  orderbook: null,
  metrics: null,
  trades: [],
  klines: [],
  confluence: null,
  connected: false,

  setSymbol: (s) => {
    const prev = get().symbol;
    if (prev === s) return;
    // unsubscribe old channels
    wsClient.unsubscribe(`book.${prev}`);
    wsClient.unsubscribe(`trades.${prev}`);
    wsClient.unsubscribe(`metrics.${prev}`);
    wsClient.unsubscribe(`kline.${prev}`);
    set({ symbol: s, orderbook: null, metrics: null, trades: [], klines: [], confluence: null });
    get().initFeeds();
  },

  setInterval: (tf) => {
    if (get().interval === tf) return;
    set({ interval: tf, klines: [] });
    get().loadKlines();
  },

  loadSymbols: async () => {
    try {
      const data = await api.symbols();
      if (data.symbols?.length) set({ symbols: data.symbols });
    } catch {
      /* keep defaults */
    }
  },

  loadKlines: async () => {
    const { symbol, interval } = get();
    try {
      const res = await api.klines(symbol, interval, 500);
      if (res.candles?.length) set({ klines: res.candles });
    } catch {
      /* keep existing */
    }
  },

  loadAnalytics: async () => {
    const symbol = get().symbol;
    try {
      const data = await api.confluence(symbol);
      set({ confluence: data });
    } catch {
      /* keep existing */
    }
  },

  initFeeds: () => {
    const symbol = get().symbol;
    wsClient.connect();

    // book channel
    wsClient.subscribe(`book.${symbol}`, (data: OrderBook) => {
      set({ orderbook: data });
    });
    // trades channel
    wsClient.subscribe(`trades.${symbol}`, (data: Trade) => {
      set((st) => ({ trades: [data, ...st.trades].slice(0, MAX_TRADES) }));
    });
    // metrics channel
    wsClient.subscribe(`metrics.${symbol}`, (data: Metrics) => {
      set({ metrics: data });
    });
    // kline channel
    wsClient.subscribe(`kline.${symbol}`, (data: Kline) => {
      set((st) => {
        const klines = [...st.klines];
        const last = klines[klines.length - 1];
        if (last && last.open_time === data.open_time) {
          klines[klines.length - 1] = data;
        } else {
          klines.push(data);
          if (klines.length > 500) klines.shift();
        }
        return { klines };
      });
    });

    // fetch initial snapshot
    api.orderbook(symbol).then((ob) => set({ orderbook: ob })).catch(() => {});
    api.metrics(symbol).then((m) => set({ metrics: m })).catch(() => {});
    get().loadKlines();
    get().loadAnalytics();
    set({ connected: true });
  },

  stopFeeds: () => {
    const symbol = get().symbol;
    wsClient.unsubscribe(`book.${symbol}`);
    wsClient.unsubscribe(`trades.${symbol}`);
    wsClient.unsubscribe(`metrics.${symbol}`);
    wsClient.unsubscribe(`kline.${symbol}`);
    set({ connected: false });
  },
}));
