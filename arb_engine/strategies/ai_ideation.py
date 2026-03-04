"""AI Ideation Worker for discovering new opportunity types.

Uses Claude to analyze clusters of related markets and identify
quasi-arbitrage, logical implication violations, negation pair arbs,
and relative value mispricing that the rule-based strategies miss.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from polymarket.config import Config, DEFAULT_CONFIG
from polymarket.database import get_connection, insert_opportunity
from polymarket.models import (
    ArbLeg,
    ArbOpportunity,
    NormalizedMarket,
    Outcome,
    Side,
    StrategyType,
    POLYMARKET_TAKER_FEE_PCT,
)
from arb_engine.roi import calculate_arb_metrics

logger = logging.getLogger(__name__)

CLAUDE_FALLBACK_PATH = "/Users/marchmontagent/.local/bin/claude"


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class MarketCluster:
    """Group of related markets with a shared theme."""
    cluster_id: str
    theme: str
    category: str
    markets: list[NormalizedMarket]
    shared_tags: list[str] = field(default_factory=list)

    @property
    def richness_score(self) -> float:
        """Higher = more interesting cluster to analyze."""
        avg_liq = sum(m.liquidity for m in self.markets) / max(len(self.markets), 1)
        return len(self.markets) * avg_liq


@dataclass
class IdeationCandidate:
    """Raw AI suggestion before promotion to ArbOpportunity."""
    id: str
    cluster_id: str
    cluster_theme: str
    opportunity_type: str
    description: str
    reasoning: str
    legs: list[dict[str, Any]]
    market_ids: list[str]
    estimated_cost: float = 0.0
    estimated_payout: float = 0.0
    estimated_profit: float = 0.0
    ai_confidence: float = 0.0
    risk_factors: list[str] = field(default_factory=list)
    time_sensitivity: str = "low"
    status: str = "pending"
    promoted_opportunity_id: Optional[str] = None
    model_used: str = "sonnet"
    created_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None


# ---------------------------------------------------------------------------
# Clustering
# ---------------------------------------------------------------------------

def _extract_entity_tags(market: NormalizedMarket) -> set[str]:
    """Extract entity-like tags from a market's question and tags."""
    tags = set()
    # Use explicit tags
    for t in market.tags:
        tags.add(t.lower().strip())
    # Extract key words from the question (capitalized proper nouns)
    for word in market.question.split():
        clean = word.strip("?.,!\"'()[]")
        if len(clean) > 2 and clean[0].isupper() and clean not in {"Will", "Does", "Can", "Has", "Are", "The", "This", "What", "How", "Who", "When", "Where", "Which", "Not"}:
            tags.add(clean.lower())
    return tags


def cluster_markets(markets: list[NormalizedMarket]) -> list[MarketCluster]:
    """Group markets by category + shared entity tags using Union-Find.

    Returns clusters sorted by richness score (descending), each with
    at least 2 markets and at most 10.
    """
    if len(markets) < 2:
        return []

    # Build entity tags per market
    market_tags: dict[str, set[str]] = {}
    for m in markets:
        market_tags[m.market_id] = _extract_entity_tags(m)

    # Group by category first
    by_category: dict[str, list[NormalizedMarket]] = defaultdict(list)
    for m in markets:
        cat = (m.category or "uncategorized").lower().strip()
        by_category[cat].append(m)

    # Within each category, merge markets that share entity tags (Union-Find)
    clusters: list[MarketCluster] = []

    for cat, cat_markets in by_category.items():
        if len(cat_markets) < 2:
            continue

        # Simple pairwise overlap clustering
        parent: dict[str, str] = {m.market_id: m.market_id for m in cat_markets}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        for i, m1 in enumerate(cat_markets):
            tags1 = market_tags[m1.market_id]
            if not tags1:
                continue
            for m2 in cat_markets[i + 1:]:
                tags2 = market_tags[m2.market_id]
                if tags1 & tags2:  # any shared entity tag
                    union(m1.market_id, m2.market_id)

        # Collect groups
        groups: dict[str, list[NormalizedMarket]] = defaultdict(list)
        for m in cat_markets:
            root = find(m.market_id)
            groups[root].append(m)

        for root, group in groups.items():
            if len(group) < 2:
                continue
            # Cap at 10 markets per cluster (take highest liquidity)
            group.sort(key=lambda m: m.liquidity, reverse=True)
            group = group[:10]

            # Find shared tags across the cluster
            all_tags = [market_tags[m.market_id] for m in group]
            shared = set.intersection(*all_tags) if all_tags else set()

            cluster_id = hashlib.md5(
                "|".join(sorted(m.market_id for m in group)).encode()
            ).hexdigest()[:12]

            # Generate a theme from shared tags + category
            theme_parts = [cat]
            if shared:
                theme_parts.extend(sorted(shared)[:3])
            theme = " / ".join(theme_parts)

            clusters.append(MarketCluster(
                cluster_id=cluster_id,
                theme=theme,
                category=cat,
                markets=group,
                shared_tags=sorted(shared),
            ))

    # Sort by richness descending
    clusters.sort(key=lambda c: c.richness_score, reverse=True)
    return clusters


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

