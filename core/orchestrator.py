"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Main Orchestrator                                                  ║
║  The Brain: Coordinates all engines, manages the trading loop               ║
╚══════════════════════════════════════════════════════════════════════════════╝

This is the main entry point for the Hydra Trading Bot.
It orchestrates all engines in a continuous loop:

  ┌──────────────────────────────────────────────────────────────────┐
  │  1. Market Data Fetch (prices, volume, order book)              │
  │  2. Cross-Market Intelligence (timezone signals, futures, VIX)  │
  │  3. Technical Analysis (15+ indicators per asset)               │
  │  4. Sentiment Analysis (news, social, LLM, insiders)           │
  │  5. Anti-AI Strategy (crowding detection, parameter offsets)    │
  │  6. Signal Generation (weighted combination of all engines)     │
  │  7. Risk Management (position sizing, stops, circuit breakers)  │
  │  8. Order Execution (DeGiro API or paper trading)               │
  │  9. Portfolio Monitoring (trailing stops, take profits)         │
  │  10. Loop back to step 1                                        │
  └──────────────────────────────────────────────────────────────────┘

Usage:
    python -m core.orchestrator               # Paper trading (default)
    python -m core.orchestrator --live         # Live trading (CAREFUL!)
    python -m core.orchestrator --backtest     # Historical backtest
"""

import sys
import os
import time
import json
import signal
import logging
import threading
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional

# ── FIX 1: Windows SSL certificate issue ──
# yfinance/curl can't find certificates. Point it to certifi's bundle.
import certifi
os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()
os.environ["CURL_CA_BUNDLE"] = certifi.where()

# ── FIX 2: Windows console Unicode issue ──
# Windows cmd uses cp1252 which can't display emojis. Force UTF-8.
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    os.environ["PYTHONIOENCODING"] = "utf-8"

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ── FIX 3: Load .env file so API keys are available ──
# MUST happen BEFORE importing config (which reads os.getenv at import time)
from dotenv import load_dotenv
load_dotenv()  # Reads .env file and sets environment variables

from config.settings import HydraConfig, config
from engines.technical_analysis import TechnicalAnalysisEngine
from engines.sentiment_engine import SentimentEngine
from engines.cross_market import CrossMarketEngine
from engines.anti_ai_strategy import AntiAIEngine
from engines.whale_detector import WhaleDetector
from engines.multi_timeframe import MultiTimeframeAnalyzer, EarningsCalendar
from engines.realtime_feed import FinnhubRealtime
from engines.ml_engine import MLEngine, TradeRecord
from engines.signal_generator import SignalGenerator, TradeAction
from engines.risk_manager import RiskManager, Position

# Broker selection — import the right executor
def _get_executor_class(broker_name: str):
    if broker_name == "ibkr":
        from execution.ibkr_executor import IBKRExecutor
        return IBKRExecutor
    else:
        from execution.degiro_executor import DeGiroExecutor
        return DeGiroExecutor

# ── Logging Setup ──
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    handlers=[
        logging.StreamHandler(stream=open(sys.stdout.fileno(), mode="w", encoding="utf-8", closefd=False)),
        logging.FileHandler("hydra_bot.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("hydra.orchestrator")

# ETF/Commodity Intelligence Engine
try:
    from engines.etf_commodity_engine import ETFCommodityEngine, ETF_PROFILE
    _ETF_ENGINE_AVAILABLE = True
except ImportError:
    _ETF_ENGINE_AVAILABLE = False
    ETF_PROFILE = {}

# Fundamentals Engine
try:
    from engines.fundamentals_engine import FundamentalsEngine
    _FUND_ENGINE_AVAILABLE = True
except ImportError:
    _FUND_ENGINE_AVAILABLE = False

# Level 2 / DOM Engine
try:
    from engines.level2_engine import Level2Engine
    _L2_ENGINE_AVAILABLE = True
except ImportError:
    _L2_ENGINE_AVAILABLE = False


# Volatility-adjusted stop loss per asset type
# High-vol assets (crypto proxies, speculative): wider stops
# Low-vol assets (large caps, defensive): tighter stops
VOLATILITY_STOP_MAP = {
    # Crypto & crypto proxies — high vol, needs wide stop
    "MSTR":     0.12,  "COIN":    0.12,  "HOOD":    0.10,
    "BTC-USD":  0.12,  "ETH-USD": 0.12,  "SOL-USD": 0.15,
    "AVAX-USD": 0.15,  "XRP-USD": 0.12,  "DOGE-USD":0.15,
    "NEAR-USD": 0.15,  "LINK-USD":0.12,  "ADA-USD": 0.12,
    "DOT-USD":  0.15,  "SEI-USD": 0.15,
    # Speculative / quantum tech
    "IONQ":     0.10,  "RGTI":    0.12,  "RKLB":    0.10,
    "ACHR":     0.12,  "AFRM":    0.10,  "SMCI":    0.12,
    # Growth tech — moderate vol
    "NVDA":     0.08,  "AMD":     0.08,  "PLTR":    0.10,
    "SHOP":     0.08,  "SNOW":    0.08,  "CRM":     0.07,
    # Large cap tech — lower vol
    "AAPL":     0.05,  "MSFT":    0.05,  "AMZN":    0.06,
    "GOOGL":    0.05,  "META":    0.05,  "AVGO":    0.06,
    "NFLX":     0.07,
    # EU stocks — moderate vol
    "ASML.AS":  0.07,  "SIE.DE":  0.06,  "SAP.DE":  0.06,
    "LSEG.L":   0.06,  "MAP.MC":  0.07,
    # ETFs — low vol
    "CSPX.L":   0.05,  "EQQQ.L":  0.05,  "IGLN.L":  0.07,
    "AUCO.L":   0.08,  "URNU.L":  0.10,  "BATT.L":  0.09,
}

def get_volatility_stop(symbol: str, vix: float = 20.0) -> float:
    """Return appropriate stop % for symbol, scaled by VIX."""
    base = VOLATILITY_STOP_MAP.get(symbol, 0.07)  # default 7%
    # Scale up by VIX: VIX=20 → base, VIX=30 → +20%, VIX=15 → -10%
    vix_multiplier = max(0.8, min(1.5, vix / 20.0))
    return min(0.20, base * vix_multiplier)

# Web Dashboard
try:
    from dashboard_web import start_dashboard_server, update_dashboard_data
    _WEB_DASH_AVAILABLE = True
except ImportError:
    _WEB_DASH_AVAILABLE = False

# Web Push — routed through dashboard_web directly
def _push(title: str, body: str, icon: str = "📊"):
    """Send alert to http://VPS:5000/push"""
    try:
        from dashboard_web import push_alert
        push_alert(title, body, icon)
    except Exception:
        pass

# Dashboard (optional — silently disabled if import fails)
try:
    from dashboard import update_dashboard as _update_dashboard
    _DASHBOARD_ENABLED = True
except ImportError:
    _DASHBOARD_ENABLED = False

# Silence yfinance HTTP 404 errors (ETFs/crypto don't have fundamentals data — not a problem)
logging.getLogger("yfinance").setLevel(logging.CRITICAL)


# ─────────────────────────────────────────────────────────────────────────────
# TELEGRAM ALERTS
# ─────────────────────────────────────────────────────────────────────────────
class TelegramNotifier:
    """Real-time trade alerts to your phone. Silent when no token configured."""

    def __init__(self, token: str, chat_id: str):
        self._token = token.strip()
        self._chat_id = chat_id.strip()
        self._enabled = bool(self._token and self._chat_id)
        if self._enabled:
            logger.info("📱 Telegram alerts: ENABLED")

    def _send(self, text: str) -> None:
        if not self._enabled:
            return
        try:
            import requests as _req
            _req.post(
                f"https://api.telegram.org/bot{self._token}/sendMessage",
                json={"chat_id": self._chat_id, "text": text, "parse_mode": "HTML"},
                timeout=5,
            )
        except Exception as e:
            logger.debug(f"Telegram error: {e}")

    def trade_opened(self, symbol, action, qty, price, conf):
        icon = "🟢" if "BUY" in str(action) else "🔴"
        self._send(f"{icon} <b>{action} {qty}× {symbol}</b>\n"
                   f"💰 <b>${price:.2f}</b>  🎯 {conf:.0%}")

    def trade_closed(self, symbol, reason, entry, exit_p, pnl_pct):
        icon = "✅" if pnl_pct > 0 else "🔴"
        self._send(f"{icon} <b>CLOSED {symbol}</b>\n"
                   f"${entry:.2f} → ${exit_p:.2f}  <b>{pnl_pct:+.1%}</b>\n{reason}")

    def whale_alert(self, symbol, score):
        self._send(f"🐋 <b>WHALE ALERT {symbol}</b>\n"
                   f"Distribution detected (score={score:.2f})\nTrailing tightened to 3%")

    def daily_summary(self, value, pnl, positions):
        icon = "📈" if pnl >= 0 else "📉"
        self._send(f"{icon} <b>Daily Summary</b>\n"
                   f"Portfolio <b>${value:,.2f}</b>  P&L <b>{pnl:+.2%}</b>  "
                   f"Positions {positions}")

    def circuit_breaker(self, reason):
        self._send(f"🚨 <b>CIRCUIT BREAKER</b>\n{reason}")



