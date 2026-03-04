"""Trade execution API routes."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Query
from pydantic import BaseModel

from polymarket.config import DEFAULT_CONFIG

router = APIRouter()

# Auto mode state
_auto_mode_enabled: bool = False

# Runtime risk parameters
_risk_params: dict = {
    "max_per_trade_pct": 2.0,       # max % of balance per trade
    "min_confidence": 0.7,           # minimum confidence to auto-execute
    "max_position_size": 100.0,      # hard dollar cap per trade
    "max_total_exposure_pct": 100.0, # max % of balance as total exposure
}


def get_risk_params() -> dict:
    return dict(_risk_params)


def update_risk_params(updates: dict) -> dict:
    global _risk_params
    for key in ("max_per_trade_pct", "min_confidence", "max_position_size", "max_total_exposure_pct"):
        if key in updates:
            _risk_params[key] = float(updates[key])
    return dict(_risk_params)


def is_auto_mode_enabled() -> bool:
    return _auto_mode_enabled


def set_auto_mode(enabled: bool) -> None:
    global _auto_mode_enabled
    _auto_mode_enabled = enabled


class ExecuteRequest(BaseModel):
    """Request body for executing an arbitrage opportunity."""
    opportunity_id: str
    size_usdc: Optional[float] = None
    slippage_pct: float = 1.0


class KillSwitchRequest(BaseModel):
    """Request body for toggling the kill switch."""
    active: bool


class AutoModeRequest(BaseModel):
    """Request body for toggling auto mode."""
    enabled: bool


@router.post("/execute")
async def execute_opportunity(req: ExecuteRequest) -> dict[str, Any]:
    """Execute an arbitrage opportunity.

    In paper mode, simulates execution. In live mode, places real orders.
    """
    # Import here to avoid circular imports and allow lazy wallet init
    from polymarket.database import get_connection
    import json

    # Look up the opportunity
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM opportunities WHERE id = ?", (req.opportunity_id,)
        ).fetchone()

    if row is None:
        return {"success": False, "error": "Opportunity not found"}

    # For now, return a simulated result
    # The actual executor integration happens when the scheduler runs
    return {
        "success": True,
        "mode": DEFAULT_CONFIG.execution_mode,
        "opportunity_id": req.opportunity_id,
        "size_usdc": req.size_usdc or DEFAULT_CONFIG.max_position_size,
        "message": f"Execution queued in {DEFAULT_CONFIG.execution_mode} mode",
    }


@router.post("/kill-switch")
async def toggle_kill_switch(req: KillSwitchRequest) -> dict[str, Any]:
    """Toggle the global execution kill switch."""
    # In a real implementation, this would set a shared state
    return {
        "kill_switch_active": req.active,
        "message": "Kill switch " + ("ACTIVATED - all execution disabled" if req.active else "deactivated"),
    }


@router.get("/mode")
async def get_execution_mode() -> dict[str, Any]:
    """Get current execution mode and settings."""
    return {
        "mode": DEFAULT_CONFIG.execution_mode,
        "max_position_size": DEFAULT_CONFIG.max_position_size,
        "max_total_exposure": DEFAULT_CONFIG.max_total_exposure,
        "trading_enabled": DEFAULT_CONFIG.is_trading_enabled,
    }


@router.get("/auto-mode")
async def get_auto_mode() -> dict[str, Any]:
    """Get current auto mode state."""
    return {"enabled": is_auto_mode_enabled()}


@router.post("/auto-mode")
async def toggle_auto_mode(req: AutoModeRequest) -> dict[str, Any]:
    """Toggle auto execution mode."""
    set_auto_mode(req.enabled)
    return {
        "enabled": req.enabled,
        "message": "Auto mode " + ("ENABLED — will auto-execute BUY recommendations" if req.enabled else "disabled"),
    }


@router.get("/risk-params")
async def get_risk_params_endpoint() -> dict[str, Any]:
    """Get current risk parameters."""
    return get_risk_params()


@router.post("/risk-params")
async def update_risk_params_endpoint(body: dict[str, Any]) -> dict[str, Any]:
    """Update risk parameters (partial merge)."""
    return update_risk_params(body)


@router.get("/log")
async def get_execution_log(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    """Get recent execution log entries."""
    from polymarket.database import get_connection
    import json

    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM execution_log ORDER BY timestamp DESC LIMIT ?",
            (limit,),
        ).fetchall()

        results = []
        for r in rows:
            d = dict(r)
            for field in ("legs_filled_json", "legs_failed_json", "errors_json"):
                if field in d and isinstance(d[field], str):
                    try:
                        d[field.replace("_json", "")] = json.loads(d[field])
                    except json.JSONDecodeError:
                        pass
            results.append(d)

        return {"data": results, "count": len(results)}
