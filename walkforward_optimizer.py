"""
Hydra Walk-Forward Optimizer
=============================
Optimiza los parámetros del bot sobre datos históricos evitando overfitting.

MÉTODO: Walk-Forward Optimization
  1. Dividir datos en ventanas temporales
  2. Optimizar parámetros en ventana de ENTRENAMIENTO (in-sample)
  3. Validar en ventana siguiente OUT-OF-SAMPLE (nunca vista)
  4. Repetir avanzando la ventana
  5. Resultado: parámetros robustos, no sobreajustados

PARÁMETROS OPTIMIZABLES:
  - vix_bear_threshold: 24-32 (cuándo activar modo defensivo)
  - min_confidence: 0.38-0.55 (umbral mínimo de confianza)
  - tech_weight: 0.25-0.45 (peso del análisis técnico)
  - whale_weight: 0.10-0.30 (peso del detector de ballenas)
  - sentiment_weight: 0.20-0.40 (peso del sentiment)
  - stop_multiplier: 0.8-1.3 (multiplicador de stops base)
  - max_positions: 4-7 (máximo de posiciones simultáneas)
  - position_size_pct: 0.10-0.20 (tamaño por posición)

Uso:
  python walkforward_optimizer.py                    # Optimización completa
  python walkforward_optimizer.py --quick            # Solo 2025 (rápido)
  python walkforward_optimizer.py --trials 50       # 50 iteraciones bayesianas

REQUIERE: pip install optuna
"""
import sys, os, json, argparse
from datetime import datetime, timedelta
from typing import Dict, Tuple, List
import pandas as pd
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Walk-forward windows: (train_start, train_end, val_start, val_end)
WALKFORWARD_WINDOWS = [
    ("2024-01-01", "2024-06-30", "2024-07-01", "2024-09-30"),
    ("2024-01-01", "2024-09-30", "2024-10-01", "2024-12-31"),
    ("2024-07-01", "2025-03-31", "2025-04-01", "2025-06-30"),
    ("2024-10-01", "2025-06-30", "2025-07-01", "2025-09-30"),
    ("2025-01-01", "2025-09-30", "2025-10-01", "2025-12-31"),
    ("2025-04-01", "2025-12-31", "2026-01-01", "2026-03-31"),
]

QUICK_WINDOWS = [
    ("2025-01-01", "2025-06-30", "2025-07-01", "2025-09-30"),
    ("2025-04-01", "2025-09-30", "2025-10-01", "2025-12-31"),
    ("2025-07-01", "2025-12-31", "2026-01-01", "2026-03-31"),
]

