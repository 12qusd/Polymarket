"""Tests for the AI ideation worker.

Covers:
- Market clustering (entity extraction, union-find, richness sorting)
- Response parsing (valid JSON, invalid market IDs, empty results)
- Candidate promotion (profitable, not profitable, missing markets)
- IdeationWorker budget tracking
"""

from __future__ import annotations

import json
import pytest
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock

from polymarket.models import (
    NormalizedMarket,
    Outcome,
    Side,
    StrategyType,
    POLYMARKET_TAKER_FEE_PCT,
)
from arb_engine.strategies.ai_ideation import (
    MarketCluster,
    IdeationCandidate,
    IdeationWorker,
    cluster_markets,
    _extract_entity_tags,
    _build_ideation_prompt,
    _parse_ideation_response,
    _promote_candidate,
)
from polymarket.config import Config


# ======================================================================
# Fixture helpers
# ======================================================================

def _make_outcome(label: str, best_ask: float, best_bid: float = 0.0, token_id: str = "") -> Outcome:
    if not token_id:
        token_id = f"tok_{label.lower()}"
    return Outcome(
        token_id=token_id,
        label=label,
        last_price=(best_ask + best_bid) / 2 if best_bid else best_ask,
        best_bid=best_bid,
        best_ask=best_ask,
    )


def _make_market(
    market_id: str,
    question: str,
    category: str = "Politics",
    outcomes: list[Outcome] | None = None,
    tags: list[str] | None = None,
    liquidity: float = 1000.0,
    volume_24h: float = 500.0,
    end_date: datetime | None = None,
) -> NormalizedMarket:
    if outcomes is None:
        outcomes = [
            _make_outcome("Yes", 0.60, 0.58),
            _make_outcome("No", 0.42, 0.40),
        ]
    if end_date is None:
        end_date = datetime.utcnow() + timedelta(days=30)
    return NormalizedMarket(
        market_id=market_id,
        condition_id=f"cond_{market_id}",
        question=question,
        category=category,
        outcomes=outcomes,
        end_date=end_date,
        volume_24h=volume_24h,
        liquidity=liquidity,
        tags=tags or [],
        last_updated=datetime.utcnow(),
    )


# ======================================================================
# Entity tag extraction
# ======================================================================

class TestEntityExtraction:
    def test_extracts_capitalized_words(self):
        m = _make_market("m1", "Will Trump win the 2024 Election?", tags=["elections"])
        tags = _extract_entity_tags(m)
        assert "trump" in tags
        assert "election" in tags
        assert "elections" in tags

    def test_skips_common_words(self):
        m = _make_market("m1", "Will the Fed raise rates?")
        tags = _extract_entity_tags(m)
        assert "will" not in tags
        assert "the" not in tags
        assert "fed" in tags

    def test_uses_explicit_tags(self):
        m = _make_market("m1", "Price question", tags=["Bitcoin", "crypto"])
        tags = _extract_entity_tags(m)
        assert "bitcoin" in tags
        assert "crypto" in tags


# ======================================================================
# Clustering
# ======================================================================

class TestClustering:
    def test_clusters_by_shared_entities(self):
        markets = [
            _make_market("m1", "Will Trump win the Primary?", category="Politics", tags=["trump"]),
            _make_market("m2", "Will Trump win the Election?", category="Politics", tags=["trump"]),
            _make_market("m3", "Will Biden run again?", category="Politics", tags=["biden"]),
        ]
        clusters = cluster_markets(markets)
        # m1 and m2 share "trump" tag, should be in same cluster
        assert len(clusters) >= 1
        cluster_market_ids = [
            sorted(m.market_id for m in c.markets) for c in clusters
        ]
        assert ["m1", "m2"] in cluster_market_ids

    def test_no_cluster_for_single_market(self):
        markets = [_make_market("m1", "Solo market")]
        clusters = cluster_markets(markets)
        assert len(clusters) == 0

    def test_different_categories_separate(self):
        markets = [
            _make_market("m1", "Will Bitcoin reach 100k?", category="Crypto", tags=["bitcoin"]),
            _make_market("m2", "Will Bitcoin ETF pass?", category="Finance", tags=["bitcoin"]),
        ]
        clusters = cluster_markets(markets)
        # Different categories → not clustered together
        for c in clusters:
            market_ids = [m.market_id for m in c.markets]
            assert not ("m1" in market_ids and "m2" in market_ids)

    def test_max_10_markets_per_cluster(self):
        markets = [
            _make_market(f"m{i}", f"Will Candidate{i} win? Trump election", category="Politics", tags=["trump"])
            for i in range(15)
        ]
        clusters = cluster_markets(markets)
        for c in clusters:
            assert len(c.markets) <= 10

    def test_richness_score_sorting(self):
        markets = [
            _make_market("m1", "Trump Primary?", category="Politics", tags=["trump"], liquidity=100),
            _make_market("m2", "Trump Election?", category="Politics", tags=["trump"], liquidity=100),
            _make_market("m3", "Bitcoin 100k?", category="Crypto", tags=["bitcoin"], liquidity=5000),
            _make_market("m4", "Bitcoin 200k?", category="Crypto", tags=["bitcoin"], liquidity=5000),
        ]
        clusters = cluster_markets(markets)
        assert len(clusters) == 2
        # Crypto cluster should be first (higher liquidity → higher richness)
        assert clusters[0].category == "crypto"

    def test_empty_markets(self):
        assert cluster_markets([]) == []


