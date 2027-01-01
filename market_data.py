import copy
import json
import logging
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from threading import Lock
import time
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
FRED_SEARCH_URL = "https://api.stlouisfed.org/fred/series/search"
NYFED_URL = "https://markets.newyorkfed.org/api/rates"
FISCALDATA_URL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"
TIMEFRAME_DAYS = {"1D": 1, "1W": 7, "1M": 31, "1Y": 366, "MAX": None}
YAHOO_PERIODS = {
    "1D": ("1d", "5m"),
    "1W": ("5d", "15m"),
    "1M": ("1mo", "1d"),
    "1Y": ("1y", "1d"),
    "MAX": ("max", "1wk"),
}
SUGGESTION_CACHE_TTL_SECONDS = 30
_suggestion_cache = {}
_suggestion_cache_lock = Lock()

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


def _optional_numeric(value: Any) -> Any:
    try:
        return round(_numeric(value), 6)
    except (TypeError, ValueError):
        return None


def _normalize_timeframe(timeframe: str) -> str:
    timeframe = timeframe.strip().upper()
    if timeframe not in TIMEFRAME_DAYS:
        raise MarketDataRequestError("Choose a timeframe: 1D, 1W, 1M, 1Y, or MAX.")
    return timeframe


def _timeframe_start(timeframe: str) -> Any:
    days = TIMEFRAME_DAYS[timeframe]
    return date.today() - timedelta(days=days) if days is not None else None


def _clip_points(points: List[Dict[str, Any]], timeframe: str) -> List[Dict[str, Any]]:
    if not points or timeframe == "MAX":
        return points
    latest_day = str(points[-1]["date"])[:10]
    if timeframe == "1D":
        return [point for point in points if str(point["date"])[:10] == latest_day]
    try:
        cutoff = date.fromisoformat(latest_day) - timedelta(days=TIMEFRAME_DAYS[timeframe])
    except ValueError:
        return points
    return [
        point for point in points
        if str(point["date"])[:10] >= cutoff.isoformat()
    ]


