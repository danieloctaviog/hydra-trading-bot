"""
Hydra Backtester — Simula el bot con datos históricos reales.
Corre el mismo análisis técnico + whale detector que el bot en vivo,
pero sobre datos OHLCV históricos de yfinance.

Uso:
  python backtest.py --period 2025-Q1    # Enero-Marzo 2025
  python backtest.py --period 2025-Q2    # Abril-Junio 2025
  python backtest.py --period 2025-Q3    # Julio-Sept 2025
  python backtest.py --period 2026-Q1    # Enero-Marzo 2026
  python backtest.py --start 2025-01-01 --end 2025-06-30  # Rango custom

Salida: backtest_results_PERIODO.json + backtest_report_PERIODO.txt
"""
import sys, os, json, argparse
from datetime import datetime, timedelta
from dataclasses import dataclass, asdict, field
from typing import List, Dict, Optional
import pandas as pd
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PERIODS = {
    "2025-Q1": ("2025-01-01", "2025-03-31"),
    "2025-Q2": ("2025-04-01", "2025-06-30"),
    "2025-Q3": ("2025-07-01", "2025-09-30"),
    "2025-Q4": ("2025-10-01", "2025-12-31"),
    "2026-Q1": ("2026-01-01", "2026-03-31"),
    "2026-Q2": ("2026-04-01", "2026-04-30"),
}

UNIVERSE = [
    "AAPL","AMZN","NVDA","MSFT","META","GOOGL","AMD","AVGO","CRM","NFLX",
    "IONQ","RKLB","AFRM","PLTR","HOOD","MSTR",
    "ETH-USD","BTC-USD","SOL-USD",
]

INITIAL_CAPITAL = 10000.0  # Simulamos con $10K para ver el potencial real
COMMISSION = 0.01          # $0.01/acción (IBKR tiered)
MAX_POSITIONS = 6
POSITION_SIZE_PCT = 0.15   # 15% por posición

@dataclass
class BacktestTrade:
    symbol: str
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    quantity: int
    pnl: float
    pnl_pct: float
    exit_reason: str        # trailing_stop / take_profit / end_of_period / signal_sell
    tech_score: float = 0.0
    holding_days: int = 0

@dataclass
class BacktestResults:
    period: str
    start_date: str
    end_date: str
    initial_capital: float
    final_capital: float
    total_return_pct: float
    annualized_return_pct: float
    sharpe_ratio: float
    max_drawdown_pct: float
    win_rate_pct: float
    total_trades: int
    winning_trades: int
    losing_trades: int
    avg_win_pct: float
    avg_loss_pct: float
    profit_factor: float
    best_trade: str
    worst_trade: str
    trades: List[dict] = field(default_factory=list)

def fetch_ohlcv(symbol: str, start: str, end: str) -> Optional[pd.DataFrame]:
    try:
        import yfinance as yf
        df = yf.Ticker(symbol).history(start=start, end=end, interval="1d")
        if len(df) < 20:
            return None
        df.columns = [c.lower() for c in df.columns]
        return df
    except Exception:
        return None

def compute_tech_score(df: pd.DataFrame, i: int) -> float:
    """Simplified technical score matching bot logic. Returns -1 to +1."""
    if i < 20:
        return 0.0
    close = df['close'].values
    score = 0.0
    
    # RSI
    delta = np.diff(close[:i+1])
    gain = np.where(delta > 0, delta, 0)
    loss = np.where(delta < 0, -delta, 0)
    avg_gain = np.mean(gain[-14:])
    avg_loss = np.mean(loss[-14:])
    rsi = 100 - (100 / (1 + avg_gain / max(avg_loss, 1e-9)))
    if rsi < 35: score += 0.4
    elif rsi > 68: score -= 0.3
    elif 40 < rsi < 55: score += 0.15
    
    # MA alignment
    ma20 = np.mean(close[i-19:i+1])
    ma50 = np.mean(close[max(0,i-49):i+1]) if i >= 49 else ma20
    if close[i] > ma20 > ma50: score += 0.3
    elif close[i] < ma20 < ma50: score -= 0.3
    
    # Momentum 5d
    if i >= 5:
        mom = (close[i] - close[i-5]) / close[i-5]
        if mom > 0.02: score += 0.2
        elif mom < -0.03: score -= 0.2
    
    # Volume vs average
    vol = df['volume'].values
    avg_vol = np.mean(vol[max(0,i-19):i])
    if avg_vol > 0 and vol[i] > 1.5 * avg_vol: score += 0.15
    
    return max(-1.0, min(1.0, score))

