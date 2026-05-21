"""
Hydra Web Push Notifications
=============================
Envía notificaciones push al navegador sin necesitar Telegram.
Funciona en móvil y PC. Compatible con Chrome, Firefox, Safari.

Cómo activar:
  1. Arranca el bot normalmente — el servidor push se inicia solo
  2. Abre http://localhost:5000/push en el navegador
  3. Haz clic en "Activar notificaciones" 
  4. En el móvil: añade la página al inicio (PWA)
  5. Las alertas llegarán aunque el navegador esté en segundo plano

Sin dependencias externas — usa las APIs nativas del navegador.
"""
import json
import threading
import time
from datetime import datetime
from typing import Optional

try:
    from flask import Flask, request, jsonify, render_template_string
    FLASK_OK = True
except ImportError:
    FLASK_OK = False

# ─── Almacén de suscripciones ───────────────────────────────────
_subscriptions = []
_notification_queue = []
_queue_lock = threading.Lock()

PUSH_HTML = """<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>🐉 Hydra Push</title>
<link rel="manifest" href="/push/manifest.json">
<style>
* {box-sizing:border-box;margin:0;padding:0}
body {font-family:-apple-system,Arial,sans-serif;background:#0D1117;color:#E6EDF3;
      padding:20px;max-width:400px;margin:0 auto}
h1 {color:#58A6FF;font-size:20px;margin-bottom:4px}
.sub {color:#8B949E;font-size:12px;margin-bottom:20px}
.card {background:#161B22;border:1px solid #30363D;border-radius:8px;padding:16px;margin-bottom:12px}
.card h3 {font-size:13px;color:#8B949E;text-transform:uppercase;letter-spacing:1px;margin-bottom:8px}
.btn {background:#238636;color:#fff;border:none;border-radius:6px;padding:10px 20px;
      font-size:14px;font-weight:bold;cursor:pointer;width:100%;margin-top:8px}
.btn:hover {background:#2ea043}
.btn.off {background:#6e7681}
.status {font-size:12px;margin-top:8px;padding:8px;border-radius:4px;text-align:center}
.ok {background:#1a4523;color:#3fb950}
.err {background:#4c1414;color:#f85149}
.log {font-size:11px;color:#8B949E;max-height:120px;overflow-y:auto;margin-top:8px}
.log div {padding:2px 0;border-bottom:1px solid #21262D}
</style>
</head>
<body>
<h1>🐉 Hydra Notifications</h1>
<p class="sub">Notificaciones push sin Telegram</p>

<div class="card">
  <h3>Estado</h3>
  <div id="status" class="status">Verificando...</div>
  <button class="btn" id="subscribeBtn" onclick="toggleSubscription()">Activar notificaciones</button>
</div>

<div class="card">
  <h3>Test</h3>
  <button class="btn" onclick="sendTest()" style="background:#1f3b6e">Enviar notificación de prueba</button>
</div>

<div class="card">
  <h3>Alertas recientes</h3>
  <div class="log" id="log">
    <div>Esperando alertas...</div>
  </div>
</div>

<script>
let swRegistration = null;
const LOG_KEY = 'hydra_push_log';

async function init() {
  const statusEl = document.getElementById('status');
  const btn = document.getElementById('subscribeBtn');
  
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) {
    statusEl.className = 'status err';
    statusEl.textContent = '❌ Tu navegador no soporta push. Usa Chrome/Firefox.';
    btn.disabled = true;
    return;
  }
  
  try {
    swRegistration = await navigator.serviceWorker.register('/push/sw.js');
    const perm = await Notification.permission;
    
    if (perm === 'granted') {
      statusEl.className = 'status ok';
      statusEl.textContent = '✅ Notificaciones activas';
      btn.textContent = 'Desactivar notificaciones';
      btn.className = 'btn off';
      subscribeToServer();
    } else if (perm === 'denied') {
      statusEl.className = 'status err';
      statusEl.textContent = '❌ Notificaciones bloqueadas. Actívalas en configuración del navegador.';
    } else {
      statusEl.className = 'status';
      statusEl.textContent = '⚪ Notificaciones no activadas';
    }
  } catch(e) {
    statusEl.className = 'status err';
    statusEl.textContent = '❌ Error: ' + e.message;
  }
  loadLog();
}

async function toggleSubscription() {
  const perm = await Notification.requestPermission();
  if (perm === 'granted') {
    const status = document.getElementById('status');
    status.className = 'status ok';
    status.textContent = '✅ Notificaciones activas';
    document.getElementById('subscribeBtn').textContent = 'Desactivar';
    subscribeToServer();
    addLog('✅ Notificaciones activadas');
  }
}

async function subscribeToServer() {
  try {
    const sub = await swRegistration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: urlBase64ToUint8Array(
        'BEl62iUYgUivxIkv69yViEuiBIa-Ib9-SkvMeAtA3LFgDzkrxZJjSgSnfckjZEJIhFHHVz68n2A9cLBKrk6R8Pg'
      )
    });
    await fetch('/push/subscribe', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({endpoint: sub.endpoint, keys: {
        auth: btoa(String.fromCharCode(...new Uint8Array(sub.getKey('auth')))),
        p256dh: btoa(String.fromCharCode(...new Uint8Array(sub.getKey('p256dh'))))
      }})
    });
  } catch(e) {
    // Fallback: use simple polling for environments without VAPID
    console.log('VAPID not available, using polling:', e.message);
    startPolling();
  }
}

// Polling fallback — works without VAPID keys
function startPolling() {
  setInterval(async () => {
    try {
      const r = await fetch('/push/poll');
      const data = await r.json();
      if (data.notifications && data.notifications.length > 0) {
        data.notifications.forEach(n => {
          showLocalNotification(n.title, n.body, n.icon || '📊');
          addLog(`${n.icon || '📊'} ${n.title}: ${n.body}`);
        });
      }
    } catch(e) {}
  }, 10000); // Poll every 10s
}

function showLocalNotification(title, body, icon) {
  if (Notification.permission === 'granted') {
    new Notification(`${icon} ${title}`, {
      body: body,
      icon: '/static/icon.png',
      badge: '/static/badge.png',
      tag: 'hydra-' + Date.now(),
      requireInteraction: true
    });
  }
}

async function sendTest() {
  await fetch('/push/test', {method:'POST'});
  addLog('🧪 Test enviado...');
  setTimeout(() => loadLog(), 2000);
}

function addLog(msg) {
  const log = JSON.parse(localStorage.getItem(LOG_KEY) || '[]');
  log.unshift({t: new Date().toLocaleTimeString(), m: msg});
  if (log.length > 20) log.pop();
  localStorage.setItem(LOG_KEY, JSON.stringify(log));
  loadLog();
}

function loadLog() {
  const log = JSON.parse(localStorage.getItem(LOG_KEY) || '[]');
  const el = document.getElementById('log');
  if (log.length === 0) { el.innerHTML = '<div>Sin alertas recientes</div>'; return; }
  el.innerHTML = log.map(e => `<div><span style="color:#58A6FF">${e.t}</span> ${e.m}</div>`).join('');
}

function urlBase64ToUint8Array(base64String) {
  const padding = '='.repeat((4 - base64String.length % 4) % 4);
  const base64 = (base64String + padding).replace(/\\-/g, '+').replace(/_/g, '/');
  const rawData = window.atob(base64);
  return Uint8Array.from([...rawData].map(c => c.charCodeAt(0)));
}

// Start polling immediately as reliable fallback
startPolling();
init();
</script>
</body>
</html>"""

