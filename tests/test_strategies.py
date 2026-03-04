"""Unit tests for the Polymarket arbitrage detection engine.

Covers:
- ROI calculations
- Strategy 2A (intra-market overround)
- Strategy 2D (multi-outcome completeness)
- Feasibility checks (slippage, liquidity, fees, staleness)
- Fee calculations
"""

from __future__ import annotations

import pytest
from datetime import datetime, timedelta

from polymarket.models import (
    ArbLeg,
    ArbOpportunity,
    CrossMarketArb,
    NormalizedMarket,
    OrderLevel,
    Outcome,
    Side,
    StrategyType,
    POLYMARKET_TAKER_FEE_PCT,
)
from arb_engine.roi import calculate_arb_metrics
from arb_engine.feasibility import (
    calculate_fees,
    check_liquidity,
    check_staleness,
    estimate_slippage,
    full_feasibility_check,
)
from arb_engine.strategies.intra_market import detect_intra_market_arbs
from arb_engine.strategies.multi_outcome import detect_multi_outcome_arbs


# ======================================================================
# Fixture helpers
# ======================================================================


def _make_outcome(
    label: str,
    best_ask: float,
    best_bid: float = 0.0,
    token_id: str = "",
    ask_depth: list[OrderLevel] | None = None,
    bid_depth: list[OrderLevel] | None = None,
) -> Outcome:
    if not token_id:
        token_id = f"tok_{label.lower()}"
    return Outcome(
        token_id=token_id,
        label=label,
        last_price=(best_ask + best_bid) / 2 if best_bid else best_ask,
        best_bid=best_bid,
        best_ask=best_ask,
        bid_depth=bid_depth or [],
        ask_depth=ask_depth or [],
    )


def _make_binary_market(
    market_id: str,
    question: str,
    ask_yes: float,
    ask_no: float,
    bid_yes: float = 0.0,
    bid_no: float = 0.0,
    days_to_resolution: int = 30,
    ask_depth_size: float = 100.0,
    category: str = "",
    tags: list[str] | None = None,
) -> NormalizedMarket:
    """Convenience builder for a binary YES/NO market."""
    yes_depth = [OrderLevel(price=ask_yes, size=ask_depth_size)]
    no_depth = [OrderLevel(price=ask_no, size=ask_depth_size)]
    yes_bid_depth = [OrderLevel(price=bid_yes, size=ask_depth_size)] if bid_yes else []
    no_bid_depth = [OrderLevel(price=bid_no, size=ask_depth_size)] if bid_no else []

    return NormalizedMarket(
        market_id=market_id,
        condition_id=f"cond_{market_id}",
        question=question,
        category=category or "test",
        outcomes=[
            _make_outcome(
                "Yes",
                best_ask=ask_yes,
                best_bid=bid_yes,
                token_id=f"{market_id}_yes",
                ask_depth=yes_depth,
                bid_depth=yes_bid_depth,
            ),
            _make_outcome(
                "No",
                best_ask=ask_no,
                best_bid=bid_no,
                token_id=f"{market_id}_no",
                ask_depth=no_depth,
                bid_depth=no_bid_depth,
            ),
        ],
        end_date=datetime.utcnow() + timedelta(days=days_to_resolution),
        volume_24h=10000.0,
        liquidity=5000.0,
        tags=tags or [],
        last_updated=datetime.utcnow(),
    )


def _make_multi_outcome_market(
    market_id: str,
    question: str,
    ask_prices: list[float],
    bid_prices: list[float] | None = None,
    labels: list[str] | None = None,
    days_to_resolution: int = 30,
    ask_depth_size: float = 50.0,
) -> NormalizedMarket:
    """Build a market with N outcomes."""
    n = len(ask_prices)
    if labels is None:
        labels = [f"Candidate_{i}" for i in range(n)]
    if bid_prices is None:
        bid_prices = [0.0] * n

    outcomes = []
    for i in range(n):
        ask_d = [OrderLevel(price=ask_prices[i], size=ask_depth_size)]
        bid_d = [OrderLevel(price=bid_prices[i], size=ask_depth_size)] if bid_prices[i] else []
        outcomes.append(
            _make_outcome(
                labels[i],
                best_ask=ask_prices[i],
                best_bid=bid_prices[i],
                token_id=f"{market_id}_{labels[i].lower()}",
                ask_depth=ask_d,
                bid_depth=bid_d,
            )
        )

    return NormalizedMarket(
        market_id=market_id,
        condition_id=f"cond_{market_id}",
        question=question,
        category="election",
        outcomes=outcomes,
        end_date=datetime.utcnow() + timedelta(days=days_to_resolution),
        volume_24h=50000.0,
        liquidity=20000.0,
        tags=["election"],
        last_updated=datetime.utcnow(),
    )