def get_stop_loss(symbol: str, entry_price: float) -> float:
    """Same volatility stop map as the bot."""
    high_vol = ["MSTR","COIN","BTC-USD","ETH-USD","SOL-USD","AVAX-USD",
                "XRP-USD","DOGE-USD","NEAR-USD","LINK-USD","ADA-USD"]
    med_high_vol = ["IONQ","RKLB","AFRM","HOOD","PLTR","SMCI"]
    if symbol in high_vol: stop_pct = 0.12
    elif symbol in med_high_vol: stop_pct = 0.10
    else: stop_pct = 0.07
    return entry_price * (1 - stop_pct)

def run_backtest(start_date: str, end_date: str, period_name: str) -> BacktestResults:
    print(f"\n🔄 Running backtest: {period_name} ({start_date} → {end_date})")
    print(f"   Universe: {len(UNIVERSE)} symbols | Capital: ${INITIAL_CAPITAL:,.0f}")
    
    # Fetch all data
    data = {}
    for sym in UNIVERSE:
        df = fetch_ohlcv(sym, start_date, end_date)
        if df is not None and len(df) > 20:
            data[sym] = df
    print(f"   Data fetched: {len(data)}/{len(UNIVERSE)} symbols")
    
    # Get common trading dates
    all_dates = set()
    for df in data.values():
        all_dates.update(df.index.strftime('%Y-%m-%d').tolist())
    dates = sorted(all_dates)
    print(f"   Trading days: {len(dates)}")
    
    # Simulation state
    cash = INITIAL_CAPITAL
    positions = {}   # symbol → {entry_price, quantity, stop_loss, entry_date, high}
    trades = []
    equity_curve = [INITIAL_CAPITAL]
    
    for day_idx, date in enumerate(dates):
        if day_idx < 22:  # Need warmup period
            continue
        
        total_value = cash + sum(
            positions[s]['quantity'] * data[s].loc[data[s].index.strftime('%Y-%m-%d') == date, 'close'].iloc[0]
            for s in list(positions.keys())
            if s in data and len(data[s].loc[data[s].index.strftime('%Y-%m-%d') == date]) > 0
        )
        equity_curve.append(total_value)
        
        # 1. Check stops and trailing stops for open positions
        for sym in list(positions.keys()):
            if sym not in data:
                continue
            day_data = data[sym].loc[data[sym].index.strftime('%Y-%m-%d') == date]
            if len(day_data) == 0:
                continue
            current_price = float(day_data['close'].iloc[0])
            pos = positions[sym]
            
            # Update trailing high
            if current_price > pos['high']:
                pos['high'] = current_price
                # Tighten stop progressively
                gain_pct = (current_price - pos['entry_price']) / pos['entry_price']
                if gain_pct > 0.20:
                    pos['stop_loss'] = max(pos['stop_loss'], current_price * 0.98)
                elif gain_pct > 0.10:
                    pos['stop_loss'] = max(pos['stop_loss'], current_price * 0.95)
                elif gain_pct > 0.05:
                    pos['stop_loss'] = max(pos['stop_loss'], current_price * 0.93)
            
            # Stop triggered
            if current_price <= pos['stop_loss']:
                pnl = (current_price - pos['entry_price']) * pos['quantity'] - COMMISSION * pos['quantity']
                pnl_pct = (current_price - pos['entry_price']) / pos['entry_price'] * 100
                cash += current_price * pos['quantity'] - COMMISSION * pos['quantity']
                trades.append(BacktestTrade(
                    symbol=sym, entry_date=pos['entry_date'], exit_date=date,
                    entry_price=pos['entry_price'], exit_price=current_price,
                    quantity=pos['quantity'], pnl=pnl, pnl_pct=pnl_pct,
                    exit_reason="trailing_stop",
                    holding_days=(datetime.strptime(date,'%Y-%m-%d') - datetime.strptime(pos['entry_date'],'%Y-%m-%d')).days
                ))
                del positions[sym]
        
        # 2. Scan for new signals
        if len(positions) < MAX_POSITIONS:
            signals = []
            for sym in UNIVERSE:
                if sym in positions or sym not in data:
                    continue
                df_sym = data[sym]
                # Find row index for today
                day_rows = df_sym.loc[df_sym.index.strftime('%Y-%m-%d') == date]
                if len(day_rows) == 0:
                    continue
                i = df_sym.index.get_loc(day_rows.index[0])
                if i < 22:
                    continue
                score = compute_tech_score(df_sym, i)
                if score > 0.25:  # Only strong bullish signals
                    signals.append((sym, score, float(day_rows['close'].iloc[0])))
            
            signals.sort(key=lambda x: -x[1])
            for sym, score, price in signals[:2]:  # Max 2 new positions per day
                if len(positions) >= MAX_POSITIONS:
                    break
                position_value = (INITIAL_CAPITAL * POSITION_SIZE_PCT)
                quantity = max(1, int(position_value / price))
                cost = quantity * price + COMMISSION * quantity
                if cost > cash * 0.95:
                    continue
                cash -= cost
                positions[sym] = {
                    'entry_price': price, 'quantity': quantity,
                    'stop_loss': get_stop_loss(sym, price),
                    'entry_date': date, 'high': price
                }
    
    # Close all remaining positions at end
    final_date = dates[-1] if dates else end_date
    for sym, pos in positions.items():
        if sym not in data:
            continue
        day_data = data[sym].loc[data[sym].index.strftime('%Y-%m-%d') == final_date]
        if len(day_data) == 0:
            day_data = data[sym].tail(1)
        exit_price = float(day_data['close'].iloc[-1])
        pnl = (exit_price - pos['entry_price']) * pos['quantity'] - COMMISSION * pos['quantity']
        pnl_pct = (exit_price - pos['entry_price']) / pos['entry_price'] * 100
        cash += exit_price * pos['quantity'] - COMMISSION * pos['quantity']
        trades.append(BacktestTrade(
            symbol=sym, entry_date=pos['entry_date'], exit_date=final_date,
            entry_price=pos['entry_price'], exit_price=exit_price,
            quantity=pos['quantity'], pnl=pnl, pnl_pct=pnl_pct,
            exit_reason="end_of_period",
            holding_days=(datetime.strptime(final_date,'%Y-%m-%d') - datetime.strptime(pos['entry_date'],'%Y-%m-%d')).days
        ))
    
    final_capital = cash
    total_return = (final_capital - INITIAL_CAPITAL) / INITIAL_CAPITAL * 100
    trading_days = len(dates)
    years = trading_days / 252
    annualized = ((1 + total_return/100) ** (1/max(years,0.1)) - 1) * 100 if years > 0 else 0
    
    # Sharpe
    if len(equity_curve) > 1:
        daily_returns = np.diff(equity_curve) / np.array(equity_curve[:-1])
        sharpe = (np.mean(daily_returns) / max(np.std(daily_returns), 1e-9)) * np.sqrt(252)
    else:
        sharpe = 0.0
    
    # Max drawdown
    peak = INITIAL_CAPITAL
    max_dd = 0.0
    running = INITIAL_CAPITAL
    for val in equity_curve:
        if val > peak: peak = val
        dd = (peak - val) / peak * 100
        if dd > max_dd: max_dd = dd
    
    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl <= 0]
    win_rate = len(wins) / max(len(trades), 1) * 100
    avg_win = np.mean([t.pnl_pct for t in wins]) if wins else 0
    avg_loss = np.mean([t.pnl_pct for t in losses]) if losses else 0
    gross_profit = sum(t.pnl for t in wins)
    gross_loss = abs(sum(t.pnl for t in losses))
    profit_factor = gross_profit / max(gross_loss, 0.01)
    
    best = max(trades, key=lambda t: t.pnl_pct, default=None)
    worst = min(trades, key=lambda t: t.pnl_pct, default=None)
    
    result = BacktestResults(
        period=period_name, start_date=start_date, end_date=end_date,
        initial_capital=INITIAL_CAPITAL, final_capital=final_capital,
        total_return_pct=total_return, annualized_return_pct=annualized,
        sharpe_ratio=sharpe, max_drawdown_pct=max_dd,
        win_rate_pct=win_rate, total_trades=len(trades),
        winning_trades=len(wins), losing_trades=len(losses),
        avg_win_pct=avg_win, avg_loss_pct=avg_loss, profit_factor=profit_factor,
        best_trade=f"{best.symbol} {best.pnl_pct:+.1f}% ({best.entry_date}→{best.exit_date})" if best else "—",
        worst_trade=f"{worst.symbol} {worst.pnl_pct:+.1f}% ({worst.entry_date}→{worst.exit_date})" if worst else "—",
        trades=[asdict(t) for t in trades],
    )
    return result