SW_JS = """
self.addEventListener('push', function(event) {
  const data = event.data ? event.data.json() : {title:'Hydra', body:'Nueva alerta'};
  event.waitUntil(
    self.registration.showNotification(data.title, {
      body: data.body, icon: '/static/icon.png',
      badge: '/static/badge.png', tag: 'hydra',
      requireInteraction: true,
      actions: [{action:'view', title:'Ver dashboard'}]
    })
  );
});

self.addEventListener('notificationclick', function(event) {
  event.notification.close();
  event.waitUntil(clients.openWindow('/'));
});
"""

MANIFEST = json.dumps({
    "name": "Hydra Trading Bot",
    "short_name": "Hydra",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#0D1117",
    "theme_color": "#1F3864",
    "icons": [{"src": "/static/icon.png", "sizes": "192x192", "type": "image/png"}]
})


def register_push_routes(app):
    """Register push notification routes on existing Flask app."""
    
    @app.route("/push")
    def push_page():
        return PUSH_HTML

    @app.route("/push/sw.js")
    def service_worker():
        from flask import Response
        return Response(SW_JS, mimetype="application/javascript",
                       headers={"Service-Worker-Allowed": "/"})

    @app.route("/push/manifest.json")
    def manifest():
        from flask import Response
        return Response(MANIFEST, mimetype="application/json")

    @app.route("/push/subscribe", methods=["POST"])
    def subscribe():
        sub = request.get_json()
        if sub and sub not in _subscriptions:
            _subscriptions.append(sub)
        return jsonify({"ok": True, "total": len(_subscriptions)})

    @app.route("/push/poll")
    def poll():
        """Polling fallback — returns queued notifications since last poll."""
        with _queue_lock:
            notifs = list(_notification_queue)
            _notification_queue.clear()
        return jsonify({"notifications": notifs})

    @app.route("/push/test", methods=["POST"])
    def test_push():
        send_push(
            title="🐉 Hydra Test",
            body=f"Notificación de prueba — {datetime.now().strftime('%H:%M:%S')}",
            icon="🧪"
        )
        return jsonify({"ok": True})

    return app


