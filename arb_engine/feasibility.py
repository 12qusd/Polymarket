"""Execution feasibility checks for detected arbitrage opportunities.

Before an opportunity can be acted on we need to verify that:
1. Sufficient liquidity exists across all legs.
2. Slippage from walking the order book is acceptable.
3. Fees are correctly accounted for.
4. Market data is not stale.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from polymarket.models import (
    ArbLeg,
    ArbOpportunity,
    NormalizedMarket,
    Outcome,
    POLYMARKET_TAKER_FEE_PCT,
)


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------


def check_liquidity(legs: list[ArbLeg]) -> tuple[bool, float]:
    """Walk order-book depth for every leg and compute max executable size.

    The bottleneck is the thinnest book -- we can only execute as many
    shares as the *least liquid* leg can support.

    Returns:
        (has_sufficient_liquidity, max_executable_notional)
        has_sufficient_liquidity is True when every leg has at least *some*
        resting depth on the side we need to trade.
    """
    if not legs:
        return False, 0.0

    max_notional_per_leg: list[float] = []

    for leg in legs:
        outcome = leg.outcome
        # We need to BUY into the ask book
        depth = outcome.ask_depth if outcome.ask_depth else []

        if not depth:
            # Fall back: if no order-book depth is provided but we have a
            # best_ask, use size from the leg itself as a rough proxy.
            if outcome.best_ask > 0:
                max_notional_per_leg.append(leg.size * outcome.best_ask)
            else:
                return False, 0.0
            continue

        total_size = 0.0
        total_notional = 0.0
        for level in depth:
            total_size += level.size
            total_notional += level.price * level.size

        max_notional_per_leg.append(total_notional)

    if not max_notional_per_leg:
        return False, 0.0

    # Bottleneck = minimum across all legs
    min_notional = min(max_notional_per_leg)
    has_liquidity = min_notional > 0
    return has_liquidity, min_notional


def estimate_slippage(outcome: Outcome, target_size: float) -> float:
    """Walk the ask-side order book to estimate average fill price.

    Args:
        outcome: The outcome whose ask book we are walking.
        target_size: Number of shares we want to buy.

    Returns:
        Estimated slippage as a fraction above the best ask.
        0.0 means no slippage (filled entirely at best ask).
        e.g. 0.02 means 2% above best ask on average.
    """
    if target_size <= 0 or outcome.best_ask <= 0:
        return 0.0

    depth = outcome.ask_depth if outcome.ask_depth else []
    if not depth:
        return 0.0

    # Sort by price ascending (cheapest first)
    sorted_depth = sorted(depth, key=lambda lvl: lvl.price)

    remaining = target_size
    cost = 0.0
    filled = 0.0

    for level in sorted_depth:
        fill_qty = min(remaining, level.size)
        cost += fill_qty * level.price
        filled += fill_qty
        remaining -= fill_qty
        if remaining <= 0:
            break

    if filled <= 0:
        return 0.0

    avg_fill_price = cost / filled
    best_ask = outcome.best_ask

    if best_ask <= 0:
        return 0.0

    slippage = (avg_fill_price - best_ask) / best_ask
    return max(slippage, 0.0)


def calculate_fees(legs: list[ArbLeg]) -> float:
    """Compute total taker fees across all legs.

    Polymarket charges POLYMARKET_TAKER_FEE_PCT on the cost of each leg.
    """
    fee_rate = POLYMARKET_TAKER_FEE_PCT / 100.0
    total_fees = 0.0
    for leg in legs:
        total_fees += leg.cost * fee_rate
    return total_fees


def check_staleness(
    markets: list[NormalizedMarket],
    max_age_seconds: int = 30,
) -> bool:
    """Return True if ALL markets are fresh (within max_age_seconds).

    Returns False (reject) if *any* market's data is too old or has
    no last_updated timestamp.
    """
    now = datetime.utcnow()
    for mkt in markets:
        if mkt.last_updated is None:
            return False
        age = (now - mkt.last_updated).total_seconds()
        if age > max_age_seconds:
            return False
    return True


# ---------------------------------------------------------------------------
# Composite check
# ---------------------------------------------------------------------------


def check_resolution_date(
    opportunity: ArbOpportunity,
    max_resolution_days: int = 30,
) -> tuple[bool, str]:
    """Check that the opportunity resolves within the allowed window.

    Args:
        opportunity: The arbitrage opportunity to check.
        max_resolution_days: Maximum acceptable days until resolution.

    Returns:
        (passes, reason) -- passes is True when the resolution date is
        within the allowed window or when no end_date is available
        (fall back to days_to_resolution on the opportunity).
    """
    days = opportunity.days_to_resolution
    if days > max_resolution_days:
        return False, f"Resolution too far out ({days} days > {max_resolution_days} max)"
    return True, ""


def full_feasibility_check(
    opportunity: ArbOpportunity,
    max_staleness_seconds: int = 30,
    max_resolution_days: int = 30,
) -> dict:
    """Run all feasibility checks on a single opportunity.

    Returns:
        Dictionary with:
            feasible: bool -- overall pass/fail
            reason: str -- human-readable explanation when infeasible
            adjusted_spread: float -- spread after accounting for slippage
            max_size: float -- maximum executable notional (bottleneck)
    """
    legs = opportunity.legs

    # --- Resolution date ---
    res_ok, res_reason = check_resolution_date(opportunity, max_resolution_days)
    if not res_ok:
        return {
            "feasible": False,
            "reason": res_reason,
            "adjusted_spread": 0.0,
            "max_size": 0.0,
        }

    # --- Staleness ---
    involved_markets = list({id(leg.market): leg.market for leg in legs}.values())
    if not check_staleness(involved_markets, max_staleness_seconds):
        return {
            "feasible": False,
            "reason": "One or more markets have stale data",
            "adjusted_spread": 0.0,
            "max_size": 0.0,
        }

    # --- Liquidity ---
    has_liq, max_notional = check_liquidity(legs)
    if not has_liq:
        return {
            "feasible": False,
            "reason": "Insufficient liquidity on one or more legs",
            "adjusted_spread": 0.0,
            "max_size": 0.0,
        }

    # --- Slippage ---
    total_slippage_cost = 0.0
    for leg in legs:
        slip_pct = estimate_slippage(leg.outcome, leg.size)
        # Additional cost due to slippage
        total_slippage_cost += leg.cost * slip_pct

    # --- Fees ---
    total_fees = calculate_fees(legs)

    # --- Adjusted spread ---
    adjusted_spread = opportunity.gross_spread - total_fees - total_slippage_cost

    if adjusted_spread <= 0:
        return {
            "feasible": False,
            "reason": (
                f"Spread wiped out by fees ({total_fees:.4f}) and "
                f"slippage ({total_slippage_cost:.4f})"
            ),
            "adjusted_spread": adjusted_spread,
            "max_size": max_notional,
        }

    return {
        "feasible": True,
        "reason": "All checks passed",
        "adjusted_spread": adjusted_spread,
        "max_size": max_notional,
    }
