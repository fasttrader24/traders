# ScalpSignal — Professional Scalping Signal Platform

## Architecture & Implementation Plan

> A real-time, multi-exchange crypto scalping signal platform with order-flow, order blocks,
> liquidity heatmaps, footprint charts, and a subscription business model (USDT + card-to-card).

---

## 1. Confirmed Decisions

| Area | Decision |
|------|----------|
| Markets (phase 1) | Crypto — Binance, Bybit, OKX (free public WebSockets) |
| Markets (phase 4) | Gold (XAUUSD) + Forex (EURUSD, GBPUSD, USDJPY) via premium REST feed (Polygon/Alpha Vantage/Twelve Data) |
| Backend | Python 3.12 · FastAPI · asyncio · websockets |
| Frontend | React 18 (Vite SPA) · TradingView Lightweight Charts · custom WebGL/canvas |
| Payments | USDT on **both TRC20 + BEP20** (wallet monitoring, auto-confirm) + Card-to-card (admin-managed bank cards + holder names) |
| Deployment | Docker Compose, proxy as configurable setting (SOCKS5 + V2Ray), works anywhere |
| DB | PostgreSQL (users, subscriptions, payments, signals log) + Redis (live state, pub/sub, cache, rate limiting) + TimescaleDB (OHLCV/tick history) |
| Alerts | Telegram Bot API (Elite tier, signal-triggered, routed through proxy) |
| Admin | Built-in admin dashboard (users, revenue, signal win-rate, subscriptions, USDT transfers) |

---

## 2. High-Level Architecture

```mermaid
flowchart LR
    subgraph EX[Exchanges]
        BN[Binance WS]
        BY[Bybit WS]
        OK[OKX WS]
        PF[Premium Feed REST]
    end

    subgraph NET[Network / Proxy Layer]
        PR[ProxyRouter]
        S5[SOCKS5]
        V2[V2Ray/Xray]
        DIR[Direct]
    end

    subgraph BE[Backend - FastAPI]
        EC[Exchange Connectors]
        MDE[MarketData Engine]
        AE[Analytics Engine]
        SE[Signal Engine]
        TG[Telegram Alerter]
        API[REST API]
        ADM[Admin Dashboard]
        WSH[WS Hub]
        AUTH[Auth + Sub]
        PAY[Payment Engine]
        CACHE[Cache + RateLimiter]
    end

    subgraph DS[Data Stores]
        PG[(PostgreSQL)]
        TS[(TimescaleDB)]
        RD[(Redis)]
    end

    subgraph FE[Frontend - React Vite]
        UI[Dashboard SPA]
    end

    subgraph EXT[External Services]
        TGBOT[Telegram Bot API]
    end

    EX --> PR
    PR --> S5
    PR --> V2
    PR --> DIR
    PR --> EC
    EC --> MDE
    MDE --> AE
    AE --> SE
    SE --> TG
    TG --> TGBOT
    SE --> WSH
    MDE --> TS
    MDE --> RD
    AE --> RD
    SE --> RD
    SE --> PG
    API --> PG
    AUTH --> PG
    PAY --> PG
    ADM --> PG
    ADM --> RD
    API --> WSH
    API --> CACHE
    CACHE --> RD
    WSH --> UI
    API --> UI
```

---

## 3. Project Directory Structure

