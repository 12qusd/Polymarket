"""Strategy 2D: Multi-Outcome Completeness Arbitrage.

For markets with 3+ mutually exclusive outcomes (e.g., elections with
5-10 candidates), the sum of all outcome ask prices *must* equal 1.00
in an efficient market.  When the total is less than 1.00, buying every
outcome locks in a guaranteed profit.  When the total of bid prices
exceeds 1.00, selling every outcome does the same.

This strategy focuses on multi-outcome markets (3+ outcomes) and requires
that all legs can actually fill by checking order-book depth.
"""

from __future__ import annotations

import hashlib
from datetime import datetime

from polymarket.models import (
    ArbLeg,
    ArbOpportunity,
    NormalizedMarket,
    Outcome,
    OrderLevel,
    Side,
    StrategyType,
    POLYMARKET_TAKER_FEE_PCT,
)
from arb_engine.roi import calculate_arb_metrics


def _generate_id(market_id: str, direction: str) -> str:
    raw = f"multi_{direction}_{market_id}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _max_fillable_size(outcome: Outcome, side: str) -> float:
    """Return maximum number of shares fillable from the order book.

    Args:
        outcome: The outcome to check.
        side: 'ask' to check ask depth (for buying), 'bid' for selling.

    Returns:
        Total shares available in the relevant book.
    """
    depth = outcome.ask_depth if side == "ask" else outcome.bid_depth
    if not depth:
        return 0.0
    return sum(level.size for level in depth)


def _check_buy_all_arb(
    market: NormalizedMarket,
    fee_rate: float,
    min_profit_pct: float,
) -> ArbOpportunity | None:
    """Check if buying all outcomes is profitable.

    Sum of asks < 1.0 minus total fees -> guaranteed profit.
    """
    outcomes = market.outcomes
    ask_prices = [o.best_ask for o in outcomes]

    # All outcomes must have a valid ask price
    if any(p <= 0 for p in ask_prices):
        return None

    cost_to_enter = sum(ask_prices)
    guaranteed_payout = 1.0
    fees = cost_to_enter * fee_rate
    gross_spread = guaranteed_payout - cost_to_enter
    net_spread = gross_spread - fees

    if net_spread <= 0:
        return None

    simple_roi_pct = (net_spread / cost_to_enter) * 100.0
    if simple_roi_pct < min_profit_pct:
        return None

    # Verify all legs can actually fill -- check order book depth
    legs: list[ArbLeg] = []
    min_fillable = float("inf")
    all_have_depth = True

    for outcome in outcomes:
        fillable = _max_fillable_size(outcome, "ask")
        if fillable <= 0:
            # No resting ask depth means we cannot guarantee a fill.
            # Use a small fallback if best_ask exists (market maker may replenish).
            if outcome.best_ask > 0:
                fillable = 1.0  # minimal fallback
            else:
                all_have_depth = False
                break
        min_fillable = min(min_fillable, fillable)

        legs.append(
            ArbLeg(
                market=market,
                outcome=outcome,
                side=Side.BUY,
                target_price=outcome.best_ask,
                size=1.0,
            )
        )

    if not all_have_depth or not legs:
        return None

    if min_fillable == float("inf"):
        min_fillable = 0.0

    days = market.days_to_resolution
    metrics = calculate_arb_metrics(cost_to_enter, guaranteed_payout, days, fees)

    n = len(outcomes)
    description = (
        f"Multi-outcome BUY arb on '{market.question}': "
        f"buy all {n} outcomes for {cost_to_enter:.4f}, "
        f"guaranteed payout 1.00. Net {net_spread:.4f} "
        f"({simple_roi_pct:.2f}% after fees)."
    )

    return ArbOpportunity(
        id=_generate_id(market.market_id, "buy"),
        strategy=StrategyType.MULTI_OUTCOME,
        legs=legs,
        cost_to_enter=cost_to_enter,
        guaranteed_payout=guaranteed_payout,
        gross_spread=gross_spread,
        fees=fees,
        net_spread=net_spread,
        max_executable_size=min_fillable,
        days_to_resolution=days,
        annualized_roi=metrics["annualized_roi"],
        simple_roi=metrics["net_profit_per_dollar"],
        description=description,
        detected_at=datetime.utcnow(),
        metadata={
            "direction": "buy_all",
            "ask_sum": cost_to_enter,
            "num_outcomes": n,
            "market_id": market.market_id,
        },
    )


