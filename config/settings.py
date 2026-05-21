"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA TRADING BOT — Configuration & Strategy Parameters                    ║
║  Multi-Market Autonomous Trading System with Anti-AI Edge                   ║
╚══════════════════════════════════════════════════════════════════════════════╝

This configuration file defines ALL tunable parameters for the Hydra Trading Bot.
Modify these values to adjust risk tolerance, market coverage, and strategy behavior.

IMPORTANT: Never commit credentials to version control.
           Use environment variables or a .env file.
"""

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from enum import Enum
import json

# ═══════════════════════════════════════════════════════════════════════════════
# CREDENTIALS (Load from environment or .env file)
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class DeGiroCredentials:
    username: str = os.getenv("DEGIRO_USERNAME", "")
    password: str = os.getenv("DEGIRO_PASSWORD", "")
    int_account: Optional[int] = int(os.getenv("DEGIRO_INT_ACCOUNT", "0")) or None
    totp_secret_key: Optional[str] = os.getenv("DEGIRO_TOTP_SECRET", None)
    one_time_password: Optional[str] = None  # Generated dynamically


@dataclass
class APIKeys:
    """External API keys for data sources."""
    newsapi_key: str = os.getenv("NEWSAPI_KEY", "")
    finnhub_key: str = os.getenv("FINNHUB_KEY", "")
    alpha_vantage_key: str = os.getenv("ALPHA_VANTAGE_KEY", "")
    reddit_client_id: str = os.getenv("REDDIT_CLIENT_ID", "")
    reddit_client_secret: str = os.getenv("REDDIT_SECRET", "")
    twitter_bearer_token: str = os.getenv("TWITTER_BEARER", "")
    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")  # For LLM sentiment
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")


# ═══════════════════════════════════════════════════════════════════════════════
# MARKET DEFINITIONS & TIME ZONES
# ═══════════════════════════════════════════════════════════════════════════════

class MarketRegion(Enum):
    ASIA_PACIFIC = "asia_pacific"
    EUROPE = "europe"
    AMERICAS = "americas"
    CRYPTO = "crypto"  # 24/7


@dataclass
class MarketSession:
    """Defines a market's trading hours and timezone."""
    name: str
    region: MarketRegion
    timezone: str
    pre_market_open: str    # HH:MM local time
    market_open: str
    market_close: str
    post_market_close: str
    currency: str
    degiro_exchange_id: Optional[int] = None


