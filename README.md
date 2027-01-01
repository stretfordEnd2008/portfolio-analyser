# 📊 Portfolio Analyser

A Python application for tracking the market and your personal stock portfolio from Trade Republic. In addition, it provides tools to evaluate risk-adjusted performance and run machine learning models on engineered financial features.

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white)
![Trade Republic](https://img.shields.io/badge/Broker-Trade_Republic-000000)
![XGBoost](https://img.shields.io/badge/XGBoost-ML_Modeling-189AB4)
![scikit-learn](https://img.shields.io/badge/scikit--learn-Pipeline-F7931E?logo=scikitlearn&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

![Dashboard Preview](preview.png)

> **Note:** This app runs locally—see the [Quickstart](#-quickstart) section below to get it up and running.

---

## ✨ Features

- **Trade Republic Access & Parsing:** Connects directly to Trade Republic (and/or imports exported statements) to automatically pull portfolio data.
- **Live Market Valuation:** Fetches up-to-date asset prices to calculate current holdings, unrealized/realized P&L, and total return.
- **Quantitative Risk Analytics:**
  - **Sharpe Ratio** & **Beta** (benchmark-relative volatility)
  - **Alpha** generation tracking
  - **Herfindahl-Hirschman Index (HHI)** to measure portfolio concentration risk
- **Machine Learning Forecasting:** Integrates XGBoost and baseline models with time-series validation to analyze engineered market features and risk/return drivers.
- **Interactive Visualizations:** Clean charts for asset allocation, historical performance, feature importance, and sector/region exposure.
- **Privacy-First:** Runs 100% locally—your brokerage credentials and financial exports never leave your machine unless you deploy them yourself.

---

## 🤖 Machine Learning & Predictive Modeling

To complement historical analytics, this project integrates machine learning models trained on engineered financial features to generate return/volatility forecasts and support asset selection.

### Models Used
| Model | Purpose | Key Hyperparameters / Notes |
| :--- | :--- | :--- |
| **XGBoost** (`XGBRegressor` / `XGBClassifier`) | Captures non-linear interactions across technical indicators and tabular market features | Regularized gradient boosting to prevent overfitting on noisy financial data |
| **Random Forest** *(optional)* | Ensemble baseline for comparison and variance reduction | Swap with your actual model if different |
| **Baseline Model** | Benchmark to verify ML actually adds signal | e.g., Equal-Weight or Buy-and-Hold |

### Feature Engineering
- **Momentum & Trend:** Rolling returns, moving average ratios, RSI
- **Risk & Volatility:** Rolling standard deviation, drawdown metrics, market correlation
- **Lagged Features:** Multi-horizon lookback windows (e.g., 5-day, 20-day, 60-day)

### Validation & Evaluation
- **Time-Series Split:** Uses chronological train/test splits (`TimeSeriesSplit`) rather than random shuffling to prevent look-ahead bias and data leakage.
- **Evaluation Metrics:**
  - *Predictive:* MSE / RMSE, R², MAPE, or ROC-AUC
  - *Portfolio-level:* Out-of-sample Sharpe ratio, max drawdown, and volatility vs. baseline
- **Interpretability:** Feature importance charts (e.g., gain/weight or SHAP values) showing which market indicators drive model predictions.

---
## 🚀 Quickstart

### 1. Clone the repository
```bash
git clone https://github.com/himansneha14/portfolio-analyser.git
cd portfolio-analyser
```

### 2. Set up the Python backend
```bash
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Start the API server:
```bash
uvicorn apiBackend:app --reload
```

### 3. Set up & run the frontend
Open a second terminal window:
```bash
cd jarvis-hud
npm install
npm run dev
```

## Free Market Data

Open **MARKET DATA** in the dashboard, choose a market type, and enter a symbol or series ID. The dashboard automatically checks every compatible provider and shows each source's result or its missing-key/provider-error status; one unavailable source does not hide successful results. Provider support and identifier formats vary, so results are not guaranteed for every input. The integrations are selected from direct, free-access data services listed or referenced in the [Market Data & Data Sources section of awesome-quant](https://github.com/stretfordEnd2008/awesome-quant#market-data--data-sources). The backend normalizes the latest observation and, where available, a short historical series. Existing Yahoo Finance (`yfinance`) support remains in place.

| Source | Coverage in this app | Access and limitations |
| :--- | :--- | :--- |
| [Yahoo Finance](https://github.com/ranaroussi/yfinance) | Existing ticker support for stocks, ETFs, indices, FX, crypto, and commodity symbols | No API key. Unofficial interface; listing coverage, freshness, and delays are not guaranteed. |
| [Alpha Vantage](https://www.alphavantage.co/documentation/) | Daily equity, FX, digital-currency, and selected commodity series (WTI, Brent, natural gas, copper, aluminum, wheat, corn, cotton, sugar, coffee, and its commodities index) | Free API key; standard allowance is 25 requests/day. Some realtime, intraday, and index data requires paid access. |
| [CoinGecko](https://docs.coingecko.com/demo/reference/authentication) | Crypto spot reference prices by CoinGecko coin ID (for example, `bitcoin`) | Free Demo API key; documented rate limit is 100 requests/minute. This integration returns a spot quote, not a historical series. |
| [FRED](https://fred.stlouisfed.org/docs/api/fred/series_observations.html) | Any available FRED observation series, including macroeconomic series, U.S. yields, and published FX rates (for example, `CPIAUCSL`, `DGS10`, `DFF`, or `DEXUSEU`) | Free registered API key. Observation frequency and release delay depend on the series; units are provider-defined. |
| [New York Fed Markets Data](https://markets.newyorkfed.org/) | SOFR, EFFR, OBFR, TGCR, and BGCR reference-rate observations | No API key. Official published rates, not live or intraday quotes. |
| [U.S. Treasury FiscalData](https://fiscaldata.treasury.gov/api-documentation/) | Treasury average interest rates (use a security description such as `Treasury Bills`) and official exchange rates (for example, `Canada-Dollar`) | No API key. Published government data; average borrowing rates are not secondary-market bond prices, and exchange-rate series are periodic rather than live. |

Set credentials in the environment of the backend process; they are never sent to the browser:

```bash
export ALPHA_VANTAGE_API_KEY="your-free-key"
export COINGECKO_API_KEY="your-free-demo-key"
export FRED_API_KEY="your-free-key"
uvicorn apiBackend:app --reload
```

Keys are only required for their corresponding provider; Yahoo Finance, New York Fed, and Treasury FiscalData work without keys. Search results report when a provider needs a key, but credentials remain in the backend environment and are never sent to the browser. The backend API is available at `GET /api/market-data/providers`, `GET /api/market-data/search?asset_class=equity&symbol=AAPL` for automatic compatible-provider search, and `GET /api/market-data/quote?provider=yahoo&asset_class=equity&symbol=AAPL` for an explicit single-provider quote.

This adds useful coverage, not access to every exchange or instrument worldwide. Free APIs can change quotas and endpoints, symbols differ by provider, and no source here guarantees realtime prices. Individual bond trading prices, complete global futures/options books, and exhaustive exchange listings are not provided by these integrations. Review each provider's current API terms before use.

Run the mocked provider tests with `python -m unittest discover -s tests -v`.
