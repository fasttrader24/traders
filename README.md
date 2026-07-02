# ScalpSignal — Professional Scalping Signal Platform

A real-time, multi-exchange crypto scalping signal platform with order-flow, order blocks,
liquidity heatmaps, footprint charts, and a subscription business model (USDT + card-to-card).

Built for traders in Iran and globally — with configurable proxy support (SOCKS5 + V2Ray/Xray)
so it works where direct exchange access is blocked.

---

## Quick Start

> **Full setup guide:** See [`docs/SETUP-GUIDE.md`](docs/SETUP-GUIDE.md) for complete instructions
> including local development, production server deployment, V2Ray proxy setup, and troubleshooting.

### Option A — Docker Compose (recommended)

```bash
# 1. Configure environment
cp .env.example .env
# Edit .env — set JWT_SECRET, USDT wallets, proxy settings

# 2. (Optional) Configure V2Ray if you need a proxy
#    Edit deploy/xray/config.json with your VMess/VLESS/Trojan server details
#    Set V2RAY_ENABLED=true in .env

# 3. Start everything
docker compose up -d --build

# 4. (With V2Ray) start the xray service too
docker compose --profile v2ray up -d
```

- Frontend: http://localhost:5173
- Backend API: http://localhost:8000
- API docs (Swagger): http://localhost:8000/docs
- Health: http://localhost:8000/health

### Option B — Local dev (no Docker)

**Backend:**
```bash
cd backend
python -m venv .venv && source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e .
# start Redis + Postgres locally (or via docker compose up -d postgres redis)
uvicorn app.main:app --reload --port 8000
```

**Frontend:**
```bash
cd frontend
npm install
npm run dev
```

---

## Architecture

See the detailed plans in [`plans/`](plans/):

| Document | Contents |
|----------|----------|
| [`architecture.md`](plans/architecture.md) | Overall system design, directory structure, phases |
| [`payment-engine.md`](plans/payment-engine.md) | USDT (TRC20+BEP20) wallet monitoring, card-to-card, subscription lifecycle |
| [`analytics-signal-engine.md`](plans/analytics-signal-engine.md) | Order blocks, footprint, CVD, liquidity, heatmap, confluence signal algorithms |

### Stack
- **Backend:** Python 3.12 · FastAPI · asyncio · websockets · Redis pub/sub · PostgreSQL
- **Frontend:** React 18 · Vite · TypeScript · Tailwind CSS · TradingView Lightweight Charts
- **Proxy:** SOCKS5 + V2Ray/Xray with auto-fallback (works from Iran)
- **Payments:** USDT TRC20 + BEP20 (auto-confirm) + card-to-card (admin-managed bank cards)

---

## Key Features

### Real-time market data
- Live L2 orderbook from Binance, Bybit, OKX WebSockets
- Snapshot + diff reconciliation with sequence validation
- Derived metrics: mid, spread, imbalance, weighted mid, **wall detection**
- Gold/forex premium feed via REST polling (Polygon/Alpha Vantage/Twelve Data)

### Analytics (7 modules)
- **Order Flow / Footprint / CVD** — per-candle bid/ask volume, delta, absorption
- **Order Blocks (SMC)** — displacement-based detection + mitigation tracking + order-flow confirmation
- **Liquidity zones & sweeps** — equal highs/lows, BSL/SSL, sweep+reclaim reversal triggers
- **Volume Profile** — POC/VAH/VAL
- **Depth Heatmap** — Bookmap-style, WebGL-rendered
- **Liquidation levels** — leverage-bucket model (5x/10x/25x/50x/100x) + cascade detection
- **Indicators** — RSI, EMA, VWAP, ATR

### Signal engine
- 6 strategies with weighted confluence scoring
- Entry zone + ATR-sized SL + TP1/TP2/TP3 at liquidity levels
- Deduplication (one signal per symbol+side per 5 min)
- Win-rate tracking for social proof

### Telegram alerts
- Signal-triggered alerts to Elite-tier users
- Symbol filtering per user
- Admin broadcast capability

### Admin dashboard
- User overview + tier distribution
- Revenue analytics (by method, plan, network, daily)
- Signal win-rate analytics
- USDT transfer monitoring

### Performance
- Redis-backed response caching (`@cached` decorator)
- WS frame coalescing under backpressure
- Rate limiting on payment endpoints