def run_backtest_with_params(start: str, end: str, params: Dict) -> Dict:
    """
    Run backtest_full.py with custom parameters.
    Returns metrics dict.
    """
    try:
        from backtest_full import run_full_backtest
        import dataclasses
        
        # Temporarily patch parameters
        import backtest_full as bf
        
        orig_min_conf = bf.MIN_CONFIDENCE
        orig_max_pos  = bf.MAX_POSITIONS
        orig_pos_size = bf.POSITION_SIZE_PCT
        
        bf.MIN_CONFIDENCE   = params.get('min_confidence', 0.40)
        bf.MAX_POSITIONS    = params.get('max_positions', 6)
        bf.POSITION_SIZE_PCT = params.get('position_size_pct', 0.15)
        
        # Patch compute_composite weights
        _orig_composite = bf.compute_composite
        
        def patched_composite(tech, whale, sentiment, regime, vix):
            tw = params.get('tech_weight', 0.35)
            ww = params.get('whale_weight', 0.20)
            sw = params.get('sentiment_weight', 0.30)
            # Normalize
            total = tw + ww + sw
            tw, ww, sw = tw/total, ww/total, sw/total
            
            regime_boost = {
                "risk_on": +0.10, "normal": 0.0,
                "elevated": -0.15, "risk_off": -0.30,
            }.get(regime, 0.0)
            
            # VIX bear threshold
            vix_thresh = params.get('vix_bear_threshold', 28)
            if vix >= vix_thresh:
                regime_boost = min(regime_boost, -0.20)
            
            composite = max(-1.0, min(1.0, tech*tw + whale*ww + sentiment*sw + regime_boost))
            signals = [tech, whale, sentiment]
            positive = sum(1 for s in signals if s > 0.05)
            dominant = max(positive, 3-positive)
            confidence = min(0.95, abs(composite)*0.7 + (dominant/3)*0.4)
            if vix > 30: confidence *= 0.7
            elif vix > 25: confidence *= 0.85
            return composite, confidence
        
        bf.compute_composite = patched_composite
        
        # Patch vol stops multiplier
        _orig_vol_stop = bf.get_vol_stop
        stop_mult = params.get('stop_multiplier', 1.0)
        
        def patched_vol_stop(symbol, vix):
            base = _orig_vol_stop(symbol, vix)
            return min(0.25, base * stop_mult)
        
        bf.get_vol_stop = patched_vol_stop
        
        # Run
        result = run_full_backtest(start, end, f"opt_{start}_{end}")
        
        # Restore
        bf.MIN_CONFIDENCE    = orig_min_conf
        bf.MAX_POSITIONS     = orig_max_pos
        bf.POSITION_SIZE_PCT = orig_pos_size
        bf.compute_composite = _orig_composite
        bf.get_vol_stop      = _orig_vol_stop
        
        if result is None:
            return {"sharpe": -10, "return": -100, "drawdown": 100}
        
        return {
            "sharpe":   result.sharpe_ratio,
            "sortino":  result.sortino_ratio,
            "return":   result.total_return_pct,
            "drawdown": result.max_drawdown_pct,
            "win_rate": result.win_rate_pct,
            "calmar":   result.calmar_ratio,
            "trades":   result.total_trades,
        }
    except Exception as e:
        print(f"  Backtest error: {e}")
        return {"sharpe": -10, "return": -100, "drawdown": 100, "calmar": -10}


def objective(trial, train_windows: List[Tuple]) -> float:
    """Optuna objective: maximize Calmar ratio on training windows."""
    params = {
        'vix_bear_threshold': trial.suggest_int('vix_bear_threshold', 24, 35),
        'min_confidence':     trial.suggest_float('min_confidence', 0.36, 0.55),
        'tech_weight':        trial.suggest_float('tech_weight', 0.20, 0.50),
        'whale_weight':       trial.suggest_float('whale_weight', 0.10, 0.35),
        'sentiment_weight':   trial.suggest_float('sentiment_weight', 0.15, 0.45),
        'stop_multiplier':    trial.suggest_float('stop_multiplier', 0.7, 1.5),
        'max_positions':      trial.suggest_int('max_positions', 4, 8),
        'position_size_pct':  trial.suggest_float('position_size_pct', 0.10, 0.22),
    }
    
    # Run on all training windows and average
    calmar_scores = []
    for train_s, train_e, _, _ in train_windows:
        metrics = run_backtest_with_params(train_s, train_e, params)
        calmar = metrics.get('calmar', -10)
        # Penalize negative returns heavily
        if metrics.get('return', -100) < -10:
            calmar = min(calmar, -5)
        calmar_scores.append(calmar)
    
    return float(np.mean(calmar_scores))


def validate_params(params: Dict, val_windows: List[Tuple]) -> Dict:
    """Validate optimized params on out-of-sample windows."""
    results = []
    for _, _, val_s, val_e in val_windows:
        m = run_backtest_with_params(val_s, val_e, params)
        results.append(m)
        print(f"    Validation {val_s}→{val_e}: ret={m.get('return',0):+.1f}% sharpe={m.get('sharpe',0):.2f}")
    
    return {
        "avg_return":   np.mean([r.get('return', 0) for r in results]),
        "avg_sharpe":   np.mean([r.get('sharpe', 0) for r in results]),
        "avg_drawdown": np.mean([r.get('drawdown', 0) for r in results]),
        "avg_calmar":   np.mean([r.get('calmar', 0) for r in results]),
        "min_return":   min(r.get('return', 0) for r in results),
        "n_windows":    len(results),
    }


