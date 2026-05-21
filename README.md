# HYDRA Trading Bot — v52

> An autonomous, multi-engine algorithmic trading system built from scratch.  
> No course. No mentor. No team. Version 52.

---

## What This Is

HYDRA is a fully autonomous trading system that I built and iterated on my own, outside working hours, over the course of 52 versions. It monitors financial markets continuously, generates trade signals by combining multiple analytical engines, manages risk automatically, and executes orders through IBKR or DeGiro.

It is not a script that runs a moving average crossover.  
It is closer to a small, opinionated hedge fund in a Python process.

---

## Architecture

The system runs a continuous 10-step loop:

```
1. Market Data Fetch      → prices, volume, order book (yfinance + Finnhub WebSocket)
2. Cross-Market Intel     → Tokyo → London → New York lead-lag signals
3. Technical Analysis     → 15+ indicators per asset (RSI, MACD, Bollinger, ADX, OBV...)
4. Sentiment Engine       → news (NewsAPI), insider filings (Finnhub), Reddit, LLM analysis (Claude API)
5. Anti-AI Strategy       → detects AI trading crowds and front-runs or fades them
6. Whale Detection        → institutional footprint in public price/volume data
7. Signal Generation      → weighted composite of all engines → BUY / HOLD / SELL
8. Risk Management        → position sizing, stop losses, circuit breakers, sector exposure limits
9. Order Execution        → IBKR (primary) or DeGiro (legacy)
10. Portfolio Monitoring  → trailing stops, take-profit ladders, portfolio rebalancing
```

Each module is fully independent. The orchestrator coordinates them.

---

## Key Engines

### `engines/technical_analysis.py` — 805 lines
Computes 15+ indicators per asset: RSI, MACD, Bollinger Bands, ADX, OBV, Stochastic, ATR, VWAP, EMA stacks. Each indicator produces a scored signal (-1 to +1). Combined into a `tech_score` with weighted averaging.

### `engines/sentiment_engine.py` — 728 lines
Four independent sentiment sources:
- **NewsAPI** — financial news headlines, scored with VADER + keyword weighting
- **Finnhub** — earnings surprises, insider transactions, analyst revisions
- **Reddit** — WSB and investing subreddit sentiment
- **Claude API (Anthropic)** — deep LLM analysis of news context for ambiguous signals

### `engines/anti_ai_strategy.py`
**The most original component.** The thesis: millions of retail traders now use AI chatbots to make decisions. Most use default parameters — RSI at 30/70, standard MACD (12,26,9), round-number levels, standard Fibonacci. This creates predictable crowding at predictable price levels.

HYDRA exploits this by:
- Using **offset indicator parameters** to avoid crowd entry points
- **Front-running** standard AI trigger levels by entering slightly earlier
- **Fading** when estimated AI crowding exceeds a threshold
- Timing execution to avoid common algo execution windows

### `engines/ml_engine.py` — 353 lines
A self-improving classification model (scikit-learn). Every trade is logged with the full indicator state at entry. After 50+ trades, it trains a model to predict which signal combinations historically produce profitable outcomes. Retrains every 25 new trades. Adds a `ml_confidence` modifier to the final signal score.

### `engines/cross_market.py`
Exploits timezone sequencing. Markets open in order: Tokyo → Hong Kong → London → New York. What moves in Asia is a leading indicator for Europe; Europe leads America. HYDRA reads each session as it opens and positions in downstream markets before they react.

### `engines/whale_detector.py`
Detects institutional footprints in public data: volume spikes without news, price holding on high volume (support), divergence between price and volume (distribution into strength). Cannot access dark pool data — infers institutional activity from the traces it leaves in public OHLCV.

### `engines/risk_manager.py` — 376 lines
Hard rules that override signals:
- Max position size per asset (configurable, default 15%)
- Max sector concentration
- Max total portfolio exposure
- Dynamic stop losses scaled to asset-specific volatility (MSTR 12%, IONQ 10%, standard 7%)
- Portfolio-level circuit breakers: if daily drawdown exceeds threshold, all new entries blocked
- Rotation logic: when portfolio is full, scores existing positions and rotates weakest

### `walkforward_optimizer.py`
Proper ML validation. Bayesian hyperparameter optimization (Optuna) using walk-forward windows — trains on one period, validates on the next unseen period, advances the window. Avoids overfitting to historical data. Optimizes: VIX thresholds, confidence floors, engine weights, position sizing, stop multipliers.

---

## Independent Evaluation

An external review of v52 scored the system at **9.3 / 10**, comparing it against:

| System | Score |
|--------|-------|
| **HYDRA v52** | **9.3 / 10** |
| Professional hedge fund baseline | 8.0 / 10 |
| Retail algorithmic systems | 5.0–6.5 / 10 |

The gap between HYDRA and a production hedge fund system is primarily data quality (Bloomberg Terminal ~$24K/year vs. free APIs) and capital scale.

---

## Technology Stack

| Layer | Technology |
|-------|-----------|
| Language | Python 3.12 |
| ML | scikit-learn, Optuna (Bayesian optimization) |
| Market Data | yfinance, Finnhub WebSocket, NewsAPI |
| Sentiment / LLM | VADER, Anthropic Claude API |
| Broker APIs | IBKR (ib_async), DeGiro |
| Scheduling | schedule, asyncio |
| Backtesting | Custom engine + walk-forward validation |
| Config | dataclasses + python-dotenv |

---

## Configuration

All credentials are loaded from environment variables. Copy `.env.template` to `.env` and fill in your keys:

```bash
cp .env.template .env
# Edit .env with your credentials — never commit this file
```

Required:
- `NEWSAPI_KEY` — free at newsapi.org
- `FINNHUB_KEY` — free at finnhub.io

Optional (system degrades gracefully without them):
- `ANTHROPIC_API_KEY` — enables LLM sentiment analysis
- `DEGIRO_USERNAME / DEGIRO_PASSWORD` — for legacy DeGiro execution

IBKR requires no credentials in `.env` — authentication is handled through TWS or IB Gateway.

---

## Running

```bash
# Install dependencies
pip install -r requirements.txt

# Paper trading (safe, no real money)
python -m core.orchestrator

# Live trading
python -m core.orchestrator --live

# Backtest
python -m core.orchestrator --backtest

# Optimize parameters (requires: pip install optuna)
python walkforward_optimizer.py
```

---

## Project Context

Built entirely outside work hours. I am an aerospace engineer by profession — I manage the production of A330 MRTT military tanker aircraft at Airbus Defence & Space.

I built this because I wanted to understand how automated decision-making works at the intersection of real-world data, uncertainty, and continuous optimization. The same questions that appear in high-stakes manufacturing appear here, at a different scale and with different consequences.

52 versions. Each one taught me something the previous one couldn't.

---

*Daniel Octavio — [LinkedIn](https://www.linkedin.com/in/daniel-octavio-garc%C3%ADa-b82247108)*
