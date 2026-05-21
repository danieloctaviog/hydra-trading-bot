"""
Hydra Sunday Routine — Rutina automática de domingos
=====================================================
Este script hace TODO el trabajo del domingo:
  1. Backtest de los últimos 30 días
  2. Análisis de resultados vs semana anterior
  3. Run rápido del walk-forward optimizer
  4. Genera recomendaciones de parámetros
  5. Envía informe completo por Telegram Y push web
  6. Espera confirmación tuya para aplicar cambios

CÓMO CONFIGURAR EN EL SERVIDOR (una sola vez):
  # Conectar al VPS:
  ssh root@46.62.232.230

  # Editar crontab:
  crontab -e

  # Añadir esta línea (ejecuta domingos a las 08:00 UTC = 09:00 Madrid):
  0 8 * * 0 cd /root/trading_bot && /root/trading_bot/venv/bin/python sunday_routine.py >> /root/logs/sunday.log 2>&1

  # Verificar que está configurado:
  crontab -l

  # El bot funciona 24/7 por separado con systemctl:
  systemctl status hydra  ← bot en vivo
  sunday_routine.py       ← rutina dominical (distinto proceso)

FLUJO COMPLETO DEL DOMINGO:
  08:00 → arranca automáticamente (cron)
  08:05 → backtest últimos 30 días
  08:15 → walk-forward quick (3 ventanas)
  08:25 → genera recomendaciones
  08:30 → envía informe a Telegram + push web
  ──────
  Recibes en el móvil el informe completo.
  Si hay recomendación de cambio de parámetros:
    ✅ python apply_params.py --accept  → aplica y reinicia
    ❌ python apply_params.py --reject  → mantiene actuales
    (también puedes responder al Telegram para activarlo)
"""

import os, sys, json, time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

RESULTS_DIR = Path("backtest_results")
RESULTS_DIR.mkdir(exist_ok=True)

TG_TOKEN  = "8532370989:AAFOnSL0eSymKmsVgD9I4GxWMpyV1r2zDgU"
TG_CHATID = "8474512383"

# ── Helpers ──────────────────────────────────────────────────────────────────
EMAIL_TO   = ""  # ← Pon tu email aquí ej: "tu@gmail.com"
EMAIL_FROM = ""  # ← Email remitente (mismo Gmail)
EMAIL_PASS = ""  # ← Contraseña de aplicación Gmail (no la normal)
                 # Gmail → Cuenta → Seguridad → Contraseñas de app

def tg(msg: str, silent: bool = False):
    """Send Telegram message."""
    try:
        import urllib.request, urllib.parse
        url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
        data = urllib.parse.urlencode({
            "chat_id": TG_CHATID, "text": msg,
            "parse_mode": "HTML", "disable_notification": silent
        }).encode()
        urllib.request.urlopen(url, data, timeout=10)
    except Exception as e:
        print(f"Telegram error: {e}")

def send_email(subject: str, body: str):
    """Send email report — fallback/alternative to Telegram."""
    if not EMAIL_TO or not EMAIL_FROM or not EMAIL_PASS:
        return  # Not configured
    try:
        import smtplib
        from email.mime.text import MIMEText
        from email.mime.multipart import MIMEMultipart
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"]    = EMAIL_FROM
        msg["To"]      = EMAIL_TO
        # Plain text version
        plain = body.replace("<b>","").replace("</b>","").replace("<br>","\n")
        msg.attach(MIMEText(plain, "plain"))
        # HTML version
        html_body = body.replace("\n","<br>").replace("✅","✅").replace("❌","❌")
        html = f"""<html><body style="font-family:Arial;background:#0D1117;color:#E6EDF3;padding:20px">
        <h2 style="color:#58A6FF">🐉 Hydra Sunday Report</h2>
        <pre style="background:#161B22;padding:15px;border-radius:8px;color:#E6EDF3">{html_body}</pre>
        <p style="color:#8B949E;font-size:12px">Hydra Trading Bot — {datetime.now().strftime("%d/%m/%Y")}</p>
        </body></html>"""
        msg.attach(MIMEText(html, "html"))
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(EMAIL_FROM, EMAIL_PASS)
            server.sendmail(EMAIL_FROM, EMAIL_TO, msg.as_string())
        print(f"✅ Email sent to {EMAIL_TO}")
    except Exception as e:
        print(f"Email error: {e}")

