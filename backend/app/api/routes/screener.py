"""Screener & Paper Trading REST routes.

Exposes the multi-coin density screener and the signal paper-trading
engine for polling. Live updates flow over the `screener.scan` and
`papertrade.updates` WS channels.
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from app.screener.engine import screener_engine
from app.screener.papertrade import papertrade_engine

router = APIRouter(tags=["screener"])


# ------------------------------------------------------------------ screener

@router.get("/screener/scan")
async def screener_scan(
    min_density_usd: float | None = Query(None, description="Filter: min density USD value"),
    min_correlation: float | None = Query(None, description="Filter: min BTC correlation (-1..1)"),
    side: str | None = Query(None, description="Filter: long | short | both"),
    limit: int = Query(80, ge=1, le=200, description="Max coins to return"),
) -> dict:
    """Get the latest multi-coin screener scan results.

    Returns all scanned coins with their densities, BTC correlation,
    passing volume, candles, and lifetime/corrosion metrics.
    """
    results = await screener_engine.get_results()
    coins = results.get("coins", [])

    # apply optional filters
    filtered: list[dict] = []
    for coin in coins:
        if min_density_usd is not None:
            s_long = coin.get("s_long", 0)
            s_short = coin.get("s_short", 0)
            if max(s_long, s_short) < min_density_usd:
                continue
        if min_correlation is not None:
            corr = coin.get("btc_correlation", 0)
            if corr < min_correlation:
                continue
        if side and side.lower() != "both":
            if side.lower() == "long" and coin.get("s_long", 0) <= 0:
                continue
            if side.lower() == "short" and coin.get("s_short", 0) <= 0:
                continue
        filtered.append(coin)

    filtered = filtered[:limit]
    return {
        "coins": filtered,
        "total_coins": results.get("total_coins", len(coins)),
        "returned": len(filtered),
        "scanned_at": results.get("scanned_at", 0.0),
    }


@router.get("/screener/{symbol}")
async def screener_symbol_detail(symbol: str) -> dict:
    """Get detailed screener data for a single symbol."""
    detail = await screener_engine.get_symbol_detail(symbol)
    if detail is None:
        return {"error": "symbol not found in screener", "symbol": symbol.upper()}
    return detail


# ------------------------------------------------------------------ papertrade

@router.get("/papertrade/results")
async def papertrade_results() -> dict:
    """Get full paper trading results — today's P&L, all-time stats,
    daily history (7 days), open trades, and unrealized P&L."""
    return await papertrade_engine.get_results()


@router.get("/papertrade/trades")
async def papertrade_recent_trades(
    limit: int = Query(50, ge=1, le=200, description="Number of recent closed trades"),
    symbol: str | None = Query(None, description="Filter by symbol"),
) -> dict:
    """Get recent closed paper trades."""
    trades = await papertrade_engine.get_recent_trades(limit=limit)
    if symbol:
        trades = [t for t in trades if t.get("symbol") == symbol.upper()]
    return {
        "trades": trades,
        "count": len(trades),
    }