```
e:/python/traders/
├── docker-compose.yml
├── .env.example
├── README.md
│
├── backend/
│   ├── Dockerfile
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── alembic/                       # DB migrations
│   ├── app/
│   │   ├── main.py                    # FastAPI app factory
│   │   ├── config.py                  # Settings (pydantic-settings) + proxy config
│   │   ├── proxy/
│   │   │   ├── router.py               # ProxyRouter: picks SOCKS5/V2Ray/Direct
│   │   │   ├── socks.py               # SOCKS5 connector
│   │   │   └── v2ray.py               # V2Ray/Xray client wrapper
│   │   ├── connectors/
│   │   │   ├── base.py                # BaseExchangeConnector (abstract)
│   │   │   ├── models.py              # NormalizedTrade/BookUpdate/Kline dataclasses
│   │   │   ├── binance.py             # Binance WS connector
│   │   │   ├── bybit.py               # Bybit WS connector
│   │   │   ├── okx.py                 # OKX WS connector
│   │   │   └── premium.py            # Gold/forex REST-polling connector (phase 4)
│   │   ├── marketdata/
│   │   │   ├── engine.py              # MarketDataEngine: aggregates feeds, publishes events
│   │   │   └── orderbook.py           # L2 orderbook manager (diff + snapshot)
│   │   ├── analytics/
│   │   │   ├── base.py                # BaseAnalytics subscriber (Redis pub/sub)
│   │   │   ├── engine.py              # AnalyticsEngine: lifecycle manager for all modules
│   │   │   ├── orderflow.py           # Footprint + CVD + delta + absorption
│   │   │   ├── orderblocks.py         # SMC order blocks (bullish/bearish) + mitigation
│   │   │   ├── liquidity.py           # Liquidity zones, sweeps, equal highs/lows
│   │   │   ├── volumeprofile.py       # VPVR/POC/VAH/VAL
│   │   │   ├── heatmap.py             # Depth heatmap (bookmap-style)
│   │   │   ├── liquidations.py        # Liq levels (leverage-bucket) + cascade detection
│   │   │   └── indicators.py          # RSI, EMA, VWAP, ATR
│   │   ├── signals/
│   │   │   ├── engine.py              # SignalEngine: confluence scoring + dedup
│   │   │   ├── models.py              # Signal/CandidateSignal dataclasses
│   │   │   └── strategies/
│   │   │       ├── base.py            # BaseStrategy abstract
│   │   │       ├── smc_ob.py          # SMC order-block retest
│   │   │       ├── liquidity_sweep.py # Liquidity sweep reversal
│   │   │       ├── cvd_divergence.py  # CVD/price divergence
│   │   │       ├── absorption.py      # Absorption at key levels
│   │   │       ├── vwap_reversion.py  # VWAP mean reversion
│   │   │       └── volume_spike.py    # Volume spike + OB
│   │   ├── alerts/                    # Phase 4 — Telegram alert system
│   │   │   └── telegram.py            # TelegramAlerter: subscribes signals.live, sends alerts
│   │   ├── api/
│   │   │   ├── routes/
│   │   │   │   ├── auth.py            # register, login, refresh, me
│   │   │   │   ├── markets.py         # symbols, orderbook, metrics, trades, klines, ws-stats
│   │   │   │   ├── analytics.py       # OB, liquidity, footprint, CVD, volprofile, heatmap, indicators, liquidations, confluence
│   │   │   │   ├── signals.py         # live + history signals
│   │   │   │   ├── subscriptions.py   # current plan, expiry, upgrade
│   │   │   │   ├── payments.py        # USDT + card-to-card + admin verify
│   │   │   │   ├── alerts.py          # Telegram link/unlink/test + admin broadcast (phase 4)
│   │   │   │   └── admin.py           # Admin dashboard: overview, users, revenue, signals (phase 4)
│   │   │   └── ws/
│   │   │       ├── hub.py             # WS connection manager + pub/sub + frame coalescing
│   │   │       └── channels.py        # Channel topics + tier-gating rules
│   │   ├── auth/
│   │   │   ├── jwt.py                 # JWT encode/decode
│   │   │   └── deps.py                # get_current_user, require_admin, require_tier
│   │   ├── billing/
│   │   │   ├── plans.py               # Subscription tiers + pricing
│   │   │   ├── usdt.py                # USDT TRC20/BEP20 wallet monitor
│   │   │   ├── card2card.py           # Card-to-card submission + admin verify
│   │   │   └── subscriptions.py       # Subscription lifecycle: activate, expire, check
│   │   ├── models/                    # SQLAlchemy ORM
│   │   │   ├── database.py             # async engine, session factory, init_db
│   │   │   ├── user.py                # User model (telegram_chat_id, alert_symbols)
│   │   │   └── billing.py             # PaymentOrder, BankCard, Subscription, UsdtTransfer
│   │   ├── proxy/
│   │   │   ├── router.py              # ProxyRouter: auto/socks5/v2ray/direct
│   │   │   ├── socks.py               # SOCKS5 connector
│   │   │   └── v2ray.py               # V2Ray/Xray client wrapper
│   │   └── utils/
│   │       ├── redis.py               # async Redis client + JSON helpers
│   │       ├── cache.py               # @cached decorator + RateLimiter (phase 4)
│   │       └── logging.py             # Structured logging setup
│   └── tests/                         # (planned)
│
├── frontend/
│   ├── Dockerfile
│   ├── package.json
│   ├── vite.config.ts
│   ├── tsconfig.json
│   ├── tailwind.config.js
│   ├── postcss.config.js
│   ├── index.html
│   ├── nginx.conf                     # nginx serving built Vite SPA
│   └── src/
│       ├── main.tsx                   # React entry point
│       ├── App.tsx                    # Root component + routing
│       ├── api/
│       │   ├── rest.ts                # REST client (fetch wrapper)
│       │   └── ws.ts                  # WebSocket client with auto-reconnect
│       ├── store/
│       │   └── market.ts             # Zustand market state store
│       ├── components/
│       │   ├── charts/
│       │   │   └── PriceChart.tsx     # TradingView Lightweight Charts
│       │   ├── orderbook/
│       │   │   ├── Ladder.tsx         # Live orderbook ladder
│       │   │   └── TradeTape.tsx      # Live trade tape
│       │   ├── signals/
│       │   │   └── SignalFeed.tsx     # Live signal cards
│       │   └── layout/
│       │       └── Header.tsx        # Top nav bar
│       ├── pages/
│       │   └── Dashboard.tsx          # Main trading dashboard
│       └── styles/
│           └── globals.css           # Tailwind + dark trading theme
│
├── deploy/
│   └── xray/
│       └── config.json               # Xray-core V2Ray config template
│
└── plans/
    ├── architecture.md               # This file — overall architecture
    ├── analytics-signal-engine.md    # Analytics modules + signal strategies detail
    └── payment-engine.md             # USDT + card-to-card payment detail
```

