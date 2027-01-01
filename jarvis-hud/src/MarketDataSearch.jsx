import {useEffect, useState} from "react";
import {
    Area,
    AreaChart,
    CartesianGrid,
    ResponsiveContainer,
    Tooltip,
    XAxis,
    YAxis,
} from "recharts";

const TIMEFRAMES = ["1D", "1W", "1M", "1Y", "MAX"];
const SEARCH_DEBOUNCE_MS = 500;
const TOOLTIP_STYLE = {
    backgroundColor: "#12151c",
    border: "1px solid rgba(201, 169, 110, 0.45)",
    color: "#f2f4f8",
    borderRadius: "6px",
};

function formatNumber(value, compact = false) {
    if (typeof value !== "number" || !Number.isFinite(value)) return "";
    return new Intl.NumberFormat("en-US", {
        maximumFractionDigits: 2,
        notation: compact ? "compact" : "standard",
    }).format(value);
}

function formatPrice(value, currency, compact = false) {
    const formatted = formatNumber(value, compact);
    return formatted ? `${formatted}${currency ? ` ${currency}` : ""}` : "";
}

function formatObservationDate(value) {
    if (typeof value === "number") return new Date(value * 1000).toLocaleString();
    return value || "Provider timestamp unavailable";
}

function quoteMetrics(quote) {
    const currency = quote.currency || "";
    const metrics = [];
    if (quote.price != null) {
        metrics.push({label: "Current price", value: formatPrice(quote.price, currency)});
    }
    if (quote.change_abs != null) {
        metrics.push({label: "Change", value: formatPrice(quote.change_abs, currency)});
    }
    if (quote.change_pct != null) {
        metrics.push({label: "Change (%)", value: `${formatNumber(quote.change_pct)}%`});
    }
    if (quote.day_high != null) {
        metrics.push({label: "Day high", value: formatPrice(quote.day_high, currency)});
    }
    if (quote.day_low != null) {
        metrics.push({label: "Day low", value: formatPrice(quote.day_low, currency)});
    }
    if (quote.week_52_low != null || quote.week_52_high != null) {
        const low = formatPrice(quote.week_52_low, currency);
        const high = formatPrice(quote.week_52_high, currency);
        metrics.push({
            label: "52-week range",
            value: low && high ? `${low} - ${high}` : `Low ${low || "unavailable"} / High ${high || "unavailable"}`,
        });
    }
    if (quote.market_cap != null) {
        metrics.push({label: "Market cap", value: formatPrice(quote.market_cap, currency, true)});
    }
    if (quote.volume != null) {
        metrics.push({label: "Volume", value: formatNumber(quote.volume, true)});
    }
    return metrics;
}

function sourceStatusText(source) {
    if (source.detail) return source.detail;
    if (source.status === "matched") return `${source.count} suggestion${source.count === 1 ? "" : "s"}`;
    if (source.status === "no_matches") return "No matches";
    return source.status.replaceAll("_", " ");
}

