# ScalpSignal — Setup & Deployment Guide

> Complete guide for running ScalpSignal locally (development) and on a raw Linux server (production).
> Read this once — it covers everything from prerequisites to first signal.

---

## Table of Contents

1. [Minimum Server Resources](#1-minimum-server-resources)
2. [Prerequisites](#2-prerequisites)
3. [Local Development (Windows / macOS / Linux)](#3-local-development)
4. [Production Deployment (Raw Linux Server)](#4-production-deployment)
5. [Environment Variables Reference](#5-environment-variables-reference)
6. [V2Ray / Proxy Setup (for Iran)](#6-v2ray--proxy-setup-for-iran)
7. [Verifying It Works](#7-verifying-it-works)
8. [Common Commands Cheat Sheet](#8-common-commands-cheat-sheet)
9. [Troubleshooting](#9-troubleshooting)

---

## 1. Minimum Server Resources

### Development (local machine)

| Resource | Minimum | Recommended |
|----------|---------|-------------|
| CPU | 2 cores | 4 cores |
| RAM | 4 GB | 8 GB |
| Disk | 10 GB free | 20 GB free |
| Network | Broadband (exchange WS feeds) | — |

### Production (Linux VPS)

| Resource | Minimum | Recommended | Notes |
|----------|---------|-------------|-------|
| CPU | 2 vCPU | 4 vCPU | Analytics + signal engine are CPU-bound |
| RAM | 4 GB | 8 GB | PostgreSQL + Redis + FastAPI + Nginx |
| Disk | 20 GB SSD | 40 GB SSD | Postgres grows with signal history + receipts |
| OS | Ubuntu 22.04 / Debian 12 | Ubuntu 24.04 LTS | Any modern Linux works |
| Bandwidth | 100 Mbps | 1 Gbps | Exchange WS feeds are continuous |
| Ports | 80, 443 | 80, 443 | Add 22 for SSH |

> **Why these numbers?** The backend maintains live WebSocket connections to exchanges, runs 7 analytics modules in-memory, and fans out via Redis pub/sub. PostgreSQL and Redis each need ~512 MB. The FastAPI process with all connectors active uses ~500 MB–1 GB depending on symbol count.

---

## 2. Prerequisites

### For local development (Option A — Docker)

| Tool | Version | Install |
|------|---------|---------|
| Docker | 24+ | [docker.com](https://docs.docker.com/get-docker/) |
| Docker Compose | v2+ (bundled with Docker Desktop) | included |

### For local development (Option B — native, no Docker)

| Tool | Version | Install |
|------|---------|---------|
| Python | 3.12+ | [python.org](https://www.python.org/downloads/) |
| Node.js | 20+ | [nodejs.org](https://nodejs.org/) |
| PostgreSQL | 16+ | [postgresql.org](https://www.postgresql.org/download/) |
| Redis | 7+ | [redis.io](https://redis.io/docs/getting-started/) |

### For production server

| Tool | Version | Install |
|------|---------|---------|
| Docker | 24+ | `curl -fsSL https://get.docker.com \| sh` |
| Docker Compose | v2+ | bundled with Docker |
| Git | any | `apt install git` |

---

## 3. Local Development

### Option A — Docker Compose (recommended, easiest)

This runs PostgreSQL, Redis, backend, and frontend all in containers.

```bash
# 1. Clone / navigate to project
cd e:/python/traders

# 2. Create your .env from the template
cp .env.example .env

# 3. Edit .env — at minimum set these:
#    JWT_SECRET=<any long random string>
#    (leave USDT wallets, Telegram, premium feed empty for now — they're optional)

# 4. Build and start all services
docker compose up -d --build

# 5. Check logs (see everything starting up)
docker compose logs -f backend
```

**Access points:**
| Service | URL |
|---------|-----|
| Frontend (React app) | http://localhost:5173 |
| Backend API | http://localhost:8000 |
| Swagger docs | http://localhost:8000/docs |
| Health check | http://localhost:8000/health |

**To stop:**
```bash
docker compose down
```

**To stop and wipe data (fresh start):**
```bash
docker compose down -v
```

---

### Option B — Native (no Docker, for active development)

This gives you hot-reload on both backend and frontend. You still need PostgreSQL and Redis running.

#### Step 1: Start PostgreSQL and Redis

You can run just the databases via Docker (easiest):

```bash
# From project root — starts only postgres + redis
docker compose up -d postgres redis
```

Or install them natively and start:
```bash
# PostgreSQL (adjust for your OS)
pg_ctl -D /usr/local/var/postgres start

# Redis
redis-server --daemonize yes
```

#### Step 2: Configure .env for local DB

```bash
cp .env.example .env
```

Edit `.env` and change the database URLs to point to localhost (not Docker hostnames):

```env
DATABASE_URL=postgresql+asyncpg://scalp:scalp@localhost:5432/scalpsignal
REDIS_URL=redis://localhost:6379/0
```

Create the database and user:
```bash
# Connect to postgres as superuser
psql -U postgres
```
```sql
CREATE USER scalp WITH PASSWORD 'scalp';
CREATE DATABASE scalpsignal OWNER scalp;
\q
```

#### Step 3: Start the backend

```bash
cd backend

# Create a virtual environment (recommended)
python -m venv .venv

# Activate it
# Windows (cmd):
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

# Install dependencies
pip install -e .

# Start the dev server with hot reload
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

The backend will:
1. Create database tables automatically (dev mode)
2. Start the proxy router
3. Connect to Binance WebSocket (via proxy if configured)
4. Start the WS hub, analytics engine, signal engine
5. Skip USDT scanner / Telegram / premium feed if not configured (logs will say "skipped")

#### Step 4: Start the frontend

Open a **new terminal**:

```bash
cd frontend

# Install dependencies
npm install

# Start the Vite dev server with hot reload
npm run dev
```

The Vite dev server proxies `/api` and `/ws` to `http://localhost:8000` automatically (configured in `vite.config.ts`).

**Access:** http://localhost:5173

---

## 4. Production Deployment

### Step 1: Provision a server

Get a Linux VPS (Ubuntu 22.04+ or Debian 12+) from your provider (Hetzner, DigitalOcean, Vultr, etc.).

### Step 2: Install Docker

```bash
# SSH into your server
ssh root@YOUR_SERVER_IP

# Update system
apt update && apt upgrade -y

# Install Docker
curl -fsSL https://get.docker.com | sh

# Verify
docker --version
docker compose version
```

### Step 3: Install Git and clone the project

```bash
apt install -y git

# Clone your repository (replace with your actual repo URL)
cd /opt
git clone https://github.com/YOUR_USERNAME/traders.git scalpsignal
cd scalpsignal
```

### Step 4: Configure environment

```bash
cp .env.example .env
nano .env
```

**Critical settings for production:**

```env
# Switch to production mode
ENVIRONMENT=prod
DEBUG=false

# SECURITY — generate a strong random secret
# Run: python -c "import secrets; print(secrets.token_urlsafe(48))"
JWT_SECRET=<paste the generated string here>

# CORS — set to your actual domain
CORS_ORIGINS=["https://yourdomain.com"]

# Database (keep Docker hostnames — these are used inside containers)
DATABASE_URL=postgresql+asyncpg://scalp:scalp@postgres:5432/scalpsignal
REDIS_URL=redis://redis:6379/0

# Proxy — set based on your server location
# If server is OUTSIDE Iran: PROXY_MODE=direct
# If server is INSIDE Iran: PROXY_MODE=auto (and configure V2Ray, see §6)
PROXY_MODE=direct

# Exchanges — enable all three for production
ENABLED_EXCHANGES=["binance","bybit","okx"]
DEFAULT_SYMBOLS=["BTCUSDT","ETHUSDT","SOLUSDT"]

# USDT wallets (fill in your deposit wallet addresses)
USDT_TRC20_WALLET=<your TRON deposit address>
USDT_BEP20_WALLET=<your BSC deposit address>

# Telegram (optional — for alerts)
TELEGRAM_BOT_TOKEN=<from @BotFather>
TELEGRAM_ADMIN_CHAT_ID=<your Telegram user ID>

# Premium feed (optional — for gold/forex)
PREMIUM_FEED_PROVIDER=polygon
PREMIUM_FEED_API_KEY=<your API key>
```

### Step 5: Build and start

```bash
# Build and start all services in detached mode
docker compose up -d --build

# Watch the backend logs to confirm startup
docker compose logs -f backend
```

You should see log lines like:
```
app.starting environment=prod
app.db.tables_created
app.ready symbols=['BTCUSDT','ETHUSDT','SOLUSDT']
```

### Step 6: Set up a reverse proxy with SSL (Nginx + Certbot)

The frontend container already runs Nginx on port 5173 (mapped to port 80 inside the container). For production with HTTPS, add a reverse proxy:

```bash
# Install Nginx and Certbot on the host
apt install -y nginx certbot python3-certbot-nginx

# Create Nginx config
nano /etc/nginx/sites-available/scalpsignal
```

Paste this (replace `yourdomain.com`):

```nginx
server {
    listen 80;
    server_name yourdomain.com;

    # Frontend (React SPA)
    location / {
        proxy_pass http://127.0.0.1:5173;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }

    # REST API
    location /api/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }

    # WebSocket
    location /ws {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_read_timeout 86400;
    }
}
```

```bash
# Enable the site
ln -s /etc/nginx/sites-available/scalpsignal /etc/nginx/sites-enabled/
rm /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

# Get SSL certificate
certbot --nginx -d yourdomain.com
```

### Step 7: Create your first admin user

```bash
# Register a user via the API
curl -X POST http://localhost:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@example.com","password":"YourStrongPassword123","username":"admin"}'

# Then promote to admin in the database
docker compose exec postgres psql -U scalp -d scalpsignal \
  -c "UPDATE users SET is_admin = true WHERE email = 'admin@example.com';"
```

### Step 8: Firewall (optional but recommended)

```bash
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw enable
```

---

## 5. Environment Variables Reference

All settings live in `.env` (see [`.env.example`](../.env.example) for the full template).

### Must-set for any deployment

| Variable | Description | Example |
|----------|-------------|---------|
| `JWT_SECRET` | Secret for signing JWT tokens | random 48+ char string |
| `DATABASE_URL` | PostgreSQL connection string | `postgresql+asyncpg://scalp:scalp@postgres:5432/scalpsignal` |
| `REDIS_URL` | Redis connection string | `redis://redis:6379/0` |
| `PROXY_MODE` | Proxy mode | `direct` (outside Iran) / `auto` (inside Iran) |

### Optional (enable features)

| Variable | Description | When to set |
|----------|-------------|-------------|
| `ENABLED_EXCHANGES` | Which exchange connectors to start | `["binance","bybit","okx"]` |
| `DEFAULT_SYMBOLS` | Crypto symbols to stream | `["BTCUSDT","ETHUSDT","SOLUSDT"]` |
| `USDT_TRC20_WALLET` | Your TRON deposit address | When accepting USDT payments |
| `USDT_BEP20_WALLET` | Your BSC deposit address | When accepting USDT payments |
| `TELEGRAM_BOT_TOKEN` | Bot token from @BotFather | When enabling Telegram alerts |
| `TELEGRAM_ADMIN_CHAT_ID` | Your Telegram user ID | For admin notifications |
| `PREMIUM_FEED_PROVIDER` | `polygon` / `alphavantage` / `twelvedata` | For gold/forex feed |
| `PREMIUM_FEED_API_KEY` | API key for the provider | Required if provider is set |
| `V2RAY_ENABLED` | `true` to use Xray proxy | When server is in Iran |

---

## 6. V2Ray / Proxy Setup (for Iran)

If your server is inside Iran (where exchange access is blocked), you need a proxy.

### Option 1: Use an external V2Ray/Xray server

1. Edit `deploy/xray/config.json` with your VMess/VLESS/Trojan server details:

```json
{
  "inbounds": [{
    "port": 10808,
    "listen": "0.0.0.0",
    "protocol": "socks",
    "settings": {
      "udp": true
    }
  }],
  "outbounds": [{
    "protocol": "vless",
    "settings": {
      "vnext": [{
        "address": "your-v2ray-server.com",
        "port": 443,
        "users": [{
          "id": "your-uuid-here",
          "encryption": "none"
        }]
      }]
    },
    "streamSettings": {
      "network": "ws",
      "security": "tls",
      "wsSettings": {
        "path": "/your-path"
      }
    }
  }]
}
```

2. Enable V2Ray in `.env`:
```env
V2RAY_ENABLED=true
PROXY_MODE=auto
```

3. Start with the V2Ray profile:
```bash
docker compose --profile v2ray up -d --build
```

### Option 2: Use a SOCKS5 proxy

If you already have a SOCKS5 proxy running:
```env
SOCKS5_URL=socks5://user:pass@proxy-host:1080
PROXY_MODE=socks5
```

### Option 3: Server outside Iran (no proxy needed)

```env
PROXY_MODE=direct
V2RAY_ENABLED=false
```

---

## 7. Verifying It Works

After starting everything, run these checks:

### Health check
```bash
curl http://localhost:8000/health
# Expected: {"status":"ok","service":"ScalpSignal","version":"0.1.0"}
```

### Market data is flowing
```bash
# List available symbols
curl http://localhost:8000/api/v1/markets/symbols

# Get orderbook for BTCUSDT
curl http://localhost:8000/api/v1/markets/orderbook/BTCUSDT

# Get latest metrics
curl http://localhost:8000/api/v1/markets/metrics/BTCUSDT
```

### WebSocket hub stats
```bash
curl http://localhost:8000/api/v1/markets/ws-stats
# Shows connected clients, frames sent/dropped/coalesced
```

### Analytics are computing
```bash
# Order blocks
curl http://localhost:8000/api/v1/analytics/orderblocks/BTCUSDT

# Volume profile
curl http://localhost:8000/api/v1/analytics/volumeprofile/BTCUSDT

# Liquidation levels
curl http://localhost:8000/api/v1/analytics/liquidations/BTCUSDT
```

### Register a user and get a token
```bash
curl -X POST http://localhost:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"test@test.com","password":"Test123456","username":"testuser"}'

curl -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"test@test.com","password":"Test123456"}'
# Returns access_token + refresh_token
```

### Swagger UI
Open http://localhost:8000/docs in your browser — interactive API documentation for all 56 routes.

### Frontend
Open http://localhost:5173 — you should see the dashboard with a live price chart and orderbook ladder.

---

## 8. Common Commands Cheat Sheet

### Docker Compose (production / full-stack local)

```bash
# Start everything
docker compose up -d --build

# Start with V2Ray proxy
docker compose --profile v2ray up -d --build

# View logs (all services)
docker compose logs -f

# View backend logs only
docker compose logs -f backend

# Stop everything
docker compose down

# Stop and delete data (fresh start)
docker compose down -v

# Rebuild just the backend after code changes
docker compose up -d --build backend

# Restart a single service
docker compose restart backend

# Execute command inside backend container
docker compose exec backend python -c "print('hello')"

# Access PostgreSQL CLI
docker compose exec postgres psql -U scalp -d scalpsignal

# Access Redis CLI
docker compose exec redis redis-cli
```

### Native dev (backend)

```bash
cd backend
source .venv/bin/activate        # Linux/macOS
.venv\Scripts\activate            # Windows

uvicorn app.main:app --reload --port 8000
```

### Native dev (frontend)

```bash
cd frontend
npm install
npm run dev
```

### Build frontend for production

```bash
cd frontend
npm run build
# Output is in frontend/dist/ — served by nginx in the container
```

---

## 9. Troubleshooting

### Backend won't start: "connection refused" to PostgreSQL/Redis

**Docker:** Make sure the services are healthy:
```bash
docker compose ps
# postgres and redis should show "healthy"
```

**Native:** Make sure PostgreSQL and Redis are running and accessible at the URLs in `.env`.

### Backend: "access denied" or auth errors to exchanges

You're likely in Iran and need a proxy. Set `PROXY_MODE=auto` and configure V2Ray (see §6).

### Backend starts but no market data

Check the logs:
```bash
docker compose logs backend | grep -i "connector\|error\|proxy"
```

Common causes:
- `ENABLED_EXCHANGES` is empty or has a typo
- `DEFAULT_SYMBOLS` has invalid symbol names
- Proxy is misconfigured (exchange WS can't connect)

### Frontend shows blank page

Check the browser console (F12). Common causes:
- Backend not running (Vite proxy can't reach `localhost:8000`)
- CORS mismatch — ensure `CORS_ORIGINS` in `.env` includes `http://localhost:5173`

### WebSocket disconnects frequently

- Check `WS_MAX_QUEUE` (default 256) — increase if you have many subscriptions
- Check server RAM — if OOM, the container gets killed
- Check `docker compose logs backend | grep -i "drop\|coalesce"` for backpressure stats

### Database tables not created

In `dev` mode, tables are auto-created on startup. In `prod` mode, you need to create them manually:

```bash
# Connect to postgres
docker compose exec postgres psql -U scalp -d scalpsignal

# Or run init_db via Python
docker compose exec backend python -c "
import asyncio
from app.models.database import init_db
asyncio.run(init_db())
print('Tables created')
"
```

### Port already in use

```bash
# Find what's using port 8000
# Linux:
lsof -i :8000
# Windows:
netstat -ano | findstr :8000

# Kill the process or change the port in .env (PORT=8001)
```

### Reset everything (nuclear option)

```bash
# Stop all containers and delete volumes
docker compose down -v

# Delete images
docker system prune -a

# Start fresh
docker compose up -d --build
```

---

## Quick Reference: What Runs Where

| Component | Port | Container | Notes |
|-----------|------|-----------|-------|
| Frontend (React) | 5173 | `frontend` | Nginx serving Vite build |
| Backend (FastAPI) | 8000 | `backend` | Uvicorn, 56 REST routes + WS |
| PostgreSQL | 5432 | `postgres` | Users, payments, subscriptions, signals |
| Redis | 6379 | `redis` | Pub/sub, cache, rate limiting, live state |
| Xray (V2Ray) | 10808 | `xray` | Only with `--profile v2ray` |

### Startup order (handled by Docker Compose)

```
postgres + redis (health check)
    ↓
backend (waits for healthy postgres + redis)
    ↓
frontend (waits for backend)
```

### Backend lifespan startup sequence

1. Database tables (dev mode only)
2. Proxy router (may start V2Ray)
3. Market data engine + exchange connectors
4. WebSocket hub (Redis pub/sub)
5. Analytics engine (7 modules)
6. Signal engine (6 strategies)
7. USDT scanner (if wallets configured)
8. Telegram alerter (if bot token set)
9. Premium feed (if provider configured)
