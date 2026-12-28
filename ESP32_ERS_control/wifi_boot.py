# Initialisation WiFi minimale, importée avant app.py.
# Sur ESP32, le driver WiFi doit réserver sa mémoire avant le chargement du
# module app.py (régulation MPC + page web + historique) : sinon l'allocation
# WiFi échoue avec « WiFi Out of Memory » malgré un tas libre important mais
# fragmenté par la compilation du gros module.

import gc
import network
import time
try:
    import ujson as json
except ImportError:
    import json

WIFI_SSID = "DOMOTIC"
WIFI_PASSWORD = "Hello!?123"
WIFI_CONFIG_PATH = "/wifi.json"
MDNS_HOSTNAME = "frisquet-ers-control"

_sta = None


def load_wifi_config():
    global WIFI_SSID, WIFI_PASSWORD
    try:
        with open(WIFI_CONFIG_PATH, "r") as fh:
            data = json.loads(fh.read())
        ssid = data.get("ssid")
        pwd = data.get("password")
        if (isinstance(ssid, str) and 1 <= len(ssid.encode("utf-8")) <= 32):
            WIFI_SSID = ssid
        if isinstance(pwd, str) and len(pwd.encode("utf-8")) <= 64:
            WIFI_PASSWORD = pwd
    except Exception:
        pass
    return WIFI_SSID, WIFI_PASSWORD


def connect(timeout_ms=15000):
    global _sta
    load_wifi_config()
    try:
        network.hostname(MDNS_HOSTNAME)
    except Exception as e:
        print("MDNS CFG ERR", e)
    ap = network.WLAN(network.AP_IF)
    ap.active(False)
    sta = network.WLAN(network.STA_IF)
    sta.active(True)
    try:
        sta.config(pm=0)
    except Exception as e:
        print("WIFI PM ERR", e)
    if not sta.isconnected():
        sta.connect(WIFI_SSID, WIFI_PASSWORD)
        t0 = time.ticks_ms()
        while not sta.isconnected():
            if time.ticks_diff(time.ticks_ms(), t0) > timeout_ms:
                break
            gc.collect()
            time.sleep_ms(100)
    if sta.isconnected():
        print("WIFI OK", sta.ifconfig()[0])
        print("MDNS OK http://%s.local/ (natif)" % MDNS_HOSTNAME)
    else:
        print("WIFI FAIL")
    _sta = sta
    return sta


def get_sta():
    return _sta
