# Analytics & Signal Engine — Detailed Specification

> **Status: Fully implemented** — 7 analytics modules, 6 signal strategies, confluence engine,
> liquidation levels, and performance tuning all live in `backend/app/analytics/` and `backend/app/signals/`.
>
> The core value layer: order flow, order blocks, liquidity, volume profile, heatmap,
> liquidations, and the multi-strategy confluence signal engine. All algorithms operate on **live**
> exchange WebSocket data (L2 orderbook + trades), not simulated.

---

## 1. Data Flow into Analytics

```mermaid
flowchart LR
    WS[Exchange WS] --> CONN[Connector]
    PF[Premium Feed REST] --> CONN
    CONN --> NORM[Normalizer]
    NORM -->|book diff| OB[L2 Orderbook]
    NORM -->|trade| TAPE[Trade Tape]
    NORM -->|kline| KL[Kline Builder]
    OB --> RD1[(Redis md.book)]
    TAPE --> RD2[(Redis md.trades)]
    KL --> RD3[(Redis md.kline)]

    RD1 --> OF[OrderFlow]
    RD1 --> HM[Heatmap]
    RD1 --> LIQ[Liquidity]
    RD1 --> DPT[Depth]
    RD2 --> OF
    RD2 --> VP[VolumeProfile]
    RD2 --> OBL[OrderBlocks]
    RD2 --> LQL[Liquidations]
    RD3 --> OBL
    RD3 --> IND[Indicators]
    RD3 --> LQL

    OF --> SIG[Signal Engine]
    OBL --> SIG
    LIQ --> SIG
    VP --> SIG
    IND --> SIG
    HM --> SIG

    SIG -->|publish| RD4[(Redis signals.live)]
    SIG -->|recent| RD5[(Redis signals:recent)]
    RD4 --> TG[Telegram Alerter]
    TG --> TGBOT[Telegram Bot API]
```

Each analytics module extends `BaseAnalytics`, subscribes to Redis pub/sub channels, and emits its own derived events. The Signal Engine consumes all of them. The Telegram Alerter subscribes to `signals.live` and pushes alerts to Elite-tier users.

---

## 2. L2 Orderbook Model

### Internal representation
```
Orderbook:
  symbol: str
  bids: SortedDict[price, volume]   # descending
  asks: SortedDict[price, volume]   # ascending
  last_update_id: int
  ts: int (ms)
```

### Maintenance
- **Snapshot** on connect (REST) → **diff** stream (WS) reconciled by `last_update_id` (Binance) / `u` sequence (Bybit) / `checksum` (OKX).
- Keep top **500 levels** per side in memory; deeper levels dropped (configurable).
- On sequence gap → re-snapshot.

### Derived metrics (recomputed each update, throttled to ~10/s)
| Metric | Formula | Use |
|--------|---------|-----|
| `mid` | (best_bid + best_ask) / 2 | reference price |
| `spread` | best_ask - best_bid | liquidity health |
| `imbalance` | (bid_vol_topN - ask_vol_topN) / (bid_vol_topN + ask_vol_topN) | directional pressure, range [-1, 1] |
| `weighted_mid` | best_bid + spread * (ask_vol / (bid_vol + ask_vol)) | microprice |
| `wall` | any level with volume > N× median level volume | resting liquidity |
| `cum_bid` / `cum_ask` | cumulative depth within X bps | depth curve |

---

## 3. Order Flow / Footprint / CVD

### 3.1 Trade classification (aggressor side)
Each trade has a `price`, `size`, `is_buyer_maker` (Binance) / direction flags.

```
if trade.is_buyer_maker:
    # taker is SELLER -> market sell
    sell_volume += size
else:
    # taker is BUYER -> market buy
    buy_volume += size
```

### 3.2 Footprint candle
A footprint candle aggregates trades within one OHLCV candle bucket:

```
FootprintCandle:
  ts, open, high, low, close
  levels: SortedDict[price, {bid_vol, ask_vol, delta}]
  total_buy, total_sell, delta (= buy - sell)
  imbalance_ratio per level
```

**Per-level imbalance highlight**: a level where `bid_vol / ask_vol > 3` (or inverse) → flagged as **imbalance** (stacking on one side).

**Absorption flag**: a level where total volume is large (top decile of candle) AND `delta` flips sign relative to candle delta AND price doesn't break through → aggressive order absorbed by limit orders → potential reversal.

### 3.3 Cumulative Volume Delta (CVD)
```
cvd = 0
for each trade in chronological order:
    cvd += (buy_volume - sell_volume)   # signed
```
CVD is a running sum; charted as a line alongside price.

