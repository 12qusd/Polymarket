"""Position tracking and PnL calculation.

Tracks open arb positions, monitors resolution status,
and calculates realized/unrealized PnL.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Optional

from polymarket.config import Config, DEFAULT_CONFIG
from polymarket.database import get_connection
from polymarket.models import Position, PositionStatus

logger = logging.getLogger(__name__)


class PositionTracker:
    """Tracks all open and resolved arbitrage positions."""

    def __init__(self, config: Optional[Config] = None):
        self._config = config or DEFAULT_CONFIG

    def get_open_positions(self) -> list[dict[str, Any]]:
        """Fetch all positions with status 'open'."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM positions WHERE status = ? ORDER BY entry_time DESC",
                (PositionStatus.OPEN.value,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_all_positions(self) -> list[dict[str, Any]]:
        """Fetch all positions regardless of status."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM positions ORDER BY entry_time DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_position(self, position_id: str) -> Optional[dict[str, Any]]:
        """Fetch a single position by ID."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM positions WHERE id = ?", (position_id,)
            ).fetchone()
            return dict(row) if row else None

    def update_status(self, position_id: str, status: PositionStatus) -> None:
        """Update a position's status."""
        with get_connection() as conn:
            conn.execute(
                "UPDATE positions SET status = ? WHERE id = ?",
                (status.value, position_id),
            )

    def resolve_position(
        self,
        position_id: str,
        realized_pnl: float,
        resolution_time: Optional[datetime] = None,
    ) -> None:
        """Mark a position as resolved and record PnL."""
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE positions
                SET status = ?, realized_pnl = ?, resolution_time = ?
                WHERE id = ?
                """,
                (
                    PositionStatus.RESOLVED.value,
                    realized_pnl,
                    (resolution_time or datetime.utcnow()).isoformat(),
                    position_id,
                ),
            )

    def get_pnl_summary(self) -> dict[str, Any]:
        """Calculate aggregate PnL across all positions."""
        with get_connection() as conn:
            # Realized PnL from resolved positions
            resolved = conn.execute(
                """
                SELECT
                    COUNT(*) as count,
                    COALESCE(SUM(realized_pnl), 0) as total_pnl,
                    COALESCE(SUM(entry_cost), 0) as total_invested
                FROM positions
                WHERE status = ?
                """,
                (PositionStatus.RESOLVED.value,),
            ).fetchone()

            # Open positions
            open_pos = conn.execute(
                """
                SELECT
                    COUNT(*) as count,
                    COALESCE(SUM(entry_cost), 0) as total_locked,
                    COALESCE(SUM(expected_payout - entry_cost), 0) as expected_profit
                FROM positions
                WHERE status = ?
                """,
                (PositionStatus.OPEN.value,),
            ).fetchone()

            return {
                "resolved_count": resolved["count"],
                "realized_pnl": resolved["total_pnl"],
                "total_invested": resolved["total_invested"],
                "realized_roi": (
                    resolved["total_pnl"] / resolved["total_invested"]
                    if resolved["total_invested"] > 0
                    else 0
                ),
                "open_count": open_pos["count"],
                "capital_locked": open_pos["total_locked"],
                "expected_unrealized_profit": open_pos["expected_profit"],
            }

    def get_execution_log(self, limit: int = 50) -> list[dict[str, Any]]:
        """Fetch recent execution log entries."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM execution_log ORDER BY timestamp DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_capital_utilization(self) -> dict[str, float]:
        """Calculate current capital utilization."""
        open_positions = self.get_open_positions()
        total_locked = sum(p.get("entry_cost", 0) for p in open_positions)

        return {
            "total_locked": total_locked,
            "max_exposure": self._config.max_total_exposure,
            "utilization_pct": (
                (total_locked / self._config.max_total_exposure * 100)
                if self._config.max_total_exposure > 0
                else 0
            ),
            "available": max(0, self._config.max_total_exposure - total_locked),
        }
