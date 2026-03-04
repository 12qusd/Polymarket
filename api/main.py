"""FastAPI backend for the Polymarket Arbitrage Dashboard.

Integrates the market scanner and arb engine into the app lifecycle.
On startup, begins pulling live Polymarket data and scanning for arbs.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from polymarket.config import DEFAULT_CONFIG
from polymarket.database import init_db, get_connection, insert_opportunity
from polymarket.scheduler import MarketScanner
from arb_engine.scanner import ArbScanner
from arb_engine.strategies.ai_ideation import IdeationWorker
from api.routes.markets import router as markets_router
from api.routes.arbitrage import router as arbitrage_router
from api.routes.execution import router as execution_router
from api.routes.positions import router as positions_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# Shared scanner instances (accessible from routes)
market_scanner: MarketScanner | None = None
arb_scanner: ArbScanner | None = None
ideation_worker: IdeationWorker | None = None

# WebSocket connection manager for real-time alerts
connected_clients: set[WebSocket] = set()


async def run_arb_scan() -> dict[str, Any]:
    """Run arb detection on latest market data and persist results."""
    if market_scanner is None or arb_scanner is None:
        return {"error": "Scanner not initialized"}

    fresh = market_scanner.get_fresh_markets()
    if not fresh:
        logger.info("No fresh markets available for arb scan")
        return {"markets": 0, "opportunities": 0}

    logger.info("Running arb scan on %d fresh markets", len(fresh))
    opps = arb_scanner.scan_all(fresh, DEFAULT_CONFIG)

    # Mark old opportunities as inactive
    try:
        with get_connection() as conn:
            conn.execute("UPDATE opportunities SET still_active = 0")
    except Exception:
        pass

    # Persist new opportunities
    persisted = 0
    for opp in opps:
        try:
            legs_data = []
            for leg in opp.legs:
                legs_data.append({
                    "market_id": leg.market.market_id,
                    "token_id": leg.outcome.token_id,
                    "outcome_label": leg.outcome.label,
                    "side": leg.side.value,
                    "target_price": leg.target_price,
                    "size": leg.size,
                    "best_bid": leg.outcome.best_bid,
                    "best_ask": leg.outcome.best_ask,
                })

            with get_connection() as conn:
                insert_opportunity(conn, {
                    "id": opp.id,
                    "strategy": opp.strategy.value,
                    "legs": legs_data,
                    "cost_to_enter": opp.cost_to_enter,
                    "guaranteed_payout": opp.guaranteed_payout,
                    "gross_spread": opp.gross_spread,
                    "fees": opp.fees,
                    "net_spread": opp.net_spread,
                    "max_executable_size": opp.max_executable_size,
                    "days_to_resolution": opp.days_to_resolution,
                    "annualized_roi": opp.annualized_roi,
                    "simple_roi": opp.simple_roi,
                    "description": opp.description,
                    "detected_at": (opp.detected_at or datetime.utcnow()).isoformat(),
                    "metadata": opp.metadata,
                })
                persisted += 1
        except Exception as e:
            logger.warning("Failed to persist opportunity %s: %s", opp.id, e)

    logger.info("Arb scan complete: %d opportunities found, %d persisted", len(opps), persisted)

    # Auto mode: analyze top opportunities and auto-execute BUY recommendations
    from api.routes.execution import is_auto_mode_enabled, get_risk_params
    if is_auto_mode_enabled() and opps:
        logger.info("Auto mode ON — analyzing top opportunities")
        from arb_engine.analyzer import analyze_opportunity as run_analysis
        from execution.executor import Executor
        from execution.risk import RiskManager

        risk_params = get_risk_params()
        executor = Executor(DEFAULT_CONFIG)
        risk_mgr = RiskManager(DEFAULT_CONFIG)

        # Get current wallet balance
        wallet_balance = DEFAULT_CONFIG.paper_wallet_balance
        try:
            with get_connection() as conn:
                wallet_row = conn.execute("SELECT current_balance FROM paper_wallet ORDER BY id DESC LIMIT 1").fetchone()
                if wallet_row:
                    wallet_balance = float(wallet_row["current_balance"])
        except Exception:
            pass

        top_opps = opps[:10]
        auto_executions = 0

        for opp in top_opps:
            try:
                legs_data = []
                for leg in opp.legs:
                    legs_data.append({
                        "market_id": leg.market.market_id,
                        "token_id": leg.outcome.token_id,
                        "outcome_label": leg.outcome.label,
                        "side": leg.side.value,
                        "target_price": leg.target_price,
                        "size": leg.size,
                        "best_bid": leg.outcome.best_bid,
                        "best_ask": leg.outcome.best_ask,
                    })

                opp_dict = {
                    "id": opp.id,
                    "strategy": opp.strategy.value,
                    "description": opp.description,
                    "legs": legs_data,
                    "cost_to_enter": opp.cost_to_enter,
                    "guaranteed_payout": opp.guaranteed_payout,
                    "gross_spread": opp.gross_spread,
                    "fees": opp.fees,
                    "net_spread": opp.net_spread,
                    "simple_roi": opp.simple_roi,
                    "annualized_roi": opp.annualized_roi,
                    "days_to_resolution": opp.days_to_resolution,
                    "max_executable_size": opp.max_executable_size,
                }

                # Fetch underlying market data
                market_ids = list({leg.market.market_id for leg in opp.legs})
                markets = []
                with get_connection() as conn:
                    for mid in market_ids:
                        mrow = conn.execute("SELECT * FROM markets WHERE market_id = ?", (mid,)).fetchone()
                        if mrow:
                            markets.append(dict(mrow))

                analysis = run_analysis(opp_dict, markets)

                # Persist analysis
                with get_connection() as conn:
                    conn.execute(
                        """
                        INSERT INTO opportunity_analyses
                        (opportunity_id, analysis_text, recommendation, confidence_score,
                         risk_factors_json, model_used, cost_usd)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            opp.id,
                            analysis.analysis_text,
                            analysis.recommendation,
                            analysis.confidence_score,
                            json.dumps(analysis.risk_factors),
                            analysis.model_used,
                            analysis.cost_usd,
                        ),
                    )

                logger.info(
                    "Auto analysis for %s: %s (confidence=%.2f)",
                    opp.id, analysis.recommendation, analysis.confidence_score,
                )

                # Quarantine DO_NOT_BUY results to prevent re-analysis
                if analysis.recommendation == "DO_NOT_BUY":
                    try:
                        market_ids = sorted({leg.market.market_id for leg in opp.legs})
                        quarantine_hours = 24
                        with get_connection() as conn:
                            conn.execute(
                                """INSERT OR REPLACE INTO opportunity_quarantine
                                   (opportunity_id, strategy, market_ids_json, reason,
                                    risk_factors_json, expires_at)
                                   VALUES (?, ?, ?, ?, ?, datetime('now', '+' || ? || ' hours'))""",
                                (
                                    opp.id,
                                    opp.strategy.value,
                                    json.dumps(market_ids),
                                    analysis.analysis_text[:500],
                                    json.dumps(analysis.risk_factors),
                                    quarantine_hours,
                                ),
                            )
                        logger.info("Quarantined opportunity %s for %dh", opp.id, quarantine_hours)
                    except Exception as qe:
                        logger.warning("Failed to quarantine %s: %s", opp.id, qe)

                # Auto-execute via Executor if BUY with sufficient confidence
                min_confidence = risk_params["min_confidence"]
                if analysis.recommendation == "BUY" and analysis.confidence_score >= min_confidence:
                    size_usdc = risk_mgr.calculate_position_size_with_confidence(
                        opp, analysis.confidence_score, wallet_balance, risk_params,
                    )
                    logger.info(
                        "AUTO-EXECUTING opportunity %s (confidence=%.2f, size=$%.2f)",
                        opp.id, analysis.confidence_score, size_usdc,
                    )
                    result = await executor.execute_opportunity(opp, size_usdc=size_usdc)
                    if result.success:
                        auto_executions += 1
                        logger.info(
                            "Auto-execution SUCCESS: %s | Cost: $%.2f",
                            opp.id, result.total_cost,
                        )
                    else:
                        logger.warning(
                            "Auto-execution FAILED: %s | Errors: %s",
                            opp.id, result.errors,
                        )

            except Exception as e:
                logger.warning("Auto mode analysis failed for %s: %s", opp.id, e)

        if auto_executions > 0:
            logger.info("Auto mode executed %d trades this cycle", auto_executions)

    # Record performance snapshot
    _record_performance_snapshot()

    # Broadcast to WebSocket clients
    for opp in opps[:5]:  # broadcast top 5
        await broadcast_opportunity({
            "id": opp.id,
            "strategy": opp.strategy.value,
            "description": opp.description,
            "annualized_roi": opp.annualized_roi,
            "simple_roi": opp.simple_roi,
            "net_spread": opp.net_spread,
            "days_to_resolution": opp.days_to_resolution,
            "cost_to_enter": opp.cost_to_enter,
        })

    return {
        "markets_scanned": len(fresh),
        "opportunities_found": len(opps),
        "opportunities_persisted": persisted,
        "top_roi": f"{opps[0].annualized_roi * 100:.1f}%" if opps else "N/A",
    }


