"""AnalyticsEngine — manages all analytics modules lifecycle.

Phase 4 adds LiquidationAnalytics.

Starts/stops all analytics subscribers and provides read accessors for
REST routes. Wired into the FastAPI lifespan.
"""

from __future__ import annotations

from app.analytics.base import BaseAnalytics
from app.analytics.heatmap import HeatmapAnalytics
from app.analytics.indicators import IndicatorsAnalytics
from app.analytics.liquidations import LiquidationAnalytics
from app.analytics.liquidity import LiquidityAnalytics
from app.analytics.orderblocks import OrderBlockAnalytics
from app.analytics.orderflow import OrderFlowAnalytics
from app.analytics.volumeprofile import VolumeProfileAnalytics
from app.utils.logging import get_logger

log = get_logger(__name__)


class AnalyticsEngine:
    def __init__(self) -> None:
        self.modules: list[BaseAnalytics] = []

    def register_default(self) -> None:
        """Register all analytics modules (Phase 2 + Phase 4)."""
        self.modules = [
            OrderFlowAnalytics(),
            OrderBlockAnalytics(),
            LiquidityAnalytics(),
            VolumeProfileAnalytics(),
            HeatmapAnalytics(),
            IndicatorsAnalytics(),
            LiquidationAnalytics(),
        ]

    async def start(self) -> None:
        for m in self.modules:
            await m.start()
        log.info("analytics.engine.started", modules=[m.name for m in self.modules])

    async def stop(self) -> None:
        for m in self.modules:
            await m.stop()
        log.info("analytics.engine.stopped")

    # ------------------------------------------------------- typed accessors
    @property
    def orderflow(self) -> OrderFlowAnalytics:
        return next(m for m in self.modules if m.name == "orderflow")  # type: ignore[return-value]

    @property
    def orderblocks(self) -> OrderBlockAnalytics:
        return next(m for m in self.modules if m.name == "orderblocks")  # type: ignore[return-value]

    @property
    def liquidity(self) -> LiquidityAnalytics:
        return next(m for m in self.modules if m.name == "liquidity")  # type: ignore[return-value]

    @property
    def volumeprofile(self) -> VolumeProfileAnalytics:
        return next(m for m in self.modules if m.name == "volumeprofile")  # type: ignore[return-value]

    @property
    def heatmap(self) -> HeatmapAnalytics:
        return next(m for m in self.modules if m.name == "heatmap")  # type: ignore[return-value]

    @property
    def indicators(self) -> IndicatorsAnalytics:
        return next(m for m in self.modules if m.name == "indicators")  # type: ignore[return-value]

    @property
    def liquidations(self) -> LiquidationAnalytics:
        return next(m for m in self.modules if m.name == "liquidations")  # type: ignore[return-value]


analytics_engine = AnalyticsEngine()
