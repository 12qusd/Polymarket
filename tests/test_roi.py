"""Tests for time-adjusted ROI calculation and filtering."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pytest

from arb_engine.roi import compute_annualized_roi, filter_by_time_adjusted_roi
from polymarket.models import (
    ArbLeg,
    ArbOpportunity,
    NormalizedMarket,
    Outcome,
    Side,
    StrategyType,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_opp(
    simple_roi: float,
    days_to_resolution: int,
    end_date: datetime | None = None,
) -> ArbOpportunity:
    """Create a minimal ArbOpportunity for testing."""
    market = NormalizedMarket(
        market_id="m1",
        condition_id="c1",
        question="Test?",
        category="test",
        outcomes=[Outcome(token_id="t1", label="Yes", best_ask=0.50)],
        end_date=end_date,
    )
    leg = ArbLeg(
        market=market,
        outcome=market.outcomes[0],
        side=Side.BUY,
        target_price=0.50,
        size=10.0,
    )
    return ArbOpportunity(
        id="opp-1",
        strategy=StrategyType.INTRA_MARKET,
        legs=[leg],
        cost_to_enter=0.95,
        guaranteed_payout=1.0,
        gross_spread=0.05,
        fees=0.0,
        net_spread=0.05,
        max_executable_size=100.0,
        days_to_resolution=days_to_resolution,
        annualized_roi=0.0,  # will be recomputed
        simple_roi=simple_roi,
        end_date=end_date,
    )


# ---------------------------------------------------------------------------
# Tests for compute_annualized_roi
# ---------------------------------------------------------------------------


class TestComputeAnnualizedRoi:
    """Unit tests for the compute_annualized_roi function."""

    def test_same_day_resolution(self):
        """Edge case: same-day resolution (hold_days=0 clamped to 1)."""
        result = compute_annualized_roi(0.05, 0)
        # (1.05)^365 - 1 is enormous; should be capped at 100.0
        assert result == 100.0

    def test_one_day_resolution(self):
        """Hold_days=1: even small ROI annualizes to a huge number."""
        result = compute_annualized_roi(0.01, 1)
        # (1.01)^365 - 1 ~ 37.78
        assert result > 30.0
        assert result <= 100.0

    def test_seven_day_resolution_15pct(self):
        """7-day resolution with 15% raw ROI should yield very high annualized ROI."""
        result = compute_annualized_roi(0.15, 7)
        # (1.15)^(365/7) - 1 ~ extremely high
        assert result > 1.0  # > 100% annualized

    def test_30_day_boundary(self):
        """30-day resolution: check the annualized value is reasonable."""
        result = compute_annualized_roi(0.05, 30)
        # (1.05)^(365/30) - 1 ≈ 0.811
        assert 0.7 < result < 1.0

    def test_365_day_resolution(self):
        """365-day resolution: annualized ROI equals raw ROI."""
        result = compute_annualized_roi(0.15, 365)
        assert abs(result - 0.15) < 1e-9

    def test_total_loss(self):
        """raw_roi <= -1.0 should return -1.0."""
        assert compute_annualized_roi(-1.0, 30) == -1.0
        assert compute_annualized_roi(-1.5, 10) == -1.0

    def test_negative_roi(self):
        """Negative but not total loss."""
        result = compute_annualized_roi(-0.10, 30)
        assert result < 0
        assert result > -1.0

    def test_overflow_cap(self):
        """Very large ROI over 1 day should be capped at 100.0."""
        result = compute_annualized_roi(5.0, 1)
        assert result == 100.0


# ---------------------------------------------------------------------------
# Tests for filter_by_time_adjusted_roi
# ---------------------------------------------------------------------------


class TestFilterByTimeAdjustedRoi:
    """Unit tests for the filter_by_time_adjusted_roi function."""

    def test_seven_day_passes_at_15pct(self):
        """7-day resolution with 15% raw ROI should pass the default filter."""
        opp = _make_opp(simple_roi=0.15, days_to_resolution=7)
        result = filter_by_time_adjusted_roi([opp])
        assert len(result) == 1
        assert result[0].hold_days == 7
        assert result[0].annualized_roi > 0.15

    def test_30_day_boundary_passes(self):
        """Exactly 30 days should NOT be filtered by max_resolution_days (<=)."""
        opp = _make_opp(simple_roi=0.05, days_to_resolution=30)
        # annualized of 5% over 30 days ≈ 81%, well above 15%
        result = filter_by_time_adjusted_roi([opp], max_resolution_days=30)
        assert len(result) == 1

    def test_31_day_filtered_by_resolution(self):
        """> 30 days should be filtered by MAX_RESOLUTION_DAYS default."""
        opp = _make_opp(simple_roi=0.15, days_to_resolution=31)
        result = filter_by_time_adjusted_roi([opp], max_resolution_days=30)
        assert len(result) == 0

    def test_365_day_at_15pct_passes_barely(self):
        """365 days with 15% raw ROI = 15% annualized, should pass at threshold."""
        opp = _make_opp(simple_roi=0.15, days_to_resolution=365)
        result = filter_by_time_adjusted_roi(
            [opp],
            min_annualized_roi=0.15,
            max_resolution_days=365,
        )
        assert len(result) == 1
        assert abs(result[0].annualized_roi - 0.15) < 1e-9

    def test_365_day_below_threshold_filtered(self):
        """365 days with 14% raw ROI = 14% annualized, below 15% threshold."""
        opp = _make_opp(simple_roi=0.14, days_to_resolution=365)
        result = filter_by_time_adjusted_roi(
            [opp],
            min_annualized_roi=0.15,
            max_resolution_days=365,
        )
        assert len(result) == 0

    def test_same_day_resolution_passes(self):
        """Same-day resolution edge case: hold_days=0 clamped to 1, high annualized."""
        opp = _make_opp(simple_roi=0.01, days_to_resolution=0)
        # days_to_resolution=0 but clamped in compute_annualized_roi
        # However, filter checks days > max_resolution_days first.
        # 0 <= 30, so not filtered by resolution. Annualized is huge.
        result = filter_by_time_adjusted_roi([opp])
        assert len(result) == 1

    def test_sorted_by_annualized_roi_descending(self):
        """Output should be sorted by annualized ROI descending."""
        opp_a = _make_opp(simple_roi=0.05, days_to_resolution=7)
        opp_b = _make_opp(simple_roi=0.10, days_to_resolution=7)
        # Give them unique ids
        opp_a.id = "a"
        opp_b.id = "b"

        result = filter_by_time_adjusted_roi([opp_a, opp_b])
        assert len(result) == 2
        assert result[0].annualized_roi >= result[1].annualized_roi
        assert result[0].id == "b"

    def test_low_annualized_roi_filtered(self):
        """Low raw ROI over a long period should be filtered."""
        opp = _make_opp(simple_roi=0.001, days_to_resolution=28)
        # (1.001)^(365/28) - 1 ≈ 0.0131 = 1.3%, below 15%
        result = filter_by_time_adjusted_roi([opp])
        assert len(result) == 0

    def test_empty_list(self):
        """Empty input should return empty output."""
        assert filter_by_time_adjusted_roi([]) == []

    def test_custom_thresholds(self):
        """Custom thresholds should be respected."""
        opp = _make_opp(simple_roi=0.05, days_to_resolution=60)
        # Default max_resolution_days=30 would filter this out
        # With max_resolution_days=90 and lower min, it should pass
        result = filter_by_time_adjusted_roi(
            [opp],
            min_annualized_roi=0.10,
            max_resolution_days=90,
        )
        # (1.05)^(365/60) - 1 ≈ 0.339 = 33.9%, above 10%
        assert len(result) == 1
