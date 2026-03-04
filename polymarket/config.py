"""Configuration for the Polymarket arbitrage system.

All settings loaded from environment variables with sensible defaults.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

load_dotenv()


@dataclass
class Config:
    """Central configuration for the entire system."""

    # Polymarket API
    polymarket_host: str = field(
        default_factory=lambda: os.getenv("POLYMARKET_HOST", "https://clob.polymarket.com")
    )
    chain_id: int = field(default_factory=lambda: int(os.getenv("POLYMARKET_CHAIN_ID", "137")))
    private_key: Optional[str] = field(default_factory=lambda: os.getenv("PRIVATE_KEY"))
    funder_address: Optional[str] = field(default_factory=lambda: os.getenv("POLYMARKET_FUNDER_ADDRESS"))
    signature_type: int = field(default_factory=lambda: int(os.getenv("SIGNATURE_TYPE", "2")))

    # Proxy
    proxy_url: Optional[str] = field(default_factory=lambda: os.getenv("PROXY_URL") or None)

    # Database
    database_path: Path = field(
        default_factory=lambda: Path(os.getenv("DATABASE_PATH", "data/polymarket.db"))
    )

    # Execution
    execution_mode: str = field(default_factory=lambda: os.getenv("EXECUTION_MODE", "paper"))
    max_position_size: float = field(
        default_factory=lambda: float(os.getenv("MAX_POSITION_SIZE", "100"))
    )
    max_total_exposure: float = field(
        default_factory=lambda: float(os.getenv("MAX_TOTAL_EXPOSURE", "1000"))
    )
    max_daily_loss: float = field(
        default_factory=lambda: float(os.getenv("MAX_DAILY_LOSS", "50"))
    )

    # Paper wallet
    paper_wallet_balance: float = field(
        default_factory=lambda: float(os.getenv("PAPER_WALLET_BALANCE", "1000"))
    )

    # Scanner
    scan_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("SCAN_INTERVAL_SECONDS", "120"))
    )
    min_profit_pct: float = field(
        default_factory=lambda: float(os.getenv("MIN_PROFIT_PCT", "0.5"))
    )
    min_annualized_roi: float = field(
        default_factory=lambda: float(os.getenv("MIN_ANNUALIZED_ROI", "0.15"))
    )
    max_resolution_days: int = field(
        default_factory=lambda: int(os.getenv("MAX_RESOLUTION_DAYS", "30"))
    )
    max_orderbook_markets: int = field(
        default_factory=lambda: int(os.getenv("MAX_ORDERBOOK_MARKETS", "500"))
    )

    # AI Ideation
    ideation_interval_seconds: int = field(
        default_factory=lambda: int(os.getenv("IDEATION_INTERVAL_SECONDS", "1800"))
    )
    ideation_max_clusters: int = field(
        default_factory=lambda: int(os.getenv("IDEATION_MAX_CLUSTERS", "5"))
    )
    ideation_daily_budget_usd: float = field(
        default_factory=lambda: float(os.getenv("IDEATION_DAILY_BUDGET_USD", "5.0"))
    )
    ideation_min_confidence: float = field(
        default_factory=lambda: float(os.getenv("IDEATION_MIN_CONFIDENCE", "0.5"))
    )

    # Alerts
    telegram_bot_token: Optional[str] = field(
        default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN") or None
    )
    telegram_chat_id: Optional[str] = field(
        default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID") or None
    )

    @property
    def is_trading_enabled(self) -> bool:
        return bool(self.private_key and self.funder_address)

    @property
    def is_live_trading(self) -> bool:
        return self.is_trading_enabled and self.execution_mode == "live"

    @property
    def is_paper_trading(self) -> bool:
        return self.execution_mode == "paper"

    @property
    def has_proxy(self) -> bool:
        return bool(self.proxy_url)

    @property
    def has_telegram(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)


DEFAULT_CONFIG = Config()
