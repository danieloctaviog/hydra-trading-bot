"""
Hydra Dashboard Web Server — Flask
Serves the dashboard at http://SERVER_IP:5000
Replaces Telegram for mobile monitoring.
"""
import os, json, threading
from datetime import datetime, timezone

try:
    from flask import Flask, render_template_string, jsonify
    FLASK_AVAILABLE = True
except ImportError:
    FLASK_AVAILABLE = False

DASHBOARD_DATA_FILE = "dashboard_data.json"

TEMPLATE = """<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="30">
<title>🐉 Hydra Bot</title>
<style>
* {box-sizing:border-box;margin:0;padding:0}
body {font-family:-apple-system,Arial,sans-serif;background:#0D1117;color:#E6EDF3;padding:12px;max-width:800px;margin:0 auto}
h1 {color:#58A6FF;font-size:18px;margin-bottom:8px}
.grid {display:grid;grid-template-columns:repeat(2,1fr);gap:8px;margin-bottom:12px}
@media(min-width:500px){.grid{grid-template-columns:repeat(4,1fr)}}
.card {background:#161B22;border:1px solid #30363D;border-radius:8px;padding:12px}
.label {font-size:10px;color:#8B949E;text-transform:uppercase;letter-spacing:1px}
.value {font-size:22px;font-weight:bold;margin-top:2px}
table {width:100%;border-collapse:collapse;background:#161B22;border:1px solid #30363D;border-radius:8px;overflow:hidden;margin-bottom:12px}
th {background:#21262D;color:#8B949E;font-size:10px;text-transform:uppercase;padding:7px 10px;text-align:left}
td {padding:7px 10px;border-top:1px solid #21262D;font-size:13px}
.green{color:#3FB950}.red{color:#F85149}.yellow{color:#D29922}
.footer{color:#484F58;font-size:10px;text-align:center;margin-top:8px}
</style>
</head>
<body>
<h1>🐉 Hydra Trading Bot</h1>
<div style="color:#8B949E;font-size:11px;margin-bottom:10px">Cycle #{{cycle}} · {{time}} · Auto-refresh 30s</div>
<div class="grid">
  <div class="card"><div class="label">Portfolio</div><div class="value" style="color:#58A6FF">${{total}}</div></div>
  <div class="card"><div class="label">Cash</div><div class="value" style="color:#3FB950">${{cash}}</div></div>
  <div class="card"><div class="label">P&L Hoy</div><div class="value" style="color:{{pnl_color}}">{{pnl_pct}}</div></div>
  <div class="card"><div class="label">VIX · Modo</div><div class="value" style="font-size:16px">{{vix}} · {{regime}}</div></div>
</div>
<table>
<tr><th>Símbolo</th><th>Entrada</th><th>Actual</th><th>P&L %</th><th>P&L $</th><th>Stop</th></tr>
{{pos_rows}}
</table>
<table>
<tr><th>Acción</th><th>Símbolo</th><th>Conf</th><th>Técnico</th><th>Sentiment</th><th>Datos</th><th>Razón</th></tr>
{{sig_rows}}
</table>
<div class="footer">Hydra v50 · {{time}}</div>
</body></html>"""

def update_dashboard_data(portfolio, signals_log, vix, regime, cycle_num, pnl_pct):
    """Called each cycle to update the JSON data file."""
    try:
        positions = []
        for pos in portfolio.positions:
            try:
                pnl_p = (pos.current_price - pos.entry_price) / pos.entry_price * 100
                pnl_a = (pos.current_price - pos.entry_price) * pos.quantity
            except:
                pnl_p = 0; pnl_a = 0
            positions.append({
                "symbol": pos.symbol, "entry": pos.entry_price,
                "current": pos.current_price, "pnl_pct": pnl_p,
                "pnl_abs": pnl_a, "stop": pos.trailing_stop or pos.stop_loss or 0,
                "qty": int(pos.quantity)
            })
        data = {
            "cycle": cycle_num,
            "time": datetime.now(timezone.utc).strftime("%H:%M UTC"),
            "total": round(portfolio.total_value, 2),
            "cash": round(portfolio.cash, 2),
            "pnl_pct": pnl_pct,
            "vix": vix,
            "regime": regime,
            "positions": positions,
            "signals": signals_log[-15:][::-1],
        }
        with open(DASHBOARD_DATA_FILE, "w") as f:
            json.dump(data, f)
    except Exception as e:
        pass