def _normalize_points(rows: List[Any], currency: str, symbol: str, provider: str,
                      asset_class: str, note: str,
                      quote_fields: Dict[str, Any] = None) -> Dict[str, Any]:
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
        point = {"date": str(observation_date), "close": round(value, 6)}
        for field in ("high", "low", "volume"):
            field_value = _optional_numeric(row.get(field))
            if field_value is not None:
                point[field] = field_value
        points.append(point)
    points.sort(key=lambda point: point["date"])
    if not points:
        raise MarketDataError("No observations were returned for this symbol")

    latest = points[-1]
    previous = points[-2] if len(points) > 1 else None
    change_abs = round(latest["close"] - previous["close"], 6) if previous else None
    change_pct = None
    if previous and previous["close"] != 0 and asset_class not in ("bond_rates", "macro"):
        change_pct = round((latest["close"] - previous["close"]) / previous["close"] * 100, 4)
    quote = {
        "price": latest["close"],
        "currency": currency,
        "as_of": latest["date"],
        "change_abs": change_abs,
        "change_pct": change_pct,
    }
    for field in ("day_high", "day_low", "week_52_high", "week_52_low", "market_cap", "volume"):
        field_value = (quote_fields or {}).get(field)
        if field_value is None and field in ("day_high", "day_low", "volume"):
            point_field = {"day_high": "high", "day_low": "low", "volume": "volume"}[field]
            field_value = latest.get(point_field)
        normalized_value = _optional_numeric(field_value)
        if normalized_value is not None:
            quote[field] = normalized_value
    if quote_fields:
        price = _optional_numeric(quote_fields.get("price"))
        if price is not None:
            quote["price"] = price
        previous_close = _optional_numeric(quote_fields.get("previous_close"))
        if price is not None and previous_close is not None:
            quote["change_abs"] = round(price - previous_close, 6)
            if previous_close != 0 and asset_class not in ("bond_rates", "macro"):
                quote["change_pct"] = round((price - previous_close) / previous_close * 100, 4)
    return {
        "provider": provider,
        "symbol": symbol,
        "asset_class": asset_class,
        "currency": currency,
        "quote": quote,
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


def _fast_info_value(fast_info: Any, key: str) -> Any:
    if fast_info is None:
        return None
    try:
        return fast_info.get(key)
    except AttributeError:
        try:
            return fast_info[key]
        except (KeyError, TypeError, AttributeError):
            return None
    except Exception:
        logger.debug("Yahoo Finance fast-info field unavailable: %s", key, exc_info=True)
        return None


def _yahoo(symbol: str, asset_class: str, timeframe: str) -> Dict[str, Any]:
    period, interval = YAHOO_PERIODS[timeframe]
    try:
        import yfinance as yf

        ticker = yf.Ticker(symbol)
        history = ticker.history(period=period, interval=interval)
    except Exception as exc:
        raise MarketDataError("Yahoo Finance request failed") from exc
    if history.empty and timeframe == "1D":
        try:
            history = ticker.history(period="5d", interval="5m")
        except Exception as exc:
            raise MarketDataError("Yahoo Finance request failed") from exc
    if history.empty or "Close" not in history:
        raise MarketDataError("Yahoo Finance returned no history for this symbol")
    rows = []
    for index, value in history["Close"].dropna().items():
        timestamp_format = "%Y-%m-%d %H:%M" if timeframe in ("1D", "1W") else "%Y-%m-%d"
        row = {"date": index.strftime(timestamp_format), "value": value}
        for history_field, row_field in (("High", "high"), ("Low", "low"), ("Volume", "volume")):
            if history_field in history:
                field_value = history[history_field].get(index)
                if field_value is not None:
                    row[row_field] = field_value
        rows.append(row)

    try:
        fast_info = ticker.fast_info
    except Exception:
        logger.debug("Yahoo Finance fast-info unavailable for %s", symbol, exc_info=True)
        fast_info = None
    quote_fields = {
        "price": _fast_info_value(fast_info, "last_price"),
        "previous_close": _fast_info_value(fast_info, "previous_close"),
        "day_high": _fast_info_value(fast_info, "day_high"),
        "day_low": _fast_info_value(fast_info, "day_low"),
        "week_52_high": _fast_info_value(fast_info, "year_high"),
        "week_52_low": _fast_info_value(fast_info, "year_low"),
        "market_cap": _fast_info_value(fast_info, "market_cap"),
        "volume": _fast_info_value(fast_info, "last_volume"),
    }
    result = _normalize_points(
        rows, "", symbol, "Yahoo Finance (yfinance)", asset_class,
        "Unofficial Yahoo Finance data; symbol coverage, freshness, and delays vary.",
        quote_fields,
    )
    result["quote"]["currency"] = _fast_info_value(fast_info, "currency") or ""
    result["points"] = _clip_points(result["points"], timeframe)
    return result


def _alpha_vantage(symbol: str, asset_class: str, timeframe: str) -> Dict[str, Any]:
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
            {
                "date": item.get("date"),
                "value": item.get("value"),
                "high": item.get("high"),
                "low": item.get("low"),
                "volume": item.get("volume"),
            }
            for item in series if isinstance(item, dict)
        ]
        result = _normalize_points(rows, currency, symbol, "Alpha Vantage", asset_class, note)
        result["points"] = _clip_points(result["points"], timeframe)
        return result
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
            rows.append({
                "date": day,
                "value": close_value,
                "high": values.get("2. high") or values.get("2a. high (USD)"),
                "low": values.get("3. low") or values.get("3a. low (USD)"),
                "volume": values.get("5. volume"),
            })
    result = _normalize_points(rows, currency, symbol, "Alpha Vantage", asset_class, note)
    if timeframe in ("1D", "1W"):
        result["note"] += " Daily observations do not provide intraday history."
    if timeframe in ("1Y", "MAX"):
        result["note"] += " The free compact response may contain only the latest 100 observations."
    result["points"] = _clip_points(result["points"], timeframe)
    return result