---

## 4. Backend Specification

### 4.1 Config & Proxy Layer

**`app/config.py`** — pydantic-settings, reads `.env`:

```
# Proxy
PROXY_MODE=auto            # auto | socks5 | v2ray | direct
SOCKS5_URL=socks5://user:pass@host:1080
V2RAY_ENABLED=true
V2RAY_CONFIG_PATH=/etc/xray/config.json
V2RAY_INBOUND=socks5://127.0.0.1:10808
# Exchanges
ENABLED_EXCHANGES=["binance","bybit","okx"]   # which connectors to start
BINANCE_WS=wss://stream.binance.com:9443/ws
BYBIT_WS=wss://stream.bybit.com/v5/public/spot
OKX_WS=wss://ws.okx.com:8443/ws/v5/public
SYMBOLS=["BTCUSDT","ETHUSDT","SOLUSDT"]       # crypto symbols to stream
# Data
DATABASE_URL=postgresql+asyncpg://...
REDIS_URL=redis://redis:6379/0
# USDT payments (TRC20 + BEP20)
TRON_NODE=https://api.trongrid.io
USDT_CONTRACT=TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t   # TRC20 contract
USDT_WALLET=...                                       # platform deposit wallet
BSC_NODE=https://bsc-dataseed.binance.org
USDT_BEP20_CONTRACT=0x55d398326f99059fF775485246999027B3197955
USDT_BEP20_WALLET=...                                 # BEP20 deposit wallet
USDT_CONFIRMATIONS=1
# JWT
JWT_SECRET=...
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
# Telegram alerts (phase 4)
TELEGRAM_BOT_TOKEN=...
# Premium gold/forex feed (phase 4)
PREMIUM_FEED_PROVIDER=                  # polygon | alphavantage | twelvedata
PREMIUM_FEED_API_KEY=
PREMIUM_FEED_POLL_INTERVAL_S=10
PREMIUM_SYMBOLS=["XAUUSD","EURUSD","GBPUSD","USDJPY"]
```

**`app/proxy/router.py`** — `ProxyRouter`:
- `get_connector()` returns an `ssl`/`aiohttp` connector based on mode.
- `auto` mode: tries direct first, falls back to SOCKS5, then V2Ray on connection failure (with health checks).
- V2Ray integration: spawns/uses an Xray-core client exposing a local SOCKS5 inbound; backend connects to that local port. Config template provided in `deploy/xray/config.json`.
- All outbound WebSocket and REST calls from connectors go through `ProxyRouter`.