class HydraOrchestrator:
    """
    Main orchestrator that coordinates all trading engines.
    """

    def __init__(self, config: HydraConfig):
        self.cfg = config
        self.running = False

        # Initialize all engines
        logger.info("Initializing Hydra Trading Bot engines...")
        self.technical = TechnicalAnalysisEngine(config.technical)
        self.sentiment = SentimentEngine(config)
        self.cross_market = CrossMarketEngine(config)
        self.anti_ai = AntiAIEngine(config)
        self.signal_gen = SignalGenerator(config)
        self.whale = WhaleDetector()
        self.multi_tf = MultiTimeframeAnalyzer(self.technical)
        self.earnings = EarningsCalendar(config)
        self.realtime = FinnhubRealtime(config)
        self.ml = MLEngine()
        self.risk_mgr = RiskManager(config)
        ExecutorClass = _get_executor_class(config.execution.broker)
        self.executor = ExecutorClass(config)
        logger.info(f"   Broker: {config.execution.broker.upper()}")

        # State
        self.last_scan_time: Optional[datetime] = None
        self.last_deep_analysis: Optional[datetime] = None
        self.last_sentiment_refresh: Optional[datetime] = None
        self.active_signals: Dict[str, dict] = {}
        self.scan_count = 0
        self.trade_count = 0
        # Tracks last full re-evaluation during closed-market hours (every 10 min)
        self._last_premarket_eval: Optional[datetime] = None

        # Telegram alerts
        self.telegram = TelegramNotifier(
            token=config.api_keys.telegram_bot_token,
            chat_id=config.api_keys.telegram_chat_id,
        )

        # State persistence file
        self._state_file = "hydra_state.json"

        # Try to restore previous state
        self._load_state()

        # Market data cache
        self._price_cache: Dict[str, float] = {}
        self._price_source: Dict[str, str] = {}  # tracks data source per symbol
        self._current_vix: float = 20.0
        self._adaptive_stop_pct: float = 0.07

        # Dashboard signal log (last 50 signals for display)
        self._signals_log = []

        # ETF/Commodity engine
        self.etf_engine = ETFCommodityEngine() if _ETF_ENGINE_AVAILABLE else None
        self.fundamentals = FundamentalsEngine() if _FUND_ENGINE_AVAILABLE else None
        self.level2 = Level2Engine() if _L2_ENGINE_AVAILABLE else None

        # Cycle summary tracking — for the scan table printed each cycle
        self._cycle_summary: list = []

        # Post-stop cooldown: symbol → datetime when cooldown expires
        # Prevents whipsaw (sell by stop → rebuy same day at worse price)
        self._stop_cooldown: Dict[str, object] = {}
        self._stop_cooldown_hours: float = 24.0
        self._ohlcv_cache: Dict[str, object] = {}

        logger.info(f"✅ Hydra v{config.bot_version} initialized — "
                    f"{'PAPER' if config.execution.paper_trading else 'LIVE'} mode")

    # ─────────────────────────────────────────────────────────────────────────
    # STATE PERSISTENCE — Save & restore across restarts
    # ─────────────────────────────────────────────────────────────────────────

    def _save_state(self):
        """Save current bot state to JSON file. Called every cycle."""
        try:
            state = {
                "saved_at": datetime.now(timezone.utc).isoformat(),
                "scan_count": self.scan_count,
                "trade_count": self.trade_count,
                # FX rate — persisted so fallback on reconnect is accurate
                "eur_usd_rate": self.executor._eur_usd_rate,
                # Internal paper balances (only used in _use_internal_paper fallback mode)
                "paper_balance_eur": self.executor._paper_balance_eur,
                "paper_balance_usd": self.executor._paper_balance_usd,
                # Open positions (internal paper mode)
                "paper_positions": {
                    sym: {
                        "quantity": p["quantity"],
                        "avg_price": p["avg_price"],
                        "side": p.get("side", "long"),
                        "currency": p.get("currency", "USD"),
                    }
                    for sym, p in self.executor._paper_positions.items()
                },
                # Risk manager state — source of truth for IBKR mode
                "risk_positions": [
                    {
                        "symbol": p.symbol,
                        "entry_price": p.entry_price,
                        "current_price": p.current_price,
                        "quantity": p.quantity,
                        "side": p.side,
                        "entry_time": p.entry_time,
                        "stop_loss": p.stop_loss,
                        "highest_price": p.highest_price,
                        "trailing_stop": p.trailing_stop,
                        "sector": p.sector,
                        "region": p.region,
                    }
                    for p in self.risk_mgr.portfolio.positions
                ],
                "risk_cash": self.risk_mgr.portfolio.cash,
                "risk_total": self.risk_mgr.portfolio.total_value,
                "consecutive_losses": self.risk_mgr.consecutive_losses,
                # Order history (last 50)
                "order_history": self.executor.get_order_history(50),
            }
            with open(self._state_file, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2, default=str)
        except Exception as e:
            logger.error(f"Failed to save state: {e}")

    def _load_state(self):
        """Load previous bot state from JSON file if it exists."""
        try:
            if not os.path.exists(self._state_file):
                logger.info("No previous state found — starting fresh")
                return

            with open(self._state_file, "r", encoding="utf-8") as f:
                state = json.load(f)

            saved_at = state.get("saved_at", "unknown")
            logger.info(f"📂 Restoring state from {saved_at}")

            # Restore counters
            self.scan_count = state.get("scan_count", 0)
            self.trade_count = state.get("trade_count", 0)

            # Restore FX rate (best available until TWS overrides on connect)
            if "eur_usd_rate" in state and state["eur_usd_rate"] > 0:
                self.executor._eur_usd_rate = state["eur_usd_rate"]

            # Restore paper balances (only used in internal paper fallback mode)
            self.executor._paper_balance_eur = state.get("paper_balance_eur", self.cfg.execution.paper_initial_balance)
            self.executor._paper_balance_usd = state.get("paper_balance_usd", 0.0)

            # Restore paper positions
            self.executor._paper_positions = {}
            for sym, pdata in state.get("paper_positions", {}).items():
                self.executor._paper_positions[sym] = {
                    "quantity": pdata["quantity"],
                    "avg_price": pdata["avg_price"],
                    "side": pdata.get("side", "long"),
                    "currency": pdata.get("currency", "USD"),
                }

            # Restore risk manager positions
            self.risk_mgr.portfolio.positions = []
            for rp in state.get("risk_positions", []):
                pos = Position(
                    symbol=rp["symbol"],
                    entry_price=rp["entry_price"],
                    current_price=rp["current_price"],
                    quantity=rp["quantity"],
                    side=rp["side"],
                    entry_time=rp["entry_time"],
                    stop_loss=rp["stop_loss"],
                    highest_price=rp.get("highest_price", rp["entry_price"]),
                    trailing_stop=rp.get("trailing_stop"),
                    sector=rp.get("sector", "unknown"),
                    region=rp.get("region", "unknown"),
                    take_profit_levels=rp.get("take_profit_levels", []),
                )
                self._ensure_take_profit_levels(pos)
                self.risk_mgr.portfolio.positions.append(pos)

            self.risk_mgr.portfolio.cash = state.get("risk_cash", self.cfg.execution.paper_initial_balance)
            self.risk_mgr.portfolio.total_value = state.get("risk_total", self.cfg.execution.paper_initial_balance)
            self.risk_mgr.consecutive_losses = state.get("consecutive_losses", 0)

            n_pos = len(self.executor._paper_positions)
            eur = self.executor._paper_balance_eur
            usd = self.executor._paper_balance_usd
            logger.info(f"   Restored: €{eur:.2f} EUR + ${usd:.2f} USD | "
                       f"{n_pos} cached positions (TWS sync will override) | {self.trade_count} total trades")

        except Exception as e:
            logger.warning(f"Could not restore state: {e} — starting fresh")

    # ─────────────────────────────────────────────────────────────────────────
    # BROKER SYNC — Read real balances from TWS on startup
    # ─────────────────────────────────────────────────────────────────────────

    def _make_take_profit_levels(self, entry_price: float, side: str = "long",
                                  rsi: float = 50.0, whale_score: float = 0.0,
                                  days_to_earnings: int = 99,
                                  vix: float = 20.0) -> list:
        """
        Build DYNAMIC take_profit_levels based on market context.
        Multipliers adjust the base TP distance based on:
        - Earnings proximity (far = let it run more)
        - Whale behavior (accumulating = let it run; distributing = exit sooner)
        - VIX level (high volatility = take profits sooner)
        - RSI (overbought = target closer, might reverse)
        """
        r = self.cfg.risk
        multiplier = 1.0
        reasons = []

        if days_to_earnings > 10:
            m = getattr(r, 'tp_multiplier_earnings_safe', 1.5)
            multiplier *= m
            reasons.append(f"earnings safe ×{m}")
        if whale_score > 0.4:
            m = getattr(r, 'tp_multiplier_whale_bull', 2.0)
            multiplier *= m
            reasons.append(f"whale bull ×{m}")
        if vix > 30:
            m = getattr(r, 'tp_multiplier_vix_high', 0.7)
            multiplier *= m
            reasons.append(f"VIX high ×{m}")
        if rsi > 75:
            m = getattr(r, 'tp_multiplier_rsi_overbought', 0.6)
            multiplier *= m
            reasons.append(f"RSI overbought ×{m}")

        multiplier = max(0.5, min(3.0, multiplier))  # clamp 0.5×–3×
        if reasons:
            logger.debug(f"Dynamic TP multiplier={multiplier:.2f} ({', '.join(reasons)})")

        levels = []
        for tp_cfg in self.cfg.risk.take_profit_levels:
            adj_pct = tp_cfg["pct"] * multiplier
            if side == "long":
                tp_price = entry_price * (1 + adj_pct)
            else:
                tp_price = entry_price * (1 - adj_pct)
            levels.append({
                "pct": adj_pct,
                "price": tp_price,
                "sell_fraction": tp_cfg["sell_fraction"],
                "triggered": False,
            })
        return levels

    def _ensure_take_profit_levels(self, pos) -> None:
        """
        Ensure a Position has take_profit_levels assigned.
        Called after loading from JSON state or importing from TWS.
        Only assigns if empty — never overwrites levels already in progress.
        """
        if not pos.take_profit_levels:
            pos.take_profit_levels = self._make_take_profit_levels(
                pos.entry_price, pos.side
            )
            # If current price is already above entry (unrealized gain),
            # mark any already-passed TP levels as triggered so we don't
            # double-fire them.
            for tp in pos.take_profit_levels:
                if pos.side == "long" and pos.current_price >= tp["price"]:
                    tp["triggered"] = True
                elif pos.side == "short" and pos.current_price <= tp["price"]:
                    tp["triggered"] = True

    def _sync_from_broker(self):
        """
        Read LIVE cash (EUR + USD) and open positions directly from TWS/IBKR.
        Called once after successful connection — overrides any persisted state.

        This ensures the bot always starts from the true account reality:
        - Paper trading: reads the TWS paper account balances
        - Live trading: reads the real account balances
        - Fallback: if TWS data can't be read, keeps previous state with a warning

        Updates:
          - risk_mgr.portfolio.cash         (USD equivalent of tradeable cash)
          - risk_mgr.portfolio.total_value  (net liquidation value)
          - risk_mgr.portfolio.positions    (open positions matching TWS)
          - executor._eur_usd_rate          (live FX rate)
        """
        logger.info("📡 Syncing portfolio from TWS...")

        # ── Step 0: Cancel ALL stale orders before reading balances ──────
        # This ensures cash tied up in stale orders from previous sessions
        # is released BEFORE we read AvailableFunds from the account.
        logger.info("   🗑️  Clearing stale orders from previous sessions...")
        cancelled = self.executor.cancel_open_orders()
        if cancelled:
            logger.info(f"   Cleared {cancelled} stale orders — waiting for cash to settle...")
            import time; time.sleep(2)  # Brief wait for IBKR to update available funds

        data = self.executor.read_real_balances()

        if data["source"] == "fallback":
            logger.warning(
                "⚠️  Could not read live balances from TWS — "
                "keeping previous state. Check TWS connection."
            )
            return

        cash_eur = data["cash_eur"]
        cash_usd = data["cash_usd"]
        fx = data["eur_usd_rate"]
        net_liq = data["net_liquidation"]
        avail = data["available_funds"]
        live_positions = data["positions"]

        logger.info(f"   💰 TWS balance: €{cash_eur:,.2f} EUR  |  ${cash_usd:,.2f} USD")
        logger.info(f"   💱 EUR/USD rate: {fx:.4f}")
        logger.info(f"   📊 Net liquidation: {net_liq:,.2f}  |  Available: {avail:,.2f}")
        logger.info(f"   📋 Open positions in TWS: {len(live_positions)}")

        # ── 1. Update executor FX rate ─────────────────────────────────────
        self.executor._eur_usd_rate = fx

        # ── 2. Build tradeable cash in USD (bot's internal unit) ──────────
        # Protected positions (ASTS etc.) are excluded from tradeable capital.
        # We express everything in USD so the risk manager stays consistent.
        protected_value_usd = 0.0
        for sym, qty in self.cfg.execution.protected_positions.items():
            # Approximate protected value (we don't know current price here,
            # use a rough estimate — risk manager will refine on first cycle)
            pass  # Leave protected exclusion to risk_manager.evaluate_trade

        # Total cash in USD equivalent
        cash_usd_total = cash_usd + (cash_eur * fx)
        tradeable_cash = cash_usd_total  # full cash pool available to bot

        # ── 3. Sync open positions into risk manager ───────────────────────
        # Match TWS positions to risk manager's Position objects.
        # Strategy: keep any risk_mgr position that still exists in TWS
        # (with updated quantity), drop positions TWS no longer shows,
        # and add new TWS positions the risk manager doesn't know about.

        existing_symbols = {p.symbol for p in self.risk_mgr.portfolio.positions}
        tws_symbols = {p["symbol"] for p in live_positions}

        # Remove positions the risk manager tracks but TWS says are closed
        closed = existing_symbols - tws_symbols
        if closed:
            self.risk_mgr.portfolio.positions = [
                p for p in self.risk_mgr.portfolio.positions
                if p.symbol not in closed
            ]
            logger.info(f"   🔒 Removed {len(closed)} closed positions: {closed}")

        # Update quantities for existing positions
        for lp in live_positions:
            sym = lp["symbol"]
            existing = next(
                (p for p in self.risk_mgr.portfolio.positions if p.symbol == sym),
                None,
            )
            if existing:
                existing.quantity = lp["quantity"]
                existing.entry_price = lp["avg_cost"] or existing.entry_price
                self._ensure_take_profit_levels(existing)
                logger.info(
                    f"   ✏️  Updated {sym}: {lp['quantity']} @ "
                    f"{lp['currency']} {lp['avg_cost']:.4f}"
                )
            else:
                # TWS has a position the risk manager doesn't know about
                # (e.g. manually placed in TWS, or from a previous bot session)
                new_pos = Position(
                    symbol=sym,
                    entry_price=lp["avg_cost"],
                    current_price=lp["avg_cost"],
                    quantity=lp["quantity"],
                    side="long" if lp["quantity"] > 0 else "short",
                    entry_time=datetime.now(timezone.utc).isoformat(),
                    stop_loss=lp["avg_cost"] * (1 - self.cfg.risk.default_stop_loss_pct),
                )
                self._ensure_take_profit_levels(new_pos)
                self.risk_mgr.portfolio.positions.append(new_pos)
                logger.info(
                    f"   ➕ Added unknown position from TWS: {sym} "
                    f"{lp['quantity']} @ {lp['avg_cost']:.4f}"
                )

        # ── 4. Compute positions value in USD ─────────────────────────────
        # Use avg_cost * quantity as proxy (actual prices will update on scan)
        positions_value_usd = 0.0
        for lp in live_positions:
            val = abs(lp["quantity"]) * lp["avg_cost"]
            if lp["currency"] == "EUR":
                val *= fx
            positions_value_usd += val

        # ── 5. Set risk manager portfolio values ──────────────────────────
        total_value = tradeable_cash + positions_value_usd
        self.risk_mgr.portfolio.cash = tradeable_cash
        self.risk_mgr.portfolio.total_value = total_value

        # ── CRITICAL: sync executor paper balances from real TWS data ─────
        # The cash limit check in _ibkr_order uses _paper_balance_usd and
        # _paper_balance_eur. Without this sync, those values come from the
        # JSON state (often stale/wrong) and produce a wrong cash ceiling.
        # e.g. state shows €170 + $0 → limit = $190 → blocks all trades.
        self.executor._paper_balance_usd = cash_usd
        self.executor._paper_balance_eur = cash_eur

        # ── Reset drawdown baselines to real TWS value ────────────────────
        # Without this, daily_start_value stays at $1000 (paper_initial_balance)
        # causing false circuit breaker triggers when real value differs from $1000.
        self.risk_mgr.daily_start_value = total_value
        self.risk_mgr.weekly_start_value = total_value
        self.risk_mgr.monthly_start_value = total_value

        # ── 6. Mirror into executor paper balance fields ───────────────────
        # These are used by the cash pre-check in _ibkr_order and _pending_order_value
        self.executor._paper_balance_eur = cash_eur
        self.executor._paper_balance_usd = cash_usd
        # Reset pending tracker — we just synced fresh from TWS
        self.executor._pending_order_value = 0.0

        logger.info(
            f"   ✅ Portfolio synced: "
            f"${tradeable_cash:,.2f} cash + "
            f"${positions_value_usd:,.2f} positions = "
            f"${total_value:,.2f} total"
        )
        logger.info(
            f"   {'PAPER' if self.cfg.execution.paper_trading else '🔴 LIVE'} "
            f"account ready — {len(live_positions)} open position(s)"
        )

        # ── VIX-adaptive stop recalibration ──────────────────────────────────
        # Positions imported from TWS have stops set at purchase time.
        # With VIX>25 those stops are too tight — normal noise triggers them.
        # Recalculate using current VIX on every startup. Only WIDENS stops.
        try:
            import yfinance as _yf
            _vix_h = _yf.Ticker("^VIX").history(period="2d", interval="1d")
            _vix_now = float(_vix_h["Close"].iloc[-1]) if len(_vix_h) > 0 else 20.0
        except Exception:
            _vix_now = 20.0

        _vix_sched = getattr(self.cfg.risk, 'vix_stop_schedule', [
            {"vix_below": 20, "stop_pct": 0.05},
            {"vix_below": 30, "stop_pct": 0.07},
            {"vix_below": 99, "stop_pct": 0.10},
        ])
        _recal_pct = 0.07
        for _tier in _vix_sched:
            if _vix_now < _tier["vix_below"]:
                _recal_pct = _tier["stop_pct"]
                break

        _recal_n = 0
        for _pos in self.risk_mgr.portfolio.positions:
            # Use per-asset volatility stop instead of flat VIX tier
            _asset_stop = get_volatility_stop(_pos.symbol, _vix_now)
            _new_stop = _pos.entry_price * (1 - _asset_stop)
            if _pos.stop_loss is None or _new_stop > _pos.stop_loss:
                _pos.stop_loss = _new_stop
                if _pos.trailing_stop is None or _new_stop > _pos.trailing_stop:
                    _pos.trailing_stop = _new_stop
                _recal_n += 1

        if _recal_n > 0:
            logger.info(f"   📐 VIX={_vix_now:.1f} → stops recalibrated "
                       f"to {_recal_pct:.0%} on {_recal_n} position(s)")

    # ─────────────────────────────────────────────────────────────────────────
    # MARKET DATA
    # ─────────────────────────────────────────────────────────────────────────

    def fetch_market_data(self, symbol: str, period: str = "3mo",
                          interval: str = "1d") -> Optional[object]:
        """
        Fetch OHLCV data for a symbol using yfinance.
        Cache-first: reuses data fetched in the last 5 minutes to reduce
        yfinance rate limiting (72 symbols × 1 req/symbol = throttled quickly).
        """
        import time

        # ── Cache check: reuse recent data (5 min TTL for daily bars) ─────
        cache_key = f"{symbol}_{period}_{interval}"
        if cache_key in self._ohlcv_cache:
            cached = self._ohlcv_cache[cache_key]
            if isinstance(cached, tuple):
                df, fetched_at = cached
                if time.time() - fetched_at < 300:  # 5 min TTL
                    return df

        try:
            import yfinance as yf
            ticker = yf.Ticker(symbol)
            df = ticker.history(period=period, interval=interval)
            if df is None or df.empty:
                return None

            # ── Normalize column names safely ─────────────────────────────
            # yfinance sometimes returns MultiIndex columns (e.g. ('Close','AAPL'))
            new_cols = []
            for c in df.columns:
                if isinstance(c, tuple):
                    new_cols.append(c[0].lower() if c[0] else str(c).lower())
                elif c is None:
                    new_cols.append("unknown")
                else:
                    new_cols.append(str(c).lower())
            df.columns = new_cols

            df = df.drop(columns=["stock splits", "dividends", "capital gains"],
                         errors="ignore")

            if "close" not in df.columns:
                logger.debug(f"No 'close' column for {symbol} — cols: {list(df.columns)}")
                return None

            # Store in cache with timestamp
            self._ohlcv_cache[cache_key] = (df, time.time())
            self._ohlcv_cache[symbol] = df  # legacy key for other code
            self._price_cache[symbol] = float(df["close"].iloc[-1])
            return df

        except Exception as e:
            logger.debug(f"Data fetch failed for {symbol}: {e}")
            return None

    def fetch_current_price(self, symbol: str) -> Optional[float]:
        """
        Get current price with smart fallback chain:
        1. Finnhub WebSocket (real-time, ~0s delay) — already connected
        2. IBKR executor live price if available
        3. yfinance (15min delay) — last resort
        4. Cache
        """
        # ── Priority 1: Finnhub WebSocket — real-time, already running ──────
        # realtime_feed._last_prices is updated continuously by the WS thread
        try:
            rt_price = self.realtime._last_prices.get(symbol)
            if rt_price and rt_price > 0:
                self._price_cache[symbol] = float(rt_price)
                self._price_source[symbol] = "finnhub_rt"
                return float(rt_price)
        except Exception:
            pass

        # ── Priority 2: IBKR ticker snapshot (if executor connected) ─────────
        try:
            if (hasattr(self.executor, '_ib') and self.executor._ib
                    and self.executor._ib.isConnected()):
                from ib_async import Stock, Forex
                contract = self.executor._make_contract(symbol)
                ticker = self.executor._ib.ticker(contract)
                if ticker and ticker.last and ticker.last > 0:
                    self._price_cache[symbol] = float(ticker.last)
                    self._price_source[symbol] = "ibkr_live"
                    return float(ticker.last)
                if ticker and ticker.close and ticker.close > 0:
                    self._price_cache[symbol] = float(ticker.close)
                    self._price_source[symbol] = "ibkr_close"
                    return float(ticker.close)
        except Exception:
            pass

        # ── Priority 3: yfinance (15min delay, last resort) ──────────────────
        try:
            import yfinance as yf
            ticker = yf.Ticker(symbol)
            info = ticker.fast_info
            price = getattr(info, 'last_price', None) or getattr(info, 'previous_close', None)
            if price:
                self._price_cache[symbol] = float(price)
                self._price_source[symbol] = "yfinance_delayed"
                return float(price)
        except Exception:
            pass

        # ── Priority 4: stale cache ───────────────────────────────────────────
        return self._price_cache.get(symbol)

    # ─────────────────────────────────────────────────────────────────────────
    # MAIN SCAN CYCLE
    # ─────────────────────────────────────────────────────────────────────────

    def _is_any_market_open(self) -> tuple:
        """
        Check if any relevant market is currently in regular trading hours.
        Returns (any_open: bool, open_markets: list[str])
        """
        import pytz
        from config.settings import MARKET_SESSIONS, MarketRegion

        now_utc = datetime.now(timezone.utc)
        open_markets = []

        for market_id, session in MARKET_SESSIONS.items():
            try:
                tz = pytz.timezone(session.timezone)
                local_time = now_utc.astimezone(tz)
                t = local_time.strftime("%H:%M")
                if session.market_open <= t <= session.market_close:
                    open_markets.append(market_id)
            except Exception:
                pass

        # Crypto is always open 24/7
        for market_id, session in MARKET_SESSIONS.items():
            if (hasattr(session, 'region')
                    and session.region == MarketRegion.CRYPTO
                    and market_id not in open_markets):
                open_markets.append(market_id)

        return bool(open_markets), open_markets

    def run_scan_cycle(self):
        """
        Run one complete scan cycle across all watchlist assets.

        Order management strategy:
        - START of every cycle: cancel ALL pending orders unconditionally.
          This guarantees IBKR never accumulates stale orders across cycles.
        - Market OPEN: place up to 5 new orders (aggressive mode).
        - Market CLOSED: place up to 1 pre-market order per symbol (best signal only).
          This prevents the TWS order history from filling with duplicates.
        - One set of orders per cycle, always fresh.
        """
        self.scan_count += 1
        cycle_start = time.time()
        logger.info(f"═══ Scan Cycle #{self.scan_count} ═══")

        # ── Market hours check ────────────────────────────────────────────
        market_open, open_markets = self._is_any_market_open()
        self._market_open = market_open  # used by _execute_signal

        # ── Adaptive parameters by VIX level ─────────────────────────────────
        vix_value = 20.0  # default
        try:
            vix_df = self.fetch_market_data("^VIX", period="2d", interval="1d")
            if vix_df is not None and not vix_df.empty:
                vix_value = float(vix_df["close"].iloc[-1])
        except Exception:
            pass
        self._current_vix = vix_value

        # Adaptive stop loss
        stop_pct = self.cfg.risk.default_stop_loss_pct
        for tier in getattr(self.cfg.risk, 'vix_stop_schedule', []):
            if vix_value < tier['vix_below']:
                stop_pct = tier['stop_pct']
                break
        self._adaptive_stop_pct = stop_pct

        # Adaptive confidence threshold
        min_conf = self.cfg.signals.min_confidence_to_trade
        for tier in getattr(self.cfg.risk, 'vix_confidence_schedule', []):
            if vix_value < tier['vix_below']:
                min_conf = tier['min_conf']
                break
        self.cfg.signals.min_confidence_to_trade = min_conf

        logger.debug(f"📊 VIX={vix_value:.1f} → stop={stop_pct:.0%} conf_threshold={min_conf:.0%}")

        # ── Check pending fills first (before any cancellation) ──────────
        self._process_pending_fills()

        # ── When market CLOSED and we have queued orders: don't touch them ─
        # Orders queued as DAY orders need to survive until NYSE opens at
        # 14:30 Madrid. Cancelling every 30s means they never reach market open.
        # Strategy: if orders are already queued for the next open, skip
        # cancel+replace and just monitor. Only re-evaluate if no orders queued.
        has_queued_orders = (
            hasattr(self.executor, '_pending_fills')
            and bool(self.executor._pending_fills)
        )

        PREMARKET_REFRESH_SECONDS = 600  # Re-evaluate every 10 minutes when closed

        if not market_open and has_queued_orders:
            now_dt = datetime.now(timezone.utc)
            seconds_since_eval = (
                (now_dt - self._last_premarket_eval).total_seconds()
                if self._last_premarket_eval else PREMARKET_REFRESH_SECONDS + 1
            )
            symbols_queued = [v['symbol'] for v in self.executor._pending_fills.values()]

            if seconds_since_eval < PREMARKET_REFRESH_SECONDS:
                # Not time to re-evaluate yet — keep existing orders
                logger.info(
                    f"🌙 Markets closed — {len(symbols_queued)} orders queued "
                    f"({', '.join(symbols_queued)}) — "
                    f"next refresh in {int(PREMARKET_REFRESH_SECONDS - seconds_since_eval)}s"
                )
                self._monitor_positions()
                self._active_sell_check()  # B2-2: active bearish exit for open positions
                cycle_time = time.time() - cycle_start
                logger.info(f"═══ Cycle #{self.scan_count} complete ({cycle_time:.1f}s) ═══\n")
                self._save_state()
                return
            else:
                # Time to re-evaluate — cancel existing orders and re-analyse
                logger.info(
                    f"🌙 Markets closed — 10min refresh: re-evaluating signals "
                    f"(current queue: {', '.join(symbols_queued)})"
                )
                # Cancel current queued orders so we can replace with fresh ones
                if hasattr(self.executor, '_current_cycle_order_ids'):
                    self.executor._current_cycle_order_ids = set()
                if hasattr(self.executor, '_protected_order_ids'):
                    self.executor._protected_order_ids = {}
                if hasattr(self.executor, '_pending_order_value'):
                    self.executor._pending_order_value = 0.0
                if hasattr(self.executor, '_pending_fills'):
                    self.executor._pending_fills = {}
                self.executor.cancel_open_orders(market_is_open=False)
                self._last_premarket_eval = now_dt
                # Fall through to full scan below

        # ── Reset tracking state FIRST, then cancel stale orders ─────────
        # _current_cycle_order_ids must be cleared BEFORE cancel runs so
        # previous-cycle orders aren't mistakenly treated as "current".
        if hasattr(self.executor, '_current_cycle_order_ids'):
            self.executor._current_cycle_order_ids = set()
        if hasattr(self.executor, '_protected_order_ids'):
            self.executor._protected_order_ids = {}
        if hasattr(self.executor, '_pending_order_value'):
            self.executor._pending_order_value = 0.0

        # Cancel stale orders (market open: inactive only; closed: all)
        if hasattr(self.executor, 'cancel_open_orders'):
            self.executor.cancel_open_orders(market_is_open=market_open)

        max_orders_this_cycle = 5 if market_open else 1

        # ── VIX Bear-Market Guard (CRITICAL FIX v52) ─────────────────────────
        # VIX 28-35: mercado bajista moderado → modo defensivo
        #   • Máximo 1 posición nueva por ciclo (no 5)
        #   • Reducir size al 50% en _execute_signal
        # VIX >35: bloqueo total ya en risk_manager
        _vix_now = getattr(self, '_current_vix', 20.0)
        _vix_bear_mode = False
        if 28 <= _vix_now < 35:
            max_orders_this_cycle = min(max_orders_this_cycle, 1)
            _vix_bear_mode = True
            logger.info(f"🛡️  VIX={_vix_now:.0f} — Bear guard: max 1 new position, size ×0.5")
            _push(f"⚠️ VIX {_vix_now:.0f} — Bear Guard", "Max 1 posición, size ×0.5 activado", "⚠️")
        elif _vix_now >= 35:
            max_orders_this_cycle = 0  # Full block — already handled by risk_mgr but double-safe
            logger.info(f"⛔  VIX={_vix_now:.0f} — Full block: no new positions")
        self._vix_bear_mode = _vix_bear_mode
        if not market_open:
            self._last_premarket_eval = datetime.now(timezone.utc)
            logger.info("🌙 Markets closed — queuing best 1 pre-market order (refreshes every 10 min)")

        # 1. Cross-market intelligence (global context first)
        cm_result = self._run_cross_market_scan()
        if cm_result:
            self._last_regime = getattr(cm_result, 'regime', getattr(cm_result, 'market_regime', 'unknown'))

        # 1b. Process real-time alerts from WebSocket feed
        rt_alerts = self.realtime.get_pending_alerts()
        rt_boost: Dict[str, float] = {}  # symbol -> sentiment boost from live alerts
        if rt_alerts:
            news_alerts = [a for a in rt_alerts if a.alert_type == "news"]
            price_alerts = [a for a in rt_alerts if a.alert_type in ("price_spike", "price_drop")]
            if news_alerts:
                logger.info(f"  📡 {len(news_alerts)} live news alerts, {len(price_alerts)} price alerts")
            for alert in rt_alerts:
                # Accumulate sentiment boost per symbol from real-time data
                if alert.symbol not in rt_boost:
                    rt_boost[alert.symbol] = 0.0
                rt_boost[alert.symbol] += alert.sentiment_hint * alert.urgency * 0.3

        # 2. Build combined watchlist
        all_symbols = self._get_active_watchlist()
        self._current_scan_symbols = all_symbols
        self._rt_boost = rt_boost  # Pass realtime alerts to _analyze_symbol
        logger.info(f"Scanning {len(all_symbols)} symbols...")

        # 3. Analyze each symbol
        all_signals = []
        rejected_count = 0
        no_data_count = 0
        _no_data_symbols = []  # track which symbols had no data for summary

        for symbol in all_symbols:
            try:
                signal = self._analyze_symbol(symbol, cm_result)
                if signal is None:
                    no_data_count += 1
                    _no_data_symbols.append(symbol)
                    continue

                # ── Determine category for summary table ─────────────────────
                _is_crypto = any(symbol.endswith(s) for s in ["-USD","-EUR","-BTC"])
                _is_etf    = symbol in ETF_PROFILE
                _is_eu     = any(symbol.endswith(s) for s in [".L",".DE",".MC",".PA",".AS",".CO",".T"])
                _cat = ("Crypto" if _is_crypto else
                        "ETF/Macro" if _is_etf else
                        "EU Stock" if _is_eu else "US Stock")

                # Detect what data was available
                _has_news = abs(getattr(signal, 'sentiment_score', 0) or 0) > 0.05
                _has_fund = any("P/E" in (r or "") or "growth" in (r or "").lower()
                                for r in (signal.reasons or []))
                _data_src = ("news+fund" if _has_news and _has_fund else
                             "news"      if _has_news else
                             "tech_only")

                if signal.action == TradeAction.NO_ACTION:
                    rejected_count += 1
                else:
                    all_signals.append(signal)
                    logger.info(f"  >> {symbol}: {signal.action.value} "
                              f"(tech={signal.technical_score:+.2f}, sent={signal.sentiment_score:+.2f}, "
                              f"conf={signal.confidence:.0%}, horizon={signal.time_horizon})")

                    # Detect fundamental score from reasons (📊 prefix added by fund engine)
                    _fund_score = 0.0
                    for _r in (signal.reasons or []):
                        if _r and ("📊" in _r or "P/E" in _r or "growth" in _r.lower() or "PEG" in _r):
                            _fund_score = 0.15
                            _has_fund = True
                            break

                    # For SELL signals, check if we actually hold the symbol
                    _held = any(p.symbol == symbol
                               for p in self.risk_mgr.portfolio.positions)
                    _action_display = signal.action.value
                    if signal.action.value in ("SELL","STRONG_SELL") and not _held:
                        _action_display = "SELL(no pos)"  # Mark clearly in table

                    # Add every actionable signal to cycle summary
                    self._cycle_summary.append({
                        "symbol": symbol, "cat": _cat,
                        "action": _action_display,
                        "conf": signal.confidence,
                        "tech": signal.technical_score or 0,
                        "sent": signal.sentiment_score or 0,
                        "fund": _fund_score,
                        "data": ("news+fund" if _has_news and _has_fund else
                                 "news"      if _has_news else
                                 "fund"      if _has_fund else "tech_only"),
                        "reason": (signal.reasons[0] if signal.reasons else "")[:45],
                    })

            except Exception as e:
                logger.error(f"Error analyzing {symbol}: {e}")
                continue

        logger.info(f"Result: {len(all_signals)} actionable / {rejected_count} skipped / {no_data_count} no data")
        if _no_data_symbols:
            # Log the no_data symbols at DEBUG so we can diagnose without cluttering INFO
            logger.debug(f"No data symbols: {', '.join(_no_data_symbols)}")

        # 4. Filter and rank signals
        actionable = self.signal_gen.filter_signals(all_signals)

        if actionable:
            logger.info(f"📊 Found {len(actionable)} actionable signals:")
            for sig in actionable[:5]:
                logger.info(f"  → {sig.symbol}: {sig.action.value} "
                          f"(conf={sig.confidence:.0%}, size={sig.position_size_pct:.2%})")
                self._signals_log.append({
                    "action": sig.action.value,
                    "symbol": sig.symbol,
                    "conf": sig.confidence,
                    "status": "actionable",
                    "reason": " | ".join(sig.reasons[:2]) if sig.reasons else "",
                    "time": datetime.now(timezone.utc).strftime("%H:%M"),
                })
            self._signals_log = self._signals_log[-50:]  # Keep last 50

        # ── Portfolio rotation ────────────────────────────────────────────────
        # Rules for rotation (all must be true):
        # 1. Cash below reserve threshold
        # 2. Signal confidence >= 55%
        # 3. Market must be OPEN — no rotation when closed to avoid:
        #    - Selling stocks at night to buy crypto (unfair comparison)
        #    - Removing positions before they have chance to execute
        # 4. Target symbol must trade in an OPEN market right now
        _, open_mkts = self._is_any_market_open()
        nyse_open = any(m in open_mkts for m in ["NYSE", "NASDAQ"])

        if actionable and market_open and nyse_open:
            cash_pct = self.risk_mgr.portfolio.cash / max(self.risk_mgr.portfolio.total_value, 1)
            reserve_pct = getattr(self.cfg.risk, 'min_cash_reserve_pct', 0.05)
            max_pos = self.cfg.risk.max_open_positions
            n_pos = len(self.risk_mgr.portfolio.positions)

            # Trigger rotation in TWO cases:
            # 1. Cash too low (< reserve) — classic rotation
            # 2. Portfolio full (6/6) AND best signal is meaningfully better than worst position
            portfolio_full = (n_pos >= max_pos)
            cash_low = (cash_pct < reserve_pct)

            if (cash_low or portfolio_full) and n_pos > 0:
                best = actionable[0]
                if best and best.confidence >= 0.55 and best.action.value in ("BUY", "STRONG_BUY"):
                    logger.debug(f"Rotation check: cash={cash_pct:.1%} < reserve={reserve_pct:.1%}, "
                                f"best={best.symbol} conf={best.confidence:.0%}")
                    def _calc_pnl(p):
                        """Calculate pnl_pct directly — pnl_pct attr may be None for TWS-imported positions."""
                        if p.entry_price and p.entry_price > 0 and p.current_price and p.current_price > 0:
                            return (p.current_price - p.entry_price) / p.entry_price
                        return p.pnl_pct or 0.0

                    # Symbols with active BUY signals this cycle — never rotate these out
                    buy_signal_symbols = {
                        s.symbol for s in actionable
                        if s.action.value in ("BUY", "STRONG_BUY")
                    }

                    candidates = [
                        p for p in self.risk_mgr.portfolio.positions
                        if p.symbol not in self._stop_cooldown
                        and p.symbol not in buy_signal_symbols  # KEY FIX: never sell if BUY signal active
                        and p.current_price and p.current_price > 0
                    ]
                    if candidates:
                        weakest = min(candidates, key=_calc_pnl)
                        weakest_pnl = _calc_pnl(weakest)
                        # Portfolio full: require bigger gap — best signal must be 10%+ better confidence
                        min_pnl_threshold = 0.02
                        if portfolio_full and not cash_low:
                            # Stricter: only rotate if weakest is clearly losing AND signal is strong
                            min_pnl_threshold = -0.01  # Only rotate out of actual losses
                            if best.confidence < 0.60:  # Need stronger signal to justify rotation
                                weakest = None
                        if weakest and weakest_pnl < min_pnl_threshold:
                            logger.info(f"🔄 Rotation: selling {weakest.symbol} "
                                       f"({weakest_pnl:+.1%}) → funding {best.symbol} "
                                       f"(conf={best.confidence:.0%})")
                            try:
                                sell_r = self.executor.execute_sell(
                                    symbol=weakest.symbol,
                                    quantity=int(weakest.quantity),
                                    price=weakest.current_price,
                                    order_type="MARKET",
                                )
                                if sell_r.success:
                                    freed = weakest.current_price * weakest.quantity
                                    pnl_pct = _calc_pnl(weakest)
                                    # Only remove from portfolio if order is FILLED (not just Submitted)
                                    # If PreSubmitted/Submitted (market closed), position stays until fill confirmed
                                    if getattr(sell_r, 'is_filled', False):
                                        self.risk_mgr.portfolio.cash += freed
                                        self.risk_mgr.portfolio.positions.remove(weakest)
                                        self.telegram.trade_closed(
                                            weakest.symbol, "portfolio_rotation",
                                            weakest.entry_price, weakest.current_price, pnl_pct
                                        )
                                        logger.info(f"🔄 Rotated out {weakest.symbol} "
                                                   f"(${freed:.0f} freed, PnL {pnl_pct:+.1%})")
                                    else:
                                        # Order queued (market closed) — mark pending, don't remove yet
                                        logger.info(f"🔄 Rotation QUEUED: {weakest.symbol} sell "
                                                   f"pending market open — position kept until fill")
                            except Exception as e:
                                logger.error(f"Rotation failed: {e}")

        # 5. Execute top signals (risk manager gates each one)
        # Market open → up to 5 orders. Market closed → max 1 queued order.
        executed = 0
        for signal in actionable[:max_orders_this_cycle]:
            self._execute_signal(signal)
            executed += 1

        # 6. Monitor existing positions
        self._monitor_positions()
        self._active_sell_check()  # B2-2: active bearish exit

        # ── Cycle Summary Table (printed BEFORE cycle complete log) ─────────
        self._print_cycle_summary()
        self._cycle_summary = []  # Reset for next cycle

        cycle_time = time.time() - cycle_start
        logger.info(f"═══ Cycle #{self.scan_count} complete ({cycle_time:.1f}s) ═══\n")

        # Save state to disk (survives restarts)
        self._save_state()

    def _get_active_watchlist(self) -> List[str]:
        """Get the active watchlist — scan EVERYTHING for maximum opportunity detection."""
        wl = self.cfg.watchlist
        symbols = []

        active_markets = self.cross_market.get_active_markets()

        # ALWAYS include ALL crypto (24/7 markets)
        symbols.extend(wl.crypto_assets)

        # Include ALL stocks from open markets
        if any(m in active_markets for m in ["NYSE", "NASDAQ"]):
            symbols.extend(wl.us_stocks)
            symbols.extend(wl.etfs)

        if any(m in active_markets for m in ["XETRA", "EPA", "AMS", "BME", "LSE"]):
            symbols.extend(wl.eu_stocks)

        if any(m in active_markets for m in ["TSE", "HKEX", "ASX"]):
            symbols.extend(wl.asia_stocks)

        # If no stock market is open, still scan US + EU for pre-market signals
        stock_markets_open = any(m in active_markets for m in
            ["NYSE", "NASDAQ", "XETRA", "EPA", "AMS", "BME", "LSE", "TSE", "HKEX"])
        if not stock_markets_open:
            symbols.extend(wl.us_stocks)
            symbols.extend(wl.eu_stocks)

        return [
            s for s in set(symbols)
            if s.upper().split(".")[0] not in
               {p.upper() for p in self.cfg.execution.protected_positions}
        ]

    def _run_cross_market_scan(self):
        """Run cross-market intelligence scan."""
        try:
            # Fetch VIX
            vix_price = self.fetch_current_price("^VIX") or 20.0

            # Fetch futures (ES=F, NQ=F, GC=F, CL=F)
            futures_data = {}
            for sym in self.cfg.cross_market.futures_symbols[:4]:
                try:
                    price = self.fetch_current_price(sym)
                    if not price:
                        continue
                    df = self.fetch_market_data(sym, period="5d", interval="1d")
                    if df is None or len(df) < 2:
                        continue
                    yesterday_close = float(df["close"].iloc[-2])
                    if yesterday_close > 0:
                        futures_data[sym] = ((price - yesterday_close) / yesterday_close) * 100
                except Exception as e:
                    logger.debug(f"Futures fetch skipped for {sym}: {e}")

            result = self.cross_market.analyze(
                futures_data=futures_data,
                vix_value=vix_price,
            )

            logger.info(f"🌍 Global: regime={result.market_regime}, "
                       f"risk={result.global_risk_level}, "
                       f"exposure={result.recommended_exposure_pct:.0%}")

            return result
        except Exception as e:
            logger.error(f"Cross-market scan error: {e}")
            return None



    def _print_cycle_summary(self):
        """
        Print a compact ASCII table showing what was scanned this cycle:
        - Symbol, category, action, confidence
        - What data was available (news / fundamentals / tech only)
        - Key reason for the signal

        Groups by: Actionable signals | EU/US Stocks | Crypto | ETFs/Macro
        Only shows symbols that generated a signal (not the 50+ skipped ones).
        """
        if not self._cycle_summary:
            return

        # Sort: actionable first, then by confidence desc
        actionable_actions = {"BUY", "STRONG_BUY", "SELL", "STRONG_SELL"}
        actionable = [s for s in self._cycle_summary if s["action"] in actionable_actions]
        others     = [s for s in self._cycle_summary if s["action"] not in actionable_actions]

        # Build display rows — ordered by category then confidence
        CAT_ORDER = {"US Stock": 0, "EU Stock": 1, "Crypto": 2, "ETF/Macro": 3}
        def sort_key(r):
            return (CAT_ORDER.get(r["cat"], 9),
                    0 if r["action"] in actionable_actions else 1,
                    -r["conf"])
        rows = sorted(actionable + others, key=sort_key)

        if not rows:
            return

        # Header
        sep = "─" * 100
        logger.info(sep)
        logger.info(f"{'SCAN SUMMARY':^100}")
        logger.info(sep)
        logger.info(
            f"  {'Symbol':<10} {'Cat':<10} {'Action':<12} {'Conf':>5} "
            f"{'Tech':>6} {'Sent':>6} {'Fund':>6} {'Data':<12} Reason"
        )
        logger.info(sep)

        # Group display
        shown_cats = []
        for row in rows:
            cat = row["cat"]
            if cat not in shown_cats:
                shown_cats.append(cat)
                if shown_cats:
                    logger.info(f"  {'─ ' + cat + ' ─':-<98}")

            action = row["action"]
            action_icon = {
                "STRONG_BUY":  "🟢 STR_BUY",
                "BUY":         "🟩 BUY    ",
                "STRONG_SELL": "🔴 STR_SEL",
                "SELL":        "🟥 SELL   ",
                "NO_ACTION":   "⬜ SKIP   ",
                "HOLD":        "⬜ HOLD   ",
            }.get(action, f"   {action:<9}")

            conf_pct = f"{row['conf']:.0%}"
            tech_s   = f"{row['tech']:+.2f}" if row['tech'] else "  —  "
            sent_s   = f"{row['sent']:+.2f}" if row['sent'] else "  —  "
            fund_s   = f"{row['fund']:+.2f}" if abs(row.get('fund',0)) > 0.01 else "  —  "
            data     = row.get("data", "")
            reason   = row.get("reason", "")[:40]

            logger.info(
                f"  {row['symbol']:<10} {cat:<10} {action_icon} {conf_pct:>5} "
                f"{tech_s:>6} {sent_s:>6} {fund_s:>6} {data:<12} {reason}"
            )

        logger.info(sep)
        # Summary stats
        n_buy    = sum(1 for r in rows if "BUY"  in r["action"])
        n_sell   = sum(1 for r in rows if "SELL" in r["action"])
        n_news   = sum(1 for r in rows if "news" in r.get("data",""))
        n_fund   = sum(1 for r in rows if "fund" in r.get("data",""))
        n_nodata = sum(1 for r in rows if r.get("data","") == "tech_only")
        logger.info(
            f"  Signals: {n_buy} BUY  {n_sell} SELL | "
            f"Data: {n_news} with news  {n_fund} with fundamentals  "
            f"{n_nodata} tech-only"
        )

    def _analyze_commodity_etf(self, symbol: str, cm_result) -> Optional[object]:
        """
        Specialized analysis for commodity and materials ETFs.
        Uses ETFCommodityEngine with macro-calibrated scoring.
        Returns a TradeSignal compatible with the rest of the pipeline.
        """
        try:
            ohlcv = self.fetch_market_data(symbol, period="3mo", interval="1d")
            if ohlcv is None or len(ohlcv) < 20:
                return None

            # Get RT news headlines if available
            headlines = []
            try:
                headlines = self.realtime.get_recent_news_headlines(symbol, minutes=120)
            except Exception:
                pass

            etf_signal = self.etf_engine.analyze(symbol, ohlcv, headlines or [])
            if etf_signal is None:
                return None

            # Convert ETFSignal to TradeSignal format
            from engines.signal_generator import TradeAction, TradeSignal

            min_conf = getattr(self.cfg.risk, 'etf_min_confidence', 0.38)

            if etf_signal.score > 0.08 and etf_signal.confidence >= min_conf:
                action = TradeAction.STRONG_BUY if etf_signal.score > 0.35 else TradeAction.BUY
            elif etf_signal.score < -0.08 and etf_signal.confidence >= min_conf:
                action = TradeAction.STRONG_SELL if etf_signal.score < -0.35 else TradeAction.SELL
            else:
                action = TradeAction.NO_ACTION

            current_price = self.fetch_current_price(symbol) or float(ohlcv["close"].iloc[-1])

            # Build TradeSignal from ETF analysis
            signal = TradeSignal(
                symbol=symbol,
                action=action,
                entry_price=current_price,
                confidence=etf_signal.confidence,
                technical_score=etf_signal.technical_score,
                sentiment_score=etf_signal.macro_score,  # macro as sentiment proxy
                composite_score=etf_signal.score,
                reasons=etf_signal.reasons,
                horizon="swing",  # ETFs are held longer
                urgency=0.3,
                position_size_pct=self.cfg.risk.max_single_position_pct * etf_signal.confidence * 0.8,
            )

            if action != TradeAction.NO_ACTION:
                logger.info(f"  [ETF] {symbol} ({etf_signal.theme}): {action.value} "
                           f"(tech={etf_signal.technical_score:+.2f}, "
                           f"macro={etf_signal.macro_score:+.2f}, "
                           f"geo={etf_signal.geo_boost:+.2f}, "
                           f"conf={etf_signal.confidence:.0%})")
                for r in etf_signal.reasons[:3]:
                    logger.info(f"    → {r}")

            # Add to cycle summary
            cat = "ETF/Macro"
            self._cycle_summary.append({
                "symbol": symbol, "cat": cat,
                "action": action.value, "conf": etf_signal.confidence,
                "tech": etf_signal.technical_score,
                "sent": etf_signal.macro_score,
                "fund": 0.0,
                "data": f"macro+whale+geo",
                "reason": etf_signal.reasons[0][:45] if etf_signal.reasons else "",
            })
            return signal

        except Exception as e:
            logger.debug(f"ETF analysis error ({symbol}): {e}")
            return None

    def _analyze_symbol(self, symbol: str, cm_result) -> Optional[object]:
        # ── Post-stop cooldown check ──────────────────────────────────────────
        cooldown_until = self._stop_cooldown.get(symbol)
        if cooldown_until and datetime.now(timezone.utc) < cooldown_until:
            remaining = (cooldown_until - datetime.now(timezone.utc)).seconds // 3600
            logger.debug(f"⏳ {symbol}: cooldown active ({remaining}h remaining) — skipping BUY analysis")
            return None

        # ── ETF/Commodity engine routing ──────────────────────────────────────
        # If symbol is a commodity ETF, use specialized macro+technical analysis
        # instead of the standard stock signal generator
        if self.etf_engine and self.etf_engine.is_commodity_etf(symbol):
            return self._analyze_commodity_etf(symbol, cm_result)
        """Run full analysis on a single symbol."""

        # 1. Fetch daily data for technical analysis
        ohlcv = self.fetch_market_data(symbol, period="6mo", interval="1d")
        if ohlcv is None or len(ohlcv) < 30:
            return None

        current_price = float(ohlcv["close"].iloc[-1])

        # 1b. SCALPING: Detect SPIKES (not sustained waves)
        # A spike = sudden isolated burst (scalp opportunity)
        # A wave = steady prolonged trend (hold for swing, don't scalp)
        # Distinction: spikes have acceleration (move gets faster), waves are steady
        scalp_boost = 0.0
        scalp_detail = ""
        try:
            import yfinance as yf
            intraday = yf.Ticker(symbol).history(period="1d", interval="5m")
            if intraday is not None and len(intraday) >= 12:
                intraday.columns = [c.lower() for c in intraday.columns]
                prices = intraday["close"].values
                volumes = intraday["volume"].values

                # Momentum in different windows
                mom_10min = (prices[-1] - prices[-2]) / prices[-2]     # Last 10 min (2 candles)
                mom_30min = (prices[-1] - prices[-6]) / prices[-6]     # Last 30 min
                mom_60min = (prices[-1] - prices[-12]) / prices[-12]   # Last 60 min

                # Volume analysis
                vol_last_3 = volumes[-3:].mean()    # Last 15 min volume
                vol_session = volumes.mean()         # Session average
                vol_surge = vol_last_3 / max(vol_session, 1)

                # SPIKE detection: move concentrated in last 10-15 min
                # If 10min momentum is > 60% of 30min momentum → it's a spike (accelerating)
                # If 10min momentum is < 30% of 30min momentum → it's a wave (steady)
                is_spike = False
                if abs(mom_30min) > 0.01 and abs(mom_10min) > 0.005:
                    concentration = abs(mom_10min) / abs(mom_30min)
                    # Spike: most of the move happened in the last 10 min
                    # + volume must be concentrated too (recent vol >> session avg)
                    if concentration > 0.55 and vol_surge > 1.8:
                        is_spike = True

                if is_spike and mom_30min > 0.02:
                    scalp_boost = min(0.3, mom_10min * 8)
                    scalp_detail = (f"SPIKE: +{mom_10min*100:.1f}% in 10min "
                                   f"(of +{mom_30min*100:.1f}% in 30min), vol {vol_surge:.1f}x")
                    logger.info(f"  [SPIKE] {symbol}: {scalp_detail}")
                elif is_spike and mom_30min < -0.02:
                    scalp_boost = max(-0.3, mom_10min * 8)
                    scalp_detail = (f"SPIKE: {mom_10min*100:.1f}% in 10min "
                                   f"(of {mom_30min*100:.1f}% in 30min), vol {vol_surge:.1f}x")
                    logger.info(f"  [SPIKE] {symbol}: {scalp_detail}")
                elif not is_spike and abs(mom_60min) > 0.03:
                    # Steady wave detected — log it but DON'T scalp (let swing ride)
                    logger.debug(f"  [WAVE] {symbol}: steady {mom_60min*100:+.1f}% over 60min — swing hold")

                # Update current price to real-time
                current_price = float(prices[-1])
        except Exception:
            pass

        # 2. Technical Analysis
        anti_ai_offsets = {
            "rsi_entry_offset": self.cfg.anti_ai.rsi_entry_offset,
            "rsi_exit_offset": self.cfg.anti_ai.rsi_exit_offset,
        }
        tech_result = self.technical.analyze(ohlcv, symbol, anti_ai_offsets)

        # 3. Sentiment Analysis (less frequently)
        sent_result = None
        now = datetime.now(timezone.utc)
        should_refresh_sentiment = (
            self.last_sentiment_refresh is None or
            (now - self.last_sentiment_refresh).total_seconds() >
            self.cfg.scheduler.sentiment_refresh_minutes * 60
        )

        # Check cache first (by symbol, not timestamp)
        cached_key = None
        for key in self.sentiment.sentiment_cache:
            if key.startswith(f"{symbol}_"):
                cached_key = key
                break

        if cached_key:
            sent_result = self.sentiment.sentiment_cache[cached_key]

        if should_refresh_sentiment or sent_result is None:
            try:
                sent_result = self.sentiment.analyze(symbol)

                # ── Boost with real-time Finnhub WebSocket news ───────────────
                try:
                    rt_headlines = self.realtime.get_recent_news_headlines(
                        symbol, minutes=30
                    )
                    if rt_headlines:
                        price_ctx = f"{symbol} current price: ${current_price:.2f}"
                        rt_llm = self.sentiment.llm_deep_analysis(
                            symbol, rt_headlines, price_context=price_ctx
                        )
                        if rt_llm and rt_llm.confidence > 0 and sent_result:
                            old_score = sent_result.overall_score
                            sent_result.overall_score = (
                                old_score * 0.6 + rt_llm.raw_score * 0.4
                            )
                            sent_result.sources_used.append("finnhub_rt")
                            logger.debug(
                                f"📰 {symbol}: RT news blend "
                                f"{old_score:+.2f} → {sent_result.overall_score:+.2f} "
                                f"({len(rt_headlines)} headlines)"
                            )
                except Exception:
                    pass

            except Exception as e:
                logger.debug(f"Sentiment failed for {symbol}: {e}")

        # Only update the refresh timer after we've done a full pass (last symbol)
        if symbol == self._current_scan_symbols[-1] if hasattr(self, '_current_scan_symbols') and self._current_scan_symbols else True:
            self.last_sentiment_refresh = now

        # 4. Anti-AI Analysis
        rsi_val = 50.0
        vol_ratio = 1.0
        for sig in tech_result.signals:
            if sig.indicator == "RSI":
                rsi_val = sig.value
            elif sig.indicator == "Volume":
                vol_ratio = sig.value

        # ── Intraday momentum filter (2h price check) ─────────────────────────
        # Don't buy if price has been falling >0.5% in the last 2 hours.
        # Avoids catching falling knives even when daily analysis is positive.
        # Uses OHLCV 5min data — penalises confidence by 30% if momentum is bearish.
        intraday_momentum_ok = True
        try:
            import yfinance as _yf
            _intra = _yf.Ticker(symbol).history(period="1d", interval="5m")
            if _intra is not None and len(_intra) >= 24:
                # Compare current price vs price 2h ago (~24 bars of 5min)
                _price_now = float(_intra["Close"].iloc[-1])
                _price_2h  = float(_intra["Close"].iloc[-24])
                _momentum_2h = (_price_now - _price_2h) / _price_2h
                if _momentum_2h < -0.005:  # Falling >0.5% in 2h
                    intraday_momentum_ok = False
                    logger.debug(f"📉 {symbol}: 2h momentum bearish ({_momentum_2h:+.2%}) — "
                                f"confidence will be penalised")
        except Exception:
            pass  # Momentum check is optional — don't block on failure

        anti_ai_result = self.anti_ai.analyze(
            symbol=symbol,
            current_price=current_price,
            rsi=rsi_val,
            support_levels=tech_result.support_levels,
            resistance_levels=tech_result.resistance_levels,
            volume_ratio=vol_ratio,
            sentiment_score=sent_result.overall_score if sent_result else 0,
        )

        # 4b. Whale/Institutional Detection
        whale_signals = self.whale.analyze(ohlcv, symbol)
        whale_score, whale_conf = self.whale.get_whale_score(whale_signals)

        # Log significant whale activity
        for ws in whale_signals:
            if ws.strength > 0.4:
                logger.info(f"  [WHALE] {symbol}: {ws.details}")

        # 5. Generate Signal — whale is now a proper weighted component
        signal = self.signal_gen.generate_signal(
            symbol=symbol,
            current_price=current_price,
            technical_result=tech_result,
            sentiment_result=sent_result,
            cross_market_result=cm_result,
            anti_ai_result=anti_ai_result,
            whale_score=whale_score,
            whale_conf=whale_conf,
        )
        # Log whale contribution on signal reasons if significant
        if signal and abs(whale_score) > 0.2 and whale_conf > 0.3 and whale_signals:
            signal.reasons.insert(0, f">> Whale: {whale_score:+.2f} ({', '.join(ws.signal_type for ws in whale_signals[:2])})")

        # ── Fundamentals boost (stocks only, not crypto/ETFs) ────────────────
        # Adds +/-15% confidence adjustment based on P/E, growth, margins.
        # Cached 24h so minimal performance impact.
        fund_score = 0.0
        fund_reasons = []
        is_crypto = any(symbol.endswith(sfx) for sfx in ["-USD", "-EUR", "-BTC"])
        is_etf = symbol in ETF_PROFILE
        if (self.fundamentals and not is_crypto and not is_etf
                and signal and signal.action.value in ("BUY", "STRONG_BUY", "SELL", "STRONG_SELL")):
            try:
                fund_snap = self.fundamentals.analyze(symbol)
                fund_score = fund_snap.score
                fund_reasons = fund_snap.reasons
                if fund_snap.data_quality != "no_data" and abs(fund_score) > 0.05:
                    # Blend fundamental score: 15% weight into confidence
                    fund_adjustment = fund_score * 0.15
                    if signal.action.value in ("BUY", "STRONG_BUY"):
                        signal.confidence = min(0.98, signal.confidence + fund_adjustment)
                    else:
                        signal.confidence = min(0.98, signal.confidence - fund_adjustment)
                    if fund_reasons:
                        signal.reasons.append(f"📊 {fund_reasons[0]}")
            except Exception:
                pass

        # ── Level 2 / DOM confirmation ───────────────────────────────────────
        # Only for US stocks with high confidence (>55%) to keep L2 calls minimal
        if (self.level2 and signal and not is_crypto and not is_etf
                and signal.confidence >= 0.55
                and signal.action.value in ("BUY","STRONG_BUY","SELL","STRONG_SELL")):
            try:
                l2_snap = self.level2.analyze(symbol)
                if l2_snap.available and abs(l2_snap.score) > 0.10:
                    l2_adj = l2_snap.score * 0.12  # max ±12% confidence impact
                    if signal.action.value in ("BUY","STRONG_BUY"):
                        signal.confidence = min(0.98, signal.confidence + l2_adj)
                    else:
                        signal.confidence = min(0.98, signal.confidence - l2_adj)
                    signal.reasons.append(f"📈 L2: {l2_snap.reason[:40]}")
            except Exception:
                pass

        # ── Apply intraday momentum penalty ───────────────────────────────────
        # If price is falling in the last 2h, reduce confidence by 30%
        # This prevents buying into downward momentum on daily-positive signals
        if signal and signal.action.value in ("BUY", "STRONG_BUY") and not intraday_momentum_ok:
            original_conf = signal.confidence
            signal.confidence *= 0.70
            signal.reasons.append(f"⚠️ 2h momentum bearish — conf penalised "
                                  f"({original_conf:.0%}→{signal.confidence:.0%})")
            if signal.confidence < self.cfg.signals.min_confidence_to_trade:
                signal.action = TradeAction.NO_ACTION

        # 5c. EARNINGS CALENDAR CHECK — avoid positions near earnings
        if signal and signal.action not in (TradeAction.NO_ACTION, TradeAction.HOLD):
            try:
                earnings_info = self.earnings.check_earnings(symbol)
                if earnings_info.in_blackout_window:
                    logger.info(f"  [EARNINGS] {symbol}: {earnings_info.details}")

                    # ── Post-earnings gap boost ───────────────────────────────
                    # If earnings just reported and price gapped up strongly,
                    # allow entry with confidence boost ×1.3 instead of blocking.
                    _allow_post_earnings = False
                    try:
                        import yfinance as _yf2
                        _h = _yf2.Ticker(symbol).history(period="3d", interval="1d")
                        if len(_h) >= 2:
                            _gap = (float(_h["Open"].iloc[-1]) - float(_h["Close"].iloc[-2])) / float(_h["Close"].iloc[-2])
                            _vr = float(_h["Volume"].iloc[-1]) / max(float(_h["Volume"].iloc[:-1].mean()), 1)
                            if _gap > 0.03 and _vr > 1.5:
                                logger.info(f"  [EARNINGS] {symbol}: Post-earnings gap "
                                           f"+{_gap:.1%} vol {_vr:.1f}× → entry allowed ×1.3 boost")
                                signal.confidence = min(1.0, signal.confidence * 1.3)
                                signal.reasons.insert(0, f">> Post-earnings gap +{_gap:.1%} — momentum entry")
                                _allow_post_earnings = True
                    except Exception:
                        pass

                    if not _allow_post_earnings:
                        signal.action = TradeAction.NO_ACTION
                        signal.reasons.insert(0, f">> BLOCKED: {earnings_info.details}")
                elif earnings_info.earnings_impact == "reduce_size":
                    signal.position_size_pct *= 0.5  # Half size near earnings
                    signal.reasons.insert(0, f">> Earnings caution: size halved ({earnings_info.details})")
            except Exception:
                pass

        # 5d. MULTI-TIMEFRAME CONFIRMATION — boost if all timeframes agree
        if signal and signal.action not in (TradeAction.NO_ACTION, TradeAction.HOLD):
            try:
                mtf = self.multi_tf.analyze(symbol)
                if mtf.signals:
                    signal.confidence = min(1.0, signal.confidence + mtf.confidence_boost)
                    if mtf.alignment.startswith("strong_"):
                        signal.reasons.insert(0, f">> Multi-TF: {mtf.recommendation}")
                    elif mtf.alignment == "mixed":
                        signal.reasons.insert(0, f">> Multi-TF CONFLICT: {mtf.recommendation}")
                        signal.position_size_pct *= 0.7  # Reduce size on conflicting timeframes
            except Exception:
                pass

        # 5e. Apply REAL-TIME alert boost from WebSocket
        if signal and hasattr(self, '_rt_boost') and symbol in self._rt_boost:
            rt_b = self._rt_boost[symbol]
            if abs(rt_b) > 0.05:
                signal.sentiment_score += rt_b
                signal.confidence = min(1.0, signal.confidence + abs(rt_b) * 0.3)
                signal.urgency = min(1.0, signal.urgency + abs(rt_b))
                direction = "BULLISH" if rt_b > 0 else "BEARISH"
                signal.reasons.insert(0, f">> LIVE ALERT {direction}: realtime boost {rt_b:+.2f}")

        # 6. Apply scalping boost if momentum detected
        if abs(scalp_boost) > 0.05 and signal is not None:
            # Boost the technical score with momentum
            signal.technical_score += scalp_boost
            signal.confidence = min(1.0, signal.confidence + abs(scalp_boost) * 0.5)
            signal.time_horizon = "scalp"
            signal.urgency = min(1.0, signal.urgency + 0.3)
            if scalp_detail:
                signal.reasons.insert(0, f">> {scalp_detail}")
            # For scalps, tighten the stops (quick in, quick out)
            if signal.entry_price and signal.entry_price > 0:
                if scalp_boost > 0:
                    signal.stop_loss = signal.entry_price * 0.985   # Tight 1.5% stop
                    signal.take_profit_1 = signal.entry_price * 1.02  # Quick 2% target
                else:
                    signal.stop_loss = signal.entry_price * 1.015
                    signal.take_profit_1 = signal.entry_price * 0.98
            # Recalculate action with boosted scores
            composite = signal.technical_score
            if signal.confidence >= self.cfg.signals.min_confidence_to_trade:
                if composite > 0.35:
                    signal.action = TradeAction.STRONG_BUY
                elif composite > 0.08:
                    signal.action = TradeAction.BUY
                elif composite < -0.35:
                    signal.action = TradeAction.STRONG_SELL
                elif composite < -0.08:
                    signal.action = TradeAction.SELL

        # 7. ML ADJUSTMENT — learn from history
        if signal and signal.action not in (TradeAction.NO_ACTION, TradeAction.HOLD):
            try:
                ml_features = self.ml.build_features_from_signal(
                    signal, tech_result=tech_result,
                    whale_score=whale_score, scalp_boost=scalp_boost,
                )
                adj_conf, ml_explanation = self.ml.get_ml_adjustment(ml_features, signal.confidence)
                if adj_conf != signal.confidence:
                    signal.confidence = adj_conf
                    signal.reasons.append(f">> {ml_explanation}")
                # Store features on signal for recording after trade completes
                signal._ml_features = ml_features
            except Exception:
                pass

        return signal


    def _claude_copilot_decision(self, signal, tech_result, sent_result,
                                  whale_score: float, vix: float) -> float:
        """
        Claude as decision copilot for borderline signals (40-55% confidence).
        Sends a structured snapshot to Claude and asks for a confidence adjustment.
        Returns: adjusted confidence (float) or original if Claude call fails.
        Cost: ~$0.003 per call (Haiku). Only fires in 40-55% zone.
        """
        try:
            import anthropic
            import json

            client = anthropic.Anthropic(api_key=self.cfg.api_keys.anthropic_api_key)

            pos_list = [f"{p.symbol} {p.side} {p.quantity}x @ ${p.entry_price:.2f} "
                       f"({(p.current_price-p.entry_price)/p.entry_price:+.1%})"
                       for p in self.risk_mgr.portfolio.positions]

            prompt = f"""You are a quantitative trading analyst. Evaluate this signal and return ONLY a JSON object.

SIGNAL: {signal.action.value} {signal.symbol} @ ${signal.entry_price:.2f}
Current confidence: {signal.confidence:.1%} (borderline — needs expert review)

INDICATORS:
- Technical score: {signal.technical_score:+.3f}
- Sentiment score: {signal.sentiment_score:+.3f}  
- Whale score: {whale_score:+.3f}
- VIX: {vix:.1f}
- Signal reasons: {'; '.join(signal.reasons[:3])}

PORTFOLIO CONTEXT:
- Open positions: {', '.join(pos_list) if pos_list else 'none'}
- Cash available: ${self.risk_mgr.portfolio.cash:.0f}

TASK: Should this signal be executed? Consider: signal quality, market conditions (VIX={vix:.1f}), portfolio context.

Respond ONLY with this JSON (no other text):
{{"execute": true/false, "adjusted_confidence": 0.XX, "reasoning": "one sentence"}}"""

            response = client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=150,
                messages=[{"role": "user", "content": prompt}]
            )

            text = response.content[0].text.strip()
            # Strip markdown if present
            if "```" in text:
                text = text.split("```")[1].replace("json","").strip()

            decision = json.loads(text)
            adj_conf = float(decision.get("adjusted_confidence", signal.confidence))
            execute = decision.get("execute", True)
            reasoning = decision.get("reasoning", "")

            if not execute:
                adj_conf = 0.0  # Force below threshold

            logger.info(f"🤖 Claude copilot — {signal.symbol}: "
                       f"{'EXECUTE' if execute else 'SKIP'} "
                       f"(conf {signal.confidence:.0%}→{adj_conf:.0%}) — {reasoning}")
            return adj_conf

        except Exception as e:
            logger.debug(f"Claude copilot failed: {e}")
            return signal.confidence  # Return original on failure

    def _execute_signal(self, signal):
        """Execute a trade signal after risk manager approval."""
        try:
            # Skip SELL/STRONG_SELL if we don't hold this symbol — no short selling
            if signal.action.value in ("SELL", "STRONG_SELL"):
                held = any(p.symbol == signal.symbol
                          for p in self.risk_mgr.portfolio.positions)
                if not held:
                    return  # Silent skip — no log noise for unowned sells

            # ── Claude copilot for borderline signals (40-55% confidence) ───────
            copilot_low = getattr(self.cfg.signals, 'min_confidence_to_trade', 0.40)
            copilot_high = copilot_low + 0.15  # Borderline zone
            if (copilot_low <= signal.confidence <= copilot_high
                    and signal.action in (TradeAction.BUY, TradeAction.STRONG_BUY,
                                         TradeAction.SELL, TradeAction.STRONG_SELL)):
                vix = getattr(self, '_current_vix', 20.0)
                w_score = 0.0
                try:
                    ohlcv_cop = self.fetch_market_data(signal.symbol, period="5d", interval="1d")
                    if ohlcv_cop is not None:
                        ws = self.whale.analyze(ohlcv_cop, signal.symbol)
                        w_score, _ = self.whale.get_whale_score(ws)
                except Exception:
                    pass
                adj_conf = self._claude_copilot_decision(
                    signal, None, None, w_score, vix
                )
                signal.confidence = adj_conf
                if adj_conf < copilot_low:
                    logger.info(f"🤖 Copilot vetoed {signal.symbol} (conf→{adj_conf:.0%})")
                    return

        # Risk check
            risk_decision = self.risk_mgr.evaluate_trade(signal)

            if not risk_decision.approved:
                logger.info(f"❌ {signal.symbol} rejected by risk manager: "
                           f"{'; '.join(risk_decision.reasons)}")
                return

            # ── Sector correlation check ──────────────────────────────────────
            # Don't concentrate in one sector — max 2 positions per sector
            if signal.action in (TradeAction.BUY, TradeAction.STRONG_BUY):
                sector_map = getattr(self.cfg.risk, 'sector_map', {})
                max_per_sector = getattr(self.cfg.risk, 'max_positions_per_sector', 2)
                max_sector_pct = getattr(self.cfg.risk, 'max_sector_exposure_pct', 0.40)
                symbol_sector = sector_map.get(signal.symbol, 'other')
                open_positions = self.risk_mgr.portfolio.positions
                sector_count = sum(1 for p in open_positions
                                   if sector_map.get(p.symbol, 'other') == symbol_sector)
                sector_value = sum(p.current_price * p.quantity for p in open_positions
                                   if sector_map.get(p.symbol, 'other') == symbol_sector)
                portfolio_val = self.risk_mgr.portfolio.total_value
                sector_pct = sector_value / portfolio_val if portfolio_val > 0 else 0

                if sector_count >= max_per_sector:
                    logger.info(f"❌ {signal.symbol} blocked: sector '{symbol_sector}' "
                               f"already has {sector_count} positions (max {max_per_sector})")
                    return
                if sector_pct >= max_sector_pct and symbol_sector != 'other':
                    logger.info(f"❌ {signal.symbol} blocked: sector '{symbol_sector}' "
                               f"exposure {sector_pct:.0%} >= {max_sector_pct:.0%} limit")
                    return

            if risk_decision.warnings:
                for w in risk_decision.warnings:
                    logger.warning(f"⚠️ {signal.symbol}: {w}")

            # Calculate quantity
            portfolio_value = self.risk_mgr.portfolio.total_value
            position_value = portfolio_value * risk_decision.adjusted_size_pct
            quantity = max(1, int(position_value / signal.entry_price))

            # When market is OPEN use MARKET orders — limit orders based on
            # yfinance (15-min delayed) never fill because price has moved.
            # When market is CLOSED use LIMIT to queue at a specific price.
            order_type = "MARKET" if getattr(self, '_market_open', False) else self.cfg.execution.preferred_order_type

            # Log every execution attempt — nothing should disappear silently
            price_src = getattr(self, '_price_source', {}).get(signal.symbol, 'unknown')
            logger.info(f"🔄 Attempting {signal.action.value} {quantity}x "
                       f"{signal.symbol} @ ${signal.entry_price:.2f} "
                       f"(${position_value:.0f}, {order_type}, price_src={price_src})")

            # Execute
            if signal.action in (TradeAction.STRONG_BUY, TradeAction.BUY):
                result = self.executor.execute_buy(
                    symbol=signal.symbol,
                    quantity=quantity,
                    price=signal.entry_price,
                    order_type=order_type,
                )
            elif signal.action in (TradeAction.STRONG_SELL, TradeAction.SELL):
                result = self.executor.execute_sell(
                    symbol=signal.symbol,
                    quantity=quantity,
                    price=signal.entry_price,
                    order_type=order_type,
                )
            else:
                return

            if result.success:
                self.trade_count += 1

                if result.is_filled:
                    # ── ORDER FILLED ───────────────────────────────────────
                    logger.info(f"✅ Trade #{self.trade_count}: {result.action} "
                               f"{result.quantity}x {result.symbol} @ ${result.price:.2f} [FILLED]")

                    side = "long" if signal.action in (TradeAction.BUY, TradeAction.STRONG_BUY) else "short"
                    tp_levels = self._make_take_profit_levels(signal.entry_price, side)

                    self.risk_mgr.portfolio.positions.append(Position(
                        symbol=signal.symbol,
                        entry_price=signal.entry_price,
                        current_price=signal.entry_price,
                        quantity=quantity,
                        side=side,
                        entry_time=datetime.now(timezone.utc).isoformat(),
                        stop_loss=min(risk_decision.adjusted_stop_loss,
                            signal.entry_price * (1 - get_volatility_stop(signal.symbol, getattr(self, '_current_vix', 20.0)))),
                        take_profit_levels=tp_levels,
                        highest_price=signal.entry_price,
                    ))

                    if signal.action in (TradeAction.BUY, TradeAction.STRONG_BUY):
                        self.risk_mgr.portfolio.cash -= quantity * signal.entry_price

                else:
                    # ── ORDER QUEUED ───────────────────────────────────────
                    logger.info(f"⏳ Order #{self.trade_count}: {result.action} "
                               f"{result.quantity}x {result.symbol} @ ${result.price:.2f} "
                               f"[QUEUED — waiting for market open, id={result.order_id}]")
                    self.telegram.trade_opened(
                        result.symbol, result.action, result.quantity,
                        result.price, risk_decision.adjusted_size_pct)

                # Log reasoning
                for reason in signal.reasons[:5]:
                    logger.info(f"  📝 {reason}")

            else:
                logger.info(f"⚠️ {signal.symbol} order not placed: {result.message}")
                # Auto-blacklist if IBKR says contract unavailable
                if "blacklisted" in (result.message or "").lower() or "Error 200" in (result.message or ""):
                    self.executor._contract_blacklist.add(signal.symbol.upper())
                    logger.info(f"🚫 {signal.symbol} added to session blacklist — will skip next cycles")

        except Exception as e:
            logger.error(f"_execute_signal error for {signal.symbol}: {e}", exc_info=True)


    def _process_pending_fills(self):
        """
        Check if any pre-market queued orders have now been Filled.
        Called at the start of every scan cycle, before signal execution.
        Adds confirmed fills as real portfolio positions.
        """
        if not hasattr(self.executor, 'check_pending_fills'):
            return
        if not self.executor._pending_fills:
            return

        filled_orders = self.executor.check_pending_fills()
        for result in filled_orders:
            logger.info(f"🎯 Pending fill confirmed: {result.action} "
                       f"{result.quantity}x {result.symbol} @ ${result.price:.2f}")

            if result.action in ("BUY",):
                self.risk_mgr.portfolio.positions.append(Position(
                    symbol=result.symbol,
                    entry_price=result.price,
                    current_price=result.price,
                    quantity=result.quantity,
                    side="long",
                    entry_time=result.timestamp,
                    stop_loss=result.price * (1 - self.cfg.risk.default_stop_loss_pct),
                    highest_price=result.price,
                ))
                self.risk_mgr.portfolio.cash -= result.quantity * result.price
                logger.info(f"   ✅ Position added: LONG {result.quantity}x "
                           f"{result.symbol} @ ${result.price:.2f}")
            elif result.action in ("SELL",):
                # Remove matching position from portfolio
                self.risk_mgr.portfolio.positions = [
                    p for p in self.risk_mgr.portfolio.positions
                    if p.symbol != result.symbol
                ]
                self.risk_mgr.portfolio.cash += result.quantity * result.price
                logger.info(f"   ✅ Position closed: {result.symbol}")

    def _active_sell_check(self):
        """B2-2: Active SELL for open positions when analysis turns bearish."""
        if not self.risk_mgr.portfolio.positions:
            return
        try:
            cm_result = self.cross_market.analyze()
        except Exception:
            cm_result = None

        for pos in list(self.risk_mgr.portfolio.positions):
            try:
                current_pnl = (pos.current_price - pos.entry_price) / pos.entry_price
                entry_dt = datetime.fromisoformat(pos.entry_time) if isinstance(pos.entry_time, str) else pos.entry_time
                hours_held = (datetime.now(timezone.utc) - entry_dt).total_seconds() / 3600
                if hours_held < 2:
                    continue
                signal = self._analyze_symbol(pos.symbol, cm_result)
                if signal is None:
                    continue
                if (signal.action.value in ("SELL", "STRONG_SELL")
                        and signal.confidence >= 0.55):
                    logger.info(f"📉 Active SELL: {pos.symbol} turned bearish "
                               f"(conf={signal.confidence:.0%}, PnL={current_pnl:+.1%})")
                    result = self.executor.execute_sell(
                        symbol=pos.symbol, quantity=int(pos.quantity),
                        price=pos.current_price, order_type="MARKET",
                    )
                    if result.success:
                        pnl_abs = (pos.current_price - pos.entry_price) * pos.quantity
                        freed = pos.current_price * pos.quantity
                        self.risk_mgr.portfolio.positions.remove(pos)
                        self.risk_mgr.portfolio.cash += freed
                        self.telegram.trade_closed(
                            pos.symbol, "active_sell_bearish",
                            pos.entry_price, pos.current_price, current_pnl
                        )
                        logger.info(f"🔴 Active sell done: {pos.symbol} "
                                   f"(PnL: ${pnl_abs:+.2f})")
            except Exception as e:
                logger.debug(f"Active sell check error {pos.symbol}: {e}")

    def _monitor_positions(self):
        """Monitor existing positions for stop losses and take profits."""
        if not self.risk_mgr.portfolio.positions:
            return

        # Update prices
        price_updates = {}
        for pos in self.risk_mgr.portfolio.positions:
            price = self.fetch_current_price(pos.symbol)
            if price:
                price_updates[pos.symbol] = price

        if price_updates:
            # Whale divergence check BEFORE update_positions
            # If smart money starts distributing on an open position → tighten stop
            for pos in self.risk_mgr.portfolio.positions:
                if pos.symbol not in price_updates:
                    continue
                try:
                    w_trigger = getattr(self.cfg.risk, 'whale_exit_trigger', -0.4)
                    w_trail = getattr(self.cfg.risk, 'whale_exit_trail_pct', 0.03)
                    ohlcv_w = self.fetch_market_data(pos.symbol, period="5d", interval="1d")
                    if ohlcv_w is not None:
                        ws = self.whale.analyze(ohlcv_w, pos.symbol)
                        w_score, _ = self.whale.get_whale_score(ws)
                        if w_score < w_trigger and pos.highest_price > 0:
                            tight = pos.highest_price * (1 - w_trail)
                            if tight > (pos.trailing_stop or 0):
                                pos.trailing_stop = tight
                                self.telegram.whale_alert(pos.symbol, w_score)
                                logger.warning(
                                    f"🐋 {pos.symbol}: Smart money distributing "
                                    f"(whale={w_score:.2f}) — trailing tightened "
                                    f"to ${tight:.2f}"
                                )
                except Exception:
                    pass

            actions = self.risk_mgr.update_positions(price_updates)
            for action in actions:
                if action["action"] == "partial_close":
                    pos = next((p for p in self.risk_mgr.portfolio.positions
                               if p.symbol == action["symbol"]), None)
                    if pos:
                        qty = action.get("quantity", max(1, int(pos.quantity * action.get("fraction", 0.5))))
                        result = self.executor.execute_sell(
                            symbol=pos.symbol, quantity=qty,
                            price=pos.current_price, order_type="MARKET",
                        )
                        if result.success:
                            pnl_pct = (pos.current_price - pos.entry_price) / pos.entry_price
                            pos.quantity -= qty
                            self.telegram.trade_closed(
                                pos.symbol, action["reason"],
                                pos.entry_price, pos.current_price, pnl_pct
                            )
                            logger.info(f"📉 Partial close {qty}x {pos.symbol}: "
                                       f"{action['reason']} (PnL: {pnl_pct:+.1%}) "
                                       f"— {pos.quantity} shares remain, stop→break-even")

                elif action["action"] == "close":
                    pos = next((p for p in self.risk_mgr.portfolio.positions
                               if p.symbol == action["symbol"]), None)
                    if pos:
                        result = self.executor.execute_sell(
                            symbol=pos.symbol,
                            quantity=int(pos.quantity),
                            price=pos.current_price,
                            order_type="MARKET",
                        )
                        if result.success:
                            pnl = pos.pnl_absolute
                            pnl_pct = pos.pnl_pct
                            self.risk_mgr.record_trade(
                                pos.symbol, "CLOSE", pos.current_price,
                                pos.quantity, pnl
                            )
                            # Record for ML learning
                            try:
                                entry_time = datetime.fromisoformat(pos.entry_time) if isinstance(pos.entry_time, str) else pos.entry_time
                                hold_hours = (datetime.now(timezone.utc) - entry_time).total_seconds() / 3600 if entry_time else 0
                                ml_record = TradeRecord(
                                    timestamp=datetime.now(timezone.utc).isoformat(),
                                    symbol=pos.symbol, action=pos.side,
                                    entry_price=pos.entry_price,
                                    exit_price=pos.current_price,
                                    pnl_pct=pnl_pct,
                                    profitable=1 if pnl_pct > 0 else 0,
                                    hold_duration_hours=hold_hours,
                                    tech_score=getattr(pos, '_tech_score', 0),
                                    sent_score=getattr(pos, '_sent_score', 0),
                                    confidence_at_entry=getattr(pos, '_confidence', 0.5),
                                )
                                self.ml.record_trade(ml_record)
                            except Exception:
                                pass

                            self.risk_mgr.portfolio.positions.remove(pos)
                            self.risk_mgr.portfolio.cash += pos.current_price * pos.quantity
                            self.telegram.trade_closed(
                                pos.symbol, action['reason'],
                                pos.entry_price, pos.current_price, pnl_pct
                            )
                            logger.info(f"🔒 Closed {pos.symbol}: {action['reason']} "
                                       f"(PnL: ${pnl:+.2f})")

                            # Register cooldown if closed by stop loss
                            if 'stop' in action['reason'].lower():
                                cooldown_until = datetime.now(timezone.utc) + timedelta(hours=self._stop_cooldown_hours)
                                self._stop_cooldown[pos.symbol] = cooldown_until
                                logger.info(f"⏳ {pos.symbol}: stop-loss cooldown active for "
                                           f"{self._stop_cooldown_hours:.0f}h "
                                           f"(no reentry until {cooldown_until.strftime('%H:%M UTC')})")

    # ─────────────────────────────────────────────────────────────────────────
    # MAIN LOOP
    # ─────────────────────────────────────────────────────────────────────────

    def start(self):
        """Start the main trading loop."""
        self.running = True

        # Connect to broker
        if not self.executor.connect():
            logger.error("Failed to connect to broker. Exiting.")
            return

        logger.info("Connection established, starting engines...")

        # ── Read LIVE balances from TWS — override any persisted/hardcoded state ──
        self._sync_from_broker()

        # Handle graceful shutdown
        def signal_handler(sig, frame):
            logger.info("\n🛑 Shutdown signal received. Stopping gracefully...")
            self.running = False

        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)

        wl = self.cfg.watchlist
        total_symbols = (len(wl.us_stocks) + len(wl.eu_stocks) + len(wl.crypto_assets) +
                        len(wl.etfs) + len(wl.asia_stocks))

        logger.info("🚀 Hydra Trading Bot is LIVE!")
        logger.info(f"   Mode: {'PAPER' if self.cfg.execution.paper_trading else '🔴 LIVE TRADING 🔴'}")
        logger.info(f"   Broker account: {self.executor._account_id or 'unknown'}")
        # ── Real balances read from TWS ────────────────────────────────────
        _cash = self.risk_mgr.portfolio.cash
        _total = self.risk_mgr.portfolio.total_value
        _n_pos = len(self.risk_mgr.portfolio.positions)
        _fx = self.executor._eur_usd_rate
        _cash_eur = _cash / _fx if _fx > 0 else 0
        logger.info(f"   💰 Tradeable cash:  ${_cash:,.2f} USD  (~€{_cash_eur:,.2f} EUR)")
        logger.info(f"   📊 Total value:     ${_total:,.2f}  |  FX rate: {_fx:.4f}")
        logger.info(f"   📋 Open positions:  {_n_pos}")
        logger.info(f"   AutoFX: {'ON' if self.cfg.execution.enable_autofx else 'OFF (EUR and USD managed separately)'}")
        logger.info(f"   Min confidence: {self.cfg.signals.min_confidence_to_trade:.0%}")
        logger.info(f"   Scan interval: {self.cfg.scheduler.scan_interval_seconds}s")
        logger.info(f"   Universe: {total_symbols} symbols total:")
        logger.info(f"     US stocks: {len(wl.us_stocks)} | EU stocks: {len(wl.eu_stocks)} | "
                    f"Crypto: {len(wl.crypto_assets)} | ETFs: {len(wl.etfs)} | Asia: {len(wl.asia_stocks)}")
        logger.info(f"   Risk profile: AGGRESSIVE")
        logger.info(f"     Max position: {self.cfg.risk.max_single_position_pct:.0%} | "
                    f"Max risk/trade: {self.cfg.risk.max_risk_per_trade_pct:.0%} | "
                    f"Kelly: {self.cfg.risk.kelly_fraction:.0%} | "
                    f"Max positions: {self.cfg.risk.max_open_positions}")
        logger.info(f"   Broker: {self.cfg.execution.broker.upper()} "
                    f"({'paper' if self.cfg.execution.paper_trading else 'LIVE'})")
        logger.info(f"   Engines: Technical + Sentiment + CrossMarket + AntiAI + "
                    f"Whale + MultiTF + Earnings + Scalping + Realtime + ML")
        ml_status = self.ml.get_status()
        if ml_status["is_trained"]:
            logger.info(f"   🧠 ML: ACTIVE ({ml_status['total_trades']} trades learned)")
        else:
            logger.info(f"   🧠 ML: Learning ({ml_status['total_trades']}/{ml_status['min_trades_needed']} trades needed)")
        if self.cfg.execution.protected_positions:
            for sym, qty in self.cfg.execution.protected_positions.items():
                logger.info(f"   🛡️ PROTECTED: {qty} shares of {sym} — will NOT be traded")

        # Verify API keys are loaded
        keys = self.cfg.api_keys
        logger.info("   API Keys:")
        logger.info(f"     NewsAPI:    {'✅ loaded' if keys.newsapi_key and keys.newsapi_key != 'tu_api_key_de_newsapi' else '❌ MISSING'}")
        logger.info(f"     Finnhub:    {'✅ loaded' if keys.finnhub_key and keys.finnhub_key != 'tu_api_key_de_finnhub' else '❌ MISSING'}")
        logger.info(f"     Anthropic:  {'✅ loaded' if keys.anthropic_api_key and keys.anthropic_api_key != 'tu_api_key_de_anthropic' else '❌ MISSING'}")
        if not keys.newsapi_key or not keys.finnhub_key:
            logger.warning("   ⚠️ Sentiment analysis will be limited without NewsAPI and Finnhub keys!")

        # Start real-time WebSocket feed (background thread)
        all_watch = (self.cfg.watchlist.us_stocks + self.cfg.watchlist.crypto_assets +
                     self.cfg.watchlist.etfs[:10])  # Top 50 for free tier
        self.realtime.start(all_watch)

        error_count = 0

        while self.running:
            try:
                self.run_scan_cycle()
                error_count = 0  # Reset on success

                # Show portfolio summary
                summary = self.risk_mgr.get_portfolio_summary()
                logger.info(f"💼 Portfolio: ${summary['total_value']:,.2f} | "
                           f"Positions: {summary['positions_count']} | "
                           f"Daily PnL: {summary['daily_pnl_pct']:+.2f}%")
                # Show open positions detail
                if summary['positions']:
                    for p in summary['positions']:
                        pnl_str = f"{p['pnl_pct']:+.1f}%"
                        logger.info(f"   {p['side'].upper():5s} {p['symbol']:10s} "
                                   f"{p['quantity']}x @ ${p['entry_price']:.2f} → "
                                   f"${p['current_price']:.2f} ({pnl_str})")

            except KeyboardInterrupt:
                break
            except Exception as e:
                error_count += 1
                logger.error(f"Scan cycle error ({error_count}): {e}")
                if error_count >= self.cfg.scheduler.max_consecutive_errors:
                    logger.critical(f"Too many consecutive errors ({error_count}). Pausing...")
                    time.sleep(self.cfg.scheduler.error_cooldown_minutes * 60)
                    error_count = 0

            # Wait for next cycle
            time.sleep(self.cfg.scheduler.scan_interval_seconds)

        # Cleanup
        self.realtime.stop()
        self.executor.disconnect()
        logger.info("🏁 Hydra Trading Bot stopped.")

    def get_status(self) -> dict:
        """Get comprehensive bot status for dashboard."""
        portfolio = self.risk_mgr.get_portfolio_summary()
        return {
            "bot_name": self.cfg.bot_name,
            "version": self.cfg.bot_version,
            "mode": "paper" if self.cfg.execution.paper_trading else "live",
            "running": self.running,
            "scan_count": self.scan_count,
            "trade_count": self.trade_count,
            "portfolio": portfolio,
            "active_signals": len(self.active_signals),
            "last_scan": self.last_scan_time.isoformat() if self.last_scan_time else None,
            "executor": {
                "recent_orders": self.executor.get_order_history(10),
            },
        }


