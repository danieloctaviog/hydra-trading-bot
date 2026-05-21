"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Signal Generator & Trade Decision Engine                           ║
║  Combines Technical + Sentiment + Cross-Market + Anti-AI → Trade Signals    ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import logging
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from enum import Enum

logger = logging.getLogger("hydra.signals")


class TradeAction(Enum):
    STRONG_BUY = "STRONG_BUY"
    BUY = "BUY"
    HOLD = "HOLD"
    SELL = "SELL"
    STRONG_SELL = "STRONG_SELL"
    NO_ACTION = "NO_ACTION"


@dataclass
class TradeSignal:
    """A fully-formed trade signal ready for execution."""
    symbol: str
    action: TradeAction
    confidence: float                 # 0-1
    entry_price: Optional[float] = None
    stop_loss: float = 0.0
    take_profit_1: float = 0.0
    take_profit_2: float = 0.0
    take_profit_3: float = 0.0
    position_size_pct: float = 0.0    # % of portfolio
    time_horizon: str = "swing"       # 'scalp', 'intraday', 'swing', 'position'
    urgency: float = 0.5             # 0-1
    expires_at: Optional[str] = None

    # Component scores
    technical_score: float = 0.0
    sentiment_score: float = 0.0
    cross_market_score: float = 0.0
    anti_ai_score: float = 0.0

    # Reasoning
    reasons: List[str] = field(default_factory=list)
    risks: List[str] = field(default_factory=list)

    # Anti-AI adjustments applied
    entry_offset_applied: float = 0.0
    timing_offset_seconds: int = 0

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "action": self.action.value,
            "confidence": round(self.confidence, 4),
            "entry_price": self.entry_price,
            "stop_loss": round(self.stop_loss, 4) if self.stop_loss else None,
            "take_profits": [
                round(self.take_profit_1, 4) if self.take_profit_1 else None,
                round(self.take_profit_2, 4) if self.take_profit_2 else None,
                round(self.take_profit_3, 4) if self.take_profit_3 else None,
            ],
            "position_size_pct": round(self.position_size_pct, 4),
            "time_horizon": self.time_horizon,
            "urgency": round(self.urgency, 4),
            "scores": {
                "technical": round(self.technical_score, 4),
                "sentiment": round(self.sentiment_score, 4),
                "cross_market": round(self.cross_market_score, 4),
                "anti_ai": round(self.anti_ai_score, 4),
            },
            "reasons": self.reasons,
            "risks": self.risks,
        }


