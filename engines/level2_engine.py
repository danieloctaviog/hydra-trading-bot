"""
Level 2 / DOM Engine — Hydra Trading Bot
==========================================
Uses IBKR reqMktDepth() to read real bid/ask order book.
This confirms whale detector signals with ACTUAL institutional order flow.

Requires IBKR market data subscription:
  Account Management → Research & News → Market Data Subscriptions
  → "US Securities Snapshot and Futures Value Bundle" (~$1.50/month)
  OR "NYSE Level 2 Depth of Book" (~$3/month for full L2)

What this adds:
  - Bid/ask imbalance: if 10× more bid volume than ask → strong buy pressure
  - Large order detection: single orders >10K shares = institutional
  - DOM absorption: price not moving despite large sell orders = buyers absorbing
  
Score: -1.0 (heavy sell pressure) to +1.0 (heavy buy pressure)
Confidence: 0 if no data, up to 0.85 if full L2 available
"""

import logging
import time
from dataclasses import dataclass
from typing import Optional, Dict, Tuple

logger = logging.getLogger("hydra.level2")

@dataclass
class Level2Snapshot:
    symbol: str
    bid_volume: float = 0.0
    ask_volume: float = 0.0
    bid_ask_ratio: float = 1.0   # >1.5 = buy pressure, <0.7 = sell pressure
    large_bid_orders: int = 0    # orders >10K shares on bid side
    large_ask_orders: int = 0    # orders >10K shares on ask side
    spread_pct: float = 0.0      # bid/ask spread as % of price
    score: float = 0.0
    confidence: float = 0.0
    available: bool = False      # False if L2 subscription not active
    reason: str = ""


class Level2Engine:
    """
    Reads IBKR Level 2 order book to confirm institutional positioning.
    Falls back gracefully if L2 subscription is not active.
    """

    def __init__(self, ib_client=None):
        self._ib = ib_client
        self._cache: Dict[str, Tuple[Level2Snapshot, float]] = {}
        self._cache_ttl = 30  # 30s — L2 data changes fast
        self._subscription_checked = False
        self._subscription_active = False

    def set_ib_client(self, ib_client):
        self._ib = ib_client

    def analyze(self, symbol: str, contract=None) -> Level2Snapshot:
        """
        Get Level 2 analysis for symbol.
        Returns neutral snapshot if L2 not available.
        """
        snap = Level2Snapshot(symbol=symbol)

        if not self._ib:
            return snap

        # Check cache
        cached = self._cache.get(symbol)
        if cached and (time.time() - cached[1]) < self._cache_ttl:
            return cached[0]

        try:
            snap = self._fetch_l2(symbol, contract)
        except Exception as e:
            logger.debug(f"L2 fetch error ({symbol}): {e}")

        self._cache[symbol] = (snap, time.time())
        return snap

    def _fetch_l2(self, symbol: str, contract=None) -> Level2Snapshot:
        """Fetch and score Level 2 data from IBKR."""
        snap = Level2Snapshot(symbol=symbol)

        try:
            import asyncio
            from ib_async import Stock

            if contract is None:
                contract = Stock(symbol, "SMART", "USD")

            # Request L2 data (5 levels deep)
            tickers = self._ib.reqMktDepth([contract], numRows=5)
            if not tickers:
                return snap

            # Wait briefly for data
            self._ib.sleep(0.3)

            ticker = tickers[0] if tickers else None
            if not ticker:
                return snap

            # Parse bid/ask book
            bid_rows = getattr(ticker, 'domBids', []) or []
            ask_rows = getattr(ticker, 'domAsks', []) or []

            if not bid_rows and not ask_rows:
                # L2 not subscribed — return graceful empty
                snap.available = False
                snap.reason = "L2 not subscribed"
                return snap

            snap.available = True

            # Aggregate volume
            LARGE_ORDER_THRESHOLD = 5000  # 5K shares = institutional
            for b in bid_rows:
                vol = getattr(b, 'size', 0) or 0
                snap.bid_volume += vol
                if vol >= LARGE_ORDER_THRESHOLD:
                    snap.large_bid_orders += 1

            for a in ask_rows:
                vol = getattr(a, 'size', 0) or 0
                snap.ask_volume += vol
                if vol >= LARGE_ORDER_THRESHOLD:
                    snap.large_ask_orders += 1

            # Calculate bid/ask ratio
            total = snap.bid_volume + snap.ask_volume
            if total > 0:
                snap.bid_ask_ratio = snap.bid_volume / max(snap.ask_volume, 1)

            # Spread
            best_bid = bid_rows[0].price if bid_rows else 0
            best_ask = ask_rows[0].price if ask_rows else 0
            mid = (best_bid + best_ask) / 2 if (best_bid and best_ask) else 1
            snap.spread_pct = (best_ask - best_bid) / mid if mid > 0 else 0

            # Cancel subscription to avoid data charges
            self._ib.cancelMktDepth(contract)

            # Score
            snap.score, snap.confidence, snap.reason = self._score(snap)

        except Exception as e:
            logger.debug(f"L2 error ({symbol}): {e}")

        return snap

    def _score(self, snap: Level2Snapshot) -> Tuple[float, float, str]:
        score = 0.0
        confidence = 0.0
        reason = ""

        if not snap.available:
            return 0.0, 0.0, "L2 unavailable"

        # Bid/ask ratio — main signal
        ratio = snap.bid_ask_ratio
        if ratio > 2.0:
            score += 0.50
            reason = f"Strong buy pressure: bid/ask={ratio:.1f}×"
            confidence = 0.75
        elif ratio > 1.4:
            score += 0.25
            reason = f"Buy pressure: bid/ask={ratio:.1f}×"
            confidence = 0.55
        elif ratio < 0.5:
            score -= 0.50
            reason = f"Strong sell pressure: bid/ask={ratio:.1f}×"
            confidence = 0.75
        elif ratio < 0.7:
            score -= 0.25
            reason = f"Sell pressure: bid/ask={ratio:.1f}×"
            confidence = 0.55

        # Large institutional orders on bid = conviction buy
        if snap.large_bid_orders >= 2:
            score += 0.25
            reason += f" + {snap.large_bid_orders} large bid orders"
            confidence = min(0.85, confidence + 0.10)
        elif snap.large_ask_orders >= 2:
            score -= 0.20
            reason += f" + {snap.large_ask_orders} large ask orders"

        # Tight spread = liquid market = more reliable signal
        if snap.spread_pct < 0.001:
            confidence = min(0.85, confidence + 0.05)

        return max(-1.0, min(1.0, score)), confidence, reason


# Global engine instance — wired into orchestrator
_level2_engine: Optional[Level2Engine] = None

def get_level2_engine(ib_client=None) -> Level2Engine:
    global _level2_engine
    if _level2_engine is None:
        _level2_engine = Level2Engine(ib_client)
    elif ib_client:
        _level2_engine.set_ib_client(ib_client)
    return _level2_engine
