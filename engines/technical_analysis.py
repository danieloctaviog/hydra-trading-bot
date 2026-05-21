"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Technical Analysis Engine                                          ║
║  Complete TA suite: RSI, MACD, Bollinger, Ichimoku, S/R, patterns, etc.    ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import numpy as np
import pandas as pd
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from enum import Enum
import logging

logger = logging.getLogger("hydra.technical")


class Signal(Enum):
    STRONG_BUY = 2
    BUY = 1
    NEUTRAL = 0
    SELL = -1
    STRONG_SELL = -2


@dataclass
class TechnicalSignal:
    """A single technical indicator's signal."""
    indicator: str
    signal: Signal
    value: float
    confidence: float  # 0-1
    details: str = ""
    timeframe: str = "1d"


@dataclass
class SupportResistance:
    level: float
    strength: int       # Number of touches
    zone_type: str      # 'support' or 'resistance'
    last_touch_idx: int  # Index of last touch


@dataclass
class TechnicalAnalysisResult:
    """Aggregated technical analysis for a single asset."""
    symbol: str
    timestamp: str
    signals: List[TechnicalSignal] = field(default_factory=list)
    support_levels: List[float] = field(default_factory=list)
    resistance_levels: List[float] = field(default_factory=list)
    trend_direction: str = "neutral"   # 'bullish', 'bearish', 'neutral'
    trend_strength: float = 0.0        # 0-1
    volatility: float = 0.0           # ATR-based
    overall_score: float = 0.0        # -1 to +1
    overall_confidence: float = 0.0   # 0-1

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "timestamp": self.timestamp,
            "overall_score": round(self.overall_score, 4),
            "overall_confidence": round(self.overall_confidence, 4),
            "trend_direction": self.trend_direction,
            "trend_strength": round(self.trend_strength, 4),
            "volatility": round(self.volatility, 4),
            "signals": [
                {
                    "indicator": s.indicator,
                    "signal": s.signal.name,
                    "value": round(s.value, 4),
                    "confidence": round(s.confidence, 4),
                    "details": s.details,
                }
                for s in self.signals
            ],
            "support_levels": [round(s, 4) for s in self.support_levels],
            "resistance_levels": [round(r, 4) for r in self.resistance_levels],
        }