### Subscription tiers
| Tier | Price | Highlights |
|------|-------|-----------|
| Free | 0 | Delayed signals (60s), 1 symbol, basic chart |
| Pro | 15 USDT/mo | Real-time signals, 5 symbols, heatmap, footprint, OB, liquidity |
| Elite | 39 USDT/mo | Everything + liquidations, Telegram alerts, premium feed, API, unlimited symbols |

### Payments
- **USDT TRC20** — TronGrid wallet monitoring, auto-confirm via unique amount suffix
- **USDT BEP20** — BSC RPC `eth_getLogs` monitoring
- **Card-to-card** — admin-managed bank card pool (bank name, card number, holder name) with load balancing + receipt upload

---

## Proxy Configuration

The `ProxyRouter` supports 4 modes (set `PROXY_MODE` in `.env`):

| Mode | Behavior |
|------|----------|
| `auto` | Tries direct → SOCKS5 → V2Ray, auto-fallback on failure (default) |
| `direct` | No proxy |
| `socks5` | Route through `SOCKS5_URL` |
| `v2ray` | Route through local Xray SOCKS5 inbound (`V2RAY_INBOUND`) |

All outbound connections (exchange WebSockets, REST, payment scanners) go through the router.

---

## Project Structure

```
traders/
├── docker-compose.yml          # postgres, redis, xray, backend, frontend
├── .env.example
├── docs/SETUP-GUIDE.md         # full setup & deployment guide
├── deploy/xray/config.json     # V2Ray/Xray config template
├── plans/                      # architecture docs (3 files)
├── backend/
│   ├── app/
│   │   ├── config.py           # settings + proxy config
│   │   ├── proxy/              # SOCKS5, V2Ray, ProxyRouter
│   │   ├── connectors/         # Binance, Bybit, OKX, premium feed
│   │   ├── marketdata/         # engine + L2 orderbook
│   │   ├── analytics/          # 7 modules: orderflow, OB, liquidity, VP, heatmap, liquidations, indicators
│   │   ├── signals/            # confluence engine + 6 strategies
│   │   ├── alerts/             # Telegram alerter
│   │   ├── api/                # 56 REST routes + WS hub
│   │   ├── billing/            # USDT (TRC20+BEP20) + card-to-card + subscriptions
│   │   ├── models/             # SQLAlchemy ORM (user, billing, database)
│   │   ├── utils/              # redis, cache, logging
│   │   └── main.py             # FastAPI app + lifespan
│   └── pyproject.toml
└── frontend/
    ├── src/
    │   ├── api/                # REST + WS clients
    │   ├── store/              # Zustand market state
    │   ├── components/         # charts, orderbook, signals, layout
    │   └── pages/              # Dashboard
    └── package.json
```

---

## Development Status

**All 4 phases complete.** 56 REST routes, 7 analytics modules, 6 signal strategies, 3 exchange connectors + premium feed.

### Phase 1 — Foundation & Live Data ✅
- ✅ Proxy layer (SOCKS5 + V2Ray + auto-fallback)
- ✅ Binance connector (orderbook + trades + klines)
- ✅ MarketData engine + Redis pub/sub + L2 orderbook
- ✅ REST API + WebSocket hub with tier gating
- ✅ Frontend: price chart, orderbook ladder, trade tape, signal feed, responsive layout
- ✅ Docker Compose

### Phase 2 — Analytics Core ✅
- ✅ Order flow / footprint / CVD / absorption
- ✅ Order blocks (SMC) detection + mitigation tracking
- ✅ Liquidity zones & sweeps
- ✅ Volume profile (POC/VAH/VAL)
- ✅ Depth heatmap (Bookmap-style)
- ✅ Indicators (RSI, EMA, VWAP, ATR)

### Phase 3 — Signals & Business ✅
- ✅ Signal engine + 6 strategies + confluence scoring
- ✅ Signal feed UI
- ✅ Auth + JWT + subscription tiers + tier gating
- ✅ USDT payments (TRC20 + BEP20 wallet monitoring)
- ✅ Card-to-card payments + admin verification
- ✅ Bybit + OKX connectors

### Phase 4 — Polish & Scale ✅
- ✅ Liquidation levels (leverage-bucket model + cascade detection)
- ✅ Telegram alerts (signal-triggered, Elite tier)
- ✅ Performance tuning (Redis caching, rate limiting, WS frame coalescing)
- ✅ Gold/forex premium feed (REST polling, 3 providers)
- ✅ Admin dashboard (users, revenue, signal win-rate, subscriptions, USDT transfers)