# Complete market schedule — the CORE of our timezone arbitrage strategy
MARKET_SESSIONS: Dict[str, MarketSession] = {
    # ── ASIA-PACIFIC (opens first, sets the tone) ──
    "ASX": MarketSession(
        name="Australian Securities Exchange",
        region=MarketRegion.ASIA_PACIFIC,
        timezone="Australia/Sydney",
        pre_market_open="07:00", market_open="10:00",
        market_close="16:00", post_market_close="16:12",
        currency="AUD", degiro_exchange_id=None
    ),
    "TSE": MarketSession(
        name="Tokyo Stock Exchange",
        region=MarketRegion.ASIA_PACIFIC,
        timezone="Asia/Tokyo",
        pre_market_open="08:00", market_open="09:00",
        market_close="15:00", post_market_close="15:30",
        currency="JPY", degiro_exchange_id=None
    ),
    "HKEX": MarketSession(
        name="Hong Kong Stock Exchange",
        region=MarketRegion.ASIA_PACIFIC,
        timezone="Asia/Hong_Kong",
        pre_market_open="09:00", market_open="09:30",
        market_close="16:00", post_market_close="16:10",
        currency="HKD", degiro_exchange_id=None
    ),

    # ── EUROPE (our primary window — user is in Madrid) ──
    "XETRA": MarketSession(
        name="Frankfurt / XETRA",
        region=MarketRegion.EUROPE,
        timezone="Europe/Berlin",
        pre_market_open="07:30", market_open="09:00",
        market_close="17:30", post_market_close="20:00",
        currency="EUR", degiro_exchange_id=194
    ),
    "EPA": MarketSession(
        name="Euronext Paris",
        region=MarketRegion.EUROPE,
        timezone="Europe/Paris",
        pre_market_open="07:15", market_open="09:00",
        market_close="17:30", post_market_close="17:40",
        currency="EUR", degiro_exchange_id=710
    ),
    "AMS": MarketSession(
        name="Euronext Amsterdam",
        region=MarketRegion.EUROPE,
        timezone="Europe/Amsterdam",
        pre_market_open="07:15", market_open="09:00",
        market_close="17:30", post_market_close="17:40",
        currency="EUR", degiro_exchange_id=200
    ),
    "BME": MarketSession(
        name="Bolsa de Madrid",
        region=MarketRegion.EUROPE,
        timezone="Europe/Madrid",
        pre_market_open="08:30", market_open="09:00",
        market_close="17:30", post_market_close="17:35",
        currency="EUR", degiro_exchange_id=195
    ),
    "LSE": MarketSession(
        name="London Stock Exchange",
        region=MarketRegion.EUROPE,
        timezone="Europe/London",
        pre_market_open="07:00", market_open="08:00",
        market_close="16:30", post_market_close="16:35",
        currency="GBP", degiro_exchange_id=196
    ),

    # ── AMERICAS ──
    "NYSE": MarketSession(
        name="New York Stock Exchange",
        region=MarketRegion.AMERICAS,
        timezone="America/New_York",
        pre_market_open="04:00", market_open="09:30",
        market_close="16:00", post_market_close="20:00",
        currency="USD", degiro_exchange_id=663
    ),
    "NASDAQ": MarketSession(
        name="NASDAQ",
        region=MarketRegion.AMERICAS,
        timezone="America/New_York",
        pre_market_open="04:00", market_open="09:30",
        market_close="16:00", post_market_close="20:00",
        currency="USD", degiro_exchange_id=663
    ),
    "TSX": MarketSession(
        name="Toronto Stock Exchange",
        region=MarketRegion.AMERICAS,
        timezone="America/Toronto",
        pre_market_open="07:00", market_open="09:30",
        market_close="16:00", post_market_close="17:00",
        currency="CAD", degiro_exchange_id=None
    ),

    # ── CRYPTO (24/7, no timezone constraints) ──
    "CRYPTO": MarketSession(
        name="Cryptocurrency Markets",
        region=MarketRegion.CRYPTO,
        timezone="UTC",
        pre_market_open="00:00", market_open="00:00",
        market_close="23:59", post_market_close="23:59",
        currency="USD", degiro_exchange_id=None
    ),
}