def _build_ideation_prompt(cluster: MarketCluster) -> str:
    """Build a prompt asking Claude to find mispricing in a market cluster."""
    today = datetime.utcnow().strftime("%Y-%m-%d")

    market_lines = []
    for m in cluster.markets:
        outcomes_info = []
        for o in m.outcomes:
            outcomes_info.append(
                f"    - {o.label}: bid={o.best_bid:.4f} ask={o.best_ask:.4f} last={o.last_price:.4f}"
            )
        outcomes_str = "\n".join(outcomes_info)
        end = m.end_date.strftime("%Y-%m-%d") if m.end_date else "N/A"
        market_lines.append(
            f"  market_id: {m.market_id}\n"
            f"  question: {m.question}\n"
            f"  end_date: {end}\n"
            f"  volume_24h: ${m.volume_24h:,.0f} | liquidity: ${m.liquidity:,.0f}\n"
            f"  outcomes:\n{outcomes_str}"
        )

    markets_text = "\n\n".join(market_lines)

    return f"""You are an expert quantitative analyst finding pricing inefficiencies on Polymarket.

Today's date: {today}
Cluster theme: {cluster.theme}
Category: {cluster.category}

## Markets in this cluster

{markets_text}

## Fee structure
- 2% taker fee per leg (applied to trade notional)
- Minimum trade: $1

## Opportunity types to look for

1. **Cross-Group Completeness** (low risk): Multiple "Will [X] win?" markets for mutually exclusive outcomes. If sum of all YES ask prices < 1.0, you can buy all YES outcomes for less than the guaranteed $1 payout. Example: 5 candidate markets summing to $0.92 → buy all for guaranteed $0.08 profit minus fees.

2. **Logical Implication Violation** (low risk): Event A logically requires event B, but YES price of B < A. Example: "X wins election" at 60¢ but "X wins primary" at 50¢ — impossible since winning election requires winning primary. Trade: buy "wins primary" YES, sell "wins election" YES.

3. **Negation Pair Arb** (low risk): Two markets that are logical negations. Combined YES prices should equal ~$1.00. If YES_A + YES_B < $1.00, buy both for guaranteed profit. Example: "Will X happen?" YES=40¢ + "Will X NOT happen?" YES=55¢ = 95¢ < $1.00.

4. **Relative Value / Mispricing** (medium risk): Correlated events where prices imply contradictory probabilities. Not risk-free but high expected value. Example: "Inflation > 3%" at 70¢ and "Fed raises rates" at 30¢ when historically these are highly correlated.

## Instructions

Analyze these markets for ANY of the 4 opportunity types above. Be rigorous:
- Only suggest trades where the logic is clear and the math works after fees
- Use the ACTUAL market_id values from above (do not invent IDs)
- Use the ACTUAL outcome labels (typically "Yes" and "No")
- For each leg, specify: market_id, outcome (the label), side (BUY or SELL), and the current ask price (for BUY) or bid price (for SELL)
- Calculate estimated cost, payout, and profit AFTER the 2% fee per leg
- Set confidence between 0.0 and 1.0 based on how certain the opportunity is

Respond with ONLY valid JSON:
{{
  "opportunities": [
    {{
      "type": "cross_group_completeness" | "logical_implication" | "negation_pair" | "relative_value",
      "confidence": 0.0-1.0,
      "description": "one-line summary",
      "reasoning": "2-3 sentences explaining why this is mispriced",
      "legs": [
        {{"market_id": "...", "outcome": "Yes" or "No", "side": "BUY" or "SELL", "price": 0.XX}}
      ],
      "estimated_cost": 0.XX,
      "estimated_payout": 1.00,
      "estimated_profit": 0.XX,
      "risk_factors": ["risk1", "risk2"],
      "time_sensitivity": "low" | "medium" | "high"
    }}
  ]
}}

If no opportunities exist, return: {{"opportunities": []}}
Do NOT invent opportunities where none exist. Return empty if nothing is clearly mispriced."""


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------