# ======================================================================
# Response parsing
# ======================================================================

class TestResponseParsing:
    def _make_cluster(self) -> MarketCluster:
        return MarketCluster(
            cluster_id="test123",
            theme="Politics / trump",
            category="Politics",
            markets=[
                _make_market("m1", "Will Trump win Primary?"),
                _make_market("m2", "Will Trump win Election?"),
            ],
        )

    def test_parses_valid_response(self):
        cluster = self._make_cluster()
        response = json.dumps({
            "opportunities": [{
                "type": "logical_implication",
                "confidence": 0.8,
                "description": "Implication violation",
                "reasoning": "Winning election requires winning primary",
                "legs": [
                    {"market_id": "m1", "outcome": "Yes", "side": "BUY", "price": 0.50},
                    {"market_id": "m2", "outcome": "Yes", "side": "SELL", "price": 0.60},
                ],
                "estimated_cost": 0.50,
                "estimated_payout": 1.0,
                "estimated_profit": 0.48,
                "risk_factors": ["timing"],
                "time_sensitivity": "medium",
            }]
        })
        candidates = _parse_ideation_response(response, cluster, {"m1", "m2"})
        assert len(candidates) == 1
        c = candidates[0]
        assert c.opportunity_type == "logical_implication"
        assert c.ai_confidence == 0.8
        assert len(c.legs) == 2
        assert c.cluster_id == "test123"

    def test_rejects_invalid_market_ids(self):
        cluster = self._make_cluster()
        response = json.dumps({
            "opportunities": [{
                "type": "negation_pair",
                "confidence": 0.9,
                "description": "test",
                "reasoning": "test",
                "legs": [
                    {"market_id": "FAKE_ID", "outcome": "Yes", "side": "BUY", "price": 0.5},
                ],
                "estimated_cost": 0.5,
                "estimated_payout": 1.0,
                "estimated_profit": 0.48,
            }]
        })
        candidates = _parse_ideation_response(response, cluster, {"m1", "m2"})
        assert len(candidates) == 0

    def test_handles_empty_opportunities(self):
        cluster = self._make_cluster()
        response = json.dumps({"opportunities": []})
        candidates = _parse_ideation_response(response, cluster, {"m1", "m2"})
        assert len(candidates) == 0

    def test_handles_markdown_wrapped_json(self):
        cluster = self._make_cluster()
        response = '```json\n{"opportunities": []}\n```'
        candidates = _parse_ideation_response(response, cluster, {"m1", "m2"})
        assert len(candidates) == 0  # valid parse, just no opps

    def test_handles_invalid_json(self):
        cluster = self._make_cluster()
        candidates = _parse_ideation_response("not json", cluster, {"m1", "m2"})
        assert len(candidates) == 0

    def test_skips_legs_with_no_entries(self):
        cluster = self._make_cluster()
        response = json.dumps({
            "opportunities": [{
                "type": "test",
                "confidence": 0.5,
                "description": "no legs",
                "reasoning": "test",
                "legs": [],
            }]
        })
        candidates = _parse_ideation_response(response, cluster, {"m1", "m2"})
        assert len(candidates) == 0


# ======================================================================
# Candidate promotion
# ======================================================================

