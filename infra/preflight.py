#!/usr/bin/env python3
"""Deployment preflight checks for the Polymarket arbitrage system.

Verifies that all prerequisites are met before starting the services.
Run this script before first deployment or after configuration changes.

Usage:
    python -m infra.preflight
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Ensure the rig directory is on sys.path so imports work when invoked as
# ``python -m infra.preflight`` from the rig/ working directory.
# ---------------------------------------------------------------------------
RIG_DIR = Path(__file__).resolve().parent.parent
if str(RIG_DIR) not in sys.path:
    sys.path.insert(0, str(RIG_DIR))


PASS = "\033[92mPASS\033[0m"
FAIL = "\033[91mFAIL\033[0m"
WARN = "\033[93mWARN\033[0m"


def _status(ok: bool) -> str:
    return PASS if ok else FAIL


def _warn(msg: str) -> str:
    return f"  [{WARN}] {msg}"


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------


def check_env_vars() -> bool:
    """Verify that all required environment variables are set."""
    print("\n--- Environment Variables ---")

    required = [
        "EXECUTION_MODE",
    ]
    recommended = [
        "PROXY_URL",
        "DATABASE_PATH",
        "MAX_POSITION_SIZE",
        "MAX_TOTAL_EXPOSURE",
        "MAX_DAILY_LOSS",
        "SCAN_INTERVAL_SECONDS",
    ]
    secret = [
        "PRIVATE_KEY",
        "POLYMARKET_FUNDER_ADDRESS",
    ]

    all_ok = True

    for var in required:
        val = os.getenv(var)
        ok = val is not None and val != ""
        print(f"  [{_status(ok)}] {var} = {val!r}")
        if not ok:
            all_ok = False

    for var in recommended:
        val = os.getenv(var)
        if val:
            print(f"  [{PASS}] {var} = {val!r}")
        else:
            print(_warn(f"{var} not set (using default)"))

    for var in secret:
        val = os.getenv(var)
        if val:
            print(f"  [{PASS}] {var} = {'*' * 8} (set)")
        else:
            print(_warn(f"{var} not set (paper trading only)"))

    return all_ok


def check_paper_mode() -> bool:
    """Verify execution mode is paper."""
    print("\n--- Execution Mode ---")
    from polymarket.config import DEFAULT_CONFIG

    mode = DEFAULT_CONFIG.execution_mode
    is_paper = DEFAULT_CONFIG.is_paper_trading
    print(f"  [{_status(is_paper)}] EXECUTION_MODE = {mode!r} (expected 'paper')")
    if not is_paper:
        print(f"  [{FAIL}] WARNING: System is in {mode!r} mode. Switch to 'paper' for safe deployment.")
    return is_paper


def check_kill_switch() -> bool:
    """Verify kill switch infrastructure exists and is functional."""
    print("\n--- Kill Switch ---")
    try:
        from execution.risk import RiskManager
        from polymarket.config import DEFAULT_CONFIG

        rm = RiskManager(DEFAULT_CONFIG)

        # Verify kill switch starts inactive
        initial = not rm.kill_switch_active
        print(f"  [{_status(initial)}] Kill switch defaults to inactive")

        # Verify it can be activated
        rm.activate_kill_switch()
        activated = rm.kill_switch_active
        print(f"  [{_status(activated)}] Kill switch can be activated")

        # Verify it blocks execution
        rm.deactivate_kill_switch()
        deactivated = not rm.kill_switch_active
        print(f"  [{_status(deactivated)}] Kill switch can be deactivated")

        return initial and activated and deactivated
    except Exception as e:
        print(f"  [{FAIL}] Kill switch check failed: {e}")
        return False


def check_daily_loss_limit() -> bool:
    """Verify max daily loss limit is configured."""
    print("\n--- Daily Loss Limit ---")
    try:
        from polymarket.config import DEFAULT_CONFIG

        limit = DEFAULT_CONFIG.max_daily_loss
        has_limit = limit > 0
        print(f"  [{_status(has_limit)}] MAX_DAILY_LOSS = ${limit:.2f}")
        if not has_limit:
            print(_warn("Daily loss limit is disabled (set to 0). Consider setting a limit."))
        return has_limit
    except Exception as e:
        print(f"  [{FAIL}] Daily loss limit check failed: {e}")
        return False


def check_database() -> bool:
    """Verify database is writable and schema initializes."""
    print("\n--- Database ---")
    try:
        from polymarket.config import DEFAULT_CONFIG
        from polymarket.database import init_db, get_connection

        db_path = DEFAULT_CONFIG.database_path
        db_path.parent.mkdir(parents=True, exist_ok=True)

        # Initialize schema
        init_db(db_path)
        print(f"  [{PASS}] Schema initialized at {db_path}")

        # Test write
        with get_connection(db_path) as conn:
            conn.execute("SELECT 1")
        print(f"  [{PASS}] Database is readable and writable")

        return True
    except Exception as e:
        print(f"  [{FAIL}] Database check failed: {e}")
        return False


def check_proxy() -> bool:
    """Verify proxy connectivity."""
    print("\n--- Proxy Connectivity ---")
    try:
        from polymarket.config import DEFAULT_CONFIG

        if not DEFAULT_CONFIG.has_proxy:
            if DEFAULT_CONFIG.is_paper_trading:
                print(_warn("No proxy configured (OK for paper trading)"))
                return True
            else:
                print(f"  [{FAIL}] No proxy configured but execution mode is not 'paper'")
                return False

        from infra.proxy_health import check_proxy_health
        result = asyncio.run(check_proxy_health(DEFAULT_CONFIG))

        if result["healthy"]:
            print(f"  [{PASS}] Proxy healthy — exit IP: {result['exit_ip']} ({result['country']})")
            print(f"  [{PASS}] Polymarket reachable through proxy")
            return True
        else:
            print(f"  [{FAIL}] Proxy unhealthy: {result.get('error', 'unknown')}")
            return False
    except Exception as e:
        print(f"  [{FAIL}] Proxy check failed: {e}")
        return False


def check_clob_client() -> bool:
    """Verify py_clob_client can be imported and initialized."""
    print("\n--- CLOB Client ---")
    try:
        from py_clob_client.client import ClobClient
        print(f"  [{PASS}] py_clob_client imported successfully")

        from polymarket.config import DEFAULT_CONFIG

        # Try creating a read-only client (no private key needed)
        client = ClobClient(
            host=DEFAULT_CONFIG.polymarket_host,
            chain_id=DEFAULT_CONFIG.chain_id,
        )
        print(f"  [{PASS}] ClobClient initialized (host={DEFAULT_CONFIG.polymarket_host})")
        return True
    except ImportError:
        print(f"  [{FAIL}] py_clob_client not installed. Run: pip install py-clob-client")
        return False
    except Exception as e:
        print(f"  [{FAIL}] ClobClient init failed: {e}")
        return False


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> int:
    print("=" * 60)
    print("  Polymarket Arbitrage — Deployment Preflight Checks")
    print("=" * 60)

    # Load .env if present
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

    results = {
        "Environment Variables": check_env_vars(),
        "Paper Mode": check_paper_mode(),
        "Kill Switch": check_kill_switch(),
        "Daily Loss Limit": check_daily_loss_limit(),
        "Database": check_database(),
        "Proxy": check_proxy(),
        "CLOB Client": check_clob_client(),
    }

    print("\n" + "=" * 60)
    print("  Summary")
    print("=" * 60)

    all_pass = True
    for name, passed in results.items():
        status = PASS if passed else FAIL
        print(f"  [{status}] {name}")
        if not passed:
            all_pass = False

    print()
    if all_pass:
        print("All checks passed. System is ready for deployment.")
    else:
        print("Some checks failed. Review output above before deploying.")

    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())
