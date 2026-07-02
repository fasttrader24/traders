"""Analytics REST routes — order blocks, liquidity, footprint, CVD, volume profile, heatmap, indicators.

These endpoints expose the in-memory state of the analytics modules for
initial page loads / polling. Live updates flow over WebSocket channels
(footprint.*, cvd.*, absorption.*, orderblocks.*, liquidity.*, sweep.*,
volumeprofile.*, heatmap.*, indicators.*).
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from app.analytics.engine import analytics_engine
from app.utils.cache import cached

router = APIRouter(prefix="/analytics", tags=["analytics"])


def _sym(symbol: str) -> str:
    return symbol.upper()


# ---------------------------------------------------------------- order blocks
@router.get("/orderblocks/{symbol}")
async def get_order_blocks(
    symbol: str,
    unmitigated: bool = Query(False, description="Only return unmitigated order blocks"),
) -> dict:
    """List detected order blocks (SMC) for a symbol."""
    obs = analytics_engine.orderblocks.get_order_blocks(_sym(symbol), unmitigated_only=unmitigated)
    return {
        "symbol": _sym(symbol),
        "order_blocks": [ob.to_dict() for ob in obs],
        "count": len(obs),
    }


# ------------------------------------------------------------------ liquidity
@router.get("/liquidity/{symbol}")
async def get_liquidity(
    symbol: str,
    unswept: bool = Query(False, description="Only return unswept liquidity zones"),
) -> dict:
    """List liquidity zones (BSL/SSL) for a symbol."""
    zones = analytics_engine.liquidity.get_zones(_sym(symbol), unswept_only=unswept)
    return {
        "symbol": _sym(symbol),
        "zones": [z.to_dict() for z in zones],
        "count": len(zones),
    }


# ------------------------------------------------------------------- orderflow
@router.get("/footprint/{symbol}")
async def get_footprint(symbol: str) -> dict:
    """Get the current (live) footprint candle for a symbol."""
    candle = analytics_engine.orderflow.get_current_candle(_sym(symbol))
    if candle is None:
        return {"symbol": _sym(symbol), "error": "no footprint data yet"}
    return candle.to_dict()


@router.get("/footprint/{symbol}/history")
async def get_footprint_history(
    symbol: str,
    n: int = Query(20, ge=1, le=100, description="Number of closed candles"),
) -> dict:
    """Get recent closed footprint candles for a symbol."""
    history = analytics_engine.orderflow.get_history(_sym(symbol), n=n)
    return {
        "symbol": _sym(symbol),
        "candles": [c.to_dict() for c in history],
        "count": len(history),
    }


@router.get("/cvd/{symbol}")
async def get_cvd(symbol: str) -> dict:
    """Get cumulative volume delta for a symbol."""
    cvd = analytics_engine.orderflow.get_cvd(_sym(symbol))
    candle = analytics_engine.orderflow.get_current_candle(_sym(symbol))
    return {
        "symbol": _sym(symbol),
        "cvd": cvd,
        "candle_delta": candle.delta if candle else 0.0,
    }


# ------------------------------------------------------------- volume profile
@router.get("/volumeprofile/{symbol}")
@cached(ttl=5, key_prefix="vp")
async def get_volume_profile(symbol: str) -> dict:
    """Get the volume profile (POC/VAH/VAL) for a symbol."""
    profile = analytics_engine.volumeprofile.get_profile(_sym(symbol))
    if profile is None:
        return {"symbol": _sym(symbol), "error": "no volume profile yet"}
    return profile.to_dict()


# -------------------------------------------------------------------- heatmap
@router.get("/heatmap/{symbol}")
@cached(ttl=3, key_prefix="hm")
async def get_heatmap(
    symbol: str,
    n: int = Query(100, ge=1, le=600, description="Number of depth samples"),
) -> dict:
    """Get recent depth heatmap samples for a symbol."""
    samples = analytics_engine.heatmap.get_samples(_sym(symbol), n=n)
    return {
        "symbol": _sym(symbol),
        "samples": [
            {"ts": s.ts, "bids": s.bids, "asks": s.asks}
            for s in samples
        ],
        "count": len(samples),
    }


# ------------------------------------------------------------------ indicators
@router.get("/indicators/{symbol}")
async def get_indicators(symbol: str) -> dict:
    """Get technical indicators (EMA, RSI, VWAP, ATR) for a symbol."""
    state = analytics_engine.indicators.get_state(_sym(symbol))
    if state is None:
        return {"symbol": _sym(symbol), "error": "no indicator data yet"}
    return state.to_dict()


# ----------------------------------------------------------------- liquidations
@router.get("/liquidations/{symbol}")
async def get_liquidations(symbol: str) -> dict:
    """Get estimated liquidation zones (long/short clusters) for a symbol."""
    zones = analytics_engine.liquidations.get_zones(_sym(symbol))
    return {
        "symbol": _sym(symbol),
        "zones": [z.to_dict() for z in zones],
        "count": len(zones),
    }


@router.get("/liquidations/{symbol}/levels")
async def get_liquidation_levels(symbol: str) -> dict:
    """Get raw estimated liquidation levels for a symbol."""
    levels = analytics_engine.liquidations.get_levels(_sym(symbol))
    return {
        "symbol": _sym(symbol),
        "levels": [lv.to_dict() for lv in levels],
        "count": len(levels),
    }


# ----------------------------------------------------------- confluence summary
@router.get("/confluence/{symbol}")
@cached(ttl=5, key_prefix="conf")
async def get_confluence(symbol: str) -> dict:
    """Aggregate confluence snapshot for a symbol.

    Combines the most actionable signals from each module into a single
    payload — useful for the signal engine and for quick dashboard polls.
    """
    s = _sym(symbol)
    obs = analytics_engine.orderblocks.get_order_blocks(s, unmitigated_only=True)
    zones = analytics_engine.liquidity.get_zones(s, unswept_only=True)
    cvd = analytics_engine.orderflow.get_cvd(s)
    candle = analytics_engine.orderflow.get_current_candle(s)
    profile = analytics_engine.volumeprofile.get_profile(s)
    indicators = analytics_engine.indicators.get_state(s)

    return {
        "symbol": s,
        "order_blocks": [ob.to_dict() for ob in obs],
        "liquidity_zones": [z.to_dict() for z in zones],
        "cvd": cvd,
        "candle_delta": candle.delta if candle else 0.0,
        "poc": profile.poc if profile else None,
        "vah": profile.vah if profile else None,
        "val": profile.val if profile else None,
        "indicators": indicators.to_dict() if indicators else None,
    }
