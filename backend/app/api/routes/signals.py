"""Signals REST routes — live + history signals.

Exposes the signal engine's output for polling. Live updates flow over the
`signals` (free, delayed) and `signals.live` (Pro+, real-time) WS channels.
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from app.signals.engine import signal_engine

router = APIRouter(prefix="/signals", tags=["signals"])


@router.get("/active")
async def get_active_signals(
    symbol: str | None = Query(None, description="Filter by symbol"),
) -> dict:
    """Get currently active (non-expired) signals."""
    signals = signal_engine.get_active_signals(symbol=symbol)
    return {
        "signals": [s.to_dict() for s in signals],
        "count": len(signals),
    }


@router.get("/recent")
async def get_recent_signals(
    symbol: str | None = Query(None, description="Filter by symbol"),
    limit: int = Query(20, ge=1, le=100, description="Number of signals"),
) -> dict:
    """Get recent signals history (last 100 stored)."""
    signals = await signal_engine.get_recent_signals(symbol=symbol, limit=limit)
    return {
        "signals": signals,
        "count": len(signals),
    }


@router.get("/{signal_id}")
async def get_signal(signal_id: str) -> dict:
    """Get a single signal by ID."""
    # check active in-memory first
    for s in signal_engine._active.values():
        if s.id == signal_id:
            return s.to_dict()
    # fallback to redis
    from app.utils.redis import get_json
    cached = await get_json(f"signal:{signal_id}")
    if cached:
        return cached
    return {"error": "signal not found", "signal_id": signal_id}
