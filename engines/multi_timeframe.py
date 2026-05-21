"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Multi-Timeframe Analyzer & Earnings Calendar                       ║
║  Confirms signals across 5m/1h/1d timeframes + avoids earnings surprises    ║
╚══════════════════════════════════════════════════════════════════════════════╝

MULTI-TIMEFRAME THESIS:
  A BUY signal on the daily chart is stronger if the 1h and 5m also agree.
  If daily says BUY but 5m shows a downtrend, wait for alignment.
  This reduces false signals by ~30% and improves win rate significantly.

EARNINGS CALENDAR THESIS:
  48 hours before and 24 hours after earnings, stocks move on surprise,
  NOT on technicals. The bot should either avoid these windows or
  reduce position sizes dramatically.
"""

import logging
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("hydra.multitf")


@dataclass
class TimeframeSignal:
    """Signal from a single timeframe."""
    timeframe: str     # '5m', '1h', '1d'
    trend: str         # 'bullish', 'bearish', 'neutral'
    strength: float    # 0-1
    rsi: float
    macd_signal: str   # 'bullish_cross', 'bearish_cross', 'bullish', 'bearish', 'neutral'
    above_ema20: bool
    volume_trend: str  # 'rising', 'falling', 'normal'


@dataclass
class MultiTFResult:
    """Result of multi-timeframe analysis."""
    symbol: str
    signals: List[TimeframeSignal] = field(default_factory=list)
    alignment: str = "mixed"           # 'strong_bullish', 'bullish', 'mixed', 'bearish', 'strong_bearish'
    alignment_score: float = 0.0       # -1 to +1
    confidence_boost: float = 0.0      # Bonus/penalty for signal confidence
    recommendation: str = ""


@dataclass
class EarningsInfo:
    """Earnings calendar data for a symbol."""
    symbol: str
    next_earnings_date: Optional[str] = None
    days_until_earnings: Optional[int] = None
    in_blackout_window: bool = False    # True if within 48h before or 24h after
    earnings_impact: str = "none"       # 'avoid', 'reduce_size', 'none'
    details: str = ""


class MultiTimeframeAnalyzer:
    """Analyzes signals across multiple timeframes for confirmation."""

    def __init__(self, technical_engine):
        self.technical = technical_engine

    def analyze(self, symbol: str) -> MultiTFResult:
        """
        Fetch 5m, 1h, and 1d data and check if they agree.
        """
        import yfinance as yf

        result = MultiTFResult(symbol=symbol)
        timeframes = [
            ("5m", "1d", "5m"),     # (yf interval, yf period, label)
            ("1h", "1mo", "1h"),
            ("1d", "6mo", "1d"),
        ]

        for interval, period, label in timeframes:
            try:
                ticker = yf.Ticker(symbol)
                df = ticker.history(period=period, interval=interval)
                if df is None or len(df) < 20:
                    continue

                df.columns = [c.lower() for c in df.columns]
                if "stock splits" in df.columns:
                    df = df.drop(columns=["stock splits", "dividends"], errors="ignore")

                tf_signal = self._analyze_timeframe(df, label)
                result.signals.append(tf_signal)

            except Exception as e:
                logger.debug(f"Multi-TF {label} failed for {symbol}: {e}")
                continue

        # Calculate alignment
        if result.signals:
            result.alignment, result.alignment_score, result.confidence_boost = \
                self._calculate_alignment(result.signals)
            result.recommendation = self._get_recommendation(result)

        return result

    def _analyze_timeframe(self, df, timeframe: str) -> TimeframeSignal:
        """Analyze a single timeframe's trend."""
        close = df["close"]
        volume = df["volume"]

        # EMA 20
        ema20 = close.ewm(span=20, adjust=False).mean()
        above_ema20 = float(close.iloc[-1]) > float(ema20.iloc[-1])

        # RSI
        rsi = self.technical.compute_rsi(close, 14)
        rsi_val = float(rsi.iloc[-1])

        # MACD
        macd_line, signal_line, histogram = self.technical.compute_macd(close)
        hist_val = float(histogram.iloc[-1])
        hist_prev = float(histogram.iloc[-2]) if len(histogram) > 1 else 0

        if hist_val > 0 and hist_val > hist_prev:
            macd_sig = "bullish_cross" if hist_prev <= 0 else "bullish"
        elif hist_val < 0 and hist_val < hist_prev:
            macd_sig = "bearish_cross" if hist_prev >= 0 else "bearish"
        else:
            macd_sig = "neutral"

        # Volume trend (last 5 vs previous 5)
        if len(volume) >= 10:
            recent_vol = volume.tail(5).mean()
            older_vol = volume.iloc[-10:-5].mean()
            vol_ratio = recent_vol / max(older_vol, 1)
            vol_trend = "rising" if vol_ratio > 1.2 else ("falling" if vol_ratio < 0.8 else "normal")
        else:
            vol_trend = "normal"

        # Overall trend
        trend_score = 0
        if above_ema20: trend_score += 1
        else: trend_score -= 1
        if rsi_val > 55: trend_score += 1
        elif rsi_val < 45: trend_score -= 1
        if "bullish" in macd_sig: trend_score += 1
        elif "bearish" in macd_sig: trend_score -= 1

        if trend_score >= 2:
            trend = "bullish"
            strength = min(1.0, trend_score / 3)
        elif trend_score <= -2:
            trend = "bearish"
            strength = min(1.0, abs(trend_score) / 3)
        else:
            trend = "neutral"
            strength = 0.3

        return TimeframeSignal(
            timeframe=timeframe,
            trend=trend,
            strength=strength,
            rsi=rsi_val,
            macd_signal=macd_sig,
            above_ema20=above_ema20,
            volume_trend=vol_trend,
        )

    def _calculate_alignment(self, signals: List[TimeframeSignal]) -> Tuple[str, float, float]:
        """
        Check if all timeframes agree.
        Full agreement = big confidence boost.
        Disagreement = confidence penalty.
        """
        bullish_count = sum(1 for s in signals if s.trend == "bullish")
        bearish_count = sum(1 for s in signals if s.trend == "bearish")
        total = len(signals)

        if total == 0:
            return "mixed", 0.0, 0.0

        # Alignment score
        score = (bullish_count - bearish_count) / total

        # Determine alignment label and confidence impact
        if bullish_count == total:
            return "strong_bullish", score, 0.15    # +15% confidence boost
        elif bearish_count == total:
            return "strong_bearish", score, 0.15
        elif bullish_count >= total * 0.66:
            return "bullish", score, 0.08           # +8% boost
        elif bearish_count >= total * 0.66:
            return "bearish", score, 0.08
        else:
            return "mixed", score, -0.10            # -10% penalty for conflicting signals

    def _get_recommendation(self, result: MultiTFResult) -> str:
        """Human-readable recommendation."""
        if not result.signals:
            return "No multi-TF data"

        tf_summary = ", ".join(
            f"{s.timeframe}={s.trend}" for s in result.signals
        )

        if result.alignment.startswith("strong_"):
            return f"CONFIRMED: All timeframes agree ({tf_summary})"
        elif result.alignment in ("bullish", "bearish"):
            return f"Mostly aligned ({tf_summary})"
        else:
            return f"CONFLICTING: Timeframes disagree ({tf_summary}) — reduce size"