class TestPromotion:
    def _make_config(self, min_confidence: float = 0.3) -> Config:
        config = Config()
        config.ideation_min_confidence = min_confidence
        return config

    def test_promotes_profitable_candidate(self):
        m1 = _make_market(
            "m1", "Will A happen?",
            outcomes=[
                _make_outcome("Yes", best_ask=0.40, best_bid=0.38, token_id="tok_a_yes"),
                _make_outcome("No", best_ask=0.55, best_bid=0.53, token_id="tok_a_no"),
            ],
        )
        m2 = _make_market(
            "m2", "Will A NOT happen?",
            outcomes=[
                _make_outcome("Yes", best_ask=0.45, best_bid=0.43, token_id="tok_b_yes"),
                _make_outcome("No", best_ask=0.50, best_bid=0.48, token_id="tok_b_no"),
            ],
        )

        candidate = IdeationCandidate(
            id="cand1",
            cluster_id="cl1",
            cluster_theme="test",
            opportunity_type="negation_pair",
            description="Negation pair arb",
            reasoning="Sum of YES < 1.0",
            legs=[
                {"market_id": "m1", "outcome": "Yes", "side": "BUY", "price": 0.40},
                {"market_id": "m2", "outcome": "Yes", "side": "BUY", "price": 0.45},
            ],
            market_ids=["m1", "m2"],
            estimated_cost=0.85,
            estimated_payout=1.0,
            estimated_profit=0.13,
            ai_confidence=0.8,
        )

        markets_by_id = {"m1": m1, "m2": m2}
        config = self._make_config()

        opp = _promote_candidate(candidate, markets_by_id, config)
        assert opp is not None
        assert opp.strategy == StrategyType.AI_IDEATION
        assert opp.id == "ideation-cand1"
        assert opp.metadata["source"] == "ai_ideation"
        assert opp.simple_roi > 0
        assert len(opp.legs) == 2

    def test_rejects_below_confidence(self):
        m1 = _make_market("m1", "Test?")
        candidate = IdeationCandidate(
            id="cand_low",
            cluster_id="cl1",
            cluster_theme="test",
            opportunity_type="relative_value",
            description="Low confidence",
            reasoning="Maybe",
            legs=[{"market_id": "m1", "outcome": "Yes", "side": "BUY", "price": 0.50}],
            market_ids=["m1"],
            ai_confidence=0.1,
        )
        config = self._make_config(min_confidence=0.5)
        opp = _promote_candidate(candidate, {"m1": m1}, config)
        assert opp is None

    def test_rejects_missing_market(self):
        candidate = IdeationCandidate(
            id="cand_miss",
            cluster_id="cl1",
            cluster_theme="test",
            opportunity_type="negation_pair",
            description="Missing market",
            reasoning="test",
            legs=[{"market_id": "nonexistent", "outcome": "Yes", "side": "BUY", "price": 0.50}],
            market_ids=["nonexistent"],
            ai_confidence=0.9,
        )
        config = self._make_config()
        opp = _promote_candidate(candidate, {}, config)
        assert opp is None

    def test_rejects_missing_outcome_label(self):
        m1 = _make_market(
            "m1", "Test?",
            outcomes=[_make_outcome("Yes", 0.50, 0.48), _make_outcome("No", 0.52, 0.50)],
        )
        candidate = IdeationCandidate(
            id="cand_bad_label",
            cluster_id="cl1",
            cluster_theme="test",
            opportunity_type="negation_pair",
            description="Bad label",
            reasoning="test",
            legs=[{"market_id": "m1", "outcome": "Maybe", "side": "BUY", "price": 0.50}],
            market_ids=["m1"],
            ai_confidence=0.9,
        )
        config = self._make_config()
        opp = _promote_candidate(candidate, {"m1": m1}, config)
        assert opp is None

    def test_rejects_unprofitable_after_fees(self):
        # Cost is very close to payout, fees eat profit
        m1 = _make_market(
            "m1", "Test?",
            outcomes=[_make_outcome("Yes", best_ask=0.50, best_bid=0.48)],
        )
        m2 = _make_market(
            "m2", "Test NOT?",
            outcomes=[_make_outcome("Yes", best_ask=0.49, best_bid=0.47)],
        )
        candidate = IdeationCandidate(
            id="cand_unprof",
            cluster_id="cl1",
            cluster_theme="test",
            opportunity_type="negation_pair",
            description="Too expensive",
            reasoning="test",
            legs=[
                {"market_id": "m1", "outcome": "Yes", "side": "BUY", "price": 0.50},
                {"market_id": "m2", "outcome": "Yes", "side": "BUY", "price": 0.49},
            ],
            market_ids=["m1", "m2"],
            ai_confidence=0.9,
        )
        config = self._make_config()
        opp = _promote_candidate(candidate, {"m1": m1, "m2": m2}, config)
        # 0.50 + 0.49 = 0.99, plus 2% fees on each ≈ 0.0198 → net profit negative
        assert opp is None


# ======================================================================
# Ideation prompt
# ======================================================================

class TestPromptBuilder:
    def test_prompt_contains_market_ids(self):
        cluster = MarketCluster(
            cluster_id="test",
            theme="test theme",
            category="Politics",
            markets=[
                _make_market("m1", "Will A win?"),
                _make_market("m2", "Will B win?"),
            ],
        )
        prompt = _build_ideation_prompt(cluster)
        assert "m1" in prompt
        assert "m2" in prompt
        assert "test theme" in prompt
        assert "2%" in prompt

    def test_prompt_contains_prices(self):
        m = _make_market(
            "m1", "Test?",
            outcomes=[_make_outcome("Yes", 0.65, 0.63)],
        )
        cluster = MarketCluster(
            cluster_id="t",
            theme="t",
            category="Test",
            markets=[m, _make_market("m2", "Test2?")],
        )
        prompt = _build_ideation_prompt(cluster)
        assert "0.6500" in prompt  # best_ask
        assert "0.6300" in prompt  # best_bid