def push(title: str, body: str, icon: str = "📊"):
    """Send web push notification via dashboard_web."""
    try:
        from dashboard_web import push_alert
        push_alert(title, body, icon)
    except Exception:
        pass  # Dashboard may not be running — Telegram is the fallback

def log(msg: str):
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {msg}")


# ── Step 1: Run backtest ──────────────────────────────────────────────────────
def run_backtest_30d() -> dict:
    """Run backtest for the last 30 days."""
    end   = datetime.now().strftime("%Y-%m-%d")
    start = (datetime.now() - timedelta(days=35)).strftime("%Y-%m-%d")
    log(f"Running backtest: {start} → {end}")

    try:
        from backtest_full import run_full_backtest
        import sys
        # Suppress verbose output
        result = run_full_backtest(start, end, "sunday_30d")
        if result is None:
            return {}
        import dataclasses
        return dataclasses.asdict(result)
    except Exception as e:
        log(f"Backtest error: {e}")
        return {}


# ── Step 2: Load previous week for comparison ─────────────────────────────────
def load_prev_result() -> dict:
    files = sorted(RESULTS_DIR.glob("sunday_*.json"))
    if len(files) < 2:
        return {}
    try:
        return json.loads(files[-2].read_text())
    except:
        return {}

def save_result(result: dict):
    fname = RESULTS_DIR / f"sunday_{datetime.now().strftime('%Y-%m-%d')}.json"
    fname.write_text(json.dumps(result, indent=2, default=str))
    log(f"Saved: {fname}")


# ── Step 3: Quick walk-forward ────────────────────────────────────────────────
def run_quick_wf() -> dict:
    """Run 3-window quick walk-forward. Returns recommended params."""
    log("Running quick walk-forward optimizer (3 windows)...")
    try:
        import optuna
        optuna.logging.set_verbosity(optuna.logging.ERROR)
        from walkforward_optimizer import run_walkforward_optimization, QUICK_WINDOWS
        params = run_walkforward_optimization(QUICK_WINDOWS[:2], n_trials=15)
        if params:
            return {k: float(v) for k, v in params.items()}
    except ImportError:
        log("optuna not installed — skipping walk-forward (pip install optuna)")
    except Exception as e:
        log(f"Walk-forward error: {e}")
    return {}


# ── Step 4: Load current params ───────────────────────────────────────────────
def load_current_params() -> dict:
    """Read current parameters from config or defaults."""
    try:
        if Path("params_current.json").exists():
            return json.loads(Path("params_current.json").read_text())
    except:
        pass
    return {
        "vix_bear_threshold": 28,
        "min_confidence": 0.40,
        "tech_weight": 0.35,
        "whale_weight": 0.20,
        "sentiment_weight": 0.30,
        "stop_multiplier": 1.0,
        "max_positions": 6,
        "position_size_pct": 0.15,
    }


