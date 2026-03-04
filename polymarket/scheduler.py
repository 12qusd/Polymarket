"""Scanner scheduler – periodically refreshes market data from Polymarket.

Uses APScheduler to run ``full_refresh`` on a configurable interval
(default 60 s).  Each refresh:

1. Fetches all active markets from the Gamma API.
2. Fetches order books for every token via the CLOB API.
3. Normalises markets into ``NormalizedMarket`` objects.
4. Upserts market rows and inserts price ticks into SQLite.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from polymarket.client import PolymarketClient
from polymarket.config import Config, DEFAULT_CONFIG
from polymarket.database import get_connection, init_db, upsert_market, insert_price_tick
from polymarket.models import NormalizedMarket
from polymarket.normalizer import normalize_markets_batch

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Refresh statistics
# ---------------------------------------------------------------------------

@dataclass
class RefreshStats:
    """Metrics from a single ``full_refresh`` cycle."""
    started_at: datetime = field(default_factory=datetime.utcnow)
    finished_at: Optional[datetime] = None
    markets_fetched: int = 0
    markets_normalised: int = 0
    order_books_fetched: int = 0
    price_ticks_inserted: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def duration_seconds(self) -> float:
        if self.finished_at is None:
            return 0.0
        return (self.finished_at - self.started_at).total_seconds()


# ---------------------------------------------------------------------------
# MarketScanner
# ---------------------------------------------------------------------------

class MarketScanner:
    """Periodically scans Polymarket for fresh market + order-book data.

    Parameters
    ----------
    config : Config, optional
        System configuration (scan interval, proxy, DB path, ...).
    client : PolymarketClient, optional
        Pre-built API client.  One is created automatically if omitted.
    """

    def __init__(
        self,
        config: Optional[Config] = None,
        client: Optional[PolymarketClient] = None,
    ) -> None:
        self.config = config or DEFAULT_CONFIG
        self.client = client or PolymarketClient(self.config)
        self._scheduler: Optional[AsyncIOScheduler] = None
        self._running = False

        # Keep a rolling window of the last N refresh stats
        self.history: list[RefreshStats] = []
        self._max_history = 100

        # Latest normalised snapshot (useful for downstream consumers)
        self.latest_markets: list[NormalizedMarket] = []

    # ------------------------------------------------------------------
    # Full refresh
    # ------------------------------------------------------------------

    async def full_refresh(self) -> RefreshStats:
        """Execute one complete market data refresh cycle.

        Returns
        -------
        RefreshStats
            Metrics about the refresh (timing, counts, errors).
        """
        stats = RefreshStats()
        logger.info("Starting full market refresh")

        try:
            # 1. Fetch top markets from the Gamma API (sorted by volume)
            max_ob = self.config.max_orderbook_markets
            raw_markets = await self.client.get_all_active_markets(max_markets=max_ob)
            stats.markets_fetched = len(raw_markets)
            logger.info("Fetched %d top active markets (by volume)", stats.markets_fetched)

            # 2. Collect token IDs from these markets
            all_token_ids: list[str] = []
            for mkt in raw_markets:
                clob_ids = mkt.get("clobTokenIds", mkt.get("clob_token_ids", ""))
                if isinstance(clob_ids, str):
                    try:
                        import json as _json
                        parsed = _json.loads(clob_ids)
                        if isinstance(parsed, list):
                            all_token_ids.extend(str(t) for t in parsed)
                    except Exception:
                        if clob_ids:
                            all_token_ids.append(clob_ids)
                elif isinstance(clob_ids, list):
                    all_token_ids.extend(str(t) for t in clob_ids)

            # Deduplicate
            unique_tokens = list(dict.fromkeys(all_token_ids))
            logger.info(
                "Fetching order books for %d tokens from %d markets",
                len(unique_tokens), len(raw_markets),
            )

            # 3. Fetch order books in concurrent batches for speed
            order_books_map: dict[str, dict[str, Any]] = {}
            batch_size = 20
            concurrent_batches = 3  # run 3 batches concurrently

            async def _fetch_batch(batch: list[str]) -> dict[str, dict[str, Any]]:
                return await self.client.get_order_books_batch(batch)

            # Split into batches
            all_batches = [
                unique_tokens[i : i + batch_size]
                for i in range(0, len(unique_tokens), batch_size)
            ]

            # Process in groups of concurrent_batches
            for group_start in range(0, len(all_batches), concurrent_batches):
                group = all_batches[group_start : group_start + concurrent_batches]
                tasks = [_fetch_batch(batch) for batch in group]
                results = await asyncio.gather(*tasks, return_exceptions=True)

                for idx, result in enumerate(results):
                    batch_idx = group_start + idx
                    if isinstance(result, Exception):
                        msg = f"Order book batch {batch_idx} failed: {result}"
                        logger.warning(msg)
                        stats.errors.append(msg)
                    else:
                        order_books_map.update(result)
                        stats.order_books_fetched += len(result)

                # Brief throttle between groups
                if group_start + concurrent_batches < len(all_batches):
                    await asyncio.sleep(0.1)

            logger.info("Fetched %d order books", stats.order_books_fetched)

            # 4. Normalise
            normalised = normalize_markets_batch(raw_markets, order_books_map)
            stats.markets_normalised = len(normalised)
            self.latest_markets = normalised
            logger.info("Normalised %d markets", stats.markets_normalised)

            # 5. Persist to SQLite
            init_db()
            with get_connection() as conn:
                for mkt in normalised:
                    try:
                        upsert_market(conn, _market_to_db_dict(mkt))

                        # Insert price ticks for each outcome
                        for outcome in mkt.outcomes:
                            if outcome.best_bid > 0 or outcome.best_ask > 0:
                                insert_price_tick(
                                    conn,
                                    token_id=outcome.token_id,
                                    market_id=mkt.market_id,
                                    best_bid=outcome.best_bid or None,
                                    best_ask=outcome.best_ask or None,
                                    mid_price=outcome.mid_price or None,
                                )
                                stats.price_ticks_inserted += 1
                    except Exception as exc:
                        msg = f"DB upsert failed for {mkt.market_id}: {exc}"
                        logger.warning(msg)
                        stats.errors.append(msg)

            logger.info(
                "Persisted %d markets, %d price ticks to SQLite",
                stats.markets_normalised,
                stats.price_ticks_inserted,
            )

        except Exception as exc:
            msg = f"Full refresh failed: {exc}"
            logger.error(msg, exc_info=True)
            stats.errors.append(msg)

        stats.finished_at = datetime.utcnow()
        self.history.append(stats)
        if len(self.history) > self._max_history:
            self.history = self.history[-self._max_history:]

        logger.info(
            "Refresh complete in %.1fs – %d markets, %d errors",
            stats.duration_seconds,
            stats.markets_normalised,
            len(stats.errors),
        )
        return stats

    # ------------------------------------------------------------------
    # Non-stale markets accessor
    # ------------------------------------------------------------------

    def get_fresh_markets(self) -> list[NormalizedMarket]:
        """Return only markets whose data is not stale (< 5 min old).

        Stale markets (``last_updated`` > 5 minutes ago) are excluded
        from arb calculations.
        """
        return [m for m in self.latest_markets if not m.is_stale]

    # ------------------------------------------------------------------
    # Scheduler lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Start the APScheduler with the configured refresh interval.

        The first refresh runs immediately (``next_run_time=now``).
        """
        if self._running:
            logger.warning("Scanner is already running")
            return

        self._scheduler = AsyncIOScheduler()
        self._scheduler.add_job(
            self.full_refresh,
            trigger=IntervalTrigger(seconds=self.config.scan_interval_seconds),
            id="full_market_refresh",
            name="Full Polymarket market refresh",
            replace_existing=True,
            max_instances=1,
            next_run_time=datetime.utcnow(),  # run immediately on start
        )
        self._scheduler.start()
        self._running = True
        logger.info(
            "MarketScanner started – refreshing every %ds",
            self.config.scan_interval_seconds,
        )

    def stop(self) -> None:
        """Gracefully shut down the scheduler."""
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None
        self._running = False
        logger.info("MarketScanner stopped")

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def last_stats(self) -> Optional[RefreshStats]:
        return self.history[-1] if self.history else None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _market_to_db_dict(mkt: NormalizedMarket) -> dict[str, Any]:
    """Serialise a ``NormalizedMarket`` into the dict shape expected by
    ``database.upsert_market``."""
    outcomes_data: list[dict[str, Any]] = []
    for o in mkt.outcomes:
        outcomes_data.append({
            "token_id": o.token_id,
            "label": o.label,
            "last_price": o.last_price,
            "best_bid": o.best_bid,
            "best_ask": o.best_ask,
        })

    return {
        "market_id": mkt.market_id,
        "condition_id": mkt.condition_id,
        "question": mkt.question,
        "category": mkt.category,
        "outcomes": outcomes_data,
        "end_date": mkt.end_date.isoformat() if mkt.end_date else None,
        "volume_24h": mkt.volume_24h,
        "liquidity": mkt.liquidity,
        "tags": mkt.tags,
        "resolution_source": mkt.resolution_source,
        "neg_risk": mkt.neg_risk,
        "last_updated": mkt.last_updated.isoformat() if mkt.last_updated else datetime.utcnow().isoformat(),
    }
