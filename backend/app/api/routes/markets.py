"""Markets REST routes — symbols, orderbook, metrics, trades, klines."""

from __future__ import annotations

import time

from fastapi import APIRouter, Query

from app.config import settings
from app.marketdata.engine import marketdata_engine
from app.utils.http import fetch_json_safe
from app.utils.redis import get_json, set_json

router = APIRouter(prefix="/markets", tags=["markets"])


@router.get("/symbols")
async def list_symbols() -> dict:
    """List available symbols and exchanges.

    Returns the screener's live symbol list (all scanned USDT pairs)
    so the frontend dropdown shows every coin, not just the 3 defaults.
    """
    from app.screener.engine import screener_engine

    screener_symbols = screener_engine.get_symbols()
    symbols = screener_symbols if screener_symbols else settings.default_symbols
    return {
        "symbols": symbols,
        "exchanges": ["binance"],
        "timeframes": ["1s", "5s", "15s", "1m", "5m", "15m", "1h"],
    }


@router.get("/orderbook/{symbol}")
async def get_orderbook(symbol: str, depth: int = Query(20, ge=1, le=200)) -> dict:
    """Get the current L2 orderbook snapshot for a symbol.

    Falls back from MarketDataEngine (3 default coins) to ScreenerEngine
    (400 coins, in-memory) to Redis cache.
    """
    from app.screener.engine import screener_engine

    sym = symbol.upper()
    # 1. Try MarketDataEngine (3 default coins with full depth)
    ob = marketdata_engine.get_orderbook(sym)
    if ob is not None:
        return ob.snapshot_dict(depth=depth)
    # 2. Try ScreenerEngine (400 coins, in-memory from WebSocket diffs)
    screener_ob = screener_engine.get_orderbook(sym)
    if screener_ob is not None:
        return screener_ob.snapshot_dict(depth=depth)
    # 3. Try Redis cache (published by screener for active symbols)
    cached = await get_json(f"book:{sym}")
    return cached or {"symbol": sym, "bids": [], "asks": [], "ts": 0}


@router.get("/metrics/{symbol}")
async def get_metrics(symbol: str) -> dict:
    """Get derived orderbook metrics (mid, spread, imbalance, walls).

    Falls back from Redis cache to MarketDataEngine to ScreenerEngine.
    """
    from app.screener.engine import screener_engine

    sym = symbol.upper()
    # 1. Try Redis cache (published by screener or marketdata engine)
    cached = await get_json(f"metrics:{sym}")
    if cached:
        return cached
    # 2. Try MarketDataEngine
    ob = marketdata_engine.get_orderbook(sym)
    if ob is not None:
        m = ob.metrics()
        if m is not None:
            return {
                "symbol": sym,
                "ts": ob.ts_ms,
                "mid": m.mid,
                "spread": m.spread,
                "best_bid": m.best_bid,
                "best_ask": m.best_ask,
                "bid_volume": m.bid_volume,
                "ask_volume": m.ask_volume,
                "imbalance": m.imbalance,
                "walls": m.walls,
            }
    # 3. Try ScreenerEngine (400 coins, in-memory)
    screener_metrics = screener_engine.get_metrics(sym)
    if screener_metrics is not None:
        return screener_metrics
    return {"symbol": sym, "error": "no data"}


@router.get("/trades/{symbol}/last")
async def get_last_trade(symbol: str) -> dict:
    """Get the latest trade for a symbol.

    Falls back from MarketDataEngine to ScreenerEngine.
    """
    from app.screener.engine import screener_engine

    sym = symbol.upper()
    # 1. Try MarketDataEngine
    t = marketdata_engine.latest_trade(sym)
    if t:
        return t
    # 2. Try ScreenerEngine
    screener_trade = screener_engine.get_latest_trade(sym)
    if screener_trade:
        return screener_trade
    return {"symbol": sym, "error": "no trades yet"}


@router.get("/klines/{symbol}/last")
async def get_last_kline(symbol: str, interval: str = "1m") -> dict:
    """Get the latest kline for a symbol.

    Falls back from MarketDataEngine to ScreenerEngine.
    """
    from app.screener.engine import screener_engine

    sym = symbol.upper()
    # 1. Try MarketDataEngine
    k = marketdata_engine.latest_kline(sym, interval)
    if k:
        return k
    # 2. Try ScreenerEngine
    screener_kline = screener_engine.get_latest_kline(sym)
    if screener_kline:
        return screener_kline
    return {"symbol": sym, "interval": interval, "error": "no klines yet"}


# Binance interval string -> seconds per candle (for cache TTL decisions)
_INTERVAL_SECONDS: dict[str, int] = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,
    "4h": 14400,
    "1d": 86400,
}