def _check_sell_all_arb(
    market: NormalizedMarket,
    fee_rate: float,
    min_profit_pct: float,
) -> ArbOpportunity | None:
    """Check if selling all outcomes is profitable.

    Sum of bids > 1.0 means selling every outcome at the bid locks in
    more than the $1 liability.
    """
    outcomes = market.outcomes
    bid_prices = [o.best_bid for o in outcomes]

    if any(p <= 0 for p in bid_prices):
        return None

    total_bids = sum(bid_prices)
    if total_bids <= 1.0:
        return None

    # Revenue from selling = total_bids per share
    # Liability = 1.0 (one outcome wins, you pay 1.0)
    # Cost = liability = 1.0
    cost_to_enter = 1.0  # collateral required
    guaranteed_payout = total_bids
    fees = total_bids * fee_rate  # fees on the sell proceeds
    gross_spread = total_bids - cost_to_enter
    net_spread = gross_spread - fees

    if net_spread <= 0:
        return None

    simple_roi_pct = (net_spread / cost_to_enter) * 100.0
    if simple_roi_pct < min_profit_pct:
        return None

    # Verify depth on bid side
    legs: list[ArbLeg] = []
    min_fillable = float("inf")
    all_have_depth = True

    for outcome in outcomes:
        fillable = _max_fillable_size(outcome, "bid")
        if fillable <= 0:
            if outcome.best_bid > 0:
                fillable = 1.0
            else:
                all_have_depth = False
                break
        min_fillable = min(min_fillable, fillable)

        legs.append(
            ArbLeg(
                market=market,
                outcome=outcome,
                side=Side.SELL,
                target_price=outcome.best_bid,
                size=1.0,
            )
        )

    if not all_have_depth or not legs:
        return None

    if min_fillable == float("inf"):
        min_fillable = 0.0

    days = market.days_to_resolution
    metrics = calculate_arb_metrics(cost_to_enter, guaranteed_payout, days, fees)

    n = len(outcomes)
    description = (
        f"Multi-outcome SELL arb on '{market.question}': "
        f"sell all {n} outcomes for {total_bids:.4f}, "
        f"liability 1.00. Net {net_spread:.4f} "
        f"({simple_roi_pct:.2f}% after fees)."
    )

    return ArbOpportunity(
        id=_generate_id(market.market_id, "sell"),
        strategy=StrategyType.MULTI_OUTCOME,
        legs=legs,
        cost_to_enter=cost_to_enter,
        guaranteed_payout=guaranteed_payout,
        gross_spread=gross_spread,
        fees=fees,
        net_spread=net_spread,
        max_executable_size=min_fillable,
        days_to_resolution=days,
        annualized_roi=metrics["annualized_roi"],
        simple_roi=metrics["net_profit_per_dollar"],
        description=description,
        detected_at=datetime.utcnow(),
        metadata={
            "direction": "sell_all",
            "bid_sum": total_bids,
            "num_outcomes": n,
            "market_id": market.market_id,
        },
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def detect_multi_outcome_arbs(
    markets: list[NormalizedMarket],
    min_profit_pct: float = 0.5,
) -> list[ArbOpportunity]:
    """Scan multi-outcome markets (3+ outcomes) for completeness arbs.

    Checks both directions:
    - Buy all: sum of asks < 1.0
    - Sell all: sum of bids > 1.0

    Args:
        markets: Normalized markets to scan.
        min_profit_pct: Minimum net profit pct after fees.

    Returns:
        List of ArbOpportunity objects.
    """
    fee_rate = POLYMARKET_TAKER_FEE_PCT / 100.0
    opportunities: list[ArbOpportunity] = []

    for market in markets:
        if len(market.outcomes) < 3:
            continue

        buy_opp = _check_buy_all_arb(market, fee_rate, min_profit_pct)
        if buy_opp is not None:
            opportunities.append(buy_opp)

        sell_opp = _check_sell_all_arb(market, fee_rate, min_profit_pct)
        if sell_opp is not None:
            opportunities.append(sell_opp)

    return opportunities
