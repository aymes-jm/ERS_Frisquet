#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FW_DIR="$SCRIPT_DIR/firmware"
FW="$FW_DIR/ESP32_GENERIC-20260824-v1.29.0.bin"
URL="https://micropython.org/resources/firmware/ESP32_GENERIC-20260824-v1.29.0.bin"

MPREMOTE="mpremote"
if [ -x "$SCRIPT_DIR/../.venv/bin/mpremote" ]; then
  MPREMOTE="$SCRIPT_DIR/../.venv/bin/mpremote"
fi
MPY_CROSS="mpy-cross"
if [ -x "$SCRIPT_DIR/../.venv/bin/mpy-cross" ]; then
  MPY_CROSS="$SCRIPT_DIR/../.venv/bin/mpy-cross"
fi
if ! command -v "$MPY_CROSS" >/dev/null 2>&1 && [ ! -x "$MPY_CROSS" ]; then
  echo "Erreur : mpy-cross introuvable (installez mpy-cross ou activez .venv)." >&2
  exit 1
fi

PORT="${1:-}"
if [ -z "$PORT" ]; then
  for p in /dev/ttyUSB* /dev/ttyACM*; do
    if [ -e "$p" ]; then
      PORT="$p"
      break
    fi
  done
fi
if [ -z "$PORT" ] || [ ! -e "$PORT" ]; then
  echo "Erreur : aucun port série ESP32 trouvé. Usage : $0 /dev/ttyUSB0" >&2
  exit 1
fi

mkdir -p "$FW_DIR"
if [ ! -f "$FW" ]; then
  echo "Téléchargement firmware ESP32..."
  curl -L -A "Mozilla/5.0" -o "$FW" "$URL"
fi

echo "Effacement de la flash ESP32 sur $PORT..."
esptool --port "$PORT" --chip esp32 erase-flash

echo "Écriture de MicroPython (offset 0x1000)..."
esptool --port "$PORT" --chip esp32 --baud 460800 write-flash 0x1000 "$FW"

sleep 2

BUILD_DIR="$(mktemp -d)"
trap 'rm -rf "$BUILD_DIR"' EXIT
echo "Génération des assets statiques (HTML avec CSS/JS intégrés)..."
python3 "$SCRIPT_DIR/build_static.py"
echo "Compilation des modules en .mpy..."
for mod in app control ers_tx; do
  "$MPY_CROSS" -O3 -X no-source-lines -s "$mod.py" \
    -o "$BUILD_DIR/$mod.mpy" "$SCRIPT_DIR/$mod.py"
done

echo "Copie de app.mpy, control.mpy, ers_tx.mpy, main.py, wifi_boot.py, umqtt et static..."
"$MPREMOTE" connect "$PORT" fs cp "$BUILD_DIR/app.mpy" :app.mpy
"$MPREMOTE" connect "$PORT" fs cp "$BUILD_DIR/control.mpy" :control.mpy
"$MPREMOTE" connect "$PORT" fs cp "$BUILD_DIR/ers_tx.mpy" :ers_tx.mpy
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/main.py" :main.py
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/wifi_boot.py" :wifi_boot.py
"$MPREMOTE" connect "$PORT" fs mkdir :umqtt || true
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/umqtt/__init__.py" :umqtt/__init__.py
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/umqtt/simple.py" :umqtt/simple.py
"$MPREMOTE" connect "$PORT" fs mkdir :static || true
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/style.css" :static/style.css
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/style.css.gz" :static/style.css.gz
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/app.js" :static/app.js
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/app.js.gz" :static/app.js.gz
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/index.html" :static/index.html
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/index.html.gz" :static/index.html.gz
"$MPREMOTE" connect "$PORT" reset
echo "Terminé."