def run_walkforward_optimization(windows: List[Tuple], n_trials: int = 30):
    """
    Full walk-forward optimization:
    1. Optimize on each training window
    2. Validate on corresponding test window
    3. Report best stable params
    """
    try:
        import optuna
        optuna.logging.set_verbosity(optuna.logging.WARNING)
    except ImportError:
        print("❌ optuna not installed. Run: pip install optuna")
        print("   Using grid search fallback instead...")
        return run_grid_search(windows)
    
    print(f"\n{'='*65}")
    print(f"  🔬 Walk-Forward Optimization")
    print(f"  Windows: {len(windows)} | Trials per window: {n_trials}")
    print(f"{'='*65}\n")
    
    all_val_results = []
    window_params = []
    
    for i, (tr_s, tr_e, val_s, val_e) in enumerate(windows):
        print(f"\n[Window {i+1}/{len(windows)}]")
        print(f"  Train:    {tr_s} → {tr_e}")
        print(f"  Validate: {val_s} → {val_e}")
        
        # Only use windows up to this point for training
        train_windows_so_far = [(tr_s, tr_e, val_s, val_e)]
        
        study = optuna.create_study(direction="maximize",
                                    sampler=optuna.samplers.TPESampler(seed=42))
        study.optimize(
            lambda trial: objective(trial, train_windows_so_far),
            n_trials=n_trials,
            show_progress_bar=False,
            n_jobs=1
        )
        
        best_params = study.best_params
        best_train_calmar = study.best_value
        print(f"  Best train Calmar: {best_train_calmar:.2f}")
        print(f"  Best params: vix_thresh={best_params.get('vix_bear_threshold')}, "
              f"min_conf={best_params.get('min_confidence'):.2f}, "
              f"stop_mult={best_params.get('stop_multiplier'):.2f}")
        
        # Validate on out-of-sample
        print(f"  Validating out-of-sample...")
        val_result = validate_params(best_params, [(tr_s, tr_e, val_s, val_e)])
        val_result['window'] = f"{tr_s}→{val_e}"
        val_result['best_params'] = best_params
        val_result['train_calmar'] = best_train_calmar
        
        all_val_results.append(val_result)
        window_params.append(best_params)
    
    # Find most stable params across all windows
    print(f"\n{'='*65}")
    print("  WALK-FORWARD VALIDATION SUMMARY")
    print(f"{'='*65}")
    print(f"  {'Window':<22} {'Ret':>7} {'Sharpe':>7} {'Calmar':>7}")
    print("  " + "─"*50)
    for r in all_val_results:
        print(f"  {r['window']:<22} {r['avg_return']:>+6.1f}% "
              f"{r['avg_sharpe']:>7.2f} {r['avg_calmar']:>7.2f}")
    
    avg_ret    = np.mean([r['avg_return'] for r in all_val_results])
    avg_sharpe = np.mean([r['avg_sharpe'] for r in all_val_results])
    avg_calmar = np.mean([r['avg_calmar'] for r in all_val_results])
    
    print(f"\n  Average out-of-sample: ret={avg_ret:+.1f}% sharpe={avg_sharpe:.2f} calmar={avg_calmar:.2f}")
    
    # Best stable params = those that appear most consistently
    # Simple approach: median of each param across windows
    stable_params = {}
    for key in window_params[0].keys():
        vals = [p[key] for p in window_params]
        stable_params[key] = np.median(vals)
    
    print(f"\n  RECOMMENDED STABLE PARAMETERS (median across windows):")
    print(f"  {'─'*50}")
    current = {
        'vix_bear_threshold': 35, 'min_confidence': 0.40,
        'tech_weight': 0.35, 'whale_weight': 0.20,
        'sentiment_weight': 0.30, 'stop_multiplier': 1.0,
        'max_positions': 6, 'position_size_pct': 0.15
    }
    for k, v in stable_params.items():
        curr_v = current.get(k, '?')
        changed = " ← CAMBIO" if abs(float(v) - float(curr_v)) > 0.02 else ""
        if isinstance(v, float):
            print(f"  {k:<25} {float(curr_v):.2f} → {v:.2f}{changed}")
        else:
            print(f"  {k:<25} {curr_v} → {int(v)}{changed}")
    
    # Save results
    output = {
        "run_date": datetime.now().isoformat(),
        "n_windows": len(windows),
        "n_trials": n_trials,
        "avg_out_of_sample_return": avg_ret,
        "avg_out_of_sample_sharpe": avg_sharpe,
        "avg_out_of_sample_calmar": avg_calmar,
        "stable_params": {k: float(v) for k, v in stable_params.items()},
        "window_results": all_val_results,
    }
    
    fname = f"walkforward_results_{datetime.now().strftime('%Y%m%d')}.json"
    with open(fname, 'w') as f:
        json.dump(output, f, indent=2, default=str)
    print(f"\n✅ Results saved to {fname}")
    
    return stable_params


