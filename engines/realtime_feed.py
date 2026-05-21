"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Finnhub Real-Time WebSocket Engine                                 ║
║  Live news feed + trade price alerts via WebSocket (free tier)              ║
╚══════════════════════════════════════════════════════════════════════════════╝

WHAT THIS DOES:
  Instead of checking news every 5 minutes via REST API, this engine
  maintains a permanent WebSocket connection to Finnhub that pushes
  news THE INSTANT it's published. Also monitors real-time trade data
  for sudden price moves.

  Free tier: 50 symbols real-time trades + news stream.

ARCHITECTURE:
  Runs in a BACKGROUND THREAD. The main bot loop continues normally,
  but this engine feeds live alerts into a shared queue that the
  orchestrator checks each cycle.
"""

import os
import json
import time
import logging
import threading
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Callable
from collections import deque

logger = logging.getLogger("hydra.realtime")


@dataclass
class RealtimeAlert:
    """An alert from the real-time feed."""
    alert_type: str      # 'news', 'price_spike', 'price_drop', 'volume_surge'
    symbol: str
    headline: str
    timestamp: datetime
    urgency: float       # 0-1
    sentiment_hint: float  # -1 to +1 (quick estimate from headline)
    source: str = "finnhub_ws"
    url: Optional[str] = None


class FinnhubRealtime:
    """
    Manages WebSocket connections to Finnhub for real-time data.
    Runs in a background thread and pushes alerts to a shared queue.
    """

    def __init__(self, config):
        self.cfg = config
        self.api_key = os.getenv("FINNHUB_KEY", "")
        self.alerts: deque = deque(maxlen=200)  # Last 200 alerts
        self._ws_trades = None
        self._ws_news = None
        self._running = False
        self._thread = None
        self._subscribed_symbols: List[str] = []

        # Price tracking for spike detection
        self._last_prices: Dict[str, float] = {}
        self._last_ws_error: str = ""
        self._price_alert_cooldown: Dict[str, datetime] = {}

        # Bullish/bearish keyword lists for quick headline scoring
        self._bull_words = {
            "surge", "soar", "rally", "jump", "beat", "upgrade", "buy",
            "bullish", "record", "breakthrough", "approval", "strong",
            "partnership", "deal", "growth", "raises", "boosted", "surpass",
        }
        self._bear_words = {
            "crash", "plunge", "drop", "fall", "miss", "downgrade", "sell",
            "bearish", "warning", "recall", "lawsuit", "weak", "layoff",
            "bankruptcy", "default", "investigation", "cut", "slash",
        }

    def start(self, symbols: List[str]):
        """Start real-time feeds in background thread."""
        if not self.api_key:
            logger.warning("No Finnhub API key — real-time feeds disabled")
            return

        self._running = True
        # Limit to 50 symbols (Finnhub free tier limit)
        self._subscribed_symbols = symbols[:50]

        self._thread = threading.Thread(target=self._run_websocket, daemon=True)
        self._thread.start()
        logger.info(f"📡 Real-time feed started for {len(self._subscribed_symbols)} symbols")

    def stop(self):
        """Stop the websocket connections."""
        self._running = False
        try:
            if self._ws_trades:
                self._ws_trades.close()
            if self._ws_news:
                self._ws_news.close()
        except Exception:
            pass
        logger.info("Real-time feed stopped")

    def get_pending_alerts(self) -> List[RealtimeAlert]:
        """Get all pending alerts and clear the queue. Called by orchestrator each cycle."""
        alerts = list(self.alerts)
        self.alerts.clear()
        return alerts

    def get_recent_alerts(self, symbol: str, minutes: int = 30) -> List[RealtimeAlert]:
        """Get recent alerts for a specific symbol."""
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        return [
            a for a in self.alerts
            if a.symbol == symbol and a.timestamp > cutoff
        ]

    def get_recent_news_headlines(self, symbol: str,
                                   minutes: int = 60) -> List[str]:
        """
        Return recent RT news headlines for a symbol from the WebSocket feed.
        Used by sentiment engine as real-time source — seconds delay vs 15min
        from NewsAPI REST polling. Non-destructive (doesn't clear alerts).
        """
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        headlines = []
        for alert in list(self.alerts):
            if (alert.alert_type == "news"
                    and alert.symbol == symbol
                    and alert.timestamp > cutoff
                    and alert.headline):
                headlines.append(alert.headline)
        return headlines

    # ─────────────────────────────────────────────────────────────────────────
    # WEBSOCKET CONNECTION
    # ─────────────────────────────────────────────────────────────────────────

    def _run_websocket(self):
        """Main websocket loop with smart backoff to respect Finnhub rate limits."""
        try:
            import websocket
        except ImportError:
            logger.error("websocket-client not installed.")
            return

        retry_delay = 30      # Start at 30s (not 5s)
        max_delay   = 300     # Cap at 5 minutes
        self._last_ws_error = ""

        while self._running:
            try:
                logger.info("Connecting to Finnhub WebSocket...")
                ws_url = f"wss://ws.finnhub.io?token={self.api_key}"
                ws = websocket.WebSocketApp(
                    ws_url,
                    on_message=self._on_message,
                    on_error=self._on_error,
                    on_close=self._on_close,
                    on_open=self._on_open,
                )
                self._ws_trades = ws
                ws.run_forever(ping_interval=30, ping_timeout=10)
                retry_delay = 30  # Reset on clean close

            except Exception as e:
                logger.error(f"WebSocket error: {e}")

            if not self._running:
                break

            # If last error was 429, parse the reset timestamp and wait until then
            if "429" in self._last_ws_error:
                import re, time as _time
                m = re.search(r'x-ratelimit-reset.*?(\d{10})', self._last_ws_error)
                if m:
                    reset_ts = int(m.group(1))
                    wait = max(5, reset_ts - int(_time.time()) + 5)
                    wait = min(wait, 120)
                else:
                    wait = 75  # Default: wait 75s for rate limit window to reset
                logger.warning(f"⏳ Rate limited by Finnhub — waiting {wait}s. "
                               f"Bot operates normally via yfinance fallback.")
                time.sleep(wait)
                self._last_ws_error = ""
                retry_delay = 30  # Reset after rate limit pause
            else:
                logger.info(f"WebSocket disconnected. Reconnecting in {retry_delay}s...")
                time.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, max_delay)

    def _on_open(self, ws):
        """Subscribe to symbols when connection opens."""
        logger.info(f"WebSocket connected. Subscribing to {len(self._subscribed_symbols)} symbols...")
        for symbol in self._subscribed_symbols:
            # Finnhub WS uses different symbol format for some tickers
            clean = symbol.replace("-USD", "USDT").replace(".", "")
            subscribe_msg = json.dumps({"type": "subscribe", "symbol": clean})
            try:
                ws.send(subscribe_msg)
            except Exception:
                pass

        # Also subscribe to general news
        try:
            ws.send(json.dumps({"type": "subscribe-news"}))
        except Exception:
            pass

    def _on_message(self, ws, message):
        """Handle incoming WebSocket messages."""
        try:
            data = json.loads(message)
            msg_type = data.get("type", "")

            if msg_type == "trade":
                self._handle_trades(data.get("data", []))
            elif msg_type == "news":
                self._handle_news(data.get("data", []))
            # ping/pong handled automatically by websocket-client

        except Exception as e:
            logger.debug(f"WebSocket message parse error: {e}")

    def _on_error(self, ws, error):
        """Handle WebSocket errors — store for backoff logic."""
        self._last_ws_error = str(error)
        logger.debug(f"WebSocket error: {error}")

    def _on_close(self, ws, close_status_code, close_msg):
        """Handle WebSocket close."""
        logger.debug(f"WebSocket closed: {close_status_code}")

    # ─────────────────────────────────────────────────────────────────────────
    # TRADE DATA PROCESSING
    # ─────────────────────────────────────────────────────────────────────────

    def _handle_trades(self, trades: list):
        """Process real-time trade data — detect sudden price moves."""
        for trade in trades:
            symbol = trade.get("s", "")
            price = trade.get("p", 0)
            volume = trade.get("v", 0)

            if not symbol or not price:
                continue

            # Check for price spike/drop vs last known price
            if symbol in self._last_prices:
                last = self._last_prices[symbol]
                change_pct = (price - last) / last

                # Cooldown: don't alert for same symbol within 2 minutes
                cooldown_key = symbol
                if cooldown_key in self._price_alert_cooldown:
                    if (datetime.now(timezone.utc) - self._price_alert_cooldown[cooldown_key]).seconds < 120:
                        self._last_prices[symbol] = price
                        continue

                # Significant move: > 2% since last check
                if change_pct > 0.02:
                    alert = RealtimeAlert(
                        alert_type="price_spike",
                        symbol=symbol,
                        headline=f"{symbol} spiking +{change_pct*100:.1f}% (${last:.2f} -> ${price:.2f})",
                        timestamp=datetime.now(timezone.utc),
                        urgency=min(1.0, change_pct * 10),
                        sentiment_hint=min(1.0, change_pct * 5),
                    )
                    self.alerts.append(alert)
                    self._price_alert_cooldown[cooldown_key] = datetime.now(timezone.utc)
                    logger.info(f"  📡 LIVE: {alert.headline}")

                elif change_pct < -0.02:
                    alert = RealtimeAlert(
                        alert_type="price_drop",
                        symbol=symbol,
                        headline=f"{symbol} dropping {change_pct*100:.1f}% (${last:.2f} -> ${price:.2f})",
                        timestamp=datetime.now(timezone.utc),
                        urgency=min(1.0, abs(change_pct) * 10),
                        sentiment_hint=max(-1.0, change_pct * 5),
                    )
                    self.alerts.append(alert)
                    self._price_alert_cooldown[cooldown_key] = datetime.now(timezone.utc)
                    logger.info(f"  📡 LIVE: {alert.headline}")

            self._last_prices[symbol] = price

    # ─────────────────────────────────────────────────────────────────────────
    # NEWS PROCESSING
    # ─────────────────────────────────────────────────────────────────────────

    def _handle_news(self, news_items: list):
        """Process real-time news — score and alert on relevant headlines."""
        for item in news_items if isinstance(news_items, list) else [news_items]:
            headline = item.get("headline", "") or item.get("title", "")
            source = item.get("source", "unknown")
            url = item.get("url", "")
            related = item.get("related", "")  # Comma-separated symbols

            if not headline:
                continue

            # Quick sentiment score from headline
            sentiment = self._quick_score_headline(headline)
            urgency = min(1.0, abs(sentiment) * 1.5)

            # Determine which symbols this affects
            affected_symbols = []
            if related:
                affected_symbols = [s.strip() for s in related.split(",")]
            else:
                # Check if any of our watched symbols are in the headline
                headline_upper = headline.upper()
                for sym in self._subscribed_symbols:
                    clean = sym.replace("-USD", "").replace(".", "")
                    if clean in headline_upper:
                        affected_symbols.append(sym)

            # Only alert if significant sentiment
            if abs(sentiment) > 0.3 and affected_symbols:
                for sym in affected_symbols[:3]:
                    alert = RealtimeAlert(
                        alert_type="news",
                        symbol=sym,
                        headline=headline[:200],
                        timestamp=datetime.now(timezone.utc),
                        urgency=urgency,
                        sentiment_hint=sentiment,
                        source=source,
                        url=url,
                    )
                    self.alerts.append(alert)
                    direction = "BULLISH" if sentiment > 0 else "BEARISH"
                    logger.info(f"  📰 NEWS [{direction}]: {headline[:80]}... ({sym})")

    def _quick_score_headline(self, headline: str) -> float:
        """Fast keyword-based sentiment scoring for headlines."""
        words = set(headline.lower().split())
        bull = len(words & self._bull_words)
        bear = len(words & self._bear_words)
        total = bull + bear
        if total == 0:
            return 0.0
        return (bull - bear) / total
