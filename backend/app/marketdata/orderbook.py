"""L2 orderbook manager.

Maintains an in-memory book per symbol, reconciles snapshots + diffs, and
computes derived metrics (mid, spread, imbalance, walls, cumulative depth).
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field

from app.config import settings
from app.connectors.models import BookLevel, NormalizedBookUpdate
from app.utils.logging import get_logger

log = get_logger(__name__)


@dataclass(slots=True)
class BookMetrics:
    mid: float
    spread: float
    best_bid: float
    best_ask: float
    bid_volume: float
    ask_volume: float
    imbalance: float  # -1..1, positive = more bids
    walls: list[dict]  # [{"price","size","side"}]


class L2Orderbook:
    """A single symbol's orderbook.

    Bids stored descending by price, asks ascending. We keep two parallel
    sorted lists of (price, size) for O(log n) updates and O(1) best access.
    """

    def __init__(self, symbol: str, max_levels: int = settings.orderbook_depth) -> None:
        self.symbol = symbol
        self.max_levels = max_levels
        # price -> size dicts for fast diff apply
        self._bids: dict[float, float] = {}
        self._asks: dict[float, float] = {}
        self._sorted_bid_prices: list[float] = []  # descending
        self._sorted_ask_prices: list[float] = []  # ascending
        self.last_update_id: int | None = None
        self.ts_ms: int = 0
        self._has_snapshot = False

    # ------------------------------------------------------- apply updates
    def apply(self, update: NormalizedBookUpdate) -> None:
        if update.is_snapshot:
            self._bids.clear()
            self._asks.clear()
            self._sorted_bid_prices.clear()
            self._sorted_ask_prices.clear()
            for lv in update.bids:
                self._bids[lv.price] = lv.size
            for lv in update.asks:
                self._asks[lv.price] = lv.size
            self._rebuild_sorted()
            self._has_snapshot = True
        else:
            if not self._has_snapshot:
                # ignore diffs until we have a snapshot
                return
            for lv in update.bids:
                self._set_level(self._bids, self._sorted_bid_prices, lv, desc=True)
            for lv in update.asks:
                self._set_level(self._asks, self._sorted_ask_prices, lv, desc=False)

        self.last_update_id = update.last_update_id
        self.ts_ms = update.ts_ms

    def _set_level(self, side: dict[float, float], prices: list[float], lv: BookLevel, desc: bool) -> None:
        if lv.size <= 0:
            # remove level from dict
            if lv.price in side:
                del side[lv.price]
            # Remove from sorted price list.  We CANNOT use bisect here
            # because the bids list is in descending order and bisect
            # assumes ascending order — using bisect_left on a descending
            # list returns a wrong index, the equality check fails, and
            # the stale price stays in the list forever.  Over time all
            # top entries become stale and top_bids() returns 0 results.
            # A linear remove() is O(n) but n is bounded by max_levels.
            try:
                prices.remove(lv.price)
            except ValueError:
                pass
        else:
            existed = lv.price in side
            side[lv.price] = lv.size
            if not existed:
                # insert keeping sorted order
                if desc:
                    # descending: bisect.insort assumes ascending, so
                    # insert then re-sort to maintain descending order
                    prices.append(lv.price)
                    prices.sort(reverse=True)
                else:
                    bisect.insort(prices, lv.price)

    def _rebuild_sorted(self) -> None:
        self._sorted_bid_prices = sorted(self._bids.keys(), reverse=True)[: self.max_levels]
        self._sorted_ask_prices = sorted(self._asks.keys())[: self.max_levels]

    # ------------------------------------------------------- read access
    def top_bids(self, n: int = 20) -> list[tuple[float, float]]:
        return [(p, self._bids[p]) for p in self._sorted_bid_prices[:n] if self._bids.get(p, 0) > 0]

    def top_asks(self, n: int = 20) -> list[tuple[float, float]]:
        return [(p, self._asks[p]) for p in self._sorted_ask_prices[:n] if self._asks.get(p, 0) > 0]

    def best_bid(self) -> float | None:
        for p in self._sorted_bid_prices:
            if self._bids.get(p, 0) > 0:
                return p
        return None

    def best_ask(self) -> float | None:
        for p in self._sorted_ask_prices:
            if self._asks.get(p, 0) > 0:
                return p
        return None

    # ------------------------------------------------------- metrics
    def metrics(self, top_n: int = 50, wall_mult: float = 5.0) -> BookMetrics | None:
        bids = self.top_bids(top_n)
        asks = self.top_asks(top_n)
        if not bids or not asks:
            return None
        best_bid = bids[0][0]
        best_ask = asks[0][0]
        mid = (best_bid + best_ask) / 2
        spread = best_ask - best_bid
        bid_vol = sum(s for _, s in bids)
        ask_vol = sum(s for _, s in asks)
        total = bid_vol + ask_vol
        imbalance = (bid_vol - ask_vol) / total if total > 0 else 0.0

        # wall detection: levels with size > wall_mult * median
        all_sizes = [s for _, s in bids] + [s for _, s in asks]
        walls: list[dict] = []
        if all_sizes:
            all_sizes.sort()
            median = all_sizes[len(all_sizes) // 2]
            threshold = median * wall_mult
            for p, s in bids:
                if s >= threshold:
                    walls.append({"price": p, "size": s, "side": "bid"})
            for p, s in asks:
                if s >= threshold:
                    walls.append({"price": p, "size": s, "side": "ask"})

        return BookMetrics(
            mid=mid,
            spread=spread,
            best_bid=best_bid,
            best_ask=best_ask,
            bid_volume=bid_vol,
            ask_volume=ask_vol,
            imbalance=imbalance,
            walls=walls,
        )

    def snapshot_dict(self, depth: int = 20) -> dict:
        return {
            "symbol": self.symbol,
            "ts": self.ts_ms,
            "bids": self.top_bids(depth),
            "asks": self.top_asks(depth),
        }
