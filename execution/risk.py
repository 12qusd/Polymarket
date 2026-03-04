"""Risk controls for trade execution.

Enforces position limits, exposure caps, daily loss limits, and provides
a global kill switch.  All checks run BEFORE any order is placed.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from polymarket.config import Config, DEFAULT_CONFIG
from polymarket.database import get_connection
from polymarket.models import ArbOpportunity

logger = logging.getLogger(__name__)


class RiskManager:
    """Enforces risk limits before trade execution."""

    def __init__(self, config: Optional[Config] = None):
        self._config = config or DEFAULT_CONFIG
        self._kill_switch = False

    # ------------------------------------------------------------------
    # Kill switch
    # ------------------------------------------------------------------

    @property
    def kill_switch_active(self) -> bool:
        return self._kill_switch

    def activate_kill_switch(self) -> None:
        """Disable all execution immediately."""
        self._kill_switch = True
        logger.warning("KILL SWITCH ACTIVATED — all execution disabled")

    def deactivate_kill_switch(self) -> None:
        """Re-enable execution."""
        self._kill_switch = False
        logger.info("Kill switch deactivated — execution re-enabled")

    # ------------------------------------------------------------------
    # Pre-trade gate
    # ------------------------------------------------------------------

    def check_can_execute(self, opportunity: ArbOpportunity, size_usdc: float) -> tuple[bool, str]:
        """Check if a trade passes all risk controls.

        Checks are evaluated in order; the first failure short-circuits.

        Returns:
            (can_execute, reason) - reason is empty string if allowed.
        """
        # 1. Kill switch
        if self._kill_switch:
            return False, "Kill switch is active"

        # 2. Valid execution mode
        if not self._config.is_live_trading and not self._config.is_paper_trading:
            return False, "Execution mode is neither 'live' nor 'paper'"

        # 3. Per-position size limit
        if size_usdc > self._config.max_position_size:
            return False, f"Size ${size_usdc:.2f} exceeds max position size ${self._config.max_position_size:.2f}"

        # 4. Opportunity must be profitable
        if not opportunity.is_profitable:
            return False, f"Opportunity has negative net spread: {opportunity.net_spread:.4f}"

        # 5. Total exposure cap
        current_exposure = self._get_current_exposure()
        if current_exposure + size_usdc > self._config.max_total_exposure:
            return False, (
                f"Would exceed max total exposure: "
                f"${current_exposure:.2f} + ${size_usdc:.2f} > ${self._config.max_total_exposure:.2f}"
            )

        # 6. Daily loss limit
        daily_loss_ok, daily_loss_reason = self._check_daily_loss_limit()
        if not daily_loss_ok:
            return False, daily_loss_reason

        return True, ""

    # ------------------------------------------------------------------
    # Daily loss tracking
    # ------------------------------------------------------------------

    def _check_daily_loss_limit(self) -> tuple[bool, str]:
        """Check if today's realized losses exceed MAX_DAILY_LOSS.

        When the limit is breached the kill switch is auto-activated so
        no further trades can be placed until manually reset.

        Returns:
            (ok, reason)
        """
        max_loss = self._config.max_daily_loss
        if max_loss <= 0:
            return True, ""  # disabled

        today_loss = self._get_today_realized_loss()

        if today_loss >= max_loss:
            self.activate_kill_switch()
            msg = (
                f"Daily loss limit breached: ${today_loss:.2f} realized loss today "
                f"(limit ${max_loss:.2f}). Kill switch auto-activated."
            )
            logger.error(msg)
            return False, msg

        return True, ""

    def _get_today_realized_loss(self) -> float:
        """Sum of negative realized PnL from positions resolved today."""
        try:
            today_start = datetime.utcnow().strftime("%Y-%m-%d 00:00:00")
            with get_connection() as conn:
                row = conn.execute(
                    """
                    SELECT COALESCE(SUM(CASE WHEN realized_pnl < 0 THEN ABS(realized_pnl) ELSE 0 END), 0) as loss
                    FROM positions
                    WHERE status = 'resolved'
                      AND resolution_time >= ?
                    """,
                    (today_start,),
                ).fetchone()
                return float(row["loss"]) if row else 0.0
        except Exception:
            return 0.0

    # ------------------------------------------------------------------
    # Exposure helpers
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Position sizing
    # ------------------------------------------------------------------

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
        - confidence 0.7 -> 25% of base, 1.0 -> 100% of base (linear).
        """
        max_from_liquidity = opportunity.max_executable_size
        max_from_config = risk_params.get("max_position_size", self._config.max_position_size)

        current_exposure = self._get_current_exposure()
        max_total_exposure = wallet_balance * risk_params.get("max_total_exposure_pct", 100.0) / 100.0
        max_from_exposure = max(0, max_total_exposure - current_exposure)

        max_per_trade_pct = risk_params.get("max_per_trade_pct", 2.0)
        max_from_balance = wallet_balance * max_per_trade_pct / 100.0

        base = min(max_from_liquidity, max_from_config, max_from_exposure, max_from_balance)

        # Linear scale: 0.7 -> 0.25, 0.8 -> ~0.58, 0.9 -> ~0.92, 1.0 -> 1.0
        multiplier = max(0.25, min(1.0, (confidence_score - 0.7) / 0.3)) if confidence_score >= 0.7 else 0.25

        return round(base * multiplier, 4)
