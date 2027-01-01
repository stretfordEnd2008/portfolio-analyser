import os
import sys
import unittest
from datetime import datetime
from types import ModuleType
from unittest.mock import patch

from fastapi import HTTPException

from market_data import (
    MarketDataError,
    MarketDataRequestError,
    MissingCredentialError,
    _normalize_points,
    _search_alpha_vantage,
    _search_coingecko,
    _search_fred,
    fetch_market_data,
    list_providers,
    market_data_detail,
    market_data_quote,
    market_data_search,
    market_data_suggestions,
    search_instruments,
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
        self.assertEqual(result["quote"]["change_abs"], 2.0)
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

    def test_yahoo_detail_uses_selected_timeframe_and_available_quote_fields(self):
        class FakeSeries:
            def __init__(self, values):
                self.values = values

            def dropna(self):
                return self

            def items(self):
                return list(self.values.items())

            def get(self, key):
                return self.values.get(key)

        class FakeHistory:
            def __init__(self):
                self.fields = {
                    "Close": FakeSeries({
                        datetime(2025, 1, 1): 100.0,
                        datetime(2025, 1, 2): 102.0,
                    }),
                    "High": FakeSeries({
                        datetime(2025, 1, 1): 101.0,
                        datetime(2025, 1, 2): 104.0,
                    }),
                    "Low": FakeSeries({
                        datetime(2025, 1, 1): 99.0,
                        datetime(2025, 1, 2): 100.0,
                    }),
                    "Volume": FakeSeries({
                        datetime(2025, 1, 1): 1200,
                        datetime(2025, 1, 2): 1500,
                    }),
                }
                self.empty = False

            def __contains__(self, key):
                return key in self.fields

            def __getitem__(self, key):
                return self.fields[key]

        class FakeTicker:
            def __init__(self):
                self.history_args = None
                self.fast_info = {
                    "currency": "USD",
                    "last_price": 103.0,
                    "previous_close": 100.0,
                    "day_high": 104.0,
                    "day_low": 100.0,
                    "year_high": 140.0,
                    "year_low": 80.0,
                    "market_cap": 900000,
                    "last_volume": 1500,
                }

            def history(self, **kwargs):
                self.history_args = kwargs
                return FakeHistory()

        ticker = FakeTicker()
        fake_yfinance = ModuleType("yfinance")
        fake_yfinance.Ticker = lambda symbol: ticker
        with patch.dict(sys.modules, {"yfinance": fake_yfinance}):
            result = fetch_market_data("yahoo", "AAPL", "equity", timeframe="1D")

        self.assertEqual(ticker.history_args, {"period": "1d", "interval": "5m"})
        self.assertEqual(result["quote"]["price"], 103.0)
        self.assertEqual(result["quote"]["change_abs"], 3.0)
        self.assertEqual(result["quote"]["change_pct"], 3.0)
        self.assertEqual(result["quote"]["day_high"], 104.0)
        self.assertEqual(result["quote"]["day_low"], 100.0)
        self.assertEqual(result["quote"]["week_52_low"], 80.0)
        self.assertEqual(result["quote"]["week_52_high"], 140.0)
        self.assertEqual(result["quote"]["market_cap"], 900000.0)
        self.assertEqual(result["quote"]["volume"], 1500.0)
        self.assertEqual(len(result["points"]), 1)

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

    @patch.dict(os.environ, {"COINGECKO_API_KEY": "demo-key"})
    @patch("market_data._get_json")
    def test_coingecko_detail_requests_timeframe_history_and_only_reports_available_fields(self, get_json):
        get_json.side_effect = [
            {
                "bitcoin": {
                    "usd": 100,
                    "usd_24h_change": 5,
                    "usd_24h_vol": 4000,
                    "usd_market_cap": 2000000,
                    "last_updated_at": 1735776000,
                }
            },
            {"prices": [[1735689600000, 95], [1735776000000, 100]]},
        ]

        result = fetch_market_data("coingecko", "bitcoin", "crypto", timeframe="1W")

        self.assertTrue(get_json.call_args_list[1].args[0].endswith("/coins/bitcoin/market_chart"))
        self.assertEqual(get_json.call_args_list[1].args[1]["days"], "7")
        self.assertEqual(result["quote"]["change_abs"], 4.76190476)
        self.assertEqual(result["quote"]["market_cap"], 2000000.0)
        self.assertEqual(result["quote"]["volume"], 4000.0)
        self.assertNotIn("day_high", result["quote"])
        self.assertNotIn("week_52_high", result["quote"])
        self.assertEqual(len(result["points"]), 2)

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

    @patch("market_data._search_treasury_fiscaldata", return_value=[])
    @patch("market_data._search_new_york_fed", return_value=[])
    @patch("market_data._search_fred", side_effect=MarketDataError("FRED is unavailable"))
    @patch("market_data._search_coingecko", side_effect=MissingCredentialError("Set COINGECKO_API_KEY"))
    @patch("market_data._search_alpha_vantage", side_effect=MissingCredentialError("Set ALPHA_VANTAGE_API_KEY"))
    @patch("market_data._search_yahoo")
    def test_typeahead_keeps_name_matches_and_reports_partial_provider_states(
        self, yahoo, alpha_vantage, coingecko, fred, new_york_fed, treasury
    ):
        yahoo.return_value = [{
            "id": "yahoo:AAPL",
            "provider_id": "yahoo",
            "source": "Yahoo Finance (yfinance)",
            "symbol": "AAPL",
            "name": "Apple Inc.",
            "asset_class": "equity",
            "instrument_type": "Stock",
        }]

        result = search_instruments("Apple-name-search")

        self.assertEqual(result["suggestions"][0]["name"], "Apple Inc.")
        self.assertEqual(result["suggestions"][0]["symbol"], "AAPL")
        self.assertEqual(result["suggestions"][0]["source"], "Yahoo Finance (yfinance)")
        sources = {source["id"]: source for source in result["sources"]}
        self.assertEqual(sources["yahoo"]["status"], "matched")
        self.assertEqual(sources["alpha_vantage"]["status"], "missing_credentials")
        self.assertEqual(sources["coingecko"]["status"], "missing_credentials")
        self.assertEqual(sources["fred"]["status"], "error")
        self.assertEqual(sources["new_york_fed"]["status"], "no_matches")
        self.assertEqual(sources["treasury_fiscaldata"]["status"], "no_matches")

    @patch.dict(os.environ, {"ALPHA_VANTAGE_API_KEY": "test-key"})
    @patch("market_data._get_json")
    def test_alpha_vantage_search_accepts_company_names(self, get_json):
        get_json.return_value = {
            "bestMatches": [{
                "1. symbol": "AAPL",
                "2. name": "Apple Inc",
                "3. type": "Equity",
                "4. region": "United States",
                "8. currency": "USD",
            }]
        }

        result = _search_alpha_vantage("Apple")

        self.assertEqual(result[0]["name"], "Apple Inc")
        self.assertEqual(result[0]["symbol"], "AAPL")
        self.assertEqual(get_json.call_args.args[1]["function"], "SYMBOL_SEARCH")
        self.assertEqual(get_json.call_args.args[1]["keywords"], "Apple")

    @patch.dict(os.environ, {"COINGECKO_API_KEY": "demo-key"})
    @patch("market_data._get_json")
    def test_coingecko_search_accepts_coin_names(self, get_json):
        get_json.return_value = {"coins": [{"id": "bitcoin", "name": "Bitcoin", "symbol": "btc"}]}

        result = _search_coingecko("Bitcoin")

        self.assertEqual(result[0]["name"], "Bitcoin")
        self.assertEqual(result[0]["symbol"], "bitcoin")
        self.assertEqual(get_json.call_args.args[0].endswith("/search"), True)
        self.assertEqual(get_json.call_args.args[1]["query"], "Bitcoin")

    @patch.dict(os.environ, {"FRED_API_KEY": "test-key"})
    @patch("market_data._get_json")
    def test_fred_search_returns_titled_series(self, get_json):
        get_json.return_value = {"seriess": [{"id": "DGS10", "title": "Market Yield on U.S. Treasury Securities"}]}

        result = _search_fred("treasury yield")

        self.assertEqual(result[0]["symbol"], "DGS10")
        self.assertEqual(result[0]["instrument_type"], "Economic series")
        self.assertEqual(get_json.call_args.args[0].endswith("/fred/series/search"), True)
        self.assertEqual(get_json.call_args.args[1]["search_text"], "treasury yield")

    @patch("market_data.search_instruments")
    def test_suggestions_route_returns_typeahead_results(self, search):
        expected = {"suggestions": [], "sources": []}
        search.return_value = expected

        self.assertEqual(market_data_suggestions("Apple"), expected)
        search.assert_called_once_with("Apple")

    @patch("market_data.fetch_market_data")
    def test_detail_route_passes_selected_source_and_timeframe(self, fetch):
        expected = {"provider": "Yahoo Finance", "quote": {"price": 100}, "points": []}
        fetch.return_value = expected

        result = market_data_detail("yahoo", "AAPL", "equity", "USD", "1Y")

        self.assertEqual(result, expected)
        fetch.assert_called_once_with("yahoo", "AAPL", "equity", "USD", "1Y")

    def test_detail_route_rejects_unknown_timeframe(self):
        with self.assertRaises(HTTPException) as response:
            market_data_detail("yahoo", "AAPL", "equity", "USD", "2Y")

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