### 3.4 CVD / Price divergence (exhaustion signal)
- **Bullish divergence**: price makes a **lower low**, CVD makes a **higher low** → selling pressure exhausted → potential long.
- **Bearish divergence**: price makes a **higher high**, CVD makes a **lower high** → buying pressure exhausted → potential short.
- Detected over a rolling window (e.g. last 20–50 candles) using pivot detection.

---

## 4. Order Blocks (SMC)

### 4.1 Definition
An **order block** is the last opposite-color candle before a strong impulsive (displacement) move. It represents where institutional orders likely rested.

- **Bullish OB**: last bearish (down) candle before a strong bullish displacement up.
- **Bearish OB**: last bullish (up) candle before a strong bearish displacement down.

### 4.2 Detection algorithm (pseudocode)
```
function detect_order_blocks(candles, lookback=50):
    obs = []
    for i in range(2, len(candles)):
        # displacement: current candle body > k * ATR(14) and strong directional
        atr = ATR(candles, i, 14)
        body = abs(candles[i].close - candles[i].open)
        is_displacement = body > 1.5 * atr and body > 0.6 * (candles[i].high - candles[i].low)

        if not is_displacement:
            continue

        direction = "bullish" if candles[i].close > candles[i].open else "bearish"

        # find last opposite candle before i (scan back up to N candles)
        for j in range(i-1, max(i-6, 0), -1):
            opp = "bullish" if direction == "bearish" else "bearish"
            if candle_color(candles[j]) == opp:
                zone = {
                    type: direction + "_ob",
                    high: candles[j].high,
                    low: candles[j].low,
                    formed_at: candles[j].ts,
                    mitigated: false,
                    strength: body / atr,   # displacement strength
                }
                obs.append(zone)
                break
    return obs
```

### 4.3 Mitigation tracking
- An OB is **unmitigated** until price returns into `[zone.low, zone.high]`.
- On mitigation: mark `mitigated=true`, `mitigated_at=now`.
- **Fresh** (unmitigated) OBs are the actionable ones for signals.

### 4.4 Order-flow confirmation inside OB
When price taps an unmitigated OB zone, check order flow at that moment:
- Absorption present? (large volume, delta flip)
- CVD diverging from price?
- Imbalance stacking against the breakout direction?
→ If yes, **high-probability reversal** signal.

### 4.5 "Order block with high volume = reversal prediction"
This directly addresses the requirement: large resting volume in an OB zone, when price returns and order flow confirms absorption, predicts a price reversal. The zone + confirmation = the signal.

---

## 5. Liquidity Zones & Sweeps

### 5.1 Liquidity zones
- **Buy-side liquidity (BSL)**: clusters of equal highs (resistance) where stops rest above.
- **Sell-side liquidity (SSL)**: clusters of equal lows (support) where stops rest below.
- Detected by clustering pivot highs/lows within a tolerance (e.g. 0.05% or 1×spread).

```
function find_liquidity(candles, tolerance_pct=0.05):
    pivots_high = pivot_highs(candles, left=5, right=5)
    pivots_low  = pivot_lows(candles, left=5, right=5)
    bsl = cluster(pivots_high, tolerance_pct)   # equal highs
    ssl = cluster(pivots_low, tolerance_pct)    # equal lows
    return bsl, ssl
```

### 5.2 Sweep detection (reversal trigger)
A **liquidity sweep** = price wicks beyond a liquidity level then **reclaims** it within the same or next candle.

```
function is_sweep(candle, level, side):
    if side == "buy":   # BSL swept
        wick_above = candle.high > level
        body_close_below = candle.close < level
        return wick_above and body_close_below
    else:               # SSL swept
        wick_below = candle.low < level
        body_close_above = candle.close > level
        return wick_below and body_close_above
```

A sweep + reclaim + CVD divergence = **high-probability reversal** (stops grabbed, smart money enters opposite).

---

## 6. Volume Profile (VPVR)

### 6.1 Construction
- Over a visible range (or session), bin trades by price into N rows (e.g. 0.1% bins or fixed tick size).
- Each row: `price, total_volume, buy_vol, sell_vol`.
- **POC** (Point of Control) = price row with max volume.
- **VAH** / **VAL** = Value Area High/Low: the range containing 70% of volume around POC.

### 6.2 Algorithm
```
function volume_profile(trades, start_ts, end_ts, bin_size):
    rows = defaultdict(float)
    for t in trades where start_ts <= t.ts <= end_ts:
        bin = round(t.price / bin_size) * bin_size
        rows[bin] += t.size
    poc = argmax(rows)
    # expand outward from POC accumulating volume until 70% of total captured
    vah, val = value_area(rows, poc, target_pct=0.70)
    return rows, poc, vah, val
```

