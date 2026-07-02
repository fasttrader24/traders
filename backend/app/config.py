"""Application configuration loaded from environment variables.

All settings are read via pydantic-settings so they can be overridden in `.env`
or via environment variables in Docker. Proxy settings are first-class so the
platform works both inside Iran (V2Ray/SOCKS5) and outside (direct).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ------------------------------------------------------------------ app
    app_name: str = "ScalpSignal"
    environment: Literal["dev", "prod", "test"] = "dev"
    debug: bool = True
    log_level: str = "INFO"
    api_prefix: str = "/api/v1"
    cors_origins: list[str] = Field(default_factory=lambda: ["*"])

    # --------------------------------------------------------------- proxy
    # auto = try direct, fall back to socks5, then v2ray
    proxy_mode: Literal["auto", "socks5", "v2ray", "direct"] = "auto"
    socks5_url: str | None = None  # e.g. socks5://user:pass@host:1080
    v2ray_enabled: bool = False
    v2ray_inbound: str = "socks5://127.0.0.1:10808"  # local xray socks inbound
    v2ray_config_path: str = "/etc/xray/config.json"
    # health-check / fallback tuning
    proxy_health_check_interval_s: int = 30
    proxy_max_failures: int = 3

    # ----------------------------------------------------------- exchanges
    enabled_exchanges: list[str] = Field(
        default_factory=lambda: ["binance"]  # add "bybit", "okx" to enable
    )
    binance_ws: str = "wss://stream.binance.com:9443/ws"
    binance_rest: str = "https://api.binance.com"
    bybit_ws: str = "wss://stream.bybit.com/v5/public/spot"
    bybit_rest: str = "https://api.bybit.com"
    okx_ws: str = "wss://ws.okx.com:8443/ws/v5/public"
    okx_rest: str = "https://www.okx.com"
    # default symbols to bootstrap
    default_symbols: list[str] = Field(
        default_factory=lambda: ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    )
    orderbook_depth: int = 500  # levels kept per side in memory

    # ----------------------------------------------------------- database
    database_url: str = "postgresql+asyncpg://scalp:scalp@localhost:5432/scalpsignal"
    redis_url: str = "redis://localhost:6379/0"

    # ----------------------------------------------------------- security
    jwt_secret: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    # ----------------------------------------------------------- payments
    # USDT TRC20
    tron_node: str = "https://api.trongrid.io"
    usdt_trc20_contract: str = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
    usdt_trc20_wallet: str = ""  # platform deposit wallet (TRON)
    # USDT BEP20
    bsc_rpc: str = "https://bsc-dataseed.binance.org"
    usdt_bep20_contract: str = "0x55d398326f99059fF775485246999027B3197955"
    usdt_bep20_wallet: str = ""  # platform deposit wallet (BSC, same address if derived)
    bsc_confirmations: int = 3
    tron_confirmations: int = 1
    usdt_scan_interval_s: int = 10
    order_expiry_minutes: int = 120

    # ----------------------------------------------------------- telegram
    telegram_bot_token: str = ""
    telegram_admin_chat_id: str = ""

    # ----------------------------------------------------------- premium feeds
    # Gold (XAUUSD) + Forex via premium REST API
    # Supported providers: polygon, alphavantage, twelvedata
    premium_feed_provider: str = ""  # leave empty to disable
    premium_feed_api_key: str = ""
    premium_feed_poll_interval_s: int = 10
    # symbols to track (forex pairs + gold)
    premium_symbols: list[str] = Field(
        default_factory=lambda: ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY"]
    )

    # ----------------------------------------------------------- server
    host: str = "0.0.0.0"
    port: int = 8000
    workers: int = 1
    ws_max_queue: int = 256


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton."""
    return Settings()


settings = get_settings()
