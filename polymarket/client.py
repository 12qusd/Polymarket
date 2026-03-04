"""Async Polymarket API client.

Wraps the Gamma API (market listings), CLOB API (order books via py_clob_client),
and Data API (price history) behind a unified async interface.  All HTTP traffic
is routed through the configured SOCKS5 proxy when ``config.proxy_url`` is set.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

import httpx

from polymarket.config import Config, DEFAULT_CONFIG

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
GAMMA_API_BASE = "https://gamma-api.polymarket.com"
DATA_API_BASE = "https://data-api.polymarket.com"

DEFAULT_TIMEOUT = 30.0          # seconds
MAX_RETRIES = 3
INITIAL_BACKOFF = 1.0           # seconds; doubles each retry
PAGE_SIZE = 100                 # Gamma API max per page


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_proxy_transport(proxy_url: str) -> httpx.AsyncHTTPTransport:
    """Create an async SOCKS5 transport for httpx."""
    return httpx.AsyncHTTPTransport(proxy=proxy_url)


class RateLimitError(Exception):
    """Raised when the API responds with 429 Too Many Requests."""


# ---------------------------------------------------------------------------
# PolymarketClient
# ---------------------------------------------------------------------------

class PolymarketClient:
    """Async client for all Polymarket data APIs.

    Parameters
    ----------
    config : Config, optional
        System configuration. Falls back to ``DEFAULT_CONFIG``.
    """

    def __init__(self, config: Optional[Config] = None) -> None:
        self.config = config or DEFAULT_CONFIG
        self._http: Optional[httpx.AsyncClient] = None
        self._clob_client: Any = None  # lazy-initialised ClobClient

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def __aenter__(self) -> "PolymarketClient":
        await self._ensure_http()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def _ensure_http(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            transport: Optional[httpx.AsyncHTTPTransport] = None
            if self.config.has_proxy:
                transport = _build_proxy_transport(self.config.proxy_url)  # type: ignore[arg-type]
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(DEFAULT_TIMEOUT),
                transport=transport,
                follow_redirects=True,
            )
        return self._http

    def _get_clob_client(self) -> Any:
        """Lazily build the synchronous ``ClobClient`` from *py_clob_client*."""
        if self._clob_client is None:
            from py_clob_client.client import ClobClient

            self._clob_client = ClobClient(
                host=self.config.polymarket_host,
                chain_id=self.config.chain_id,
                key=self.config.private_key,
                signature_type=self.config.signature_type if self.config.private_key else None,
                funder=self.config.funder_address,
            )
        return self._clob_client

    async def close(self) -> None:
        if self._http and not self._http.is_closed:
            await self._http.aclose()
            self._http = None

    # ------------------------------------------------------------------
    # Internal HTTP helper with retry + rate-limit handling
    # ------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        retries: int = MAX_RETRIES,
        backoff: float = INITIAL_BACKOFF,
    ) -> Any:
        """Issue an HTTP request with exponential-backoff retry.

        Returns the parsed JSON response body.
        """
        client = await self._ensure_http()
        last_exc: Optional[Exception] = None

        for attempt in range(1, retries + 1):
            try:
                resp = await client.request(method, url, params=params)

                if resp.status_code == 429:
                    retry_after = float(resp.headers.get("Retry-After", backoff))
                    logger.warning(
                        "Rate limited by %s (attempt %d/%d). Sleeping %.1fs",
                        url, attempt, retries, retry_after,
                    )
                    await asyncio.sleep(retry_after)
                    backoff *= 2
                    continue

                resp.raise_for_status()
                return resp.json()

            except httpx.HTTPStatusError as exc:
                last_exc = exc
                if exc.response.status_code == 429:
                    await asyncio.sleep(backoff)
                    backoff *= 2
                    continue
                # Non-retryable HTTP error
                logger.error("HTTP %s %s failed: %s", method, url, exc)
                raise

            except (httpx.ConnectError, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout) as exc:
                last_exc = exc
                logger.warning(
                    "Transient error on %s (attempt %d/%d): %s",
                    url, attempt, retries, exc,
                )
                if attempt < retries:
                    await asyncio.sleep(backoff)
                    backoff *= 2

        raise last_exc or RuntimeError(f"Request to {url} failed after {retries} retries")

    # ==================================================================
    # Gamma API  –  market listings
    # ==================================================================

    async def get_markets(
        self,
        limit: int = PAGE_SIZE,
        offset: int = 0,
        active: Optional[bool] = None,
        closed: Optional[bool] = None,
        order: Optional[str] = None,
        ascending: Optional[bool] = None,
    ) -> list[dict[str, Any]]:
        """Fetch a single page of markets from the Gamma API.

        Parameters
        ----------
        limit     : page size (max 100)
        offset    : pagination offset
        active    : if True, only active markets
        closed    : if False, exclude closed markets
        order     : field to sort by (e.g. "volume24hr", "liquidity")
        ascending : sort direction (False = descending)
        """
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if active is not None:
            params["active"] = str(active).lower()
        if closed is not None:
            params["closed"] = str(closed).lower()
        if order is not None:
            params["order"] = order
        if ascending is not None:
            params["ascending"] = str(ascending).lower()

        data = await self._request("GET", f"{GAMMA_API_BASE}/markets", params=params)
        if isinstance(data, list):
            return data
        # Some responses may be wrapped in a dict
        return data if isinstance(data, list) else data.get("data", data.get("markets", []))

    async def get_all_active_markets(self, max_markets: int = 0) -> list[dict[str, Any]]:
        """Auto-paginate to retrieve active, non-closed markets.

        Parameters
        ----------
        max_markets : int
            Maximum number of markets to fetch (0 = all). When set,
            markets are sorted by volume24hr descending so the most
            liquid markets are fetched first.
        """
        all_markets: list[dict[str, Any]] = []
        offset = 0
        # Sort by volume when limiting so we get the best markets first
        use_order = "volume24hr" if max_markets > 0 else None
        use_ascending = False if max_markets > 0 else None

        while True:
            page = await self.get_markets(
                limit=PAGE_SIZE,
                offset=offset,
                active=True,
                closed=False,
                order=use_order,
                ascending=use_ascending,
            )
            if not page:
                break
            all_markets.extend(page)
            if len(page) < PAGE_SIZE:
                break
            if max_markets > 0 and len(all_markets) >= max_markets:
                all_markets = all_markets[:max_markets]
                break
            offset += PAGE_SIZE
            # Small pause between pages to be polite
            await asyncio.sleep(0.1)

        logger.info("Fetched %d active markets from Gamma API", len(all_markets))
        return all_markets

    # ==================================================================
    # CLOB API  –  order books (via py_clob_client, run in thread)
    # ==================================================================

    async def get_order_book(self, token_id: str) -> dict[str, Any]:
        """Fetch the full order book for a single token.

        The synchronous ``ClobClient.get_order_book`` call is wrapped with
        ``asyncio.to_thread`` so it never blocks the event loop.

        Returns a dict with keys ``bids``, ``asks``, ``market``, ``asset_id``, etc.
        """
        clob = self._get_clob_client()

        def _fetch() -> Any:
            return clob.get_order_book(token_id)

        book = await asyncio.to_thread(_fetch)
        return _order_book_to_dict(book)

    async def get_order_books_batch(self, token_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Fetch order books for multiple tokens concurrently.

        Returns a mapping ``{token_id: order_book_dict}``.
        """
        if not token_ids:
            return {}

        clob = self._get_clob_client()

        # py_clob_client supports batch via get_order_books([BookParams(...)])
        try:
            from py_clob_client.clob_types import BookParams

            params = [BookParams(token_id=tid) for tid in token_ids]

            def _fetch_batch() -> list[Any]:
                return clob.get_order_books(params)

            books = await asyncio.to_thread(_fetch_batch)
            result: dict[str, dict[str, Any]] = {}
            for book in books:
                book_dict = _order_book_to_dict(book)
                asset_id = book_dict.get("asset_id", "")
                if asset_id:
                    result[asset_id] = book_dict
            return result

        except Exception:
            # Fallback: fetch individually with concurrency limiter
            logger.warning("Batch order book fetch failed, falling back to individual fetches")
            sem = asyncio.Semaphore(5)

            async def _single(tid: str) -> tuple[str, dict[str, Any]]:
                async with sem:
                    ob = await self.get_order_book(tid)
                    return (tid, ob)

            pairs = await asyncio.gather(*[_single(t) for t in token_ids], return_exceptions=True)
            return {
                tid: ob
                for tid, ob in pairs  # type: ignore[misc]
                if not isinstance(ob, BaseException) and isinstance(tid, str)
            }

    async def get_price(self, token_id: str, side: str = "BUY") -> float:
        """Best price for a token on the given side (BUY or SELL)."""
        clob = self._get_clob_client()

        def _fetch() -> Any:
            return clob.get_price(token_id, side)

        raw = await asyncio.to_thread(_fetch)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return 0.0

    async def get_midpoint(self, token_id: str) -> float:
        """Midpoint price for a token."""
        clob = self._get_clob_client()

        def _fetch() -> Any:
            return clob.get_midpoint(token_id)

        raw = await asyncio.to_thread(_fetch)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return 0.0

    # ==================================================================
    # Data API  –  price history
    # ==================================================================

    async def get_price_history(
        self,
        token_id: str,
        interval: str = "1d",
    ) -> list[dict[str, Any]]:
        """Fetch historical price data for a token.

        Parameters
        ----------
        token_id : CLOB token ID
        interval : time bucket – ``1m``, ``5m``, ``1h``, ``1d``, etc.
        """
        params = {"market": token_id, "interval": interval}
        data = await self._request("GET", f"{DATA_API_BASE}/prices", params=params)
        if isinstance(data, list):
            return data
        return data.get("history", [])


# ---------------------------------------------------------------------------
# Utility: convert py_clob_client OrderBookSummary -> plain dict
# ---------------------------------------------------------------------------

def _order_book_to_dict(book: Any) -> dict[str, Any]:
    """Normalise an ``OrderBookSummary`` (or dict) into a plain dict.

    Works whether *book* is a dataclass-like object with attributes or
    already a plain dict (e.g. from JSON).
    """
    if isinstance(book, dict):
        return book

    result: dict[str, Any] = {}
    for key in ("market", "asset_id", "timestamp", "hash",
                "min_order_size", "neg_risk", "tick_size", "last_trade_price"):
        val = getattr(book, key, None)
        if val is not None:
            result[key] = val

    # Bids / asks – each is a list of OrderSummary with .price / .size
    for side_key in ("bids", "asks"):
        raw_levels = getattr(book, side_key, None) or []
        levels: list[dict[str, str]] = []
        for lvl in raw_levels:
            if isinstance(lvl, dict):
                levels.append(lvl)
            else:
                levels.append({
                    "price": str(getattr(lvl, "price", "0")),
                    "size": str(getattr(lvl, "size", "0")),
                })
        result[side_key] = levels

    return result
