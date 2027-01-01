// @vitest-environment jsdom

import {afterEach, beforeEach, describe, expect, it, vi} from "vitest";
import {act, cleanup, fireEvent, render, screen} from "@testing-library/react";
import MarketDataSearch from "./MarketDataSearch.jsx";

vi.mock("recharts", () => ({
    Area: () => null,
    AreaChart: () => null,
    CartesianGrid: () => null,
    ResponsiveContainer: ({children}) => children,
    Tooltip: () => null,
    XAxis: () => null,
    YAxis: () => null,
}));

const apiBase = "/api";

function jsonResponse(body, status = 200) {
    return {
        ok: status >= 200 && status < 300,
        json: async () => body,
    };
}

async function advanceTimers(milliseconds) {
    await act(async () => {
        await vi.advanceTimersByTimeAsync(milliseconds);
    });
}

async function flushPromises() {
    await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
    });
}

describe("MarketDataSearch", () => {
    let fetchMock;

    beforeEach(() => {
        vi.useFakeTimers();
        fetchMock = vi.fn();
        vi.stubGlobal("fetch", fetchMock);
    });

    afterEach(() => {
        cleanup();
        vi.unstubAllGlobals();
        vi.useRealTimers();
    });

    it("debounces word search, lists ambiguous source matches, and loads selected detail/timeframes", async () => {
        const suggestions = [
            {
                id: "yahoo:AAPL",
                provider_id: "yahoo",
                source: "Yahoo Finance (yfinance)",
                symbol: "AAPL",
                name: "Apple Inc.",
                asset_class: "equity",
                instrument_type: "Stock",
            },
            {
                id: "alpha_vantage:AAPL",
                provider_id: "alpha_vantage",
                source: "Alpha Vantage",
                symbol: "AAPL",
                name: "Apple Inc.",
                asset_class: "equity",
                instrument_type: "Equity",
            },
        ];
        const detail = {
            provider: "Yahoo Finance (yfinance)",
            note: "Yahoo data coverage varies.",
            points: [{date: "2027-01-01", close: 192}],
            quote: {
                price: 192,
                currency: "USD",
                as_of: "2027-01-01",
                change_abs: 2,
                change_pct: 1.05,
                day_high: 194,
                day_low: 189,
                week_52_low: 164,
                week_52_high: 237,
                market_cap: 2900000000000,
                volume: 100000,
            },
        };
        fetchMock.mockImplementation((url) => (
            String(url).includes("/suggestions")
                ? Promise.resolve(jsonResponse({
                    suggestions,
                    sources: [
                        {id: "yahoo", name: "Yahoo Finance", status: "matched", count: 1},
                        {id: "alpha_vantage", name: "Alpha Vantage", status: "missing_credentials", count: 0, detail: "Set ALPHA_VANTAGE_API_KEY"},
                        {id: "fred", name: "FRED", status: "error", count: 0, detail: "FRED could not be reached"},
                    ],
                }))
                : Promise.resolve(jsonResponse(detail))
        ));

        render(<MarketDataSearch apiBase={apiBase}/>);
        const input = screen.getByRole("textbox", {name: "Search instruments"});
        fireEvent.change(input, {target: {value: "Apple"}});
        expect(fetchMock).not.toHaveBeenCalled();

        await advanceTimers(400);
        expect(fetchMock).not.toHaveBeenCalled();
        await advanceTimers(100);
        await flushPromises();

        const options = screen.getAllByRole("option");
        expect(options).toHaveLength(2);
        expect(screen.getByText("Yahoo Finance (yfinance)")).toBeTruthy();
        expect(screen.getByText("Alpha Vantage")).toBeTruthy();
        expect(screen.queryByLabelText("Provider search status")).toBeNull();
        expect(screen.queryByText(/ALPHA_VANTAGE_API_KEY|FRED could not be reached/)).toBeNull();
        expect(screen.queryByLabelText("Selected instrument details")).toBeNull();
        expect(String(fetchMock.mock.calls[0][0])).toContain("q=Apple");

        fireEvent.click(options[0]);
        await flushPromises();
        expect(screen.queryByLabelText("Provider search status")).toBeNull();
        expect(screen.getByLabelText("Selected instrument details")).toBeTruthy();
        expect(screen.getByText("Current price")).toBeTruthy();
        expect(screen.getByText("Change (%)")).toBeTruthy();
        expect(screen.getByText("Day high")).toBeTruthy();
        expect(screen.getByText("Day low")).toBeTruthy();
        expect(screen.getByText("52-week range")).toBeTruthy();
        expect(screen.getByText("Market cap")).toBeTruthy();
        expect(screen.getByText("Volume")).toBeTruthy();
        expect(screen.getByRole("img", {name: "1M price chart"})).toBeTruthy();
        expect(screen.getAllByText(/Yahoo Finance \(yfinance\)/).length).toBeGreaterThan(0);

        for (const period of ["1D", "1W", "1M", "1Y", "MAX"]) {
            expect(screen.getByRole("button", {name: period})).toBeTruthy();
        }
        fireEvent.click(screen.getByRole("button", {name: "1Y"}));
        await flushPromises();
        const detailRequest = String(fetchMock.mock.calls[2][0]);
        expect(detailRequest).toContain("timeframe=1Y");
        expect(detailRequest).toContain("provider=yahoo");
    });

    it("does not render fields or a chart the selected provider did not return", async () => {
        fetchMock.mockImplementation((url) => (
            String(url).includes("/suggestions")
                ? Promise.resolve(jsonResponse({
                    suggestions: [{
                        id: "coingecko:bitcoin",
                        provider_id: "coingecko",
                        source: "CoinGecko",
                        symbol: "bitcoin",
                        name: "Bitcoin",
                        asset_class: "crypto",
                        instrument_type: "Cryptocurrency",
                    }],
                    sources: [{id: "coingecko", name: "CoinGecko", status: "matched", count: 1}],
                }))
                : Promise.resolve(jsonResponse({
                    provider: "CoinGecko",
                    history_error: "Historical prices are unavailable.",
                    points: [],
                    quote: {price: 100, currency: "USD", as_of: 1735776000},
                }))
        ));

        render(<MarketDataSearch apiBase={apiBase}/>);
        fireEvent.change(screen.getByRole("textbox", {name: "Search instruments"}), {
            target: {value: "bitcoin"},
        });
        await advanceTimers(500);
        await flushPromises();
        fireEvent.click(screen.getByRole("option", {name: /Bitcoin/}));
        await flushPromises();

        expect(screen.getByText("Current price")).toBeTruthy();
        expect(screen.queryByText("Change")).toBeNull();
        expect(screen.queryByText("Market cap")).toBeNull();
        expect(screen.queryByRole("img", {name: "1M price chart"})).toBeNull();
        expect(screen.getByText("Historical prices are unavailable.")).toBeTruthy();
        expect(screen.getByText(/Data provider: CoinGecko/)).toBeTruthy();
    });

    it("omits provider statuses and shows one empty state when there are no matches", async () => {
        fetchMock.mockResolvedValue(jsonResponse({
            suggestions: [],
            sources: [
                {id: "yahoo", name: "Yahoo Finance", status: "no_matches", count: 0},
                {id: "alpha_vantage", name: "Alpha Vantage", status: "missing_credentials", count: 0, detail: "Set ALPHA_VANTAGE_API_KEY"},
                {id: "fred", name: "FRED", status: "error", count: 0, detail: "FRED could not be reached"},
            ],
        }));
        render(<MarketDataSearch apiBase={apiBase}/>);
        const input = screen.getByRole("textbox", {name: "Search instruments"});

        fireEvent.change(input, {target: {value: "app"}});
        await advanceTimers(300);
        fireEvent.change(input, {target: {value: "apple"}});
        await advanceTimers(500);
        await flushPromises();

        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(String(fetchMock.mock.calls[0][0])).toContain("q=apple");
        expect(screen.getAllByText("No matching instruments found.")).toHaveLength(1);
        expect(screen.queryByLabelText("Provider search status")).toBeNull();
        expect(screen.queryByText(/Yahoo Finance:|Alpha Vantage:|FRED:|ALPHA_VANTAGE_API_KEY|could not be reached/)).toBeNull();
    });
});