# ======================================================================
# ROI tests
# ======================================================================


class TestROICalculator:
    def test_basic_profitable_arb(self):
        """Buy all outcomes for 0.95, receive 1.0, fees 0.019."""
        metrics = calculate_arb_metrics(
            cost_to_enter=0.95,
            guaranteed_payout=1.0,
            days_to_resolution=30,
            fees=0.019,
        )
        # Net profit = 1.0 - 0.95 - 0.019 = 0.031
        expected_simple = 0.031 / 0.95
        assert abs(metrics["net_profit_per_dollar"] - expected_simple) < 1e-6
        assert metrics["annualized_roi"] > metrics["net_profit_per_dollar"]
        assert metrics["capital_required"] == 0.95
        assert metrics["days_locked"] == 30

    def test_zero_cost(self):
        metrics = calculate_arb_metrics(0, 1.0, 30, 0)
        assert metrics["net_profit_per_dollar"] == 0.0
        assert metrics["annualized_roi"] == 0.0

    def test_one_day_resolution(self):
        """One-day horizon should have very high annualized ROI."""
        metrics = calculate_arb_metrics(
            cost_to_enter=0.96,
            guaranteed_payout=1.0,
            days_to_resolution=1,
            fees=0.0192,
        )
        assert metrics["days_locked"] == 1
        assert metrics["annualized_roi"] > 1.0  # > 100% annualized

    def test_breakeven_covers_round_trip_fees(self):
        """Breakeven should be cost + entry_fees + exit_fees."""
        metrics = calculate_arb_metrics(
            cost_to_enter=0.95,
            guaranteed_payout=1.0,
            days_to_resolution=30,
            fees=0.019,
        )
        # breakeven = cost + fees + fees (round-trip)
        expected_be = 0.95 + 0.019 + 0.019
        assert abs(metrics["breakeven_if_unwound_early"] - expected_be) < 1e-6

    def test_unprofitable_returns_negative_roi(self):
        """When fees exceed spread, ROI is negative."""
        metrics = calculate_arb_metrics(
            cost_to_enter=0.99,
            guaranteed_payout=1.0,
            days_to_resolution=30,
            fees=0.02,
        )
        # Net = 1.0 - 0.99 - 0.02 = -0.01
        assert metrics["net_profit_per_dollar"] < 0

    def test_annualized_formula(self):
        """Verify the exact annualized formula."""
        metrics = calculate_arb_metrics(
            cost_to_enter=0.90,
            guaranteed_payout=1.0,
            days_to_resolution=90,
            fees=0.018,
        )
        simple = metrics["net_profit_per_dollar"]
        expected_ann = (1 + simple) ** (365 / 90) - 1
        assert abs(metrics["annualized_roi"] - expected_ann) < 1e-9


# ======================================================================
# Strategy 2A: Intra-Market Overround
# ======================================================================