# ═══════════════════════════════════════════════════════════════════════════════
# WATCHLIST — Assets to monitor (expand as needed)
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class WatchlistConfig:
    """
    Define which assets the bot monitors.
    The bot will dynamically discover opportunities, but this is the seed universe.
    """
    # US mega-caps & high-momentum tech
    us_stocks: List[str] = field(default_factory=lambda: [
        "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AMD",
        "AVGO", "CRM", "NFLX", "ORCL", "PLTR", "SMCI", "ARM", "COIN",
        "MSTR", "IONQ", "RGTI", "RKLB", "SOFI", "HOOD", "AFRM",
    ])

    # European stocks
    eu_stocks: List[str] = field(default_factory=lambda: [
        "SAP.DE", "MC.PA", "OR.PA", "SIE.DE", "AIR.PA",
        "SAN.MC", "IBE.MC", "BBVA.MC", "ITX.MC", "REP.MC",
        "FER.MC", "MAP.MC", "ACS.MC", "TEF.MC",
        "LSEG.L", "AZN.L", "RIO.L", "SHEL.L",
        "NOVO-B.CO", "ASML.AS",
    ])

    # Asian stocks (tracked via ADRs or DeGiro access)
    asia_stocks: List[str] = field(default_factory=lambda: [
        "BABA", "TSM", "BIDU", "JD", "NIO", "XPEV", "LI", "PDD",
        "9984.T", "7203.T",  # SoftBank, Toyota
    ])

    # Cryptocurrencies (via DeGiro ETNs or direct)
    crypto_assets: List[str] = field(default_factory=lambda: [
        "BTC-USD", "ETH-USD", "SOL-USD", "AVAX-USD", "LINK-USD",
        "DOGE-USD", "XRP-USD", "ADA-USD", "DOT-USD",
        "NEAR-USD", "ARB-USD", "OP-USD", "SEI-USD",
        # MATIC-USD removed (migrated to POL), SUI-USD removed (delisted from yfinance)
    ])

    # ETFs for sector rotation, hedging, & commodities
    # ── NOTE: US-listed ETFs (SPY, QQQ, GLD, XLE, etc.) are BLOCKED for EU retail
    #    clients under MiFID II (no KID document). Using EU UCITS equivalents instead.
    #    All trade on LSE (London) or Xetra — fully accessible from Spain via IBKR.
    #    Run validate_ucits.py to confirm all tickers work in your local yfinance.
    etfs: List[str] = field(default_factory=lambda: [
        # ── EU UCITS index ETFs (LSE) ──
        "CSPX.L",   # iShares Core S&P 500 UCITS ETF — replaces SPY
        "EQQQ.L",   # Invesco NASDAQ-100 UCITS ETF — replaces QQQ
        "IITU.L",   # iShares S&P500 IT Sector UCITS — replaces XLK
        "IUFS.L",   # iShares S&P500 Financials UCITS — replaces XLF
        "IESU.L",   # iShares MSCI World Energy Sector — replaces XLE
        # ── Precious metals (UCITS/ETC) ──
        "IGLN.L",   # iShares Physical Gold ETC — replaces GLD
        "ISLN.L",   # iShares Physical Silver ETC — replaces SLV
        "PHPT.L",   # WisdomTree Physical Platinum — replaces PPLT
        # ── Crypto (EU-listed ETP) ──
        "BTCE.DE",  # ETC Group Physical Bitcoin (Xetra) — replaces IBIT
        "AETH.L",   # 21Shares Ethereum Staking ETP (LSE) — replaces ETHE
        # ── Strategic Materials & Commodities (UCITS) ──
        "URNU.L",   # Sprott Uranium Miners UCITS ETF — replaces URA/URNM
        "AUCO.L",   # iShares Copper Miners UCITS ETF — replaces COPX
        "BATT.L",   # iShares Global Clean Energy UCITS ETF — replaces LIT
        # ── Bonds (UCITS) ──
        "IDTL.L",   # iShares $ Treasury Bond 20+yr UCITS — replaces TLT
        # ── Agriculture & Energy commodities (ETC) ──
        "AIGA.L",   # iShares Diversified Commodity Swap UCITS — replaces DBA
        "CRUD.L",   # WisdomTree WTI Crude Oil ETC — replaces USO
    ])


# ═══════════════════════════════════════════════════════════════════════════════
# TECHNICAL ANALYSIS PARAMETERS
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class TechnicalConfig:
    """Parameters for all technical indicators."""

    # Moving Averages
    sma_periods: List[int] = field(default_factory=lambda: [10, 20, 50, 100, 200])
    ema_periods: List[int] = field(default_factory=lambda: [9, 12, 21, 26, 50, 200])

    # RSI
    rsi_period: int = 14
    rsi_overbought: float = 70.0
    rsi_oversold: float = 30.0
    rsi_extreme_overbought: float = 80.0
    rsi_extreme_oversold: float = 20.0

    # MACD
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9

    # Bollinger Bands
    bb_period: int = 20
    bb_std_dev: float = 2.0
    bb_squeeze_threshold: float = 0.04  # Width below this = squeeze

    # Volume
    volume_sma_period: int = 20
    volume_spike_multiplier: float = 2.0  # Volume > 2x avg = spike

    # ATR (Average True Range) for volatility
    atr_period: int = 14

    # Support/Resistance detection
    sr_lookback_periods: int = 120
    sr_touch_threshold: float = 0.02  # 2% tolerance for S/R zones
    sr_min_touches: int = 2

    # Fibonacci Retracement levels
    fib_levels: List[float] = field(default_factory=lambda: [
        0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0
    ])

    # Ichimoku Cloud
    ichimoku_tenkan: int = 9
    ichimoku_kijun: int = 26
    ichimoku_senkou_b: int = 52

    # Stochastic RSI
    stoch_rsi_period: int = 14
    stoch_rsi_k: int = 3
    stoch_rsi_d: int = 3

    # ADX (trend strength)
    adx_period: int = 14
    adx_strong_trend: float = 25.0

    # Williams %R
    williams_period: int = 14

    # OBV (On-Balance Volume) lookback
    obv_sma_period: int = 20

    # VWAP recalculation window
    vwap_anchor: str = "session"  # 'session', 'weekly', 'monthly'

    # Chart patterns detection sensitivity
    pattern_min_bars: int = 5
    pattern_max_bars: int = 50


