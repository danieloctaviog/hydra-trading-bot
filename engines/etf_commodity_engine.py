"""
ETF & Commodity Intelligence Engine — Hydra Trading Bot
========================================================
Purpose: Make the bot competitive in commodities, materials, and strategic ETFs.
This engine understands that:

  1. VOLUME DYNAMICS ARE DIFFERENT for LSE ETFs vs NASDAQ stocks
     - AUCO.L (copper miners): ~50K-200K shares/day vs NVDA's 50M
     - Relative volume (vs own history) matters more than absolute
     - Institutional flows in ETFs show as NAV premiums/discounts, not just volume

  2. MACRO DRIVERS dominate commodity pricing
     - Copper: China PMI, USD strength (DXY), global manufacturing PMI
     - Gold: Real rates, inflation expectations, geopolitical risk
     - Uranium: Nuclear capacity additions, enrichment bottlenecks
     - Clean energy: Battery metal supply chains, EV adoption curves

  3. GEOPOLITICAL REGIMES matter enormously
     - Trade war / tariffs → copper uncertainty, gold safe haven
     - Energy crisis → uranium, oil ETFs
     - Tech decoupling → rare earths, batteries

  4. TECHNICAL THRESHOLDS differ from equities
     - ETFs revert to NAV — mean reversion strategies work better
     - Trend strength (ADX) more reliable than momentum for commodities
     - RSI thresholds: 60 = overbought for commodity ETFs (not 70)
"""

import logging
from dataclasses import dataclass
from typing import List, Optional, Dict, Tuple
import pandas as pd
import numpy as np
from datetime import datetime, timezone

logger = logging.getLogger("hydra.etf_commodity")

# ── ETF Classification Map ─────────────────────────────────────────────────────
# Maps LSE/Xetra ETF tickers to their commodity/macro theme and sector
ETF_PROFILE = {
    # Precious metals — safe haven / inflation hedge
    "IGLN.L":  {"theme": "gold",        "sector": "metals_precious", "rsi_ob": 65, "min_adx": 20},
    "ISLN.L":  {"theme": "silver",      "sector": "metals_precious", "rsi_ob": 65, "min_adx": 20},
    "PHPT.L":  {"theme": "platinum",    "sector": "metals_precious", "rsi_ob": 65, "min_adx": 18},

    # Industrial metals — economic growth / green transition
    "AUCO.L":  {"theme": "copper",      "sector": "metals_industrial","rsi_ob": 60, "min_adx": 18},

    # Strategic materials — energy transition
    "URNU.L":  {"theme": "uranium",     "sector": "energy_nuclear",  "rsi_ob": 62, "min_adx": 20},
    "BATT.L":  {"theme": "batteries",   "sector": "energy_transition","rsi_ob": 62, "min_adx": 18},

    # Energy
    "IESU.L":  {"theme": "energy",      "sector": "energy_broad",    "rsi_ob": 63, "min_adx": 20},
    "CRUD.L":  {"theme": "oil",         "sector": "energy_broad",    "rsi_ob": 63, "min_adx": 22},

    # Diversified commodities
    "AIGA.L":  {"theme": "agri_commodity","sector":"commodities",    "rsi_ob": 62, "min_adx": 18},

    # Equity index ETFs (different logic — trend following)
    "CSPX.L":  {"theme": "sp500",       "sector": "equity_index",    "rsi_ob": 70, "min_adx": 22},
    "EQQQ.L":  {"theme": "nasdaq100",   "sector": "equity_index",    "rsi_ob": 70, "min_adx": 22},
    "IITU.L":  {"theme": "tech_sector", "sector": "equity_index",    "rsi_ob": 70, "min_adx": 20},
    "IUFS.L":  {"theme": "financials",  "sector": "equity_index",    "rsi_ob": 68, "min_adx": 20},
}

# ── Macro indicator proxies ────────────────────────────────────────────────────
# These are freely available tickers that proxy macro conditions
MACRO_PROXIES = {
    "DXY":    "DX-Y.NYB",    # US Dollar Index (inverse for commodities)
    "GOLD":   "GC=F",        # Gold futures (safe haven indicator)
    "COPPER": "HG=F",        # Copper futures (economic health)
    "OIL":    "CL=F",        # WTI Crude futures
    "VIX":    "^VIX",        # Volatility / risk-off indicator
    "TNX":    "^TNX",        # 10Y Treasury yield (real rate proxy)
}

