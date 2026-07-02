"""FastAPI application factory and lifespan management.

Wires up: logging, proxy router, market data engine, WS hub, analytics engine,
signal engine, USDT scanner, Telegram alerter, premium feed, database,
and all REST routes.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.alerts.telegram import telegram_alerter
from app.analytics.engine import analytics_engine
from app.api.routes import admin as admin_route
from app.api.routes import alerts as alerts_route
from app.api.routes import analytics as analytics_route
from app.api.routes import auth as auth_route
from app.api.routes import markets, payments as payments_route
from app.api.routes import screener as screener_route
from app.api.routes import signals as signals_route
from app.api.routes import subscriptions as subscriptions_route
from app.api.routes import ws as ws_route
from app.api.ws.hub import ws_hub
from app.config import settings
from app.connectors.premium import premium_feed
from app.marketdata.engine import bootstrap_default_connectors, marketdata_engine
from app.proxy.router import proxy_router
from app.screener.engine import screener_engine
from app.screener.papertrade import papertrade_engine
from app.signals.engine import signal_engine
from app.utils.logging import get_logger, setup_logging
from app.utils.redis import close_redis

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    log.info("app.starting", environment=settings.environment, debug=settings.debug)

    # 1. database (create tables in dev; use Alembic in prod)
    if settings.environment == "dev":
        from app.models.database import init_db
        try:
            await init_db()
            log.info("app.db.tables_created")
        except Exception as e:  # noqa: BLE001
            log.warning("app.db.init_failed", error=str(e))

    # 2. proxy layer (may start V2Ray)
    await proxy_router.start()

    # 3. market data engine + connectors
    bootstrap_default_connectors()
    await marketdata_engine.start(settings.default_symbols)

    # 4. websocket hub (redis pubsub fan-out)
    await ws_hub.start()

    # 5. analytics engine (order flow, order blocks, liquidity, VP, heatmap, indicators)
    analytics_engine.register_default()
    await analytics_engine.start()

    # 6. signal engine (confluence strategies)
    signal_engine.register_default()
    await signal_engine.start()

    # 7. USDT payment scanner (TRC20 + BEP20 wallet monitoring)
    usdt_task = None
    if settings.usdt_trc20_wallet or settings.usdt_bep20_wallet:
        from app.billing.usdt import start_usdt_scanner
        usdt_task = await start_usdt_scanner()
        log.info("app.usdt_scanner.started")
    else:
        log.info("app.usdt_scanner.skipped", reason="no wallet configured")

    # 8. Telegram alerter (signal alerts to admin + elite users)
    await telegram_alerter.start()

    # 9. Premium feed (gold/forex via REST polling)
    if premium_feed.enabled:
        await premium_feed.start()
        log.info("app.premium_feed.started", provider=settings.premium_feed_provider)
    else:
        log.info("app.premium_feed.skipped", reason="not configured")

    # 10. Screener engine (multi-coin density scanner — scans ALL Binance USDT pairs)
    await screener_engine.start()
    log.info("screener.engine.started")

    # 11. Paper trading engine ($10/trade, 20x leverage, daily P&L)
    await papertrade_engine.start()
    log.info("papertrade.engine.started")

    log.info("app.ready", symbols=settings.default_symbols)
    yield

    # shutdown
    log.info("app.stopping")
    await papertrade_engine.stop()
    await screener_engine.stop()
    await premium_feed.stop()
    await telegram_alerter.stop()
    if usdt_task:
        usdt_task.cancel()
    await signal_engine.stop()
    await analytics_engine.stop()
    await ws_hub.stop()
    await marketdata_engine.stop()
    await proxy_router.stop()
    await close_redis()
    log.info("app.stopped")


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        description="Professional scalping signal platform — real-time order flow, order blocks, liquidity, signals.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    prefix = settings.api_prefix
    app.include_router(markets.router, prefix=prefix)
    app.include_router(analytics_route.router, prefix=prefix)
    app.include_router(signals_route.router, prefix=prefix)
    app.include_router(auth_route.router, prefix=prefix)
    app.include_router(payments_route.router, prefix=prefix)
    app.include_router(subscriptions_route.router, prefix=prefix)
    app.include_router(alerts_route.router, prefix=prefix)
    app.include_router(admin_route.router, prefix=prefix)
    app.include_router(screener_route.router, prefix=prefix)
    app.include_router(ws_route.router)  # /ws at root (no api prefix)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "service": settings.app_name, "version": "0.1.0"}

    @app.get("/")
    async def root():
        """Root route — redirect to the API docs."""
        from fastapi.responses import RedirectResponse

        return RedirectResponse(url="/docs")

    return app


app = create_app()