### 6.3 Signal use
- Price far from POC → mean-reversion candidate.
- Price at VAH/VAL → value-area edge, potential reversal.
- POC acts as magnet / support-resistance.

---

## 7. Depth Heatmap (Bookmap-style)

### 7.1 Concept
A 2D grid: **x = time**, **y = price**, **color intensity = resting order volume** at that price at that time. Shows how liquidity evolves — walls appearing/disappearing, spoofing, absorption.

### 7.2 Implementation
- Sample the L2 book every ~100ms (configurable).
- Store a rolling buffer of `(ts, [(price, vol), ...])` for top 200 levels each side.
- Frontend renders via **WebGL** as a heatmap texture:
  - Each column = one time sample.
  - Each row = a price level.
  - Pixel alpha/intensity = `log(1 + vol)` normalized.
- Bid levels rendered in one hue (e.g. green), ask levels in another (e.g. red).

### 7.3 Performance
- Buffer kept in Redis as a ring buffer per symbol (`heatmap.{symbol}`).
- Only deltas sent over WS to client (bandwidth-efficient).
- WebGL shader does the color mapping on GPU → 60fps even with thousands of cells.

---

## 8. Liquidation Levels

> **Status: Implemented** in `app/analytics/liquidations.py` — `LiquidationAnalytics` module (7th analytics module, registered in `AnalyticsEngine`).

### 8.1 Leverage-Bucket Model
Crypto exchanges don't expose open-interest per-price in real time publicly, so we **estimate** liquidation clusters using a leverage-bucket model:

- **Leverage tiers**: `(5, 10, 25, 50, 100)` with corresponding maintenance margins.
- **Long liquidation price**: `entry × (1 - 1/leverage + maintenance_margin)`
- **Short liquidation price**: `entry × (1 + 1/leverage - maintenance_margin)`
- Entry prices are estimated from recent **swing highs** (shorts likely entered near resistance) and **swing lows** (longs likely entered near support), detected via pivot high/low analysis.
- For each swing level, compute the liquidation price at each leverage tier → produces a set of `LiquidationLevel` objects.

### 8.2 Clustering
- Individual liquidation levels are clustered into `LiquidationZone` objects using `CLUSTER_TOLERANCE_PCT = 0.4%`.
- Zones with higher leverage tiers (50x, 100x) are denser and more likely to trigger cascades.
- Published to Redis channel `liquidations.{symbol}`.

### 8.3 Cascade Detection
- **Trigger**: price moves ≥ `0.8%` within a `60-second` window (`CASCADE_MOVE_PCT`, `CASCADE_WINDOW_MS`).
- **Confirmation**: volume spike ≥ `2.5×` the rolling average (`CASCADE_VOL_MULT`).
- When price moves rapidly through a liquidation zone with volume confirmation → `CascadeEvent` is emitted.
- Published to Redis channel `liquidation.cascade.{symbol}`.
- Useful as confirmation or counter-signal: cascade exhaustion often marks reversal points.

### 8.4 REST Endpoints
- `GET /analytics/liquidations/{symbol}` — returns liquidation zones.
- `GET /analytics/liquidations/{symbol}/levels` — returns individual liquidation levels.
- Both gated to Elite tier (see tier table in section 12).

---

## 9. Indicators (confluence helpers)
Standard TA computed on klines:
- **EMA** (9, 21, 50, 200) — trend.
- **RSI** (14) — momentum / divergence.
- **VWAP** (session) — institutional fair value.
- **ATR** (14) — volatility for SL sizing.
- **Bollinger Bands** — volatility extremes.
- **Stochastic RSI** — overbought/oversold.

---

## 10. Signal Engine — Confluence Scoring

### 10.1 Architecture
```
SignalEngine:
    strategies: list[Strategy]   # each emits CandidateSignal
    min_confidence: float        # publish threshold
    min_agreement: int           # min strategies agreeing

    on_analytics_event(event):
        for s in strategies:
            candidate = s.evaluate(event, context)
            if candidate:
                confluence = aggregate(candidates_for_same_symbol_side)
                if confluence.score >= min_confidence and confluence.agreement >= min_agreement:
                    publish(Signal(...))
```

### 10.2 Candidate Signal
```
CandidateSignal:
    symbol, side (long/short)
    entry_zone: (low, high)
    stop_loss: price
    take_profit: list[price]   # TP1, TP2, TP3
    confidence: 0..100
    factors: list[str]         # which signals triggered
    timeframe
    ts
```

### 10.3 Confluence aggregation
When multiple strategies emit candidates for the **same symbol + same side** within a short window (e.g. 30s):
```
score = sum(strategy.weight * strategy.confidence) for each agreeing strategy
agreement = count of agreeing strategies
final_confidence = normalize(score, 0..100)
```
Each strategy has a weight (e.g. OB-retest 0.3, liquidity-sweep 0.3, CVD-divergence 0.2, absorption 0.2).

