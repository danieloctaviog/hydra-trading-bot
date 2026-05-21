"""
Hydra Backtest Scheduler — Ejecución automática los domingos
============================================================
Ejecuta el backtest_full.py, guarda resultados y alerta si
el Sharpe degrada >15% vs la semana anterior.

Configura el cron:
  # En Linux/VPS (ejecutar como el usuario del bot):
  0 8 * * 0 cd /path/to/trading_bot && venv/bin/python backtest_scheduler.py >> logs/backtest_weekly.log 2>&1

  # En Windows (Task Scheduler):
  Programa: python
  Argumentos: backtest_scheduler.py
  Carpeta: C:\Bot de inversion\trading_bot
  Trigger: Semanal, Domingo, 08:00

Salida: backtest_weekly_YYYY-MM-DD.json + alerta Telegram si Sharpe degrada
"""
import os, sys, json, subprocess
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

RESULTS_DIR = "backtest_results"
SHARPE_ALERT_THRESHOLD = 0.15   # Alerta si Sharpe cae >15%
RETURN_ALERT_THRESHOLD = -0.05  # Alerta si retorno 30d < -5%

def load_last_weekly_result():
    """Load the most recent weekly backtest result for comparison."""
    if not os.path.exists(RESULTS_DIR):
        return None
    files = sorted([f for f in os.listdir(RESULTS_DIR) if f.startswith("backtest_weekly_")])
    if len(files) < 2:
        return None
    try:
        with open(os.path.join(RESULTS_DIR, files[-2])) as f:
            return json.load(f)
    except:
        return None

def send_telegram_alert(message: str):
    """Send alert via Telegram."""
    token = "8532370989:AAFOnSL0eSymKmsVgD9I4GxWMpyV1r2zDgU"
    chat_id = "8474512383"
    try:
        import urllib.request, urllib.parse
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        data = urllib.parse.urlencode({"chat_id": chat_id, "text": message, "parse_mode": "HTML"}).encode()
        urllib.request.urlopen(url, data, timeout=10)
        print(f"✅ Telegram alert sent")
    except Exception as e:
        print(f"⚠️  Telegram failed: {e}")

def run_weekly_backtest():
    """Run backtest for the last 30 trading days."""
    today = datetime.now()
    # Last 30 calendar days → ~21 trading days
    start = (today - timedelta(days=30)).strftime("%Y-%m-%d")
    end   = today.strftime("%Y-%m-%d")

    print(f"\n{'='*60}")
    print(f"  🗓️  Hydra Weekly Backtest — {today.strftime('%Y-%m-%d %H:%M')}")
    print(f"  Period: {start} → {end}")
    print(f"{'='*60}\n")

    # Run backtest_full.py
    try:
        result = subprocess.run(
            [sys.executable, "backtest_full.py", "--start", start, "--end", end],
            capture_output=True, text=True, timeout=300
        )
        print(result.stdout)
        if result.returncode != 0:
            print(f"❌ Backtest error: {result.stderr}")
            return None
    except subprocess.TimeoutExpired:
        print("❌ Backtest timed out (>5 min)")
        return None
    except FileNotFoundError:
        print("❌ backtest_full.py not found")
        return None

    # Load results
    fname = f"backtest_full_custom.json"
    if not os.path.exists(fname):
        print("❌ Result file not found")
        return None

    with open(fname) as f:
        current = json.load(f)

    # Save weekly result
    os.makedirs(RESULTS_DIR, exist_ok=True)
    weekly_fname = os.path.join(RESULTS_DIR, f"backtest_weekly_{today.strftime('%Y-%m-%d')}.json")
    with open(weekly_fname, 'w') as f:
        json.dump(current, f, indent=2, default=str)
    print(f"✅ Weekly result saved: {weekly_fname}")

    return current

def analyze_and_alert(current: dict):
    """Compare with previous week and alert if degradation detected."""
    if not current:
        return

    sharpe  = current.get('sharpe_ratio', 0)
    ret     = current.get('total_return_pct', 0)
    dd      = current.get('max_drawdown_pct', 0)
    wr      = current.get('win_rate_pct', 0)
    trades  = current.get('total_trades', 0)
    period  = f"{current.get('start_date','')} → {current.get('end_date','')}"

    # Summary header
    emoji = "✅" if ret > 0 else "⚠️" if ret > -3 else "❌"
    summary = (
        f"{emoji} <b>Hydra Weekly Backtest</b>\n"
        f"📅 {period}\n\n"
        f"💰 Retorno:    {ret:+.2f}%\n"
        f"📊 Sharpe:     {sharpe:.2f}\n"
        f"📉 Max DD:     {dd:.1f}%\n"
        f"🎯 Win rate:   {wr:.0f}% ({trades} trades)\n"
    )

    # Check degradation vs previous week
    prev = load_last_weekly_result()
    alerts = []
    if prev:
        prev_sharpe = prev.get('sharpe_ratio', 0)
        sharpe_chg = (sharpe - prev_sharpe) / max(abs(prev_sharpe), 0.1)
        if sharpe_chg < -SHARPE_ALERT_THRESHOLD:
            alerts.append(f"⚠️ Sharpe degradó {sharpe_chg:.0%} (prev: {prev_sharpe:.2f} → now: {sharpe:.2f})")

    if ret < RETURN_ALERT_THRESHOLD * 100:
        alerts.append(f"❌ Retorno 30d: {ret:+.1f}% — por debajo del umbral {RETURN_ALERT_THRESHOLD*100:.0f}%")

    if dd > 15:
        alerts.append(f"🚨 Max Drawdown elevado: {dd:.1f}%")

    if alerts:
        alert_text = summary + "\n<b>🚨 ALERTAS:</b>\n" + "\n".join(alerts)
        alert_text += "\n\n💡 Revisa parámetros o considera pausar el bot."
    else:
        alert_text = summary + "\n✅ Sistema operando dentro de parámetros normales."

    print("\n" + "="*60)
    print("TELEGRAM ALERT:")
    print(alert_text.replace("<b>","").replace("</b>",""))
    print("="*60)

    send_telegram_alert(alert_text)

if __name__ == "__main__":
    current = run_weekly_backtest()
    analyze_and_alert(current)
    print("\n✅ Weekly backtest complete")
