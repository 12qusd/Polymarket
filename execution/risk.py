"""Risk controls for trade execution.

Enforces position limits, exposure caps, and provides a global kill switch.
"""

from __future__ import annotations

import sqlite3
from typing import Optional

from polymarket.config import Config, DEFAULT_CONFIG
from polymarket.database import get_connection
from polymarket.models import ArbOpportunity


class RiskManager:
    """Enforces risk limits before trade execution."""

    def __init__(self, config: Optional[Config] = None):
        self._config = config or DEFAULT_CONFIG
        self._kill_switch = False

    @property
    def kill_switch_active(self) -> bool:
        return self._kill_switch

    def activate_kill_switch(self) -> None:
        """Disable all execution immediately."""
        self._kill_switch = True

    def deactivate_kill_switch(self) -> None:
        """Re-enable execution."""
        self._kill_switch = False

    def check_can_execute(self, opportunity: ArbOpportunity, size_usdc: float) -> tuple[bool, str]:
        """Check if a trade passes all risk controls.

        Returns:
            (can_execute, reason) - reason is empty string if allowed.
        """
        if self._kill_switch:
            return False, "Kill switch is active"

        if not self._config.is_live_trading and not self._config.is_paper_trading:
            return False, "Execution mode is neither 'live' nor 'paper'"

        if size_usdc > self._config.max_position_size:
            return False, f"Size ${size_usdc:.2f} exceeds max position size ${self._config.max_position_size:.2f}"

        if not opportunity.is_profitable:
            return False, f"Opportunity has negative net spread: {opportunity.net_spread:.4f}"

        # Check total exposure
        current_exposure = self._get_current_exposure()
        if current_exposure + size_usdc > self._config.max_total_exposure:
            return False, (
                f"Would exceed max total exposure: "
                f"${current_exposure:.2f} + ${size_usdc:.2f} > ${self._config.max_total_exposure:.2f}"
            )

        return True, ""

    def _get_current_exposure(self) -> float:
        """Sum of entry_cost for all open positions."""
        try:
            with get_connection() as conn:
                row = conn.execute(
                    "SELECT COALESCE(SUM(entry_cost), 0) as total FROM positions WHERE status = 'open'"
                ).fetchone()
                return float(row["total"]) if row else 0.0
        except Exception:
            return 0.0

    def calculate_position_size(self, opportunity: ArbOpportunity) -> float:
        """Calculate safe position size for an opportunity.

        Takes the minimum of:
        - Max executable size from liquidity
        - Max position size from config
        - Remaining exposure headroom
        """
        max_from_liquidity = opportunity.max_executable_size
        max_from_config = self._config.max_position_size

        current_exposure = self._get_current_exposure()
        max_from_exposure = max(0, self._config.max_total_exposure - current_exposure)

        return min(max_from_liquidity, max_from_config, max_from_exposure)

    def calculate_position_size_with_confidence(
        self,
        opportunity: ArbOpportunity,
        confidence_score: float,
        wallet_balance: float,
        risk_params: dict,
    ) -> float:
        """Calculate confidence-scaled position size.

        Applies 4 constraints (takes minimum), then scales by confidence:
        - confidence 0.7 → 25% of base, 1.0 → 100% of base (linear).
        """
        max_from_liquidity = opportunity.max_executable_size
        max_from_config = risk_params.get("max_position_size", self._config.max_position_size)

        current_exposure = self._get_current_exposure()
        max_total_exposure = wallet_balance * risk_params.get("max_total_exposure_pct", 100.0) / 100.0
        max_from_exposure = max(0, max_total_exposure - current_exposure)

        max_per_trade_pct = risk_params.get("max_per_trade_pct", 2.0)
        max_from_balance = wallet_balance * max_per_trade_pct / 100.0

        base = min(max_from_liquidity, max_from_config, max_from_exposure, max_from_balance)

        # Linear scale: 0.7 → 0.25, 0.8 → ~0.58, 0.9 → ~0.92, 1.0 → 1.0
        multiplier = max(0.25, min(1.0, (confidence_score - 0.7) / 0.3)) if confidence_score >= 0.7 else 0.25

        return round(base * multiplier, 4)
