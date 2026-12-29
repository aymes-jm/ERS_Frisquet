#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FW_DIR="$SCRIPT_DIR/firmware"
FW_2M="$FW_DIR/ESP8266_GENERIC-20260824-v1.29.0.bin"
FW_1M="$FW_DIR/ESP8266_GENERIC-FLASH_1M-20260824-v1.29.0.bin"
URL_2M="https://micropython.org/resources/firmware/ESP8266_GENERIC-20260824-v1.29.0.bin"
URL_1M="https://micropython.org/resources/firmware/ESP8266_GENERIC-FLASH_1M-20260824-v1.29.0.bin"

MPREMOTE="mpremote"
if [ -x "$SCRIPT_DIR/../.venv/bin/mpremote" ]; then
  MPREMOTE="$SCRIPT_DIR/../.venv/bin/mpremote"
fi
MPY_CROSS="mpy-cross"
if [ -x "$SCRIPT_DIR/../.venv/bin/mpy-cross" ]; then
  MPY_CROSS="$SCRIPT_DIR/../.venv/bin/mpy-cross"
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
  echo "Erreur : aucun port série ESP trouvé. Usage : $0 /dev/ttyUSB0" >&2
  exit 1
fi

mkdir -p "$FW_DIR"
if [ ! -f "$FW_2M" ]; then
  echo "Téléchargement firmware générique..."
  curl -L -A "Mozilla/5.0" -o "$FW_2M" "$URL_2M"
fi
if [ ! -f "$FW_1M" ]; then
  echo "Téléchargement firmware 1 Mo..."
  curl -L -A "Mozilla/5.0" -o "$FW_1M" "$URL_1M"
fi

echo "Lecture des infos flash sur $PORT..."
FLASH_INFO="$(esptool --port "$PORT" --chip esp8266 flash-id 2>&1 || true)"
echo "$FLASH_INFO"

FW="$FW_2M"
FLASH_SIZE="4MB"
if echo "$FLASH_INFO" | grep -qiE "(Detected flash size:[[:space:]]*(512KB|1MB))|(8Mb|1MB flash)"; then
  FW="$FW_1M"
  FLASH_SIZE="1MB"
  echo "Flash <= 1 Mo détectée : utilisation du firmware FLASH_1M."
else
  if echo "$FLASH_INFO" | grep -qiE "Detected flash size:[[:space:]]*2MB"; then
    FLASH_SIZE="2MB"
  fi
  echo "Utilisation du firmware ESP8266 générique (>= 2 Mo), taille déclarée $FLASH_SIZE."
fi

echo "Effacement de la flash..."
esptool --port "$PORT" --chip esp8266 erase-flash

echo "Écriture de MicroPython..."
esptool --port "$PORT" --chip esp8266 --baud 115200 write-flash --flash-mode dout --flash-size "$FLASH_SIZE" 0 "$FW"

echo "Précompilation de app.py en app.mpy..."
if ! command -v "$MPY_CROSS" >/dev/null 2>&1 && [ ! -x "$MPY_CROSS" ]; then
  echo "Erreur : mpy-cross introuvable (pip install mpy-cross==1.29.0.post2)" >&2
  exit 1
fi
"$MPY_CROSS" -s app.py -o "$SCRIPT_DIR/app.mpy" "$SCRIPT_DIR/app.py"

sleep 2
echo "Copie de app.mpy, main.py et des fichiers static..."
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/app.mpy" :app.mpy
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/main.py" :main.py
"$MPREMOTE" connect "$PORT" fs mkdir :static || true
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/index.html" :static/index.html
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/style.css" :static/style.css
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/static/app.js" :static/app.js
"$MPREMOTE" connect "$PORT" reset
echo "Terminé."
