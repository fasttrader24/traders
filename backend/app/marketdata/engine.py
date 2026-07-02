"""MarketDataEngine — aggregates exchange feeds, maintains state, publishes events.

Consumes normalized events from all connectors, updates in-memory orderbooks,
and fans out to Redis pub/sub channels consumed by analytics modules and the
WebSocket hub.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict

from app.connectors.base import BaseExchangeConnector
from app.connectors.binance import BinanceConnector
from app.connectors.models import (
    NormalizedBookUpdate,
    NormalizedKline,
    NormalizedTrade,
)
from app.marketdata.orderbook import L2Orderbook
from app.utils.logging import get_logger
from app.utils.redis import publish, set_json

log = get_logger(__name__)

# Redis channel naming
CH_BOOK = "md.{symbol}.book"
CH_TRADES = "md.{symbol}.trades"
CH_KLINE = "md.{symbol}.kline"
CH_METRICS = "md.{symbol}.metrics"

# Throttle: publish book snapshots / metrics at most this often per symbol
BOOK_PUBLISH_INTERVAL_S = 0.1  # 10/s
METRICS_PUBLISH_INTERVAL_S = 0.25  # 4/s


class MarketDataEngine:
    def __init__(self) -> None:
        self.connectors: list[BaseExchangeConnector] = []
        self.orderbooks: dict[str, L2Orderbook] = {}
        self._latest_trade: dict[str, dict] = {}
        self._latest_kline: dict[str, dict] = {}
        self._book_dirty: dict[str, bool] = defaultdict(bool)
        self._tasks: list[asyncio.Task] = []

    def add_connector(self, connector: BaseExchangeConnector) -> None:
        self.connectors.append(connector)

    async def start(self, symbols: list[str]) -> None:
        for symbol in symbols:
            self.orderbooks[symbol] = L2Orderbook(symbol)
        for connector in self.connectors:
            await connector.start(symbols)
        # start consumer + publisher tasks
        self._tasks.append(asyncio.create_task(self._consume_all()))
        self._tasks.append(asyncio.create_task(self._book_publisher()))
        self._tasks.append(asyncio.create_task(self._metrics_publisher()))
        log.info("marketdata.started", symbols=symbols, connectors=len(self.connectors))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for connector in self.connectors:
            await connector.stop()
        self._tasks.clear()
        log.info("marketdata.stopped")

    # ------------------------------------------------------- consume events
    async def _consume_all(self) -> None:
        async def _drain(connector: BaseExchangeConnector) -> None:
            queue = connector.events()
            while True:
                event = await queue.get()
                try:
                    await self._dispatch(event)
                except Exception as e:  # noqa: BLE001
                    log.error("marketdata.dispatch.error", error=str(e), event_type=type(event).__name__)

        coros = [_drain(c) for c in self.connectors]
        await asyncio.gather(*coros)

    async def _dispatch(self, event) -> None:
        if isinstance(event, NormalizedBookUpdate):
            await self._handle_book(event)
        elif isinstance(event, NormalizedTrade):
            await self._handle_trade(event)
        elif isinstance(event, NormalizedKline):
            await self._handle_kline(event)

    async def _handle_book(self, ev: NormalizedBookUpdate) -> None:
        ob = self.orderbooks.get(ev.symbol)
        if ob is None:
            return
        ob.apply(ev)
        self._book_dirty[ev.symbol] = True

    async def _handle_trade(self, ev: NormalizedTrade) -> None:
        payload = ev.to_dict()
        self._latest_trade[ev.symbol] = payload
        await publish(CH_TRADES.format(symbol=ev.symbol), payload)

    async def _handle_kline(self, ev: NormalizedKline) -> None:
        payload = ev.to_dict()
        self._latest_kline[f"{ev.symbol}:{ev.interval}"] = payload
        await publish(CH_KLINE.format(symbol=ev.symbol), payload)

    # ------------------------------------------------------- periodic publish
    async def _book_publisher(self) -> None:
        while True:
            await asyncio.sleep(BOOK_PUBLISH_INTERVAL_S)
            for symbol, dirty in list(self._book_dirty.items()):
                if not dirty:
                    continue
                ob = self.orderbooks.get(symbol)
                if ob is None:
                    continue
                snap = ob.snapshot_dict(depth=20)
                self._book_dirty[symbol] = False
                await publish(CH_BOOK.format(symbol=symbol), snap)
                # also cache latest snapshot for REST reads
                await set_json(f"book:{symbol}", snap, ttl=5)

    async def _metrics_publisher(self) -> None:
        while True:
            await asyncio.sleep(METRICS_PUBLISH_INTERVAL_S)
            for symbol, ob in self.orderbooks.items():
                m = ob.metrics()
                if m is None:
                    continue
                payload = {
                    "symbol": symbol,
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
                await publish(CH_METRICS.format(symbol=symbol), payload)
                await set_json(f"metrics:{symbol}", payload, ttl=5)

    # ------------------------------------------------------- read accessors
    def get_orderbook(self, symbol: str) -> L2Orderbook | None:
        return self.orderbooks.get(symbol)

    def latest_trade(self, symbol: str) -> dict | None:
        return self._latest_trade.get(symbol)

    def latest_kline(self, symbol: str, interval: str = "1m") -> dict | None:
        return self._latest_kline.get(f"{symbol}:{interval}")


# Singleton
marketdata_engine = MarketDataEngine()


def bootstrap_default_connectors() -> None:
    """Register connectors based on settings.enabled_exchanges."""
    from app.config import settings

    if "binance" in settings.enabled_exchanges:
        marketdata_engine.add_connector(BinanceConnector())
    if "bybit" in settings.enabled_exchanges:
        from app.connectors.bybit import BybitConnector
        marketdata_engine.add_connector(BybitConnector())
    if "okx" in settings.enabled_exchanges:
        from app.connectors.okx import OkxConnector
        marketdata_engine.add_connector(OkxConnector())
    log.info("marketdata.bootstrap", exchanges=settings.enabled_exchanges)