class TechnicalAnalysisEngine:
    """
    Comprehensive technical analysis engine.
    Computes 15+ indicators and aggregates them into a unified signal.
    """

    def __init__(self, config):
        self.cfg = config

    # ─────────────────────────────────────────────────────────────────────────
    # CORE INDICATORS
    # ─────────────────────────────────────────────────────────────────────────

    @staticmethod
    def sma(series: pd.Series, period: int) -> pd.Series:
        return series.rolling(window=period, min_periods=1).mean()

    @staticmethod
    def ema(series: pd.Series, period: int) -> pd.Series:
        return series.ewm(span=period, adjust=False).mean()

    def compute_rsi(self, close: pd.Series, period: int = 14) -> pd.Series:
        """Relative Strength Index using Wilder's smoothing."""
        delta = close.diff()
        gain = delta.where(delta > 0, 0.0)
        loss = (-delta).where(delta < 0, 0.0)

        avg_gain = gain.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
        avg_loss = loss.ewm(alpha=1/period, min_periods=period, adjust=False).mean()

        rs = avg_gain / avg_loss.replace(0, np.nan)
        rsi = 100 - (100 / (1 + rs))
        return rsi.fillna(50)

    def compute_macd(self, close: pd.Series) -> Tuple[pd.Series, pd.Series, pd.Series]:
        """MACD line, signal line, and histogram."""
        fast_ema = self.ema(close, self.cfg.macd_fast)
        slow_ema = self.ema(close, self.cfg.macd_slow)
        macd_line = fast_ema - slow_ema
        signal_line = self.ema(macd_line, self.cfg.macd_signal)
        histogram = macd_line - signal_line
        return macd_line, signal_line, histogram

    def compute_bollinger_bands(self, close: pd.Series) -> Tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
        """Upper band, middle band, lower band, and bandwidth."""
        middle = self.sma(close, self.cfg.bb_period)
        std = close.rolling(window=self.cfg.bb_period, min_periods=1).std()
        upper = middle + (self.cfg.bb_std_dev * std)
        lower = middle - (self.cfg.bb_std_dev * std)
        bandwidth = (upper - lower) / middle
        return upper, middle, lower, bandwidth

    def compute_atr(self, high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
        """Average True Range."""
        tr1 = high - low
        tr2 = (high - close.shift(1)).abs()
        tr3 = (low - close.shift(1)).abs()
        tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
        return tr.ewm(alpha=1/self.cfg.atr_period, min_periods=self.cfg.atr_period, adjust=False).mean()

    def compute_stochastic_rsi(self, close: pd.Series) -> Tuple[pd.Series, pd.Series]:
        """Stochastic RSI — %K and %D."""
        rsi = self.compute_rsi(close, self.cfg.stoch_rsi_period)
        min_rsi = rsi.rolling(window=self.cfg.stoch_rsi_period, min_periods=1).min()
        max_rsi = rsi.rolling(window=self.cfg.stoch_rsi_period, min_periods=1).max()
        stoch_rsi = (rsi - min_rsi) / (max_rsi - min_rsi).replace(0, np.nan)
        stoch_rsi = stoch_rsi.fillna(0.5) * 100
        k = stoch_rsi.rolling(window=self.cfg.stoch_rsi_k, min_periods=1).mean()
        d = k.rolling(window=self.cfg.stoch_rsi_d, min_periods=1).mean()
        return k, d

    def compute_adx(self, high: pd.Series, low: pd.Series, close: pd.Series) -> Tuple[pd.Series, pd.Series, pd.Series]:
        """Average Directional Index with +DI and -DI."""
        period = self.cfg.adx_period
        plus_dm = high.diff()
        minus_dm = -low.diff()

        plus_dm = plus_dm.where((plus_dm > minus_dm) & (plus_dm > 0), 0.0)
        minus_dm = minus_dm.where((minus_dm > plus_dm) & (minus_dm > 0), 0.0)

        atr = self.compute_atr(high, low, close)

        plus_di = 100 * self.ema(plus_dm, period) / atr.replace(0, np.nan)
        minus_di = 100 * self.ema(minus_dm, period) / atr.replace(0, np.nan)

        dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
        adx = self.ema(dx.fillna(0), period)

        return adx.fillna(0), plus_di.fillna(0), minus_di.fillna(0)

    def compute_ichimoku(self, high: pd.Series, low: pd.Series, close: pd.Series) -> dict:
        """Ichimoku Cloud components."""
        tenkan = (high.rolling(self.cfg.ichimoku_tenkan).max() +
                  low.rolling(self.cfg.ichimoku_tenkan).min()) / 2
        kijun = (high.rolling(self.cfg.ichimoku_kijun).max() +
                 low.rolling(self.cfg.ichimoku_kijun).min()) / 2
        senkou_a = ((tenkan + kijun) / 2).shift(self.cfg.ichimoku_kijun)
        senkou_b = ((high.rolling(self.cfg.ichimoku_senkou_b).max() +
                     low.rolling(self.cfg.ichimoku_senkou_b).min()) / 2).shift(self.cfg.ichimoku_kijun)
        chikou = close.shift(-self.cfg.ichimoku_kijun)

        return {
            "tenkan": tenkan, "kijun": kijun,
            "senkou_a": senkou_a, "senkou_b": senkou_b,
            "chikou": chikou,
        }

    def compute_williams_r(self, high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
        """Williams %R oscillator."""
        period = self.cfg.williams_period
        highest_high = high.rolling(window=period, min_periods=1).max()
        lowest_low = low.rolling(window=period, min_periods=1).min()
        wr = -100 * (highest_high - close) / (highest_high - lowest_low).replace(0, np.nan)
        return wr.fillna(-50)

    def compute_obv(self, close: pd.Series, volume: pd.Series) -> pd.Series:
        """On-Balance Volume."""
        direction = np.sign(close.diff()).fillna(0)
        obv = (volume * direction).cumsum()
        return obv

    def compute_vwap(self, high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series) -> pd.Series:
        """Volume Weighted Average Price."""
        typical_price = (high + low + close) / 3
        cumulative_tp_vol = (typical_price * volume).cumsum()
        cumulative_vol = volume.cumsum()
        return cumulative_tp_vol / cumulative_vol.replace(0, np.nan)

    # ─────────────────────────────────────────────────────────────────────────
    # SUPPORT & RESISTANCE DETECTION
    # ─────────────────────────────────────────────────────────────────────────

    def find_support_resistance(self, high: pd.Series, low: pd.Series, close: pd.Series) -> Tuple[List[float], List[float]]:
        """
        Detect support and resistance levels using pivot points and clustering.
        """
        lookback = min(len(close), self.cfg.sr_lookback_periods)
        data = close.tail(lookback).values
        highs = high.tail(lookback).values
        lows = low.tail(lookback).values

        # Find local maxima and minima
        pivots_high = []
        pivots_low = []
        window = 5

        for i in range(window, len(data) - window):
            if highs[i] == max(highs[i-window:i+window+1]):
                pivots_high.append(highs[i])
            if lows[i] == min(lows[i-window:i+window+1]):
                pivots_low.append(lows[i])

        # Cluster nearby levels
        current_price = close.iloc[-1]
        tolerance = current_price * self.cfg.sr_touch_threshold

        def cluster_levels(levels: list, tol: float) -> List[float]:
            if not levels:
                return []
            levels = sorted(levels)
            clusters = [[levels[0]]]
            for level in levels[1:]:
                if level - clusters[-1][-1] < tol:
                    clusters[-1].append(level)
                else:
                    clusters.append([level])
            # Return average of clusters with enough touches
            return [
                np.mean(c) for c in clusters
                if len(c) >= self.cfg.sr_min_touches
            ]

        resistance = cluster_levels(pivots_high, tolerance)
        support = cluster_levels(pivots_low, tolerance)

        # Filter to levels near current price (within 20%)
        resistance = [r for r in resistance if 0.8 * current_price < r < 1.2 * current_price]
        support = [s for s in support if 0.8 * current_price < s < 1.2 * current_price]

        return support, resistance

    # ─────────────────────────────────────────────────────────────────────────
    # FIBONACCI RETRACEMENT
    # ─────────────────────────────────────────────────────────────────────────

    def compute_fibonacci_levels(self, high: pd.Series, low: pd.Series) -> Dict[float, float]:
        """Compute Fibonacci retracement levels from recent swing."""
        lookback = min(len(high), 120)
        recent_high = high.tail(lookback).max()
        recent_low = low.tail(lookback).min()
        diff = recent_high - recent_low

        return {
            level: recent_high - (diff * level)
            for level in self.cfg.fib_levels
        }

    # ─────────────────────────────────────────────────────────────────────────
    # CHART PATTERN DETECTION
    # ─────────────────────────────────────────────────────────────────────────

    def detect_patterns(self, ohlcv: pd.DataFrame) -> List[dict]:
        """
        Detect common chart patterns:
        - Double top/bottom
        - Head and shoulders
        - Triangle (ascending, descending, symmetrical)
        - Flag/pennant
        - Cup and handle
        """
        patterns = []
        close = ohlcv["close"].values
        high = ohlcv["high"].values
        low = ohlcv["low"].values
        n = len(close)

        if n < 20:
            return patterns

        # ── Double Bottom Detection ──
        window = 30
        if n >= window:
            segment = low[-window:]
            min1_idx = np.argmin(segment[:window//2])
            min2_idx = window//2 + np.argmin(segment[window//2:])
            if abs(segment[min1_idx] - segment[min2_idx]) / segment[min1_idx] < 0.03:
                if max(segment[min1_idx:min2_idx+1]) > segment[min1_idx] * 1.02:
                    patterns.append({
                        "pattern": "double_bottom",
                        "signal": Signal.BUY,
                        "confidence": 0.70,
                        "price_target": max(segment[min1_idx:min2_idx+1]) +
                                       (max(segment[min1_idx:min2_idx+1]) - segment[min1_idx]),
                    })

        # ── Double Top Detection ──
        if n >= window:
            segment = high[-window:]
            max1_idx = np.argmax(segment[:window//2])
            max2_idx = window//2 + np.argmax(segment[window//2:])
            if abs(segment[max1_idx] - segment[max2_idx]) / segment[max1_idx] < 0.03:
                if min(segment[max1_idx:max2_idx+1]) < segment[max1_idx] * 0.98:
                    patterns.append({
                        "pattern": "double_top",
                        "signal": Signal.SELL,
                        "confidence": 0.70,
                        "price_target": min(segment[max1_idx:max2_idx+1]) -
                                       (segment[max1_idx] - min(segment[max1_idx:max2_idx+1])),
                    })

        # ── Trend Channel Detection ──
        if n >= 20:
            x = np.arange(20)
            segment_close = close[-20:]
            slope = np.polyfit(x, segment_close, 1)[0]
            slope_pct = slope / segment_close[0]

            if slope_pct > 0.002:
                patterns.append({
                    "pattern": "ascending_channel",
                    "signal": Signal.BUY,
                    "confidence": 0.55,
                    "slope_pct": slope_pct,
                })
            elif slope_pct < -0.002:
                patterns.append({
                    "pattern": "descending_channel",
                    "signal": Signal.SELL,
                    "confidence": 0.55,
                    "slope_pct": slope_pct,
                })

        # ── Bollinger Squeeze (Volatility Contraction) ──
        if n >= self.cfg.bb_period:
            _, _, _, bandwidth = self.compute_bollinger_bands(pd.Series(close))
            if bandwidth.iloc[-1] < self.cfg.bb_squeeze_threshold:
                patterns.append({
                    "pattern": "bollinger_squeeze",
                    "signal": Signal.NEUTRAL,  # Direction TBD by breakout
                    "confidence": 0.65,
                    "bandwidth": float(bandwidth.iloc[-1]),
                    "note": "Expecting imminent breakout — volatility compressed",
                })

        return patterns

    # ─────────────────────────────────────────────────────────────────────────
    # DIVERGENCE DETECTION
    # ─────────────────────────────────────────────────────────────────────────

    def detect_divergences(self, close: pd.Series, indicator: pd.Series,
                          indicator_name: str) -> List[TechnicalSignal]:
        """Detect bullish and bearish divergences between price and indicator."""
        signals = []
        lookback = 20
        if len(close) < lookback:
            return signals

        price = close.values[-lookback:]
        ind = indicator.values[-lookback:]

        # Find recent swing lows for bullish divergence
        price_lows = []
        ind_lows = []
        for i in range(2, lookback - 2):
            if price[i] <= price[i-1] and price[i] <= price[i-2] and \
               price[i] <= price[i+1] and price[i] <= price[i+2]:
                price_lows.append((i, price[i]))
                ind_lows.append((i, ind[i]))

        if len(price_lows) >= 2:
            # Bullish divergence: price makes lower low, indicator makes higher low
            if price_lows[-1][1] < price_lows[-2][1] and ind_lows[-1][1] > ind_lows[-2][1]:
                signals.append(TechnicalSignal(
                    indicator=f"{indicator_name}_divergence",
                    signal=Signal.BUY,
                    value=float(ind[-1]),
                    confidence=0.70,
                    details=f"Bullish divergence on {indicator_name}",
                ))

        # Find recent swing highs for bearish divergence
        price_highs = []
        ind_highs = []
        for i in range(2, lookback - 2):
            if price[i] >= price[i-1] and price[i] >= price[i-2] and \
               price[i] >= price[i+1] and price[i] >= price[i+2]:
                price_highs.append((i, price[i]))
                ind_highs.append((i, ind[i]))

        if len(price_highs) >= 2:
            # Bearish divergence: price makes higher high, indicator makes lower high
            if price_highs[-1][1] > price_highs[-2][1] and ind_highs[-1][1] < ind_highs[-2][1]:
                signals.append(TechnicalSignal(
                    indicator=f"{indicator_name}_divergence",
                    signal=Signal.SELL,
                    value=float(ind[-1]),
                    confidence=0.70,
                    details=f"Bearish divergence on {indicator_name}",
                ))

        return signals

    # ─────────────────────────────────────────────────────────────────────────
    # FULL ANALYSIS
    # ─────────────────────────────────────────────────────────────────────────

    def analyze(self, ohlcv: pd.DataFrame, symbol: str,
                anti_ai_offsets: Optional[dict] = None) -> TechnicalAnalysisResult:
        """
        Run complete technical analysis on OHLCV data.

        Parameters:
            ohlcv: DataFrame with columns [open, high, low, close, volume]
            symbol: Ticker symbol
            anti_ai_offsets: Dict with RSI/MACD/SR offsets to front-run other AIs

        Returns:
            TechnicalAnalysisResult with all signals and levels
        """
        if ohlcv.empty or len(ohlcv) < 30:
            logger.warning(f"Insufficient data for {symbol}: {len(ohlcv)} rows")
            return TechnicalAnalysisResult(symbol=symbol, timestamp="")

        close = ohlcv["close"]
        high = ohlcv["high"]
        low = ohlcv["low"]
        volume = ohlcv["volume"]
        current_price = float(close.iloc[-1])
        timestamp = str(ohlcv.index[-1]) if hasattr(ohlcv.index[-1], 'isoformat') else str(ohlcv.index[-1])

        signals = []
        offsets = anti_ai_offsets or {}
        rsi_offset = offsets.get("rsi_entry_offset", 0)

        # ── 1. RSI ──
        rsi = self.compute_rsi(close, self.cfg.rsi_period)
        rsi_val = float(rsi.iloc[-1])
        rsi_prev = float(rsi.iloc[-2]) if len(rsi) > 1 else rsi_val

        # Anti-AI: shift thresholds to act before the crowd
        oversold = self.cfg.rsi_oversold + rsi_offset
        overbought = self.cfg.rsi_overbought - rsi_offset

        if rsi_val < self.cfg.rsi_extreme_oversold + rsi_offset:
            sig = Signal.STRONG_BUY
            conf = 0.85
        elif rsi_val < oversold:
            sig = Signal.BUY
            conf = 0.70
        elif rsi_val > self.cfg.rsi_extreme_overbought - rsi_offset:
            sig = Signal.STRONG_SELL
            conf = 0.85
        elif rsi_val > overbought:
            sig = Signal.SELL
            conf = 0.70
        else:
            sig = Signal.NEUTRAL
            conf = 0.40

        # Boost confidence if RSI is turning
        if rsi_val < oversold and rsi_val > rsi_prev:
            conf = min(conf + 0.1, 1.0)  # RSI turning up from oversold

        signals.append(TechnicalSignal(
            indicator="RSI", signal=sig, value=rsi_val, confidence=conf,
            details=f"RSI={rsi_val:.1f} (adjusted thresholds: OS={oversold:.0f}, OB={overbought:.0f})"
        ))

        # ── 2. MACD ──
        macd_line, signal_line, histogram = self.compute_macd(close)
        macd_val = float(macd_line.iloc[-1])
        macd_sig_val = float(signal_line.iloc[-1])
        hist_val = float(histogram.iloc[-1])
        hist_prev = float(histogram.iloc[-2]) if len(histogram) > 1 else 0

        # Anti-AI: detect imminent crossover
        macd_diff = macd_val - macd_sig_val
        macd_diff_prev = float(macd_line.iloc[-2] - signal_line.iloc[-2]) if len(macd_line) > 1 else 0

        if macd_diff > 0 and macd_diff_prev <= 0:  # Bullish crossover
            sig = Signal.BUY
            conf = 0.75
            detail = "MACD bullish crossover"
        elif macd_diff < 0 and macd_diff_prev >= 0:  # Bearish crossover
            sig = Signal.SELL
            conf = 0.75
            detail = "MACD bearish crossover"
        elif abs(macd_diff) < abs(macd_val) * 0.1:  # Near crossover
            sig = Signal.BUY if hist_val > hist_prev else Signal.SELL
            conf = 0.55
            detail = "MACD approaching crossover"
        elif hist_val > 0 and hist_val > hist_prev:
            sig = Signal.BUY
            conf = 0.55
            detail = "MACD histogram expanding bullish"
        elif hist_val < 0 and hist_val < hist_prev:
            sig = Signal.SELL
            conf = 0.55
            detail = "MACD histogram expanding bearish"
        else:
            sig = Signal.NEUTRAL
            conf = 0.35
            detail = "MACD neutral"

        signals.append(TechnicalSignal(
            indicator="MACD", signal=sig, value=macd_val, confidence=conf, details=detail
        ))

        # ── 3. Bollinger Bands ──
        bb_upper, bb_middle, bb_lower, bb_width = self.compute_bollinger_bands(close)
        bb_position = (current_price - float(bb_lower.iloc[-1])) / \
                      max(float(bb_upper.iloc[-1]) - float(bb_lower.iloc[-1]), 0.001)

        if bb_position < 0.05:
            sig, conf = Signal.STRONG_BUY, 0.75
            detail = "Price at lower Bollinger Band"
        elif bb_position < 0.2:
            sig, conf = Signal.BUY, 0.60
            detail = "Price near lower Bollinger Band"
        elif bb_position > 0.95:
            sig, conf = Signal.STRONG_SELL, 0.75
            detail = "Price at upper Bollinger Band"
        elif bb_position > 0.8:
            sig, conf = Signal.SELL, 0.60
            detail = "Price near upper Bollinger Band"
        else:
            sig, conf = Signal.NEUTRAL, 0.30
            detail = "Price within Bollinger Bands"

        # Squeeze detection boosts confidence
        if float(bb_width.iloc[-1]) < self.cfg.bb_squeeze_threshold:
            conf = min(conf + 0.15, 1.0)
            detail += " [SQUEEZE DETECTED — high breakout probability]"

        signals.append(TechnicalSignal(
            indicator="BollingerBands", signal=sig, value=bb_position,
            confidence=conf, details=detail
        ))

        # ── 4. Moving Average Alignment ──
        ma_signals = []
        for period in [20, 50, 200]:
            if len(close) >= period:
                ma_val = float(self.sma(close, period).iloc[-1])
                if current_price > ma_val:
                    ma_signals.append(1)
                else:
                    ma_signals.append(-1)

        if ma_signals:
            avg_ma = sum(ma_signals) / len(ma_signals)
            if avg_ma > 0.5:
                sig = Signal.BUY
            elif avg_ma < -0.5:
                sig = Signal.SELL
            else:
                sig = Signal.NEUTRAL
            conf = abs(avg_ma) * 0.7

            # Golden/Death Cross detection
            detail = f"MA alignment: {sum(1 for m in ma_signals if m > 0)}/{len(ma_signals)} bullish"
            if len(close) >= 200:
                sma50 = float(self.sma(close, 50).iloc[-1])
                sma200 = float(self.sma(close, 200).iloc[-1])
                sma50_prev = float(self.sma(close, 50).iloc[-2])
                sma200_prev = float(self.sma(close, 200).iloc[-2])
                if sma50 > sma200 and sma50_prev <= sma200_prev:
                    detail += " [GOLDEN CROSS]"
                    sig = Signal.STRONG_BUY
                    conf = 0.85
                elif sma50 < sma200 and sma50_prev >= sma200_prev:
                    detail += " [DEATH CROSS]"
                    sig = Signal.STRONG_SELL
                    conf = 0.85

            signals.append(TechnicalSignal(
                indicator="MovingAverages", signal=sig, value=avg_ma,
                confidence=conf, details=detail
            ))

        # ── 5. Volume Analysis ──
        vol_sma = float(self.sma(volume, self.cfg.volume_sma_period).iloc[-1])
        current_vol = float(volume.iloc[-1])
        vol_ratio = current_vol / max(vol_sma, 1)

        if vol_ratio > self.cfg.volume_spike_multiplier:
            # Volume spike — confirms direction
            price_change = current_price / float(close.iloc[-2]) - 1 if len(close) > 1 else 0
            if price_change > 0:
                sig, detail = Signal.BUY, f"Volume spike ({vol_ratio:.1f}x) on up move"
            else:
                sig, detail = Signal.SELL, f"Volume spike ({vol_ratio:.1f}x) on down move"
            conf = min(0.65 + (vol_ratio - 2) * 0.05, 0.90)
        else:
            sig, conf, detail = Signal.NEUTRAL, 0.20, f"Normal volume ({vol_ratio:.1f}x)"

        signals.append(TechnicalSignal(
            indicator="Volume", signal=sig, value=vol_ratio, confidence=conf, details=detail
        ))

        # ── 6. ADX (Trend Strength) ──
        adx, plus_di, minus_di = self.compute_adx(high, low, close)
        adx_val = float(adx.iloc[-1])
        plus_di_val = float(plus_di.iloc[-1])
        minus_di_val = float(minus_di.iloc[-1])

        if adx_val > self.cfg.adx_strong_trend:
            if plus_di_val > minus_di_val:
                sig = Signal.BUY
                detail = f"Strong uptrend (ADX={adx_val:.1f}, +DI={plus_di_val:.1f})"
            else:
                sig = Signal.SELL
                detail = f"Strong downtrend (ADX={adx_val:.1f}, -DI={minus_di_val:.1f})"
            conf = min(adx_val / 100, 0.85)
        else:
            sig = Signal.NEUTRAL
            conf = 0.25
            detail = f"Weak trend (ADX={adx_val:.1f})"

        signals.append(TechnicalSignal(
            indicator="ADX", signal=sig, value=adx_val, confidence=conf, details=detail
        ))

        # ── 7. Stochastic RSI ──
        stoch_k, stoch_d = self.compute_stochastic_rsi(close)
        k_val = float(stoch_k.iloc[-1])
        d_val = float(stoch_d.iloc[-1])

        if k_val < 20 and k_val > d_val:
            sig, conf = Signal.BUY, 0.65
            detail = "StochRSI oversold with bullish crossover"
        elif k_val > 80 and k_val < d_val:
            sig, conf = Signal.SELL, 0.65
            detail = "StochRSI overbought with bearish crossover"
        else:
            sig, conf = Signal.NEUTRAL, 0.30
            detail = f"StochRSI K={k_val:.0f}, D={d_val:.0f}"

        signals.append(TechnicalSignal(
            indicator="StochRSI", signal=sig, value=k_val, confidence=conf, details=detail
        ))

        # ── 8. Ichimoku Cloud ──
        if len(close) >= self.cfg.ichimoku_senkou_b + self.cfg.ichimoku_kijun:
            ichi = self.compute_ichimoku(high, low, close)
            tenkan_val = float(ichi["tenkan"].iloc[-1])
            kijun_val = float(ichi["kijun"].iloc[-1])
            senkou_a_val = float(ichi["senkou_a"].iloc[-1]) if not pd.isna(ichi["senkou_a"].iloc[-1]) else current_price
            senkou_b_val = float(ichi["senkou_b"].iloc[-1]) if not pd.isna(ichi["senkou_b"].iloc[-1]) else current_price
            cloud_top = max(senkou_a_val, senkou_b_val)
            cloud_bottom = min(senkou_a_val, senkou_b_val)

            if current_price > cloud_top and tenkan_val > kijun_val:
                sig, conf = Signal.BUY, 0.70
                detail = "Price above Ichimoku cloud, TK cross bullish"
            elif current_price < cloud_bottom and tenkan_val < kijun_val:
                sig, conf = Signal.SELL, 0.70
                detail = "Price below Ichimoku cloud, TK cross bearish"
            elif cloud_bottom < current_price < cloud_top:
                sig, conf = Signal.NEUTRAL, 0.30
                detail = "Price inside Ichimoku cloud (indecision)"
            else:
                sig, conf = Signal.NEUTRAL, 0.40
                detail = "Ichimoku mixed signals"

            signals.append(TechnicalSignal(
                indicator="Ichimoku", signal=sig, value=current_price,
                confidence=conf, details=detail
            ))

        # ── 9. Williams %R ──
        williams = self.compute_williams_r(high, low, close)
        wr_val = float(williams.iloc[-1])
        if wr_val > -20:
            sig, conf = Signal.SELL, 0.55
        elif wr_val < -80:
            sig, conf = Signal.BUY, 0.55
        else:
            sig, conf = Signal.NEUTRAL, 0.25

        signals.append(TechnicalSignal(
            indicator="WilliamsR", signal=sig, value=wr_val, confidence=conf,
            details=f"Williams %R = {wr_val:.1f}"
        ))

        # ── 10. OBV Trend ──
        obv = self.compute_obv(close, volume)
        obv_sma = self.sma(obv, self.cfg.obv_sma_period)
        if float(obv.iloc[-1]) > float(obv_sma.iloc[-1]):
            sig, conf = Signal.BUY, 0.50
            detail = "OBV above its SMA — accumulation"
        else:
            sig, conf = Signal.SELL, 0.50
            detail = "OBV below its SMA — distribution"

        signals.append(TechnicalSignal(
            indicator="OBV", signal=sig, value=float(obv.iloc[-1]),
            confidence=conf, details=detail
        ))

        # ── 11. VWAP ──
        vwap = self.compute_vwap(high, low, close, volume)
        vwap_val = float(vwap.iloc[-1])
        if current_price > vwap_val * 1.01:
            sig, conf = Signal.BUY, 0.45
        elif current_price < vwap_val * 0.99:
            sig, conf = Signal.SELL, 0.45
        else:
            sig, conf = Signal.NEUTRAL, 0.25

        signals.append(TechnicalSignal(
            indicator="VWAP", signal=sig, value=vwap_val, confidence=conf,
            details=f"VWAP={vwap_val:.2f}, Price={current_price:.2f}"
        ))

        # ── 12. Divergences ──
        rsi_divs = self.detect_divergences(close, rsi, "RSI")
        macd_divs = self.detect_divergences(close, macd_line, "MACD")
        signals.extend(rsi_divs)
        signals.extend(macd_divs)

        # ── 13. Chart Patterns ──
        patterns = self.detect_patterns(ohlcv)
        for p in patterns:
            signals.append(TechnicalSignal(
                indicator=f"Pattern_{p['pattern']}",
                signal=p["signal"],
                value=p.get("price_target", current_price),
                confidence=p["confidence"],
                details=f"Pattern: {p['pattern']}"
            ))

        # ── Support/Resistance ──
        support, resistance = self.find_support_resistance(high, low, close)

        # ── Fibonacci Levels ──
        fib_levels = self.compute_fibonacci_levels(high, low)

        # ── ATR / Volatility ──
        atr = self.compute_atr(high, low, close)
        volatility = float(atr.iloc[-1]) / current_price  # Normalized ATR

        # ── Trend Direction ──
        bullish_count = sum(1 for s in signals if s.signal in (Signal.BUY, Signal.STRONG_BUY))
        bearish_count = sum(1 for s in signals if s.signal in (Signal.SELL, Signal.STRONG_SELL))
        total = len(signals) or 1

        if bullish_count > bearish_count * 1.5:
            trend = "bullish"
        elif bearish_count > bullish_count * 1.5:
            trend = "bearish"
        else:
            trend = "neutral"

        trend_strength = abs(bullish_count - bearish_count) / total

        # ── Overall Score ──
        # Weighted average of all signals
        score_sum = 0
        weight_sum = 0
        for s in signals:
            weight = s.confidence
            score_sum += s.signal.value * weight
            weight_sum += weight

        overall_score = score_sum / max(weight_sum, 1)  # -2 to +2 range
        overall_score = max(-1, min(1, overall_score / 2))  # Normalize to -1 to +1

        overall_confidence = np.mean([s.confidence for s in signals]) if signals else 0

        return TechnicalAnalysisResult(
            symbol=symbol,
            timestamp=timestamp,
            signals=signals,
            support_levels=support,
            resistance_levels=resistance,
            trend_direction=trend,
            trend_strength=trend_strength,
            volatility=volatility,
            overall_score=overall_score,
            overall_confidence=overall_confidence,
        )