# ═══════════════════════════════════════════════════════════════════════════════
# SENTIMENT ANALYSIS PARAMETERS
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class SentimentConfig:
    """Parameters for the multi-source sentiment engine."""

    # News sources to scrape/query
    news_sources: List[str] = field(default_factory=lambda: [
        "reuters", "bloomberg", "cnbc", "financial_times", "wsj",
        "seeking_alpha", "marketwatch", "investing_com", "yahoo_finance",
        "benzinga", "thefly", "barrons",
    ])

    # Social media sentiment sources
    reddit_subreddits: List[str] = field(default_factory=lambda: [
        "wallstreetbets", "stocks", "investing", "options",
        "cryptocurrency", "CryptoMarkets", "ethtrader",
        "StockMarket", "pennystocks", "Superstonk",
    ])

    # Sentiment scoring
    sentiment_weight_news: float = 0.45        # Trusted news sources (increased from 0.40)
    sentiment_weight_social: float = 0.10      # Social media (reduced — Reddit API limited)
    sentiment_weight_llm: float = 0.30         # LLM deep analysis (increased from 0.25)
    sentiment_weight_insider: float = 0.15     # Insider transactions / filings

    # Thresholds
    bullish_threshold: float = 0.60    # Score > 0.60 = bullish signal
    bearish_threshold: float = -0.60   # Score < -0.60 = bearish signal
    neutral_zone: tuple = (-0.30, 0.30)

    # Time decay for news relevance (hours)
    news_max_age_hours: int = 72
    news_half_life_hours: float = 12.0  # Sentiment impact halves every 12h

    # Minimum sources required for a valid sentiment read
    min_sources_required: int = 3

    # LLM analysis prompt template
    llm_analysis_model: str = "claude-haiku-4-5-20251001"  # Haiku: $1/$5 per MTok (5x cheaper than Sonnet)
    llm_max_tokens: int = 800  # Keep responses short to save cost

    # Earnings calendar lookahead (days)
    earnings_lookahead_days: int = 14
    earnings_blackout_before_days: int = 3   # No new entries 3d before earnings
    earnings_blackout_after_days: int = 1    # Wait 1d after for market reaction

    # Catalyst detection keywords
    catalyst_keywords: List[str] = field(default_factory=lambda: [
        "FDA approval", "earnings beat", "upgrade", "downgrade",
        "acquisition", "merger", "buyback", "dividend",
        "split", "IPO", "partnership", "contract win",
        "breakthrough", "recall", "investigation", "lawsuit",
        "guidance raised", "guidance lowered", "restructuring",
        "tariff", "regulation", "sanctions", "rate cut", "rate hike",
    ])


