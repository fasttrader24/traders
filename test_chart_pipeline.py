"""Quick verification script — tests the chart data pipeline endpoints.

Verifies that the dashboard chart will receive:
  1. Historical klines (candles) from /api/v1/markets/klines/{symbol}
  2. Confluence data (order blocks + liquidity zones) from /api/v1/analytics/confluence/{symbol}

Run:  python test_chart_pipeline.py
"""

import json
import urllib.request

BASE = "http://localhost:8000/api/v1"


def fetch(path: str) -> dict:
    url = f"{BASE}{path}"
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.loads(resp.read())


def test_klines(symbol: str, interval: str, limit: int):
    print(f"\n{'='*60}")
    print(f"  KLINES: {symbol}  interval={interval}  limit={limit}")
    print(f"{'='*60}")
    data = fetch(f"/markets/klines/{symbol}?interval={interval}&limit={limit}")
    klines = data.get("candles", [])
    print(f"  symbol:   {data.get('symbol')}")
    print(f"  interval: {data.get('interval')}")
    print(f"  count:    {len(klines)}")
    if klines:
        first = klines[0]
        last = klines[-1]
        print(f"  first:    t={first['open_time']} o={first['open']} h={first['high']} l={first['low']} c={first['close']} v={first['volume']}")
        print(f"  last:     t={last['open_time']} o={last['open']} h={last['high']} l={last['low']} c={last['close']} v={last['volume']}")
        # Check time span
        span_ms = last["open_time"] - first["open_time"]
        span_min = span_ms / 60000
        span_hr = span_min / 60
        print(f"  span:     {span_min:.0f} min ({span_hr:.1f} hours)")
        # Verify OHLC sanity
        issues = 0
        for k in klines:
            if k["high"] < k["low"]:
                issues += 1
            if k["high"] < max(k["open"], k["close"]):
                issues += 1
            if k["low"] > min(k["open"], k["close"]):
                issues += 1
            if k["volume"] < 0:
                issues += 1
        print(f"  OHLC sanity issues: {issues}")
    return len(klines)


def test_confluence(symbol: str):
    print(f"\n{'='*60}")
    print(f"  CONFLUENCE: {symbol}")
    print(f"{'='*60}")
    data = fetch(f"/analytics/confluence/{symbol}")
    obs = data.get("order_blocks", [])
    lzs = data.get("liquidity_zones", [])
    print(f"  symbol:           {data.get('symbol')}")
    print(f"  order_blocks:     {len(obs)}")
    for ob in obs[:5]:
        print(f"    ob_type={ob.get('ob_type', ob.get('type', '?')):12s} high={ob['high']:<12} low={ob['low']:<12} mitigated={ob['mitigated']}")
    print(f"  liquidity_zones:   {len(lzs)}")
    for lz in lzs[:5]:
        print(f"    side={lz['side']:8s} price={lz['price']:<12} swept={lz['swept']}")
    print(f"  poc:              {data.get('poc')}")
    print(f"  vah:              {data.get('vah')}")
    print(f"  val:              {data.get('val')}")
    print(f"  cvd:              {data.get('cvd')}")
    print(f"  candle_delta:     {data.get('candle_delta')}")
    return len(obs), len(lzs)


if __name__ == "__main__":
    print("ScalpSignal — Chart Data Pipeline Verification")
    print("=" * 60)

    # Test klines for multiple timeframes
    for symbol in ["BTCUSDT", "ETHUSDT", "SOLUSDT"]:
        for interval, limit in [("1m", 500), ("5m", 500), ("15m", 300), ("30m", 200)]:
            try:
                count = test_klines(symbol, interval, limit)
                if count == 0:
                    print(f"  WARNING: 0 candles returned!")
            except Exception as e:
                print(f"  ERROR: {e}")

    # Test confluence for main symbols
    for symbol in ["BTCUSDT", "ETHUSDT", "SOLUSDT"]:
        try:
            test_confluence(symbol)
        except Exception as e:
            print(f"  ERROR: {e}")

    print(f"\n{'='*60}")
    print("  VERIFICATION COMPLETE")
    print(f"{'='*60}")
