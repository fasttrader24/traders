"""WebSocket channel definitions and tier-gating helpers.

Clients subscribe to topics like `book.BTCUSDT`, `trades.BTCUSDT`,
`signals`, `metrics.BTCUSDT`. Free-tier clients are throttled/delayed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class Tier(str, Enum):
    FREE = "free"
    PRO = "pro"
    ELITE = "elite"


# channel pattern -> (requires tier, is_delayed_for_free)
# Delayed channels get a 60s lag for free tier to drive upgrades.
CHANNEL_RULES: list[tuple[re.Pattern, Tier, bool]] = [
    # --- market data (free, delayed 60s) ---
    (re.compile(r"^book\."), Tier.FREE, True),
    (re.compile(r"^trades\."), Tier.FREE, True),
    (re.compile(r"^metrics\."), Tier.FREE, True),
    (re.compile(r"^kline\."), Tier.FREE, True),
    # --- signals ---
    (re.compile(r"^signals$"), Tier.FREE, True),  # delayed signals for free
    (re.compile(r"^signals\.realtime$"), Tier.PRO, False),
    # --- order flow (Pro) ---
    (re.compile(r"^footprint\."), Tier.PRO, False),
    (re.compile(r"^cvd\."), Tier.PRO, False),
    (re.compile(r"^absorption\."), Tier.PRO, False),
    # --- SMC / structure (Pro) ---
    (re.compile(r"^orderblocks\."), Tier.PRO, False),
    (re.compile(r"^liquidity\."), Tier.PRO, False),
    (re.compile(r"^sweep\."), Tier.PRO, False),
    # --- volume profile & heatmap (Pro) ---
    (re.compile(r"^volumeprofile\."), Tier.PRO, False),
    (re.compile(r"^heatmap\."), Tier.PRO, False),
    # --- indicators (Pro) ---
    (re.compile(r"^indicators\."), Tier.PRO, False),
    # --- elite-only ---
    (re.compile(r"^liquidations\."), Tier.ELITE, False),
    # --- screener & paper trading (free, real-time) ---
    (re.compile(r"^screener\."), Tier.FREE, False),
    (re.compile(r"^papertrade\."), Tier.FREE, False),
]


@dataclass
class ChannelAccess:
    allowed: bool
    delayed: bool
    reason: str = ""


def check_channel(channel: str, tier: Tier) -> ChannelAccess:
    """Determine if a client with `tier` may subscribe to `channel`."""
    for pattern, required_tier, delayed_for_free in CHANNEL_RULES:
        if pattern.match(channel):
            # tier hierarchy
            order = {Tier.FREE: 0, Tier.PRO: 1, Tier.ELITE: 2}
            if order[tier] >= order[required_tier]:
                return ChannelAccess(allowed=True, delayed=False)
            if required_tier == Tier.FREE and tier == Tier.FREE:
                return ChannelAccess(allowed=True, delayed=delayed_for_free)
            return ChannelAccess(
                allowed=False,
                delayed=False,
                reason=f"Requires {required_tier.value} tier or higher",
            )
    # unknown channel: allow by default (read-only public)
    return ChannelAccess(allowed=True, delayed=False)


# Free-tier symbol limit
FREE_SYMBOL_LIMIT = 1
PRO_SYMBOL_LIMIT = 5


def symbol_limit(tier: Tier) -> int:
    if tier == Tier.ELITE:
        return 10**9
    if tier == Tier.PRO:
        return PRO_SYMBOL_LIMIT
    return FREE_SYMBOL_LIMIT
