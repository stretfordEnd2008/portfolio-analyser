import os
import sys
import unittest
from datetime import datetime
from types import ModuleType
from unittest.mock import patch

from fastapi import HTTPException

from market_data import (
    MarketDataError,
    MissingCredentialError,
    _normalize_points,
    fetch_market_data,
    list_providers,
    market_data_quote,
    market_data_search,
    search_market_data,
)


class MarketDataTests(unittest.TestCase):
    def test_normalizes_series_and_ignores_missing_values(self):
        result = _normalize_points(
            [
                {"date": "2025-01-02", "value": "102"},
                {"date": "2025-01-01", "value": "100"},
                {"date": "2025-01-03", "value": "."},
            ],
            "USD",
            "TEST",
            "Example",
            "equity",
            "daily",
        )

        self.assertEqual(result["points"], [
            {"date": "2025-01-01", "close": 100.0},
            {"date": "2025-01-02", "close": 102.0},
        ])
        self.assertEqual(result["quote"]["change_pct"], 2.0)
        self.assertEqual(result["quote"]["as_of"], "2025-01-02")

    def test_yahoo_adapter_preserves_yfinance_history_support(self):
        class FakeSeries:
            def dropna(self):
                return self

            def items(self):
                return [
                    (datetime(2025, 1, 1), 100.0),
                    (datetime(2025, 1, 2), 102.0),
                ]

        class FakeHistory:
            empty = False

            def __contains__(self, key):
                return key == "Close"

            def __getitem__(self, key):
                return FakeSeries()

        class FakeTicker:
            def history(self, **kwargs):
                return FakeHistory()

        fake_yfinance = ModuleType("yfinance")
        fake_yfinance.Ticker = lambda symbol: FakeTicker()
        with patch.dict(sys.modules, {"yfinance": fake_yfinance}):
            result = fetch_market_data("yahoo", "AAPL", "equity")

        self.assertEqual(result["provider"], "Yahoo Finance (yfinance)")
        self.assertEqual(result["quote"]["price"], 102.0)

    @patch.dict(os.environ, {"ALPHA_VANTAGE_API_KEY": "test-key"})
    @patch("market_data._get_json")
    def test_alpha_vantage_normalizes_daily_equity_history(self, get_json):
        get_json.return_value = {
            "Time Series (Daily)": {
                "2025-01-02": {"4. close": "102"},
                "2025-01-01": {"4. close": "100"},
            }
        }

        result = fetch_market_data("alpha_vantage", "TEST", "equity")

        self.assertEqual(result["provider"], "Alpha Vantage")
        self.assertEqual(result["quote"]["price"], 102.0)
        self.assertEqual(get_json.call_args.args[1]["function"], "TIME_SERIES_DAILY")

    @patch.dict(os.environ, {"ALPHA_VANTAGE_API_KEY": "test-key"})
    @patch("market_data._get_json")
    def test_alpha_vantage_normalizes_commodity_list_response(self, get_json):
        get_json.return_value = {
            "data": [
                {"date": "2025-01-02", "value": "72.5"},
                {"date": "2025-01-01", "value": "71.0"},
            ]
        }

        result = fetch_market_data("alpha_vantage", "WTI", "commodity")

        self.assertEqual(result["quote"]["price"], 72.5)
        self.assertEqual(len(result["points"]), 2)

    def test_missing_required_credentials_are_explicit(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(MissingCredentialError):
                fetch_market_data("fred", "DGS10", "bond_rates")
            with self.assertRaises(MissingCredentialError):
                fetch_market_data("coingecko", "bitcoin", "crypto")

    def test_provider_catalog_reports_key_setup_without_exposing_secrets(self):
        with patch.dict(os.environ, {"FRED_API_KEY": "do-not-return"}, clear=True):
            providers = list_providers()["providers"]
        fred = next(provider for provider in providers if provider["id"] == "fred")

        self.assertTrue(fred["configured"])
        self.assertEqual(fred["credential_env"], "FRED_API_KEY")
        self.assertNotIn("do-not-return", str(providers))

    @patch.dict(os.environ, {"COINGECKO_API_KEY": "demo-key"})
    @patch("market_data._get_json")
    def test_coingecko_uses_coin_id_and_normalizes_quote(self, get_json):
        get_json.return_value = {
            "bitcoin": {
                "usd": 96000,
                "usd_24h_change": 1.25,
                "last_updated_at": 1735776000,
            }
        }

        result = fetch_market_data("coingecko", "bitcoin", "crypto")

        self.assertEqual(result["quote"]["price"], 96000.0)
        self.assertEqual(result["quote"]["change_pct"], 1.25)
        self.assertEqual(get_json.call_args.args[2]["x-cg-demo-api-key"], "demo-key")

    @patch.dict(os.environ, {"FRED_API_KEY": "test-key"})
    @patch("market_data._get_json")
    def test_fred_skips_missing_observations(self, get_json):
        get_json.return_value = {
            "observations": [
                {"date": "2025-01-01", "value": "."},
                {"date": "2025-01-02", "value": "4.25"},
            ]
        }

        result = fetch_market_data("fred", "DGS10", "bond_rates")

        self.assertEqual(result["quote"]["price"], 4.25)
        self.assertEqual(result["quote"]["currency"], "series units")

    @patch("market_data._get_json")
    def test_new_york_fed_normalizes_published_rate(self, get_json):
        get_json.return_value = {
            "refRates": [
                {"effectiveDate": "2025-01-01", "percentRate": 4.25},
                {"effectiveDate": "2025-01-02", "percentRate": 4.33},
            ]
        }

        result = fetch_market_data("new_york_fed", "SOFR", "bond_rates")

        self.assertEqual(result["quote"]["price"], 4.33)
        self.assertEqual(result["quote"]["currency"], "%")
        self.assertIsNone(result["quote"]["change_pct"])

    @patch("market_data._get_json")
    def test_treasury_fiscaldata_normalizes_interest_rate(self, get_json):
        get_json.return_value = {
            "data": [
                {
                    "record_date": "2025-01-02",
                    "security_desc": "Marketable securities",
                    "avg_interest_rate_amt": "3.5",
                }
            ]
        }

        result = fetch_market_data("treasury_fiscaldata", "Marketable securities", "bond_rates")

        self.assertEqual(result["quote"]["price"], 3.5)
        self.assertEqual(result["quote"]["currency"], "%")
        self.assertEqual(
            get_json.call_args.args[1]["filter"],
            "security_desc:eq:Marketable securities",
        )

    def test_unsupported_combinations_are_rejected_before_request(self):
        with self.assertRaises(MarketDataError):
            fetch_market_data("coingecko", "bitcoin", "equity")
        with self.assertRaises(MarketDataError):
            fetch_market_data("new_york_fed", "DGS10", "bond_rates")

    @patch("market_data.fetch_market_data")
    def test_search_queries_every_compatible_provider(self, fetch):
        fetch.side_effect = lambda provider, symbol, asset_class, currency: {
            "provider": provider,
            "symbol": symbol,
        }

        result = search_market_data("AAPL", "equity")

        requested = {call.args[0] for call in fetch.call_args_list}
        self.assertEqual(requested, {"yahoo", "alpha_vantage"})
        self.assertEqual(len(result["results"]), 2)
        self.assertEqual(
            {source["status"] for source in result["sources"]},
            {"success"},
        )

    @patch("market_data.fetch_market_data")
    def test_search_keeps_successes_with_missing_credentials_and_provider_errors(self, fetch):
        def fetch_provider(provider, symbol, asset_class, currency):
            if provider == "yahoo":
                return {"provider": "Yahoo Finance", "symbol": symbol}
            if provider == "alpha_vantage":
                raise MarketDataError("Provider rate limit reached")
            raise MissingCredentialError("Set COINGECKO_API_KEY to use this provider.")

        fetch.side_effect = fetch_provider
        result = search_market_data("bitcoin", "crypto")

        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["provider"], "Yahoo Finance")
        sources = {source["id"]: source for source in result["sources"]}
        self.assertEqual(sources["yahoo"]["status"], "success")
        self.assertEqual(sources["alpha_vantage"]["status"], "unavailable")
        self.assertEqual(sources["coingecko"]["status"], "missing_credentials")
        self.assertIn("COINGECKO_API_KEY", sources["coingecko"]["detail"])

    @patch("market_data.search_market_data")
    def test_search_route_returns_aggregated_results(self, search):
        expected = {"results": [{"provider": "Yahoo Finance"}], "sources": []}
        search.return_value = expected

        self.assertEqual(market_data_search("AAPL", "equity", "USD"), expected)
        search.assert_called_once_with("AAPL", "equity", "USD")

    def test_search_route_rejects_an_empty_identifier(self):
        with self.assertRaises(HTTPException) as response:
            market_data_search(" ", "equity", "USD")

        self.assertEqual(response.exception.status_code, 400)

    def test_api_route_exposes_actionable_status_codes(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(HTTPException) as missing_key:
                market_data_quote("fred", "DGS10", "bond_rates", "USD")
        self.assertEqual(missing_key.exception.status_code, 503)

        with self.assertRaises(HTTPException) as unsupported:
            market_data_quote("coingecko", "bitcoin", "equity", "USD")
        self.assertEqual(unsupported.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
