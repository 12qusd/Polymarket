"""SQLite database layer with WAL mode for the Polymarket arbitrage system.

Stores normalized markets, arb opportunities, positions, and execution logs.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from polymarket.config import DEFAULT_CONFIG


def get_db_path() -> Path:
    path = DEFAULT_CONFIG.database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def init_db(db_path: Optional[Path] = None) -> None:
    """Initialize the database schema. Safe to call multiple times."""
    path = db_path or get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(str(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")

        conn.executescript("""
            CREATE TABLE IF NOT EXISTS markets (
                market_id TEXT PRIMARY KEY,
                condition_id TEXT NOT NULL,
                question TEXT NOT NULL,
                category TEXT DEFAULT '',
                outcomes_json TEXT NOT NULL,
                end_date TEXT,
                volume_24h REAL DEFAULT 0,
                liquidity REAL DEFAULT 0,
                tags_json TEXT DEFAULT '[]',
                resolution_source TEXT DEFAULT '',
                neg_risk INTEGER DEFAULT 0,
                last_updated TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_markets_category ON markets(category);
            CREATE INDEX IF NOT EXISTS idx_markets_end_date ON markets(end_date);
            CREATE INDEX IF NOT EXISTS idx_markets_last_updated ON markets(last_updated);

            CREATE TABLE IF NOT EXISTS opportunities (
                id TEXT PRIMARY KEY,
                strategy TEXT NOT NULL,
                legs_json TEXT NOT NULL,
                cost_to_enter REAL NOT NULL,
                guaranteed_payout REAL NOT NULL,
                gross_spread REAL NOT NULL,
                fees REAL NOT NULL,
                net_spread REAL NOT NULL,
                max_executable_size REAL NOT NULL,
                days_to_resolution INTEGER NOT NULL,
                annualized_roi REAL NOT NULL,
                simple_roi REAL NOT NULL,
                description TEXT DEFAULT '',
                detected_at TEXT NOT NULL,
                metadata_json TEXT DEFAULT '{}',
                still_active INTEGER DEFAULT 1
            );

            CREATE INDEX IF NOT EXISTS idx_opp_strategy ON opportunities(strategy);
            CREATE INDEX IF NOT EXISTS idx_opp_detected ON opportunities(detected_at);
            CREATE INDEX IF NOT EXISTS idx_opp_active ON opportunities(still_active);

            CREATE TABLE IF NOT EXISTS positions (
                id TEXT PRIMARY KEY,
                opportunity_id TEXT NOT NULL,
                strategy TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                legs_json TEXT NOT NULL,
                entry_cost REAL NOT NULL,
                expected_payout REAL NOT NULL,
                entry_time TEXT NOT NULL,
                resolution_time TEXT,
                realized_pnl REAL,
                market_ids_json TEXT DEFAULT '[]',
                FOREIGN KEY (opportunity_id) REFERENCES opportunities(id)
            );

            CREATE INDEX IF NOT EXISTS idx_pos_status ON positions(status);

            CREATE TABLE IF NOT EXISTS execution_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                opportunity_id TEXT NOT NULL,
                success INTEGER NOT NULL,
                legs_filled_json TEXT DEFAULT '[]',
                legs_failed_json TEXT DEFAULT '[]',
                total_cost REAL DEFAULT 0,
                errors_json TEXT DEFAULT '[]',
                timestamp TEXT NOT NULL,
                dry_run INTEGER DEFAULT 1,
                FOREIGN KEY (opportunity_id) REFERENCES opportunities(id)
            );

            CREATE TABLE IF NOT EXISTS price_ticks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_id TEXT NOT NULL,
                market_id TEXT NOT NULL,
                best_bid REAL,
                best_ask REAL,
                mid_price REAL,
                timestamp TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_ticks_token ON price_ticks(token_id, timestamp);
            CREATE INDEX IF NOT EXISTS idx_ticks_market ON price_ticks(market_id, timestamp);

            CREATE TABLE IF NOT EXISTS market_pairs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market_a_id TEXT NOT NULL,
                market_b_id TEXT NOT NULL,
                similarity_score REAL NOT NULL,
                outcome_mapping_json TEXT NOT NULL,
                relationship_type TEXT DEFAULT 'duplicate',
                manually_verified INTEGER DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(market_a_id, market_b_id)
            );

            CREATE INDEX IF NOT EXISTS idx_pairs_a ON market_pairs(market_a_id);
            CREATE INDEX IF NOT EXISTS idx_pairs_b ON market_pairs(market_b_id);

            CREATE TABLE IF NOT EXISTS opportunity_analyses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                opportunity_id TEXT NOT NULL,
                analysis_text TEXT NOT NULL,
                recommendation TEXT NOT NULL,
                confidence_score REAL NOT NULL,
                risk_factors_json TEXT DEFAULT '[]',
                model_used TEXT DEFAULT '',
                cost_usd REAL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (opportunity_id) REFERENCES opportunities(id)
            );

            CREATE INDEX IF NOT EXISTS idx_analyses_opp ON opportunity_analyses(opportunity_id);

            CREATE TABLE IF NOT EXISTS paper_wallet (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                starting_balance REAL NOT NULL,
                current_balance REAL NOT NULL,
                total_trades INTEGER DEFAULT 0,
                total_invested REAL DEFAULT 0,
                total_pnl REAL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS paper_performance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                balance REAL NOT NULL,
                open_positions INTEGER DEFAULT 0,
                capital_locked REAL DEFAULT 0,
                unrealized_pnl REAL DEFAULT 0,
                realized_pnl REAL DEFAULT 0,
                total_trades INTEGER DEFAULT 0,
                timestamp TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_perf_ts ON paper_performance(timestamp);

            CREATE TABLE IF NOT EXISTS opportunity_quarantine (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                opportunity_id TEXT NOT NULL,
                strategy TEXT NOT NULL,
                market_ids_json TEXT NOT NULL,
                reason TEXT DEFAULT '',
                risk_factors_json TEXT DEFAULT '[]',
                quarantined_at TEXT NOT NULL DEFAULT (datetime('now')),
                expires_at TEXT NOT NULL,
                UNIQUE(opportunity_id)
            );

            CREATE INDEX IF NOT EXISTS idx_quarantine_markets ON opportunity_quarantine(market_ids_json);
            CREATE INDEX IF NOT EXISTS idx_quarantine_expires ON opportunity_quarantine(expires_at);

            CREATE TABLE IF NOT EXISTS ideation_candidates (
                id TEXT PRIMARY KEY,
                cluster_id TEXT NOT NULL,
                cluster_theme TEXT DEFAULT '',
                opportunity_type TEXT NOT NULL,
                description TEXT NOT NULL,
                reasoning TEXT DEFAULT '',
                legs_json TEXT NOT NULL,
                market_ids_json TEXT NOT NULL,
                estimated_cost REAL DEFAULT 0,
                estimated_payout REAL DEFAULT 0,
                estimated_profit REAL DEFAULT 0,
                ai_confidence REAL DEFAULT 0,
                risk_factors_json TEXT DEFAULT '[]',
                time_sensitivity TEXT DEFAULT 'low',
                status TEXT DEFAULT 'pending',
                promoted_opportunity_id TEXT,
                model_used TEXT DEFAULT 'sonnet',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                expires_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_ideation_status ON ideation_candidates(status);
            CREATE INDEX IF NOT EXISTS idx_ideation_cluster ON ideation_candidates(cluster_id);
            CREATE INDEX IF NOT EXISTS idx_ideation_created ON ideation_candidates(created_at);
        """)


@contextmanager
def get_connection(db_path: Optional[Path] = None):
    """Get a database connection with WAL mode enabled."""
    path = db_path or get_db_path()
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def upsert_market(conn: sqlite3.Connection, market_data: dict[str, Any]) -> None:
    """Insert or update a normalized market record."""
    conn.execute(
        """
        INSERT INTO markets (market_id, condition_id, question, category, outcomes_json,
                             end_date, volume_24h, liquidity, tags_json, resolution_source,
                             neg_risk, last_updated)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(market_id) DO UPDATE SET
            question=excluded.question,
            category=excluded.category,
            outcomes_json=excluded.outcomes_json,
            end_date=excluded.end_date,
            volume_24h=excluded.volume_24h,
            liquidity=excluded.liquidity,
            tags_json=excluded.tags_json,
            resolution_source=excluded.resolution_source,
            neg_risk=excluded.neg_risk,
            last_updated=excluded.last_updated
        """,
        (
            market_data["market_id"],
            market_data["condition_id"],
            market_data["question"],
            market_data.get("category", ""),
            json.dumps(market_data.get("outcomes", [])),
            market_data.get("end_date"),
            market_data.get("volume_24h", 0),
            market_data.get("liquidity", 0),
            json.dumps(market_data.get("tags", [])),
            market_data.get("resolution_source", ""),
            int(market_data.get("neg_risk", False)),
            market_data.get("last_updated", datetime.utcnow().isoformat()),
        ),
    )


def insert_price_tick(
    conn: sqlite3.Connection,
    token_id: str,
    market_id: str,
    best_bid: Optional[float],
    best_ask: Optional[float],
    mid_price: Optional[float],
) -> None:
    """Record a price tick for historical tracking."""
    conn.execute(
        """
        INSERT INTO price_ticks (token_id, market_id, best_bid, best_ask, mid_price, timestamp)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (token_id, market_id, best_bid, best_ask, mid_price, datetime.utcnow().isoformat()),
    )


def insert_opportunity(conn: sqlite3.Connection, opp_data: dict[str, Any]) -> None:
    """Record a detected arbitrage opportunity."""
    conn.execute(
        """
        INSERT OR REPLACE INTO opportunities
        (id, strategy, legs_json, cost_to_enter, guaranteed_payout, gross_spread, fees,
         net_spread, max_executable_size, days_to_resolution, annualized_roi, simple_roi,
         description, detected_at, metadata_json, still_active)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            opp_data["id"],
            opp_data["strategy"],
            json.dumps(opp_data.get("legs", [])),
            opp_data["cost_to_enter"],
            opp_data["guaranteed_payout"],
            opp_data["gross_spread"],
            opp_data["fees"],
            opp_data["net_spread"],
            opp_data["max_executable_size"],
            opp_data["days_to_resolution"],
            opp_data["annualized_roi"],
            opp_data["simple_roi"],
            opp_data.get("description", ""),
            opp_data.get("detected_at", datetime.utcnow().isoformat()),
            json.dumps(opp_data.get("metadata", {})),
            1,
        ),
    )


def get_active_opportunities(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Fetch all currently active opportunities."""
    rows = conn.execute(
        "SELECT * FROM opportunities WHERE still_active = 1 ORDER BY annualized_roi DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def get_all_markets(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Fetch all stored markets."""
    rows = conn.execute("SELECT * FROM markets ORDER BY last_updated DESC").fetchall()
    return [dict(r) for r in rows]
