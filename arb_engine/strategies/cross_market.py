"""Strategy 2B: Cross-Market Arbitrage.

Finds pairs of markets that ask the *same or closely related* question
on Polymarket.  When two markets track the same underlying event but
are priced differently, buying YES on the cheaper one and NO on the
more expensive one (or vice-versa) locks in a risk-free profit.

Market similarity is detected via:
1. TF-IDF cosine similarity on the market question text.
2. Tag-based correlation (shared category + entity tags).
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
    CrossMarketArb,
    NormalizedMarket,
    Outcome,
    Side,
    StrategyType,
    POLYMARKET_TAKER_FEE_PCT,
)
from arb_engine.roi import calculate_arb_metrics

# ---------------------------------------------------------------------------
# Lazy import for sklearn -- keep it optional at module level so the rest of
# the system doesn't hard-fail if sklearn isn't installed.
# ---------------------------------------------------------------------------

_tfidf_vectorizer = None  # cached singleton


def _get_tfidf():
    """Lazy-load sklearn TF-IDF vectorizer."""
    global _tfidf_vectorizer
    if _tfidf_vectorizer is None:
        from sklearn.feature_extraction.text import TfidfVectorizer
        _tfidf_vectorizer = TfidfVectorizer(
            stop_words="english",
            max_features=5000,
            ngram_range=(1, 2),
        )
    return _tfidf_vectorizer


def _cosine_similarity_pair(vec_a, vec_b) -> float:
    """Cosine similarity between two sparse vectors."""
    from sklearn.metrics.pairwise import cosine_similarity as cs
    return float(cs(vec_a, vec_b)[0, 0])


# ---------------------------------------------------------------------------
# Text normalisation helpers
# ---------------------------------------------------------------------------

_NOISE_RE = re.compile(r"[^a-z0-9\s]")

_TEMPORAL_PHRASE_RE = re.compile(
    r"(?:before|by|in|through|end\s+of)\s+(?:the\s+)?"
    r"(?:january|february|march|april|may|june|july|august|september|"
    r"october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)"
    r"(?:\s+\d{1,2}(?:st|nd|rd|th)?)?"
    r"(?:\s*,?\s*\d{4})?",
    re.IGNORECASE,
)

_DATE_NUM_RE = re.compile(
    r"(?:before|by)\s+(?:the\s+)?"
    r"(?:january|february|march|april|may|june|july|august|september|"
    r"october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)"
    r"\s+\d{1,2}",
    re.IGNORECASE,
)


def _is_temporal_variant(q1: str, q2: str) -> bool:
    """Check if two questions are the same except for a date/deadline."""
    stripped1 = _TEMPORAL_PHRASE_RE.sub("__DATE__", q1.lower()).strip()
    stripped2 = _TEMPORAL_PHRASE_RE.sub("__DATE__", q2.lower()).strip()
    # Also normalize any standalone day numbers like "March 3" vs "March 6"
    stripped1 = _DATE_NUM_RE.sub("__DATE__", stripped1)
    stripped2 = _DATE_NUM_RE.sub("__DATE__", stripped2)
    # If after stripping dates they're identical, these are temporal variants
    if stripped1 == stripped2:
        return True
    # Also check high word overlap after stripping
    words1 = set(re.findall(r"[a-z]{3,}", stripped1))
    words2 = set(re.findall(r"[a-z]{3,}", stripped2))
    if words1 and words2:
        overlap = len(words1 & words2) / max(len(words1), len(words2))
        if "__DATE__" in stripped1 and "__DATE__" in stripped2 and overlap >= 0.8:
            return True
    return False


def _normalise_question(text: str) -> str:
    return _NOISE_RE.sub("", text.lower()).strip()


# ---------------------------------------------------------------------------
# Similarity detection
# ---------------------------------------------------------------------------


def compute_similarity_matrix(
    markets: list[NormalizedMarket],
    min_similarity: float = 0.7,
) -> list[tuple[int, int, float]]:
    """Return (i, j, score) tuples for market pairs above the threshold.

    Uses TF-IDF on market question text.  Also gives a bonus for
    matching category and overlapping tags.
    """
    if len(markets) < 2:
        return []

    questions = [_normalise_question(m.question) for m in markets]

    tfidf = _get_tfidf()
    try:
        matrix = tfidf.fit_transform(questions)
    except ValueError:
        # All questions are empty / identical after normalisation
        return []

    pairs: list[tuple[int, int, float]] = []
    for i, j in combinations(range(len(markets)), 2):
        text_sim = _cosine_similarity_pair(matrix[i], matrix[j])

        # Tag bonus: shared category or overlapping tags
        tag_bonus = 0.0
        if (
            markets[i].category
            and markets[j].category
            and markets[i].category == markets[j].category
        ):
            tag_bonus += 0.05

        tags_i = set(t.lower() for t in markets[i].tags)
        tags_j = set(t.lower() for t in markets[j].tags)
        if tags_i and tags_j:
            overlap = len(tags_i & tags_j) / max(len(tags_i | tags_j), 1)
            tag_bonus += overlap * 0.10

        combined_score = min(text_sim + tag_bonus, 1.0)

        if combined_score >= min_similarity:
            pairs.append((i, j, combined_score))

    return pairs


def _build_outcome_mapping(
    market_a: NormalizedMarket,
    market_b: NormalizedMarket,
) -> dict[str, str]:
    """Best-effort mapping of outcome token_ids between two markets.

    For binary markets the mapping is straightforward:
        YES_a -> YES_b, NO_a -> NO_b.
    For multi-outcome we match by label similarity.
    """
    mapping: dict[str, str] = {}

    labels_a = {o.label.lower().strip(): o for o in market_a.outcomes}
    labels_b = {o.label.lower().strip(): o for o in market_b.outcomes}

    # Direct label matches first
    for label, oa in labels_a.items():
        if label in labels_b:
            mapping[oa.token_id] = labels_b[label].token_id

    # For binary markets with typical Yes/No labels this should cover it.
    # Fuzzy matching for remainders is a future enhancement.
    return mapping


def _generate_id(market_a_id: str, market_b_id: str) -> str:
    ids = sorted([market_a_id, market_b_id])
    raw = f"cross_{ids[0]}_{ids[1]}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _find_cross_arb_for_pair(
    market_a: NormalizedMarket,
    market_b: NormalizedMarket,
    similarity_score: float,
    fee_rate: float,
    min_profit_pct: float,
) -> Optional[CrossMarketArb]:
    """Check a matched pair for an exploitable price discrepancy.

    For binary markets the logic is:
        Buy YES on whichever market has the lower ask, and buy NO on
        the other market.  If total cost < 1.0 minus fees, it is an arb.

    Returns None when no arb exists.
    """
    # Reject temporal variants — markets that differ only by deadline
    if _is_temporal_variant(market_a.question, market_b.question):
        return None

    if not market_a.is_binary or not market_b.is_binary:
        # Multi-outcome cross-market is possible but more complex;
        # implemented only for binary in this version.
        return None

    # Identify YES / NO outcomes by label
    def _get_yes_no(mkt: NormalizedMarket):
        yes_out = no_out = None
        for o in mkt.outcomes:
            lbl = o.label.lower().strip()
            if lbl in ("yes", "y"):
                yes_out = o
            elif lbl in ("no", "n"):
                no_out = o
        return yes_out, no_out

    yes_a, no_a = _get_yes_no(market_a)
    yes_b, no_b = _get_yes_no(market_b)

    if not all([yes_a, no_a, yes_b, no_b]):
        return None

    # Strategy: buy YES on cheaper market + buy NO on other market
    # We try both directions and pick the better one.

    best_opp: Optional[CrossMarketArb] = None

    for buy_yes_mkt, buy_no_mkt, y_out, n_out in [
        (market_a, market_b, yes_a, no_b),
        (market_b, market_a, yes_b, no_a),
    ]:
        ask_yes = y_out.best_ask
        ask_no = n_out.best_ask

        if ask_yes <= 0 or ask_no <= 0:
            continue

        cost_to_enter = ask_yes + ask_no
        guaranteed_payout = 1.0
        fees = cost_to_enter * fee_rate
        gross_spread = guaranteed_payout - cost_to_enter
        net_spread = gross_spread - fees

        if net_spread <= 0:
            continue

        simple_roi_pct = (net_spread / cost_to_enter) * 100.0
        if simple_roi_pct < min_profit_pct:
            continue

        days = min(buy_yes_mkt.days_to_resolution, buy_no_mkt.days_to_resolution)
        metrics = calculate_arb_metrics(cost_to_enter, guaranteed_payout, days, fees)

        legs = [
            ArbLeg(
                market=buy_yes_mkt,
                outcome=y_out,
                side=Side.BUY,
                target_price=ask_yes,
                size=1.0,
            ),
            ArbLeg(
                market=buy_no_mkt,
                outcome=n_out,
                side=Side.BUY,
                target_price=ask_no,
                size=1.0,
            ),
        ]

        opp_id = _generate_id(market_a.market_id, market_b.market_id)
        outcome_mapping = _build_outcome_mapping(market_a, market_b)

        # Max executable size: thinnest book across legs
        max_sizes = []
        for leg in legs:
            depth = leg.outcome.ask_depth
            if depth:
                max_sizes.append(sum(lvl.size for lvl in depth))
            else:
                max_sizes.append(100.0)
        max_exec = min(max_sizes) if max_sizes else 0.0

        opp = CrossMarketArb(
            id=opp_id,
            strategy=StrategyType.CROSS_MARKET,
            legs=legs,
            cost_to_enter=cost_to_enter,
            guaranteed_payout=guaranteed_payout,
            gross_spread=gross_spread,
            fees=fees,
            net_spread=net_spread,
            max_executable_size=max_exec,
            days_to_resolution=days,
            annualized_roi=metrics["annualized_roi"],
            simple_roi=metrics["net_profit_per_dollar"],
            description=(
                f"Cross-market arb: buy YES on '{buy_yes_mkt.question}' "
                f"@ {ask_yes:.4f} + buy NO on '{buy_no_mkt.question}' "
                f"@ {ask_no:.4f}. Net spread {net_spread:.4f} "
                f"(similarity {similarity_score:.2f})."
            ),
            detected_at=datetime.utcnow(),
            metadata={
                "similarity_score": similarity_score,
                "buy_yes_market": buy_yes_mkt.market_id,
                "buy_no_market": buy_no_mkt.market_id,
            },
            market_a_id=market_a.market_id,
            market_b_id=market_b.market_id,
            outcome_mapping=outcome_mapping,
            similarity_score=similarity_score,
        )

        if best_opp is None or opp.annualized_roi > best_opp.annualized_roi:
            best_opp = opp

    return best_opp


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def detect_cross_market_arbs(
    markets: list[NormalizedMarket],
    min_profit_pct: float = 0.5,
    min_similarity: float = 0.7,
) -> list[CrossMarketArb]:
    """Scan markets for cross-market arbitrage opportunities.

    Args:
        markets: All normalized markets to compare.
        min_profit_pct: Minimum net profit percentage after fees.
        min_similarity: TF-IDF cosine similarity threshold for
            considering two markets as covering the same event.

    Returns:
        List of CrossMarketArb objects for qualifying pairs.
    """
    if len(markets) < 2:
        return []

    fee_rate = POLYMARKET_TAKER_FEE_PCT / 100.0

    # Compute similarity pairs
    similar_pairs = compute_similarity_matrix(markets, min_similarity)

    opportunities: list[CrossMarketArb] = []

    for i, j, score in similar_pairs:
        opp = _find_cross_arb_for_pair(
            markets[i],
            markets[j],
            similarity_score=score,
            fee_rate=fee_rate,
            min_profit_pct=min_profit_pct,
        )
        if opp is not None:
            opportunities.append(opp)

    return opportunities
