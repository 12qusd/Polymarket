"""Shared data models for the Polymarket arbitrage system.

These models are the contract between Phase 1 (data ingestion) and Phase 2 (arb engine).
All modules import from here to ensure consistency.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class StrategyType(str, Enum):
    INTRA_MARKET = "intra_market"           # 2A: YES+NO < 1.0
    CROSS_MARKET = "cross_market"           # 2B: Same event, different markets
    COMPLEMENTARY = "complementary"         # 2C: Logically related events
    MULTI_OUTCOME = "multi_outcome"         # 2D: N outcomes sum < 1.0
    CALENDAR = "calendar"                   # 2E: Time-decay / temporal ordering
    AI_IDEATION = "ai_ideation"             # AI-discovered opportunities


class PositionStatus(str, Enum):
    OPEN = "open"
    PENDING_RESOLUTION = "pending_resolution"
    RESOLVED = "resolved"
    UNWOUND = "unwound"


@dataclass
class OrderLevel:
    """Single price level in an order book."""
    price: float
    size: float


@dataclass
class Outcome:
    """Single outcome within a market."""
    token_id: str
    label: str
    last_price: float = 0.0
    best_bid: float = 0.0
    best_ask: float = 0.0
    bid_depth: list[OrderLevel] = field(default_factory=list)
    ask_depth: list[OrderLevel] = field(default_factory=list)

    @property
    def mid_price(self) -> float:
        if self.best_bid > 0 and self.best_ask > 0:
            return (self.best_bid + self.best_ask) / 2
        return self.last_price

    @property
    def spread(self) -> float:
        if self.best_bid > 0 and self.best_ask > 0:
            return self.best_ask - self.best_bid
        return 0.0

    def liquidity_within_pct(self, pct: float = 5.0) -> float:
        """Sum of resting order depth within pct% of mid price."""
        mid = self.mid_price
        if mid <= 0:
            return 0.0
        total = 0.0
        for level in self.bid_depth:
            if level.price >= mid * (1 - pct / 100):
                total += level.size * level.price
        for level in self.ask_depth:
            if level.price <= mid * (1 + pct / 100):
                total += level.size * level.price
        return total


@dataclass
class NormalizedMarket:
    """Canonical representation of a Polymarket market.

    This is the primary data structure that flows from the data layer
    into the arbitrage engine.
    """
    market_id: str
    condition_id: str
    question: str
    category: str
    outcomes: list[Outcome]
    end_date: Optional[datetime] = None
    volume_24h: float = 0.0
    liquidity: float = 0.0
    tags: list[str] = field(default_factory=list)
    resolution_source: str = ""
    neg_risk: bool = False
    last_updated: Optional[datetime] = None

    @property
    def is_binary(self) -> bool:
        return len(self.outcomes) == 2

    @property
    def is_stale(self) -> bool:
        """True if data is older than 5 minutes."""
        if self.last_updated is None:
            return True
        return (datetime.utcnow() - self.last_updated).total_seconds() > 300

    @property
    def days_to_resolution(self) -> int:
        if self.end_date is None:
            return 365  # default assumption for undated markets
        delta = self.end_date - datetime.utcnow()
        return max(int(delta.total_seconds() / 86400), 1)

    @property
    def total_ask_sum(self) -> float:
        """Sum of best ask prices across all outcomes."""
        return sum(o.best_ask for o in self.outcomes if o.best_ask > 0)


@dataclass
class ArbLeg:
    """Single leg of an arbitrage trade."""
    market: NormalizedMarket
    outcome: Outcome
    side: Side
    target_price: float
    size: float

    @property
    def cost(self) -> float:
        return self.target_price * self.size


@dataclass
class ArbOpportunity:
    """Detected arbitrage opportunity across one or more markets.

    This is the output of the arb detection engine and the input
    to the execution module.
    """
    id: str
    strategy: StrategyType
    legs: list[ArbLeg]
    cost_to_enter: float       # total capital deployed across all legs
    guaranteed_payout: float   # what you receive at resolution
    gross_spread: float        # payout - cost (before fees)
    fees: float                # estimated total fees across legs
    net_spread: float          # gross_spread - fees
    max_executable_size: float  # min liquidity across all legs
    days_to_resolution: int
    annualized_roi: float
    simple_roi: float
    end_date: Optional[datetime] = None
    hold_days: int = 0
    description: str = ""
    detected_at: Optional[datetime] = None
    metadata: dict = field(default_factory=dict)

    @property
    def capital_required(self) -> float:
        return self.cost_to_enter

    @property
    def is_profitable(self) -> bool:
        return self.net_spread > 0


@dataclass
class CrossMarketArb(ArbOpportunity):
    """Extended arb data for cross-market opportunities (Strategy 2B)."""
    market_a_id: str = ""
    market_b_id: str = ""
    outcome_mapping: dict[str, str] = field(default_factory=dict)
    similarity_score: float = 0.0


@dataclass
class ExecutionResult:
    """Result of attempting to execute an arbitrage."""
    opportunity_id: str
    success: bool
    legs_filled: list[dict] = field(default_factory=list)
    legs_failed: list[dict] = field(default_factory=list)
    total_cost: float = 0.0
    errors: list[str] = field(default_factory=list)
    timestamp: Optional[datetime] = None
    dry_run: bool = True


@dataclass
class Position:
    """Tracked position from an executed arbitrage."""
    id: str
    opportunity_id: str
    strategy: StrategyType
    status: PositionStatus
    legs: list[dict]  # serialized ArbLeg data
    entry_cost: float
    expected_payout: float
    entry_time: datetime
    resolution_time: Optional[datetime] = None
    realized_pnl: Optional[float] = None
    market_ids: list[str] = field(default_factory=list)


# Constants
POLYMARKET_TAKER_FEE_PCT = 2.0  # 2% taker fee on CLOB
POLYMARKET_CHAIN_ID = 137       # Polygon