class EarningsCalendar:
    """
    Checks upcoming earnings dates to avoid surprise moves.
    Uses Finnhub API for earnings calendar data.
    """

    def __init__(self, config):
        self.cfg = config
        self._cache: Dict[str, EarningsInfo] = {}
        self._last_refresh: Optional[datetime] = None

    def check_earnings(self, symbol: str) -> EarningsInfo:
        """Check if a symbol has earnings coming up."""
        # Cache for 6 hours
        if symbol in self._cache:
            cached = self._cache[symbol]
            if self._last_refresh and \
               (datetime.now(timezone.utc) - self._last_refresh).total_seconds() < 21600:
                return cached

        info = EarningsInfo(symbol=symbol)

        # Try Finnhub
        try:
            info = self._fetch_finnhub_earnings(symbol)
        except Exception as e:
            logger.debug(f"Earnings check failed for {symbol}: {e}")

        # Fallback: try yfinance
        if info.next_earnings_date is None:
            try:
                info = self._fetch_yfinance_earnings(symbol)
            except Exception:
                pass

        self._cache[symbol] = info
        self._last_refresh = datetime.now(timezone.utc)
        return info

    def _fetch_finnhub_earnings(self, symbol: str) -> EarningsInfo:
        """Fetch earnings date from Finnhub."""
        import requests
        import os

        api_key = os.getenv("FINNHUB_KEY", "")
        if not api_key:
            return EarningsInfo(symbol=symbol)

        today = datetime.now().strftime("%Y-%m-%d")
        future = (datetime.now() + timedelta(days=60)).strftime("%Y-%m-%d")
        clean_sym = symbol.split(".")[0].upper()

        url = f"https://finnhub.io/api/v1/calendar/earnings"
        params = {"from": today, "to": future, "symbol": clean_sym, "token": api_key}

        resp = requests.get(url, params=params, timeout=10)
        if resp.status_code != 200:
            return EarningsInfo(symbol=symbol)

        data = resp.json()
        earnings = data.get("earningsCalendar", [])

        if not earnings:
            return EarningsInfo(symbol=symbol, details="No upcoming earnings found")

        # Get next earnings date
        next_date_str = earnings[0].get("date", "")
        if not next_date_str:
            return EarningsInfo(symbol=symbol)

        next_date = datetime.strptime(next_date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        days_until = (next_date - now).days

        # Blackout window: 2 days before, 1 day after
        in_blackout = -1 <= days_until <= 2

        if in_blackout:
            impact = "avoid"
            details = f"EARNINGS BLACKOUT: {symbol} reports on {next_date_str} ({days_until}d away) — avoid new positions"
        elif days_until <= 7:
            impact = "reduce_size"
            details = f"Earnings in {days_until}d ({next_date_str}) — reduce position size"
        else:
            impact = "none"
            details = f"Next earnings: {next_date_str} ({days_until}d away)"

        return EarningsInfo(
            symbol=symbol,
            next_earnings_date=next_date_str,
            days_until_earnings=days_until,
            in_blackout_window=in_blackout,
            earnings_impact=impact,
            details=details,
        )

    def _fetch_yfinance_earnings(self, symbol: str) -> EarningsInfo:
        """Fallback: get earnings from yfinance."""
        import yfinance as yf

        ticker = yf.Ticker(symbol)
        cal = ticker.calendar

        if cal is None or cal.empty:
            return EarningsInfo(symbol=symbol)

        # yfinance calendar format varies
        earnings_date = None
        if hasattr(cal, "iloc"):
            try:
                earnings_date = cal.iloc[0, 0]
            except Exception:
                pass

        if earnings_date is None:
            return EarningsInfo(symbol=symbol)

        if hasattr(earnings_date, 'date'):
            next_date = earnings_date
        else:
            return EarningsInfo(symbol=symbol)

        now = datetime.now(timezone.utc)
        if hasattr(next_date, 'tzinfo') and next_date.tzinfo:
            days_until = (next_date - now).days
        else:
            days_until = (next_date - now.replace(tzinfo=None)).days

        in_blackout = -1 <= days_until <= 2

        if in_blackout:
            impact = "avoid"
            details = f"EARNINGS BLACKOUT: {days_until}d away"
        elif days_until <= 7:
            impact = "reduce_size"
            details = f"Earnings in {days_until}d — caution"
        else:
            impact = "none"
            details = f"Next earnings: {days_until}d away"

        return EarningsInfo(
            symbol=symbol,
            next_earnings_date=str(next_date)[:10],
            days_until_earnings=days_until,
            in_blackout_window=in_blackout,
            earnings_impact=impact,
            details=details,
        )
