"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Cross-Market Intelligence Engine                                   ║
║  Timezone Arbitrage, Lead-Lag Analysis, Macro Signals                       ║
╚══════════════════════════════════════════════════════════════════════════════╝

KEY INSIGHT: Markets open sequentially across time zones. What happens in
Asia predicts Europe; Europe predicts America. We exploit these correlations
to position BEFORE the move happens in downstream markets.

Timeline (UTC):
  00:00 ─── Tokyo opens ───
  01:30 ─── Hong Kong opens ───
  08:00 ─── London opens ───
  08:00 ─── Frankfurt opens ───
  09:00 ─── Madrid opens ───
  14:30 ─── New York opens ───
  21:00 ─── Tokyo closes (next day cycle) ───
  CRYPTO ── Always open ──

The bot reads EACH market as it opens and uses that signal to position
in the NEXT market before it opens.
"""

import logging
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
import numpy as np

logger = logging.getLogger("hydra.crossmarket")


@dataclass
class MarketState:
    """Current state of a market."""
    market_id: str
    is_open: bool
    session_change_pct: float     # % change since session open
    pre_market_change_pct: float  # Pre-market % change
    volume_vs_avg: float          # Current vol / avg vol
    vix_equivalent: float         # Fear gauge
    sector_leaders: List[str] = field(default_factory=list)  # Top performing sectors
    sector_laggards: List[str] = field(default_factory=list)
    key_movers: List[dict] = field(default_factory=list)     # Big individual movers


@dataclass
class CrossMarketSignal:
    """A signal derived from cross-market analysis."""
    signal_type: str           # 'lead_lag', 'macro', 'correlation', 'gap', 'vix'
    source_market: str
    target_market: str
    direction: str             # 'bullish', 'bearish', 'neutral'
    strength: float            # 0-1
    confidence: float          # 0-1
    details: str
    affected_symbols: List[str] = field(default_factory=list)
    time_sensitivity_minutes: int = 30


@dataclass
class CrossMarketResult:
    """Aggregated cross-market intelligence."""
    timestamp: str
    signals: List[CrossMarketSignal] = field(default_factory=list)
    global_risk_level: str = "normal"     # 'low', 'normal', 'elevated', 'high', 'extreme'
    global_risk_score: float = 0.5        # 0=calm, 1=extreme risk
    market_regime: str = "normal"         # 'risk_on', 'normal', 'risk_off', 'crisis'
    recommended_exposure_pct: float = 1.0 # Fraction of normal exposure
    active_markets: List[str] = field(default_factory=list)
    upcoming_markets: List[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp,
            "global_risk_level": self.global_risk_level,
            "global_risk_score": round(self.global_risk_score, 4),
            "market_regime": self.market_regime,
            "recommended_exposure_pct": round(self.recommended_exposure_pct, 4),
            "active_markets": self.active_markets,
            "signals": [
                {
                    "type": s.signal_type,
                    "source": s.source_market,
                    "target": s.target_market,
                    "direction": s.direction,
                    "strength": round(s.strength, 4),
                    "confidence": round(s.confidence, 4),
                    "details": s.details,
                }
                for s in self.signals
            ],
        }


class CrossMarketEngine:
    """
    Cross-market intelligence engine.
    Monitors global markets in sequence and generates predictive signals.
    """

    def __init__(self, config):
        self.cfg = config
        self.market_states: Dict[str, MarketState] = {}
        self._correlation_cache: Dict[str, float] = {}

    def get_active_markets(self) -> List[str]:
        """Determine which markets are currently open or in pre/post market."""
        from config.settings import MARKET_SESSIONS
        import pytz

        now_utc = datetime.now(timezone.utc)
        active = []

        for market_id, session in MARKET_SESSIONS.items():
            try:
                tz = pytz.timezone(session.timezone)
                local_time = now_utc.astimezone(tz)
                current_time_str = local_time.strftime("%H:%M")

                if session.pre_market_open <= current_time_str <= session.post_market_close:
                    active.append(market_id)
            except Exception:
                if session.region.value == "crypto":
                    active.append(market_id)

        return active

    def get_upcoming_market_opens(self, hours_ahead: int = 4) -> List[dict]:
        """Get markets opening in the next N hours."""
        from config.settings import MARKET_SESSIONS
        import pytz

        now_utc = datetime.now(timezone.utc)
        upcoming = []

        for market_id, session in MARKET_SESSIONS.items():
            try:
                tz = pytz.timezone(session.timezone)
                local_time = now_utc.astimezone(tz)
                current_time_str = local_time.strftime("%H:%M")

                # If market hasn't opened yet today
                if current_time_str < session.market_open:
                    # Calculate time until open
                    open_hour, open_min = map(int, session.market_open.split(":"))
                    open_time = local_time.replace(hour=open_hour, minute=open_min, second=0)
                    time_until = (open_time - local_time).total_seconds() / 3600

                    if 0 < time_until <= hours_ahead:
                        upcoming.append({
                            "market": market_id,
                            "opens_in_hours": round(time_until, 1),
                            "opens_at_utc": open_time.astimezone(timezone.utc).strftime("%H:%M"),
                            "region": session.region.value,
                        })
            except Exception:
                pass

        return sorted(upcoming, key=lambda x: x["opens_in_hours"])

    # ─────────────────────────────────────────────────────────────────────────
    # LEAD-LAG ANALYSIS
    # ─────────────────────────────────────────────────────────────────────────

    def analyze_lead_lag(self, market_data: Dict[str, dict]) -> List[CrossMarketSignal]:
        """
        Analyze lead-lag relationships between markets.
        If Tokyo is down 2%, Frankfurt will likely gap down.
        """
        signals = []

        for pair in self.cfg.cross_market.lead_lag_pairs:
            leader = pair["leader"]
            follower = pair["follower"]

            if leader not in market_data:
                continue

            leader_data = market_data[leader]
            leader_change = leader_data.get("session_change_pct", 0)

            if abs(leader_change) < 0.3:  # Less than 0.3% — not significant
                continue

            # Calculate expected follower impact
            correlation = pair.get("historical_correlation", 0.65)
            expected_impact = leader_change * correlation

            direction = "bullish" if expected_impact > 0 else "bearish"
            strength = min(1.0, abs(expected_impact) / 2.0)  # Normalize: 2% = max strength
            confidence = min(0.85, 0.5 + abs(leader_change) * 0.1)

            signals.append(CrossMarketSignal(
                signal_type="lead_lag",
                source_market=leader,
                target_market=follower,
                direction=direction,
                strength=strength,
                confidence=confidence,
                details=f"{leader} moved {leader_change:+.2f}% → {follower} expected {expected_impact:+.2f}%",
                time_sensitivity_minutes=pair.get("lag_hours", 2) * 60,
            ))

        return signals

    # ─────────────────────────────────────────────────────────────────────────
    # FUTURES & PRE-MARKET SIGNALS
    # ─────────────────────────────────────────────────────────────────────────

    def analyze_futures(self, futures_data: Dict[str, float]) -> List[CrossMarketSignal]:
        """
        Analyze futures to predict market open direction.
        ES futures at +0.5% before NYSE open → bullish signal.
        """
        signals = []

        futures_to_market = {
            "ES=F": ("S&P500_futures", "NYSE", ["SPY", "QQQ"]),
            "NQ=F": ("NASDAQ_futures", "NASDAQ", ["QQQ", "AAPL", "MSFT", "NVDA"]),
            "GC=F": ("Gold_futures", "NYSE", ["GLD", "SLV"]),
            "CL=F": ("Oil_futures", "NYSE", ["XLE"]),
        }

        for symbol, (name, target, affected) in futures_to_market.items():
            if symbol not in futures_data:
                continue

            change_pct = futures_data[symbol]
            if abs(change_pct) < 0.2:
                continue

            direction = "bullish" if change_pct > 0 else "bearish"
            strength = min(1.0, abs(change_pct) / 1.5)
            confidence = min(0.80, 0.5 + abs(change_pct) * 0.15)

            signals.append(CrossMarketSignal(
                signal_type="futures",
                source_market=name,
                target_market=target,
                direction=direction,
                strength=strength,
                confidence=confidence,
                details=f"{name}: {change_pct:+.2f}% pre-market",
                affected_symbols=affected,
                time_sensitivity_minutes=60,
            ))

        return signals

    # ─────────────────────────────────────────────────────────────────────────
    # VIX & FEAR ANALYSIS
    # ─────────────────────────────────────────────────────────────────────────

    def analyze_vix(self, vix_value: float, vix_change: float = 0) -> CrossMarketSignal:
        """Analyze VIX for overall market risk assessment."""
        cfg = self.cfg.cross_market

        if vix_value > 40:
            direction, strength, risk = "bearish", 0.95, "extreme"
            detail = f"VIX at {vix_value:.1f} — EXTREME FEAR. Consider hedging or reducing exposure."
        elif vix_value > cfg.vix_fear_threshold:
            direction, strength, risk = "bearish", 0.75, "high"
            detail = f"VIX at {vix_value:.1f} — elevated fear. Tighten stops."
        elif vix_value < cfg.vix_complacency_threshold:
            direction, strength, risk = "neutral", 0.40, "elevated"
            detail = f"VIX at {vix_value:.1f} — extreme complacency. Beware sudden corrections."
        else:
            direction, strength, risk = "neutral", 0.20, "normal"
            detail = f"VIX at {vix_value:.1f} — normal range."

        # VIX spike detection
        if vix_change > 20:  # VIX jumped 20%+ in one session
            direction = "bearish"
            strength = min(1.0, strength + 0.3)
            detail += f" VIX SPIKE of {vix_change:+.1f}%!"

        return CrossMarketSignal(
            signal_type="vix",
            source_market="VIX",
            target_market="ALL",
            direction=direction,
            strength=strength,
            confidence=0.75,
            details=detail,
        )

    # ─────────────────────────────────────────────────────────────────────────
    # GAP ANALYSIS
    # ─────────────────────────────────────────────────────────────────────────

    def analyze_gap(self, symbol: str, prev_close: float,
                    current_open: float) -> Optional[CrossMarketSignal]:
        """
        Analyze opening gaps for gap-fill or continuation patterns.
        Statistically, most gaps fill within 1-3 days.
        """
        gap_pct = (current_open - prev_close) / prev_close

        if abs(gap_pct) < self.cfg.cross_market.gap_significance_pct:
            return None

        # Gap fill strategy: bet on the gap filling
        if abs(gap_pct) < 0.05:  # Small-medium gaps tend to fill
            direction = "bearish" if gap_pct > 0 else "bullish"
            strategy = "gap_fill"
            confidence = 0.60
        else:  # Large gaps (>5%) often indicate continuation
            direction = "bullish" if gap_pct > 0 else "bearish"
            strategy = "gap_continuation"
            confidence = 0.50

        return CrossMarketSignal(
            signal_type="gap",
            source_market="previous_session",
            target_market="current_session",
            direction=direction,
            strength=min(1.0, abs(gap_pct) * 10),
            confidence=confidence,
            details=f"{symbol} gapped {gap_pct*100:+.2f}% — strategy: {strategy}",
            affected_symbols=[symbol],
            time_sensitivity_minutes=120,
        )

    # ─────────────────────────────────────────────────────────────────────────
    # CURRENCY IMPACT
    # ─────────────────────────────────────────────────────────────────────────

    def analyze_currency_impact(self, currency_data: Dict[str, float]) -> List[CrossMarketSignal]:
        """
        Analyze currency moves and their impact on equities.
        Strong USD → negative for US exporters/emerging markets.
        Weak EUR → positive for European exporters.
        """
        signals = []

        dxy_change = currency_data.get("DXY", 0)
        if abs(dxy_change) > 0.3:
            if dxy_change > 0:
                # Strong dollar
                signals.append(CrossMarketSignal(
                    signal_type="currency",
                    source_market="DXY",
                    target_market="GLOBAL",
                    direction="bearish",
                    strength=min(1.0, abs(dxy_change) / 1.5),
                    confidence=0.55,
                    details=f"USD strengthening ({dxy_change:+.2f}%) — headwind for international stocks",
                    affected_symbols=["BABA", "TSM", "NIO", "BIDU"],
                ))
            else:
                signals.append(CrossMarketSignal(
                    signal_type="currency",
                    source_market="DXY",
                    target_market="GLOBAL",
                    direction="bullish",
                    strength=min(1.0, abs(dxy_change) / 1.5),
                    confidence=0.55,
                    details=f"USD weakening ({dxy_change:+.2f}%) — tailwind for international stocks",
                    affected_symbols=["BABA", "TSM", "NIO", "BIDU"],
                ))

        return signals

    # ─────────────────────────────────────────────────────────────────────────
    # MARKET REGIME DETECTION
    # ─────────────────────────────────────────────────────────────────────────

    def detect_market_regime(self, signals: List[CrossMarketSignal],
                            vix_value: float = 20) -> Tuple[str, float, float]:
        """
        Determine overall market regime:
        - risk_on: Markets trending up, low VIX, bullish signals
        - normal: Mixed signals, moderate VIX
        - risk_off: Markets trending down, rising VIX, bearish signals
        - crisis: Extreme fear, correlated selloff across markets
        """
        if not signals:
            return "normal", 0.5, 1.0

        bullish_weight = sum(s.strength * s.confidence for s in signals if s.direction == "bullish")
        bearish_weight = sum(s.strength * s.confidence for s in signals if s.direction == "bearish")
        total = bullish_weight + bearish_weight

        if total == 0:
            ratio = 0
        else:
            ratio = (bullish_weight - bearish_weight) / total

        # Factor in VIX
        if vix_value > 40:
            regime = "crisis"
            risk_score = 0.95
            exposure = 0.25
        elif vix_value > 35 or (vix_value > 30 and ratio < -0.7):
            # Genuine risk_off: VIX>35 OR both elevated VIX AND heavily bearish signals
            regime = "risk_off"
            risk_score = 0.75
            exposure = 0.60   # 60% not 50% — still trade, just more cautiously
        elif vix_value > 25 or ratio < -0.4:
            # Elevated caution — reduce but don't halt
            regime = "normal"
            risk_score = 0.60
            exposure = 0.80
        elif ratio > 0.3 and vix_value < 20:
            regime = "risk_on"
            risk_score = 0.25
            exposure = 1.0
        else:
            regime = "normal"
            risk_score = 0.50
            exposure = 0.85

        return regime, risk_score, exposure

    # ─────────────────────────────────────────────────────────────────────────
    # FULL ANALYSIS
    # ─────────────────────────────────────────────────────────────────────────

    def analyze(self, market_data: Dict[str, dict] = None,
                futures_data: Dict[str, float] = None,
                vix_value: float = 20.0,
                vix_change: float = 0.0,
                currency_data: Dict[str, float] = None) -> CrossMarketResult:
        """Run complete cross-market analysis."""

        all_signals = []
        now_str = datetime.now(timezone.utc).isoformat()

        # Lead-lag
        if market_data:
            all_signals.extend(self.analyze_lead_lag(market_data))

        # Futures
        if futures_data:
            all_signals.extend(self.analyze_futures(futures_data))

        # VIX
        vix_signal = self.analyze_vix(vix_value, vix_change)
        all_signals.append(vix_signal)

        # Currency
        if currency_data:
            all_signals.extend(self.analyze_currency_impact(currency_data))

        # Market regime
        regime, risk_score, exposure = self.detect_market_regime(all_signals, vix_value)

        # Risk level mapping
        if risk_score > 0.85:
            risk_level = "extreme"
        elif risk_score > 0.65:
            risk_level = "high"
        elif risk_score > 0.45:
            risk_level = "elevated"
        elif risk_score > 0.25:
            risk_level = "normal"
        else:
            risk_level = "low"

        return CrossMarketResult(
            timestamp=now_str,
            signals=all_signals,
            global_risk_level=risk_level,
            global_risk_score=risk_score,
            market_regime=regime,
            recommended_exposure_pct=exposure,
            active_markets=self.get_active_markets(),
            upcoming_markets=self.get_upcoming_market_opens(),
        )