def send_push(title: str, body: str, icon: str = "📊", urgent: bool = False):
    """
    Queue a push notification. Called from orchestrator for:
      - Trades ejecutados
      - Stops activados
      - Alertas de cartera
      - Degradación de Sharpe
    """
    notif = {
        "title": title,
        "body": body,
        "icon": icon,
        "timestamp": datetime.now().isoformat(),
        "urgent": urgent
    }
    with _queue_lock:
        _notification_queue.append(notif)
        # Keep only last 50
        if len(_notification_queue) > 50:
            _notification_queue.pop(0)

    # Also try VAPID push to registered browsers
    for sub in list(_subscriptions):
        try:
            _send_vapid(sub, notif)
        except Exception:
            _subscriptions.remove(sub)


def _send_vapid(sub: dict, notif: dict):
    """Send via Web Push Protocol (VAPID)."""
    try:
        import pywebpush
        pywebpush.webpush(
            subscription_info=sub,
            data=json.dumps(notif),
            vapid_private_key="...",  # Set in production
            vapid_claims={"sub": "mailto:hydra@bot.local"}
        )
    except ImportError:
        pass  # pywebpush not installed — polling fallback handles it
    except Exception:
        pass


# ─── Hydra integration hooks ─────────────────────────────────────
def notify_trade_filled(symbol: str, action: str, qty: int,
                        price: float, pnl_pct: Optional[float] = None):
    icon = "🟢" if "BUY" in action else "🔴"
    body = f"{qty}x {symbol} @ ${price:.2f}"
    if pnl_pct is not None:
        body += f" | P&L: {pnl_pct:+.1f}%"
    send_push(title=f"{icon} {action}: {symbol}", body=body, icon=icon)


def notify_stop_triggered(symbol: str, pnl_pct: float):
    send_push(
        title=f"🛑 Stop: {symbol}",
        body=f"Stop activado: {pnl_pct:+.1f}%",
        icon="🛑", urgent=True
    )


def notify_portfolio_summary(total: float, pnl_pct: float, n_pos: int):
    icon = "📈" if pnl_pct >= 0 else "📉"
    send_push(
        title=f"{icon} Portfolio: ${total:,.0f}",
        body=f"P&L hoy: {pnl_pct:+.2f}% | {n_pos} posiciones",
        icon=icon
    )


def notify_vix_alert(vix: float, mode: str):
    send_push(
        title=f"⚠️ VIX ALERT: {vix:.0f}",
        body=f"Modo activado: {mode}. Compras reducidas.",
        icon="⚠️", urgent=True
    )