### 10.4 Entry / SL / TP construction
- **Entry zone**: the OB zone or sweep level (where price is expected to react).
- **Stop loss**: just beyond the zone (structure invalidation), sized by ATR (e.g. 1.5×ATR beyond zone edge).
- **Take profits**:
  - TP1 = nearest liquidity / POC (1R).
  - TP2 = next liquidity / opposite OB (2R).
  - TP3 = major structure level (3R).
- **Risk/Reward** computed and shown; signals below 1.5R are filtered out.

### 10.5 Strategies (phase 1)

| # | Strategy | Trigger | Weight |
|---|----------|---------|--------|
| 1 | SMC Order Block retest | price taps unmitigated OB + absorption + delta flip | 0.30 |
| 2 | Liquidity sweep reversal | BSL/SSL swept + reclaim + CVD divergence | 0.30 |
| 3 | CVD/Price divergence | price LL/HH but CVD opposite | 0.20 |
| 4 | Absorption at key level | large volume absorbed at OB/POC/VA edge + delta flip | 0.20 |
| 5 | VWAP mean reversion | price > 2σ from VWAP + volume spike + OB | 0.15 |
| 6 | Volume spike + OB | anomalous volume into OB zone | 0.15 |

### 10.6 Signal lifecycle
```
status: active -> triggered (price entered zone) -> hit_tp1 -> hit_tp2 -> hit_tp3 -> closed_win
                                                                  -> hit_sl -> closed_loss
                                                                  -> expired (time-based, e.g. 1h)
```
Persisted to PostgreSQL for **win-rate analytics** shown to users (social proof → conversions).

---

## 11. Performance & Throttling

> **Status: Implemented** — see `app/utils/cache.py` and `app/api/ws/hub.py`.

### 11.1 Analytics Throttling
- Analytics modules throttle heavy computations (volume profile, OB scan) to once per candle close or every N seconds.
- Order flow / CVD update per trade but publish at most 10/s to WS.
- Heatmap samples at 10/s.
- Signal engine evaluates on every analytics event but deduplicates (one signal per symbol+side per 5 min unless confidence jumps).
- All intermediate state in Redis; recent signals in Redis `signals:recent` list (for admin win-rate analytics).

### 11.2 Response Caching (`app/utils/cache.py`)
- `@cached(ttl, key_prefix)` decorator — Redis-backed, JSON-serialized response caching.
- Fail-open: if Redis is down, the endpoint still executes normally (cache miss).
- Applied to: volume profile (5s), heatmap (3s), confluence (5s), admin overview (10s), admin tiers/revenue/subscriptions (15s), admin daily revenue (60s).
- `invalidate_cache(prefix)` — SCAN-based invalidation for when underlying data changes.

### 11.3 Rate Limiting (`app/utils/cache.py`)
- `RateLimiter.check(key, max_calls, window_s)` — Redis INCR-based sliding window.
- Used on payment-creation endpoints to prevent suffix exhaustion / abuse.

### 11.4 WS Hub Frame Coalescing (`app/api/ws/hub.py`)
- `COALESCE_PREFIXES = ("book.", "trades.", "metrics.")` — high-frequency channels.
- When a client's asyncio queue is full (`QueueFull`), instead of dropping the new frame, `_try_replace()` scans the queue for a stale frame on the same channel and replaces it with the latest.
- This ensures clients always see the most recent state under backpressure, rather than stale queued data.
- Counters tracked per client: `frames_sent`, `frames_dropped`, `frames_coalesced`.
- `get_stats()` exposes aggregate metrics via `GET /markets/ws-stats`.

---

## 12. Tier Gating of Analytics

| Feature | Free | Pro | Elite |
|---------|------|-----|-------|
| Delayed signals (60s) | ✅ | — | — |
| Real-time signals | — | ✅ | ✅ |
| Orderbook ladder | top 10 | top 50 | full |
| Footprint | — | ✅ | ✅ |
| CVD | — | ✅ | ✅ |
| Order blocks | — | ✅ | ✅ |
| Liquidity zones | — | ✅ | ✅ |
| Volume profile | — | ✅ | ✅ |
| Depth heatmap | — | ✅ | ✅ |
| Liquidation levels | — | — | ✅ |
| Telegram alerts | — | — | ✅ |
| Premium feed (gold/forex) | — | — | ✅ |
| API access | — | — | ✅ |
| Symbols | 1 | 5 | unlimited |

This gating is enforced at the WS Hub channel level (`app/api/ws/channels.py`) and REST dependency layer (`app/auth/deps.py` → `require_tier()`).
