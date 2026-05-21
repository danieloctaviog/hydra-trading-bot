# Hydra — Setup Servidor (Instrucciones definitivas)

## Paso 1: IB Gateway (prerequisito)

En el VPS Hetzner (46.62.232.230):
```bash
ssh root@46.62.232.230

# Instalar IB Gateway
wget https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/ibgateway-stable-standalone-linux-x64.sh
chmod +x ibgateway-stable-standalone-linux-x64.sh
./ibgateway-stable-standalone-linux-x64.sh

# Configurar para arranque automático (headless)
# Usar IBC: https://github.com/IbcAlpha/IBC
```

## Paso 2: Subir v52

```bash
# Desde tu PC Windows:
scp hydra_trading_bot_v52.tar.gz root@46.62.232.230:/root/

# En el servidor:
ssh root@46.62.232.230
cd /root
tar -xzf hydra_trading_bot_v52.tar.gz
cd trading_bot
pip install -r requirements.txt
```

## Paso 3: Configurar el cron del domingo (una sola vez)

```bash
crontab -e
```

Añadir esta línea:
```
0 8 * * 0 cd /root/trading_bot && python sunday_routine.py >> /root/logs/sunday.log 2>&1
```

Verificar:
```bash
crontab -l
# Debe mostrar: 0 8 * * 0 cd /root/trading_bot && python...
```

## Paso 4: Instalar optuna (para walk-forward)

```bash
pip install optuna
```

## Paso 5: Activar push en el móvil

1. En el móvil, abre: http://46.62.232.230:5000/push
2. Clic en "Activar notificaciones"
3. Acepta el permiso del navegador
4. En Chrome móvil: Menú → "Añadir a pantalla de inicio" (PWA)
5. Ya recibirás alertas aunque el navegador esté cerrado

## Flujo del domingo (AUTOMÁTICO):

```
08:00 ─ cron activa sunday_routine.py
08:05 ─ backtest últimos 30 días
08:15 ─ walk-forward optimizer (3 ventanas, ~10 min)
08:25 ─ genera recomendaciones de parámetros
08:30 ─ envía informe a Telegram + push web
```

## Después de recibir el informe (TÚ decides):

### Si todo OK (sin alertas):
No haces nada. El bot sigue como está.

### Si hay degradación de Sharpe o recomendación de parámetros:
```bash
ssh root@46.62.232.230
cd /root/trading_bot

# Ver los cambios recomendados:
python apply_params.py --show

# Si te convencen, aplicar:
python apply_params.py --accept
systemctl restart hydra

# Si NO te convencen:
python apply_params.py --reject
```

## Comandos útiles:

```bash
# Estado del bot:
systemctl status hydra

# Logs en vivo:
journalctl -u hydra -f

# Logs del domingo:
tail -50 /root/logs/sunday.log

# Dashboard web:
http://46.62.232.230:5000

# Push notifications:
http://46.62.232.230:5000/push

# Ejecutar domingo manualmente (para probar):
cd /root/trading_bot && python sunday_routine.py
```