# ═══════════════════════════════════════════════════════════════════════════════
# RISK MANAGEMENT PARAMETERS
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class RiskConfig:
    """Risk management and position sizing parameters.
    
    PROFILE: MUY AGRESIVO — optimized for $1,000 starting capital.
    Larger positions, higher risk tolerance, fewer but bigger trades.
    """

    # Portfolio-level constraints
    max_portfolio_risk_pct: float = 0.40       # Max 40% of portfolio at risk
    max_single_position_pct: float = 0.35      # Max 35% per single position ($350 on $1k)
    max_sector_exposure_pct: float = 0.40      # Max 40% in one sector
    max_positions_per_sector: int = 2           # Max 2 open positions per sector

    # Sector map — used for correlation checks
    # Symbols not listed default to "other"
    sector_map: dict = field(default_factory=lambda: {
        # US Tech
        "AAPL":"tech","MSFT":"tech","NVDA":"tech","AMD":"tech","AVGO":"tech",
        "ARM":"tech","ORCL":"tech","CRM":"tech","SNOW":"tech","PLTR":"tech",
        # Quantum / Speculative Tech
        "IONQ":"quantum","RGTI":"quantum","RKLB":"quantum","ACHR":"quantum",
        # Ecommerce / Cloud
        "AMZN":"ecommerce","SHOP":"ecommerce","MELI":"ecommerce",
        # Social / Media
        "META":"social","NFLX":"social","SNAP":"social",
        # Finance
        "GS":"finance","JPM":"finance","V":"finance","MA":"finance",
        # Crypto
        "BTC-USD":"crypto","ETH-USD":"crypto","SOL-USD":"crypto",
        "AVAX-USD":"crypto","XRP-USD":"crypto","MSTR":"crypto",
        # Biotech
        "MRNA":"biotech","BNTX":"biotech",
        # Energy
        "CRUD.L":"energy","URNU.L":"energy",
        # Precious metals
        "IGLN.L":"metals_precious","ISLN.L":"metals_precious","PHPT.L":"metals_precious",
        # Industrial metals & materials
        "AUCO.L":"metals_industrial",
        # Nuclear / Uranium
        "URNU.L":"energy_nuclear",
        # Energy transition / batteries
        "BATT.L":"energy_transition",
        # Broad energy
        "IESU.L":"energy_broad","CRUD.L":"energy_broad",
        # Commodities
        "AIGA.L":"commodities",
        # Equity index ETFs
        "CSPX.L":"equity_index","EQQQ.L":"equity_index","IITU.L":"equity_index","IUFS.L":"equity_index",
        # Crypto ETP
        "BTCE.DE":"crypto","AETH.L":"crypto",
    })
    max_region_exposure_pct: float = 0.70      # Max 70% in one region
    max_correlated_positions: int = 4          # Allow correlated bets
    max_open_positions: int = 6                # Concentrated portfolio (6 max)
    min_cash_reserve_pct: float = 0.05         # Keep only 5% cash ($50 min)

    # ETF/commodity-specific settings
    # Each commodity sector stands alone — allow 1 position per commodity sector
    # (different from max_positions_per_sector which applies to stock sectors)
    etf_commodity_sectors: list = field(default_factory=lambda: [
        "metals_precious", "metals_industrial", "energy_nuclear",
        "energy_transition", "energy_broad", "commodities"
    ])
    etf_min_confidence: float = 0.38   # Slightly lower — macro signals are more reliable
    etf_macro_weight: float = 0.35     # Macro matters more for commodities

    # Per-trade risk
    max_risk_per_trade_pct: float = 0.08       # Risk max 8% per trade ($80 on $1k)
    default_stop_loss_pct: float = 0.07        # 7% trailing stop loss (base)
    tight_stop_loss_pct: float = 0.04          # 4% for high-volatility
    wide_stop_loss_pct: float = 0.12           # 12% for high-conviction plays

    # ── Adaptive stop loss by VIX ─────────────────────────────────────────────
    # Low VIX = tight market, 5% stop enough
    # High VIX = noisy market, need wider stop to avoid false triggers
    vix_stop_schedule: List[dict] = field(default_factory=lambda: [
        {"vix_below": 20, "stop_pct": 0.05},   # VIX<20: calm market, 5% stop
        {"vix_below": 30, "stop_pct": 0.07},   # VIX 20-30: normal, 7% stop
        {"vix_below": 99, "stop_pct": 0.10},   # VIX>30: volatile, 10% stop
    ])

    # ── Adaptive confidence threshold by VIX ─────────────────────────────────
    # High VIX = fewer opportunities, lower bar to trade
    # Low VIX = more opportunities, raise the bar for quality
    vix_confidence_schedule: List[dict] = field(default_factory=lambda: [
        {"vix_below": 20, "min_conf": 0.45},   # VIX<20: calm market, raise bar slightly
        {"vix_below": 30, "min_conf": 0.40},   # VIX 20-30: normal, 40% base
        {"vix_below": 99, "min_conf": 0.35},   # VIX>30: volatile, lower to 35%
    ])

    # Take-profit levels (less aggressive profit-taking — let winners run)
    take_profit_levels: List[dict] = field(default_factory=lambda: [
        {"pct": 0.10, "sell_fraction": 0.20},   # At +10%, sell 20%
        {"pct": 0.25, "sell_fraction": 0.25},   # At +25%, sell 25%
        {"pct": 0.50, "sell_fraction": 0.25},   # At +50%, sell 25%
        # Final 30% rides with trailing stop — unlimited upside
    ])

    # ── Progressive trailing stop schedule ───────────────────────────────────
    # Once unrealized gain hits threshold, tighten the trailing stop %
    trailing_schedule: List[dict] = field(default_factory=lambda: [
        {"gain_pct": 0.05, "trail_pct": 0.07},   # 0-5%: normal 7% trail
        {"gain_pct": 0.10, "trail_pct": 0.05},   # 5-10%: tighten to 5%
        {"gain_pct": 0.20, "trail_pct": 0.03},   # 10-20%: tighten to 3%
        {"gain_pct": 0.40, "trail_pct": 0.02},   # >20%: lock in with 2%
    ])

    # ── Dynamic TP multipliers (applied to base TP levels at runtime) ────────
    tp_multiplier_earnings_safe: float = 1.5   # ×1.5 if earnings >10d away (let run)
    tp_multiplier_whale_bull: float = 2.0      # ×2.0 if whale accumulating
    tp_multiplier_vix_high: float = 0.7        # ×0.7 if VIX>30 (take profits sooner)
    tp_multiplier_rsi_overbought: float = 0.6  # ×0.6 if RSI>75 (near exhaustion)

    # ── Whale divergence exit ─────────────────────────────────────────────────
    # If open position detects whale distributing, tighten trailing immediately
    whale_exit_trigger: float = -0.4           # whale_score below this = exit signal
    whale_exit_trail_pct: float = 0.03         # tighten trailing to 3% when triggered

    # ── Entry veto thresholds ─────────────────────────────────────────────────
    entry_veto_rsi_overbought: float = 68.0    # RSI above this = overbought
    entry_veto_whale_bearish: float = -0.3     # whale below this = distributing
    # If BOTH conditions met simultaneously → BUY is vetoed regardless of composite

    # ── Volume confirmation for BUY signals ──────────────────────────────────
    volume_confirm_multiplier: float = 1.2     # volume must be >1.2× 20d avg

    # ── Drawdown circuit breakers (wider to avoid premature stops) ───────────
    max_daily_drawdown_pct: float = 0.10       # Stop trading if -10% in a day
    max_weekly_drawdown_pct: float = 0.20      # Reduce exposure if -20% weekly
    max_monthly_drawdown_pct: float = 0.30     # Emergency mode if -30% monthly
    cooldown_after_breaker_minutes: int = 60   # 1h cooldown (faster recovery)

    # Position sizing method
    position_sizing_method: str = "kelly_modified"
    kelly_fraction: float = 0.75               # Use 75% of Kelly criterion (aggressive)

    # Volatility-adjusted sizing
    target_portfolio_volatility: float = 0.30  # Target 30% annual vol (high)
    vol_lookback_days: int = 20

    # Correlation monitoring
    correlation_threshold: float = 0.80        # Allow more correlation
    correlation_lookback_days: int = 45


