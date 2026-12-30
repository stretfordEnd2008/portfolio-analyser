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