def _aggregate_candles(candles: list[dict], factor: int) -> list[dict]:
    """Aggregate 1-minute candles into N-minute candles."""
    if factor <= 1 or not candles:
        return candles
    result: list[dict] = []
    i = 0
    while i < len(candles):
        group = candles[i : i + factor]
        if not group:
            break
        result.append({
            "open_time": group[0]["open_time"],
            "open": group[0]["open"],
            "high": max(c["high"] for c in group),
            "low": min(c["low"] for c in group),
            "close": group[-1]["close"],
            "volume": sum(c.get("volume", 0) for c in group),
            "close_time": group[-1].get("close_time", 0),
            "closed": group[-1].get("closed", True),
        })
        i += factor
    return result


@router.get("/klines/{symbol}")
async def get_historical_klines(
    symbol: str,
    interval: str = Query("1m", description="Kline interval: 1m, 5m, 15m, 30m, 1h, 4h, 1d"),
    limit: int = Query(500, ge=1, le=1500, description="Number of candles (max 1500)"),
) -> dict:
    """Fetch historical OHLCV klines for a symbol.

    Tries Redis cache first, then Binance REST API, then falls back to
    the screener's in-memory 1m candles (aggregated for higher timeframes).
    Caches successful results in Redis with a TTL proportional to the interval.
    """
    sym = symbol.upper()
    cache_key = f"klines:{sym}:{interval}:{limit}"

    # 1. Try Redis cache — only return if it has non-empty candles
    cached = await get_json(cache_key)
    if cached and cached.get("candles"):
        return cached

    # 2. Fetch from Binance REST API via urllib (aiohttp times out on some networks)
    raw: list = []
    api_error: str = ""
    try:
        url = (
            f"{settings.binance_rest}/api/v3/klines"
            f"?symbol={sym}&interval={interval}&limit={limit}"
        )
        data, err = await fetch_json_safe(url, timeout=8.0)
        if err:
            api_error = err
        elif isinstance(data, list):
            raw = data
        else:
            api_error = f"binance error: {data}" if data else "empty response"
    except Exception as exc:
        api_error = str(exc)

    candles: list[dict] = []
    for k in raw:
        try:
            o = float(k[1])
            c = float(k[4])
            candles.append({
                "open_time": k[0],
                "open": o,
                "high": float(k[2]),
                "low": float(k[3]),
                "close": c,
                "volume": float(k[5]),
                "close_time": k[6],
                "closed": True,
            })
        except (IndexError, ValueError, TypeError):
            continue

    # 3. Fallback: use screener's in-memory 1m candles if REST failed.
    #    Aggregate into higher timeframes as needed.
    if not candles:
        try:
            from app.screener.engine import screener_engine
            mem_candles = screener_engine._candles.get(sym, [])
            if mem_candles:
                for c in mem_candles:
                    candles.append({
                        "open_time": c.get("open_time", 0),
                        "open": c.get("open", 0),
                        "high": c.get("high", 0),
                        "low": c.get("low", 0),
                        "close": c.get("close", 0),
                        "volume": c.get("volume", 0),
                        "closed": True,
                    })
                # Aggregate 1m → requested interval
                agg_map = {"5m": 5, "15m": 15, "30m": 30}
                factor = agg_map.get(interval, 1)
                if factor > 1:
                    candles = _aggregate_candles(candles, factor)
                # Trim to requested limit
                candles = candles[-limit:] if len(candles) > limit else candles
                api_error = ""  # recovered via fallback
        except Exception:
            pass

    result = {
        "symbol": sym,
        "interval": interval,
        "candles": candles,
        "count": len(candles),
        "fetched_at": int(time.time()),
    }
    if api_error:
        result["error"] = api_error

    # Only cache successful results with actual candles
    if candles:
        ttl = _INTERVAL_SECONDS.get(interval, 60)
        await set_json(cache_key, result, ttl=ttl)

    return result


@router.get("/status")
async def market_status() -> dict:
    """Health/status of the market data engine and screener."""
    from app.screener.engine import screener_engine

    return {
        "symbols_tracked": list(marketdata_engine.orderbooks.keys()),
        "screener_symbols": screener_engine.get_symbols(),
        "screener_coin_count": len(screener_engine.get_symbols()),
        "connectors": [c.name for c in marketdata_engine.connectors],
    }


@router.get("/ws-stats")
async def ws_stats() -> dict:
    """WebSocket hub performance statistics (frame drops, coalescing, clients)."""
    from app.api.ws.hub import ws_hub

    return ws_hub.get_stats()