# ======================================================================
# IdeationWorker budget + status
# ======================================================================

class TestIdeationWorker:
    def test_budget_tracking(self):
        config = Config()
        config.ideation_daily_budget_usd = 1.0
        worker = IdeationWorker(config=config)
        assert not worker._is_over_budget()

        worker._daily_cost = 1.5
        assert worker._is_over_budget()

    def test_daily_budget_resets(self):
        config = Config()
        worker = IdeationWorker(config=config)
        worker._daily_cost = 10.0
        worker._daily_cost_reset = datetime.utcnow() - timedelta(days=2)
        assert not worker._is_over_budget()  # resets because date changed
        assert worker._daily_cost == 0.0

    def test_status_dict(self):
        config = Config()
        worker = IdeationWorker(config=config)
        status = worker.status
        assert "daily_cost_usd" in status
        assert "daily_budget_usd" in status
        assert "total_candidates" in status
        assert "total_promoted" in status
        assert status["last_run"] is None

    def test_run_cycle_over_budget(self):
        config = Config()
        config.ideation_daily_budget_usd = 0.01
        worker = IdeationWorker(config=config)
        worker._daily_cost = 1.0
        worker._daily_cost_reset = datetime.utcnow()  # set to today so it doesn't reset
        markets = [
            _make_market("m1", "Will Trump win?", tags=["trump"]),
            _make_market("m2", "Will Trump lose?", tags=["trump"]),
        ]
        result = worker.run_cycle(markets)
        assert result["status"] == "budget_exhausted"

    def test_run_cycle_no_markets(self):
        config = Config()
        worker = IdeationWorker(config=config)
        result = worker.run_cycle([])
        assert result["candidates"] == 0

    def test_cluster_cooldown(self):
        config = Config()
        config.ideation_interval_seconds = 3600
        worker = IdeationWorker(config=config)
        worker._cluster_cooldown["test_cluster"] = datetime.utcnow()
        assert worker._is_cluster_on_cooldown("test_cluster")
        assert not worker._is_cluster_on_cooldown("other_cluster")


# ======================================================================
# Analyzer ideation context
# ======================================================================

class TestAnalyzerIdeationContext:
    def test_adds_extra_scrutiny_for_ideation(self):
        from arb_engine.analyzer import _build_analysis_prompt
        opp = {
            "strategy": "ai_ideation",
            "description": "test",
            "cost_to_enter": 0.85,
            "guaranteed_payout": 1.0,
            "gross_spread": 0.15,
            "fees": 0.02,
            "net_spread": 0.13,
            "simple_roi": 0.15,
            "annualized_roi": 2.0,
            "days_to_resolution": 30,
            "max_executable_size": 100,
            "legs": [{"market_id": "m1", "outcome_label": "Yes", "side": "BUY", "target_price": 0.50, "size": 1.0, "best_bid": 0.48, "best_ask": 0.50}],
            "metadata": {
                "source": "ai_ideation",
                "opportunity_type": "negation_pair",
                "reasoning": "Sum of YES < 1.0",
                "ai_confidence": 0.8,
                "risk_factors": ["timing", "liquidity"],
            },
        }
        prompt = _build_analysis_prompt(opp, [])
        assert "Extra Scrutiny Required" in prompt
        assert "negation_pair" in prompt
        assert "Sum of YES < 1.0" in prompt
        assert "timing" in prompt

    def test_no_extra_section_for_regular_opps(self):
        from arb_engine.analyzer import _build_analysis_prompt
        opp = {
            "strategy": "intra_market",
            "description": "test",
            "cost_to_enter": 0.95,
            "guaranteed_payout": 1.0,
            "gross_spread": 0.05,
            "fees": 0.02,
            "net_spread": 0.03,
            "simple_roi": 0.03,
            "annualized_roi": 0.5,
            "days_to_resolution": 30,
            "max_executable_size": 100,
            "legs": [],
            "metadata": {},
        }
        prompt = _build_analysis_prompt(opp, [])
        assert "Extra Scrutiny" not in prompt


# ======================================================================
# Model enum
# ======================================================================

class TestStrategyTypeEnum:
    def test_ai_ideation_in_enum(self):
        assert StrategyType.AI_IDEATION == "ai_ideation"
        assert StrategyType.AI_IDEATION.value == "ai_ideation"
