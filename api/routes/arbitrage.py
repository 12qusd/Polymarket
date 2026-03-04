"""Arbitrage scanning and opportunity API routes."""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from fastapi import APIRouter, Query

from polymarket.database import get_connection, get_active_opportunities

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/opportunities")
async def list_opportunities(
    strategy: Optional[str] = Query(None, description="Filter by strategy type"),
    min_roi: float = Query(0, description="Minimum annualized ROI"),
    active_only: bool = Query(True, description="Only show active opportunities"),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    """List detected arbitrage opportunities."""
    with get_connection() as conn:
        query = "SELECT * FROM opportunities WHERE 1=1"
        params: list[Any] = []

        if active_only:
            query += " AND still_active = 1"

        if strategy:
            query += " AND strategy = ?"
            params.append(strategy)

        if min_roi > 0:
            query += " AND annualized_roi >= ?"
            params.append(min_roi / 100)  # Convert percentage to decimal

        query += " ORDER BY annualized_roi DESC LIMIT ?"
        params.append(limit)

        rows = conn.execute(query, params).fetchall()
        results = []
        for r in rows:
            d = dict(r)
            # Parse JSON fields
            for field in ("legs_json", "metadata_json"):
                if field in d and isinstance(d[field], str):
                    try:
                        d[field.replace("_json", "")] = json.loads(d[field])
                    except json.JSONDecodeError:
                        d[field.replace("_json", "")] = {}
            results.append(d)

        return {
            "data": results,
            "count": len(results),
        }


@router.get("/opportunities/{opp_id}")
async def get_opportunity(opp_id: str) -> dict[str, Any]:
    """Get detailed view of a single opportunity."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM opportunities WHERE id = ?", (opp_id,)
        ).fetchone()
        if row is None:
            return {"error": "Opportunity not found"}

        d = dict(row)
        for field in ("legs_json", "metadata_json"):
            if field in d and isinstance(d[field], str):
                try:
                    d[field.replace("_json", "")] = json.loads(d[field])
                except json.JSONDecodeError:
                    d[field.replace("_json", "")] = {}
        return d


@router.get("/strategies")
async def list_strategies() -> list[dict[str, Any]]:
    """List available strategy types with counts."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT strategy, COUNT(*) as count,
                   AVG(annualized_roi) as avg_roi,
                   MAX(annualized_roi) as max_roi
            FROM opportunities
            WHERE still_active = 1
            GROUP BY strategy
            ORDER BY count DESC
            """
        ).fetchall()
        return [
            {
                "strategy": r["strategy"],
                "active_count": r["count"],
                "avg_annualized_roi": round(r["avg_roi"] * 100, 2) if r["avg_roi"] else 0,
                "max_annualized_roi": round(r["max_roi"] * 100, 2) if r["max_roi"] else 0,
            }
            for r in rows
        ]


@router.post("/opportunities/{opp_id}/analyze")
async def analyze_opportunity_endpoint(opp_id: str) -> dict[str, Any]:
    """Run AI analysis on an arbitrage opportunity using Claude."""
    from arb_engine.analyzer import analyze_opportunity

    # Load the opportunity
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM opportunities WHERE id = ?", (opp_id,)
        ).fetchone()
        if row is None:
            return {"error": "Opportunity not found"}

        opp = dict(row)
        for field in ("legs_json", "metadata_json"):
            if field in opp and isinstance(opp[field], str):
                try:
                    opp[field.replace("_json", "")] = json.loads(opp[field])
                except json.JSONDecodeError:
                    opp[field.replace("_json", "")] = {}

        # Extract unique market IDs from legs
        legs = opp.get("legs", [])
        market_ids = list({leg.get("market_id") for leg in legs if leg.get("market_id")})

        # Fetch underlying markets
        markets = []
        for mid in market_ids:
            mrow = conn.execute("SELECT * FROM markets WHERE market_id = ?", (mid,)).fetchone()
            if mrow:
                markets.append(dict(mrow))

    # Run the analysis
    logger.info("Running Claude analysis on opportunity %s", opp_id)
    result = analyze_opportunity(opp, markets)

    # Persist to DB
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO opportunity_analyses
            (opportunity_id, analysis_text, recommendation, confidence_score,
             risk_factors_json, model_used, cost_usd)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                opp_id,
                result.analysis_text,
                result.recommendation,
                result.confidence_score,
                json.dumps(result.risk_factors),
                result.model_used,
                result.cost_usd,
            ),
        )

    return {
        "opportunity_id": opp_id,
        "recommendation": result.recommendation,
        "confidence_score": result.confidence_score,
        "analysis_text": result.analysis_text,
        "risk_factors": result.risk_factors,
        "model_used": result.model_used,
        "cost_usd": result.cost_usd,
    }


@router.get("/opportunities/{opp_id}/analysis")
async def get_analysis(opp_id: str) -> dict[str, Any]:
    """Get the most recent AI analysis for an opportunity."""
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT * FROM opportunity_analyses
            WHERE opportunity_id = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (opp_id,),
        ).fetchone()

        if row is None:
            return {"exists": False}

        d = dict(row)
        risk_factors = d.get("risk_factors_json", "[]")
        if isinstance(risk_factors, str):
            try:
                risk_factors = json.loads(risk_factors)
            except json.JSONDecodeError:
                risk_factors = []

        return {
            "exists": True,
            "opportunity_id": d["opportunity_id"],
            "recommendation": d["recommendation"],
            "confidence_score": d["confidence_score"],
            "analysis_text": d["analysis_text"],
            "risk_factors": risk_factors,
            "model_used": d.get("model_used", ""),
            "cost_usd": d.get("cost_usd", 0),
            "created_at": d.get("created_at", ""),
        }


@router.get("/history")
async def opportunity_history(
    hours: int = Query(24, ge=1, le=168),
    strategy: Optional[str] = Query(None),
) -> list[dict[str, Any]]:
    """Get historical opportunity data for spread charts."""
    with get_connection() as conn:
        query = """
            SELECT id, strategy, net_spread, annualized_roi, detected_at, days_to_resolution
            FROM opportunities
            WHERE datetime(detected_at) > datetime('now', ? || ' hours')
        """
        params: list[Any] = [f"-{hours}"]

        if strategy:
            query += " AND strategy = ?"
            params.append(strategy)

        query += " ORDER BY detected_at DESC"
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]
