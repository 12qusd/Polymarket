"""Arbitrage strategy implementations (2A through 2E)."""

from arb_engine.strategies.intra_market import detect_intra_market_arbs
from arb_engine.strategies.cross_market import detect_cross_market_arbs
from arb_engine.strategies.complementary import detect_complementary_arbs
from arb_engine.strategies.multi_outcome import detect_multi_outcome_arbs
from arb_engine.strategies.calendar import detect_calendar_arbs

__all__ = [
    "detect_intra_market_arbs",
    "detect_cross_market_arbs",
    "detect_complementary_arbs",
    "detect_multi_outcome_arbs",
    "detect_calendar_arbs",
]