# ═══════════════════════════════════════════════════════════════════════════════
# ANTI-AI STRATEGY PARAMETERS
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class AntiAIConfig:
    """
    Parameters for the counter-strategy against AI-driven trading.
    The key insight: millions of retail traders now use AI bots with similar
    logic (standard RSI/MACD thresholds, common support/resistance levels).
    We exploit this by acting AHEAD of the crowd.
    """

    # Entry/Exit offset margins
    # If standard AI would buy at RSI=30, we buy at RSI=33 (ahead of the crowd)
    rsi_entry_offset: float = 3.0              # Enter 3 RSI points before standard
    rsi_exit_offset: float = 3.0               # Exit 3 RSI points before standard

    # Support/Resistance anticipation
    sr_anticipation_pct: float = 0.015         # Enter 1.5% before S/R level
    sr_early_exit_pct: float = 0.01            # Exit 1% before S/R level

    # MACD crossover anticipation (bars)
    macd_anticipation_bars: int = 1            # Act 1 bar before signal cross

    # Volume front-running
    volume_anticipation_threshold: float = 1.5  # Act when volume reaches 1.5x (vs standard 2x)

    # Bollinger Band squeeze anticipation
    bb_squeeze_early_entry_pct: float = 0.005  # Enter 0.5% inside bands

    # Moving average crossover anticipation
    ma_cross_proximity_pct: float = 0.002      # Act when MAs within 0.2% of crossing

    # Time-based front-running (execute N minutes before common algo triggers)
    time_offset_minutes: int = 3               # Execute 3 min before round intervals

    # Contrarian AI signals
    enable_contrarian_on_crowding: bool = True  # Go contrarian when >70% AIs agree
    crowding_threshold: float = 0.70           # If estimated 70%+ are same direction

    # Liquidity analysis
    bid_ask_spread_max_pct: float = 0.005      # Max 0.5% spread to trade
    min_daily_volume: int = 100_000            # Min daily volume

    # Flash crash detection & exploitation
    flash_crash_threshold_pct: float = -0.05   # -5% in < 5 min
    flash_crash_recovery_buy: bool = True      # Buy flash crash dips


