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
if echo "$FLASH_INFO" | grep -qiE "(Detected flash size:[[:space:]]*(512KB|1MB))|(8Mb|1MB flash)"; then
  FW="$FW_1M"
  echo "Flash <= 1 Mo détectée : utilisation du firmware FLASH_1M."
else
  echo "Utilisation du firmware ESP8266 générique (>= 2 Mo)."
fi

echo "Effacement de la flash..."
esptool --port "$PORT" --chip esp8266 erase-flash

echo "Écriture de MicroPython..."
esptool --port "$PORT" --chip esp8266 --baud 115200 write-flash --flash-size detect 0 "$FW"

sleep 2
echo "Copie de main.py..."
"$MPREMOTE" connect "$PORT" fs cp "$SCRIPT_DIR/main.py" :main.py
echo "Redémarrage du module..."
"$MPREMOTE" connect "$PORT" reset
echo "Terminé."
