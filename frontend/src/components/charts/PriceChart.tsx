/**
 * Price chart using TradingView Lightweight Charts.
 * Renders candlesticks + volume histogram with liquidity zone and order block overlays.
 * Supports multiple timeframes (1m / 5m / 15m / 30m).
 */

import { useEffect, useRef } from "react";
import { createChart, ColorType } from "lightweight-charts";
import { useMarket } from "../../store/market";

const TIMEFRAMES = ["1m", "5m", "15m", "30m"] as const;

export default function PriceChart() {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<ReturnType<typeof createChart> | null>(null);
  const candleSeriesRef = useRef<any>(null);
  const volSeriesRef = useRef<any>(null);
  const priceLinesRef = useRef<any[]>([]);

  const klines = useMarket((s) => s.klines);
  const symbol = useMarket((s) => s.symbol);
  const interval = useMarket((s) => s.interval);
  const confluence = useMarket((s) => s.confluence);
  const changeInterval = useMarket((s) => s.setInterval);

  // --- create chart once ---
  useEffect(() => {
    if (!containerRef.current) return;
    const chart = createChart(containerRef.current, {
      layout: {
        background: { type: ColorType.Solid, color: "#111726" },
        textColor: "#94a3b8",
        fontFamily: "ui-monospace, monospace",
      },
      grid: {
        vertLines: { color: "#1c2438" },
        horzLines: { color: "#1c2438" },
      },
      rightPriceScale: { borderColor: "#222b40" },
      timeScale: { borderColor: "#222b40", timeVisible: true, secondsVisible: true },
      crosshair: { mode: 1 },
      autoSize: true,
    });

    const candleSeries = chart.addCandlestickSeries({
      upColor: "#22c55e",
      downColor: "#ef4444",
      borderUpColor: "#22c55e",
      borderDownColor: "#ef4444",
      wickUpColor: "#22c55e",
      wickDownColor: "#ef4444",
      priceFormat: { type: "price", precision: 2, minMove: 0.01 },
    });

    // volume histogram on a separate overlay scale at the bottom 18%
    const volSeries = chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "vol",
    });
    chart.priceScale("vol").applyOptions({
      scaleMargins: { top: 0.82, bottom: 0 },
    });

    chartRef.current = chart;
    candleSeriesRef.current = candleSeries;
    volSeriesRef.current = volSeries;

    return () => {
      chart.remove();
      chartRef.current = null;
      candleSeriesRef.current = null;
      volSeriesRef.current = null;
      priceLinesRef.current = [];
    };
  }, []);

  // --- update candle + volume data when klines change ---
  useEffect(() => {
    if (!candleSeriesRef.current || klines.length === 0) return;

    // Compute price precision based on the latest close price magnitude.
    // Binance uses these tick sizes; we approximate with decimal places.
    const lastClose = klines[klines.length - 1].close;
    let precision = 2;
    let minMove = 0.01;
    if (lastClose >= 1000) {
      precision = 2; minMove = 0.01;
    } else if (lastClose >= 100) {
      precision = 3; minMove = 0.001;
    } else if (lastClose >= 1) {
      precision = 4; minMove = 0.0001;
    } else if (lastClose >= 0.01) {
      precision = 5; minMove = 0.00001;
    } else {
      precision = 6; minMove = 0.000001;
    }
    candleSeriesRef.current.applyOptions({
      priceFormat: { type: "price", precision, minMove },
    });

    const ts = (t: number) => (t / 1000) as any;
    candleSeriesRef.current.setData(
      klines.map((k) => ({
        time: ts(k.open_time),
        open: k.open,
        high: k.high,
        low: k.low,
        close: k.close,
      })),
    );
    volSeriesRef.current?.setData(
      klines.map((k) => ({
        time: ts(k.open_time),
        value: k.volume,
        color: k.close >= k.open ? "rgba(34,197,94,0.35)" : "rgba(239,68,68,0.35)",
      })),
    );
  }, [klines]);

  // --- update overlays (liquidity zones + order blocks + POC) ---
  useEffect(() => {
    const series = candleSeriesRef.current;
    if (!series) return;

    // remove old price lines
    for (const pl of priceLinesRef.current) {
      try {
        series.removePriceLine(pl);
      } catch {
        /* already removed */
      }
    }
    priceLinesRef.current = [];

    if (!confluence) return;

    // liquidity zones — dashed horizontal lines
    // BSL (buy-side liquidity) = green, SSL (sell-side liquidity) = red
    for (const zone of confluence.liquidity_zones ?? []) {
      const pl = series.createPriceLine({
        price: zone.price,
        color: zone.side === "bsl" ? "rgba(34,197,94,0.7)" : "rgba(239,68,68,0.7)",
        lineWidth: 1,
        lineStyle: 2, // dashed
        axisLabelVisible: true,
        title: zone.swept ? `${zone.side.toUpperCase()}✗` : zone.side.toUpperCase(),
      });
      priceLinesRef.current.push(pl);
    }

    // order blocks — solid lines at high & low of each OB zone
    // bullish OB = green, bearish OB = red; mitigated = faded
    for (const ob of confluence.order_blocks ?? []) {
      const isBull = ob.ob_type === "bullish_ob";
      const color = ob.mitigated
        ? isBull
          ? "rgba(34,197,94,0.2)"
          : "rgba(239,68,68,0.2)"
        : isBull
          ? "rgba(34,197,94,0.5)"
          : "rgba(239,68,68,0.5)";
      const label = `${isBull ? "↑" : "↓"}OB${ob.mitigated ? "✓" : ""}`;
      const plHigh = series.createPriceLine({
        price: ob.high,
        color,
        lineWidth: 1,
        lineStyle: 0, // solid
        axisLabelVisible: false,
        title: "",
      });
      const plLow = series.createPriceLine({
        price: ob.low,
        color,
        lineWidth: 1,
        lineStyle: 0,
        axisLabelVisible: true,
        title: label,
      });
      priceLinesRef.current.push(plHigh, plLow);
    }

    // POC (Point of Control) — dotted amber line
    if (confluence.poc != null) {
      const pl = series.createPriceLine({
        price: confluence.poc,
        color: "rgba(245,158,11,0.6)",
        lineWidth: 1,
        lineStyle: 1, // dotted
        axisLabelVisible: true,
        title: "POC",
      });
      priceLinesRef.current.push(pl);
    }
  }, [confluence]);

  // --- reset data on symbol change ---
  useEffect(() => {
    candleSeriesRef.current?.setData([]);
    volSeriesRef.current?.setData([]);
  }, [symbol]);

  return (
    <div className="panel h-full flex flex-col">
      <div className="flex items-center justify-between px-3 py-2 border-b border-edge">
        <div className="flex items-center gap-2">
          <span className="font-semibold text-sm">{symbol}</span>
          {confluence?.cvd != null && (
            <span
              className={`text-xs ${confluence.cvd >= 0 ? "text-bull" : "text-bear"}`}
            >
              CVD {confluence.cvd >= 0 ? "+" : ""}
              {confluence.cvd.toFixed(0)}
            </span>
          )}
        </div>
        <div className="flex items-center gap-1">
          {TIMEFRAMES.map((tf) => (
            <button
              key={tf}
              onClick={() => changeInterval(tf)}
              className={`px-2 py-0.5 text-xs rounded transition-colors ${
                interval === tf
                  ? "bg-accent text-white"
                  : "bg-bg-card text-muted hover:bg-bg-hover"
              }`}
            >
              {tf}
            </button>
          ))}
        </div>
      </div>
      <div ref={containerRef} className="flex-1 min-h-0" />
    </div>
  );
}
