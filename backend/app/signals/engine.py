"""SignalEngine — confluence-based signal generation.

Subscribes to analytics Redis pub/sub channels (footprint, absorption, sweep,
orderblocks, liquidity), runs all strategies on each event, aggregates
candidates for the same symbol+side within a time window, and publishes a
Signal when confluence thresholds are met.

Publishes:
  - signals.live  — new/updated signals (real-time, Pro+)
  - signals       — delayed 60s for free tier (handled by WS hub)
"""

from __future__ import annotations

import asyncio
import json
import time

import redis.asyncio as redis

from app.config import settings
from app.signals.models import CandidateSignal, Signal, SignalSide, SignalStatus, new_signal_id
from app.signals.strategies.absorption import AbsorptionStrategy
from app.signals.strategies.base import BaseStrategy
from app.signals.strategies.cvd_divergence import CvdDivergenceStrategy
from app.signals.strategies.liquidity_sweep import LiquiditySweepStrategy
from app.signals.strategies.smc_ob import SmcOrderBlockStrategy
from app.signals.strategies.vwap_reversion import VwapReversionStrategy
from app.signals.strategies.volume_spike import VolumeSpikeObStrategy
from app.utils.logging import get_logger
from app.utils.redis import get_redis, publish, set_json

log = get_logger(__name__)

# Channels the signal engine listens to (analytics + kline for SL/TP tracking)
SUBSCRIBE_PATTERNS = [
    "footprint.*",
    "absorption.*",
    "sweep.*",
    "orderblocks.*",
    "liquidity.*",
    "md.*.kline",
    "md.*.trades",
]

# Confluence window: candidates within this many ms are aggregated
CONFLUENCE_WINDOW_MS = 30_000
# Min weighted score (0..100) to publish
MIN_CONFIDENCE = 55.0
# Min number of agreeing strategies
MIN_AGREEMENT = 1
# Dedup: one signal per symbol+side per this many ms
DEDUP_WINDOW_MS = 300_000  # 5 min
# Signal TTL in Redis (how long to keep in storage after resolution)
SIGNAL_TTL_S = 86_400  # 24 hours
# Min risk/reward to publish
MIN_RR = 1.5
# Max time a signal stays active without being resolved (safety cleanup)
SIGNAL_MAX_ACTIVE_MS = 6 * 3_600_000  # 6 hours