export default function MarketDataSearch({apiBase}) {
    const [searchTerm, setSearchTerm] = useState("");
    const [searchResponse, setSearchResponse] = useState(null);
    const [searchLoading, setSearchLoading] = useState(false);
    const [searchError, setSearchError] = useState("");
    const [searchEnabled, setSearchEnabled] = useState(true);
    const [instrument, setInstrument] = useState(null);
    const [timeframe, setTimeframe] = useState("1M");
    const [detail, setDetail] = useState(null);
    const [detailLoading, setDetailLoading] = useState(false);
    const [detailError, setDetailError] = useState("");

    useEffect(() => {
        const query = searchTerm.trim();
        if (!searchEnabled) {
            setSearchLoading(false);
            return undefined;
        }
        if (query.length < 2) {
            setSearchResponse(null);
            setSearchLoading(false);
            return undefined;
        }

        const controller = new AbortController();
        const timer = setTimeout(async () => {
            setSearchLoading(true);
            setSearchError("");
            try {
                const params = new URLSearchParams({q: query});
                const response = await fetch(`${apiBase}/market-data/suggestions?${params}`, {
                    signal: controller.signal,
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || `Backend HTTP ${response.status}`);
                if (!controller.signal.aborted) setSearchResponse(data);
            } catch (error) {
                if (error.name !== "AbortError" && !controller.signal.aborted) {
                    setSearchResponse(null);
                    setSearchError(error.message || "Instrument search failed.");
                }
            } finally {
                if (!controller.signal.aborted) setSearchLoading(false);
            }
        }, SEARCH_DEBOUNCE_MS);

        return () => {
            clearTimeout(timer);
            controller.abort();
        };
    }, [apiBase, searchTerm, searchEnabled]);

    useEffect(() => {
        if (!instrument) return undefined;
        const controller = new AbortController();
        const params = new URLSearchParams({
            provider: instrument.provider_id,
            symbol: instrument.symbol,
            asset_class: instrument.asset_class,
            currency: instrument.currency || "USD",
            timeframe,
        });

        setDetail(null);
        setDetailError("");
        setDetailLoading(true);
        fetch(`${apiBase}/market-data/detail?${params}`, {signal: controller.signal})
            .then(async (response) => {
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || `Backend HTTP ${response.status}`);
                if (!controller.signal.aborted) setDetail(data);
            })
            .catch((error) => {
                if (error.name !== "AbortError" && !controller.signal.aborted) {
                    setDetailError(error.message || "Instrument details could not be loaded.");
                }
            })
            .finally(() => {
                if (!controller.signal.aborted) setDetailLoading(false);
            });

        return () => controller.abort();
    }, [apiBase, instrument, timeframe]);

    const handleInputChange = (event) => {
        setSearchTerm(event.target.value);
        setSearchEnabled(true);
        setInstrument(null);
        setDetail(null);
        setSearchResponse(null);
        setDetailError("");
        setSearchError("");
    };

    const handleSelect = (suggestion) => {
        setInstrument(suggestion);
        setSearchTerm(`${suggestion.name} (${suggestion.symbol})`);
        setSearchEnabled(false);
        setSearchLoading(false);
        setTimeframe("1M");
    };

    return (
        <section className="hud-panel market-data-search">
            <div className="section-header-row" style={{marginBottom: "16px"}}>
                <h2 className="section-heading">MARKET SEARCH</h2>
                <span className="section-count">FREE DATA SOURCES</span>
            </div>
            <label className="market-data-field market-search-input">
                <span className="market-name">SEARCH INSTRUMENTS</span>
                <input
                    aria-label="Search instruments"
                    aria-autocomplete="list"
                    aria-controls="market-data-suggestions"
                    value={searchTerm}
                    onChange={handleInputChange}
                    placeholder="Search by name or ticker, e.g. Apple, gold, bitcoin, AAPL"
                />
            </label>
            <p className="muted">
                Search stocks, ETFs, indices, currencies, crypto, commodities, rates, and economic series.
                Choose a result to load its provider-backed details.
            </p>
            {searchLoading && <p className="muted" role="status">Searching free data sources...</p>}
            {searchError && <div className="hud-panel down" role="alert">{searchError}</div>}

            {!instrument && searchResponse?.suggestions?.length > 0 && (
                <div id="market-data-suggestions" className="market-data-suggestions" role="listbox" aria-label="Instrument suggestions">
                    {searchResponse.suggestions.map((suggestion) => (
                        <button
                            className="market-data-suggestion"
                            key={suggestion.id}
                            type="button"
                            role="option"
                            aria-selected="false"
                            onClick={() => handleSelect(suggestion)}
                        >
                            <span>
                                <strong>{suggestion.name}</strong>
                                <small>{suggestion.instrument_type} · {suggestion.symbol}</small>
                            </span>
                            <span className="market-data-source">{suggestion.source}</span>
                        </button>
                    ))}
                </div>
            )}
            {!instrument && searchResponse && searchResponse.suggestions.length === 0 && (
                <p className="muted">No matching instruments were found. Provider coverage and identifiers vary.</p>
            )}
            {searchResponse?.sources?.length > 0 && (
                <div className="market-data-provider-status" aria-label="Provider search status">
                    {searchResponse.sources.map((source) => (
                        <p className={source.status === "matched" ? "up" : source.status === "error" || source.status === "missing_credentials" ? "down" : "muted"} key={source.id}>
                            <strong>{source.name}:</strong> {sourceStatusText(source)}
                        </p>
                    ))}
                </div>
            )}

            {instrument && (
                <section className="market-instrument-detail" aria-label="Selected instrument details">
                    <div className="section-header-row">
                        <div>
                            <h3 className="section-heading">{instrument.name}</h3>
                            <p className="muted">
                                {instrument.instrument_type} · {instrument.symbol} · {instrument.source}
                            </p>
                        </div>
                    </div>
                    <div className="market-timeframes" role="group" aria-label="Chart timeframe">
                        {TIMEFRAMES.map((period) => (
                            <button
                                aria-pressed={timeframe === period}
                                className={`period-pill ${timeframe === period ? "active" : ""}`}
                                key={period}
                                onClick={() => setTimeframe(period)}
                                type="button"
                            >
                                {period}
                            </button>
                        ))}
                    </div>
                    {detailLoading && <p className="muted" role="status">Loading instrument details...</p>}
                    {detailError && <div className="hud-panel down" role="alert">{detailError}</div>}
                    {detail && (
                        <>
                            {detail.points?.length > 0 ? (
                                <div className="market-instrument-chart" role="img" aria-label={`${timeframe} price chart`}>
                                    <ResponsiveContainer width="100%" height="100%">
                                        <AreaChart data={detail.points}>
                                            <CartesianGrid strokeDasharray="3 3" stroke="rgba(255,255,255,0.06)"/>
                                            <XAxis dataKey="date" stroke="#667085" tick={{fontSize: 11}}/>
                                            <YAxis domain={["auto", "auto"]} stroke="#667085" tick={{fontSize: 11}}/>
                                            <Tooltip contentStyle={TOOLTIP_STYLE}/>
                                            <Area
                                                type="monotone"
                                                dataKey="close"
                                                stroke="#c9a96e"
                                                strokeWidth={2}
                                                fill="rgba(201, 169, 110, 0.14)"
                                            />
                                        </AreaChart>
                                    </ResponsiveContainer>
                                </div>
                            ) : (
                                <p className="muted">
                                    {detail.history_error || "Historical chart data is unavailable from this provider."}
                                </p>
                            )}
                            <div className="market-detail-metrics">
                                {quoteMetrics(detail.quote || {}).map((metric) => (
                                    <article className="hud-panel" key={metric.label}>
                                        <div className="market-name">{metric.label}</div>
                                        <div className="market-val">{metric.value}</div>
                                    </article>
                                ))}
                            </div>
                            <p className="muted">
                                Data provider: {detail.provider} · {formatObservationDate(detail.quote?.as_of)}
                            </p>
                            {detail.note && <p className="muted">{detail.note}</p>}
                        </>
                    )}
                </section>
            )}
        </section>
    );
}
