"""Market data API routes."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Query

from polymarket.database import get_connection, get_all_markets

router = APIRouter()


@router.get("/")
async def list_markets(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    category: Optional[str] = Query(None),
) -> dict[str, Any]:
    """List stored markets with optional filtering."""
    with get_connection() as conn:
        query = "SELECT * FROM markets WHERE 1=1"
        params: list[Any] = []

        if category:
            query += " AND category = ?"
            params.append(category)

        query += " ORDER BY last_updated DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        rows = conn.execute(query, params).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) as cnt FROM markets" + (" WHERE category = ?" if category else ""),
            [category] if category else [],
        ).fetchone()

        return {
            "data": [dict(r) for r in rows],
            "total": total["cnt"],
            "limit": limit,
            "offset": offset,
        }


@router.get("/{market_id}")
async def get_market(market_id: str) -> dict[str, Any]:
    """Get a single market by ID."""
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM markets WHERE market_id = ?", (market_id,)).fetchone()
        if row is None:
            return {"error": "Market not found"}
        return dict(row)


@router.get("/categories/list")
async def list_categories() -> list[str]:
    """Get all unique market categories."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT category FROM markets WHERE category != '' ORDER BY category"
        ).fetchall()
        return [r["category"] for r in rows]


@router.get("/stats/overview")
async def market_stats() -> dict[str, Any]:
    """Get market statistics overview."""
    with get_connection() as conn:
        total = conn.execute("SELECT COUNT(*) as cnt FROM markets").fetchone()["cnt"]
        stale = conn.execute(
            """
            SELECT COUNT(*) as cnt FROM markets
            WHERE datetime(last_updated) < datetime('now', '-5 minutes')
            """
        ).fetchone()["cnt"]
        by_category = conn.execute(
            """
            SELECT category, COUNT(*) as cnt FROM markets
            WHERE category != '' GROUP BY category ORDER BY cnt DESC LIMIT 10
            """
        ).fetchall()

        return {
            "total_markets": total,
            "stale_markets": stale,
            "fresh_markets": total - stale,
            "by_category": [{"category": r["category"], "count": r["cnt"]} for r in by_category],
        }