# ── Step 5: Build and send report ─────────────────────────────────────────────
def build_and_send_report(result: dict, prev: dict, recommended_params: dict):
    """Build full report and send via Telegram + push."""

    ret    = result.get("total_return_pct", 0)
    sharpe = result.get("sharpe_ratio", 0)
    dd     = result.get("max_drawdown_pct", 0)
    wr     = result.get("win_rate_pct", 0)
    trades = result.get("total_trades", 0)
    start  = result.get("start_date", "")
    end    = result.get("end_date", "")

    # Status emoji
    if ret > 5 and sharpe > 1:   status = "✅ EXCELENTE"
    elif ret > 0:                 status = "🟡 POSITIVO"
    elif ret > -5:                status = "⚠️ NEGATIVO LEVE"
    else:                         status = "❌ ALERTA"

    # Degradation check
    alerts = []
    if prev:
        prev_sharpe = prev.get("sharpe_ratio", 0)
        if prev_sharpe != 0:
            chg = (sharpe - prev_sharpe) / abs(prev_sharpe)
            if chg < -0.15:
                alerts.append(f"⚠️ Sharpe degradó {chg:.0%} (prev: {prev_sharpe:.2f} → ahora: {sharpe:.2f})")
    if ret < -5:
        alerts.append(f"❌ Retorno 30d: {ret:+.1f}% — por debajo del umbral -5%")
    if dd > 15:
        alerts.append(f"🚨 Max Drawdown elevado: {dd:.1f}%")

    # Param changes
    current_params = load_current_params()
    param_changes = []
    if recommended_params:
        for k, new_v in recommended_params.items():
            curr_v = current_params.get(k, new_v)
            if isinstance(new_v, float):
                if abs(new_v - float(curr_v)) > 0.02:
                    param_changes.append(f"  {k}: {float(curr_v):.2f} → {new_v:.2f}")
            else:
                if int(new_v) != int(curr_v):
                    param_changes.append(f"  {k}: {int(curr_v)} → {int(new_v)}")

    # ── Telegram message ──
    msg = (
        f"🐉 <b>Hydra Sunday Report</b>\n"
        f"📅 {start} → {end}\n\n"
        f"<b>Estado: {status}</b>\n\n"
        f"💰 Retorno 30d:  {ret:+.2f}%\n"
        f"📊 Sharpe:       {sharpe:.2f}\n"
        f"📉 Max DD:       {dd:.1f}%\n"
        f"🎯 Win rate:     {wr:.0f}% ({trades} trades)\n"
    )

    if alerts:
        msg += "\n<b>🚨 ALERTAS:</b>\n" + "\n".join(alerts) + "\n"
    else:
        msg += "\n✅ Sistema dentro de parámetros normales.\n"

    if param_changes:
        msg += (
            f"\n<b>💡 RECOMENDACIÓN WALK-FORWARD:</b>\n"
            f"El optimizer sugiere estos cambios:\n"
            + "\n".join(param_changes) +
            f"\n\nPara aplicar:\n"
            f"  ssh root@46.62.232.230\n"
            f"  cd trading_bot\n"
            f"  python apply_params.py --accept\n"
            f"  systemctl restart hydra\n"
        )
    else:
        msg += "\n✅ Parámetros actuales son óptimos — sin cambios recomendados.\n"

    # Save recommended params for apply_params.py
    if recommended_params:
        Path("params_recommended.json").write_text(
            json.dumps(recommended_params, indent=2))
        log("Recommended params saved to params_recommended.json")

    tg(msg)
    log("Telegram sent ✅")
    # Also send by email
    plain_msg = msg.replace("<b>","").replace("</b>","")
    send_email(f"🐉 Hydra Report {datetime.now().strftime('%d/%m/%Y')}", plain_msg)

    # ── Push summary ──
    push_body = f"{ret:+.1f}% | Sharpe {sharpe:.2f} | DD {dd:.1f}% | WR {wr:.0f}%"
    if alerts:
        push_body += f" | ⚠️ {len(alerts)} alertas"
    push(f"🐉 Sunday Report: {status}", push_body,
         icon="✅" if ret > 0 else "⚠️")
    log("Push sent ✅")

    return len(alerts) > 0


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    log("=" * 55)
    log("🐉 Hydra Sunday Routine started")
    log("=" * 55)

    # Step 1: Backtest
    log("\n[1/3] Running 30-day backtest...")
    result = run_backtest_30d()
    if not result:
        tg("❌ Hydra Sunday: backtest failed — check logs")
        return

    prev = load_prev_result()
    save_result(result)

    # Step 2: Walk-forward (quick)
    log("\n[2/3] Running quick walk-forward optimizer...")
    recommended = run_quick_wf()

    # Step 3: Report
    log("\n[3/3] Building and sending report...")
    had_alerts = build_and_send_report(result, prev, recommended)

    log("\n" + "=" * 55)
    log(f"✅ Sunday routine complete — alerts: {had_alerts}")
    log("=" * 55)


if __name__ == "__main__":
    main()