async def scheduled_scan_cycle() -> None:
    """Full cycle: refresh market data, then run arb scan."""
    if market_scanner is None:
        return
    try:
        stats = await market_scanner.full_refresh()
        logger.info(
            "Market refresh done: %d markets in %.1fs",
            stats.markets_normalised,
            stats.duration_seconds,
        )
        # Run arb detection on the freshly fetched data
        result = await run_arb_scan()
        logger.info("Arb scan result: %s", result)
    except Exception:
        logger.exception("Scheduled scan cycle failed")


async def run_ideation_cycle() -> dict[str, Any]:
    """Run AI ideation worker on current market data."""
    if market_scanner is None or ideation_worker is None:
        return {"error": "Not initialized"}

    fresh = market_scanner.get_fresh_markets()
    if not fresh:
        logger.info("No fresh markets for ideation")
        return {"markets": 0, "candidates": 0, "promoted": 0}

    logger.info("Running ideation cycle on %d markets", len(fresh))
    result = await asyncio.to_thread(ideation_worker.run_cycle, fresh)
    logger.info("Ideation cycle result: %s", result)
    return result


async def scheduled_ideation_cycle() -> None:
    """Scheduled wrapper for ideation."""
    try:
        await run_ideation_cycle()
    except Exception:
        logger.exception("Scheduled ideation cycle failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup and shutdown."""
    global market_scanner, arb_scanner, ideation_worker

    # Initialize database
    init_db()
    logger.info("Database initialized at %s", DEFAULT_CONFIG.database_path)

    # Initialize paper wallet if not exists
    _init_paper_wallet()

    # Create scanner instances
    market_scanner = MarketScanner(config=DEFAULT_CONFIG)
    market_scanner._running = True  # mark as running (we manage the scheduler here)
    arb_scanner = ArbScanner(skip_feasibility=True)  # skip feasibility for speed initially
    ideation_worker = IdeationWorker(config=DEFAULT_CONFIG)

    # Start the periodic scanner
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from apscheduler.triggers.interval import IntervalTrigger

    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        scheduled_scan_cycle,
        trigger=IntervalTrigger(seconds=DEFAULT_CONFIG.scan_interval_seconds),
        id="scan_cycle",
        name="Market refresh + arb scan",
        replace_existing=True,
        max_instances=1,
        next_run_time=datetime.utcnow(),  # run immediately
    )

    # Ideation worker on a longer schedule (default 30 min)
    from datetime import timedelta
    scheduler.add_job(
        scheduled_ideation_cycle,
        trigger=IntervalTrigger(seconds=DEFAULT_CONFIG.ideation_interval_seconds),
        id="ideation_cycle",
        name="AI ideation worker",
        replace_existing=True,
        max_instances=1,
        next_run_time=datetime.utcnow() + timedelta(seconds=60),  # 60s initial delay
    )

    scheduler.start()
    logger.info(
        "Scanner started — refreshing every %ds, ideation every %ds",
        DEFAULT_CONFIG.scan_interval_seconds,
        DEFAULT_CONFIG.ideation_interval_seconds,
    )

    yield

    # Shutdown
    scheduler.shutdown(wait=False)
    logger.info("Scanner stopped")

    for ws in connected_clients.copy():
        try:
            await ws.close()
        except Exception:
            pass
    connected_clients.clear()