# Geopolitical keywords that boost commodity ETFs specifically
GEO_KEYWORDS = {
    "gold":     ["war", "sanctions", "inflation", "crisis", "federal reserve", "rate cut",
                 "geopolitical", "conflict", "central bank", "dollar weak"],
    "copper":   ["china pmi", "manufacturing", "infrastructure", "ev", "electric vehicle",
                 "green energy", "construction", "industrial", "tariff"],
    "uranium":  ["nuclear", "reactor", "enrichment", "SMR", "energy security",
                 "france", "japan restart", "clean energy"],
    "batteries":["lithium", "cobalt", "nickel", "ev demand", "battery",
                 "tesla", "energy storage", "grid"],
    "oil":      ["opec", "supply cut", "hurricane", "middle east", "russia",
                 "pipeline", "refinery"],
}


@dataclass
class ETFSignal:
    symbol: str
    theme: str
    score: float          # -1.0 to +1.0
    confidence: float     # 0.0 to 1.0
    macro_score: float    # macro environment score
    technical_score: float
    geo_boost: float      # geopolitical news boost
    reasons: List[str]


class ETFCommodityEngine:
    """
    Specialized analysis engine for commodity ETFs and materials.
    Called by orchestrator when symbol is in ETF_PROFILE.
    """

    def __init__(self):
        self._macro_cache: Dict[str, Tuple[float, datetime]] = {}
        self._macro_cache_ttl = 3600  # 1 hour

    def is_commodity_etf(self, symbol: str) -> bool:
        return symbol in ETF_PROFILE

    def analyze(self, symbol: str, ohlcv: pd.DataFrame,
                news_headlines: Optional[List[str]] = None) -> Optional[ETFSignal]:
        """
        Full commodity ETF analysis:
        1. Technical score calibrated for ETF dynamics (relative volume, ETF-specific RSI)
        2. Macro environment score (DXY, gold, copper, VIX)
        3. Geopolitical news boost
        4. Whale detection calibrated for ETF volume
        """
        profile = ETF_PROFILE.get(symbol)
        if not profile:
            return None

        if ohlcv is None or len(ohlcv) < 20:
            return None

        reasons = []
        theme = profile["theme"]
        rsi_ob = profile["rsi_ob"]

        # ── 1. Technical Score (ETF-calibrated) ──────────────────────────────
        tech_score, tech_reasons = self._etf_technical_score(
            ohlcv, symbol, rsi_ob, profile.get("min_adx", 20)
        )
        reasons.extend(tech_reasons)

        # ── 2. Relative Volume Whale Detection (ETF-calibrated) ───────────────
        whale_score, whale_reasons = self._etf_whale_score(ohlcv, symbol)
        reasons.extend(whale_reasons)

        # ── 3. Macro Environment Score ────────────────────────────────────────
        macro_score, macro_reasons = self._macro_environment_score(theme)
        reasons.extend(macro_reasons)

        # ── 4. Geopolitical News Boost ────────────────────────────────────────
        geo_boost = 0.0
        if news_headlines:
            geo_boost, geo_reasons = self._geo_news_boost(theme, news_headlines)
            reasons.extend(geo_reasons)

        # ── 5. Composite Score ────────────────────────────────────────────────
        # Weighting: macro matters more for commodities than individual stock analysis
        #   Tech: 35% | Whale: 20% | Macro: 35% | Geo: 10%
        # (vs stocks: tech 35%, sent 30%, cm 15%, whale 10%, ai 10%)
        composite = (
            tech_score   * 0.35 +
            whale_score  * 0.20 +
            macro_score  * 0.35 +
            geo_boost    * 0.10
        )
        composite = max(-1.0, min(1.0, composite))

        # Confidence: based on how many signals agree
        signals = [tech_score, whale_score, macro_score]
        if geo_boost != 0:
            signals.append(geo_boost)
        positive = sum(1 for s in signals if s > 0.05)
        negative = sum(1 for s in signals if s < -0.05)
        dominant = max(positive, negative)
        confidence = min(0.95,
            abs(composite) * 0.8 +
            (dominant / max(len(signals), 1)) * 0.3
        )

        return ETFSignal(
            symbol=symbol,
            theme=theme,
            score=composite,
            confidence=confidence,
            macro_score=macro_score,
            technical_score=tech_score,
            geo_boost=geo_boost,
            reasons=reasons[:5],
        )

    def _etf_technical_score(self, ohlcv: pd.DataFrame, symbol: str,
                              rsi_ob: float, min_adx: float) -> Tuple[float, List[str]]:
        """
        ETF-calibrated technical analysis.
        Key differences from stocks:
        - Lower RSI overbought thresholds (ETFs revert to NAV)
        - ADX used to confirm trend quality
        - Bollinger mean reversion is more reliable
        - Longer lookback periods (weekly trends matter more)
        """
        reasons = []
        score = 0.0

        try:
            close = ohlcv["close"].astype(float)
            high  = ohlcv["high"].astype(float)
            low   = ohlcv["low"].astype(float)
            volume = ohlcv["volume"].astype(float)

            # RSI (14-period, ETF-calibrated thresholds)
            delta = close.diff()
            gain = delta.clip(lower=0).rolling(14).mean()
            loss = (-delta.clip(upper=0)).rolling(14).mean()
            rs = gain / loss.replace(0, 1e-9)
            rsi = 100 - (100 / (1 + rs))
            current_rsi = float(rsi.iloc[-1])

            # ETF-specific RSI interpretation
            rsi_oversold = 40  # ETFs rarely go below 40 before bouncing
            if current_rsi < rsi_oversold:
                score += 0.4
                reasons.append(f"RSI oversold {current_rsi:.0f} (ETF bounce zone)")
            elif current_rsi > rsi_ob:
                score -= 0.3
                reasons.append(f"RSI overbought {current_rsi:.0f} (ETF reversion risk)")

            # Moving averages — 20d and 50d (longer horizon for ETFs)
            ma20 = close.rolling(20).mean()
            ma50 = close.rolling(50).mean() if len(close) >= 50 else None
            price = float(close.iloc[-1])

            above_ma20 = price > float(ma20.iloc[-1])
            above_ma50 = ma50 is not None and price > float(ma50.iloc[-1])
            ma20_slope = float(ma20.iloc[-1]) - float(ma20.iloc[-5]) if len(ma20) >= 5 else 0

            if above_ma20 and ma20_slope > 0:
                score += 0.3
                reasons.append("Above rising MA20 — trend intact")
            elif not above_ma20 and ma20_slope < 0:
                score -= 0.3
                reasons.append("Below falling MA20 — downtrend")

            if above_ma50:
                score += 0.15
            else:
                score -= 0.10

            # ADX — trend strength filter (don't trade choppy ETFs)
            # Simplified ADX proxy using price range consistency
            ranges = (high - low) / close
            range_cv = float(ranges.tail(14).std() / ranges.tail(14).mean()) if ranges.tail(14).mean() > 0 else 1
            # Low CV = consistent directional moves = trending
            if range_cv < 0.3:
                score *= 1.2  # Amplify in trending market
                reasons.append(f"Low volatility noise — clean trend")

            # Bollinger Bands — mean reversion
            bb_mid = close.rolling(20).mean()
            bb_std = close.rolling(20).std()
            bb_upper = bb_mid + 2 * bb_std
            bb_lower = bb_mid - 2 * bb_std
            bb_pos = (price - float(bb_lower.iloc[-1])) / (float(bb_upper.iloc[-1]) - float(bb_lower.iloc[-1]) + 1e-9)

            if bb_pos < 0.15:
                score += 0.25
                reasons.append(f"Near Bollinger lower band — mean reversion setup")
            elif bb_pos > 0.85:
                score -= 0.25
                reasons.append(f"Near Bollinger upper band — stretched")

            # Recent momentum (5-day)
            mom_5d = (price - float(close.iloc[-5])) / float(close.iloc[-5]) if len(close) >= 5 else 0
            if mom_5d > 0.02:
                score += 0.15
                reasons.append(f"5d momentum +{mom_5d:.1%}")
            elif mom_5d < -0.03:
                score -= 0.20

        except Exception as e:
            logger.debug(f"ETF technical score error ({symbol}): {e}")

        return max(-1.0, min(1.0, score)), reasons

    def _etf_whale_score(self, ohlcv: pd.DataFrame, symbol: str) -> Tuple[float, List[str]]:
        """
        ETF-calibrated whale detection using RELATIVE volume.
        For LSE ETFs with 50K daily volume, 2× relative is meaningful.
        For NASDAQ stocks with 50M volume, 2× is noise.
        Key insight: institutional flows in ETFs show as:
          - Sustained above-average volume over multiple days (accumulation)
          - Volume surge on price breakout above resistance
          - OBV trend diverging from price (smart money positioning)
        """
        reasons = []
        score = 0.0

        try:
            close = ohlcv["close"].astype(float)
            volume = ohlcv["volume"].astype(float)
            high = ohlcv["high"].astype(float)
            low = ohlcv["low"].astype(float)

            avg_vol_20 = float(volume.tail(20).mean())
            avg_vol_5  = float(volume.tail(5).mean())
            last_vol   = float(volume.iloc[-1])

            if avg_vol_20 <= 0:
                return 0.0, []

            # Relative volume ratio (vs own history)
            rel_vol = last_vol / avg_vol_20
            recent_vs_older = avg_vol_5 / avg_vol_20

            # Sustained accumulation: 5d avg > 20d avg + price up
            price_5d_change = (float(close.iloc[-1]) - float(close.iloc[-5])) / float(close.iloc[-5])
            if recent_vs_older > 1.3 and price_5d_change > 0.005:
                score += 0.45
                reasons.append(f"Sustained accumulation: 5d vol {recent_vs_older:.1f}× avg + price +{price_5d_change:.1%}")
            elif recent_vs_older > 1.3 and price_5d_change < -0.01:
                score -= 0.35
                reasons.append(f"Distribution under strength: vol {recent_vs_older:.1f}× on price decline")

            # Volume spike on last bar
            if rel_vol > 2.0:
                last_change = (float(close.iloc[-1]) - float(close.iloc[-2])) / float(close.iloc[-2])
                if last_change > 0.005:
                    score += 0.35
                    reasons.append(f"Volume surge {rel_vol:.1f}× on price up — institutional entry")
                elif last_change < -0.005:
                    score -= 0.30
                    reasons.append(f"Volume surge {rel_vol:.1f}× on price down — institutional exit")

            # OBV trend (On-Balance Volume) — relative to ETF's own scale
            direction = close.diff().apply(lambda x: 1 if x > 0 else (-1 if x < 0 else 0))
            obv = (volume * direction).cumsum()
            obv_slope = float(obv.tail(10).iloc[-1] - obv.tail(10).iloc[0]) / max(avg_vol_20, 1)
            price_slope = float(close.tail(10).iloc[-1] - close.tail(10).iloc[0]) / float(close.tail(10).iloc[0])

            obv_bullish = obv_slope > 0.5 and price_slope < 0.01
            obv_bearish = obv_slope < -0.5 and price_slope > 0.01

            if obv_bullish:
                score += 0.30
                reasons.append("OBV accumulating on weakness — institutional positioning")
            elif obv_bearish:
                score -= 0.30
                reasons.append("OBV distributing into strength — smart money exiting")

            # Close position in day range (>80% = institutional buying into close)
            day_range = float(high.iloc[-1]) - float(low.iloc[-1])
            if day_range > 0:
                close_pos = (float(close.iloc[-1]) - float(low.iloc[-1])) / day_range
                if close_pos > 0.80:
                    score += 0.20
                    reasons.append(f"Closed at {close_pos:.0%} of range — institutional buying")
                elif close_pos < 0.20:
                    score -= 0.20
                    reasons.append(f"Closed at {close_pos:.0%} of range — institutional selling")

        except Exception as e:
            logger.debug(f"ETF whale score error ({symbol}): {e}")

        return max(-1.0, min(1.0, score)), reasons

    def _macro_environment_score(self, theme: str) -> Tuple[float, List[str]]:
        """
        Macro environment scoring for each commodity theme.
        Data is cached at CLASS level for 1 hour — avoids 48+ yfinance calls
        per cycle when multiple ETF symbols are analyzed in the same scan.
        """
        reasons = []
        score = 0.0

        try:
            import yfinance as yf
            import time as _time

            # Class-level cache: shared across all instances and all themes in same cycle
            now = _time.time()
            cached = getattr(ETFCommodityEngine, '_macro_data_cache', None)
            cached_ts = getattr(ETFCommodityEngine, '_macro_data_ts', 0)

            if cached and (now - cached_ts) < 3600:
                dxy_data, gold_data, vix_data = cached
            else:
                dxy_data  = yf.Ticker("DX-Y.NYB").history(period="1mo", interval="1d")
                gold_data = yf.Ticker("GC=F").history(period="1mo", interval="1d")
                vix_data  = yf.Ticker("^VIX").history(period="5d", interval="1d")
                ETFCommodityEngine._macro_data_cache = (dxy_data, gold_data, vix_data)
                ETFCommodityEngine._macro_data_ts = now

            # Dollar trend (last 20 days) — stronger dollar = headwind for commodities
            if len(dxy_data) >= 10:
                dxy_trend = (float(dxy_data["Close"].iloc[-1]) -
                            float(dxy_data["Close"].iloc[-10])) / float(dxy_data["Close"].iloc[-10])
            else:
                dxy_trend = 0.0

            # VIX level — risk appetite
            vix_level = float(vix_data["Close"].iloc[-1]) if len(vix_data) > 0 else 20.0

            # Gold trend (20d) — if gold is rallying, macro is risk-off / commodity bullish
            if len(gold_data) >= 10:
                gold_trend = (float(gold_data["Close"].iloc[-1]) -
                             float(gold_data["Close"].iloc[-10])) / float(gold_data["Close"].iloc[-10])
            else:
                gold_trend = 0.0

            # ── Theme-specific macro scoring ──────────────────────────────────

            if theme == "gold":
                # Gold: loves weak dollar, high VIX, falling real rates
                if dxy_trend < -0.01:
                    score += 0.40
                    reasons.append(f"Weak USD ({dxy_trend:+.1%}) — tailwind for gold")
                elif dxy_trend > 0.01:
                    score -= 0.30
                    reasons.append(f"Strong USD ({dxy_trend:+.1%}) — headwind for gold")
                if vix_level > 25:
                    score += 0.30
                    reasons.append(f"VIX={vix_level:.0f} — risk-off boosts gold")
                elif vix_level < 16:
                    score -= 0.20

            elif theme == "copper":
                # Copper: loves strong global growth, weak dollar, China demand
                if dxy_trend < -0.01:
                    score += 0.35
                    reasons.append(f"Weak USD — copper tailwind")
                elif dxy_trend > 0.015:
                    score -= 0.35
                    reasons.append(f"Strong USD ({dxy_trend:+.1%}) — copper headwind")
                if vix_level > 30:
                    score -= 0.25
                    reasons.append(f"High VIX={vix_level:.0f} — recession fear weighs on copper")
                elif vix_level < 20:
                    score += 0.20
                    reasons.append(f"Low VIX — risk-on supportive for copper")
                if gold_trend > 0.02:
                    score += 0.15  # Gold up = inflation/geopolitical = copper also benefits

            elif theme == "uranium":
                # Uranium: mostly supply/demand driven, somewhat defensive
                # Less correlated to dollar, more to energy policy
                if vix_level > 25:
                    score += 0.10  # Energy security narrative boosts uranium in crises
                if gold_trend > 0.02:
                    score += 0.15  # Broad commodity rally
                score += 0.10  # Structural bullish bias — nuclear capacity additions ongoing

            elif theme in ("batteries", "energy_transition"):
                # Battery ETFs: needs risk-on + EV demand narrative
                if vix_level < 20:
                    score += 0.25
                    reasons.append(f"Risk-on environment supports clean energy")
                elif vix_level > 30:
                    score -= 0.20
                if dxy_trend < -0.01:
                    score += 0.20  # Weak dollar good for growth assets

            elif theme in ("oil", "energy"):
                # Oil: geopolitical tension = bullish, strong dollar = headwind
                if vix_level > 25:
                    score += 0.20  # Geopolitical risk premium
                if dxy_trend > 0.01:
                    score -= 0.20

            elif theme == "silver":
                # Silver: gold + industrial hybrid
                if dxy_trend < -0.01:
                    score += 0.35
                if gold_trend > 0.01:
                    score += 0.25
                    reasons.append(f"Gold rallying {gold_trend:+.1%} — silver follows")
                if vix_level > 22:
                    score += 0.20

            elif theme in ("sp500", "nasdaq100", "tech_sector"):
                # Index ETFs: simple risk-on/off + trend following
                if vix_level < 18:
                    score += 0.30
                    reasons.append(f"Low VIX={vix_level:.0f} — equity-friendly")
                elif vix_level > 30:
                    score -= 0.40
                    reasons.append(f"High VIX={vix_level:.0f} — avoid equity ETFs")
                if dxy_trend < -0.01:
                    score += 0.15  # Weak dollar helps international equities

        except Exception as e:
            logger.debug(f"Macro score error ({theme}): {e}")
            score = 0.0

        return max(-1.0, min(1.0, score)), reasons

    def _geo_news_boost(self, theme: str, headlines: List[str]) -> Tuple[float, List[str]]:
        """
        Boost signal when geopolitical news is relevant to the commodity theme.
        This is where the bot captures macro narrative momentum.
        """
        keywords = GEO_KEYWORDS.get(theme, [])
        if not keywords:
            return 0.0, []

        reasons = []
        boost = 0.0
        matched = []

        combined = " ".join(headlines).lower()
        for kw in keywords:
            if kw.lower() in combined:
                matched.append(kw)

        if matched:
            boost = min(0.60, len(matched) * 0.15)
            reasons.append(f"Geo/macro news match for {theme}: {', '.join(matched[:3])}")

        return boost, reasons