def _parse_ideation_response(
    raw: str,
    cluster: MarketCluster,
    valid_market_ids: set[str],
) -> list[IdeationCandidate]:
    """Parse Claude's JSON response into IdeationCandidate objects."""
    # Strip markdown code fences
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        text = text.rsplit("```", 1)[0]

    try:
        data = json.loads(text.strip())
    except json.JSONDecodeError:
        logger.warning("Failed to parse ideation response as JSON")
        return []

    opps = data.get("opportunities", [])
    if not isinstance(opps, list):
        return []

    candidates = []
    for opp in opps:
        legs = opp.get("legs", [])
        if not legs:
            continue

        # Validate all market IDs exist
        leg_market_ids = [leg.get("market_id", "") for leg in legs]
        if not all(mid in valid_market_ids for mid in leg_market_ids):
            logger.debug("Skipping candidate with invalid market_id(s)")
            continue

        candidate = IdeationCandidate(
            id=str(uuid.uuid4())[:12],
            cluster_id=cluster.cluster_id,
            cluster_theme=cluster.theme,
            opportunity_type=opp.get("type", "unknown"),
            description=opp.get("description", ""),
            reasoning=opp.get("reasoning", ""),
            legs=legs,
            market_ids=sorted(set(leg_market_ids)),
            estimated_cost=float(opp.get("estimated_cost", 0)),
            estimated_payout=float(opp.get("estimated_payout", 0)),
            estimated_profit=float(opp.get("estimated_profit", 0)),
            ai_confidence=float(opp.get("confidence", 0)),
            risk_factors=opp.get("risk_factors", []),
            time_sensitivity=opp.get("time_sensitivity", "low"),
            model_used="sonnet",
            created_at=datetime.utcnow(),
        )
        candidates.append(candidate)

    return candidates


# ---------------------------------------------------------------------------
# Candidate promotion to ArbOpportunity
# ---------------------------------------------------------------------------

def _promote_candidate(
    candidate: IdeationCandidate,
    markets_by_id: dict[str, NormalizedMarket],
    config: Config,
) -> Optional[ArbOpportunity]:
    """Convert an AI suggestion into an ArbOpportunity with live prices.

    Returns None if the trade is no longer profitable at current prices
    or if market/outcome references are invalid.
    """
    if candidate.ai_confidence < config.ideation_min_confidence:
        return None

    arb_legs: list[ArbLeg] = []
    total_cost = 0.0

    for leg_data in candidate.legs:
        market_id = leg_data.get("market_id", "")
        market = markets_by_id.get(market_id)
        if market is None:
            return None

        outcome_label = leg_data.get("outcome", "")
        side_str = leg_data.get("side", "BUY")

        # Find matching outcome
        outcome: Optional[Outcome] = None
        for o in market.outcomes:
            if o.label.lower() == outcome_label.lower():
                outcome = o
                break
        if outcome is None:
            return None

        side = Side.BUY if side_str.upper() == "BUY" else Side.SELL
        # Use current live prices
        if side == Side.BUY:
            price = outcome.best_ask if outcome.best_ask > 0 else outcome.last_price
        else:
            price = outcome.best_bid if outcome.best_bid > 0 else outcome.last_price

        if price <= 0:
            return None

        size = 1.0  # normalize to 1 share per leg
        arb_legs.append(ArbLeg(
            market=market,
            outcome=outcome,
            side=side,
            target_price=price,
            size=size,
        ))
        if side == Side.BUY:
            total_cost += price

    if not arb_legs:
        return None

    # Calculate metrics with current prices
    fee_per_leg = POLYMARKET_TAKER_FEE_PCT / 100.0
    total_fees = sum(leg.target_price * leg.size * fee_per_leg for leg in arb_legs)

    # Determine payout based on opportunity type
    if candidate.opportunity_type in ("cross_group_completeness", "negation_pair"):
        guaranteed_payout = 1.0  # one outcome resolves YES
    elif candidate.opportunity_type == "logical_implication":
        guaranteed_payout = 1.0
    else:
        # Relative value — use AI's estimate or assume 1.0
        guaranteed_payout = candidate.estimated_payout or 1.0

    days = min(
        (leg.market.days_to_resolution for leg in arb_legs),
        default=365,
    )

    metrics = calculate_arb_metrics(
        cost_to_enter=total_cost,
        guaranteed_payout=guaranteed_payout,
        days_to_resolution=days,
        fees=total_fees,
    )

    # Only promote if profitable
    if metrics["net_profit_per_dollar"] <= 0:
        return None

    opp_id = f"ideation-{candidate.id}"
    return ArbOpportunity(
        id=opp_id,
        strategy=StrategyType.AI_IDEATION,
        legs=arb_legs,
        cost_to_enter=total_cost,
        guaranteed_payout=guaranteed_payout,
        gross_spread=guaranteed_payout - total_cost,
        fees=total_fees,
        net_spread=guaranteed_payout - total_cost - total_fees,
        max_executable_size=min(
            (o.liquidity_within_pct(5.0) for leg in arb_legs for o in [leg.outcome]),
            default=0.0,
        ),
        days_to_resolution=days,
        annualized_roi=metrics["annualized_roi"],
        simple_roi=metrics["net_profit_per_dollar"],
        description=candidate.description,
        detected_at=datetime.utcnow(),
        metadata={
            "source": "ai_ideation",
            "opportunity_type": candidate.opportunity_type,
            "reasoning": candidate.reasoning,
            "ai_confidence": candidate.ai_confidence,
            "risk_factors": candidate.risk_factors,
            "cluster_id": candidate.cluster_id,
            "cluster_theme": candidate.cluster_theme,
            "time_sensitivity": candidate.time_sensitivity,
        },
    )


