# Lance l'application principale après initialisation WiFi (mémoire ESP32).
import gc
import machine
import time
import wifi_boot

# Capture la cause et l'instant du démarrage avant la connexion WiFi afin de
# pouvoir horodater le redémarrage dès que le NTP est synchronisé.
try:
    _boot_ticks_ms = time.ticks_ms()
except Exception:
    _boot_ticks_ms = None
try:
    _boot_reset_cause = machine.reset_cause()
except Exception:
    _boot_reset_cause = None
wifi_boot.boot_ticks_ms = _boot_ticks_ms
wifi_boot.boot_reset_cause = _boot_reset_cause

gc.collect()
wifi_boot.connect()
gc.collect()
import app