### 4.2 Exchange Connectors

**`app/connectors/base.py`** — `BaseExchangeConnector` (abstract):
- `start(symbols)` — opens WS per symbol via `ProxyRouter`, spawns a reconnect loop.
- `stream_names(symbol)` — returns the exchange-specific stream topics (orderbook, trades, kline).
- `on_open(ws, symbol, stream)` / `on_message(ws, symbol, stream, msg)` — per-exchange hooks.
- `_run_with_reconnect(url, symbol, stream)` — exponential backoff + jitter on disconnect.
- `_emit(event)` — pushes a `NormalizedTrade` / `NormalizedBookUpdate` / `NormalizedKline` onto the connector's asyncio queue (consumed by `MarketDataEngine`).
- Normalizes all exchange formats into a **common internal schema** defined in `app/connectors/models.py`.

Per-exchange adapters (`binance.py`, `bybit.py`, `okx.py`) handle payload mapping, ping/pong, REST snapshots, and rate limits. Binance additionally fetches an L2 REST snapshot on connect for fast book warm-up.

**`app/connectors/premium.py`** — `PremiumFeedConnector` (phase 4):
- REST-polling connector for gold (XAUUSD) and forex pairs (EURUSD, GBPUSD, USDJPY).
- Supports three providers: `polygon`, `alphavantage`, `twelvedata` (configured via `PREMIUM_FEED_PROVIDER`).
- Polls latest price every `PREMIUM_FEED_POLL_INTERVAL_S` seconds, builds 1-minute klines from polled prices.
- Emits `NormalizedTrade` + `NormalizedKline` to the same `md.{symbol}.trades` / `md.{symbol}.kline` channels as crypto connectors — analytics modules treat it identically.

### 4.3 MarketData Engine

**`app/marketdata/engine.py`** — `MarketDataEngine`:
- Manages all connectors, multiplexes feeds by `symbol`.
- `_consume_all()` drains each connector's asyncio queue and dispatches events.
- Maintains in-memory state in Redis for fast reads (orderbook, last trade, last kline, metrics).
- Publishes normalized events to Redis pub/sub channels: `md.{symbol}.book`, `md.{symbol}.trades`, `md.{symbol}.kline`.
- `_metrics_publisher()` computes spread, mid, imbalance, weighted mid every 1s and publishes `md.{symbol}.metrics`.

**`app/marketdata/orderbook.py`** — L2 book manager:
- Snapshot + incremental diff reconciliation.
- Maintains top-N levels (e.g. top 500) per side.
- Computes: spread, mid, imbalance, weighted mid, wall detection (large resting orders).

### 4.4 Analytics Engine

This is the **core value** that attracts traders. Each module extends `BaseAnalytics` (`app/analytics/base.py`), subscribes to Redis pub/sub, and emits analytics events. All modules are registered and lifecycle-managed by `AnalyticsEngine` (`app/analytics/engine.py`).

| Module | Output | Description |
|--------|--------|-------------|
| `orderflow.py` | Footprint + CVD + delta | Per-candle bid/ask volume, cumulative delta, absorption flags |
| `orderblocks.py` | Bullish/Bearish OB zones | SMC: last opposite candle before strong impulsive move; marks zone with mitigation status |
| `liquidity.py` | Liquidity zones + sweeps | Equal highs/lows, BSL/ASL, sweep detection (wick beyond level + reclaim) |
| `volumeprofile.py` | POC/VAH/VAL/VPVR | Session + visible-range volume profile |
| `heatmap.py` | Depth heatmap stream | Bookmap-style: resting liquidity intensity over time at each price |
| `liquidations.py` | Liq levels + cascades | Leverage-bucket model (5x/10x/25x/50x/100x) estimating liquidation prices from swing highs/lows; cascade detection on rapid price + volume spikes |
| `indicators.py` | RSI/EMA/VWAP/ATR | Standard TA for confluence |

**Order Block detection logic (real, actionable):**
1. Detect strong displacement move (large body, low wick overlap).
2. The last opposite-color candle before displacement = candidate OB.
3. Mark zone `[candle.low, candle.high]` with type (bullish/bearish).
4. Track mitigation: price returning into zone → signal zone.
5. Combine with order-flow: if absorption + delta flip occurs inside OB → high-probability reversal signal.

