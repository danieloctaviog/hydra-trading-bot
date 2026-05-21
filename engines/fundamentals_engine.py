"""
Fundamentals Engine — Hydra Trading Bot
========================================
Provides P/E ratio, forward P/E, earnings growth, revenue growth
and an overall fundamental score for each symbol.

Uses yfinance .info (free, no API key needed).
Results cached 24h per symbol — fundamentals don't change intraday.

Score range: -1.0 (very expensive/declining) to +1.0 (cheap/growing)
"""
import logging
import time
from dataclasses import dataclass, field
from typing import Optional, Dict, Tuple

logger = logging.getLogger("hydra.fundamentals")

@dataclass
class FundamentalSnapshot:
    symbol: str
    pe_ratio:          Optional[float] = None  # trailing P/E
    forward_pe:        Optional[float] = None  # forward P/E
    peg_ratio:         Optional[float] = None  # PEG (P/E / growth)
    earnings_growth:   Optional[float] = None  # YoY EPS growth
    revenue_growth:    Optional[float] = None  # YoY revenue growth
    profit_margin:     Optional[float] = None
    debt_to_equity:    Optional[float] = None
    sector:            Optional[str]   = None
    score:             float = 0.0
    confidence:        float = 0.0
    reasons:           list  = field(default_factory=list)
    data_quality:      str   = "no_data"  # no_data / partial / full


# Sector P/E benchmarks — "what's cheap for this sector"
SECTOR_PE_BENCHMARKS = {
    "Technology":           35,
    "Consumer Cyclical":    28,
    "Financial Services":   14,
    "Healthcare":           22,
    "Industrials":          20,
    "Energy":               12,
    "Basic Materials":      16,
    "Communication Services": 24,
    "Consumer Defensive":   22,
    "Real Estate":          25,
    "Utilities":            18,
    "default":              22,
}