class TestIntraMarketStrategy:
    def test_profitable_binary_market(self):
        """YES 0.45 + NO 0.45 = 0.90 < 1.0 -> profitable after fees."""
        market = _make_binary_market("m1", "Will it rain?", ask_yes=0.45, ask_no=0.45)
        opps = detect_intra_market_arbs([market], min_profit_pct=0.5)

        assert len(opps) == 1
        opp = opps[0]
        assert opp.strategy == StrategyType.INTRA_MARKET
        assert opp.cost_to_enter == pytest.approx(0.90)
        assert opp.guaranteed_payout == 1.0
        assert opp.fees == pytest.approx(0.90 * 0.02)  # 2% of 0.90
        assert opp.net_spread > 0
        assert opp.annualized_roi > 0

    def test_no_arb_when_sum_equals_one(self):
        """YES 0.50 + NO 0.50 = 1.0 -> no spread even before fees."""
        market = _make_binary_market("m2", "Coin flip?", ask_yes=0.50, ask_no=0.50)
        opps = detect_intra_market_arbs([market])
        assert len(opps) == 0

    def test_no_arb_when_sum_exceeds_one(self):
        """YES 0.55 + NO 0.55 = 1.10 -> overround, no arb for buyers."""
        market = _make_binary_market("m3", "Sports game?", ask_yes=0.55, ask_no=0.55)
        opps = detect_intra_market_arbs([market])
        assert len(opps) == 0

    def test_below_min_profit_threshold(self):
        """Tiny spread that is wiped out by fees."""
        # YES 0.49 + NO 0.49 = 0.98 -> gross spread 0.02
        # Fees = 0.98 * 0.02 = 0.0196 -> net spread = 0.0004
        # simple_roi = 0.0004 / 0.98 = 0.04% < 0.5%
        market = _make_binary_market("m4", "Close market?", ask_yes=0.49, ask_no=0.49)
        opps = detect_intra_market_arbs([market], min_profit_pct=0.5)
        assert len(opps) == 0

    def test_missing_ask_price_skipped(self):
        """Markets with zero ask prices are skipped."""
        market = _make_binary_market("m5", "Bad data?", ask_yes=0.45, ask_no=0.0)
        opps = detect_intra_market_arbs([market])
        assert len(opps) == 0

    def test_deterministic_id(self):
        """Same market should produce the same opportunity ID."""
        market = _make_binary_market("m6", "Stable?", ask_yes=0.40, ask_no=0.40)
        opps1 = detect_intra_market_arbs([market])
        opps2 = detect_intra_market_arbs([market])
        assert opps1[0].id == opps2[0].id

    def test_multiple_markets(self):
        """Scanner processes multiple markets independently."""
        m1 = _make_binary_market("m7", "A?", ask_yes=0.40, ask_no=0.40)
        m2 = _make_binary_market("m8", "B?", ask_yes=0.55, ask_no=0.55)  # no arb
        m3 = _make_binary_market("m9", "C?", ask_yes=0.42, ask_no=0.42)
        opps = detect_intra_market_arbs([m1, m2, m3])
        assert len(opps) == 2


# ======================================================================
# Strategy 2D: Multi-Outcome Completeness
# ======================================================================


class TestMultiOutcomeStrategy:
    def test_buy_all_profitable(self):
        """5 candidates with asks summing to 0.85 < 1.0."""
        market = _make_multi_outcome_market(
            "elec1",
            "Who will win the election?",
            ask_prices=[0.20, 0.20, 0.15, 0.15, 0.15],
        )
        opps = detect_multi_outcome_arbs([market], min_profit_pct=0.5)
        assert len(opps) == 1
        opp = opps[0]
        assert opp.strategy == StrategyType.MULTI_OUTCOME
        assert opp.cost_to_enter == pytest.approx(0.85)
        assert opp.guaranteed_payout == 1.0
        # fees = 0.85 * 0.02 = 0.017
        assert opp.fees == pytest.approx(0.85 * 0.02)
        assert opp.net_spread > 0
        assert len(opp.legs) == 5

    def test_no_arb_when_asks_sum_to_one(self):
        """Asks summing to exactly 1.0."""
        market = _make_multi_outcome_market(
            "elec2",
            "Election 2?",
            ask_prices=[0.40, 0.30, 0.30],
        )
        opps = detect_multi_outcome_arbs([market])
        assert len(opps) == 0

    def test_sell_all_profitable(self):
        """Bids summing to > 1.0 means selling all is profitable."""
        market = _make_multi_outcome_market(
            "elec3",
            "Election with over-priced bids?",
            ask_prices=[0.40, 0.35, 0.35],  # asks sum = 1.10, no buy arb
            bid_prices=[0.38, 0.34, 0.34],  # bids sum = 1.06 > 1.0
        )
        opps = detect_multi_outcome_arbs([market], min_profit_pct=0.5)
        # Check for sell-side arb
        sell_opps = [o for o in opps if o.metadata.get("direction") == "sell_all"]
        assert len(sell_opps) == 1
        opp = sell_opps[0]
        assert opp.guaranteed_payout == pytest.approx(1.06)
        assert opp.cost_to_enter == pytest.approx(1.0)

    def test_binary_market_ignored(self):
        """Strategy 2D only processes markets with 3+ outcomes."""
        market = _make_binary_market("bin1", "Binary?", ask_yes=0.40, ask_no=0.40)
        opps = detect_multi_outcome_arbs([market])
        assert len(opps) == 0

    def test_fees_wipe_out_small_spread(self):
        """Small spread consumed by fees on 5 legs."""
        # asks sum = 0.98, gross spread = 0.02
        # fees = 0.98 * 0.02 = 0.0196 -> net = 0.0004
        # simple_roi = 0.0004 / 0.98 = 0.04% < 0.5%
        market = _make_multi_outcome_market(
            "elec4",
            "Tight election?",
            ask_prices=[0.33, 0.33, 0.32],
        )
        opps = detect_multi_outcome_arbs([market], min_profit_pct=0.5)
        assert len(opps) == 0


