"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Machine Learning Engine                                            ║
║  Learns from trade history to improve confidence scoring over time           ║
╚══════════════════════════════════════════════════════════════════════════════╝

HOW IT WORKS:
  1. Every trade (entry + exit) is logged with ALL indicators at that moment
  2. After MIN_TRADES trades, the ML model trains on this data
  3. Features: tech_score, sent_score, rsi, macd, volume_ratio, whale_score,
     mtf_alignment, hour_of_day, day_of_week, vix_level, etc.
  4. Target: was the trade profitable? (binary classification)
  5. The trained model gives a "ML confidence" score to new signals
  6. This ML score adjusts the composite confidence up or down

SELF-IMPROVING: The model retrains weekly with new data, so it adapts to
changing market conditions. What worked last month may not work next month,
and the model adjusts.
"""

import os
import json
import logging
import csv
from datetime import datetime, timezone
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Tuple
from pathlib import Path

logger = logging.getLogger("hydra.ml")

# Minimum trades before ML can train
MIN_TRADES_TO_TRAIN = 50   # Start with 50, ideal is 200+
RETRAIN_INTERVAL_TRADES = 25  # Retrain every 25 new trades


@dataclass
class TradeRecord:
    """Complete record of a trade with all indicator values at entry."""
    # Trade info
    timestamp: str
    symbol: str
    action: str       # 'BUY' or 'SELL'
    entry_price: float
    exit_price: float = 0.0
    pnl_pct: float = 0.0
    profitable: int = 0    # 1=win, 0=loss
    hold_duration_hours: float = 0.0

    # Technical indicators at entry
    tech_score: float = 0.0
    sent_score: float = 0.0
    rsi: float = 50.0
    macd_histogram: float = 0.0
    bb_position: float = 0.5
    volume_ratio: float = 1.0
    adx: float = 20.0
    trend_strength: float = 0.0
    volatility: float = 0.02

    # Advanced signals at entry
    whale_score: float = 0.0
    mtf_alignment: float = 0.0
    scalp_boost: float = 0.0
    anti_ai_crowding: float = 0.0
    sentiment_urgency: float = 0.0

    # Context
    hour_of_day: int = 12
    day_of_week: int = 2
    confidence_at_entry: float = 0.5
    composite_score: float = 0.0


class MLEngine:
    """
    Machine learning engine that learns from trade history.
    Uses gradient boosting (LightGBM or sklearn) to predict trade outcomes.
    """

    def __init__(self):
        self._data_file = "trade_history_ml.csv"
        self._model_file = "hydra_ml_model.json"
        self._model = None
        self._is_trained = False
        self._trades_since_train = 0
        self._feature_names = [
            "tech_score", "sent_score", "rsi", "macd_histogram",
            "bb_position", "volume_ratio", "adx", "trend_strength",
            "volatility", "whale_score", "mtf_alignment", "scalp_boost",
            "anti_ai_crowding", "sentiment_urgency",
            "hour_of_day", "day_of_week", "confidence_at_entry", "composite_score",
        ]
        self._total_trades = 0

        # Load existing data count
        if os.path.exists(self._data_file):
            try:
                with open(self._data_file, "r") as f:
                    self._total_trades = sum(1 for _ in f) - 1  # Minus header
                logger.info(f"ML Engine: {self._total_trades} historical trades loaded")
            except Exception:
                pass

        # Try to load existing model
        self._load_model()

    def record_trade(self, record: TradeRecord):
        """Save a completed trade to the history file."""
        file_exists = os.path.exists(self._data_file)

        try:
            with open(self._data_file, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=list(asdict(record).keys()))
                if not file_exists:
                    writer.writeheader()
                writer.writerow(asdict(record))

            self._total_trades += 1
            self._trades_since_train += 1

            logger.info(f"ML: Trade #{self._total_trades} recorded "
                       f"({'WIN' if record.profitable else 'LOSS'}: {record.pnl_pct:+.1%})")

            # Check if we should retrain
            if self._total_trades >= MIN_TRADES_TO_TRAIN and \
               self._trades_since_train >= RETRAIN_INTERVAL_TRADES:
                self._train()

        except Exception as e:
            logger.error(f"ML record error: {e}")

    def predict_confidence(self, features: Dict[str, float]) -> Optional[float]:
        """
        Predict win probability for a potential trade.
        Returns ML-adjusted confidence (0-1) or None if model not trained.
        """
        if not self._is_trained or self._model is None:
            return None

        try:
            import numpy as np

            # Build feature vector in correct order
            X = np.array([[features.get(f, 0.0) for f in self._feature_names]])

            if hasattr(self._model, 'predict_proba'):
                proba = self._model.predict_proba(X)[0][1]  # P(win)
            else:
                proba = float(self._model.predict(X)[0])

            return float(proba)

        except Exception as e:
            logger.debug(f"ML prediction error: {e}")
            return None

    def get_ml_adjustment(self, features: Dict[str, float],
                          current_confidence: float) -> Tuple[float, str]:
        """
        Get ML-based adjustment to signal confidence.
        Returns (adjusted_confidence, explanation).
        """
        ml_pred = self.predict_confidence(features)

        if ml_pred is None:
            remaining = max(0, MIN_TRADES_TO_TRAIN - self._total_trades)
            return current_confidence, f"ML not trained yet ({self._total_trades} trades, need {MIN_TRADES_TO_TRAIN})"

        # Blend ML prediction with current confidence
        # ML weight increases as we get more training data
        ml_weight = min(0.30, self._total_trades / 1000)  # Max 30% weight
        adjusted = current_confidence * (1 - ml_weight) + ml_pred * ml_weight

        if ml_pred > current_confidence + 0.1:
            explanation = f"ML BOOST: {ml_pred:.0%} win probability (history favors this pattern)"
        elif ml_pred < current_confidence - 0.1:
            explanation = f"ML CAUTION: {ml_pred:.0%} win probability (history warns against this)"
        else:
            explanation = f"ML confirms: {ml_pred:.0%} win probability"

        return adjusted, explanation

    def get_status(self) -> dict:
        """Get ML engine status."""
        return {
            "total_trades": self._total_trades,
            "min_trades_needed": MIN_TRADES_TO_TRAIN,
            "is_trained": self._is_trained,
            "trades_since_train": self._trades_since_train,
            "model_loaded": self._model is not None,
        }

    # ─────────────────────────────────────────────────────────────────────────
    # TRAINING
    # ─────────────────────────────────────────────────────────────────────────

    def _train(self):
        """Train the ML model on historical trade data."""
        logger.info(f"ML: Training on {self._total_trades} trades...")

        try:
            import pandas as pd
            import numpy as np

            # Load data
            df = pd.read_csv(self._data_file)

            if len(df) < MIN_TRADES_TO_TRAIN:
                logger.info(f"ML: Not enough data yet ({len(df)}/{MIN_TRADES_TO_TRAIN})")
                return

            # Prepare features and target
            available_features = [f for f in self._feature_names if f in df.columns]
            X = df[available_features].fillna(0).values
            y = df["profitable"].values

            # Check we have both wins and losses
            if y.sum() == 0 or y.sum() == len(y):
                logger.info("ML: All trades same outcome — need more diversity")
                return

            # Try LightGBM first (faster, better), fall back to sklearn
            try:
                import lightgbm as lgb

                train_data = lgb.Dataset(X, label=y, feature_name=available_features)
                params = {
                    "objective": "binary",
                    "metric": "binary_logloss",
                    "num_leaves": 15,
                    "learning_rate": 0.05,
                    "feature_fraction": 0.8,
                    "verbose": -1,
                }
                self._model = lgb.train(params, train_data, num_boost_round=100)
                logger.info("ML: Trained with LightGBM")

            except ImportError:
                # Fall back to sklearn
                from sklearn.ensemble import GradientBoostingClassifier
                from sklearn.model_selection import cross_val_score

                model = GradientBoostingClassifier(
                    n_estimators=100, max_depth=3, learning_rate=0.05,
                    min_samples_split=5, random_state=42,
                )
                model.fit(X, y)

                # Quick validation
                if len(X) >= 30:
                    scores = cross_val_score(model, X, y, cv=min(5, len(X) // 10), scoring="accuracy")
                    accuracy = scores.mean()
                    logger.info(f"ML: Trained with sklearn (accuracy: {accuracy:.0%})")
                else:
                    logger.info("ML: Trained with sklearn (too few samples for CV)")

                self._model = model

            self._is_trained = True
            self._trades_since_train = 0
            self._save_model()

            # Log feature importance
            self._log_feature_importance(available_features)

        except Exception as e:
            logger.error(f"ML training failed: {e}")

    def _log_feature_importance(self, feature_names: list):
        """Log which features are most important for predictions."""
        try:
            if hasattr(self._model, 'feature_importance'):
                # LightGBM
                importance = self._model.feature_importance(importance_type='gain')
            elif hasattr(self._model, 'feature_importances_'):
                # sklearn
                importance = self._model.feature_importances_
            else:
                return

            pairs = sorted(zip(feature_names, importance), key=lambda x: x[1], reverse=True)
            top5 = pairs[:5]
            logger.info("ML: Top features: " + ", ".join(f"{name}={imp:.0f}" for name, imp in top5))

        except Exception:
            pass

    def _save_model(self):
        """Save model metadata (not the model itself — it retrains from data)."""
        try:
            meta = {
                "trained_at": datetime.now(timezone.utc).isoformat(),
                "total_trades": self._total_trades,
                "is_trained": self._is_trained,
            }
            with open(self._model_file, "w") as f:
                json.dump(meta, f)
        except Exception:
            pass

    def _load_model(self):
        """Check if there's enough data to train on startup."""
        if os.path.exists(self._data_file) and self._total_trades >= MIN_TRADES_TO_TRAIN:
            try:
                self._train()
            except Exception as e:
                logger.debug(f"ML: Could not train on startup: {e}")

    def build_features_from_signal(self, signal, tech_result=None,
                                    whale_score=0, mtf_alignment=0,
                                    scalp_boost=0) -> Dict[str, float]:
        """Build feature dict from a trade signal for prediction."""
        now = datetime.now(timezone.utc)

        features = {
            "tech_score": signal.technical_score,
            "sent_score": signal.sentiment_score,
            "rsi": 50.0,
            "macd_histogram": 0.0,
            "bb_position": 0.5,
            "volume_ratio": 1.0,
            "adx": 20.0,
            "trend_strength": 0.0,
            "volatility": 0.02,
            "whale_score": whale_score,
            "mtf_alignment": mtf_alignment,
            "scalp_boost": scalp_boost,
            "anti_ai_crowding": 0.0,
            "sentiment_urgency": signal.urgency,
            "hour_of_day": now.hour,
            "day_of_week": now.weekday(),
            "confidence_at_entry": signal.confidence,
            "composite_score": (signal.technical_score + signal.sentiment_score) / 2,
        }

        # Extract from technical result if available
        if tech_result:
            features["trend_strength"] = tech_result.trend_strength
            features["volatility"] = tech_result.volatility
            for sig in tech_result.signals:
                if sig.indicator == "RSI":
                    features["rsi"] = sig.value
                elif sig.indicator == "MACD":
                    features["macd_histogram"] = sig.value
                elif sig.indicator == "BollingerBands":
                    features["bb_position"] = sig.value
                elif sig.indicator == "Volume":
                    features["volume_ratio"] = sig.value
                elif sig.indicator == "ADX":
                    features["adx"] = sig.value

        return features