def _coingecko(symbol: str, currency: str, timeframe: str) -> Dict[str, Any]:
    headers = {"x-cg-demo-api-key": _provider_config("coingecko")["key"]}
    response = _get_json(
        COINGECKO_URL + "/simple/price",
        {
            "ids": symbol.strip().lower(),
            "vs_currencies": currency.lower(),
            "include_24hr_change": "true",
            "include_24hr_vol": "true",
            "include_market_cap": "true",
            "include_last_updated_at": "true",
        },
        headers,
    )
    coin = response.get(symbol.strip().lower())
    if not isinstance(coin, dict) or currency.lower() not in coin:
        raise MarketDataError("CoinGecko returned no match; use a CoinGecko coin ID such as bitcoin.")
    price = _numeric(coin[currency.lower()])
    change_pct = _optional_numeric(coin.get(currency.lower() + "_24h_change"))
    change_abs = None
    if change_pct is not None and 100 + change_pct != 0:
        change_abs = round(price * change_pct / (100 + change_pct), 8)
    as_of = coin.get("last_updated_at")
    result = {
        "provider": "CoinGecko",
        "symbol": symbol,
        "asset_class": "crypto",
        "currency": currency.upper(),
        "quote": {
            "price": round(price, 8),
            "currency": currency.upper(),
            "as_of": as_of,
            "change_abs": change_abs,
            "change_pct": change_pct,
            "market_cap": _optional_numeric(coin.get(currency.lower() + "_market_cap")),
            "volume": _optional_numeric(coin.get(currency.lower() + "_24h_vol")),
        },
        "points": [],
        "note": "Spot reference price; free Demo API rate limits and historical coverage apply.",
    }
    try:
        history = _get_json(
            COINGECKO_URL + "/coins/{}/market_chart".format(symbol.strip().lower()),
            {
                "vs_currency": currency.lower(),
                "days": {"1D": "1", "1W": "7", "1M": "30", "1Y": "365", "MAX": "max"}[timeframe],
            },
            headers,
        )
        rows = []
        for item in history.get("prices", []):
            if not isinstance(item, list) or len(item) < 2:
                continue
            try:
                observation_date = datetime.fromtimestamp(
                    float(item[0]) / 1000,
                    timezone.utc,
                ).strftime("%Y-%m-%d %H:%M")
            except (TypeError, ValueError, OverflowError, OSError):
                continue
            rows.append({"date": observation_date, "value": item[1]})
        if rows:
            result["points"] = _clip_points(
                _normalize_points(
                    rows, currency.upper(), symbol, "CoinGecko", "crypto", result["note"]
                )["points"],
                timeframe,
            )
        else:
            result["history_error"] = "CoinGecko returned no historical prices for this timeframe."
    except MarketDataError as exc:
        result["history_error"] = str(exc)
    return result


def _fred(symbol: str, asset_class: str, timeframe: str) -> Dict[str, Any]:
    key = _provider_config("fred")["key"]
    params = {
        "series_id": symbol.upper(),
        "api_key": key,
        "file_type": "json",
        "sort_order": "desc",
        "limit": 1000,
    }
    start = _timeframe_start(timeframe) if timeframe not in ("1D", "MAX") else None
    if start:
        params["observation_start"] = start.isoformat()
    response = _get_json(FRED_URL, params)
    observations = response.get("observations")
    if not isinstance(observations, list):
        raise MarketDataError("FRED returned no observation list for this series.")
    rows = [
        {"date": item.get("date"), "value": item.get("value")}
        for item in observations if isinstance(item, dict)
    ]
    result = _normalize_points(
        rows, "series units", symbol.upper(), "FRED", asset_class,
        "Published data; series units, observation frequency, and release delay vary by series. "
        "At most 1,000 observations are returned.",
    )
    result["points"] = _clip_points(result["points"], timeframe)
    return result


