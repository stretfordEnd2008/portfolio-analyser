import json
import logging
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any, Dict, List
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fastapi import APIRouter, HTTPException, Query


router = APIRouter(prefix="/api/market-data", tags=["market-data"])
logger = logging.getLogger(__name__)
HTTP_TIMEOUT_SECONDS = 12
ALPHA_VANTAGE_URL = "https://www.alphavantage.co/query"
COINGECKO_URL = "https://api.coingecko.com/api/v3"
FRED_URL = "https://api.stlouisfed.org/fred/series/observations"
NYFED_URL = "https://markets.newyorkfed.org/api/rates"
FISCALDATA_URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"

PROVIDERS = [
    {
        "id": "yahoo",
        "name": "Yahoo Finance (yfinance)",
        "asset_classes": ["equity", "etf", "index", "fx", "crypto", "commodity"],
        "auth_required": False,
        "description": "Broad ticker coverage through Yahoo Finance; unofficial and availability/delay varies.",
        "url": "https://github.com/ranaroussi/yfinance",
    },
    {
        "id": "alpha_vantage",
        "name": "Alpha Vantage",
        "asset_classes": ["equity", "fx", "crypto", "commodity"],
        "auth_required": True,
        "description": "Daily stock, FX, digital-currency, and selected commodity data; a free API key is required.",
        "url": "https://www.alphavantage.co/documentation/",
    },
    {
        "id": "coingecko",
        "name": "CoinGecko",
        "asset_classes": ["crypto"],
        "auth_required": True,
        "description": "Crypto spot reference prices by CoinGecko coin ID; a free Demo API key is required.",
        "url": "https://docs.coingecko.com/reference/simple-price",
    },
    {
        "id": "fred",
        "name": "FRED",
        "asset_classes": ["fx", "bond_rates", "macro"],
        "auth_required": True,
        "description": "Published U.S. yields, macroeconomic observations, and selected exchange-rate series.",
        "url": "https://fred.stlouisfed.org/docs/api/fred/series_observations.html",
    },
    {
        "id": "new_york_fed",
        "name": "New York Fed Markets Data",
        "asset_classes": ["bond_rates"],
        "auth_required": False,
        "description": "Official overnight reference rates including SOFR and EFFR; published observations, not live quotes.",
        "url": "https://markets.newyorkfed.org/",
    },
    {
        "id": "treasury_fiscaldata",
        "name": "U.S. Treasury FiscalData",
        "asset_classes": ["fx", "bond_rates"],
        "auth_required": False,
        "description": "Official published U.S. Treasury average interest rates and exchange-rate series.",
        "url": "https://fiscaldata.treasury.gov/api-documentation/",
    },
]

API_KEY_ENV = {
    "alpha_vantage": "ALPHA_VANTAGE_API_KEY",
    "coingecko": "COINGECKO_API_KEY",
    "fred": "FRED_API_KEY",
}

NYFED_SERIES = {
    "SOFR": ("secured", "sofr"),
    "TGCR": ("secured", "tgcr"),
    "BGCR": ("secured", "bgcr"),
    "EFFR": ("unsecured", "effr"),
    "OBFR": ("unsecured", "obfr"),
}

COMMODITY_FUNCTIONS = {
    "WTI": "WTI",
    "OIL": "WTI",
    "BRENT": "BRENT",
    "NATURAL_GAS": "NATURAL_GAS",
    "COPPER": "COPPER",
    "ALUMINUM": "ALUMINUM",
    "WHEAT": "WHEAT",
    "CORN": "CORN",
    "COTTON": "COTTON",
    "SUGAR": "SUGAR",
    "COFFEE": "COFFEE",
    "ALL_COMMODITIES": "ALL_COMMODITIES",
}


class MarketDataError(Exception):
    pass


class MissingCredentialError(MarketDataError):
    pass


class MarketDataRequestError(MarketDataError):
    pass


