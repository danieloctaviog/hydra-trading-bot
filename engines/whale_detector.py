"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Institutional & Whale Detection Engine                             ║
║  Detect big money footprints: volume anomalies, accumulation/distribution   ║
║  patterns, and smart money flow signals                                     ║
╚══════════════════════════════════════════════════════════════════════════════╝

THESIS: Institutions control ~90% of daily volume. They can't hide completely.
Even through dark pools, their activity leaves traces:
  - Volume spikes without news = stealth accumulation
  - Price holding on high volume = institutional support
  - Sudden volume at key levels = block trades
  - Divergence between price and volume = distribution into strength

We can't see dark pool data directly (costs $$$), but we CAN detect the
footprints they leave in public price/volume data.
"""

import logging
import numpy as np
from dataclasses import dataclass, field
from typing import List, Optional, Tuple
import pandas as pd

logger = logging.getLogger("hydra.whale")


@dataclass
class WhaleSignal:
    """A detected institutional/whale activity signal."""
    symbol: str
    signal_type: str      # 'accumulation', 'distribution', 'block_support', 'smart_money_divergence', 'sweep'
    direction: str        # 'bullish', 'bearish'
    strength: float       # 0-1
    confidence: float     # 0-1
    details: str


class WhaleDetector:
    """
    Detects institutional trading footprints from public price/volume data.
    """

    def analyze(self, ohlcv: pd.DataFrame, symbol: str) -> List[WhaleSignal]:
        """Run all whale detection algorithms on OHLCV data."""
        signals = []

        if ohlcv is None or len(ohlcv) < 20:
            return signals

        close = ohlcv["close"]
        volume = ohlcv["volume"]
        high = ohlcv["high"]
        low = ohlcv["low"]

        # 1. Stealth accumulation: volume rising, price flat/slightly up
        signals.extend(self._detect_accumulation(close, volume, symbol))

        # 2. Distribution: price up on declining volume (smart money selling into rally)
        signals.extend(self._detect_distribution(close, volume, symbol))

        # 3. Block support: price held at specific level on massive volume
        signals.extend(self._detect_block_support(close, high, low, volume, symbol))

        # 4. Volume climax: extreme volume spike often marks reversal
        signals.extend(self._detect_volume_climax(close, volume, symbol))

        # 5. Smart money divergence: OBV diverging from price
        signals.extend(self._detect_smart_money_divergence(close, volume, symbol))

        # 6. Institutional time patterns: unusual volume at open/close
        signals.extend(self._detect_institutional_timing(ohlcv, symbol))

        return signals

    def _detect_accumulation(self, close: pd.Series, volume: pd.Series,
                            symbol: str) -> List[WhaleSignal]:
        """
        Stealth accumulation: volume trending up while price stays flat.
        Institutions buying gradually without pushing price up.
        """
        signals = []
        lookback = 10

        if len(close) < lookback + 5:
            return signals

        # Compare recent volume to older volume
        recent_vol = volume.tail(lookback).mean()
        older_vol = volume.iloc[-(lookback*2):-(lookback)].mean()
        vol_trend = (recent_vol - older_vol) / max(older_vol, 1)

        # Price change over same period
        price_change = (float(close.iloc[-1]) - float(close.iloc[-lookback])) / float(close.iloc[-lookback])

        # Accumulation: volume up 60%+ (was 30%), price change under 5% (was 3%)
        # Higher bar avoids triggering on normal daily volume variance
        if vol_trend > 0.60 and abs(price_change) < 0.05:
            signals.append(WhaleSignal(
                symbol=symbol,
                signal_type="accumulation",
                direction="bullish",
                strength=min(1.0, vol_trend),
                confidence=0.65,
                details=f"Vol up {vol_trend:.0%} over {lookback}d while price flat ({price_change:+.1%}) — stealth accumulation",
            ))
        # Reverse: volume up 60%+, price dropping 5%+ = stealth selling
        elif vol_trend > 0.60 and price_change < -0.05:
            signals.append(WhaleSignal(
                symbol=symbol,
                signal_type="stealth_selling",
                direction="bearish",
                strength=min(1.0, vol_trend),
                confidence=0.60,
                details=f"Vol up {vol_trend:.0%} with price dropping ({price_change:+.1%}) — institutional selling",
            ))

        return signals

    def _detect_distribution(self, close: pd.Series, volume: pd.Series,
                            symbol: str) -> List[WhaleSignal]:
        """
        Distribution: price rising on declining volume.
        Smart money selling into strength while retail buys.
        """
        signals = []
        lookback = 10

        if len(close) < lookback + 5:
            return signals

        # Volume trend
        recent_vol = volume.tail(lookback).mean()
        older_vol = volume.iloc[-(lookback*2):-(lookback)].mean()
        vol_trend = (recent_vol - older_vol) / max(older_vol, 1)

        # Price trend
        prices = close.tail(lookback).values
        x = np.arange(lookback)
        slope = np.polyfit(x, prices, 1)[0]
        price_trend = slope / prices[0]

        # Rising price + falling volume = distribution
        # Price must be rising more decisively (0.004 vs 0.002), vol falling harder (-25% vs -15%)
        if price_trend > 0.004 and vol_trend < -0.25:
            signals.append(WhaleSignal(
                symbol=symbol,
                signal_type="distribution",
                direction="bearish",
                strength=min(1.0, abs(vol_trend)),
                confidence=0.60,
                details=f"Price rising but vol declining {vol_trend:.0%} — smart money distributing",
            ))
        # Falling price + falling volume = weak selling (may bounce)
        elif price_trend < -0.004 and vol_trend < -0.35:
            signals.append(WhaleSignal(
                symbol=symbol,
                signal_type="weak_selling",
                direction="bullish",
                strength=min(0.5, abs(vol_trend) * 0.5),
                confidence=0.45,
                details=f"Sell-off on declining volume — selling exhaustion, possible bounce",
            ))

        return signals

    def _detect_block_support(self, close: pd.Series, high: pd.Series,
                              low: pd.Series, volume: pd.Series,
                              symbol: str) -> List[WhaleSignal]:
        """
        Block support/resistance: price tests a level on huge volume and holds.
        Indicates institutional limit orders defending a price.
        """
        signals = []

        if len(close) < 5:
            return signals

        avg_vol = volume.tail(20).mean()
        last_vol = float(volume.iloc[-1])
        last_close = float(close.iloc[-1])
        last_low = float(low.iloc[-1])
        last_high = float(high.iloc[-1])

        # High volume candle with long lower wick = institutional buying
        body = abs(last_close - float(close.iloc[-2]))  # Simplified
        lower_wick = last_close - last_low if last_close > float(close.iloc[-2]) else 0
        candle_range = last_high - last_low

        if candle_range > 0 and last_vol > avg_vol * 2:
            wick_ratio = lower_wick / candle_range
            if wick_ratio > 0.6:  # Long lower wick
                signals.append(WhaleSignal(
                    symbol=symbol,
                    signal_type="block_support",
                    direction="bullish",
                    strength=min(1.0, (last_vol / avg_vol - 1) * 0.3),
                    confidence=0.70,
                    details=f"Hammer on {last_vol/avg_vol:.1f}x volume — institutional buying at ${last_low:.2f}",
                ))

        return signals

    def _detect_volume_climax(self, close: pd.Series, volume: pd.Series,
                              symbol: str) -> List[WhaleSignal]:
        """
        Volume climax: extreme volume spike (>3x average).
        Often marks capitulation (bottom) or euphoria (top).
        """
        signals = []

        if len(volume) < 20:
            return signals

        avg_vol = volume.tail(20).mean()
        last_vol = float(volume.iloc[-1])
        last_change = (float(close.iloc[-1]) - float(close.iloc[-2])) / float(close.iloc[-2])

        if last_vol > avg_vol * 3:
            if last_change < -0.03:
                # Extreme volume on big drop = capitulation (often a bottom)
                signals.append(WhaleSignal(
                    symbol=symbol,
                    signal_type="capitulation",
                    direction="bullish",
                    strength=min(1.0, last_vol / avg_vol * 0.2),
                    confidence=0.55,
                    details=f"Volume climax {last_vol/avg_vol:.1f}x on {last_change:.1%} drop — possible capitulation bottom",
                ))
            elif last_change > 0.03:
                # Extreme volume on big up = possible blow-off top
                signals.append(WhaleSignal(
                    symbol=symbol,
                    signal_type="blowoff_top",
                    direction="bearish",
                    strength=min(0.7, last_vol / avg_vol * 0.15),
                    confidence=0.50,
                    details=f"Volume climax {last_vol/avg_vol:.1f}x on {last_change:.1%} rally — possible blow-off top",
                ))

        return signals

    def _detect_smart_money_divergence(self, close: pd.Series, volume: pd.Series,
                                       symbol: str) -> List[WhaleSignal]:
        """
        OBV (On-Balance Volume) diverging from price.
        If OBV rises while price falls = smart money accumulating.
        If OBV falls while price rises = smart money distributing.
        """
        signals = []
        lookback = 15

        if len(close) < lookback + 5:
            return signals

        # Calculate OBV
        direction = np.sign(close.diff()).fillna(0)
        obv = (volume * direction).cumsum()

        # OBV trend vs price trend
        obv_recent = obv.tail(lookback).values
        price_recent = close.tail(lookback).values
        x = np.arange(lookback)

        obv_slope = np.polyfit(x, obv_recent, 1)[0]
        price_slope = np.polyfit(x, price_recent, 1)[0]

        obv_direction = 1 if obv_slope > 0 else -1
        price_direction = 1 if price_slope > 0 else -1

        # Require minimum slope magnitude to avoid noise signals
        # OBV slope must be meaningful relative to average volume
        avg_vol = float(volume.tail(lookback).mean())
        obv_slope_pct = abs(obv_slope) / max(avg_vol, 1)
        price_slope_pct = abs(price_slope) / max(float(close.iloc[-1]), 1)

        if (obv_direction != price_direction
                and obv_slope_pct > 0.02    # OBV moving >2% of avg volume per bar
                and price_slope_pct > 0.001):  # Price actually moving
            if obv_slope > 0 and price_slope < 0:
                # OBV up, price down = smart money accumulating on weakness
                signals.append(WhaleSignal(
                    symbol=symbol,
                    signal_type="smart_money_divergence",
                    direction="bullish",
                    strength=0.6,
                    confidence=0.60,
                    details="OBV rising while price falling — smart money accumulating",
                ))
            elif obv_slope < 0 and price_slope > 0:
                # OBV down, price up = smart money distributing into strength
                signals.append(WhaleSignal(
                    symbol=symbol,
                    signal_type="smart_money_divergence",
                    direction="bearish",
                    strength=0.6,
                    confidence=0.60,
                    details="OBV falling while price rising — smart money distributing",
                ))

        return signals

    def _detect_institutional_timing(self, ohlcv: pd.DataFrame,
                                     symbol: str) -> List[WhaleSignal]:
        """
        Institutions often trade aggressively at market open and close.
        VWAP reversion and power-hour patterns.
        """
        signals = []

        if len(ohlcv) < 5:
            return signals

        # Check if last day had unusually high close vs open
        last_open = float(ohlcv["open"].iloc[-1])
        last_close = float(ohlcv["close"].iloc[-1])
        last_high = float(ohlcv["high"].iloc[-1])
        last_low = float(ohlcv["low"].iloc[-1])

        day_range = last_high - last_low
        if day_range == 0:
            return signals

        # Close near high of day = bullish institutional close
        close_position = (last_close - last_low) / day_range

        if close_position > 0.92:  # was 0.85
            signals.append(WhaleSignal(
                symbol=symbol,
                signal_type="institutional_close",
                direction="bullish",
                strength=close_position * 0.5,
                confidence=0.50,
                details=f"Closed at {close_position:.0%} of day range — bullish institutional positioning",
            ))
        elif close_position < 0.08:  # was 0.15
            signals.append(WhaleSignal(
                symbol=symbol,
                signal_type="institutional_close",
                direction="bearish",
                strength=(1 - close_position) * 0.5,
                confidence=0.50,
                details=f"Closed at {close_position:.0%} of day range — bearish institutional positioning",
            ))

        return signals

    def get_whale_score(self, signals: List[WhaleSignal]) -> Tuple[float, float]:
        """
        Aggregate whale signals into a single score and confidence.
        Returns (score, confidence) where score is -1 to +1.
        """
        if not signals:
            return 0.0, 0.0

        bullish_w = sum(s.strength * s.confidence for s in signals if s.direction == "bullish")
        bearish_w = sum(s.strength * s.confidence for s in signals if s.direction == "bearish")
        total = bullish_w + bearish_w

        if total == 0:
            return 0.0, 0.0

        score = (bullish_w - bearish_w) / total
        confidence = min(1.0, total / len(signals))

        return score, confidence