### 4.5 Signal Engine

**`app/signals/engine.py`** — `SignalEngine`:
- Runs multiple strategies in parallel, each emits candidate signals.
- **Confluence scoring**: a signal is only published when N strategies agree (configurable threshold per tier).
- Each signal includes: symbol, side (long/short), entry zone, SL, TP1/TP2/TP3, confidence %, contributing factors, timeframe.
- **Deduplication**: one signal per symbol+side per 5 min unless confidence jumps significantly.
- Publishes to Redis `signals.live` and stores recent signals in Redis `signals:recent` list (for admin win-rate analytics).
- `get_recent_signals()` / `get_active_signals()` for REST endpoints.

**Strategies (phase 1):**
1. **SMC Order Block retest** — price taps unmitigated OB + order-flow confirmation.
2. **Liquidity sweep reversal** — BSL/ASL swept + reclaim + CVD divergence.
3. **CVD/Price divergence** — price new high/low but CVD opposite → exhaustion.
4. **Absorption at key level** — large volume absorbed, delta flips, price holds.
5. **VWAP mean reversion** — extended deviation + volume spike.
6. **Volume spike + OB** — anomalous volume into OB zone.

### 4.6 API & WebSocket Layer

**REST (`app/api/routes/`) — 56 routes total:**
- `auth` — register, login, refresh, me.
- `markets` — list symbols, orderbook, metrics, last trade, last kline, market status, **ws-stats** (hub performance).
- `analytics` — order blocks, liquidity, footprint (+history), CVD, volume profile, heatmap, indicators, **liquidations** (+levels), confluence. Cached with `@cached()` decorator (3-5s TTL).
- `signals` — live + history, filter by symbol/side/status.
- `subscriptions` — current plan, expiry, upgrade.
- `payments` — create USDT payment (TRC20 + BEP20), submit card-to-card receipt, list bank cards, admin verify.
- `alerts` (phase 4) — Telegram link/unlink/test (Elite tier), admin broadcast.
- `admin` (phase 4) — overview, users (+tiers), revenue (+daily), subscriptions, signals performance, USDT transfers.

**WebSocket Hub (`app/api/ws/hub.py`):**
- Client subscribes to channels: `book.{symbol}`, `trades.{symbol}`, `kline.{symbol}`, `metrics.{symbol}`, `signals`, `heatmap.{symbol}`, `footprint.{symbol}`, `orderblocks.{symbol}`, `liquidity.{symbol}`, `volumeprofile.{symbol}`, `indicators.{symbol}`, `liquidations.{symbol}`, `liquidation.cascade.{symbol}`.
- Tier-based access control via `app/api/ws/channels.py`: free tier gets delayed/throttled feeds; paid tier gets full real-time.
- **Frame coalescing** (phase 4): for high-frequency channels (`book.`, `trades.`, `metrics.`), when a client's queue is full, the hub replaces the stale queued frame with the latest instead of dropping — ensuring the client always sees the most recent state.
- `get_stats()` returns connected_clients, by_tier, frames_sent/dropped/coalesced, drop_rate — exposed via `/markets/ws-stats`.

### 4.7 Auth & Subscription

- JWT access + refresh tokens (`app/auth/jwt.py`).
- Dependencies (`app/auth/deps.py`): `get_current_user`, `get_current_user_optional`, `require_admin`, `require_tier(min_tier)`.
- Subscription tiers:

| Tier | Price | Features |
|------|-------|----------|
| Free | 0 | Delayed signals (60s), 1 symbol, basic chart, no heatmap/footprint |
| Pro | 15 USDT/mo | Real-time signals, 5 symbols, heatmap, footprint, OB, liquidity |
| Elite | 39 USDT/mo | Everything, unlimited symbols, all strategies, Telegram alerts, premium feed, API access |

### 4.8 Payment Engine

**USDT (`app/billing/usdt.py`) — TRC20 + BEP20:**
- Each subscription purchase generates a unique **amount suffix** (e.g. `15.01`, `15.02`) to map incoming payment to user/order.
- Background worker polls TronGrid API (TRC20) and BSC node (BEP20) for incoming USDT transfers to the platform wallet every ~10s.
- On confirmed transfer matching an order amount → auto-activate subscription.
- Handles TRX/BNB fee awareness, confirmation wait (1 block).
- `UsdtTransfer` model tracks tx_hash (unique, replay-protected), network, amount, order_id.