def run_grid_search(windows: List[Tuple]) -> Dict:
    """Fallback grid search without optuna."""
    print("\n🔬 Grid Search (optuna fallback)")
    
    param_grid = [
        {'vix_bear_threshold': 25, 'min_confidence': 0.40, 'stop_multiplier': 1.0,
         'tech_weight': 0.35, 'whale_weight': 0.20, 'sentiment_weight': 0.30,
         'max_positions': 6, 'position_size_pct': 0.15},
        {'vix_bear_threshold': 28, 'min_confidence': 0.42, 'stop_multiplier': 1.1,
         'tech_weight': 0.40, 'whale_weight': 0.15, 'sentiment_weight': 0.35,
         'max_positions': 5, 'position_size_pct': 0.15},
        {'vix_bear_threshold': 30, 'min_confidence': 0.45, 'stop_multiplier': 1.0,
         'tech_weight': 0.30, 'whale_weight': 0.25, 'sentiment_weight': 0.35,
         'max_positions': 6, 'position_size_pct': 0.13},
        {'vix_bear_threshold': 25, 'min_confidence': 0.38, 'stop_multiplier': 0.9,
         'tech_weight': 0.35, 'whale_weight': 0.20, 'sentiment_weight': 0.30,
         'max_positions': 7, 'position_size_pct': 0.12},
    ]
    
    best_params = None
    best_calmar = -999
    
    for i, params in enumerate(param_grid):
        print(f"\nTrying configuration {i+1}/{len(param_grid)}: vix={params['vix_bear_threshold']}, conf={params['min_confidence']:.2f}")
        scores = []
        for tr_s, tr_e, _, _ in windows[:3]:  # First 3 training windows
            m = run_backtest_with_params(tr_s, tr_e, params)
            scores.append(m.get('calmar', -10))
        
        avg = np.mean(scores)
        print(f"  Avg Calmar: {avg:.2f}")
        if avg > best_calmar:
            best_calmar = avg
            best_params = params.copy()
    
    print(f"\n✅ Best config (Calmar={best_calmar:.2f}): {best_params}")
    return best_params


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--quick', action='store_true', help='Use only 2025 windows (faster)')
    parser.add_argument('--trials', type=int, default=30, help='Optuna trials per window')
    parser.add_argument('--grid', action='store_true', help='Force grid search (no optuna)')
    args = parser.parse_args()
    
    windows = QUICK_WINDOWS if args.quick else WALKFORWARD_WINDOWS
    
    print("⚠️  Walk-forward optimization may take 30-90 minutes.")
    print("   Each window downloads data and runs multiple backtests.\n")
    
    if args.grid:
        run_grid_search(windows)
    else:
        run_walkforward_optimization(windows, n_trials=args.trials)