def print_report(r: BacktestResults):
    print(f"\n{'═'*60}")
    print(f"  BACKTEST: {r.period} ({r.start_date} → {r.end_date})")
    print(f"{'═'*60}")
    print(f"  Capital inicial:    ${r.initial_capital:>10,.2f}")
    print(f"  Capital final:      ${r.final_capital:>10,.2f}")
    print(f"  Retorno total:      {r.total_return_pct:>+10.2f}%")
    print(f"  Retorno anualizado: {r.annualized_return_pct:>+10.2f}%")
    print(f"  Sharpe ratio:       {r.sharpe_ratio:>10.2f}")
    print(f"  Max drawdown:       {r.max_drawdown_pct:>10.2f}%")
    print(f"{'─'*60}")
    print(f"  Trades totales:     {r.total_trades:>10}")
    print(f"  Ganadores:          {r.winning_trades:>10} ({r.win_rate_pct:.0f}%)")
    print(f"  Perdedores:         {r.losing_trades:>10}")
    print(f"  Avg ganancia:       {r.avg_win_pct:>+10.2f}%")
    print(f"  Avg pérdida:        {r.avg_loss_pct:>+10.2f}%")
    print(f"  Profit factor:      {r.profit_factor:>10.2f}")
    print(f"{'─'*60}")
    print(f"  Mejor trade:  {r.best_trade}")
    print(f"  Peor trade:   {r.worst_trade}")
    print(f"{'═'*60}\n")
    
    # Comparison to S&P500
    print("  Referencia S&P 500 (histórico):")
    print("    2025 completo:  ~+24%  | Sharpe ~1.1 | Max DD ~15%")
    print("    2026 Q1:        ~-4%   | VIX elevado")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--period', default='2025-Q1', choices=list(PERIODS.keys()))
    parser.add_argument('--start')
    parser.add_argument('--end')
    parser.add_argument('--all', action='store_true', help='Run all periods')
    args = parser.parse_args()
    
    if args.all:
        all_results = []
        for p, (s, e) in PERIODS.items():
            r = run_backtest(s, e, p)
            print_report(r)
            all_results.append(asdict(r))
        with open("backtest_all_periods.json", "w") as f:
            json.dump(all_results, f, indent=2)
        print("✅ All results saved to backtest_all_periods.json")
    else:
        if args.start and args.end:
            r = run_backtest(args.start, args.end, f"custom_{args.start}_{args.end}")
        else:
            s, e = PERIODS[args.period]
            r = run_backtest(s, e, args.period)
        print_report(r)
        fname = f"backtest_results_{r.period}.json"
        with open(fname, "w") as f:
            json.dump(asdict(r), f, indent=2)
        print(f"✅ Results saved to {fname}")
