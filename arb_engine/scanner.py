"""Main arbitrage scanner orchestrator.

Runs all five strategies, deduplicates, applies feasibility checks,
and returns a sorted list of actionable opportunities.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Optional

from polymarket.config import Config
from polymarket.database import get_connection
from polymarket.models import ArbOpportunity, NormalizedMarket

from arb_engine.feasibility import full_feasibility_check
from arb_engine.roi import filter_by_time_adjusted_roi
from arb_engine.strategies.intra_market import detect_intra_market_arbs
from arb_engine.strategies.cross_market import detect_cross_market_arbs
from arb_engine.strategies.complementary import detect_complementary_arbs
from arb_engine.strategies.multi_outcome import detect_multi_outcome_arbs
from arb_engine.strategies.calendar import detect_calendar_arbs

logger = logging.getLogger(__name__)


class ArbScanner:
    """Orchestrates all arbitrage detection strategies.

    Usage::

        scanner = ArbScanner()
        config = Config()
        opps = scanner.scan_all(markets, config)
    """

    def __init__(self, skip_feasibility: bool = False):
        """
        Args:
            skip_feasibility: If True, skip feasibility checks (useful
                for backtesting where order-book data may be absent).
        """
        self.skip_feasibility = skip_feasibility

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def scan_all(
        self,
        markets: list[NormalizedMarket],
        config: Config,
    ) -> list[ArbOpportunity]:
        """Run all strategies and return combined, deduplicated, sorted results.

        Args:
            markets: Current normalized market snapshots.
            config: System configuration (provides min_profit_pct, etc.).

        Returns:
            List of ArbOpportunity sorted by annualized_roi descending,
            filtered by config.min_profit_pct.
        """
        min_pct = config.min_profit_pct
        all_opps: list[ArbOpportunity] = []

        # --- Pre-filter: remove expired markets ---
        now = datetime.utcnow()
        before = len(markets)
        markets = [m for m in markets if m.end_date is None or m.end_date > now]
        if len(markets) < before:
            logger.info("Filtered out %d expired markets", before - len(markets))

        # --- Strategy 2A: Intra-market overround ---
        try:
            intra = detect_intra_market_arbs(markets, min_profit_pct=min_pct)
            logger.info("Strategy 2A found %d intra-market opportunities", len(intra))
            all_opps.extend(intra)
        except Exception:
            logger.exception("Strategy 2A (intra-market) failed")

        # --- Strategy 2B: Cross-market ---
        try:
            cross = detect_cross_market_arbs(markets, min_profit_pct=min_pct)
            logger.info("Strategy 2B found %d cross-market opportunities", len(cross))
            all_opps.extend(cross)
        except Exception:
            logger.exception("Strategy 2B (cross-market) failed")

        # --- Strategy 2C: Complementary events ---
        try:
            comp = detect_complementary_arbs(markets, min_profit_pct=min_pct)
            logger.info("Strategy 2C found %d complementary opportunities", len(comp))
            all_opps.extend(comp)
        except Exception:
            logger.exception("Strategy 2C (complementary) failed")

        # --- Strategy 2D: Multi-outcome completeness ---
        try:
            multi = detect_multi_outcome_arbs(markets, min_profit_pct=min_pct)
            logger.info("Strategy 2D found %d multi-outcome opportunities", len(multi))
            all_opps.extend(multi)
        except Exception:
            logger.exception("Strategy 2D (multi-outcome) failed")

        # --- Strategy 2E: Calendar / time-decay ---
        try:
            cal = detect_calendar_arbs(markets, min_profit_pct=min_pct)
            logger.info("Strategy 2E found %d calendar opportunities", len(cal))
            all_opps.extend(cal)
        except Exception:
            logger.exception("Strategy 2E (calendar) failed")

        # --- Deduplicate ---
        all_opps = self._deduplicate(all_opps)
        logger.info("After dedup: %d opportunities", len(all_opps))

        # --- Filter quarantined market pairs ---
        all_opps = self._filter_quarantined(all_opps)
        logger.info("After quarantine filter: %d opportunities", len(all_opps))

        # --- Time-adjusted ROI filter (before feasibility to reduce work) ---
        all_opps = filter_by_time_adjusted_roi(
            all_opps,
            min_annualized_roi=config.min_annualized_roi,
            max_resolution_days=config.max_resolution_days,
        )
        logger.info("After time-adjusted ROI filter: %d opportunities", len(all_opps))

        # --- Feasibility checks ---
        if not self.skip_feasibility:
            all_opps = self._apply_feasibility(all_opps)
            logger.info("After feasibility: %d opportunities", len(all_opps))

        # --- Filter by min profit ---
        all_opps = [
            opp for opp in all_opps
            if (opp.simple_roi * 100.0) >= min_pct
        ]

        # --- Sort by annualized ROI descending ---
        all_opps.sort(key=lambda o: o.annualized_roi, reverse=True)

        logger.info("Final scan result: %d actionable opportunities", len(all_opps))
        return all_opps

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _filter_quarantined(opps: list[ArbOpportunity]) -> list[ArbOpportunity]:
        """Remove opportunities whose market pairs have been quarantined by AI analysis."""
        try:
            with get_connection() as conn:
                active = conn.execute(
                    "SELECT market_ids_json FROM opportunity_quarantine WHERE expires_at > datetime('now')"
                ).fetchall()
            quarantined_pairs = {row["market_ids_json"] for row in active}
        except Exception:
            return opps  # fail open

        if not quarantined_pairs:
            return opps

        result = []
        for opp in opps:
            market_ids = sorted({leg.market.market_id for leg in opp.legs})
            pair_key = json.dumps(market_ids)
            if pair_key in quarantined_pairs:
                logger.info("Skipping quarantined opportunity %s (markets: %s)", opp.id, pair_key)
                continue
            result.append(opp)
        return result

    @staticmethod
    def _deduplicate(opps: list[ArbOpportunity]) -> list[ArbOpportunity]:
        """Remove duplicate opportunities that reference the same markets/tokens.

        Two dedup criteria:
        1. Same opportunity ID (deterministic hash) -> keep first.
        2. Overlapping token sets -> keep the one with the higher ROI.
        """
        # First pass: deduplicate by ID
        seen_ids: dict[str, ArbOpportunity] = {}
        for opp in opps:
            if opp.id not in seen_ids:
                seen_ids[opp.id] = opp
            else:
                # Keep the one with higher annualized_roi
                if opp.annualized_roi > seen_ids[opp.id].annualized_roi:
                    seen_ids[opp.id] = opp

        unique = list(seen_ids.values())

        # Second pass: remove opportunities with overlapping token sets.
        # If two different strategies flag the same tokens, keep the better one.
        claimed_tokens: set[str] = set()
        result: list[ArbOpportunity] = []

        # Process best opportunities first
        unique.sort(key=lambda o: o.annualized_roi, reverse=True)

        for opp in unique:
            tokens = set()
            for leg in opp.legs:
                tokens.add(leg.outcome.token_id)

            if tokens & claimed_tokens:
                # Overlapping tokens with an already-selected opportunity.
                # Skip this one (the selected one has higher ROI since we
                # process in descending order).
                continue

            claimed_tokens.update(tokens)
            result.append(opp)

        return result

    @staticmethod
    def _apply_feasibility(opps: list[ArbOpportunity]) -> list[ArbOpportunity]:
        """Run feasibility checks and filter out infeasible opportunities."""
        feasible: list[ArbOpportunity] = []
        for opp in opps:
            try:
                check = full_feasibility_check(opp)
                if check["feasible"]:
                    # Update max_executable_size with the feasibility-checked value
                    opp.max_executable_size = check["max_size"]
                    opp.metadata["feasibility"] = check
                    feasible.append(opp)
                else:
                    logger.debug(
                        "Opportunity %s infeasible: %s",
                        opp.id,
                        check["reason"],
                    )
            except Exception:
                logger.exception("Feasibility check failed for %s", opp.id)
        return feasible