# ---------------------------------------------------------------------------
# IdeationWorker
# ---------------------------------------------------------------------------

def _find_claude_cli() -> str:
    """Find the claude CLI binary."""
    path = shutil.which("claude")
    if path:
        return path
    if os.path.isfile(CLAUDE_FALLBACK_PATH):
        return CLAUDE_FALLBACK_PATH
    raise FileNotFoundError("Claude CLI not found.")


class IdeationWorker:
    """Orchestrates: cluster → prompt → parse → promote → persist."""

    def __init__(self, config: Optional[Config] = None):
        self.config = config or DEFAULT_CONFIG
        self._daily_cost: float = 0.0
        self._daily_cost_reset: Optional[datetime] = None
        self._cluster_cooldown: dict[str, datetime] = {}
        self._last_run: Optional[datetime] = None
        self._total_candidates: int = 0
        self._total_promoted: int = 0

    @property
    def status(self) -> dict[str, Any]:
        return {
            "last_run": self._last_run.isoformat() if self._last_run else None,
            "daily_cost_usd": round(self._daily_cost, 4),
            "daily_budget_usd": self.config.ideation_daily_budget_usd,
            "budget_remaining": round(
                self.config.ideation_daily_budget_usd - self._daily_cost, 4
            ),
            "total_candidates": self._total_candidates,
            "total_promoted": self._total_promoted,
            "interval_seconds": self.config.ideation_interval_seconds,
            "max_clusters": self.config.ideation_max_clusters,
            "min_confidence": self.config.ideation_min_confidence,
        }

    def _reset_daily_budget_if_needed(self) -> None:
        now = datetime.utcnow()
        if self._daily_cost_reset is None or now.date() > self._daily_cost_reset.date():
            self._daily_cost = 0.0
            self._daily_cost_reset = now

    def _is_over_budget(self) -> bool:
        self._reset_daily_budget_if_needed()
        return self._daily_cost >= self.config.ideation_daily_budget_usd

    def _is_cluster_on_cooldown(self, cluster_id: str) -> bool:
        last = self._cluster_cooldown.get(cluster_id)
        if last is None:
            return False
        return (datetime.utcnow() - last).total_seconds() < self.config.ideation_interval_seconds

    def _call_claude(self, prompt: str) -> Optional[str]:
        """Call Claude CLI and return the response text."""
        claude_path = _find_claude_cli()

        env = os.environ.copy()
        for key in list(env.keys()):
            if key.startswith("CLAUDE"):
                del env[key]

        try:
            result = subprocess.run(
                [claude_path, "--print", "--model", "sonnet",
                 "--output-format", "json", "-p", prompt],
                capture_output=True,
                text=True,
                timeout=90,
                env=env,
            )

            if result.returncode != 0:
                logger.error("Claude CLI failed (rc=%d): %s", result.returncode, result.stderr[:300])
                return None

            cli_response = json.loads(result.stdout.strip())
            cost = cli_response.get("cost_usd", 0.0)
            if isinstance(cost, (int, float)):
                self._daily_cost += cost

            content = cli_response.get("result", result.stdout)
            return content if isinstance(content, str) else json.dumps(content)

        except subprocess.TimeoutExpired:
            logger.error("Claude CLI timed out after 90s")
            return None
        except Exception:
            logger.exception("Claude CLI call failed")
            return None

    def _persist_candidate(self, candidate: IdeationCandidate) -> None:
        """Save candidate to ideation_candidates table."""
        try:
            with get_connection() as conn:
                conn.execute(
                    """INSERT OR REPLACE INTO ideation_candidates
                       (id, cluster_id, cluster_theme, opportunity_type, description,
                        reasoning, legs_json, market_ids_json, estimated_cost,
                        estimated_payout, estimated_profit, ai_confidence,
                        risk_factors_json, time_sensitivity, status,
                        promoted_opportunity_id, model_used, created_at, expires_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        candidate.id,
                        candidate.cluster_id,
                        candidate.cluster_theme,
                        candidate.opportunity_type,
                        candidate.description,
                        candidate.reasoning,
                        json.dumps(candidate.legs),
                        json.dumps(candidate.market_ids),
                        candidate.estimated_cost,
                        candidate.estimated_payout,
                        candidate.estimated_profit,
                        candidate.ai_confidence,
                        json.dumps(candidate.risk_factors),
                        candidate.time_sensitivity,
                        candidate.status,
                        candidate.promoted_opportunity_id,
                        candidate.model_used,
                        (candidate.created_at or datetime.utcnow()).isoformat(),
                        candidate.expires_at.isoformat() if candidate.expires_at else None,
                    ),
                )
        except Exception:
            logger.exception("Failed to persist ideation candidate %s", candidate.id)

    def _persist_opportunity(self, opp: ArbOpportunity) -> None:
        """Save promoted opportunity to opportunities table."""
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
        except Exception:
            logger.exception("Failed to persist ideation opportunity %s", opp.id)

    def run_cycle(self, markets: list[NormalizedMarket]) -> dict[str, Any]:
        """Run one ideation cycle: cluster → prompt → parse → promote.

        Returns summary dict. Designed to be called from asyncio.to_thread().
        """
        self._last_run = datetime.utcnow()

        if self._is_over_budget():
            logger.info("Ideation daily budget exhausted ($%.2f / $%.2f)",
                        self._daily_cost, self.config.ideation_daily_budget_usd)
            return {"status": "budget_exhausted", "candidates": 0, "promoted": 0}

        # Filter expired markets
        now = datetime.utcnow()
        markets = [m for m in markets if m.end_date is None or m.end_date > now]

        # Cluster
        clusters = cluster_markets(markets)
        logger.info("Ideation: %d clusters from %d markets", len(clusters), len(markets))

        # Select top clusters (skip cooldown ones)
        selected: list[MarketCluster] = []
        for c in clusters:
            if self._is_cluster_on_cooldown(c.cluster_id):
                continue
            selected.append(c)
            if len(selected) >= self.config.ideation_max_clusters:
                break

        if not selected:
            logger.info("No eligible clusters for ideation")
            return {"status": "no_clusters", "candidates": 0, "promoted": 0}

        markets_by_id = {m.market_id: m for m in markets}
        valid_ids = set(markets_by_id.keys())
        cycle_candidates = 0
        cycle_promoted = 0

        for cluster in selected:
            if self._is_over_budget():
                break

            logger.info("Ideation: analyzing cluster '%s' (%d markets)",
                        cluster.theme, len(cluster.markets))

            prompt = _build_ideation_prompt(cluster)
            raw_response = self._call_claude(prompt)

            if raw_response is None:
                continue

            candidates = _parse_ideation_response(raw_response, cluster, valid_ids)

            # Track cooldown — set even if 0 candidates (to avoid re-analyzing)
            self._cluster_cooldown[cluster.cluster_id] = datetime.utcnow()

            for candidate in candidates:
                self._persist_candidate(candidate)
                cycle_candidates += 1
                self._total_candidates += 1

                # Attempt promotion
                opp = _promote_candidate(candidate, markets_by_id, self.config)
                if opp is not None:
                    self._persist_opportunity(opp)
                    candidate.status = "promoted"
                    candidate.promoted_opportunity_id = opp.id
                    self._persist_candidate(candidate)  # update status
                    cycle_promoted += 1
                    self._total_promoted += 1
                    logger.info(
                        "Promoted ideation candidate: %s (type=%s, ROI=%.2f%%)",
                        opp.id, candidate.opportunity_type, opp.simple_roi * 100,
                    )
                else:
                    candidate.status = "not_profitable"
                    self._persist_candidate(candidate)

            logger.info(
                "Cluster '%s': %d candidates, %d promoted",
                cluster.theme, len(candidates), sum(
                    1 for c in candidates if c.status == "promoted"
                ),
            )

        result = {
            "status": "completed",
            "clusters_analyzed": len(selected),
            "candidates": cycle_candidates,
            "promoted": cycle_promoted,
            "daily_cost_usd": round(self._daily_cost, 4),
        }
        logger.info("Ideation cycle complete: %s", result)
        return result