class SignalGenerator:
    """
    Combines all analysis engines into actionable trade signals.
    This is the BRAIN of Hydra.
    """

    def __init__(self, config):
        self.cfg = config
        self.sig_cfg = config.signals
        self.risk_cfg = config.risk

    def generate_signal(self, symbol: str, current_price: float,
                        technical_result, sentiment_result,
                        cross_market_result, anti_ai_result,
                        whale_score: float = 0.0, whale_conf: float = 0.0) -> TradeSignal:
        """
        Generate a trade signal by combining all analysis engines.

        Scoring weights (configurable):
        - Technical: 35%
        - Sentiment: 25%
        - Cross-Market: 20%
        - Anti-AI: 10%
        - Fundamental: 10% (via sentiment LLM)
        """

        # ── Extract component scores ──
        tech_score = technical_result.overall_score if technical_result else 0
        tech_conf = technical_result.overall_confidence if technical_result else 0

        sent_score = sentiment_result.overall_score if sentiment_result else 0
        sent_conf = sentiment_result.overall_confidence if sentiment_result else 0

        # Cross-market score
        cm_score = 0.0
        cm_conf = 0.0
        if cross_market_result and cross_market_result.signals:
            bullish_w = sum(
                s.strength * s.confidence
                for s in cross_market_result.signals if s.direction == "bullish"
            )
            bearish_w = sum(
                s.strength * s.confidence
                for s in cross_market_result.signals if s.direction == "bearish"
            )
            total_w = bullish_w + bearish_w
            if total_w > 0:
                cm_score = (bullish_w - bearish_w) / total_w
                cm_conf = min(1.0, total_w / len(cross_market_result.signals))
            # Dampen cross_market's negative pull in risk_off:
            # A bearish macro environment should reduce confidence but not
            # completely suppress individual stock BUY signals.
            # Cap the downward contribution to -0.15 so good individual signals survive.
            if cm_score < -0.15:
                cm_score = -0.15

        # Anti-AI adjustments
        ai_score = 0.0
        ai_conf = 0.0
        entry_offset = 0.0
        timing_offset = 0
        if anti_ai_result:
            # If contrarian opportunity detected, it can flip the signal
            if anti_ai_result.contrarian_opportunity:
                ai_score = -0.3 * (1 if tech_score > 0 else -1)  # Slight push against crowd
                ai_conf = 0.5
            entry_offset = anti_ai_result.recommended_entry_offset_pct
            timing_offset = anti_ai_result.timing_adjustment_seconds
            ai_conf = max(ai_conf, 1 - anti_ai_result.ai_crowding_risk)

        # ── Weighted combination ──
        w = self.sig_cfg
        # cm in composite is floored at 0 for individual stock signals.
        # Rationale: macro headwind (VIX high, risk=elevated) already reduces
        # POSITION SIZE via exposure_mult. Letting it also drag down the composite
        # causes double-penalization and kills valid signals in all risk-elevated markets.
        # Macro tailwind (cm positive) still boosts composite — asymmetric but correct.
        cm_for_composite = max(0.0, cm_score)
        components = [
            (tech_score, tech_conf, w.weight_technical),
            (sent_score, sent_conf, w.weight_sentiment),
            (cm_for_composite, cm_conf, w.weight_cross_market),
            (ai_score, ai_conf, w.weight_anti_ai),
            (whale_score, whale_conf, getattr(w, 'weight_whale', 0.10)),
        ]

        total_weight = sum(conf * weight for _, conf, weight in components if conf > 0)
        if total_weight > 0:
            composite_score = sum(
                score * conf * weight for score, conf, weight in components
            ) / total_weight
        else:
            composite_score = 0

        # ── Confidence calculation ──
        # Count how many engines have valid data
        active_engines = sum(1 for _, conf, _ in components if conf > 0.1)

        # Count how many engines agree on direction
        # FIX 1: Include whale in alignment (was components[:4], missing whale)
        # FIX 2: cm only counts as disagreement if meaningfully negative (< -0.15)
        #         A slightly negative cm (-0.05 to -0.15) in "risk=elevated" regime
        #         is macro caution, not a directional signal against the trade.
        score_signs = []
        if tech_conf > 0.1:
            score_signs.append(1 if tech_score > 0.05 else (-1 if tech_score < -0.05 else 0))
        if sent_conf > 0.1:
            score_signs.append(1 if sent_score > 0.05 else (-1 if sent_score < -0.05 else 0))
        if cm_conf > 0.1:
            # Only count cm as a direction signal if it's meaningfully directional
            score_signs.append(1 if cm_score > 0.10 else (-1 if cm_score < -0.15 else 0))
        if ai_conf > 0.1:
            score_signs.append(1 if ai_score > 0.05 else (-1 if ai_score < -0.05 else 0))
        if whale_conf > 0.1:
            # Whale is a strong signal — include it in alignment
            score_signs.append(1 if whale_score > 0.10 else (-1 if whale_score < -0.10 else 0))

        # Agreement bonus
        if score_signs:
            dominant = 1 if composite_score > 0 else -1
            aligned = sum(1 for s in score_signs if s == dominant)
            neutral = sum(1 for s in score_signs if s == 0)
            # Neutral engines don't count against alignment
            effective_total = len(score_signs) - neutral
            alignment_ratio = aligned / max(effective_total, 1)
        else:
            alignment_ratio = 0

        # Confidence = strength of signal + agreement + data quality
        # FIX 3: Rebalance formula so real signals can cross 0.50 threshold
        # Old: composite*0.8 + alignment*0.25 + avg_conf*0.25 (max ~0.55 in practice)
        # New: composite*0.9 + alignment*0.20 + avg_conf*0.15 (max ~0.70 in practice)
        # Rationale: composite_score is the most reliable indicator — weight it more
        active_conf_avg = sum(conf for _, conf, _ in components if conf > 0.1) / max(active_engines, 1)

        confidence = min(1.0,
            abs(composite_score) * 0.90 +   # Composite is the primary signal
            alignment_ratio * 0.20 +          # Engine agreement bonus
            active_conf_avg * 0.15            # Data quality adjustment
        )

        # If only technical analysis is available but it's strong, trust it
        if active_engines <= 2 and tech_conf > 0.3 and abs(tech_score) > 0.2:
            confidence = max(confidence, abs(tech_score) * 0.85 + tech_conf * 0.25)

        # ── Entry veto: block BUY when RSI overbought + smart money selling ──────
        # Buying RSI>68 while institutions are distributing = buying from the pros
        rsi_val = getattr(technical_result, 'rsi', 50) if technical_result else 50
        veto_rsi = getattr(self.sig_cfg, 'entry_veto_rsi_overbought', 68.0)
        veto_whale = getattr(self.sig_cfg, 'entry_veto_whale_bearish', -0.3)
        if composite_score > 0 and rsi_val > veto_rsi and whale_score < veto_whale:
            return TradeSignal(
                symbol=symbol,
                action=TradeAction.NO_ACTION,
                entry_price=current_price,
                confidence=0.0,
                technical_score=tech_score,
                sentiment_score=sent_score,
                reasons=[f"VETO: RSI={rsi_val:.0f} overbought + whale score={whale_score:.2f} "
                         f"(distributing) — smart money selling into this rally"],
                horizon="skip",
            )

        # ── Volume confirmation (penalise low-volume moves) ─────────────────
        vol_req = getattr(self.sig_cfg, 'volume_confirm_multiplier', 1.2)
        vol_ratio = getattr(technical_result, 'volume_ratio', None) if technical_result else None
        if composite_score > 0.08 and vol_ratio is not None and vol_ratio < vol_req:
            confidence *= 0.80  # Penalise 20% — don't veto, just reduce conviction

        # ── Determine action (using raw confidence — NOT penalised by exposure) ──
        # exposure=80% means "trade smaller", NOT "don't trade at all"
        # Only the position SIZE shrinks in risk-off regimes, not the decision to trade
        if confidence < self.sig_cfg.min_confidence_to_trade:
            action = TradeAction.NO_ACTION
        elif composite_score > 0.35:
            action = TradeAction.STRONG_BUY
        elif composite_score > 0.08:
            action = TradeAction.BUY
        elif composite_score < -0.35:
            action = TradeAction.STRONG_SELL
        elif composite_score < -0.08:
            action = TradeAction.SELL
        else:
            action = TradeAction.HOLD

        # ── Cross-market exposure adjustment (position SIZE only) ────────────
        # exposure=0.8 → buy 80% of normal size, but still buy if signal is good
        if cross_market_result:
            exposure_mult = cross_market_result.recommended_exposure_pct
        else:
            exposure_mult = 1.0

        # ── Position sizing ──
        if action in (TradeAction.STRONG_BUY, TradeAction.BUY,
                      TradeAction.STRONG_SELL, TradeAction.SELL):
            base_size = self.risk_cfg.max_single_position_pct
            # Scale by confidence
            position_size = base_size * confidence * exposure_mult

            # Kelly criterion adjustment
            if self.risk_cfg.position_sizing_method == "kelly_modified":
                win_rate = 0.5 + composite_score * 0.15  # Estimate
                avg_win_loss_ratio = 1.5  # Assumed
                kelly = (win_rate * avg_win_loss_ratio - (1 - win_rate)) / avg_win_loss_ratio
                kelly_adjusted = max(0, kelly) * self.risk_cfg.kelly_fraction
                position_size = min(position_size, kelly_adjusted * 100)

            position_size = max(0.01, min(position_size, self.risk_cfg.max_single_position_pct))
        else:
            position_size = 0

        # ── Stop loss & take profit levels ──
        volatility = technical_result.volatility if technical_result else 0.02
        atr_multiplier = max(1.5, min(3.0, 1 / max(confidence, 0.1)))

        if action in (TradeAction.STRONG_BUY, TradeAction.BUY):
            entry = current_price * (1 - entry_offset)  # Slightly below for better fill
            stop_loss = entry * (1 - volatility * atr_multiplier)
            tp1 = entry * (1 + volatility * 1.5)
            tp2 = entry * (1 + volatility * 3.0)
            tp3 = entry * (1 + volatility * 5.0)
        elif action in (TradeAction.STRONG_SELL, TradeAction.SELL):
            entry = current_price * (1 + entry_offset)
            stop_loss = entry * (1 + volatility * atr_multiplier)
            tp1 = entry * (1 - volatility * 1.5)
            tp2 = entry * (1 - volatility * 3.0)
            tp3 = entry * (1 - volatility * 5.0)
        else:
            entry, stop_loss, tp1, tp2, tp3 = current_price, 0, 0, 0, 0

        # ── Build reasoning ──
        reasons = []
        risks = []

        if technical_result:
            trend = technical_result.trend_direction
            reasons.append(f"Technical: {trend} (score={tech_score:+.2f}, conf={tech_conf:.0%})")
            if technical_result.signals:
                top_signals = sorted(technical_result.signals, key=lambda s: s.confidence, reverse=True)[:3]
                for ts in top_signals:
                    reasons.append(f"  → {ts.indicator}: {ts.signal.name} ({ts.details})")

        if sentiment_result:
            reasons.append(f"Sentiment: {sent_score:+.2f} (conf={sent_conf:.0%}, sources={sentiment_result.sources_count})")
            if sentiment_result.catalysts:
                reasons.append(f"  → Catalysts: {', '.join(sentiment_result.catalysts[:3])}")
            if sentiment_result.dominant_narrative:
                reasons.append(f"  → Narrative: {sentiment_result.dominant_narrative[:100]}")

        if cross_market_result:
            reasons.append(f"Cross-Market: regime={cross_market_result.market_regime}, risk={cross_market_result.global_risk_level}")
            if cross_market_result.signals:
                for cms in cross_market_result.signals[:2]:
                    reasons.append(f"  → {cms.signal_type}: {cms.details[:80]}")

        if anti_ai_result and anti_ai_result.crowding_signals:
            reasons.append(f"Anti-AI: crowding risk={anti_ai_result.ai_crowding_risk:.0%}")
            if anti_ai_result.contrarian_opportunity:
                reasons.append("  → CONTRARIAN OPPORTUNITY detected")

        # Risks
        if confidence < 0.5:
            risks.append("Low confidence — consider smaller position")
        if cross_market_result and cross_market_result.global_risk_score > 0.6:
            risks.append(f"Elevated global risk: {cross_market_result.global_risk_level}")
        if anti_ai_result and anti_ai_result.ai_crowding_risk > 0.5:
            risks.append(f"High AI crowding ({anti_ai_result.ai_crowding_risk:.0%}) — watch for cascade")
        if volatility > 0.04:
            risks.append(f"High volatility ({volatility*100:.1f}%) — wider stops recommended")

        # ── Time horizon ──
        if sentiment_result and sentiment_result.urgency > 0.7:
            horizon = "intraday"
        elif confidence > 0.8 and abs(composite_score) > 0.5:
            horizon = "position"
        elif confidence > 0.6:
            horizon = "swing"
        else:
            horizon = "scalp"

        return TradeSignal(
            symbol=symbol,
            action=action,
            confidence=confidence,
            entry_price=round(entry, 4) if entry else None,
            stop_loss=round(stop_loss, 4),
            take_profit_1=round(tp1, 4),
            take_profit_2=round(tp2, 4),
            take_profit_3=round(tp3, 4),
            position_size_pct=round(position_size, 4),
            time_horizon=horizon,
            urgency=sentiment_result.urgency if sentiment_result else 0.5,
            technical_score=tech_score,
            sentiment_score=sent_score,
            cross_market_score=cm_score,
            anti_ai_score=ai_score,
            reasons=reasons,
            risks=risks,
            entry_offset_applied=entry_offset,
            timing_offset_seconds=timing_offset,
        )

    def filter_signals(self, signals: List[TradeSignal]) -> List[TradeSignal]:
        """
        Filter and rank signals, keeping only actionable ones.
        """
        actionable = [
            s for s in signals
            if s.action not in (TradeAction.NO_ACTION, TradeAction.HOLD)
            and s.confidence >= self.sig_cfg.min_confidence_to_trade
        ]

        # Sort by confidence * urgency
        actionable.sort(key=lambda s: s.confidence * (1 + s.urgency), reverse=True)

        return actionable