def _new_york_fed(symbol: str, timeframe: str) -> Dict[str, Any]:
    code = symbol.upper()
    if code not in NYFED_SERIES:
        raise MarketDataRequestError("Choose one of SOFR, EFFR, OBFR, TGCR, or BGCR.")
    rate_type, endpoint = NYFED_SERIES[code]
    today = date.today()
    start = (
        today - timedelta(days=45)
        if timeframe == "1D"
        else _timeframe_start(timeframe) or date(2000, 1, 1)
    )
    response = _get_json(
        "{}/{}/{}/search.json".format(NYFED_URL, rate_type, endpoint),
        {
            "startDate": start.isoformat(),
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
    result = _normalize_points(
        rows, "%", code, "New York Fed Markets Data", "bond_rates",
        "Official published overnight reference rate; not an intraday market quote.",
    )
    result["points"] = _clip_points(result["points"], timeframe)
    return result


def _treasury_fiscaldata(symbol: str, asset_class: str, timeframe: str) -> Dict[str, Any]:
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
        "page[size]": 1000 if timeframe == "MAX" else 100,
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
    result = _normalize_points(
        rows, "%" if asset_class == "bond_rates" else "local currency per USD",
        symbol, "U.S. Treasury FiscalData", asset_class, note,
    )
    result["points"] = _clip_points(result["points"], timeframe)
    return result


def fetch_market_data(provider: str, symbol: str, asset_class: str,
                      currency: str = "USD", timeframe: str = "1M") -> Dict[str, Any]:
    provider = provider.strip().lower()
    asset_class = asset_class.strip().lower()
    symbol = symbol.strip()
    timeframe = _normalize_timeframe(timeframe)
    if not symbol:
        raise MarketDataRequestError("Enter a symbol or series ID.")
    provider_info = next((item for item in PROVIDERS if item["id"] == provider), None)
    if provider_info is None:
        raise MarketDataRequestError("Unknown market-data provider.")
    if asset_class not in provider_info["asset_classes"]:
        raise MarketDataRequestError("{} does not support {} data.".format(provider_info["name"], asset_class))

    if provider == "yahoo":
        return _yahoo(symbol, asset_class, timeframe)
    if provider == "alpha_vantage":
        return _alpha_vantage(symbol, asset_class, timeframe)
    if provider == "coingecko":
        if asset_class != "crypto":
            raise MarketDataRequestError("CoinGecko supports crypto prices only.")
        return _coingecko(symbol, currency, timeframe)
    if provider == "fred":
        return _fred(symbol, asset_class, timeframe)
    if provider == "new_york_fed":
        return _new_york_fed(symbol, timeframe)
    return _treasury_fiscaldata(symbol, asset_class, timeframe)


def _suggestion(provider: str, symbol: str, name: str, asset_class: str,
                instrument_type: str = "", **details: Any) -> Dict[str, Any]:
    provider_info = next(item for item in PROVIDERS if item["id"] == provider)
    return {
        "id": "{}:{}".format(provider, symbol),
        "provider_id": provider,
        "source": provider_info["name"],
        "symbol": symbol,
        "name": name or symbol,
        "asset_class": asset_class,
        "instrument_type": instrument_type or asset_class.replace("_", " ").title(),
        **{key: value for key, value in details.items() if value not in (None, "")},
    }


def _search_yahoo(query: str) -> List[Dict[str, Any]]:
    import yfinance as yf

    type_map = {
        "EQUITY": "equity",
        "ETF": "etf",
        "INDEX": "index",
        "CURRENCY": "fx",
        "CRYPTOCURRENCY": "crypto",
        "FUTURE": "commodity",
    }
    response = yf.Search(
        query,
        max_results=6,
        news_count=0,
        lists_count=0,
        include_cb=False,
        include_research=False,
        timeout=8,
    )
    suggestions = []
    for item in response.quotes or []:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol")
        asset_class = type_map.get(str(item.get("quoteType") or "").upper())
        if not symbol or not asset_class:
            continue
        suggestions.append(_suggestion(
            "yahoo",
            symbol,
            item.get("longname") or item.get("shortname") or item.get("name") or symbol,
            asset_class,
            item.get("quoteType") or "",
            exchange=item.get("exchange") or item.get("exchDisp"),
            currency=item.get("currency"),
        ))
    return suggestions


def _search_alpha_vantage(query: str) -> List[Dict[str, Any]]:
    key = _provider_config("alpha_vantage")["key"]
    response = _get_json(ALPHA_VANTAGE_URL, {
        "function": "SYMBOL_SEARCH",
        "keywords": query,
        "apikey": key,
    })
    type_map = {
        "equity": "equity",
        "currency": "fx",
        "crypto": "crypto",
        "digital currency": "crypto",
        "commodity": "commodity",
    }
    suggestions = []
    for item in response.get("bestMatches") or []:
        if not isinstance(item, dict):
            continue
        symbol = item.get("1. symbol")
        source_type = item.get("3. type") or ""
        asset_class = type_map.get(source_type.strip().lower())
        if not symbol or not asset_class:
            continue
        suggestions.append(_suggestion(
            "alpha_vantage",
            symbol,
            item.get("2. name") or symbol,
            asset_class,
            source_type,
            region=item.get("4. region"),
            currency=item.get("8. currency"),
        ))
    return suggestions[:6]


def _search_coingecko(query: str) -> List[Dict[str, Any]]:
    headers = {"x-cg-demo-api-key": _provider_config("coingecko")["key"]}
    response = _get_json(COINGECKO_URL + "/search", {"query": query}, headers)
    suggestions = []
    for item in response.get("coins") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        symbol = item["id"]
        suggestions.append(_suggestion(
            "coingecko",
            symbol,
            item.get("name") or symbol,
            "crypto",
            "Cryptocurrency",
            ticker=item.get("symbol"),
            market_cap_rank=item.get("market_cap_rank"),
        ))
    return suggestions[:6]


def _fred_asset_class(series_id: str, title: str) -> str:
    text = "{} {}".format(series_id, title).lower()
    if series_id.upper().startswith(("DEX", "EXUSEU")) or "exchange rate" in text:
        return "fx"
    if series_id.upper().startswith(("DGS", "DFF", "DTB", "SOFR", "EFFR")) or any(
        word in text for word in ("treasury yield", "interest rate", "overnight rate")
    ):
        return "bond_rates"
    return "macro"


def _search_fred(query: str) -> List[Dict[str, Any]]:
    key = _provider_config("fred")["key"]
    response = _get_json(FRED_SEARCH_URL, {
        "search_text": query,
        "api_key": key,
        "file_type": "json",
        "order_by": "popularity",
        "sort_order": "desc",
        "limit": 6,
    })
    suggestions = []
    for item in response.get("seriess") or response.get("series") or []:
        if not isinstance(item, dict):
            continue
        series_id = item.get("id") or item.get("series_id")
        if not series_id:
            continue
        title = item.get("title") or series_id
        asset_class = _fred_asset_class(series_id, title)
        suggestions.append(_suggestion(
            "fred",
            series_id,
            title,
            asset_class,
            "Economic series",
            units=item.get("units"),
            frequency=item.get("frequency"),
        ))
    return suggestions[:6]


def _search_new_york_fed(query: str) -> List[Dict[str, Any]]:
    names = {
        "SOFR": "Secured Overnight Financing Rate",
        "TGCR": "Tri-Party General Collateral Rate",
        "BGCR": "Broad General Collateral Rate",
        "EFFR": "Effective Federal Funds Rate",
        "OBFR": "Overnight Bank Funding Rate",
    }
    normalized = query.casefold()
    return [
        _suggestion("new_york_fed", code, name, "bond_rates", "Reference rate")
        for code, name in names.items()
        if normalized in code.casefold() or normalized in name.casefold()
    ]


def _search_treasury_fiscaldata(query: str) -> List[Dict[str, Any]]:
    if len(query) < 3:
        return []
    normalized = query.casefold()
    datasets = (
        (
            "fx",
            FISCALDATA_URL + "/v1/accounting/od/rates_of_exchange",
            "record_date,country_currency_desc",
            "country_currency_desc",
        ),
        (
            "bond_rates",
            FISCALDATA_URL + "/v2/accounting/od/avg_interest_rates",
            "record_date,security_desc",
            "security_desc",
        ),
    )
    suggestions = []
    for asset_class, endpoint, fields, label_field in datasets:
        response = _get_json(endpoint, {
            "fields": fields,
            "sort": "-record_date",
            "page[size]": 250,
        })
        seen = set()
        for item in response.get("data") or []:
            if not isinstance(item, dict):
                continue
            label = item.get(label_field)
            if not label or normalized not in label.casefold() or label.casefold() in seen:
                continue
            seen.add(label.casefold())
            suggestions.append(_suggestion(
                "treasury_fiscaldata",
                label,
                label,
                asset_class,
                "Treasury exchange rate" if asset_class == "fx" else "Treasury average interest rate",
                as_of=item.get("record_date"),
            ))
            if len(suggestions) >= 8:
                return suggestions
    return suggestions


def _suggestion_result(provider: Dict[str, Any], query: str, searcher: Any) -> Dict[str, Any]:
    try:
        suggestions = searcher(query)
        return {
            "suggestions": suggestions,
            "source": {
                "id": provider["id"],
                "name": provider["name"],
                "status": "matched" if suggestions else "no_matches",
                "count": len(suggestions),
                "detail": None,
            },
        }
    except MissingCredentialError as exc:
        return {
            "suggestions": [],
            "source": {
                "id": provider["id"],
                "name": provider["name"],
                "status": "missing_credentials",
                "count": 0,
                "detail": str(exc),
            },
        }
    except MarketDataError as exc:
        return {
            "suggestions": [],
            "source": {
                "id": provider["id"],
                "name": provider["name"],
                "status": "error",
                "count": 0,
                "detail": str(exc),
            },
        }
    except Exception:
        logger.exception("Unexpected instrument-search failure: %s", provider["id"])
        return {
            "suggestions": [],
            "source": {
                "id": provider["id"],
                "name": provider["name"],
                "status": "error",
                "count": 0,
                "detail": "Provider search failed unexpectedly.",
            },
        }


def search_instruments(query: str) -> Dict[str, Any]:
    query = query.strip()
    if len(query) < 2:
        raise MarketDataRequestError("Enter at least two characters to search.")
    if len(query) > 100:
        raise MarketDataRequestError("Search terms must be 100 characters or fewer.")

    cache_key = query.casefold()
    current_time = time.monotonic()
    with _suggestion_cache_lock:
        cached = _suggestion_cache.get(cache_key)
        if cached and cached[0] > current_time:
            return copy.deepcopy(cached[1])
        _suggestion_cache.pop(cache_key, None)

    searchers = (
        ("yahoo", _search_yahoo),
        ("alpha_vantage", _search_alpha_vantage),
        ("coingecko", _search_coingecko),
        ("fred", _search_fred),
        ("new_york_fed", _search_new_york_fed),
        ("treasury_fiscaldata", _search_treasury_fiscaldata),
    )
    with ThreadPoolExecutor(max_workers=len(searchers)) as executor:
        requests = [
            executor.submit(
                _suggestion_result,
                next(provider for provider in PROVIDERS if provider["id"] == provider_id),
                query,
                searcher,
            )
            for provider_id, searcher in searchers
        ]
        responses = [request.result() for request in requests]

    result = {
        "query": query,
        "suggestions": [
            suggestion
            for response in responses
            for suggestion in response["suggestions"]
        ],
        "sources": [response["source"] for response in responses],
    }
    with _suggestion_cache_lock:
        _suggestion_cache[cache_key] = (
            time.monotonic() + SUGGESTION_CACHE_TTL_SECONDS,
            copy.deepcopy(result),
        )
    return result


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


@router.get("/suggestions")
def market_data_suggestions(q: str = Query(..., min_length=2, max_length=100)):
    try:
        return search_instruments(q)
    except MarketDataRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/detail")
def market_data_detail(
    provider: str = Query(...),
    symbol: str = Query(...),
    asset_class: str = Query(...),
    currency: str = Query("USD"),
    timeframe: str = Query("1M"),
):
    try:
        return fetch_market_data(provider, symbol, asset_class, currency, timeframe)
    except MissingCredentialError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except MarketDataRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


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
    timeframe: str = "1M",
):
    try:
        return fetch_market_data(provider, symbol, asset_class, currency, timeframe)
    except MissingCredentialError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except MarketDataRequestError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MarketDataError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
