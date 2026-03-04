"""Proxy health check utilities.

Verifies that the configured proxy is working and the exit IP is non-US
before allowing any Polymarket API calls or execution.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

import httpx

from polymarket.config import Config, DEFAULT_CONFIG

logger = logging.getLogger(__name__)

# Known US-based IP geolocation services
IP_CHECK_URL = "https://ipinfo.io/json"
POLYMARKET_HEALTH_URL = "https://clob.polymarket.com/health"

# US country codes to block
BLOCKED_COUNTRIES = {"US", "USA", "United States"}


async def check_proxy_health(config: Optional[Config] = None) -> dict:
    """Check if the proxy is working and the exit IP is non-US.

    Returns:
        Dict with keys: healthy, exit_ip, country, is_blocked, error
    """
    cfg = config or DEFAULT_CONFIG
    result = {
        "healthy": False,
        "exit_ip": None,
        "country": None,
        "is_blocked": False,
        "polymarket_reachable": False,
        "error": None,
    }

    if not cfg.has_proxy:
        result["error"] = "No proxy configured"
        return result

    try:
        async with httpx.AsyncClient(
            proxy=cfg.proxy_url,
            timeout=15.0,
        ) as client:
            # Check exit IP
            resp = await client.get(IP_CHECK_URL)
            resp.raise_for_status()
            ip_data = resp.json()

            result["exit_ip"] = ip_data.get("ip")
            result["country"] = ip_data.get("country")
            result["is_blocked"] = ip_data.get("country") in BLOCKED_COUNTRIES

            if result["is_blocked"]:
                result["error"] = f"Exit IP is in blocked country: {result['country']}"
                return result

            # Check Polymarket reachability through proxy
            pm_resp = await client.get(POLYMARKET_HEALTH_URL)
            result["polymarket_reachable"] = pm_resp.status_code == 200

            result["healthy"] = not result["is_blocked"] and result["polymarket_reachable"]

    except httpx.ProxyError as e:
        result["error"] = f"Proxy connection failed: {e}"
    except httpx.ConnectError as e:
        result["error"] = f"Connection failed: {e}"
    except Exception as e:
        result["error"] = f"Health check failed: {e}"

    return result


async def check_direct_connection() -> dict:
    """Check direct connection (no proxy) for comparison."""
    result = {
        "ip": None,
        "country": None,
        "is_blocked": False,
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(IP_CHECK_URL)
            resp.raise_for_status()
            data = resp.json()
            result["ip"] = data.get("ip")
            result["country"] = data.get("country")
            result["is_blocked"] = data.get("country") in BLOCKED_COUNTRIES
    except Exception:
        pass

    return result


async def verify_proxy_before_execution(config: Optional[Config] = None) -> tuple[bool, str]:
    """Gate check before any execution. Returns (safe_to_proceed, reason)."""
    cfg = config or DEFAULT_CONFIG

    if not cfg.has_proxy:
        # If no proxy and it's paper trading, allow it
        if cfg.is_paper_trading:
            return True, "Paper trading mode - proxy not required"
        return False, "No proxy configured and execution mode is not paper"

    health = await check_proxy_health(cfg)

    if not health["healthy"]:
        return False, health.get("error", "Proxy health check failed")

    return True, f"Proxy healthy. Exit IP: {health['exit_ip']} ({health['country']})"
