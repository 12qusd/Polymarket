"""Position tracking and PnL API routes."""

from __future__ import annotations

import json
from typing import Any, Optional

from fastapi import APIRouter, Query

from polymarket.database import get_connection

router = APIRouter()


@router.get("/")
async def list_positions(
    status: Optional[str] = Query(None, description="Filter by status: open, resolved, unwound"),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    """List tracked positions."""
    with get_connection() as conn:
        query = "SELECT * FROM positions WHERE 1=1"
        params: list[Any] = []

        if status:
            query += " AND status = ?"
            params.append(status)

        query += " ORDER BY entry_time DESC LIMIT ?"
        params.append(limit)

        rows = conn.execute(query, params).fetchall()
        results = []
        for r in rows:
            d = dict(r)
            for field in ("legs_json", "market_ids_json"):
                if field in d and isinstance(d[field], str):
                    try:
                        d[field.replace("_json", "")] = json.loads(d[field])
                    except json.JSONDecodeError:
                        pass
            results.append(d)

        return {"data": results, "count": len(results)}


@router.get("/pnl")
async def get_pnl_summary() -> dict[str, Any]:
    """Get aggregate PnL summary."""
    with get_connection() as conn:
        resolved = conn.execute(
            """
            SELECT
                COUNT(*) as count,
                COALESCE(SUM(realized_pnl), 0) as total_pnl,
                COALESCE(SUM(entry_cost), 0) as total_invested
            FROM positions WHERE status = 'resolved'
            """
        ).fetchone()

        open_pos = conn.execute(
            """
            SELECT
                COUNT(*) as count,
                COALESCE(SUM(entry_cost), 0) as total_locked,
                COALESCE(SUM(expected_payout - entry_cost), 0) as expected_profit
            FROM positions WHERE status = 'open'
            """
        ).fetchone()

        return {
            "resolved": {
                "count": resolved["count"],
                "realized_pnl": round(resolved["total_pnl"], 4),
                "total_invested": round(resolved["total_invested"], 4),
                "roi_pct": round(
                    resolved["total_pnl"] / resolved["total_invested"] * 100, 2
                ) if resolved["total_invested"] > 0 else 0,
            },
            "open": {
                "count": open_pos["count"],
                "capital_locked": round(open_pos["total_locked"], 4),
                "expected_profit": round(open_pos["expected_profit"], 4),
            },
        }


@router.get("/capital")
async def get_capital_utilization() -> dict[str, Any]:
    """Get current capital utilization stats."""
    from polymarket.config import DEFAULT_CONFIG

    with get_connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(entry_cost), 0) as total FROM positions WHERE status = 'open'"
        ).fetchone()
        total_locked = row["total"]

    max_exp = DEFAULT_CONFIG.max_total_exposure
    return {
        "total_locked": round(total_locked, 4),
        "max_exposure": max_exp,
        "utilization_pct": round(total_locked / max_exp * 100, 2) if max_exp > 0 else 0,
        "available": round(max(0, max_exp - total_locked), 4),
    }


@router.get("/{position_id}")
async def get_position(position_id: str) -> dict[str, Any]:
    """Get a single position by ID."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM positions WHERE id = ?", (position_id,)
        ).fetchone()
        if row is None:
            return {"error": "Position not found"}

        d = dict(row)
        for field in ("legs_json", "market_ids_json"):
            if field in d and isinstance(d[field], str):
                try:
                    d[field.replace("_json", "")] = json.loads(d[field])
                except json.JSONDecodeError:
                    pass
        return d