# ═══════════════════════════════════════════════════════════════════════════════
# CROSS-MARKET INTELLIGENCE PARAMETERS
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class CrossMarketConfig:
    """
    Parameters for cross-market, cross-timezone intelligence.
    This is our KEY differentiator: using Asia/Europe movements to predict US,
    and vice versa.
    """

    # Market flow direction (which markets lead which)
    lead_lag_pairs: List[dict] = field(default_factory=lambda: [
        # Asia leads Europe
        {"leader": "TSE", "follower": "XETRA", "correlation_window": 30, "lag_hours": 1},
        {"leader": "HKEX", "follower": "LSE", "correlation_window": 30, "lag_hours": 2},
        # Europe leads US
        {"leader": "XETRA", "follower": "NYSE", "correlation_window": 30, "lag_hours": 6},
        {"leader": "LSE", "follower": "NASDAQ", "correlation_window": 30, "lag_hours": 5},
        # US after-hours leads Asia next day
        {"leader": "NYSE", "follower": "TSE", "correlation_window": 30, "lag_hours": 14},
        # Crypto leads everything on weekends
        {"leader": "CRYPTO", "follower": "NYSE", "correlation_window": 14, "lag_hours": 0},
    ])

    # Futures & pre-market signals
    use_futures_signals: bool = True
    futures_symbols: List[str] = field(default_factory=lambda: [
        "ES=F",   # S&P 500 futures
        "NQ=F",   # NASDAQ futures
        "YM=F",   # Dow futures
        "RTY=F",  # Russell 2000 futures
        "GC=F",   # Gold futures
        "CL=F",   # Crude Oil futures
        "BTC=F",  # Bitcoin futures (CME)
    ])

    # VIX & fear indicators
    vix_symbol: str = "^VIX"
    vix_fear_threshold: float = 30.0       # VIX > 30 = high fear
    vix_complacency_threshold: float = 15.0 # VIX < 15 = complacency risk

    # Currency impact analysis
    track_currencies: List[str] = field(default_factory=lambda: [
        "EURUSD=X", "GBPUSD=X", "USDJPY=X", "USDCNY=X",
        "DXY",  # Dollar index
    ])

    # Bond yield monitoring
    track_bonds: List[str] = field(default_factory=lambda: [
        "^TNX",  # US 10Y yield
        "^TYX",  # US 30Y yield
        "^IRX",  # US 13W T-bill
    ])

    # Sector rotation detection window
    sector_rotation_lookback_days: int = 5

    # Pre-market gap analysis
    gap_significance_pct: float = 0.02   # Gaps > 2% are significant
    gap_fill_probability_threshold: float = 0.65


# ═══════════════════════════════════════════════════════════════════════════════
# SIGNAL GENERATION & SCORING
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class SignalConfig:
    """How individual signals combine into trade decisions."""

    # Component weights in final score
    weight_technical: float = 0.35
    weight_sentiment: float = 0.30    # raised: sentiment is very predictive
    weight_cross_market: float = 0.15  # lowered: don't let macro suppress individual signals
    weight_anti_ai: float = 0.10
    weight_fundamental: float = 0.10
    weight_whale: float = 0.10        # added: institutional flow is a strong signal

    # Minimum confidence to execute
    min_confidence_to_trade: float = 0.40      # 40% — calibrated to formula range
    min_confidence_high_risk: float = 0.60     # 60% for high-risk trades

    # Signal agreement requirement
    min_aligned_signals: int = 1               # Even 1 strong engine can trigger a trade

    # Time-in-force for signals
    signal_validity_minutes: int = 30          # Signals expire after 30 min
    signal_refresh_interval_seconds: int = 60  # Recalculate every 60 sec

    # Confirmation candle requirement
    require_confirmation_candle: bool = True
    confirmation_timeframe: str = "5m"         # Use 5-min candles for confirmation

    # Multi-timeframe alignment
    timeframes_to_check: List[str] = field(default_factory=lambda: [
        "5m", "15m", "1h", "4h", "1d"
    ])
    min_timeframe_alignment: int = 3           # At least 3 timeframes must align