def _get_json(url: str, params: Dict[str, Any] = None, headers: Dict[str, str] = None) -> Dict[str, Any]:
    if params:
        url = "{}?{}".format(url, urlencode(params))
    request = Request(url, headers=headers or {"User-Agent": "PortfolioAnalyser/1.0"})
    try:
        with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            payload = response.read()
    except HTTPError as exc:
        raise MarketDataError("Provider returned HTTP {}".format(exc.code)) from None
    except (URLError, TimeoutError, OSError):
        raise MarketDataError("Provider could not be reached") from None

    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MarketDataError("Provider returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise MarketDataError("Provider returned an unexpected response")
    for error_key in ("Error Message", "error", "error_message"):
        if data.get(error_key):
            raise MarketDataError(str(data[error_key]))
    if data.get("Note") or data.get("Information"):
        raise MarketDataError(str(data.get("Note") or data.get("Information")))
    return data


def _numeric(value: Any) -> float:
    if value in (None, "", ".", "N/A", "n/a"):
        raise ValueError("Not a numeric observation")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Not a finite observation")
    return number


def _normalize_points(rows: List[Any], currency: str, symbol: str, provider: str,
                      asset_class: str, note: str) -> Dict[str, Any]:
    points = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        observation_date = row.get("date")
        if not observation_date:
            continue
        try:
            value = _numeric(row["value"])
        except (KeyError, TypeError, ValueError):
            continue
        points.append({"date": str(observation_date), "close": round(value, 6)})
    points.sort(key=lambda point: point["date"])
    if not points:
        raise MarketDataError("No observations were returned for this symbol")

    latest = points[-1]
    previous = points[-2] if len(points) > 1 else None
    change_pct = None
    if previous and previous["close"] != 0 and asset_class not in ("bond_rates", "macro"):
        change_pct = round((latest["close"] - previous["close"]) / previous["close"] * 100, 4)
    return {
        "provider": provider,
        "symbol": symbol,
        "asset_class": asset_class,
        "currency": currency,
        "quote": {
            "price": latest["close"],
            "currency": currency,
            "as_of": latest["date"],
            "change_pct": change_pct,
        },
        "points": points,
        "note": note,
    }


def _provider_config(provider: str) -> Dict[str, Any]:
    env_name = API_KEY_ENV.get(provider)
    key = os.getenv(env_name) if env_name else None
    if env_name and not key:
        raise MissingCredentialError(
            "Set {} to use this provider.".format(env_name)
        )
    return {"key": key}


def _yahoo(symbol: str, asset_class: str) -> Dict[str, Any]:
    try:
        import yfinance as yf

        ticker = yf.Ticker(symbol)
        history = ticker.history(period="1mo", interval="1d")
    except Exception as exc:
        raise MarketDataError("Yahoo Finance request failed") from exc
    if history.empty or "Close" not in history:
        raise MarketDataError("Yahoo Finance returned no history for this symbol")
    rows = [
        {"date": index.strftime("%Y-%m-%d"), "value": value}
        for index, value in history["Close"].dropna().items()
    ]
    return _normalize_points(
        rows, "", symbol, "Yahoo Finance (yfinance)", asset_class,
        "Unofficial Yahoo Finance data; symbol coverage, freshness, and delays vary.",
    )


def _alpha_vantage(symbol: str, asset_class: str) -> Dict[str, Any]:
    key = _provider_config("alpha_vantage")["key"]
    params = {"apikey": key}
    currency = "USD"
    if asset_class == "equity":
        currency = ""
        params.update({"function": "TIME_SERIES_DAILY", "symbol": symbol, "outputsize": "compact"})
        response = _get_json(ALPHA_VANTAGE_URL, params)
        series_key = "Time Series (Daily)"
        note = "Daily stock observations; free-tier quotas apply and some endpoints/markets require paid access."
    elif asset_class == "fx":
        pair = symbol.replace("/", "").replace("-", "").upper()
        if len(pair) != 6:
            raise MarketDataRequestError("Enter an FX pair as six letters, for example EURUSD.")
        params.update({
            "function": "FX_DAILY",
            "from_symbol": pair[:3],
            "to_symbol": pair[3:],
            "outputsize": "compact",
        })
        response = _get_json(ALPHA_VANTAGE_URL, params)
        series_key = "Time Series FX (Daily)"
        currency = pair[3:]
        note = "Daily FX observations; free-tier quotas apply."
    elif asset_class == "crypto":
        params.update({
            "function": "DIGITAL_CURRENCY_DAILY",
            "symbol": symbol.upper(),
            "market": "USD",
        })
        response = _get_json(ALPHA_VANTAGE_URL, params)
        series_key = "Time Series (Digital Currency Daily)"
        note = "Daily digital-currency observations; free-tier quotas apply."
    elif asset_class == "commodity":
        function = COMMODITY_FUNCTIONS.get(symbol.upper())
        if not function:
            raise MarketDataRequestError(
                "Choose WTI, BRENT, NATURAL_GAS, COPPER, ALUMINUM, WHEAT, CORN, "
                "COTTON, SUGAR, COFFEE, or ALL_COMMODITIES."
            )
        params.update({"function": function, "interval": "daily"})
        response = _get_json(ALPHA_VANTAGE_URL, params)
        series_key = "{} Data".format(function)
        note = "Daily commodity reference series; free-tier quotas apply."
    else:
        raise MarketDataError("Alpha Vantage does not support this asset class.")

    series = response.get(series_key)
    if asset_class == "commodity" and series is None:
        series = response.get("data")
    if isinstance(series, list):
        rows = [
            {"date": item.get("date"), "value": item.get("value")}
            for item in series if isinstance(item, dict)
        ]
        return _normalize_points(rows, currency, symbol, "Alpha Vantage", asset_class, note)
    if not isinstance(series, dict):
        raise MarketDataError("Alpha Vantage did not return the requested daily series.")

    rows = []
    for day, values in series.items():
        if isinstance(values, dict):
            close_value = (
                values.get("4. close")
                or values.get("4a. close (USD)")
                or values.get("value")
            )
            rows.append({"date": day, "value": close_value})
    return _normalize_points(rows, currency, symbol, "Alpha Vantage", asset_class, note)


def _coingecko(symbol: str, currency: str) -> Dict[str, Any]:
    headers = {"x-cg-demo-api-key": _provider_config("coingecko")["key"]}
    response = _get_json(
        COINGECKO_URL + "/simple/price",
        {
            "ids": symbol.strip().lower(),
            "vs_currencies": currency.lower(),
            "include_24hr_change": "true",
            "include_last_updated_at": "true",
        },
        headers,
    )
    coin = response.get(symbol.strip().lower())
    if not isinstance(coin, dict) or currency.lower() not in coin:
        raise MarketDataError("CoinGecko returned no match; use a CoinGecko coin ID such as bitcoin.")
    price = _numeric(coin[currency.lower()])
    as_of = coin.get("last_updated_at")
    return {
        "provider": "CoinGecko",
        "symbol": symbol,
        "asset_class": "crypto",
        "currency": currency.upper(),
        "quote": {
            "price": round(price, 8),
            "currency": currency.upper(),
            "as_of": as_of,
            "change_pct": (
                round(float(coin[currency.lower() + "_24h_change"]), 4)
                if coin.get(currency.lower() + "_24h_change") is not None else None
            ),
        },
        "points": [],
        "note": "Spot reference price; free Demo API rate limits apply. No historical series is returned here.",
    }


def _fred(symbol: str, asset_class: str) -> Dict[str, Any]:
    key = _provider_config("fred")["key"]
    response = _get_json(FRED_URL, {
        "series_id": symbol.upper(),
        "api_key": key,
        "file_type": "json",
        "sort_order": "asc",
        "limit": 1000,
    })
    observations = response.get("observations")
    if not isinstance(observations, list):
        raise MarketDataError("FRED returned no observation list for this series.")
    rows = [
        {"date": item.get("date"), "value": item.get("value")}
        for item in observations if isinstance(item, dict)
    ]
    return _normalize_points(
        rows, "series units", symbol.upper(), "FRED", asset_class,
        "Published data; series units, observation frequency, and release delay vary by series.",
    )


def _new_york_fed(symbol: str) -> Dict[str, Any]:
    code = symbol.upper()
    if code not in NYFED_SERIES:
        raise MarketDataRequestError("Choose one of SOFR, EFFR, OBFR, TGCR, or BGCR.")
    rate_type, endpoint = NYFED_SERIES[code]
    today = date.today()
    response = _get_json(
        "{}/{}/{}/search.json".format(NYFED_URL, rate_type, endpoint),
        {
            "startDate": (today - timedelta(days=45)).isoformat(),
            "endDate": today.isoformat(),
        },
    )
    rates = response.get("refRates") or response.get("rates")
    if not isinstance(rates, list):
        raise MarketDataError("New York Fed returned an unexpected rate response.")
    rows = [
        {
            "date": item.get("effectiveDate") or item.get("date"),
            "value": item.get("percentRate") or item.get("rate"),
        }
        for item in rates if isinstance(item, dict)
    ]
    return _normalize_points(
        rows, "%", code, "New York Fed Markets Data", "bond_rates",
        "Official published overnight reference rate; not an intraday market quote.",
    )


def _treasury_fiscaldata(symbol: str, asset_class: str) -> Dict[str, Any]:
    needle = symbol.strip()
    if needle.lower() == "all":
        raise MarketDataRequestError(
            "Enter a country/currency name for FX or a security description for rates; "
            "for example Canada-Dollar or Marketable securities."
        )
    if not all(character.isalnum() or character in " -." for character in needle):
        raise MarketDataRequestError("Use letters, numbers, spaces, periods, or hyphens in the Treasury filter.")
    if asset_class == "fx":
        endpoint = FISCALDATA_URL + "/v1/accounting/od/rates_of_exchange"
        fields = "record_date,country_currency_desc,exchange_rate"
        filter_field = "country_currency_desc"
        value_field = "exchange_rate"
        note = "Official U.S. Treasury exchange-rate observations; published periodically, not live FX."
    else:
        endpoint = FISCALDATA_URL + "/v2/accounting/od/avg_interest_rates"
        fields = "record_date,security_desc,avg_interest_rate_amt"
        filter_field = "security_desc"
        value_field = "avg_interest_rate_amt"
        note = "Official U.S. Treasury average interest rates; not secondary-market bond prices."

    response = _get_json(endpoint, {
        "fields": fields,
        "sort": "-record_date",
        "page[size]": 100,
        "filter": "{}:eq:{}".format(filter_field, needle),
    })
    data = response.get("data")
    if not isinstance(data, list):
        raise MarketDataError("U.S. Treasury FiscalData returned no observations.")
    needle = needle.lower()
    matching = [
        item for item in data
        if isinstance(item, dict) and needle == str(item.get(filter_field, "")).lower()
    ]
    rows = [
        {"date": item.get("record_date"), "value": item.get(value_field)}
        for item in matching
    ]
    return _normalize_points(
        rows, "%" if asset_class == "bond_rates" else "local currency per USD",
        symbol, "U.S. Treasury FiscalData", asset_class, note,
    )


def fetch_market_data(provider: str, symbol: str, asset_class: str,
                      currency: str = "USD") -> Dict[str, Any]:
    provider = provider.strip().lower()
    asset_class = asset_class.strip().lower()
    symbol = symbol.strip()
    if not symbol:
        raise MarketDataRequestError("Enter a symbol or series ID.")
    provider_info = next((item for item in PROVIDERS if item["id"] == provider), None)
    if provider_info is None:
        raise MarketDataRequestError("Unknown market-data provider.")
    if asset_class not in provider_info["asset_classes"]:
        raise MarketDataRequestError("{} does not support {} data.".format(provider_info["name"], asset_class))

    if provider == "yahoo":
        return _yahoo(symbol, asset_class)
    if provider == "alpha_vantage":
        return _alpha_vantage(symbol, asset_class)
    if provider == "coingecko":
        if asset_class != "crypto":
            raise MarketDataRequestError("CoinGecko supports crypto prices only.")
        return _coingecko(symbol, currency)
    if provider == "fred":
        return _fred(symbol, asset_class)
    if provider == "new_york_fed":
        return _new_york_fed(symbol)
    return _treasury_fiscaldata(symbol, asset_class)


def search_market_data(symbol: str, asset_class: str,
                       currency: str = "USD") -> Dict[str, Any]:
    symbol = symbol.strip()
    asset_class = asset_class.strip().lower()
    currency = currency.strip().upper() or "USD"
    if not symbol:
        raise MarketDataRequestError("Enter a symbol or series ID.")

    compatible = [
        provider for provider in PROVIDERS
        if asset_class in provider["asset_classes"]
    ]
    if not compatible:
        raise MarketDataRequestError("No providers support this market type.")

    results = []
    sources = []
    with ThreadPoolExecutor(max_workers=len(compatible)) as executor:
        requests = [
            (
                provider,
                executor.submit(
                    fetch_market_data,
                    provider["id"],
                    symbol,
                    asset_class,
                    currency,
                ),
            )
            for provider in compatible
        ]
        for provider, request in requests:
            try:
                results.append(request.result())
                sources.append({
                    "id": provider["id"],
                    "name": provider["name"],
                    "status": "success",
                    "detail": None,
                })
            except MissingCredentialError as exc:
                sources.append({
                    "id": provider["id"],
                    "name": provider["name"],
                    "status": "missing_credentials",
                    "detail": str(exc),
                })
            except MarketDataRequestError as exc:
                sources.append({
                    "id": provider["id"],
                    "name": provider["name"],
                    "status": "unsupported_identifier",
                    "detail": str(exc),
                })
            except MarketDataError as exc:
                sources.append({
                    "id": provider["id"],
                    "name": provider["name"],
                    "status": "unavailable",
                    "detail": str(exc),
                })
            except Exception:
                logger.exception("Unexpected market-data provider failure: %s", provider["id"])
                sources.append({
                    "id": provider["id"],
                    "name": provider["name"],
                    "status": "error",
                    "detail": "Provider request failed unexpectedly.",
                })

    return {
        "symbol": symbol,
        "asset_class": asset_class,
        "currency": currency,
        "results": results,
        "sources": sources,
    }


@router.get("/providers")
def list_providers():
    result = []
    for provider in PROVIDERS:
        item = dict(provider)
        env_name = API_KEY_ENV.get(provider["id"])
        item["credential_env"] = env_name
        item["configured"] = bool(os.getenv(env_name)) if env_name else True
        result.append(item)
    return {"providers": result}


@router.get("/search")
def market_data_search(
    symbol: str = Query(...),
    asset_class: str = Query("equity"),
    currency: str = Query("USD"),
):
    try:
        return search_market_data(symbol, asset_class, currency)
    except MarketDataRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/quote")
def market_data_quote(
    provider: str = Query(...),
    symbol: str = Query(...),
    asset_class: str = Query("equity"),
    currency: str = Query("USD"),
):
    try:
        return fetch_market_data(provider, symbol, asset_class, currency)
    except MissingCredentialError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except MarketDataRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
