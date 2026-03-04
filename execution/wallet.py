"""Wallet and authentication setup for Polymarket CLOB trading.

Handles:
- Ethereum wallet key management (from env vars, never plaintext)
- py_clob_client ClobClient initialization with L2 API credentials
- Proxy wallet (USDC.e on Polygon) configuration
"""

from __future__ import annotations

from typing import Any, Optional

from py_clob_client.client import ClobClient

from polymarket.config import Config, DEFAULT_CONFIG


class WalletManager:
    """Manages wallet authentication and ClobClient lifecycle."""

    def __init__(self, config: Optional[Config] = None):
        self._config = config or DEFAULT_CONFIG
        self._client: Optional[ClobClient] = None
        self._api_creds: Optional[Any] = None

        if not self._config.is_trading_enabled:
            raise ValueError(
                "Trading requires PRIVATE_KEY and POLYMARKET_FUNDER_ADDRESS in .env. "
                "See .env.example for setup."
            )

    def get_client(self) -> ClobClient:
        """Get authenticated ClobClient, creating it lazily."""
        if self._client is not None:
            return self._client

        # First create a temporary client to derive API credentials
        temp_client = ClobClient(
            host=self._config.polymarket_host,
            chain_id=self._config.chain_id,
            key=self._config.private_key,
        )
        self._api_creds = temp_client.create_or_derive_api_creds()

        # Create the full client with credentials
        self._client = ClobClient(
            host=self._config.polymarket_host,
            chain_id=self._config.chain_id,
            key=self._config.private_key,
            creds=self._api_creds,
            signature_type=self._config.signature_type,
            funder=self._config.funder_address,
        )
        return self._client

    def post_heartbeat(self, heartbeat_id: str = "") -> str:
        """Send heartbeat to keep session alive. Call every ~5s during active trading."""
        client = self.get_client()
        resp = client.post_heartbeat(heartbeat_id)
        return resp.get("heartbeat_id", "")

    @property
    def is_ready(self) -> bool:
        return self._client is not None
