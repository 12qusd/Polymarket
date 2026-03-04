"""Unit tests for the Polymarket data ingestion layer.

All tests use mock data — no real API calls are made.  Covers:
- Gamma API market parsing
- CLOB order book parsing
- Market normalisation (binary and multi-outcome)
- Tag extraction
- Batch normalisation with error handling
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio

from polymarket.client import PolymarketClient, _order_book_to_dict
from polymarket.config import Config
from polymarket.models import NormalizedMarket, Outcome, OrderLevel
from polymarket.normalizer import (
    extract_tags,
    normalize_market,
    normalize_markets_batch,
    _parse_clob_token_ids,
    _parse_outcomes,
    _parse_outcome_prices,
    _parse_order_book_side,
)


# =====================================================================
# Fixtures – realistic Polymarket API response data
# =====================================================================

@pytest.fixture
def gamma_binary_market() -> dict[str, Any]:
    """A typical binary (Yes/No) market from the Gamma API."""
    return {
        "id": "12345",
        "conditionId": "0xabc123",
        "questionID": "0xdef456",
        "question": "Will Trump win the 2024 presidential election?",
        "category": "Politics",
        "outcomes": '["Yes", "No"]',
        "outcomePrices": '["0.55", "0.45"]',
        "clobTokenIds": '["token_yes_001", "token_no_001"]',
        "endDate": "2024-11-05T00:00:00Z",
        "volume24hr": 150000.0,
        "liquidity": 250000.0,
        "resolutionSource": "https://apnews.com",
        "negRisk": False,
        "active": True,
        "closed": False,
    }


@pytest.fixture
def gamma_multi_outcome_market() -> dict[str, Any]:
    """A multi-outcome market from the Gamma API (e.g. "Who will win?")."""
    return {
        "id": "67890",
        "conditionId": "0xmulti789",
        "question": "Who will win the 2024 Republican primary?",
        "category": "Politics",
        "outcomes": '["Trump", "DeSantis", "Haley", "Ramaswamy"]',
        "outcomePrices": '["0.60", "0.15", "0.18", "0.07"]',
        "clobTokenIds": '["tok_trump", "tok_desantis", "tok_haley", "tok_rama"]',
        "endDate": "2024-07-18T00:00:00Z",
        "volume24hr": 80000.0,
        "liquidity": 120000.0,
        "resolutionSource": "",
        "negRisk": True,
    }


@pytest.fixture
def gamma_crypto_market() -> dict[str, Any]:
    """A crypto price market."""
    return {
        "id": "99999",
        "conditionId": "0xcrypto999",
        "question": "Will Bitcoin be above $100,000 on March 31, 2026?",
        "category": "Crypto",
        "outcomes": '["Yes", "No"]',
        "outcomePrices": '["0.30", "0.70"]',
        "clobTokenIds": '["btc_yes", "btc_no"]',
        "endDate": "2026-03-31T23:59:59Z",
        "volume24hr": 500000.0,
        "liquidity": 750000.0,
        "negRisk": False,
    }


@pytest.fixture
def order_book_yes() -> dict[str, Any]:
    """Realistic order book for a YES token."""
    return {
        "market": "12345",
        "asset_id": "token_yes_001",
        "timestamp": "1709500000",
        "bids": [
            {"price": "0.54", "size": "1000"},
            {"price": "0.53", "size": "2500"},
            {"price": "0.52", "size": "5000"},
            {"price": "0.50", "size": "10000"},
            {"price": "0.45", "size": "20000"},
        ],
        "asks": [
            {"price": "0.56", "size": "800"},
            {"price": "0.57", "size": "2000"},
            {"price": "0.58", "size": "3500"},
            {"price": "0.60", "size": "8000"},
            {"price": "0.65", "size": "15000"},
        ],
    }


@pytest.fixture
def order_book_no() -> dict[str, Any]:
    """Realistic order book for a NO token."""
    return {
        "market": "12345",
        "asset_id": "token_no_001",
        "bids": [
            {"price": "0.44", "size": "1200"},
            {"price": "0.43", "size": "3000"},
            {"price": "0.42", "size": "6000"},
        ],
        "asks": [
            {"price": "0.46", "size": "900"},
            {"price": "0.47", "size": "1800"},
            {"price": "0.48", "size": "4000"},
        ],
    }


@pytest.fixture
def order_books_map(order_book_yes: dict, order_book_no: dict) -> dict[str, dict[str, Any]]:
    """Combined order books map keyed by token ID."""
    return {
        "token_yes_001": order_book_yes,
        "token_no_001": order_book_no,
    }


@pytest.fixture
def clob_order_book_summary() -> MagicMock:
    """Mock of py_clob_client OrderBookSummary dataclass object."""
    bid1 = MagicMock()
    bid1.price = "0.54"
    bid1.size = "1000"

    bid2 = MagicMock()
    bid2.price = "0.53"
    bid2.size = "2500"

    ask1 = MagicMock()
    ask1.price = "0.56"
    ask1.size = "800"

    ask2 = MagicMock()
    ask2.price = "0.57"
    ask2.size = "2000"

    book = MagicMock()
    book.market = "12345"
    book.asset_id = "token_yes_001"
    book.timestamp = "1709500000"
    book.bids = [bid1, bid2]
    book.asks = [ask1, ask2]
    book.min_order_size = "5"
    book.neg_risk = False
    book.tick_size = "0.01"
    book.last_trade_price = "0.55"
    book.hash = "abc123"
    return book


@pytest.fixture
def config_no_proxy() -> Config:
    """Config with no proxy, in-memory feel."""
    return Config(
        polymarket_host="https://clob.polymarket.com",
        chain_id=137,
        proxy_url=None,
        scan_interval_seconds=60,
    )


# =====================================================================
# Tests – Parsing helpers
# =====================================================================

class TestClobTokenIdParsing:
    def test_json_string_list(self) -> None:
        raw = '["token_a", "token_b"]'
        assert _parse_clob_token_ids(raw) == ["token_a", "token_b"]

    def test_native_list(self) -> None:
        raw = ["token_a", "token_b"]
        assert _parse_clob_token_ids(raw) == ["token_a", "token_b"]

    def test_single_string(self) -> None:
        raw = "single_token"
        assert _parse_clob_token_ids(raw) == ["single_token"]

    def test_empty_string(self) -> None:
        assert _parse_clob_token_ids("") == []

    def test_none(self) -> None:
        assert _parse_clob_token_ids(None) == []

    def test_empty_list(self) -> None:
        assert _parse_clob_token_ids([]) == []


class TestOutcomeParsing:
    def test_json_string_list(self) -> None:
        raw = '["Yes", "No"]'
        assert _parse_outcomes(raw) == ["Yes", "No"]

    def test_native_list(self) -> None:
        raw = ["Yes", "No"]
        assert _parse_outcomes(raw) == ["Yes", "No"]

    def test_multi_outcome(self) -> None:
        raw = '["Trump", "Biden", "Other"]'
        assert _parse_outcomes(raw) == ["Trump", "Biden", "Other"]


class TestOutcomePriceParsing:
    def test_json_string_prices(self) -> None:
        raw = '["0.55", "0.45"]'
        result = _parse_outcome_prices(raw)
        assert len(result) == 2
        assert abs(result[0] - 0.55) < 1e-9
        assert abs(result[1] - 0.45) < 1e-9

    def test_native_float_list(self) -> None:
        raw = [0.55, 0.45]
        result = _parse_outcome_prices(raw)
        assert result == [0.55, 0.45]

    def test_empty(self) -> None:
        assert _parse_outcome_prices("") == []
        assert _parse_outcome_prices(None) == []


class TestOrderBookSideParsing:
    def test_valid_levels(self) -> None:
        raw = [
            {"price": "0.54", "size": "1000"},
            {"price": "0.53", "size": "2500"},
        ]
        levels = _parse_order_book_side(raw)
        assert len(levels) == 2
        assert levels[0].price == 0.54
        assert levels[0].size == 1000.0
        assert levels[1].price == 0.53

    def test_skips_zero_price(self) -> None:
        raw = [
            {"price": "0", "size": "1000"},
            {"price": "0.50", "size": "500"},
        ]
        levels = _parse_order_book_side(raw)
        assert len(levels) == 1
        assert levels[0].price == 0.50

    def test_skips_invalid_entries(self) -> None:
        raw = [
            {"price": "bad", "size": "1000"},
            {"price": "0.50", "size": "500"},
        ]
        levels = _parse_order_book_side(raw)
        assert len(levels) == 1

    def test_empty(self) -> None:
        assert _parse_order_book_side([]) == []


# =====================================================================
# Tests – Tag extraction
# =====================================================================

class TestTagExtraction:
    def test_political_figure(self) -> None:
        tags = extract_tags("Will Trump win the 2024 election?")
        assert "trump" in tags
        assert "2024" in [t.upper() for t in tags] or "2024" in tags
        assert "election" in tags
        assert "win" in tags

    def test_crypto_question(self) -> None:
        tags = extract_tags("Will Bitcoin be above $100,000 by Q3 2026?")
        assert "crypto" in tags
        assert "above" in tags
        assert "Q3" in tags or "q3" in tags

    def test_sports_question(self) -> None:
        tags = extract_tags("Will LeBron win the NBA MVP in 2026?")
        assert "lebron" in tags
        assert "sports" in tags
        assert "win" in tags

    def test_tech_question(self) -> None:
        tags = extract_tags("Will OpenAI release GPT-5 before 2026?")
        assert "tech" in tags
        assert "before" in tags

    def test_geopolitics(self) -> None:
        tags = extract_tags("Will Russia and Ukraine agree to a ceasefire in 2026?")
        assert "geopolitics" in tags

    def test_multiple_people(self) -> None:
        tags = extract_tags("Will Biden or Harris win against Trump?")
        assert "biden" in tags
        assert "harris" in tags
        assert "trump" in tags

    def test_finance_terms(self) -> None:
        tags = extract_tags("Will the S&P 500 reach above 6000?")
        assert "finance" in tags
        assert "above" in tags
        assert "reach" in tags

    def test_no_tags(self) -> None:
        tags = extract_tags("Something very generic happening")
        # Should still return empty or minimal
        assert isinstance(tags, list)

    def test_deduplication(self) -> None:
        tags = extract_tags("Trump wins, Trump loses")
        assert tags.count("trump") == 1


# =====================================================================
# Tests – Market normalisation
# =====================================================================

class TestNormalizeBinaryMarket:
    def test_basic_normalisation(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)

        assert market.market_id == "12345"
        assert market.condition_id == "0xabc123"
        assert "Trump" in market.question
        assert market.is_binary is True
        assert len(market.outcomes) == 2

    def test_outcome_labels(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)
        labels = [o.label for o in market.outcomes]
        assert "Yes" in labels
        assert "No" in labels

    def test_outcome_token_ids(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)
        token_ids = [o.token_id for o in market.outcomes]
        assert "token_yes_001" in token_ids
        assert "token_no_001" in token_ids

    def test_outcome_prices_from_api(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)
        yes_outcome = next(o for o in market.outcomes if o.label == "Yes")
        no_outcome = next(o for o in market.outcomes if o.label == "No")
        assert abs(yes_outcome.last_price - 0.55) < 1e-9
        assert abs(no_outcome.last_price - 0.45) < 1e-9

    def test_order_book_populated(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)
        yes_outcome = next(o for o in market.outcomes if o.token_id == "token_yes_001")

        # Best bid = 0.54, best ask = 0.56
        assert abs(yes_outcome.best_bid - 0.54) < 1e-9
        assert abs(yes_outcome.best_ask - 0.56) < 1e-9
        assert len(yes_outcome.bid_depth) == 5
        assert len(yes_outcome.ask_depth) == 5

    def test_no_order_book_data(self, gamma_binary_market: dict) -> None:
        """Market normalises even without order book data."""
        market = normalize_market(gamma_binary_market, {})
        assert market.market_id == "12345"
        yes_outcome = next(o for o in market.outcomes if o.label == "Yes")
        assert yes_outcome.best_bid == 0.0
        assert yes_outcome.best_ask == 0.0

    def test_end_date_parsing(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)
        assert market.end_date is not None
        assert market.end_date.year == 2024
        assert market.end_date.month == 11

    def test_volume_and_liquidity(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)
        assert market.volume_24h == 150000.0
        # Liquidity should be max of API value and computed book liquidity
        assert market.liquidity >= 250000.0

    def test_tags_extracted(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)
        assert "trump" in market.tags
        assert "election" in market.tags

    def test_neg_risk_flag(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)
        assert market.neg_risk is False

    def test_total_ask_sum(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)
        # YES ask=0.56, NO ask=0.46 => total ~1.02
        total = market.total_ask_sum
        assert 1.0 <= total <= 1.10

    def test_spread(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)
        yes_outcome = next(o for o in market.outcomes if o.token_id == "token_yes_001")
        # spread = 0.56 - 0.54 = 0.02
        assert abs(yes_outcome.spread - 0.02) < 1e-9

    def test_mid_price(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        market = normalize_market(gamma_binary_market, order_books_map)
        yes_outcome = next(o for o in market.outcomes if o.token_id == "token_yes_001")
        assert abs(yes_outcome.mid_price - 0.55) < 1e-9


class TestNormalizeMultiOutcomeMarket:
    def test_four_outcomes(self, gamma_multi_outcome_market: dict) -> None:
        market = normalize_market(gamma_multi_outcome_market, {})
        assert len(market.outcomes) == 4
        assert market.is_binary is False

    def test_outcome_labels(self, gamma_multi_outcome_market: dict) -> None:
        market = normalize_market(gamma_multi_outcome_market, {})
        labels = {o.label for o in market.outcomes}
        assert labels == {"Trump", "DeSantis", "Haley", "Ramaswamy"}

    def test_outcome_prices(self, gamma_multi_outcome_market: dict) -> None:
        market = normalize_market(gamma_multi_outcome_market, {})
        trump = next(o for o in market.outcomes if o.label == "Trump")
        assert abs(trump.last_price - 0.60) < 1e-9

    def test_neg_risk(self, gamma_multi_outcome_market: dict) -> None:
        market = normalize_market(gamma_multi_outcome_market, {})
        assert market.neg_risk is True

    def test_tags_contain_candidates(self, gamma_multi_outcome_market: dict) -> None:
        market = normalize_market(gamma_multi_outcome_market, {})
        # Question mentions Trump, DeSantis, Haley, Ramaswamy
        assert "trump" in market.tags
        assert "desantis" in market.tags
        assert "haley" in market.tags
        assert "ramaswamy" in market.tags


class TestNormalizeCryptoMarket:
    def test_crypto_tags(self, gamma_crypto_market: dict) -> None:
        market = normalize_market(gamma_crypto_market, {})
        assert "crypto" in market.tags
        assert "above" in market.tags

    def test_end_date(self, gamma_crypto_market: dict) -> None:
        market = normalize_market(gamma_crypto_market, {})
        assert market.end_date is not None
        assert market.end_date.year == 2026


class TestNormalizationEdgeCases:
    def test_missing_clob_token_ids(self) -> None:
        raw = {
            "id": "edge1",
            "conditionId": "0xedge",
            "question": "Some question?",
        }
        market = normalize_market(raw, {})
        assert market.market_id == "edge1"
        assert len(market.outcomes) == 0

    def test_missing_id_raises(self) -> None:
        raw = {"question": "No ID market?"}
        with pytest.raises(ValueError, match="no id"):
            normalize_market(raw, {})

    def test_native_list_format(self) -> None:
        """Some API responses return lists natively instead of JSON strings."""
        raw = {
            "id": "native1",
            "conditionId": "0xnat",
            "question": "Native list test?",
            "outcomes": ["Yes", "No"],
            "outcomePrices": [0.4, 0.6],
            "clobTokenIds": ["tok_y", "tok_n"],
        }
        market = normalize_market(raw, {})
        assert len(market.outcomes) == 2
        assert market.outcomes[0].label == "Yes"
        assert abs(market.outcomes[0].last_price - 0.4) < 1e-9

    def test_no_outcome_labels_generates_defaults(self) -> None:
        raw = {
            "id": "nolabel1",
            "conditionId": "0xnl",
            "question": "Missing labels?",
            "clobTokenIds": '["tok_a", "tok_b"]',
        }
        market = normalize_market(raw, {})
        assert market.outcomes[0].label == "Yes"
        assert market.outcomes[1].label == "No"

    def test_last_updated_is_set(self, gamma_binary_market: dict) -> None:
        market = normalize_market(gamma_binary_market, {})
        assert market.last_updated is not None
        # Should be very recent (within last few seconds)
        delta = (datetime.utcnow() - market.last_updated).total_seconds()
        assert delta < 10


# =====================================================================
# Tests – Batch normalisation
# =====================================================================

class TestBatchNormalization:
    def test_batch_succeeds(
        self,
        gamma_binary_market: dict,
        gamma_multi_outcome_market: dict,
        gamma_crypto_market: dict,
    ) -> None:
        markets = normalize_markets_batch(
            [gamma_binary_market, gamma_multi_outcome_market, gamma_crypto_market]
        )
        assert len(markets) == 3

    def test_batch_skips_failures(self, gamma_binary_market: dict) -> None:
        bad_market: dict[str, Any] = {"question": "No ID"}  # will fail
        markets = normalize_markets_batch([gamma_binary_market, bad_market])
        assert len(markets) == 1
        assert markets[0].market_id == "12345"

    def test_batch_all_fail(self) -> None:
        bad1: dict[str, Any] = {"question": "No ID 1"}
        bad2: dict[str, Any] = {"question": "No ID 2"}
        markets = normalize_markets_batch([bad1, bad2])
        assert len(markets) == 0

    def test_batch_with_order_books(
        self, gamma_binary_market: dict, order_books_map: dict
    ) -> None:
        markets = normalize_markets_batch([gamma_binary_market], order_books_map)
        assert len(markets) == 1
        yes = next(o for o in markets[0].outcomes if o.token_id == "token_yes_001")
        assert yes.best_bid > 0


# =====================================================================
# Tests – Order book conversion helper
# =====================================================================

class TestOrderBookToDict:
    def test_dict_passthrough(self) -> None:
        d = {"bids": [{"price": "0.5", "size": "100"}], "asks": []}
        assert _order_book_to_dict(d) is d

    def test_object_conversion(self, clob_order_book_summary: MagicMock) -> None:
        result = _order_book_to_dict(clob_order_book_summary)
        assert result["market"] == "12345"
        assert result["asset_id"] == "token_yes_001"
        assert len(result["bids"]) == 2
        assert len(result["asks"]) == 2
        assert result["bids"][0]["price"] == "0.54"
        assert result["asks"][0]["price"] == "0.56"


# =====================================================================
# Tests – Async client (mocked HTTP)
# =====================================================================

class TestPolymarketClientGetMarkets:
    @pytest.mark.asyncio
    async def test_get_markets_returns_list(self, config_no_proxy: Config) -> None:
        client = PolymarketClient(config_no_proxy)
        mock_response = [
            {"id": "1", "question": "Q1"},
            {"id": "2", "question": "Q2"},
        ]

        with patch.object(client, "_request", new_callable=AsyncMock, return_value=mock_response):
            markets = await client.get_markets(limit=10, offset=0)

        assert len(markets) == 2
        assert markets[0]["id"] == "1"

    @pytest.mark.asyncio
    async def test_get_markets_active_filter(self, config_no_proxy: Config) -> None:
        client = PolymarketClient(config_no_proxy)

        with patch.object(client, "_request", new_callable=AsyncMock, return_value=[]) as mock_req:
            await client.get_markets(active=True, closed=False)

        call_kwargs = mock_req.call_args
        params = call_kwargs.kwargs.get("params") or call_kwargs[1].get("params", {})
        assert params.get("active") == "true"
        assert params.get("closed") == "false"


class TestPolymarketClientGetAllActive:
    @pytest.mark.asyncio
    async def test_pagination(self, config_no_proxy: Config) -> None:
        """Verifies auto-pagination stops when a partial page is returned."""
        client = PolymarketClient(config_no_proxy)

        page1 = [{"id": str(i)} for i in range(100)]
        page2 = [{"id": str(i)} for i in range(100, 150)]  # partial page

        call_count = 0

        async def mock_get_markets(**kwargs: Any) -> list[dict]:
            nonlocal call_count
            call_count += 1
            if kwargs.get("offset", 0) == 0:
                return page1
            return page2

        with patch.object(client, "get_markets", side_effect=mock_get_markets):
            markets = await client.get_all_active_markets()

        assert len(markets) == 150
        assert call_count == 2

    @pytest.mark.asyncio
    async def test_empty_result(self, config_no_proxy: Config) -> None:
        client = PolymarketClient(config_no_proxy)

        with patch.object(client, "get_markets", new_callable=AsyncMock, return_value=[]):
            markets = await client.get_all_active_markets()

        assert markets == []


class TestPolymarketClientOrderBook:
    @pytest.mark.asyncio
    async def test_get_order_book(
        self,
        config_no_proxy: Config,
        clob_order_book_summary: MagicMock,
    ) -> None:
        client = PolymarketClient(config_no_proxy)

        mock_clob = MagicMock()
        mock_clob.get_order_book.return_value = clob_order_book_summary
        client._clob_client = mock_clob

        book = await client.get_order_book("token_yes_001")
        assert book["asset_id"] == "token_yes_001"
        assert len(book["bids"]) == 2
        mock_clob.get_order_book.assert_called_once_with("token_yes_001")

    @pytest.mark.asyncio
    async def test_get_price(self, config_no_proxy: Config) -> None:
        client = PolymarketClient(config_no_proxy)

        mock_clob = MagicMock()
        mock_clob.get_price.return_value = "0.55"
        client._clob_client = mock_clob

        price = await client.get_price("token_yes_001", "BUY")
        assert abs(price - 0.55) < 1e-9

    @pytest.mark.asyncio
    async def test_get_midpoint(self, config_no_proxy: Config) -> None:
        client = PolymarketClient(config_no_proxy)

        mock_clob = MagicMock()
        mock_clob.get_midpoint.return_value = "0.55"
        client._clob_client = mock_clob

        mid = await client.get_midpoint("token_yes_001")
        assert abs(mid - 0.55) < 1e-9

    @pytest.mark.asyncio
    async def test_get_price_handles_invalid(self, config_no_proxy: Config) -> None:
        client = PolymarketClient(config_no_proxy)

        mock_clob = MagicMock()
        mock_clob.get_price.return_value = None
        client._clob_client = mock_clob

        price = await client.get_price("token_x", "BUY")
        assert price == 0.0


# =====================================================================
# Tests – NormalizedMarket model properties
# =====================================================================

class TestNormalizedMarketProperties:
    def test_is_binary(self, gamma_binary_market: dict, order_books_map: dict) -> None:
        m = normalize_market(gamma_binary_market, order_books_map)
        assert m.is_binary is True

    def test_is_not_binary(self, gamma_multi_outcome_market: dict) -> None:
        m = normalize_market(gamma_multi_outcome_market, {})
        assert m.is_binary is False

    def test_is_stale_when_fresh(self, gamma_binary_market: dict) -> None:
        m = normalize_market(gamma_binary_market, {})
        assert m.is_stale is False

    def test_is_stale_when_old(self, gamma_binary_market: dict) -> None:
        m = normalize_market(gamma_binary_market, {})
        m.last_updated = datetime.utcnow() - timedelta(minutes=10)
        assert m.is_stale is True

    def test_days_to_resolution(self, gamma_binary_market: dict) -> None:
        m = normalize_market(gamma_binary_market, {})
        # End date is in the past (2024), so days_to_resolution should be >= 1
        assert m.days_to_resolution >= 1

    def test_days_to_resolution_future(self, gamma_crypto_market: dict) -> None:
        m = normalize_market(gamma_crypto_market, {})
        # End date is 2026-03-31, which may be in the future
        assert m.days_to_resolution >= 1


class TestOutcomeLiquidity:
    def test_liquidity_within_pct(self) -> None:
        outcome = Outcome(
            token_id="test",
            label="Yes",
            last_price=0.50,
            best_bid=0.49,
            best_ask=0.51,
            bid_depth=[
                OrderLevel(price=0.49, size=1000),
                OrderLevel(price=0.48, size=2000),
                OrderLevel(price=0.40, size=5000),  # outside 5%
            ],
            ask_depth=[
                OrderLevel(price=0.51, size=800),
                OrderLevel(price=0.52, size=1500),
                OrderLevel(price=0.60, size=3000),  # outside 5%
            ],
        )
        # mid_price = (0.49 + 0.51) / 2 = 0.50
        # 5% range: 0.475 to 0.525
        # Bids in range: 0.49*1000 + 0.48*2000 = 490 + 960 = 1450
        # Asks in range: 0.51*800 + 0.52*1500 = 408 + 780 = 1188
        # Total ~ 2638
        liq = outcome.liquidity_within_pct(5.0)
        assert liq > 2000
        assert liq < 3000