app = FastAPI(
    title="Polymarket Arbitrage API",
    description="Arbitrage detection and execution engine for Polymarket",
    version="0.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include route modules
app.include_router(markets_router, prefix="/api/markets", tags=["Markets"])
app.include_router(arbitrage_router, prefix="/api/arbitrage", tags=["Arbitrage"])
app.include_router(execution_router, prefix="/api/execution", tags=["Execution"])
app.include_router(positions_router, prefix="/api/positions", tags=["Positions"])


@app.get("/api/health")
async def health_check():
    """Health check endpoint."""
    last_stats = market_scanner.last_stats if market_scanner else None
    return {
        "status": "ok",
        "timestamp": datetime.utcnow().isoformat(),
        "scanner": {
            "running": market_scanner.is_running if market_scanner else False,
            "markets_loaded": len(market_scanner.latest_markets) if market_scanner else 0,
            "last_refresh": {
                "markets": last_stats.markets_normalised if last_stats else 0,
                "duration_s": round(last_stats.duration_seconds, 1) if last_stats else 0,
                "errors": len(last_stats.errors) if last_stats else 0,
            } if last_stats else None,
        },
        "config": {
            "execution_mode": DEFAULT_CONFIG.execution_mode,
            "proxy_configured": DEFAULT_CONFIG.has_proxy,
            "trading_enabled": DEFAULT_CONFIG.is_trading_enabled,
            "scan_interval_s": DEFAULT_CONFIG.scan_interval_seconds,
        },
    }


@app.get("/api/config")
async def get_config():
    """Get non-sensitive configuration."""
    return {
        "execution_mode": DEFAULT_CONFIG.execution_mode,
        "max_position_size": DEFAULT_CONFIG.max_position_size,
        "max_total_exposure": DEFAULT_CONFIG.max_total_exposure,
        "scan_interval_seconds": DEFAULT_CONFIG.scan_interval_seconds,
        "min_profit_pct": DEFAULT_CONFIG.min_profit_pct,
        "proxy_configured": DEFAULT_CONFIG.has_proxy,
        "trading_enabled": DEFAULT_CONFIG.is_trading_enabled,
    }


@app.post("/api/scan/trigger")
async def trigger_scan():
    """Manually trigger a market refresh + arb scan."""
    result = await scheduled_scan_cycle()
    # Return the latest stats
    last_stats = market_scanner.last_stats if market_scanner else None
    return {
        "status": "scan_triggered",
        "markets_loaded": len(market_scanner.latest_markets) if market_scanner else 0,
        "last_refresh": {
            "markets": last_stats.markets_normalised if last_stats else 0,
            "duration_s": round(last_stats.duration_seconds, 1) if last_stats else 0,
            "errors": last_stats.errors[:5] if last_stats else [],
        } if last_stats else None,
    }


@app.get("/api/scanner/status")
async def scanner_status():
    """Get current scanner status and history."""
    if market_scanner is None:
        return {"status": "not_initialized"}

    history = []
    for s in market_scanner.history[-10:]:
        history.append({
            "started_at": s.started_at.isoformat(),
            "duration_s": round(s.duration_seconds, 1),
            "markets_fetched": s.markets_fetched,
            "markets_normalised": s.markets_normalised,
            "order_books_fetched": s.order_books_fetched,
            "price_ticks": s.price_ticks_inserted,
            "errors": len(s.errors),
        })

    return {
        "running": market_scanner.is_running,
        "markets_in_memory": len(market_scanner.latest_markets),
        "fresh_markets": len(market_scanner.get_fresh_markets()),
        "total_refreshes": len(market_scanner.history),
        "recent_history": history,
    }


def _init_paper_wallet() -> None:
    """Initialize the paper wallet with starting balance if not exists."""
    try:
        with get_connection() as conn:
            existing = conn.execute("SELECT COUNT(*) as cnt FROM paper_wallet").fetchone()
            if existing["cnt"] == 0:
                balance = DEFAULT_CONFIG.paper_wallet_balance
                conn.execute(
                    "INSERT INTO paper_wallet (starting_balance, current_balance) VALUES (?, ?)",
                    (balance, balance),
                )
                logger.info("Paper wallet initialized with $%.2f", balance)
            else:
                row = conn.execute("SELECT starting_balance, current_balance FROM paper_wallet ORDER BY id DESC LIMIT 1").fetchone()
                logger.info("Paper wallet loaded: starting=$%.2f, current=$%.2f", row["starting_balance"], row["current_balance"])
    except Exception as e:
        logger.warning("Failed to init paper wallet: %s", e)


def _record_performance_snapshot() -> None:
    """Record a performance data point after each scan cycle."""
    try:
        with get_connection() as conn:
            # Get paper wallet
            wallet = conn.execute("SELECT * FROM paper_wallet ORDER BY id DESC LIMIT 1").fetchone()
            if wallet is None:
                return

            # Get open positions
            open_pos = conn.execute(
                """
                SELECT COUNT(*) as count,
                       COALESCE(SUM(entry_cost), 0) as total_locked,
                       COALESCE(SUM(expected_payout - entry_cost), 0) as expected_profit
                FROM positions WHERE status = 'open'
                """
            ).fetchone()

            # Get realized PnL
            resolved = conn.execute(
                "SELECT COALESCE(SUM(realized_pnl), 0) as total_pnl FROM positions WHERE status = 'resolved'"
            ).fetchone()

            # Total trades
            total_trades = conn.execute("SELECT COUNT(*) as cnt FROM execution_log WHERE success = 1").fetchone()

            # Calculate current balance: starting - locked + realized
            starting = wallet["starting_balance"]
            locked = open_pos["total_locked"]
            realized = resolved["total_pnl"]
            balance = starting - locked + realized

            # Update wallet
            conn.execute(
                "UPDATE paper_wallet SET current_balance = ?, total_trades = ?, total_invested = ?, total_pnl = ?, updated_at = datetime('now') WHERE id = ?",
                (balance, total_trades["cnt"], locked, realized, wallet["id"]),
            )

            # Record snapshot
            conn.execute(
                """
                INSERT INTO paper_performance
                (balance, open_positions, capital_locked, unrealized_pnl, realized_pnl, total_trades)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (balance, open_pos["count"], locked, open_pos["expected_profit"], realized, total_trades["cnt"]),
            )
    except Exception as e:
        logger.warning("Failed to record performance snapshot: %s", e)


@app.get("/api/performance")
async def get_performance():
    """Get paper trading performance summary and history."""
    with get_connection() as conn:
        wallet = conn.execute("SELECT * FROM paper_wallet ORDER BY id DESC LIMIT 1").fetchone()
        if wallet is None:
            return {"error": "Paper wallet not initialized"}

        # Recent performance snapshots
        snapshots = conn.execute(
            "SELECT * FROM paper_performance ORDER BY timestamp DESC LIMIT 500"
        ).fetchall()

        # Get position stats
        open_pos = conn.execute(
            """
            SELECT COUNT(*) as count,
                   COALESCE(SUM(entry_cost), 0) as total_locked,
                   COALESCE(SUM(expected_payout - entry_cost), 0) as expected_profit
            FROM positions WHERE status = 'open'
            """
        ).fetchone()

        resolved = conn.execute(
            """
            SELECT COUNT(*) as count,
                   COALESCE(SUM(realized_pnl), 0) as total_pnl,
                   COALESCE(SUM(entry_cost), 0) as total_invested
            FROM positions WHERE status = 'resolved'
            """
        ).fetchone()

        # Auto mode stats
        auto_analyses = conn.execute(
            "SELECT COUNT(*) as cnt FROM opportunity_analyses"
        ).fetchone()
        buy_recs = conn.execute(
            "SELECT COUNT(*) as cnt FROM opportunity_analyses WHERE recommendation = 'BUY'"
        ).fetchone()

        starting = wallet["starting_balance"]
        current = wallet["current_balance"]
        total_return = ((current - starting) / starting * 100) if starting > 0 else 0

        return {
            "wallet": {
                "starting_balance": starting,
                "current_balance": round(current, 4),
                "total_return_pct": round(total_return, 2),
                "total_trades": wallet["total_trades"],
                "created_at": wallet["created_at"],
                "updated_at": wallet["updated_at"],
            },
            "positions": {
                "open_count": open_pos["count"],
                "capital_locked": round(open_pos["total_locked"], 4),
                "unrealized_pnl": round(open_pos["expected_profit"], 4),
                "resolved_count": resolved["count"],
                "realized_pnl": round(resolved["total_pnl"], 4),
                "total_invested": round(resolved["total_invested"], 4),
            },
            "ai_analysis": {
                "total_analyses": auto_analyses["cnt"],
                "buy_recommendations": buy_recs["cnt"],
            },
            "history": [
                {
                    "balance": s["balance"],
                    "open_positions": s["open_positions"],
                    "capital_locked": s["capital_locked"],
                    "unrealized_pnl": s["unrealized_pnl"],
                    "realized_pnl": s["realized_pnl"],
                    "total_trades": s["total_trades"],
                    "timestamp": s["timestamp"],
                }
                for s in reversed(list(snapshots))
            ],
        }


# ---------------------------------------------------------------------------
# Ideation endpoints
# ---------------------------------------------------------------------------

@app.post("/api/ideation/trigger")
async def trigger_ideation():
    """Manually trigger an AI ideation cycle."""
    result = await run_ideation_cycle()
    return {"status": "ideation_triggered", **result}


@app.get("/api/ideation/candidates")
async def get_ideation_candidates(
    status: Optional[str] = None,
    limit: int = 50,
):
    """Get ideation candidates with optional status filter."""
    with get_connection() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM ideation_candidates WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM ideation_candidates ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()

    candidates = []
    for r in rows:
        d = dict(r)
        # Parse JSON fields for API response
        for jf in ("legs_json", "market_ids_json", "risk_factors_json"):
            if jf in d and isinstance(d[jf], str):
                try:
                    d[jf.replace("_json", "")] = json.loads(d[jf])
                except json.JSONDecodeError:
                    d[jf.replace("_json", "")] = d[jf]
        candidates.append(d)

    return {"candidates": candidates, "total": len(candidates)}


@app.get("/api/ideation/status")
async def get_ideation_status():
    """Get ideation worker status."""
    if ideation_worker is None:
        return {"status": "not_initialized"}
    return ideation_worker.status


# WebSocket endpoint for real-time opportunity alerts
@app.websocket("/ws/alerts")
async def websocket_alerts(websocket: WebSocket):
    await websocket.accept()
    connected_clients.add(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            if data:
                try:
                    prefs = json.loads(data)
                    websocket.state.min_roi = prefs.get("min_roi", 0)
                    websocket.state.strategies = prefs.get("strategies", [])
                except json.JSONDecodeError:
                    pass
    except WebSocketDisconnect:
        connected_clients.discard(websocket)
    except Exception:
        connected_clients.discard(websocket)


async def broadcast_opportunity(opportunity_data: dict[str, Any]) -> None:
    """Broadcast a new opportunity to all connected WebSocket clients."""
    if not connected_clients:
        return

    message = json.dumps({
        "type": "new_opportunity",
        "data": opportunity_data,
        "timestamp": datetime.utcnow().isoformat(),
    })

    disconnected = set()
    for ws in connected_clients:
        try:
            min_roi = getattr(ws.state, "min_roi", 0) if hasattr(ws, "state") else 0
            if opportunity_data.get("annualized_roi", 0) >= min_roi:
                await ws.send_text(message)
        except Exception:
            disconnected.add(ws)

    connected_clients.difference_update(disconnected)