# ═══════════════════════════════════════════════════════════════════════════════
# EXECUTION PARAMETERS
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class ExecutionConfig:
    """Order execution parameters — supports DeGiro and IBKR."""

    # ── BROKER SELECTION ──
    broker: str = "ibkr"                       # 'ibkr' or 'degiro'

    # ── IBKR Settings ──
    ibkr_host: str = "127.0.0.1"              # TWS/Gateway host
    ibkr_paper_port: int = 7497                # TWS Paper port
    ibkr_live_port: int = 7496                 # TWS Live port
    ibkr_gateway_paper_port: int = 4002        # IB Gateway Paper port
    ibkr_gateway_live_port: int = 4001         # IB Gateway Live port
    ibkr_client_id: int = 1                    # Unique client ID

    # Order types
    preferred_order_type: str = "LIMIT"
    limit_offset_pct: float = 0.001
    time_in_force: int = 1

    # Execution timing
    avoid_first_minutes: int = 5
    avoid_last_minutes: int = 5
    prefer_vwap_execution: bool = True

    # Slippage allowance
    max_slippage_pct: float = 0.003
    retry_on_rejection: bool = True
    max_retries: int = 3
    retry_delay_seconds: int = 5

    # Order monitoring
    check_order_status_interval: int = 10
    cancel_unfilled_after_minutes: int = 15

    # Dry run / Paper trading
    paper_trading: bool = True
    paper_initial_balance: float = 1000.0
    base_currency: str = "EUR"

    # Multi-currency (applies to both brokers)
    enable_autofx: bool = False
    prefer_same_currency_trades: bool = True

    # ── PROTECTED POSITIONS ──
    # Positions that ALREADY EXIST in your DeGiro account and MUST NOT be touched.
    # The bot will NEVER buy or sell these symbols, and will exclude their value
    # from its available capital calculations.
    # Format: {"SYMBOL": quantity}
    protected_positions: Dict[str, int] = field(default_factory=lambda: {
        "ASTS": 1330,   # 1330 shares of AST SpaceMobile — DO NOT TOUCH
    })

    # Logging
    log_all_decisions: bool = True
    log_rejected_signals: bool = True


# ═══════════════════════════════════════════════════════════════════════════════
# SCHEDULER PARAMETERS
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class SchedulerConfig:
    """Main loop and scheduling parameters."""

    # Main loop interval
    scan_interval_seconds: int = 30            # Full scan every 30 sec
    deep_analysis_interval_minutes: int = 15   # Deep analysis every 15 min
    sentiment_refresh_minutes: int = 5         # Sentiment every 5 min
    portfolio_rebalance_check_hours: int = 4   # Check rebalance every 4h

    # Health checks
    heartbeat_interval_seconds: int = 60
    max_consecutive_errors: int = 10
    error_cooldown_minutes: int = 5

    # Session management
    auto_reconnect: bool = True
    session_refresh_minutes: int = 10          # Refresh DeGiro session

    # Data retention
    keep_logs_days: int = 90
    keep_trade_history_days: int = 365
    keep_signal_history_days: int = 30


# ═══════════════════════════════════════════════════════════════════════════════
# MASTER CONFIGURATION
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class HydraConfig:
    """Master configuration aggregating all sub-configs."""
    credentials: DeGiroCredentials = field(default_factory=DeGiroCredentials)
    api_keys: APIKeys = field(default_factory=APIKeys)
    watchlist: WatchlistConfig = field(default_factory=WatchlistConfig)
    technical: TechnicalConfig = field(default_factory=TechnicalConfig)
    sentiment: SentimentConfig = field(default_factory=SentimentConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    anti_ai: AntiAIConfig = field(default_factory=AntiAIConfig)
    cross_market: CrossMarketConfig = field(default_factory=CrossMarketConfig)
    signals: SignalConfig = field(default_factory=SignalConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    scheduler: SchedulerConfig = field(default_factory=SchedulerConfig)

    # Bot identity
    bot_name: str = "HYDRA"
    bot_version: str = "1.0.0"
    user_timezone: str = "Europe/Madrid"

    def to_json(self) -> str:
        """Serialize config (excluding credentials)."""
        import dataclasses
        d = dataclasses.asdict(self)
        # Remove sensitive data
        d.pop("credentials", None)
        d.pop("api_keys", None)
        return json.dumps(d, indent=2, default=str)


# Singleton instance
config = HydraConfig()
