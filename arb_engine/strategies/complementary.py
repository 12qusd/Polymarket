"""Strategy 2C: Complementary Event Arbitrage.

Detects logical inconsistencies between *related but distinct* markets:

1. **Temporal ordering**: "Will X happen before July?" vs "Will X happen
   before December?"  -- The December variant must be priced >= the July
   variant because it encompasses a strictly larger time window.

2. **Subset / superset**: "Will Party A win the Senate?" should be priced
   >= "Will Party A win 51+ seats?" because winning 51+ seats is a
   *sufficient* condition for winning the Senate.

When prices violate these logical constraints we can buy the underpriced
side and sell (or buy NO on) the overpriced side.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Optional

from polymarket.models import (
    ArbLeg,
    ArbOpportunity,
    NormalizedMarket,
    Outcome,
    Side,
    StrategyType,
    POLYMARKET_TAKER_FEE_PCT,
)
from arb_engine.roi import calculate_arb_metrics

# ---------------------------------------------------------------------------
# Pattern detection helpers
# ---------------------------------------------------------------------------

# Matches temporal phrases like "before July", "by December 2025",
# "before Q3", "by end of 2026"
_MONTH_NAMES = [
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
]
_MONTH_ORDER = {m: i for i, m in enumerate(_MONTH_NAMES)}

_TEMPORAL_RE = re.compile(
    r"(?:before|by)\s+"
    r"(?:the\s+end\s+of\s+)?"
    r"("
    + "|".join(_MONTH_NAMES)
    + r")"
    r"(?:\s+\d{4})?",
    re.IGNORECASE,
)

# Matches numeric threshold phrases
_THRESHOLD_RE = re.compile(
    r"(?:at\s+least|more\s+than|over|above|>=?)\s*"
    r"(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)

# General numeric value in question
_NUMBER_RE = re.compile(r"(\d+(?:,\d{3})*(?:\.\d+)?)")


def _extract_month_index(question: str) -> Optional[int]:
    """Extract earliest temporal deadline month from question text."""
    m = _TEMPORAL_RE.search(question.lower())
    if m:
        month_str = m.group(1).lower()
        return _MONTH_ORDER.get(month_str)
    return None


def _extract_threshold(question: str) -> Optional[float]:
    """Extract a numeric threshold from the question text."""
    m = _THRESHOLD_RE.search(question)
    if m:
        return float(m.group(1).replace(",", ""))
    return None


def _questions_share_topic(q1: str, q2: str) -> bool:
    """Quick heuristic: do two questions share enough key words?"""
    words1 = set(re.findall(r"[a-z]{3,}", q1.lower()))
    words2 = set(re.findall(r"[a-z]{3,}", q2.lower()))
    # Remove very common stop words
    stop = {"will", "the", "and", "for", "that", "this", "with", "from", "have", "has"}
    words1 -= stop
    words2 -= stop
    if not words1 or not words2:
        return False
    overlap = len(words1 & words2) / min(len(words1), len(words2))
    return overlap >= 0.50


def _get_yes_outcome(mkt: NormalizedMarket) -> Optional[Outcome]:
    for o in mkt.outcomes:
        if o.label.lower().strip() in ("yes", "y"):
            return o
    return None


def _get_no_outcome(mkt: NormalizedMarket) -> Optional[Outcome]:
    for o in mkt.outcomes:
        if o.label.lower().strip() in ("no", "n"):
            return o
    return None


def _generate_id(m1_id: str, m2_id: str, kind: str) -> str:
    ids = sorted([m1_id, m2_id])
    raw = f"comp_{kind}_{ids[0]}_{ids[1]}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Temporal ordering detector
# ---------------------------------------------------------------------------


def _detect_temporal_violations(
    markets: list[NormalizedMarket],
    fee_rate: float,
    min_profit_pct: float,
) -> list[ArbOpportunity]:
    """Find markets where an earlier deadline is priced above a later one."""
    # Group markets by topic + temporal index
    temporal_markets: list[tuple[int, NormalizedMarket]] = []
    for mkt in markets:
        if not mkt.is_binary:
            continue
        month_idx = _extract_month_index(mkt.question)
        if month_idx is not None:
            temporal_markets.append((month_idx, mkt))

    if len(temporal_markets) < 2:
        return []

    opps: list[ArbOpportunity] = []

    for i in range(len(temporal_markets)):
        for j in range(i + 1, len(temporal_markets)):
            month_i, mkt_i = temporal_markets[i]
            month_j, mkt_j = temporal_markets[j]

            if not _questions_share_topic(mkt_i.question, mkt_j.question):
                continue

            # Identify which is the earlier and later deadline
            if month_i < month_j:
                earlier_mkt, later_mkt = mkt_i, mkt_j
            elif month_j < month_i:
                earlier_mkt, later_mkt = mkt_j, mkt_i
            else:
                continue  # same month

            yes_earlier = _get_yes_outcome(earlier_mkt)
            yes_later = _get_yes_outcome(later_mkt)

            if not yes_earlier or not yes_later:
                continue
            if yes_earlier.best_ask <= 0 or yes_later.best_ask <= 0:
                continue

            # Violation: shorter-deadline YES is priced *higher* than
            # the longer-deadline YES.  The longer window should always
            # be >= shorter window.
            # We exploit this by: buy YES later (cheap) + buy NO earlier (cheap)
            # At resolution: if event happens before earlier date -> both pay.
            # If happens between earlier and later -> YES_later pays, NO_earlier pays.
            # If doesn't happen at all -> NO_earlier pays, YES_later loses but
            # we only claim the NO_earlier payout.
            #
            # Simpler formulation: the *ask* price of the earlier YES should be
            # <= the ask price of the later YES.  If earlier_ask > later_ask,
            # we can buy the later YES and sell/buy-NO the earlier.
            if yes_earlier.best_ask <= yes_later.best_ask:
                continue  # no violation

            no_earlier = _get_no_outcome(earlier_mkt)
            if not no_earlier or no_earlier.best_ask <= 0:
                continue

            # Trade: buy YES_later + buy NO_earlier
            cost_to_enter = yes_later.best_ask + no_earlier.best_ask
            guaranteed_payout = 1.0
            fees = cost_to_enter * fee_rate
            gross_spread = guaranteed_payout - cost_to_enter
            net_spread = gross_spread - fees

            if net_spread <= 0:
                continue

            simple_roi_pct = (net_spread / cost_to_enter) * 100.0
            if simple_roi_pct < min_profit_pct:
                continue

            days = min(earlier_mkt.days_to_resolution, later_mkt.days_to_resolution)
            metrics = calculate_arb_metrics(cost_to_enter, guaranteed_payout, days, fees)

            legs = [
                ArbLeg(
                    market=later_mkt,
                    outcome=yes_later,
                    side=Side.BUY,
                    target_price=yes_later.best_ask,
                    size=1.0,
                ),
                ArbLeg(
                    market=earlier_mkt,
                    outcome=no_earlier,
                    side=Side.BUY,
                    target_price=no_earlier.best_ask,
                    size=1.0,
                ),
            ]

            max_sizes = []
            for leg in legs:
                depth = leg.outcome.ask_depth
                if depth:
                    max_sizes.append(sum(lvl.size for lvl in depth))
                else:
                    max_sizes.append(100.0)

            opp = ArbOpportunity(
                id=_generate_id(earlier_mkt.market_id, later_mkt.market_id, "temporal"),
                strategy=StrategyType.COMPLEMENTARY,
                legs=legs,
                cost_to_enter=cost_to_enter,
                guaranteed_payout=guaranteed_payout,
                gross_spread=gross_spread,
                fees=fees,
                net_spread=net_spread,
                max_executable_size=min(max_sizes) if max_sizes else 0.0,
                days_to_resolution=days,
                annualized_roi=metrics["annualized_roi"],
                simple_roi=metrics["net_profit_per_dollar"],
                description=(
                    f"Temporal inconsistency: '{earlier_mkt.question}' YES "
                    f"@ {yes_earlier.best_ask:.4f} > '{later_mkt.question}' "
                    f"YES @ {yes_later.best_ask:.4f}. Buy later YES + earlier NO."
                ),
                detected_at=datetime.utcnow(),
                metadata={
                    "type": "temporal",
                    "earlier_market": earlier_mkt.market_id,
                    "later_market": later_mkt.market_id,
                },
            )
            opps.append(opp)

    return opps


# ---------------------------------------------------------------------------
# Subset / superset detector
# ---------------------------------------------------------------------------


def _detect_subset_violations(
    markets: list[NormalizedMarket],
    fee_rate: float,
    min_profit_pct: float,
) -> list[ArbOpportunity]:
    """Find markets where a subset event is priced above its superset."""
    # Look for pairs where one has a stricter threshold than the other
    threshold_markets: list[tuple[float, NormalizedMarket]] = []
    for mkt in markets:
        if not mkt.is_binary:
            continue
        thresh = _extract_threshold(mkt.question)
        if thresh is not None:
            threshold_markets.append((thresh, mkt))

    if len(threshold_markets) < 2:
        return []

    opps: list[ArbOpportunity] = []

    for i in range(len(threshold_markets)):
        for j in range(i + 1, len(threshold_markets)):
            thresh_i, mkt_i = threshold_markets[i]
            thresh_j, mkt_j = threshold_markets[j]

            if not _questions_share_topic(mkt_i.question, mkt_j.question):
                continue

            if thresh_i == thresh_j:
                continue

            # Higher threshold = stricter = subset
            if thresh_i > thresh_j:
                subset_mkt, superset_mkt = mkt_i, mkt_j
                subset_thresh, superset_thresh = thresh_i, thresh_j
            else:
                subset_mkt, superset_mkt = mkt_j, mkt_i
                subset_thresh, superset_thresh = thresh_j, thresh_i

            yes_subset = _get_yes_outcome(subset_mkt)
            yes_superset = _get_yes_outcome(superset_mkt)

            if not yes_subset or not yes_superset:
                continue
            if yes_subset.best_ask <= 0 or yes_superset.best_ask <= 0:
                continue

            # Violation: subset YES priced *higher* than superset YES.
            # The superset should always be >= the subset.
            if yes_subset.best_ask <= yes_superset.best_ask:
                continue

            no_subset = _get_no_outcome(subset_mkt)
            if not no_subset or no_subset.best_ask <= 0:
                continue

            # Buy superset YES + buy subset NO
            cost_to_enter = yes_superset.best_ask + no_subset.best_ask
            guaranteed_payout = 1.0
            fees = cost_to_enter * fee_rate
            gross_spread = guaranteed_payout - cost_to_enter
            net_spread = gross_spread - fees

            if net_spread <= 0:
                continue

            simple_roi_pct = (net_spread / cost_to_enter) * 100.0
            if simple_roi_pct < min_profit_pct:
                continue

            days = min(subset_mkt.days_to_resolution, superset_mkt.days_to_resolution)
            metrics = calculate_arb_metrics(cost_to_enter, guaranteed_payout, days, fees)

            legs = [
                ArbLeg(
                    market=superset_mkt,
                    outcome=yes_superset,
                    side=Side.BUY,
                    target_price=yes_superset.best_ask,
                    size=1.0,
                ),
                ArbLeg(
                    market=subset_mkt,
                    outcome=no_subset,
                    side=Side.BUY,
                    target_price=no_subset.best_ask,
                    size=1.0,
                ),
            ]

            max_sizes = []
            for leg in legs:
                depth = leg.outcome.ask_depth
                if depth:
                    max_sizes.append(sum(lvl.size for lvl in depth))
                else:
                    max_sizes.append(100.0)

            opp = ArbOpportunity(
                id=_generate_id(subset_mkt.market_id, superset_mkt.market_id, "subset"),
                strategy=StrategyType.COMPLEMENTARY,
                legs=legs,
                cost_to_enter=cost_to_enter,
                guaranteed_payout=guaranteed_payout,
                gross_spread=gross_spread,
                fees=fees,
                net_spread=net_spread,
                max_executable_size=min(max_sizes) if max_sizes else 0.0,
                days_to_resolution=days,
                annualized_roi=metrics["annualized_roi"],
                simple_roi=metrics["net_profit_per_dollar"],
                description=(
                    f"Subset inconsistency: '{subset_mkt.question}' YES "
                    f"(threshold {subset_thresh}) @ {yes_subset.best_ask:.4f} > "
                    f"'{superset_mkt.question}' YES (threshold {superset_thresh}) "
                    f"@ {yes_superset.best_ask:.4f}. Buy superset YES + subset NO."
                ),
                detected_at=datetime.utcnow(),
                metadata={
                    "type": "subset",
                    "subset_market": subset_mkt.market_id,
                    "superset_market": superset_mkt.market_id,
                    "subset_threshold": subset_thresh,
                    "superset_threshold": superset_thresh,
                },
            )
            opps.append(opp)

    return opps


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def detect_complementary_arbs(
    markets: list[NormalizedMarket],
    min_profit_pct: float = 0.5,
) -> list[ArbOpportunity]:
    """Scan for complementary-event arbitrage opportunities.

    Combines temporal ordering and subset/superset detectors.

    Args:
        markets: Normalized markets to analyse.
        min_profit_pct: Minimum net profit pct after fees.

    Returns:
        List of ArbOpportunity objects.
    """
    fee_rate = POLYMARKET_TAKER_FEE_PCT / 100.0

    opps: list[ArbOpportunity] = []
    opps.extend(_detect_temporal_violations(markets, fee_rate, min_profit_pct))
    opps.extend(_detect_subset_violations(markets, fee_rate, min_profit_pct))
    return opps
