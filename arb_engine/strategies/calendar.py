"""Strategy 2E: Calendar / Time-Decay Arbitrage.

Finds pairs of markets on the *same underlying* event but with different
time horizons.  A longer-dated market should always be priced at least as
high as a shorter-dated one for the same YES outcome, because having
more time can only increase the probability of the event occurring.

Example violation:
    "BTC > 100K by June"  YES @ $0.70
    "BTC > 100K by Dec"   YES @ $0.65
This is inconsistent -- the December window is strictly wider.

We exploit the violation by buying the underpriced longer-dated YES and
buying the overpriced shorter-dated NO.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from itertools import combinations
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
# Helpers for identifying related markets with different time horizons
# ---------------------------------------------------------------------------

_MONTH_NAMES = [
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
]
_MONTH_ORDER = {m: i for i, m in enumerate(_MONTH_NAMES)}
# Also support abbreviated forms
for _m in _MONTH_NAMES:
    _MONTH_ORDER[_m[:3]] = _MONTH_ORDER[_m]

_DATE_RE = re.compile(
    r"(?:before|by|in|through|end\s+of)\s+"
    r"(?:the\s+)?"
    r"("
    + "|".join(_MONTH_NAMES)
    + "|"
    + "|".join(m[:3] for m in _MONTH_NAMES)
    + r")"
    r"(?:\s+(\d{4}))?",
    re.IGNORECASE,
)

_YEAR_RE = re.compile(r"\b(20\d{2})\b")


def _extract_time_index(question: str) -> Optional[int]:
    """Extract a comparable time index from a market question.

    Returns an integer where larger values = later dates.
    Encoding: year * 12 + month_index (0-based).
    """
    text = question.lower()
    m = _DATE_RE.search(text)
    if not m:
        return None

    month_str = m.group(1).lower()
    month_idx = _MONTH_ORDER.get(month_str)
    if month_idx is None:
        return None

    year = 2026  # default if not specified
    if m.group(2):
        year = int(m.group(2))
    else:
        # Try to find a year elsewhere in the question
        ym = _YEAR_RE.search(text)
        if ym:
            year = int(ym.group(1))

    return year * 12 + month_idx


def _strip_temporal_phrase(question: str) -> str:
    """Remove the temporal phrase so we can compare the underlying topic."""
    text = _DATE_RE.sub("", question.lower())
    text = _YEAR_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _topic_similarity(q1: str, q2: str) -> float:
    """Word-overlap similarity after stripping temporal phrases."""
    t1 = _strip_temporal_phrase(q1)
    t2 = _strip_temporal_phrase(q2)

    words1 = set(re.findall(r"[a-z]{3,}", t1))
    words2 = set(re.findall(r"[a-z]{3,}", t2))

    stop = {"will", "the", "and", "for", "that", "this", "with", "from"}
    words1 -= stop
    words2 -= stop

    if not words1 or not words2:
        return 0.0

    overlap = len(words1 & words2)
    return overlap / max(len(words1), len(words2))


def _tag_overlap(mkt_a: NormalizedMarket, mkt_b: NormalizedMarket) -> float:
    """Fraction of shared tags between two markets."""
    tags_a = set(t.lower() for t in mkt_a.tags)
    tags_b = set(t.lower() for t in mkt_b.tags)
    if not tags_a or not tags_b:
        return 0.0
    return len(tags_a & tags_b) / max(len(tags_a | tags_b), 1)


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


def _generate_id(m1_id: str, m2_id: str) -> str:
    ids = sorted([m1_id, m2_id])
    raw = f"calendar_{ids[0]}_{ids[1]}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def detect_calendar_arbs(
    markets: list[NormalizedMarket],
    min_profit_pct: float = 0.5,
) -> list[ArbOpportunity]:
    """Scan for calendar/time-decay arbitrage between related markets.

    Args:
        markets: Normalized markets to scan.
        min_profit_pct: Minimum net profit pct after fees.

    Returns:
        List of ArbOpportunity objects.
    """
    fee_rate = POLYMARKET_TAKER_FEE_PCT / 100.0

    # Pre-filter: only binary markets with a temporal component
    temporal: list[tuple[int, NormalizedMarket]] = []
    for mkt in markets:
        if not mkt.is_binary:
            continue
        t_idx = _extract_time_index(mkt.question)
        if t_idx is not None:
            temporal.append((t_idx, mkt))

    if len(temporal) < 2:
        return []

    opportunities: list[ArbOpportunity] = []

    for (ti, mkt_i), (tj, mkt_j) in combinations(temporal, 2):
        if ti == tj:
            continue

        # Check topic similarity (question text + tags)
        text_sim = _topic_similarity(mkt_i.question, mkt_j.question)
        tag_sim = _tag_overlap(mkt_i, mkt_j)

        # Also boost if same category
        cat_bonus = 0.1 if (mkt_i.category and mkt_i.category == mkt_j.category) else 0.0

        combined_sim = text_sim + tag_sim * 0.3 + cat_bonus
        if combined_sim < 0.40:
            continue  # not related enough

        # Determine shorter vs longer dated
        if ti < tj:
            shorter_mkt, longer_mkt = mkt_i, mkt_j
        else:
            shorter_mkt, longer_mkt = mkt_j, mkt_i

        yes_shorter = _get_yes_outcome(shorter_mkt)
        yes_longer = _get_yes_outcome(longer_mkt)

        if not yes_shorter or not yes_longer:
            continue
        if yes_shorter.best_ask <= 0 or yes_longer.best_ask <= 0:
            continue

        # Violation: shorter-dated YES ask > longer-dated YES ask
        if yes_shorter.best_ask <= yes_longer.best_ask:
            continue  # correctly priced

        # Trade: buy longer YES (cheap) + buy shorter NO
        no_shorter = _get_no_outcome(shorter_mkt)
        if not no_shorter or no_shorter.best_ask <= 0:
            continue

        cost_to_enter = yes_longer.best_ask + no_shorter.best_ask
        guaranteed_payout = 1.0
        fees = cost_to_enter * fee_rate
        gross_spread = guaranteed_payout - cost_to_enter
        net_spread = gross_spread - fees

        if net_spread <= 0:
            continue

        simple_roi_pct = (net_spread / cost_to_enter) * 100.0
        if simple_roi_pct < min_profit_pct:
            continue

        days = min(shorter_mkt.days_to_resolution, longer_mkt.days_to_resolution)
        metrics = calculate_arb_metrics(cost_to_enter, guaranteed_payout, days, fees)

        legs = [
            ArbLeg(
                market=longer_mkt,
                outcome=yes_longer,
                side=Side.BUY,
                target_price=yes_longer.best_ask,
                size=1.0,
            ),
            ArbLeg(
                market=shorter_mkt,
                outcome=no_shorter,
                side=Side.BUY,
                target_price=no_shorter.best_ask,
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
            id=_generate_id(shorter_mkt.market_id, longer_mkt.market_id),
            strategy=StrategyType.CALENDAR,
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
                f"Calendar arb: '{shorter_mkt.question}' YES "
                f"@ {yes_shorter.best_ask:.4f} > "
                f"'{longer_mkt.question}' YES "
                f"@ {yes_longer.best_ask:.4f}. "
                f"Buy longer YES + shorter NO."
            ),
            detected_at=datetime.utcnow(),
            metadata={
                "shorter_market": shorter_mkt.market_id,
                "longer_market": longer_mkt.market_id,
                "topic_similarity": text_sim,
                "combined_similarity": combined_sim,
            },
        )
        opportunities.append(opp)

    return opportunities
