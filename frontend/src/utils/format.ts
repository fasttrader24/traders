/**
 * Shared price formatting utility.
 * Adapts decimal precision based on price magnitude to match Binance's tick sizes.
 *
 * Examples:
 *   fmtPrice(58742.01)  → "58,742.01"
 *   fmtPrice(1578.79)    → "1,578.7900"
 *   fmtPrice(74.78)      → "74.7800"
 *   fmtPrice(0.397)      → "0.39700"
 *   fmtPrice(0.00001234) → "0.000012"
 */

export function fmtPrice(p: number): string {
  if (p == null || isNaN(p)) return "—";
  if (p >= 1000) return p.toLocaleString("en-US", { maximumFractionDigits: 2, minimumFractionDigits: 2 });
  if (p >= 100) return p.toFixed(3);
  if (p >= 1) return p.toFixed(4);
  if (p >= 0.01) return p.toFixed(5);
  if (p >= 0.0001) return p.toFixed(6);
  return p.toFixed(8);
}

/** Compact USD formatter for large values (volume, market cap). */
export function fmtUSD(v: number): string {
  if (!v || v === 0) return "—";
  if (v >= 1_000_000_000) return `$${(v / 1_000_000_000).toFixed(2)}B`;
  if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `$${(v / 1_000).toFixed(1)}K`;
  return `$${v.toFixed(2)}`;
}