**Card-to-card (`app/billing/card2card.py`):**
- Admin manages a pool of bank cards (bank name, card number, holder name, active flag) via admin panel.
- User selects a card, transfers Rial amount, uploads receipt image.
- Admin (or optional OCR auto-verify) confirms → subscription activated.
- Receipts stored in PostgreSQL (path) / object storage.

**Subscription lifecycle (`app/billing/subscriptions.py`):**
- `activate(user, plan, duration_days)` — sets tier + expiry.
- `check_expired()` — cron-style demotion to free tier on expiry.
- `get_current(user)` — returns active subscription or free default.

### 4.9 Telegram Alerts (Phase 4)

**`app/alerts/telegram.py`** — `TelegramAlerter`:
- Subscribes to Redis `signals.live` channel.
- When a signal is published with confidence ≥ 65%, formats an HTML message (side emoji, entry/SL/TP, strategies, factors) and sends to all subscribed Telegram users.
- Subscriber registry in Redis set `telegram:subscribers` (JSON: `{user_id, chat_id, symbols}`).
- Users link their Telegram via `/alerts/telegram/link` (Elite tier) — provides chat_id + optional symbol filter.
- Uses `proxy_router.aiohttp_session()` for outbound calls (works from Iran).
- `send_admin_alert()` helper for system notifications.

### 4.10 Admin Dashboard (Phase 4)

**`app/api/routes/admin.py`** — 8 admin-only endpoints:
- `GET /admin/overview` — users count, active subscriptions, revenue total, pending payments, WS hub stats, connector status.
- `GET /admin/users` — paginated user list.
- `GET /admin/users/tiers` — tier distribution (free/pro/elite counts).
- `GET /admin/revenue` — revenue by payment method, plan, network.
- `GET /admin/revenue/daily` — date-truncated revenue for charting.
- `GET /admin/subscriptions` — status breakdown + expiring-soon count.
- `GET /admin/signals/performance` — win rate, avg confidence, avg RR, by_strategy, by_symbol (from Redis `signals:recent`).
- `GET /admin/usdt/transfers` — recent USDT transfers (TRC20 + BEP20).

### 4.11 Performance Tuning (Phase 4)

**`app/utils/cache.py`:**
- `@cached(ttl, key_prefix)` — Redis-backed response caching decorator. Serializes return values to JSON, fail-open on Redis errors.
- `RateLimiter` — Redis INCR-based sliding window rate limiter (`check(key, max_calls, window_s)`).
- `invalidate_cache(prefix)` — SCAN-based cache invalidation.

**WS Hub frame coalescing:**
- `COALESCE_PREFIXES = ("book.", "trades.", "metrics.")` — high-frequency channels.
- On `QueueFull`, `_try_replace()` scans the client's queue for a stale frame on the same channel and replaces it with the latest — preventing stale data buildup while keeping the client current.

**Applied caching:**
- Volume profile endpoint: 5s TTL.
- Heatmap endpoint: 3s TTL.
- Confluence endpoint: 5s TTL.
- Admin overview: 10s TTL. Admin tiers/revenue/subscriptions: 15s TTL. Admin daily revenue: 60s TTL.

---

## 5. Frontend Specification

### 5.1 Stack
- React 18 + TypeScript + Vite
- State: Zustand
- Charts: `lightweight-charts` (TradingView) for price/candles
- Custom WebGL (regl or raw) for **heatmap** + **depth**
- Custom canvas 2D for **footprint** + **orderbook ladder**
- Styling: Tailwind CSS + dark trading theme, fully responsive
- Real-time: native WebSocket client with auto-reconnect

### 5.2 Key Components

| Component | Tech | Notes |
|-----------|------|-------|
| `PriceChart` | lightweight-charts | Candles + OB zones (rectangles) + liquidity lines + VWAP overlay |
| `Heatmap` | WebGL | Bookmap-style depth intensity over time; GPU-rendered for 60fps |
| `Footprint` | canvas 2D | Per-candle bid/ask volume, delta, imbalance highlight |
| `VolumeProfile` | canvas | POC/VAH/VAL histogram on chart right |
| `DepthChart` | canvas/svg | Cumulative bid/ask depth curve, live |
| `Ladder` | canvas/divs | Live L2 orderbook with wall highlighting |
| `SignalFeed` | React | Live signal cards with entry/SL/TP, confidence, factors |
| `Billing` | React | USDT QR + amount, card-to-card card picker + receipt upload |