class SignalEngine:
    """Runs strategies and publishes confluence signals."""

    def __init__(self) -> None:
        self.strategies: list[BaseStrategy] = []
        # symbol+side -> list[(ts, CandidateSignal)]
        self._candidates: dict[str, list[tuple[int, CandidateSignal]]] = {}
        # symbol+side -> last published ts (dedup)
        self._last_published: dict[str, int] = {}
        # signal_id -> Signal (active signals)
        self._active: dict[str, Signal] = {}
        self._task: asyncio.Task | None = None
        self._running = False

    def register_default(self) -> None:
        self.strategies = [
            SmcOrderBlockStrategy(),
            LiquiditySweepStrategy(),
            CvdDivergenceStrategy(),
            AbsorptionStrategy(),
            VwapReversionStrategy(),
            VolumeSpikeObStrategy(),
        ]

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._run())
        log.info("signal.engine.started", strategies=[s.name for s in self.strategies])

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        log.info("signal.engine.stopped")

    async def _run(self) -> None:
        r = get_redis()
        pubsub = r.pubsub()
        try:
            await pubsub.psubscribe(*SUBSCRIBE_PATTERNS)
            async for message in pubsub.listen():
                if not self._running:
                    break
                if message["type"] != "pmessage":
                    continue
                channel = message["channel"]
                if isinstance(channel, bytes):
                    channel = channel.decode()
                raw = message["data"]
                if isinstance(raw, bytes):
                    raw = raw.decode()
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                try:
                    await self._on_event(channel, payload)
                except Exception as e:  # noqa: BLE001
                    log.error("signal.engine.event.error", channel=channel, error=str(e))
        except asyncio.CancelledError:
            pass
        finally:
            await pubsub.punsubscribe(*SUBSCRIBE_PATTERNS)
            await pubsub.close()

    async def _on_event(self, channel: str, payload: dict) -> None:
        symbol = payload.get("symbol", "")
        if not symbol:
            return
        now = int(time.time() * 1000)

        # --- SL/TP tracking: check kline/trade events against active signals ---
        if channel.startswith("md."):
            await self._check_signal_resolutions(symbol, payload, now)
            return  # kline/trade events are not strategy inputs

        # --- Strategy evaluation ---
        for strategy in self.strategies:
            try:
                candidate = strategy.evaluate(symbol, channel, payload)
            except Exception as e:  # noqa: BLE001
                log.warning("signal.strategy.error", strategy=strategy.name, error=str(e))
                continue
            if candidate is None:
                continue
            key = f"{symbol}:{candidate.side.value}"
            self._candidates.setdefault(key, []).append((now, candidate))
            # prune old candidates outside the confluence window
            self._candidates[key] = [
                (ts, c) for ts, c in self._candidates[key] if now - ts < CONFLUENCE_WINDOW_MS
            ]
            await self._try_publish(key, now)

    async def _check_signal_resolutions(self, symbol: str, payload: dict, now: int) -> None:
        """Check if any active signal for this symbol has hit SL or TP."""
        if not self._active:
            return

        # Extract high/low from kline or price from trade
        price_high = 0.0
        price_low = 0.0
        price_close = 0.0

        # Kline payloads come in two formats:
        #   - Screener: {"high": ..., "low": ..., "close": ...}
        #   - NormalizedKline: {"h": ..., "l": ..., "c": ...}
        if "high" in payload or "h" in payload:
            # kline event
            try:
                price_high = float(payload.get("high", payload.get("h", 0)))
                price_low = float(payload.get("low", payload.get("l", 0)))
                price_close = float(payload.get("close", payload.get("c", 0)))
            except (ValueError, TypeError):
                return
        elif "price" in payload:
            # trade event
            try:
                price_close = float(payload.get("price", 0))
                price_high = price_close
                price_low = price_close
            except (ValueError, TypeError):
                return
        else:
            return

        if price_high <= 0 and price_low <= 0:
            return

        resolved = []
        for sig_id, signal in self._active.items():
            if signal.symbol != symbol:
                continue
            if signal.status not in (SignalStatus.ACTIVE, SignalStatus.TRIGGERED,
                                     SignalStatus.HIT_TP1, SignalStatus.HIT_TP2):
                continue

            # Safety: expire signals that have been active too long
            if now - signal.created_at > SIGNAL_MAX_ACTIVE_MS:
                signal.status = SignalStatus.EXPIRED
                signal.updated_at = now
                signal.exit_at = now
                resolved.append(sig_id)
                continue

            changed = False

            # Check entry first (if not yet entered)
            if signal.entry_price == 0:
                if signal.side == SignalSide.LONG:
                    if price_low <= signal.entry_high:
                        signal.entry_price = min(signal.entry_high, price_close) if price_close else signal.entry_high
                        signal.entry_at = now
                        signal.status = SignalStatus.TRIGGERED
                        changed = True
                else:  # SHORT
                    if price_high >= signal.entry_low:
                        signal.entry_price = max(signal.entry_low, price_close) if price_close else signal.entry_low
                        signal.entry_at = now
                        signal.status = SignalStatus.TRIGGERED
                        changed = True

            # Only check SL/TP after entry
            if signal.entry_price > 0:
                entry = signal.entry_price
                sl = signal.stop_loss
                tps = signal.take_profits

                if signal.side == SignalSide.LONG:
                    # Check SL hit (price went below stop)
                    if price_low <= sl:
                        signal.exit_price = sl
                        signal.exit_at = now
                        signal.status = SignalStatus.HIT_SL
                        signal.pnl_pct = ((sl - entry) / entry) * 100.0
                        changed = True
                    else:
                        # Check TP hits in order
                        for i, tp in enumerate(tps):
                            tp_status = [SignalStatus.HIT_TP1, SignalStatus.HIT_TP2, SignalStatus.HIT_TP3][i]
                            if price_high >= tp and signal.hit_tp <= i:
                                signal.hit_tp = i + 1
                                signal.exit_price = tp
                                signal.exit_at = now
                                signal.status = tp_status
                                signal.pnl_pct = ((tp - entry) / entry) * 100.0
                                if i == len(tps) - 1:
                                    signal.status = SignalStatus.CLOSED_WIN
                                changed = True
                                break
                else:  # SHORT
                    # Check SL hit (price went above stop)
                    if price_high >= sl:
                        signal.exit_price = sl
                        signal.exit_at = now
                        signal.status = SignalStatus.HIT_SL
                        signal.pnl_pct = ((entry - sl) / entry) * 100.0
                        changed = True
                    else:
                        # Check TP hits in order
                        for i, tp in enumerate(tps):
                            tp_status = [SignalStatus.HIT_TP1, SignalStatus.HIT_TP2, SignalStatus.HIT_TP3][i]
                            if price_low <= tp and signal.hit_tp <= i:
                                signal.hit_tp = i + 1
                                signal.exit_price = tp
                                signal.exit_at = now
                                signal.status = tp_status
                                signal.pnl_pct = ((entry - tp) / entry) * 100.0
                                if i == len(tps) - 1:
                                    signal.status = SignalStatus.CLOSED_WIN
                                changed = True
                                break

            if changed:
                signal.updated_at = now
                # Update in Redis
                await set_json(f"signal:{signal.id}", signal.to_dict(), ttl=SIGNAL_TTL_S)
                await self._update_recent(signal)
                # Publish update
                await publish("signals.live", signal.to_dict())
                await publish("signals", signal.to_dict())
                if signal.status in (SignalStatus.HIT_SL, SignalStatus.CLOSED_WIN,
                                     SignalStatus.EXPIRED):
                    resolved.append(sig_id)
                    log.info(
                        "signal.resolved",
                        signal_id=signal.id,
                        symbol=signal.symbol,
                        status=signal.status.value,
                        pnl_pct=round(signal.pnl_pct, 2),
                    )

        # Clean up resolved signals from active dict (keep in Redis for history)
        for sid in resolved:
            self._active.pop(sid, None)

    async def _update_recent(self, signal: Signal) -> None:
        """Update an existing signal in the recent list."""
        r = get_redis()
        key = "signals:recent"
        try:
            raw_list = await r.lrange(key, 0, 99)
            for i, item in enumerate(raw_list):
                try:
                    s = json.loads(item)
                    if s.get("id") == signal.id:
                        await r.lset(key, i, json.dumps(signal.to_dict()))
                        return
                except json.JSONDecodeError:
                    continue
        except Exception:  # noqa: BLE001
            pass

    async def _try_publish(self, key: str, now: int) -> None:
        candidates = self._candidates.get(key, [])
        if not candidates:
            return

        # Dedup check
        last = self._last_published.get(key, 0)
        if now - last < DEDUP_WINDOW_MS:
            return

        # Aggregate
        # Use the latest candidate per strategy (avoid double counting)
        latest_per_strategy: dict[str, CandidateSignal] = {}
        for ts, c in candidates:
            existing = latest_per_strategy.get(c.strategy)
            if existing is None or ts > candidates[-1][0] - CONFLUENCE_WINDOW_MS:
                latest_per_strategy[c.strategy] = c

        agreeing = list(latest_per_strategy.values())
        if len(agreeing) < MIN_AGREEMENT:
            return

        total_weight = sum(c.weight for c in agreeing)
        if total_weight <= 0:
            return
        score = sum(c.weighted_score for c in agreeing) / total_weight
        if score < MIN_CONFIDENCE:
            return

        # Build the signal from the highest-weight candidate
        best = max(agreeing, key=lambda c: c.weighted_score)
        symbol = best.symbol
        side = best.side

        # Compute risk/reward
        entry = (best.entry_low + best.entry_high) / 2
        risk = abs(entry - best.stop_loss)
        reward = abs(best.take_profits[0] - entry) if best.take_profits else risk
        rr = reward / risk if risk > 0 else 0
        if rr < MIN_RR:
            return

        signal = Signal(
            id=new_signal_id(),
            symbol=symbol,
            side=side,
            entry_low=best.entry_low,
            entry_high=best.entry_high,
            stop_loss=best.stop_loss,
            take_profits=best.take_profits,
            confidence=score,
            risk_reward=rr,
            agreement=len(agreeing),
            factors=list({f for c in agreeing for f in c.factors}),
            strategies=[c.strategy for c in agreeing],
            timeframe=best.timeframe,
            status=SignalStatus.ACTIVE,
            created_at=now,
            updated_at=now,
            expires_at=0,  # no timeout — resolved by SL/TP hit only
        )

        self._active[signal.id] = signal
        self._last_published[key] = now
        # store in redis for REST reads (24h TTL for history)
        await set_json(f"signal:{signal.id}", signal.to_dict(), ttl=SIGNAL_TTL_S)
        await self._add_to_recent(signal)
        # publish to ws hub
        await publish("signals.live", signal.to_dict())
        await publish("signals", signal.to_dict())  # delayed copy for free tier
        log.info(
            "signal.published",
            signal_id=signal.id,
            symbol=symbol,
            side=side.value,
            confidence=round(score, 1),
            agreement=len(agreeing),
            rr=round(rr, 2),
            strategies=signal.strategies,
        )

    async def _add_to_recent(self, signal: Signal) -> None:
        """Append to a Redis list of recent signals for REST history."""
        r = get_redis()
        key = "signals:recent"
        await r.lpush(key, json.dumps(signal.to_dict()))
        await r.ltrim(key, 0, 99)  # keep last 100

    # ------------------------------------------------------- read accessors
    async def get_recent_signals(self, symbol: str | None = None, limit: int = 20) -> list[dict]:
        r = get_redis()
        raw = await r.lrange("signals:recent", 0, limit - 1)
        signals = []
        for item in raw:
            try:
                s = json.loads(item)
                if symbol is None or s.get("symbol") == symbol:
                    signals.append(s)
            except json.JSONDecodeError:
                continue
        return signals

    def get_active_signals(self, symbol: str | None = None) -> list[Signal]:
        result = []
        now = int(time.time() * 1000)
        for s in self._active.values():
            # Safety: skip signals active too long (cleanup in _check_signal_resolutions)
            if now - s.created_at > SIGNAL_MAX_ACTIVE_MS:
                continue
            if symbol is None or s.symbol == symbol:
                result.append(s)
        return result


signal_engine = SignalEngine()
