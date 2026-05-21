"""
Hydra Apply Parameters — Aplica los parámetros recomendados por el optimizer
=============================================================================
Uso:
  python apply_params.py --accept    # Aplica los cambios recomendados
  python apply_params.py --reject    # Mantiene los parámetros actuales
  python apply_params.py --show      # Solo muestra la recomendación

Flujo normal:
  1. El domingo recibes el informe en Telegram/Push
  2. Ves la recomendación de parámetros
  3. Si tiene sentido: python apply_params.py --accept
  4. El script actualiza params_current.json y el orchestrator
  5. Reinicia el bot: systemctl restart hydra
"""
import json, sys, os, shutil
from pathlib import Path
from datetime import datetime

CURRENT  = Path("params_current.json")
RECOMMENDED = Path("params_recommended.json")
BACKUP_DIR  = Path("params_history")

def show():
    if not RECOMMENDED.exists():
        print("❌ No hay recomendación pendiente (params_recommended.json no existe)")
        print("   Ejecuta sunday_routine.py primero.")
        return None, None

    recommended = json.loads(RECOMMENDED.read_text())
    current = json.loads(CURRENT.read_text()) if CURRENT.exists() else {}

    print("\n" + "="*55)
    print("  PARÁMETROS RECOMENDADOS POR WALK-FORWARD")
    print("="*55)
    print(f"  {'Parámetro':<28} {'Actual':>8} {'Nuevo':>8} {'Cambio'}")
    print("  " + "─"*52)

    has_changes = False
    for k, new_v in recommended.items():
        curr_v = current.get(k, new_v)
        if isinstance(new_v, float):
            changed = abs(new_v - float(curr_v)) > 0.01
            change_str = f"  ← ×{new_v/max(float(curr_v),0.001):.2f}" if changed else ""
            print(f"  {k:<28} {float(curr_v):>8.3f} {new_v:>8.3f}{change_str}")
        else:
            changed = int(new_v) != int(curr_v)
            change_str = f"  ←" if changed else ""
            print(f"  {k:<28} {int(curr_v):>8} {int(new_v):>8}{change_str}")
        if changed:
            has_changes = True

    print("="*55)
    if not has_changes:
        print("  ✅ Sin cambios significativos — parámetros actuales son óptimos")
    return recommended, current

def accept():
    recommended, current = show()
    if recommended is None:
        return

    # Backup current
    BACKUP_DIR.mkdir(exist_ok=True)
    if CURRENT.exists():
        backup = BACKUP_DIR / f"params_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        shutil.copy(CURRENT, backup)
        print(f"\n  Backup guardado: {backup}")

    # Apply
    CURRENT.write_text(json.dumps(recommended, indent=2))
    print(f"\n  ✅ Parámetros aplicados → params_current.json")
    print(f"  ⚡ Reinicia el bot para que surtan efecto:")
    print(f"     systemctl restart hydra")
    print(f"\n  Los nuevos parámetros estarán activos en el próximo ciclo.")

def reject():
    show()
    if RECOMMENDED.exists():
        RECOMMENDED.rename(BACKUP_DIR / f"rejected_{datetime.now().strftime('%Y%m%d')}.json")
    print(f"\n  ✅ Recomendación rechazada — parámetros actuales sin cambios")

if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "--show"
    if action == "--accept": accept()
    elif action == "--reject": reject()
    else: show()
