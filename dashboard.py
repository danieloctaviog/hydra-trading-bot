"""
Hydra Trading Bot — Real-time HTML Dashboard
Updates every scan cycle. Open dashboard.html in your browser.
Usage: runs automatically as part of the orchestrator.
"""
import os, json
from datetime import datetime, timezone

DASHBOARD_FILE = "dashboard.html"

def update_dashboard(portfolio, signals_log, vix, ws_status, cycle_num):
    """Generate and write the HTML dashboard. Called each cycle."""

    positions_rows = ""
    total_pnl = 0.0
    for pos in portfolio.positions:
        try:
            pnl_pct = (pos.current_price - pos.entry_price) / pos.entry_price * 100
            pnl_abs = (pos.current_price - pos.entry_price) * pos.quantity
            total_pnl += pnl_abs
        except Exception:
            pnl_pct = 0.0; pnl_abs = 0.0
        color = "#27AE60" if pnl_pct >= 0 else "#E74C3C"
        positions_rows += f"""
        <tr>
            <td><b>{pos.symbol}</b></td>
            <td>${pos.entry_price:.2f}</td>
            <td>${pos.current_price:.2f}</td>
            <td style="color:{color}"><b>{pnl_pct:+.1f}%</b></td>
            <td style="color:{color}">${pnl_abs:+.2f}</td>
            <td>${pos.trailing_stop:.2f if pos.trailing_stop else '—'}</td>
            <td>{int(pos.quantity)}</td>
        </tr>"""

    signals_rows = ""
    for s in signals_log[-15:][::-1]:
        action = s.get("action","—"); sym = s.get("symbol","—")
        conf = s.get("conf", 0); reason = s.get("reason","")
        status = s.get("status","—"); ts = s.get("time","")
        act_color = {"BUY":"#27AE60","STRONG_BUY":"#1A8A40","SELL":"#E74C3C",
                     "NO_ACTION":"#95A5A6","BLOCKED":"#E67E22"}.get(action,"#7F8C8D")
        signals_rows += f"""
        <tr>
            <td style="color:{act_color}"><b>{action}</b></td>
            <td><b>{sym}</b></td>
            <td>{conf:.0%}</td>
            <td>{status}</td>
            <td style="font-size:11px;color:#666">{reason[:60]}</td>
            <td style="font-size:11px">{ts}</td>
        </tr>"""

    cash = portfolio.cash
    total_val = portfolio.total_value
    pnl_color = "#27AE60" if total_pnl >= 0 else "#E74C3C"
    ws_color = "#27AE60" if ws_status == "connected" else "#E67E22"
    now = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")

    html = f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<meta http-equiv="refresh" content="30">
<title>Hydra Bot Dashboard</title>
<style>
  * {{box-sizing:border-box; margin:0; padding:0}}
  body {{font-family:Arial,sans-serif; background:#0D1117; color:#E6EDF3; padding:16px}}
  h1 {{color:#58A6FF; font-size:22px; margin-bottom:8px}}
  .grid {{display:grid; grid-template-columns:repeat(4,1fr); gap:12px; margin-bottom:16px}}
  .card {{background:#161B22; border:1px solid #30363D; border-radius:8px; padding:14px}}
  .card-label {{font-size:11px; color:#8B949E; text-transform:uppercase; letter-spacing:1px}}
  .card-value {{font-size:26px; font-weight:bold; margin-top:4px}}
  table {{width:100%; border-collapse:collapse; background:#161B22;
          border:1px solid #30363D; border-radius:8px; overflow:hidden; margin-bottom:16px}}
  th {{background:#21262D; color:#8B949E; font-size:11px; text-transform:uppercase;
       padding:8px 12px; text-align:left}}
  td {{padding:8px 12px; border-top:1px solid #21262D; font-size:13px}}
  tr:hover td {{background:#1C2128}}
  .badge {{display:inline-block; padding:2px 8px; border-radius:4px; font-size:11px; font-weight:bold}}
  .footer {{color:#484F58; font-size:11px; margin-top:8px}}
</style>
</head><body>
<h1>🐉 Hydra Trading Bot — Live Dashboard</h1>
<div style="color:#8B949E;font-size:12px;margin-bottom:12px">
  Cycle #{cycle_num} · Updated {now} · Auto-refresh 30s
</div>

<div class="grid">
  <div class="card">
    <div class="card-label">Portfolio Total</div>
    <div class="card-value" style="color:#58A6FF">${total_val:,.2f}</div>
  </div>
  <div class="card">
    <div class="card-label">Cash Available</div>
    <div class="card-value" style="color:#3FB950">${cash:,.2f}</div>
  </div>
  <div class="card">
    <div class="card-label">Unrealized P&L</div>
    <div class="card-value" style="color:{pnl_color}">${total_pnl:+.2f}</div>
  </div>
  <div class="card">
    <div class="card-label">VIX · WebSocket</div>
    <div class="card-value" style="font-size:18px">
      {vix:.1f}
      <span class="badge" style="background:{'#1A4D2E' if ws_status=='connected' else '#4D2000'};
            color:{ws_color};font-size:12px;margin-left:8px">{ws_status}</span>
    </div>
  </div>
</div>

<h2 style="color:#8B949E;font-size:13px;margin-bottom:8px;text-transform:uppercase">
  Open Positions ({len(portfolio.positions)})
</h2>
<table>
  <tr><th>Symbol</th><th>Entry</th><th>Current</th><th>P&L %</th>
      <th>P&L $</th><th>Stop</th><th>Qty</th></tr>
  {positions_rows if positions_rows else '<tr><td colspan="7" style="color:#8B949E;text-align:center">No open positions</td></tr>'}
</table>

<h2 style="color:#8B949E;font-size:13px;margin-bottom:8px;text-transform:uppercase">
  Recent Signals (last 15)
</h2>
<table>
  <tr><th>Action</th><th>Symbol</th><th>Conf</th><th>Status</th>
      <th>Reason</th><th>Time</th></tr>
  {signals_rows if signals_rows else '<tr><td colspan="6" style="color:#8B949E;text-align:center">No signals yet</td></tr>'}
</table>

<div class="footer">Hydra v47 · Auto-refresh every 30s · {now}</div>
</body></html>"""

    try:
        with open(DASHBOARD_FILE, "w", encoding="utf-8") as f:
            f.write(html)
    except Exception:
        pass