### 5.3 Responsive Design
- Mobile: stacked layout, swipeable tabs (Chart / Orderbook / Signals).
- Tablet: 2-column.
- Desktop: multi-panel grid (chart + heatmap + ladder + signals).
- All panels collapsible; layout saved to localStorage.

---

## 6. Docker & Deployment

**`docker-compose.yml`** services:
- `postgres` (PostgreSQL 16)
- `timescale` (TimescaleDB — can be same PG instance with extension)
- `redis` (Redis 7)
- `xray` (Xray-core V2Ray proxy, config-mounted)
- `backend` (FastAPI, uvicorn, depends on above)
- `frontend` (nginx serving built Vite SPA)
- `worker` (background tasks: USDT scan, cleanup) — same image as backend, different entrypoint

**`.env.example`** documents all settings. Proxy mode `auto` makes it work both inside and outside Iran.

---

## 7. Implementation Phases

> **Status: All 4 phases complete.** 56 REST routes, 7 analytics modules, 6 signal strategies, 3 exchange connectors + 1 premium feed, Telegram alerts, admin dashboard, and performance tuning are all implemented and wired into `main.py` lifespan.

### Phase 1 — Foundation & Live Data ✅
1. ✅ Scaffold backend (FastAPI, config, proxy router, Docker).
2. ✅ Implement Binance connector (orderbook + trades + kline) via proxy.
3. ✅ MarketData engine + Redis pub/sub.
4. ✅ Scaffold frontend (Vite + Tailwind + routing + auth pages).
5. ✅ Live price chart + orderbook ladder wired to WS.

### Phase 2 — Analytics Core ✅
6. ✅ Order flow / footprint / CVD.
7. ✅ Order blocks (SMC) detection.
8. ✅ Liquidity zones + sweeps.
9. ✅ Volume profile.
10. ✅ Depth heatmap (WebGL).

### Phase 3 — Signals & Business ✅
11. ✅ Signal engine + strategies + confluence.
12. ✅ Signal feed UI + alerts.
13. ✅ Auth + subscription tiers + tier gating.
14. ✅ USDT payment (TRC20 + BEP20 wallet monitor) + card-to-card + admin panel.
15. ✅ Add Bybit + OKX connectors.

### Phase 4 — Polish & Scale ✅
16. ✅ Liquidation levels (leverage-bucket model + cascade detection).
17. ✅ Telegram alerts (bot subscriber on `signals.live`, Elite-tier user linking).
18. ✅ Performance tuning — `@cached` decorator, `RateLimiter`, WS frame coalescing.
19. ✅ Gold/forex premium feed integration (REST-polling connector, 3 providers).
20. ✅ Admin dashboard (overview, users, revenue, subscriptions, signal win-rate, USDT transfers).

---

## 8. Key Technical Notes

- **Real data only**: all orderbook/orderflow comes from exchange WebSockets — no simulated data.
- **Proxy resilience**: `ProxyRouter` auto-fallback ensures connectivity from Iran; direct path used elsewhere.
- **Performance**: Redis pub/sub fan-out, WebGL rendering, frame coalescing under backpressure, Redis response caching → sub-second latency target.
- **Monetization**: tier gating on WS channels + REST endpoints; free tier is deliberately delayed to drive upgrades.
- **Order blocks are real**: detected from live price action + order-flow confirmation, not static levels — this is the "price reversal prediction" feature requested.
- **Dual-network USDT**: payments accepted on both TRC20 (TronGrid) and BEP20 (BSC) networks per user requirement.
- **Premium feed**: gold/forex via REST polling (Polygon/Alpha Vantage/Twelve Data) — forex providers don't offer public WS, so polling is the correct approach.
- **Liquidation estimation**: uses a leverage-bucket model (5x/10x/25x/50x/100x) applied to swing highs/lows since exchanges don't expose per-price open interest publicly.
