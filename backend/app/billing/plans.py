"""Subscription plans and pricing.

Tiers: free, pro, elite. Prices in USDT (for crypto payments) and IRR
(for card-to-card Rial payments).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    code: str
    name: str
    price_usdt: float
    price_irr: int  # Rial (card-to-card)
    duration_days: int
    features: dict

    @property
    def is_paid(self) -> bool:
        return self.price_usdt > 0


PLANS: dict[str, Plan] = {
    "free": Plan(
        code="free",
        name="Free",
        price_usdt=0.0,
        price_irr=0,
        duration_days=0,
        features={
            "signals": "delayed_60s",
            "symbols": 1,
            "orderbook_depth": 10,
            "footprint": False,
            "cvd": False,
            "orderblocks": False,
            "liquidity": False,
            "volumeprofile": False,
            "heatmap": False,
            "liquidations": False,
            "telegram_alerts": False,
            "api_access": False,
        },
    ),
    "pro": Plan(
        code="pro",
        name="Pro",
        price_usdt=15.0,
        price_irr=1_500_000,
        duration_days=30,
        features={
            "signals": "realtime",
            "symbols": 5,
            "orderbook_depth": 50,
            "footprint": True,
            "cvd": True,
            "orderblocks": True,
            "liquidity": True,
            "volumeprofile": True,
            "heatmap": True,
            "liquidations": False,
            "telegram_alerts": False,
            "api_access": False,
        },
    ),
    "elite": Plan(
        code="elite",
        name="Elite",
        price_usdt=39.0,
        price_irr=3_900_000,
        duration_days=30,
        features={
            "signals": "realtime",
            "symbols": 10**9,
            "orderbook_depth": 500,
            "footprint": True,
            "cvd": True,
            "orderblocks": True,
            "liquidity": True,
            "volumeprofile": True,
            "heatmap": True,
            "liquidations": True,
            "telegram_alerts": True,
            "api_access": True,
        },
    ),
}


def get_plan(code: str) -> Plan | None:
    return PLANS.get(code)


def list_plans() -> list[Plan]:
    return list(PLANS.values())


def plan_tier_order(code: str) -> int:
    return {"free": 0, "pro": 1, "elite": 2}.get(code, 0)
