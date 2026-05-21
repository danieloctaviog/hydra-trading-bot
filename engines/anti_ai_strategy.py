"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Anti-AI Strategy Engine                                            ║
║  Counterplay: Front-run, Offset, and Exploit AI-driven trading crowds       ║
╚══════════════════════════════════════════════════════════════════════════════╝

THESIS: Millions of retail traders now use ChatGPT, Claude, Gemini, and other
AI tools to make trading decisions. Most use DEFAULT parameters:
  - RSI oversold at 30, overbought at 70
  - Standard MACD (12,26,9) crossovers
  - Round-number support/resistance
  - Standard Fibonacci levels (0.382, 0.618)
  - Common MA crossovers (50/200 golden/death cross)

This creates PREDICTABLE behavior at predictable price levels. We exploit this
by acting BEFORE the crowd reaches these decision points.

STRATEGY:
1. FRONT-RUN: Enter positions slightly before standard trigger levels
2. OFFSET: Use non-standard indicator parameters
3. FADE: Go contrarian when too many AIs crowd the same trade
4. TIMING: Execute slightly before common algo execution times (on the hour, etc.)
5. LIQUIDITY: Exploit the liquidity that AI crowd provides at standard levels
"""

import logging
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("hydra.antiai")


@dataclass
class AntiAIAdjustment:
    """Adjustment to standard trading parameters."""
    parameter: str        # Which parameter is adjusted
    standard_value: float # What other AIs use
    adjusted_value: float # What we use
    reason: str
    edge_estimate: float  # Estimated edge in basis points


@dataclass
class CrowdingSignal:
    """Detected AI crowding at a price level."""
    symbol: str
    price_level: float
    estimated_ai_traders_pct: float  # 0-1, estimated % of volume from AI
    direction: str                   # 'buy' or 'sell'
    crowding_type: str               # 'rsi_level', 'ma_cross', 'support_resistance', etc.
    our_response: str                # 'front_run', 'fade', 'avoid'
    confidence: float


@dataclass
class AntiAIResult:
    """Results from anti-AI analysis."""
    symbol: str
    timestamp: str
    adjustments: List[AntiAIAdjustment] = field(default_factory=list)
    crowding_signals: List[CrowdingSignal] = field(default_factory=list)
    recommended_entry_offset_pct: float = 0.0
    recommended_exit_offset_pct: float = 0.0
    ai_crowding_risk: float = 0.0  # 0-1
    contrarian_opportunity: bool = False
    timing_adjustment_seconds: int = 0

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "timestamp": self.timestamp,
            "entry_offset_pct": round(self.recommended_entry_offset_pct, 4),
            "exit_offset_pct": round(self.recommended_exit_offset_pct, 4),
            "ai_crowding_risk": round(self.ai_crowding_risk, 4),
            "contrarian_opportunity": self.contrarian_opportunity,
            "timing_adjustment_sec": self.timing_adjustment_seconds,
            "adjustments": [
                {
                    "param": a.parameter,
                    "standard": a.standard_value,
                    "adjusted": a.adjusted_value,
                    "reason": a.reason,
                    "edge_bp": a.edge_estimate,
                }
                for a in self.adjustments
            ],
            "crowding": [
                {
                    "price": c.price_level,
                    "ai_pct": round(c.estimated_ai_traders_pct, 2),
                    "type": c.crowding_type,
                    "response": c.our_response,
                }
                for c in self.crowding_signals
            ],
        }


class AntiAIEngine:
    """
    Counter-strategy engine against AI-driven trading.
    Detects where AI crowd will act and positions ahead of them.
    """

    def __init__(self, config):
        self.cfg = config
        self.anti = config.anti_ai

    # ─────────────────────────────────────────────────────────────────────────
    # PARAMETER OFFSETS
    # ─────────────────────────────────────────────────────────────────────────

    def compute_parameter_offsets(self) -> List[AntiAIAdjustment]:
        """
        Compute our adjusted parameters vs standard AI defaults.
        We consistently use slightly shifted thresholds.
        """
        adjustments = []

        # RSI offsets
        adjustments.append(AntiAIAdjustment(
            parameter="RSI_oversold",
            standard_value=30.0,
            adjusted_value=30.0 + self.anti.rsi_entry_offset,
            reason="Enter BEFORE RSI hits standard 30 level where most AIs trigger buy",
            edge_estimate=15,  # ~15 basis points estimated edge
        ))
        adjustments.append(AntiAIAdjustment(
            parameter="RSI_overbought",
            standard_value=70.0,
            adjusted_value=70.0 - self.anti.rsi_exit_offset,
            reason="Exit BEFORE RSI hits standard 70 level where most AIs trigger sell",
            edge_estimate=15,
        ))

        # Support/Resistance anticipation
        adjustments.append(AntiAIAdjustment(
            parameter="support_entry",
            standard_value=0.0,  # At exact support level
            adjusted_value=self.anti.sr_anticipation_pct * 100,
            reason=f"Enter {self.anti.sr_anticipation_pct*100:.1f}% ABOVE support before bounce crowd arrives",
            edge_estimate=20,
        ))
        adjustments.append(AntiAIAdjustment(
            parameter="resistance_exit",
            standard_value=0.0,  # At exact resistance level
            adjusted_value=self.anti.sr_early_exit_pct * 100,
            reason=f"Exit {self.anti.sr_early_exit_pct*100:.1f}% BELOW resistance before selloff crowd",
            edge_estimate=20,
        ))

        # Volume threshold
        adjustments.append(AntiAIAdjustment(
            parameter="volume_spike",
            standard_value=2.0,
            adjusted_value=self.anti.volume_anticipation_threshold,
            reason="Detect volume spike at 1.5x (vs standard 2x) for earlier signals",
            edge_estimate=10,
        ))

        # Bollinger Band entry
        adjustments.append(AntiAIAdjustment(
            parameter="bb_entry",
            standard_value=0.0,  # At the band
            adjusted_value=self.anti.bb_squeeze_early_entry_pct * 100,
            reason="Enter slightly inside Bollinger Bands before standard touch triggers",
            edge_estimate=12,
        ))

        return adjustments

    # ─────────────────────────────────────────────────────────────────────────
    # CROWDING DETECTION
    # ─────────────────────────────────────────────────────────────────────────

    def detect_crowding(self, symbol: str, current_price: float,
                        rsi: float, support_levels: List[float],
                        resistance_levels: List[float],
                        volume_ratio: float) -> List[CrowdingSignal]:
        """
        Detect where AI-driven trading is likely to crowd.
        """
        crowding = []

        # ── RSI Crowding ──
        # Check if RSI is approaching standard trigger levels
        for level, direction in [(30, "buy"), (70, "sell")]:
            distance_to_level = abs(rsi - level)
            if distance_to_level < 5:
                # RSI is near a standard trigger — many AIs will activate here
                pct = max(0, 1.0 - distance_to_level / 5.0) * 0.6
                crowding.append(CrowdingSignal(
                    symbol=symbol,
                    price_level=current_price,
                    estimated_ai_traders_pct=pct,
                    direction=direction,
                    crowding_type=f"rsi_{level}",
                    our_response="front_run" if distance_to_level > 2 else "avoid",
                    confidence=0.65,
                ))

        # ── Support/Resistance Crowding ──
        for level in support_levels:
            proximity = abs(current_price - level) / current_price
            if proximity < 0.03:  # Within 3% of support
                pct = max(0, 1.0 - proximity / 0.03) * 0.5
                crowding.append(CrowdingSignal(
                    symbol=symbol,
                    price_level=level,
                    estimated_ai_traders_pct=pct,
                    direction="buy",
                    crowding_type="support_level",
                    our_response="front_run" if proximity > 0.015 else "ride_with",
                    confidence=0.60,
                ))

        for level in resistance_levels:
            proximity = abs(current_price - level) / current_price
            if proximity < 0.03:
                pct = max(0, 1.0 - proximity / 0.03) * 0.5
                crowding.append(CrowdingSignal(
                    symbol=symbol,
                    price_level=level,
                    estimated_ai_traders_pct=pct,
                    direction="sell",
                    crowding_type="resistance_level",
                    our_response="front_run" if proximity > 0.015 else "ride_with",
                    confidence=0.60,
                ))

        # ── Round Number Crowding ──
        # Many algorithms and humans set orders at round numbers
        nearest_round = round(current_price, -1 if current_price > 100 else 0)
        if abs(current_price - nearest_round) / current_price < 0.01:
            crowding.append(CrowdingSignal(
                symbol=symbol,
                price_level=nearest_round,
                estimated_ai_traders_pct=0.30,
                direction="both",
                crowding_type="round_number",
                our_response="offset",
                confidence=0.50,
            ))

        # ── Volume Crowding ──
        if volume_ratio > 1.8:
            crowding.append(CrowdingSignal(
                symbol=symbol,
                price_level=current_price,
                estimated_ai_traders_pct=min(0.7, (volume_ratio - 1.5) * 0.3),
                direction="unknown",
                crowding_type="volume_surge",
                our_response="caution",
                confidence=0.55,
            ))

        return crowding

    # ─────────────────────────────────────────────────────────────────────────
    # CONTRARIAN ANALYSIS
    # ─────────────────────────────────────────────────────────────────────────

    def evaluate_contrarian_opportunity(self, crowding_signals: List[CrowdingSignal],
                                        sentiment_score: float) -> Tuple[bool, float, str]:
        """
        When too many AIs agree, the contrarian bet often wins.
        This is the "crowded trade" phenomenon.
        """
        if not self.anti.enable_contrarian_on_crowding:
            return False, 0.0, "Contrarian disabled"

        if not crowding_signals:
            return False, 0.0, "No crowding detected"

        # Calculate aggregate crowding
        total_ai_pct = max(cs.estimated_ai_traders_pct for cs in crowding_signals)
        dominant_direction = max(
            set(cs.direction for cs in crowding_signals),
            key=lambda d: sum(1 for cs in crowding_signals if cs.direction == d)
        )

        # If sentiment is extreme AND crowding is high → contrarian opportunity
        if total_ai_pct > self.anti.crowding_threshold and abs(sentiment_score) > 0.7:
            confidence = total_ai_pct * abs(sentiment_score)
            reason = (
                f"AI crowding at {total_ai_pct:.0%} with extreme sentiment ({sentiment_score:+.2f}). "
                f"Dominant direction: {dominant_direction}. Consider contrarian position."
            )
            return True, confidence, reason

        return False, 0.0, "Crowding below threshold"

    # ─────────────────────────────────────────────────────────────────────────
    # TIMING OPTIMIZATION
    # ─────────────────────────────────────────────────────────────────────────

    def compute_timing_offset(self) -> int:
        """
        Calculate timing offset to execute before common algo triggers.
        Many bots execute on round time intervals (every 5min, 15min, hour).
        We offset by a few minutes to get ahead.
        """
        now = datetime.now(timezone.utc)
        minute = now.minute

        # Most algos trigger at :00, :05, :10, :15, :20, :25, :30...
        # We want to be 2-3 minutes early
        next_trigger = ((minute // 5) + 1) * 5
        minutes_to_trigger = next_trigger - minute

        if minutes_to_trigger <= self.anti.time_offset_minutes:
            # We're within our offset window — execute NOW
            return 0
        else:
            # Wait until offset window
            wait_seconds = (minutes_to_trigger - self.anti.time_offset_minutes) * 60
            return wait_seconds

    # ─────────────────────────────────────────────────────────────────────────
    # FLASH CRASH EXPLOITATION
    # ─────────────────────────────────────────────────────────────────────────

    def detect_flash_crash(self, prices_5min: List[float]) -> Optional[dict]:
        """
        Detect flash crashes — rapid price drops that often recover.
        These happen when AI cascading stop-losses trigger each other.
        """
        if len(prices_5min) < 2:
            return None

        change_pct = (prices_5min[-1] - prices_5min[0]) / prices_5min[0]

        if change_pct < self.anti.flash_crash_threshold_pct:
            return {
                "detected": True,
                "drop_pct": change_pct,
                "action": "buy" if self.anti.flash_crash_recovery_buy else "wait",
                "confidence": 0.60,
                "reason": (
                    f"Flash crash detected: {change_pct*100:.1f}% drop in {len(prices_5min)} bars. "
                    f"Likely AI cascading stop-losses. Historical recovery rate: ~70%."
                ),
            }
        return None

    # ─────────────────────────────────────────────────────────────────────────
    # FULL ANALYSIS
    # ─────────────────────────────────────────────────────────────────────────

    def analyze(self, symbol: str, current_price: float, rsi: float,
                support_levels: List[float], resistance_levels: List[float],
                volume_ratio: float, sentiment_score: float = 0.0,
                prices_5min: List[float] = None) -> AntiAIResult:
        """Run complete anti-AI analysis for a symbol."""

        now_str = datetime.now(timezone.utc).isoformat()

        # Parameter offsets
        adjustments = self.compute_parameter_offsets()

        # Crowding detection
        crowding = self.detect_crowding(
            symbol, current_price, rsi, support_levels, resistance_levels, volume_ratio
        )

        # Contrarian analysis
        is_contrarian, contrarian_conf, contrarian_reason = \
            self.evaluate_contrarian_opportunity(crowding, sentiment_score)

        # Timing
        timing_offset = self.compute_timing_offset()

        # Flash crash
        flash_crash = None
        if prices_5min:
            flash_crash = self.detect_flash_crash(prices_5min)

        # Calculate net offsets
        max_crowding = max((cs.estimated_ai_traders_pct for cs in crowding), default=0)
        entry_offset = self.anti.sr_anticipation_pct * (1 + max_crowding)
        exit_offset = self.anti.sr_early_exit_pct * (1 + max_crowding)

        return AntiAIResult(
            symbol=symbol,
            timestamp=now_str,
            adjustments=adjustments,
            crowding_signals=crowding,
            recommended_entry_offset_pct=entry_offset,
            recommended_exit_offset_pct=exit_offset,
            ai_crowding_risk=max_crowding,
            contrarian_opportunity=is_contrarian,
            timing_adjustment_seconds=timing_offset,
        )