# ======================================================================
# Feasibility checks
# ======================================================================


class TestFeasibility:
    def _make_legs(
        self,
        ask_prices: list[float],
        sizes: list[float] | None = None,
        depth_sizes: list[float] | None = None,
    ) -> list[ArbLeg]:
        """Build legs for feasibility testing."""
        if sizes is None:
            sizes = [1.0] * len(ask_prices)
        if depth_sizes is None:
            depth_sizes = [100.0] * len(ask_prices)

        market = NormalizedMarket(
            market_id="feas_test",
            condition_id="cond_feas",
            question="Feasibility test?",
            category="test",
            outcomes=[],
            last_updated=datetime.utcnow(),
        )
        legs = []
        for i, (ask, sz, dsz) in enumerate(zip(ask_prices, sizes, depth_sizes)):
            outcome = _make_outcome(
                f"O{i}",
                best_ask=ask,
                best_bid=ask * 0.95,
                token_id=f"feas_tok_{i}",
                ask_depth=[OrderLevel(price=ask, size=dsz)],
            )
            legs.append(
                ArbLeg(
                    market=market,
                    outcome=outcome,
                    side=Side.BUY,
                    target_price=ask,
                    size=sz,
                )
            )
        return legs

    def test_liquidity_check_sufficient(self):
        legs = self._make_legs([0.45, 0.45], depth_sizes=[100.0, 100.0])
        has_liq, notional = check_liquidity(legs)
        assert has_liq is True
        assert notional > 0

    def test_liquidity_check_empty_book(self):
        """No depth -> insufficient liquidity."""
        market = NormalizedMarket(
            market_id="empty",
            condition_id="cond",
            question="Empty?",
            category="test",
            outcomes=[],
            last_updated=datetime.utcnow(),
        )
        outcome = Outcome(
            token_id="tok_empty",
            label="Yes",
            best_ask=0.0,
            best_bid=0.0,
            ask_depth=[],
            bid_depth=[],
        )
        legs = [ArbLeg(market=market, outcome=outcome, side=Side.BUY, target_price=0.5, size=1.0)]
        has_liq, _ = check_liquidity(legs)
        assert has_liq is False

    def test_fee_calculation(self):
        legs = self._make_legs([0.45, 0.55])
        total = calculate_fees(legs)
        # fee = (0.45 + 0.55) * 0.02 = 0.02
        assert total == pytest.approx(1.0 * 0.02)

    def test_slippage_no_depth(self):
        outcome = _make_outcome("X", best_ask=0.50, ask_depth=[])
        slip = estimate_slippage(outcome, target_size=10.0)
        assert slip == 0.0

    def test_slippage_single_level(self):
        """All fills at best ask -> zero slippage."""
        outcome = _make_outcome(
            "X",
            best_ask=0.50,
            ask_depth=[OrderLevel(price=0.50, size=100.0)],
        )
        slip = estimate_slippage(outcome, target_size=10.0)
        assert slip == pytest.approx(0.0)

    def test_slippage_multiple_levels(self):
        """Walking past the first level incurs slippage."""
        outcome = _make_outcome(
            "X",
            best_ask=0.50,
            ask_depth=[
                OrderLevel(price=0.50, size=5.0),
                OrderLevel(price=0.52, size=10.0),
            ],
        )
        slip = estimate_slippage(outcome, target_size=10.0)
        # Fill: 5 @ 0.50 + 5 @ 0.52 = 2.50 + 2.60 = 5.10
        # avg = 0.51, slippage = (0.51 - 0.50) / 0.50 = 0.02
        assert slip == pytest.approx(0.02)

    def test_staleness_fresh(self):
        market = NormalizedMarket(
            market_id="fresh",
            condition_id="c",
            question="Q?",
            category="",
            outcomes=[],
            last_updated=datetime.utcnow(),
        )
        assert check_staleness([market], max_age_seconds=30) is True

    def test_staleness_stale(self):
        market = NormalizedMarket(
            market_id="stale",
            condition_id="c",
            question="Q?",
            category="",
            outcomes=[],
            last_updated=datetime.utcnow() - timedelta(minutes=5),
        )
        assert check_staleness([market], max_age_seconds=30) is False

    def test_full_feasibility_pass(self):
        """Fully feasible opportunity."""
        market = _make_binary_market(
            "feas_ok",
            "Feasible?",
            ask_yes=0.40,
            ask_no=0.40,
        )
        legs = [
            ArbLeg(
                market=market,
                outcome=market.outcomes[0],
                side=Side.BUY,
                target_price=0.40,
                size=1.0,
            ),
            ArbLeg(
                market=market,
                outcome=market.outcomes[1],
                side=Side.BUY,
                target_price=0.40,
                size=1.0,
            ),
        ]
        opp = ArbOpportunity(
            id="test_feas",
            strategy=StrategyType.INTRA_MARKET,
            legs=legs,
            cost_to_enter=0.80,
            guaranteed_payout=1.0,
            gross_spread=0.20,
            fees=0.016,
            net_spread=0.184,
            max_executable_size=100.0,
            days_to_resolution=30,
            annualized_roi=3.0,
            simple_roi=0.23,
        )
        result = full_feasibility_check(opp)
        assert result["feasible"] is True
        assert result["adjusted_spread"] > 0

    def test_full_feasibility_stale_rejected(self):
        """Stale market data -> rejected."""
        market = NormalizedMarket(
            market_id="stale_feas",
            condition_id="c",
            question="Stale?",
            category="test",
            outcomes=[
                _make_outcome("Yes", best_ask=0.40, ask_depth=[OrderLevel(price=0.40, size=50)]),
            ],
            last_updated=datetime.utcnow() - timedelta(minutes=2),
        )
        legs = [
            ArbLeg(market=market, outcome=market.outcomes[0], side=Side.BUY, target_price=0.40, size=1.0)
        ]
        opp = ArbOpportunity(
            id="test_stale",
            strategy=StrategyType.INTRA_MARKET,
            legs=legs,
            cost_to_enter=0.40,
            guaranteed_payout=1.0,
            gross_spread=0.60,
            fees=0.008,
            net_spread=0.592,
            max_executable_size=50.0,
            days_to_resolution=30,
            annualized_roi=20.0,
            simple_roi=1.48,
        )
        result = full_feasibility_check(opp)
        assert result["feasible"] is False
        assert "stale" in result["reason"].lower()


# ======================================================================
# Edge cases
# ======================================================================


class TestEdgeCases:
    def test_empty_market_list(self):
        assert detect_intra_market_arbs([]) == []
        assert detect_multi_outcome_arbs([]) == []

    def test_single_outcome_market_skipped(self):
        market = NormalizedMarket(
            market_id="solo",
            condition_id="c",
            question="Only one?",
            category="test",
            outcomes=[_make_outcome("Yes", best_ask=0.50)],
            last_updated=datetime.utcnow(),
        )
        assert detect_intra_market_arbs([market]) == []

    def test_roi_with_very_short_horizon(self):
        """1-day horizon should produce very high annualized ROI."""
        metrics = calculate_arb_metrics(
            cost_to_enter=0.90,
            guaranteed_payout=1.0,
            days_to_resolution=1,
            fees=0.018,
        )
        # simple_roi ~ 0.082/0.90 ~ 9.1%
        # annualized = (1.091)^365 - 1 -> extremely large
        assert metrics["annualized_roi"] >= 100  # >= 10,000% (capped at 100.0)
