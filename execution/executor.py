"""Trade execution for Polymarket CLOB arbitrage.

Handles order placement, partial fill detection, and atomic multi-leg execution.
Supports paper trading (default) and live trading modes.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any, Optional

from polymarket.config import Config, DEFAULT_CONFIG
from polymarket.database import get_connection
from polymarket.models import (
    ArbOpportunity,
    ExecutionResult,
    Position,
    PositionStatus,
    Side,
)
from execution.risk import RiskManager
from execution.wallet import WalletManager

logger = logging.getLogger(__name__)


class Executor:
    """Executes arbitrage trades on Polymarket CLOB."""

    def __init__(self, config: Optional[Config] = None):
        self._config = config or DEFAULT_CONFIG
        self._risk = RiskManager(self._config)
        self._wallet: Optional[WalletManager] = None
        self._heartbeat_id = ""

        if self._config.is_trading_enabled:
            try:
                self._wallet = WalletManager(self._config)
            except ValueError:
                logger.warning("Trading credentials not configured. Paper trading only.")

    @property
    def risk_manager(self) -> RiskManager:
        return self._risk

    async def execute_opportunity(
        self,
        opportunity: ArbOpportunity,
        size_usdc: Optional[float] = None,
        slippage_pct: float = 1.0,
    ) -> ExecutionResult:
        """Execute all legs of an arbitrage opportunity.

        In paper mode: logs what would be executed.
        In live mode: places FOK orders via CLOB API.
        """
        if size_usdc is None:
            size_usdc = self._risk.calculate_position_size(opportunity)

        is_paper = self._config.is_paper_trading
        result = ExecutionResult(
            opportunity_id=opportunity.id,
            success=False,
            dry_run=is_paper,
            timestamp=datetime.utcnow(),
        )

        # Risk checks
        can_execute, reason = self._risk.check_can_execute(opportunity, size_usdc)
        if not can_execute:
            result.errors.append(f"Risk check failed: {reason}")
            self._log_execution(result)
            return result

        if is_paper:
            return await self._paper_execute(opportunity, size_usdc, result)
        else:
            return await self._live_execute(opportunity, size_usdc, slippage_pct, result)

    async def _paper_execute(
        self,
        opportunity: ArbOpportunity,
        size_usdc: float,
        result: ExecutionResult,
    ) -> ExecutionResult:
        """Simulate execution without placing real orders."""
        per_leg = size_usdc / len(opportunity.legs)

        for leg in opportunity.legs:
            result.legs_filled.append({
                "token_id": leg.outcome.token_id,
                "side": leg.side.value,
                "price": leg.target_price,
                "size": per_leg / leg.target_price,
                "cost": per_leg,
                "status": "PAPER_FILLED",
            })

        result.success = True
        result.total_cost = size_usdc

        self._log_execution(result)
        self._create_position(opportunity, result)

        logger.info(
            "Paper trade executed: %s | Size: $%.2f | ROI: %.2f%%",
            opportunity.description[:60],
            size_usdc,
            opportunity.annualized_roi * 100,
        )
        return result

    async def _live_execute(
        self,
        opportunity: ArbOpportunity,
        size_usdc: float,
        slippage_pct: float,
        result: ExecutionResult,
    ) -> ExecutionResult:
        """Execute real orders via Polymarket CLOB."""
        if self._wallet is None:
            result.errors.append("Wallet not configured for live trading")
            self._log_execution(result)
            return result

        client = self._wallet.get_client()
        per_leg = size_usdc / len(opportunity.legs)

        from py_clob_client.order_builder.constants import BUY, SELL
        from py_clob_client.clob_types import MarketOrderArgs, OrderType, PartialCreateOrderOptions

        filled_legs = []
        try:
            for leg in opportunity.legs:
                limit_price = leg.target_price * (1 + slippage_pct / 100)
                amount = per_leg

                side_const = BUY if leg.side == Side.BUY else SELL
                tick_size_resp = client.get_tick_size(leg.outcome.token_id)
                tick_str = (
                    str(tick_size_resp.minimum_tick_size)
                    if hasattr(tick_size_resp, "minimum_tick_size")
                    else str(tick_size_resp)
                )
                neg_risk = client.get_neg_risk(leg.outcome.token_id)

                order_args = MarketOrderArgs(
                    token_id=leg.outcome.token_id,
                    side=side_const,
                    amount=amount,
                    price=limit_price,
                    order_type=OrderType.FOK,
                )
                signed_order = client.create_market_order(
                    order_args,
                    options=PartialCreateOrderOptions(tick_size=tick_str, neg_risk=neg_risk),
                )
                resp = await asyncio.to_thread(client.post_order, signed_order, OrderType.FOK)

                leg_result = {
                    "token_id": leg.outcome.token_id,
                    "side": leg.side.value,
                    "price": limit_price,
                    "size": amount / limit_price,
                    "cost": amount,
                    "response": resp,
                }

                if resp.get("success", False):
                    leg_result["status"] = "FILLED"
                    result.legs_filled.append(leg_result)
                    filled_legs.append(leg_result)
                else:
                    leg_result["status"] = "FAILED"
                    leg_result["error"] = resp.get("errorMsg", "Unknown error")
                    result.legs_failed.append(leg_result)
                    result.errors.append(f"Leg failed: {leg_result['error']}")
                    # Stop executing remaining legs if one fails
                    break

            # Check if all legs filled
            if len(result.legs_filled) == len(opportunity.legs):
                result.success = True
                result.total_cost = sum(l["cost"] for l in result.legs_filled)
                self._create_position(opportunity, result)
            elif result.legs_filled:
                # Partial fill - flag for manual review
                result.errors.append(
                    f"PARTIAL FILL: {len(result.legs_filled)}/{len(opportunity.legs)} legs filled. "
                    "Manual intervention required."
                )

        except Exception as e:
            result.errors.append(f"Execution error: {str(e)}")

        self._log_execution(result)

        # Send heartbeat after successful execution
        if result.success and self._wallet:
            try:
                self._heartbeat_id = self._wallet.post_heartbeat(self._heartbeat_id)
            except Exception:
                pass

        return result

    def _log_execution(self, result: ExecutionResult) -> None:
        """Persist execution result to database."""
        try:
            with get_connection() as conn:
                conn.execute(
                    """
                    INSERT INTO execution_log
                    (opportunity_id, success, legs_filled_json, legs_failed_json,
                     total_cost, errors_json, timestamp, dry_run)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        result.opportunity_id,
                        int(result.success),
                        json.dumps(result.legs_filled, default=str),
                        json.dumps(result.legs_failed, default=str),
                        result.total_cost,
                        json.dumps(result.errors),
                        result.timestamp.isoformat() if result.timestamp else datetime.utcnow().isoformat(),
                        int(result.dry_run),
                    ),
                )
        except Exception as e:
            logger.error("Failed to log execution: %s", e)

    def _create_position(self, opportunity: ArbOpportunity, result: ExecutionResult) -> None:
        """Create a tracked position from a successful execution."""
        import uuid

        position_id = str(uuid.uuid4())[:8]
        try:
            with get_connection() as conn:
                conn.execute(
                    """
                    INSERT INTO positions
                    (id, opportunity_id, strategy, status, legs_json, entry_cost,
                     expected_payout, entry_time, market_ids_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        position_id,
                        opportunity.id,
                        opportunity.strategy.value,
                        PositionStatus.OPEN.value,
                        json.dumps(result.legs_filled, default=str),
                        result.total_cost,
                        opportunity.guaranteed_payout * (result.total_cost / opportunity.cost_to_enter),
                        datetime.utcnow().isoformat(),
                        json.dumps([leg.market.market_id for leg in opportunity.legs]),
                    ),
                )
        except Exception as e:
            logger.error("Failed to create position: %s", e)
