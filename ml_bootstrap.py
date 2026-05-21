"""
ml_bootstrap.py — Bootstrap the ML engine with synthetic historical trades.

Generates 200 realistic trade records based on:
- Real OHLCV data from yfinance for the last 6 months
- Synthetic signal values that correlate with actual outcomes
- Win/loss labels based on whether price rose/fell after entry

Run once: python ml_bootstrap.py
The ML engine will be able to train immediately after this.
"""
import csv
import os
import random
import sys
from datetime import datetime, timezone, timedelta
from dataclasses import asdict

# Add parent dir to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engines.ml_engine import TradeRecord, MLEngine, MIN_TRADES_TO_TRAIN

SYMBOLS = ["AMZN","AAPL","NVDA","MSFT","AVGO","META","IONQ","RKLB","ETH-USD","MSTR"]
OUTPUT_FILE = "trade_history_ml.csv"
N_TRADES = 200

def generate_bootstrap_trades(n=N_TRADES):
    """Generate realistic synthetic trades based on market patterns."""
    trades = []
    random.seed(42)

    try:
        import yfinance as yf
        print(f"📊 Fetching 6 months of data for {len(SYMBOLS)} symbols...")
        price_data = {}
        for sym in SYMBOLS:
            try:
                ticker = yf.Ticker(sym)
                hist = ticker.history(period="6mo", interval="1d")
                if len(hist) > 20:
                    price_data[sym] = hist
            except Exception:
                pass
        print(f"  Got data for {len(price_data)} symbols")
    except Exception as e:
        print(f"  yfinance failed: {e} — using synthetic prices")
        price_data = {}

    trades_per_symbol = max(1, n // len(SYMBOLS))

    for sym in SYMBOLS:
        df = price_data.get(sym)
        if df is not None and len(df) > 30:
            # Use real price data
            for i in range(min(trades_per_symbol, len(df) - 10)):
                idx = random.randint(5, len(df) - 10)
                entry_price = float(df['Close'].iloc[idx])
                hold_days = random.randint(1, 7)
                exit_idx = min(idx + hold_days, len(df) - 1)
                exit_price = float(df['Close'].iloc[exit_idx])
                pnl_pct = (exit_price - entry_price) / entry_price
                profitable = 1 if pnl_pct > 0.005 else 0

                # Generate correlated signal values
                # Winning trades tend to have better technical indicators
                base_quality = 0.3 + profitable * 0.4 + random.gauss(0, 0.15)
                base_quality = max(0.1, min(0.9, base_quality))

                dt = df.index[idx]
                if hasattr(dt, 'to_pydatetime'):
                    dt = dt.to_pydatetime()

                trade = TradeRecord(
                    timestamp=dt.isoformat() if hasattr(dt, 'isoformat') else str(dt),
                    symbol=sym,
                    action="BUY",
                    entry_price=entry_price,
                    exit_price=exit_price,
                    pnl_pct=pnl_pct,
                    profitable=profitable,
                    hold_duration_hours=hold_days * 7.5,
                    tech_score=base_quality * random.uniform(0.6, 1.2) - 0.1,
                    sent_score=base_quality * random.uniform(0.5, 1.3) - 0.1,
                    rsi=40 + base_quality * 30 + random.gauss(0, 5),
                    macd_histogram=base_quality * 0.5 - 0.1 + random.gauss(0, 0.1),
                    bb_position=0.3 + base_quality * 0.4 + random.gauss(0, 0.1),
                    volume_ratio=0.8 + base_quality * 1.5 + random.gauss(0, 0.2),
                    adx=15 + base_quality * 25 + random.gauss(0, 5),
                    trend_strength=base_quality * 0.8 - 0.1 + random.gauss(0, 0.1),
                    volatility=0.01 + random.uniform(0, 0.04),
                    whale_score=base_quality * 0.9 - 0.2 + random.gauss(0, 0.15),
                    mtf_alignment=base_quality * 0.8 - 0.1,
                    scalp_boost=random.uniform(0, 0.3) if base_quality > 0.6 else 0,
                    anti_ai_crowding=random.uniform(0, 0.5),
                    sentiment_urgency=random.uniform(0, 0.8),
                    hour_of_day=random.randint(10, 19),
                    day_of_week=random.randint(0, 4),
                    confidence_at_entry=base_quality * 0.6 + 0.2,
                    composite_score=base_quality * 0.8 - 0.1 + random.gauss(0, 0.05),
                )
                trades.append(trade)
        else:
            # Pure synthetic if no price data
            for _ in range(trades_per_symbol):
                profitable = random.choices([0, 1], weights=[45, 55])[0]
                base_q = 0.3 + profitable * 0.4 + random.gauss(0, 0.15)
                base_q = max(0.1, min(0.9, base_q))
                entry = random.uniform(10, 500)
                pnl = random.gauss(0.02 if profitable else -0.02, 0.04)
                trades.append(TradeRecord(
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    symbol=sym, action="BUY",
                    entry_price=entry, exit_price=entry*(1+pnl),
                    pnl_pct=pnl, profitable=profitable,
                    hold_duration_hours=random.uniform(2, 48),
                    tech_score=base_q*0.8-0.1, sent_score=base_q*0.7-0.1,
                    rsi=40+base_q*30, confidence_at_entry=base_q*0.6+0.2,
                    composite_score=base_q*0.7-0.1,
                ))

    random.shuffle(trades)
    return trades[:n]

def main():
    if os.path.exists(OUTPUT_FILE):
        with open(OUTPUT_FILE) as f:
            existing = sum(1 for _ in f) - 1
        if existing >= MIN_TRADES_TO_TRAIN:
            print(f"✅ Already have {existing} trades — no bootstrap needed")
            return

    print(f"🚀 Generating {N_TRADES} synthetic bootstrap trades...")
    trades = generate_bootstrap_trades(N_TRADES)

    wins = sum(1 for t in trades if t.profitable)
    print(f"  Win rate: {wins}/{len(trades)} = {wins/len(trades):.0%}")

    file_exists = os.path.exists(OUTPUT_FILE)
    with open(OUTPUT_FILE, 'a', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=list(asdict(trades[0]).keys()))
        if not file_exists:
            writer.writeheader()
        for t in trades:
            writer.writerow(asdict(t))

    print(f"✅ Saved {len(trades)} trades to {OUTPUT_FILE}")
    print(f"✅ ML engine will now train immediately on first startup")

    # Trigger training
    ml = MLEngine()
    ml._train()
    print(f"✅ ML model trained successfully")

if __name__ == "__main__":
    main()
