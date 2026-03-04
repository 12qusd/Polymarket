"""Strategy 2A: Intra-Market Overround Arbitrage.

If the sum of ask prices for all mutually exclusive outcomes within a
single market totals less than 1.00, buying every outcome locks in a
guaranteed profit regardless of which outcome wins.

Binary markets: ask_yes + ask_no < 1.00
Multi-outcome:  sum of all asks < 1.00

The profit must exceed taker fees on every leg to be viable.
"""

from __future__ import annotations

import hashlib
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


def _generate_id(market_id: str, suffix: str = "") -> str:
    """Deterministic opportunity ID so we can deduplicate across scans."""
    raw = f"intra_{market_id}_{suffix}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _build_legs(market: NormalizedMarket) -> list[ArbLeg]:
    """Build one BUY leg per outcome at the best ask price."""
    legs: list[ArbLeg] = []
    for outcome in market.outcomes:
        if outcome.best_ask <= 0:
            continue
        legs.append(
            ArbLeg(
                market=market,
                outcome=outcome,
                side=Side.BUY,
                target_price=outcome.best_ask,
                size=1.0,  # normalised to 1 share per outcome
            )
        )
    return legs


def detect_intra_market_arbs(
    markets: list[NormalizedMarket],
    min_profit_pct: float = 0.5,
) -> list[ArbOpportunity]:
    """Scan a list of markets for intra-market overround opportunities.

    Args:
        markets: Normalized markets to scan.
        min_profit_pct: Minimum net profit as a percentage of cost
            (after fees) to report. Default 0.5 means 0.5%.

    Returns:
        List of ArbOpportunity objects, one per qualifying market.
    """
    opportunities: list[ArbOpportunity] = []
    fee_rate = POLYMARKET_TAKER_FEE_PCT / 100.0  # 0.02

    for market in markets:
        outcomes = market.outcomes
        if len(outcomes) < 2:
            continue

        # Every outcome must have a valid ask price
        ask_prices = [o.best_ask for o in outcomes]
        if any(p <= 0 for p in ask_prices):
            continue

        cost_to_enter = sum(ask_prices)  # cost per 1 share of each outcome
        guaranteed_payout = 1.0  # exactly one outcome wins -> pays $1

        # Fees: 2% taker fee on each leg's cost
        fees = cost_to_enter * fee_rate

        gross_spread = guaranteed_payout - cost_to_enter
        net_spread = gross_spread - fees

        if net_spread <= 0:
            continue

        # Net profit as pct of cost
        simple_roi_pct = (net_spread / cost_to_enter) * 100.0
        if simple_roi_pct < min_profit_pct:
            continue

        # Build legs
        legs = _build_legs(market)
        if len(legs) != len(outcomes):
            continue  # skip if any outcome had invalid ask

        days = market.days_to_resolution
        metrics = calculate_arb_metrics(cost_to_enter, guaranteed_payout, days, fees)

        opp_id = _generate_id(market.market_id)

        n_outcomes = len(outcomes)
        description = (
            f"Intra-market arb on '{market.question}': "
            f"buy all {n_outcomes} outcomes at asks summing to "
            f"{cost_to_enter:.4f} for guaranteed payout of 1.00. "
            f"Net spread {net_spread:.4f} ({simple_roi_pct:.2f}% after fees)."
        )

        # Compute max executable size based on thinnest book
        max_sizes = []
        for leg in legs:
            depth = leg.outcome.ask_depth
            if depth:
                max_sizes.append(sum(lvl.size for lvl in depth))
            else:
                # Fallback: use a nominal size if order book depth absent
                max_sizes.append(100.0)
        max_executable = min(max_sizes) if max_sizes else 0.0

        opp = ArbOpportunity(
            id=opp_id,
            strategy=StrategyType.INTRA_MARKET,
            legs=legs,
            cost_to_enter=cost_to_enter,
            guaranteed_payout=guaranteed_payout,
            gross_spread=gross_spread,
            fees=fees,
            net_spread=net_spread,
            max_executable_size=max_executable,
            days_to_resolution=days,
            annualized_roi=metrics["annualized_roi"],
            simple_roi=metrics["net_profit_per_dollar"],
            description=description,
            detected_at=datetime.utcnow(),
            metadata={
                "ask_sum": cost_to_enter,
                "num_outcomes": n_outcomes,
                "market_id": market.market_id,
            },
        )
        opportunities.append(opp)

    return opportunities
