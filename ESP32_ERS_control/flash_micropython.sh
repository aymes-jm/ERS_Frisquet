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
echo "Copie de app.py, control.py, ers_tx.py, main.py et umqtt..."
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/app.py" :app.py
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/control.py" :control.py
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/ers_tx.py" :ers_tx.py
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/main.py" :main.py
"$MPREMOTE" connect "$PORT" fs mkdir :umqtt || true
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/umqtt/__init__.py" :umqtt/__init__.py
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/umqtt/simple.py" :umqtt/simple.py
"$MPREMOTE" connect "$PORT" fs mkdir :static || true
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/style.css" :static/style.css
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/style.css.gz" :static/style.css.gz
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/app.js" :static/app.js
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/app.js.gz" :static/app.js.gz
"$MPREMOTE" connect "$PORT" reset
echo "Terminé."