def start_dashboard_server(port=5000):
    """Start Flask server in background thread."""
    if not FLASK_AVAILABLE:
        return False

    app = Flask(__name__)

    @app.route("/")
    def index():
        try:
            with open(DASHBOARD_DATA_FILE) as f:
                d = json.load(f)
        except:
            d = {"cycle": 0, "time": "--", "total": 0, "cash": 0,
                 "pnl_pct": 0, "vix": 20, "regime": "unknown",
                 "positions": [], "signals": []}

        pos_rows = ""
        for p in d.get("positions", []):
            color = "#3FB950" if p["pnl_pct"] >= 0 else "#F85149"
            pos_rows += (f"<tr><td><b>{p['symbol']}</b></td>"
                        f"<td>${p['entry']:.2f}</td><td>${p['current']:.2f}</td>"
                        f"<td style='color:{color}'><b>{p['pnl_pct']:+.1f}%</b></td>"
                        f"<td style='color:{color}'>${p['pnl_abs']:+.2f}</td>"
                        f"<td>${p['stop']:.2f}</td></tr>")

        sig_rows = ""
        for s in d.get("signals", []):
            action = s.get("action", "—")
            color = {"BUY":"#3FB950","STRONG_BUY":"#26A641","SELL":"#F85149","STRONG_SELL":"#C93434"}.get(action,"#8B949E")
            sig_rows += (f"<tr><td style='color:{color}'><b>{action}</b></td>"
                        f"<td><b>{s.get('symbol','')}</b></td>"
                        f"<td>{s.get('conf',0):.0%}</td>"
                        f"<td>{s.get('tech',0):+.2f}</td>"
                        f"<td>{s.get('sent',0):+.2f}</td>"
                        f"<td>{s.get('data','')}</td>"
                        f"<td style='font-size:11px'>{(s.get('reason',''))[:40]}</td></tr>")

        pnl = d.get("pnl_pct", 0)
        html = TEMPLATE.replace("{{cycle}}", str(d.get("cycle",0)))
        html = html.replace("{{time}}", d.get("time","--"))
        html = html.replace("{{total}}", f"{d.get('total',0):,.2f}")
        html = html.replace("{{cash}}", f"{d.get('cash',0):.2f}")
        html = html.replace("{{pnl_pct}}", f"{pnl:+.2f}%")
        html = html.replace("{{pnl_color}}", "#3FB950" if pnl >= 0 else "#F85149")
        html = html.replace("{{vix}}", str(d.get("vix",20)))
        html = html.replace("{{regime}}", d.get("regime","--"))
        html = html.replace("{{pos_rows}}", pos_rows or "<tr><td colspan='6' style='color:#8B949E;text-align:center'>No positions</td></tr>")
        html = html.replace("{{sig_rows}}", sig_rows or "<tr><td colspan='7' style='color:#8B949E;text-align:center'>No signals yet</td></tr>")
        return html

    @app.route("/api/data")
    def api_data():
        try:
            with open(DASHBOARD_DATA_FILE) as f:
                return jsonify(json.load(f))
        except:
            return jsonify({"error": "no data"})

    # ── Web Push routes ─────────────────────────────────────────────────────
    _push_queue = []
    _push_lock  = __import__('threading').Lock()

    @app.route("/push")
    def push_page():
        return """<!DOCTYPE html>
<html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>🐉 Hydra Alerts</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,Arial,sans-serif;background:#0D1117;color:#E6EDF3;padding:16px;max-width:420px;margin:0 auto}
h1{color:#58A6FF;font-size:20px;margin-bottom:4px}.sub{color:#8B949E;font-size:12px;margin-bottom:20px}
.card{background:#161B22;border:1px solid #30363D;border-radius:8px;padding:14px;margin-bottom:12px}
.card h3{font-size:10px;color:#8B949E;text-transform:uppercase;letter-spacing:1px;margin-bottom:10px}
.btn{background:#238636;color:#fff;border:none;border-radius:6px;padding:10px 16px;
font-size:14px;font-weight:bold;cursor:pointer;width:100%;margin-top:6px}
.btn:hover{background:#2ea043}.btn.sec{background:#1f3b6e}
.status{font-size:12px;margin-top:8px;padding:8px;border-radius:4px;text-align:center}
.ok{background:#1a4523;color:#3fb950}.warn{background:#4c2a00;color:#f0a050}
.notif{padding:8px 0;border-bottom:1px solid #21262D;font-size:12px}
.notif .time{color:#58A6FF;font-size:10px}.notif .icon{font-size:16px;margin-right:6px}
</style></head><body>
<h1>🐉 Hydra Alerts</h1>
<p class="sub">Notificaciones en tiempo real del bot</p>
<div class="card">
  <h3>Notificaciones del navegador</h3>
  <div id="status" class="status warn">Haz clic para activar</div>
  <button class="btn" onclick="requestPermission()">🔔 Activar notificaciones</button>
</div>
<div class="card">
  <h3>Prueba</h3>
  <button class="btn sec" onclick="testPush()">Enviar notificación de prueba</button>
</div>
<div class="card">
  <h3>Últimas alertas (<span id="count">0</span>)</h3>
  <div id="feed">Sin alertas recientes.</div>
</div>
<script>
function requestPermission(){
  Notification.requestPermission().then(p=>{
    const s=document.getElementById('status');
    if(p==='granted'){s.className='status ok';s.textContent='✅ Notificaciones activas';}
    else{s.className='status warn';s.textContent='❌ Permiso denegado — actívalas en config del navegador';}
  });
}
function showNotif(title,body,icon){
  if(Notification.permission==='granted'){
    new Notification((icon||'📊')+' '+title,{body:body,requireInteraction:false});
  }
}
async function testPush(){
  await fetch('/push/test',{method:'POST'});
  showNotif('Hydra Test','Notificación de prueba ✅','🧪');
}
// Poll for new alerts every 5 seconds
let seen=new Set();
async function poll(){
  try{
    const r=await fetch('/push/poll');
    const d=await r.json();
    const feed=document.getElementById('feed');
    const count=document.getElementById('count');
    if(d.alerts&&d.alerts.length>0){
      let html='';
      d.alerts.slice(0,20).forEach(a=>{
        const key=a.ts+a.title;
        if(!seen.has(key)){
          seen.add(key);
          showNotif(a.title,a.body,a.icon);
        }
        html+=`<div class="notif"><span class="icon">${a.icon||'📊'}</span>
          <b>${a.title}</b> — ${a.body}
          <div class="time">${a.ts||''}</div></div>`;
      });
      feed.innerHTML=html;
      count.textContent=d.alerts.length;
    }
  }catch(e){}
}
// Check permission on load
if(Notification.permission==='granted'){
  const s=document.getElementById('status');
  s.className='status ok';s.textContent='✅ Notificaciones activas';
}
setInterval(poll,5000);
poll();
</script></body></html>"""

    @app.route("/push/poll")
    def push_poll():
        with _push_lock:
            return jsonify({"alerts": list(_push_queue)})

    @app.route("/push/test", methods=["POST"])
    def push_test():
        from datetime import datetime
        with _push_lock:
            _push_queue.insert(0, {
                "title": "Hydra Test",
                "body": f"Prueba de alertas — {datetime.now().strftime('%H:%M:%S')}",
                "icon": "🧪",
                "ts": datetime.now().strftime("%H:%M")
            })
            if len(_push_queue) > 50: _push_queue.pop()
        return jsonify({"ok": True})

    # Expose queue for orchestrator to add alerts
    app._push_queue = _push_queue
    app._push_lock  = _push_lock

    def run():
        app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)

    t = threading.Thread(target=run, daemon=True)
    t.start()

    # Store app reference so orchestrator can push alerts
    start_dashboard_server._app = app
    return True

def push_alert(title: str, body: str, icon: str = "📊"):
    """Push an alert to the web dashboard — called from orchestrator."""
    from datetime import datetime
    app = getattr(start_dashboard_server, '_app', None)
    if app is None:
        return
    q = getattr(app, '_push_queue', None)
    lk = getattr(app, '_push_lock', None)
    if q is None or lk is None:
        return
    with lk:
        q.insert(0, {
            "title": title, "body": body, "icon": icon,
            "ts": datetime.now().strftime("%H:%M:%S")
        })
        if len(q) > 50:
            q.pop()

