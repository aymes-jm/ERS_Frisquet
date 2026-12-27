# Lance l'application principale après initialisation WiFi (mémoire ESP32).
import gc
import wifi_boot

gc.collect()
wifi_boot.connect()
gc.collect()
import app