# ─────────────────────────────────────────────────────────────────────────────
# ENTRY POINT
# ─────────────────────────────────────────────────────────────────────────────

def main():
    """Main entry point."""
    import argparse

    parser = argparse.ArgumentParser(description="Hydra Trading Bot")
    parser.add_argument("--live", action="store_true", help="Enable LIVE trading (default: paper)")
    parser.add_argument("--reset", action="store_true", help="Clear saved state and start fresh")
    parser.add_argument("--config", type=str, help="Path to config JSON file")
    args = parser.parse_args()

    # Reset state if requested
    if args.reset:
        for f in ["hydra_state.json", "trade_history_ml.csv"]:
            if os.path.exists(f):
                os.remove(f)
                print(f"Deleted {f}")
        print("State cleared. Starting fresh.")

    # Override paper mode if --live flag
    if args.live:
        config.execution.paper_trading = False
        logger.warning("⚠️ LIVE TRADING MODE ENABLED — Real money at risk!")
        print("\n" + "="*60)
        print("  ⚠️  WARNING: LIVE TRADING MODE  ⚠️")
        print("  Real money will be used for trades.")
        print("  Press Ctrl+C within 10 seconds to abort.")
        print("="*60 + "\n")
        try:
            time.sleep(10)
        except KeyboardInterrupt:
            print("Aborted.")
            return

    bot = HydraOrchestrator(config)
    bot.start()


if __name__ == "__main__":
    main()