class FundamentalsEngine:
    """Scores stocks based on valuation and growth fundamentals."""

    def __init__(self):
        # Cache: symbol → (FundamentalSnapshot, timestamp)
        self._cache: Dict[str, Tuple[FundamentalSnapshot, float]] = {}
        self._cache_ttl = 86400  # 24h — fundamentals are stable intraday

    def analyze(self, symbol: str) -> FundamentalSnapshot:
        """
        Return fundamental score for symbol.
        Cached 24h. Falls back to neutral score on data failure.
        """
        # Check cache
        cached = self._cache.get(symbol)
        if cached and (time.time() - cached[1]) < self._cache_ttl:
            return cached[0]

        snap = self._fetch_and_score(symbol)
        self._cache[symbol] = (snap, time.time())
        return snap

    def _fetch_and_score(self, symbol: str) -> FundamentalSnapshot:
        snap = FundamentalSnapshot(symbol=symbol)

        try:
            import yfinance as yf
            info = yf.Ticker(symbol).info

            if not info or len(info) < 5:
                return snap

            # Extract key metrics
            snap.pe_ratio        = info.get("trailingPE")
            snap.forward_pe      = info.get("forwardPE")
            snap.peg_ratio       = info.get("pegRatio")
            snap.earnings_growth = info.get("earningsGrowth")
            snap.revenue_growth  = info.get("revenueGrowth")
            snap.profit_margin   = info.get("profitMargins")
            snap.debt_to_equity  = info.get("debtToEquity")
            snap.sector          = info.get("sector", "")

            # Count available fields
            fields_available = sum(1 for v in [
                snap.pe_ratio, snap.forward_pe, snap.earnings_growth,
                snap.revenue_growth, snap.profit_margin
            ] if v is not None)

            if fields_available == 0:
                snap.data_quality = "no_data"
                return snap
            elif fields_available <= 2:
                snap.data_quality = "partial"
            else:
                snap.data_quality = "full"

            # Score fundamentals
            snap.score, snap.confidence, snap.reasons = self._score(snap)

        except Exception as e:
            logger.debug(f"Fundamentals fetch error ({symbol}): {e}")

        return snap

    def _score(self, snap: FundamentalSnapshot) -> Tuple[float, float, list]:
        """
        Score based on:
        1. Valuation (P/E vs sector benchmark)
        2. Growth trajectory (earnings + revenue growth)
        3. Quality (profit margin, debt level)
        4. Forward outlook (forward P/E vs trailing P/E)
        """
        score = 0.0
        confidence = 0.0
        reasons = []
        signals = 0

        benchmark_pe = SECTOR_PE_BENCHMARKS.get(
            snap.sector or "default",
            SECTOR_PE_BENCHMARKS["default"]
        )

        # ── Valuation score (P/E vs benchmark) ──────────────────────────────
        if snap.pe_ratio and snap.pe_ratio > 0:
            signals += 1
            ratio_vs_bench = snap.pe_ratio / benchmark_pe
            if ratio_vs_bench < 0.8:
                score += 0.35
                reasons.append(f"P/E {snap.pe_ratio:.1f} below sector avg {benchmark_pe} — undervalued")
            elif ratio_vs_bench < 1.1:
                score += 0.10
                reasons.append(f"P/E {snap.pe_ratio:.1f} fair vs sector avg {benchmark_pe}")
            elif ratio_vs_bench > 2.0:
                score -= 0.30
                reasons.append(f"P/E {snap.pe_ratio:.1f} expensive vs sector avg {benchmark_pe}")
            else:
                score -= 0.10

        # ── Forward P/E vs trailing (expansion/contraction signal) ───────────
        if snap.forward_pe and snap.pe_ratio and snap.forward_pe > 0 and snap.pe_ratio > 0:
            signals += 1
            if snap.forward_pe < snap.pe_ratio * 0.85:
                score += 0.20
                reasons.append(f"Earnings acceleration: fwd P/E {snap.forward_pe:.1f} < trailing {snap.pe_ratio:.1f}")
            elif snap.forward_pe > snap.pe_ratio * 1.15:
                score -= 0.20
                reasons.append(f"Earnings deceleration: fwd P/E {snap.forward_pe:.1f} > trailing {snap.pe_ratio:.1f}")

        # ── Earnings growth ───────────────────────────────────────────────────
        if snap.earnings_growth is not None:
            signals += 1
            if snap.earnings_growth > 0.25:
                score += 0.30
                reasons.append(f"Strong earnings growth {snap.earnings_growth:.0%} YoY")
            elif snap.earnings_growth > 0.10:
                score += 0.15
                reasons.append(f"Solid earnings growth {snap.earnings_growth:.0%} YoY")
            elif snap.earnings_growth < -0.10:
                score -= 0.25
                reasons.append(f"Earnings declining {snap.earnings_growth:.0%} YoY")
            elif snap.earnings_growth < 0:
                score -= 0.10

        # ── Revenue growth ────────────────────────────────────────────────────
        if snap.revenue_growth is not None:
            signals += 1
            if snap.revenue_growth > 0.15:
                score += 0.15
                reasons.append(f"Revenue growth {snap.revenue_growth:.0%} YoY")
            elif snap.revenue_growth < -0.05:
                score -= 0.15
                reasons.append(f"Revenue shrinking {snap.revenue_growth:.0%} YoY")

        # ── PEG ratio (P/E adjusted for growth — <1 = cheap for growth) ──────
        if snap.peg_ratio and snap.peg_ratio > 0:
            signals += 1
            if snap.peg_ratio < 1.0:
                score += 0.20
                reasons.append(f"PEG {snap.peg_ratio:.2f} — cheap relative to growth")
            elif snap.peg_ratio > 2.5:
                score -= 0.15

        # ── Profit margin (quality) ───────────────────────────────────────────
        if snap.profit_margin is not None:
            signals += 1
            if snap.profit_margin > 0.20:
                score += 0.10
                reasons.append(f"High margin {snap.profit_margin:.0%}")
            elif snap.profit_margin < 0:
                score -= 0.15

        # Confidence proportional to data completeness
        confidence = min(0.90, signals / 5 * 0.70 + 0.20)
        score = max(-1.0, min(1.0, score))

        return score, confidence, reasons[:3]
