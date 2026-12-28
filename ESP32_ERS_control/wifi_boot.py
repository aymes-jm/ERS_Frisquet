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
WIFI_MODE = "sta"
WIFI_AP_SSID = "Frisquet-ERS-Control"
WIFI_AP_PASSWORD = "frisquet123"
WIFI_CONFIG_PATH = "/wifi.json"
WIFI_ATTEMPTS = 3
WIFI_ATTEMPT_TIMEOUT_MS = 5000
MDNS_HOSTNAME = "frisquet-ers-control"

_sta = None
active_mode = "sta"


def load_wifi_config():
    global WIFI_SSID, WIFI_PASSWORD, WIFI_MODE
    global WIFI_AP_SSID, WIFI_AP_PASSWORD
    try:
        with open(WIFI_CONFIG_PATH, "r") as fh:
            data = json.loads(fh.read())
        mode = data.get("mode")
        if mode in ("sta", "ap"):
            WIFI_MODE = mode
        ssid = data.get("ssid")
        pwd = data.get("password")
        if isinstance(ssid, str) and 1 <= len(ssid.encode("utf-8")) <= 32:
            WIFI_SSID = ssid
        if isinstance(pwd, str) and len(pwd.encode("utf-8")) <= 64:
            WIFI_PASSWORD = pwd
        ap_ssid = data.get("ap_ssid")
        ap_pwd = data.get("ap_password")
        if (isinstance(ap_ssid, str) and
                1 <= len(ap_ssid.encode("utf-8")) <= 32):
            WIFI_AP_SSID = ap_ssid
        if isinstance(ap_pwd, str) and len(ap_pwd.encode("utf-8")) <= 64:
            WIFI_AP_PASSWORD = ap_pwd
    except Exception:
        pass
    return WIFI_MODE, WIFI_SSID, WIFI_PASSWORD


def _start_ap(sta, ap):
    global _sta, active_mode
    try:
        sta.disconnect()
    except Exception:
        pass
    try:
        ap.active(True)
    except Exception as e:
        print("WIFI AP ACT ERR", e)
    try:
        if WIFI_AP_PASSWORD:
            auth = getattr(network, "AUTH_WPA_WPA2_PSK",
                           getattr(network, "AUTH_WPA2_PSK", 4))
            try:
                ap.config(essid=WIFI_AP_SSID, password=WIFI_AP_PASSWORD,
                          authmode=auth)
            except Exception as e:
                print("WIFI AP CFG ERR", e)
                auth = getattr(network, "AUTH_WPA2_PSK", 3)
                ap.config(essid=WIFI_AP_SSID, password=WIFI_AP_PASSWORD,
                          authmode=auth)
        else:
            ap.config(essid=WIFI_AP_SSID,
                      authmode=getattr(network, "AUTH_OPEN", 0))
    except Exception as e:
        print("WIFI AP CFG ERR", e)
        try:
            ap.config(essid=WIFI_AP_SSID)
        except Exception as e2:
            print("WIFI AP ERR", e2)
    active_mode = "ap"
    _sta = sta
    ip = "0.0.0.0"
    try:
        ip = ap.ifconfig()[0]
    except Exception:
        pass
    print("WIFI AP OK", WIFI_AP_SSID, ip)
    return sta


def connect(timeout_ms=WIFI_ATTEMPT_TIMEOUT_MS):
    global _sta, active_mode
    load_wifi_config()
    try:
        network.hostname(MDNS_HOSTNAME)
    except Exception as e:
        print("MDNS CFG ERR", e)
    ap = network.WLAN(network.AP_IF)
    ap.active(False)
    sta = network.WLAN(network.STA_IF)
    sta.active(True)
    if WIFI_MODE == "ap":
        return _start_ap(sta, ap)
    try:
        sta.config(pm=0)
    except Exception as e:
        print("WIFI PM ERR", e)
    connected = sta.isconnected()
    if not connected:
        attempt = 0
        while attempt < WIFI_ATTEMPTS:
            attempt += 1
            try:
                sta.disconnect()
            except Exception:
                pass
            sta.connect(WIFI_SSID, WIFI_PASSWORD)
            t0 = time.ticks_ms()
            while not sta.isconnected():
                if time.ticks_diff(time.ticks_ms(), t0) > timeout_ms:
                    break
                gc.collect()
                time.sleep_ms(100)
            if sta.isconnected():
                connected = True
                break
            print("WIFI TRY %d/%d FAIL" % (attempt, WIFI_ATTEMPTS))
    if connected:
        active_mode = "sta"
        print("WIFI OK", sta.ifconfig()[0])
        print("MDNS OK http://%s.local/ (natif)" % MDNS_HOSTNAME)
        _sta = sta
        return sta
    print("WIFI STA FAIL -> AP")
    return _start_ap(sta, ap)


def get_sta():
    return _sta
