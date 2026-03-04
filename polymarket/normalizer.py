"""Market normalisation layer.

Converts raw Gamma-API / CLOB responses into ``NormalizedMarket`` objects
that the rest of the arbitrage system consumes.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Any, Optional

from polymarket.models import NormalizedMarket, Outcome, OrderLevel

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tag extraction patterns
# ---------------------------------------------------------------------------

# Named political / public figures
_PEOPLE_PATTERN = re.compile(
    r"\b("
    r"Trump|Biden|Harris|DeSantis|Haley|Ramaswamy|Pence|Newsom|"
    r"Obama|Clinton|Sanders|AOC|Ocasio-Cortez|RFK|Kennedy|"
    r"Musk|Bezos|Zuckerberg|Altman|SBF|CZ|Vitalik|Buterin|"
    r"Putin|Zelensky|Xi|Modi|Macron|Trudeau|Sunak|Starmer|"
    r"Netanyahu|MBS|Milei|Bolsonaro|"
    r"LeBron|Messi|Ronaldo|Mahomes|Ohtani|Djokovic|Nadal"
    r")\b",
    re.IGNORECASE,
)

# Years and quarters
_DATE_PATTERN = re.compile(
    r"\b(20[2-3]\d|Q[1-4])\b",
    re.IGNORECASE,
)

# Broad categories
_CATEGORY_KEYWORDS: dict[str, re.Pattern[str]] = {
    "election": re.compile(r"\b(election|vote|ballot|primary|nominee|candidate|poll)\b", re.I),
    "crypto": re.compile(r"\b(bitcoin|btc|ethereum|eth|crypto|token|defi|nft|solana|sol)\b", re.I),
    "sports": re.compile(r"\b(nba|nfl|mlb|nhl|fifa|premier league|super bowl|world cup|ufc|atp|wta)\b", re.I),
    "finance": re.compile(r"\b(stock|s&p|nasdaq|dow|fed|interest rate|inflation|gdp|recession|fomc)\b", re.I),
    "geopolitics": re.compile(r"\b(war|invasion|sanction|nato|treaty|ceasefire|conflict)\b", re.I),
    "tech": re.compile(r"\b(ai|artificial intelligence|gpt|openai|google|apple|meta|microsoft|chatgpt)\b", re.I),
    "entertainment": re.compile(r"\b(oscar|grammy|emmy|box office|album|movie|film|series|streaming)\b", re.I),
    "science": re.compile(r"\b(fda|vaccine|climate|temperature|space|nasa|spacex|launch)\b", re.I),
    "legal": re.compile(r"\b(trial|verdict|indictment|conviction|lawsuit|court|supreme court|ruling)\b", re.I),
}

# Directional / comparative keywords useful for arb matching
_TERM_PATTERN = re.compile(
    r"\b(win|lose|above|below|over|under|before|after|higher|lower|yes|no|more|less|reach|exceed|drop)\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def extract_tags(question: str) -> list[str]:
    """Extract semantic tags from a market question using regex patterns.

    Returns a de-duplicated, lower-cased list of tags.
    """
    tags: list[str] = []

    # People
    for m in _PEOPLE_PATTERN.finditer(question):
        tags.append(m.group(0).lower())

    # Dates / years
    for m in _DATE_PATTERN.finditer(question):
        tags.append(m.group(0).upper())  # e.g. "2026", "Q3"

    # Categories
    for cat, pat in _CATEGORY_KEYWORDS.items():
        if pat.search(question):
            tags.append(cat)

    # Directional terms
    for m in _TERM_PATTERN.finditer(question):
        tags.append(m.group(0).lower())

    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for t in tags:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return unique


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def _safe_json_loads(val: Any) -> Any:
    """Parse a value that may be a JSON-encoded string or already native."""
    if isinstance(val, str):
        try:
            return json.loads(val)
        except (json.JSONDecodeError, ValueError):
            return val
    return val


def _parse_clob_token_ids(raw: Any) -> list[str]:
    """Extract a list of CLOB token ID strings.

    The Gamma API returns this field as a JSON-encoded string such as
    ``'["id1","id2"]'``.  It may also arrive as a native list.
    """
    parsed = _safe_json_loads(raw)
    if isinstance(parsed, list):
        return [str(t) for t in parsed]
    if isinstance(parsed, str) and parsed:
        return [parsed]
    return []


def _parse_outcomes(raw: Any) -> list[str]:
    """Parse outcome labels from Gamma API format.

    Can be a JSON-encoded list like ``'["Yes","No"]'`` or a plain list.
    """
    parsed = _safe_json_loads(raw)
    if isinstance(parsed, list):
        return [str(o) for o in parsed]
    if isinstance(parsed, str) and parsed:
        return [parsed]
    return []


def _parse_outcome_prices(raw: Any) -> list[float]:
    """Parse outcome prices from Gamma API format."""
    parsed = _safe_json_loads(raw)
    if isinstance(parsed, list):
        result: list[float] = []
        for p in parsed:
            try:
                result.append(float(p))
            except (TypeError, ValueError):
                result.append(0.0)
        return result
    return []


def _parse_order_book_side(levels: list[dict[str, Any]]) -> list[OrderLevel]:
    """Convert raw order book levels to ``OrderLevel`` objects."""
    result: list[OrderLevel] = []
    for lvl in levels:
        try:
            price = float(lvl.get("price", 0))
            size = float(lvl.get("size", 0))
            if price > 0 and size > 0:
                result.append(OrderLevel(price=price, size=size))
        except (TypeError, ValueError):
            continue
    return result


def _best_price(levels: list[OrderLevel], side: str) -> float:
    """Return best bid (highest) or best ask (lowest) from order levels."""
    if not levels:
        return 0.0
    if side == "bid":
        return max(lvl.price for lvl in levels)
    else:  # ask
        return min(lvl.price for lvl in levels)


def _parse_datetime(raw: Any) -> Optional[datetime]:
    """Best-effort datetime parsing for various ISO-like formats."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw
    s = str(raw).strip()
    if not s:
        return None
    # Try common ISO formats
    for fmt in (
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# Core normalisation
# ---------------------------------------------------------------------------

def normalize_market(
    raw: dict[str, Any],
    order_books: Optional[dict[str, dict[str, Any]]] = None,
) -> NormalizedMarket:
    """Convert a raw Gamma-API market dict + optional order books into a
    ``NormalizedMarket``.

    Parameters
    ----------
    raw : dict
        Market data from the Gamma API (``/markets`` endpoint).
    order_books : dict, optional
        Mapping ``{token_id: order_book_dict}`` where each order book
        has ``bids`` and ``asks`` lists.

    Raises
    ------
    ValueError
        If mandatory fields are missing or unparseable.
    """
    order_books = order_books or {}

    # --- identifiers -------------------------------------------------------
    market_id = str(raw.get("id", raw.get("market_id", raw.get("questionID", ""))))
    condition_id = str(raw.get("conditionId", raw.get("condition_id", "")))
    question = str(raw.get("question", ""))
    category = str(raw.get("category", raw.get("groupItemTitle", "")))

    if not market_id:
        raise ValueError("Market has no id")

    # --- token IDs and outcome labels --------------------------------------
    token_ids = _parse_clob_token_ids(raw.get("clobTokenIds", raw.get("clob_token_ids", [])))
    outcome_labels = _parse_outcomes(raw.get("outcomes", raw.get("outcome_labels", [])))
    outcome_prices = _parse_outcome_prices(raw.get("outcomePrices", raw.get("outcome_prices", [])))

    # Ensure we have at least placeholder labels
    if not outcome_labels and token_ids:
        if len(token_ids) == 2:
            outcome_labels = ["Yes", "No"]
        else:
            outcome_labels = [f"Outcome {i}" for i in range(len(token_ids))]

    # Build Outcome objects
    outcomes: list[Outcome] = []
    for idx, token_id in enumerate(token_ids):
        label = outcome_labels[idx] if idx < len(outcome_labels) else f"Outcome {idx}"
        last_price = outcome_prices[idx] if idx < len(outcome_prices) else 0.0

        # Populate from order book if available
        ob = order_books.get(token_id, {})
        bid_levels = _parse_order_book_side(ob.get("bids", []))
        ask_levels = _parse_order_book_side(ob.get("asks", []))

        best_bid = _best_price(bid_levels, "bid")
        best_ask = _best_price(ask_levels, "ask")

        outcomes.append(Outcome(
            token_id=token_id,
            label=label,
            last_price=last_price,
            best_bid=best_bid,
            best_ask=best_ask,
            bid_depth=bid_levels,
            ask_depth=ask_levels,
        ))

    # --- scalar fields -----------------------------------------------------
    end_date = _parse_datetime(raw.get("endDate", raw.get("end_date")))

    volume_24h: float = 0.0
    for key in ("volume24hr", "volume_24h", "volume24h", "volume"):
        if key in raw:
            try:
                volume_24h = float(raw[key])
            except (TypeError, ValueError):
                pass
            break

    # Liquidity: prefer API value, then compute from order books
    raw_liquidity: float = 0.0
    for key in ("liquidity", "liquidityNum"):
        if key in raw:
            try:
                raw_liquidity = float(raw[key])
            except (TypeError, ValueError):
                pass
            break

    # Compute book-based liquidity (sum within 5% of mid)
    book_liquidity = sum(o.liquidity_within_pct(5.0) for o in outcomes)
    liquidity = max(raw_liquidity, book_liquidity)

    resolution_source = str(raw.get("resolutionSource", raw.get("resolution_source", "")))
    neg_risk = bool(raw.get("negRisk", raw.get("neg_risk", False)))

    tags = extract_tags(question)
    # Also extract tags from outcome labels (useful for cross-market matching)
    for o in outcomes:
        for extra_tag in extract_tags(o.label):
            if extra_tag.lower() not in {t.lower() for t in tags}:
                tags.append(extra_tag)
    # Also incorporate the API-provided category as a tag
    if category and category.lower() not in {t.lower() for t in tags}:
        tags.insert(0, category.lower())

    now = datetime.utcnow()

    return NormalizedMarket(
        market_id=market_id,
        condition_id=condition_id,
        question=question,
        category=category,
        outcomes=outcomes,
        end_date=end_date,
        volume_24h=volume_24h,
        liquidity=liquidity,
        tags=tags,
        resolution_source=resolution_source,
        neg_risk=neg_risk,
        last_updated=now,
    )


def normalize_markets_batch(
    raw_markets: list[dict[str, Any]],
    order_books_map: Optional[dict[str, dict[str, Any]]] = None,
) -> list[NormalizedMarket]:
    """Normalise a list of raw markets, skipping any that fail.

    Parameters
    ----------
    raw_markets : list of dicts
        Raw market payloads from the Gamma API.
    order_books_map : dict, optional
        Mapping ``{token_id: order_book_dict}`` for all relevant tokens.

    Returns
    -------
    list[NormalizedMarket]
        Successfully normalised markets.
    """
    order_books_map = order_books_map or {}
    results: list[NormalizedMarket] = []
    errors = 0

    for raw in raw_markets:
        try:
            market = normalize_market(raw, order_books_map)
            results.append(market)
        except Exception as exc:
            errors += 1
            market_id = raw.get("id", raw.get("market_id", "unknown"))
            logger.warning("Failed to normalise market %s: %s", market_id, exc)

    if errors:
        logger.info(
            "Batch normalisation complete: %d succeeded, %d failed",
            len(results), errors,
        )
    return results
