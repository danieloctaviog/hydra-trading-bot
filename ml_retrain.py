"""
ML Weekly Retraining Script — Hydra Trading Bot
Run every Sunday: python ml_retrain.py
Merges real trades + synthetic bootstrap and retrains the model.
"""
import csv, os, sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from engines.ml_engine import MLEngine, TradeRecord, MIN_TRADES_TO_TRAIN

REAL_TRADES_FILE = "trade_history_ml.csv"

def main():
    ml = MLEngine()
    print(f"📊 Trade history: {ml._total_trades} trades loaded")
    if ml._total_trades < MIN_TRADES_TO_TRAIN:
        print(f"⚠️  Only {ml._total_trades}/{MIN_TRADES_TO_TRAIN} trades — running bootstrap first")
        from ml_bootstrap import main as bootstrap_main
        bootstrap_main()
        ml = MLEngine()

    ml._train()
    stats = ml.get_stats()
    print(f"✅ Model retrained — accuracy: {stats.get('accuracy','?')}")
    print(f"   Total trades: {stats.get('total_trades',0)}")
    print(f"   Top features: {stats.get('top_features','?')}")
    print(f"   Retrain time: {datetime.now().strftime('%Y-%m-%d %H:%M')}")

if __name__ == "__main__":
    main()
