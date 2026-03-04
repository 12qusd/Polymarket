"""ROI calculator for Polymarket arbitrage opportunities.

Provides standardized return metrics for comparing opportunities
across different strategies, time horizons, and capital requirements.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional


def calculate_arb_metrics(
    cost_to_enter: float,
    guaranteed_payout: float,
    days_to_resolution: int,
    fees: float,
) -> dict:
    """Calculate all ROI metrics for an arbitrage opportunity.

    Args:
        cost_to_enter: Total capital deployed across all legs.
        guaranteed_payout: What you receive at resolution (typically 1.0 per share
            for a correctly structured arb).
        days_to_resolution: Calendar days until market resolves.
        fees: Total estimated fees across all legs.

    Returns:
        Dictionary with keys:
            - net_profit_per_dollar (simple_roi): net profit / cost, as a fraction.
            - annualized_roi: compounded annual return, as a fraction.
            - capital_required: same as cost_to_enter (for clarity).
            - days_locked: same as days_to_resolution.
            - breakeven_if_unwound_early: the minimum exit value needed to
              break even if you unwind the position before resolution.
    """
    if cost_to_enter <= 0:
        return {
            "net_profit_per_dollar": 0.0,
            "annualized_roi": 0.0,
            "capital_required": 0.0,
            "days_locked": days_to_resolution,
            "breakeven_if_unwound_early": 0.0,
        }

    net_profit = guaranteed_payout - cost_to_enter - fees
    simple_roi = net_profit / cost_to_enter

    # Annualized: (1 + simple_roi) ^ (365 / days) - 1
    # Cap at 10000% (100x) to avoid overflow on very short durations
    safe_days = max(days_to_resolution, 1)
    if simple_roi > -1.0:
        try:
            annualized_roi = (1.0 + simple_roi) ** (365.0 / safe_days) - 1.0
        except (OverflowError, ValueError):
            annualized_roi = 100.0  # cap at 10000%
        annualized_roi = min(annualized_roi, 100.0)
    else:
        # Total loss -- annualized is meaningless but keep it bounded
        annualized_roi = -1.0

    # Break-even if you unwind early: you need to recover your cost + fees
    # by selling all legs back into the market.  That means the combined
    # exit value of all positions must equal cost_to_enter + fees_to_exit.
    # Assume unwinding also costs fees proportional to the payout.
    fees_to_exit = fees  # conservative: same fee to exit as to enter
    breakeven_if_unwound_early = cost_to_enter + fees + fees_to_exit

    return {
        "net_profit_per_dollar": simple_roi,
        "annualized_roi": annualized_roi,
        "capital_required": cost_to_enter,
        "days_locked": safe_days,
        "breakeven_if_unwound_early": breakeven_if_unwound_early,
    }


def compute_annualized_roi(raw_roi: float, hold_days: int) -> float:
    """Compute annualized ROI from a raw (simple) ROI and holding period.

    Formula: (1 + raw_roi) ^ (365 / hold_days) - 1

    Args:
        raw_roi: Simple return as a fraction (e.g. 0.15 for 15%).
        hold_days: Number of days the capital is locked. Clamped to >= 1.

    Returns:
        Annualized ROI as a fraction, capped at 100.0 (10,000%).
    """
    safe_days = max(hold_days, 1)
    if raw_roi <= -1.0:
        return -1.0
    try:
        annualized = (1.0 + raw_roi) ** (365.0 / safe_days) - 1.0
    except (OverflowError, ValueError):
        annualized = 100.0
    return min(annualized, 100.0)


def filter_by_time_adjusted_roi(
    opportunities: list,
    min_annualized_roi: float = 0.15,
    max_resolution_days: int = 30,
) -> list:
    """Filter and enrich opportunities by time-adjusted ROI thresholds.

    Removes opportunities where:
    - Expected resolution exceeds *max_resolution_days*.
    - Annualized ROI (recomputed from simple_roi + hold_days) is below
      *min_annualized_roi*.

    Side-effect: populates ``hold_days`` and refreshes ``annualized_roi``
    on each surviving opportunity using ``compute_annualized_roi``.

    Args:
        opportunities: List of ArbOpportunity objects.
        min_annualized_roi: Minimum acceptable annualized ROI (fraction).
        max_resolution_days: Maximum acceptable days to resolution.

    Returns:
        Filtered list of ArbOpportunity, sorted by annualized_roi descending.
    """
    result = []
    for opp in opportunities:
        days = opp.days_to_resolution
        if days > max_resolution_days:
            continue

        opp.hold_days = days
        opp.annualized_roi = compute_annualized_roi(opp.simple_roi, days)

        if opp.annualized_roi < min_annualized_roi - 1e-9:
            continue

        result.append(opp)

    result.sort(key=lambda o: o.annualized_roi, reverse=True)
    return result
