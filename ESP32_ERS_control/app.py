# Frisquet-ERS-control — régulation MPC et monitoring sur ESP32
# ----------------------------------------------------------------
# - Capteurs MQTT : Tint sur tele/LAMPESALON/SENSOR, Text sur tele/WIND/SENSOR
# - Régulation automatique : consigne = température intérieure demandée (°C),
#   commande max en % paramétrable, mode de commande ECO/CONFORT/HORS GEL,
#   MPC embarqué (control.py), paramètres thermiques propres à chaque mode
# - Repli : perte Text -> modèle Tint seul ; perte Tint -> HORS GEL 0 %
# - Mode manuel débrayable, avec commande ECO/CONFORT/HORS GEL et auto-repeat
# - Commande logique toutes les 10 min = 2 groupes de 3 trames ERS à +30 s
# - Serveur web "Frisquet-ERS-control" : pilotage + monitoring 3 h
# - LED GPIO22 active LOW 200 ms, WiFi DOMOTIC, NTP, MQTT, mDNS

from machine import Pin
import array
import gc
import network
import ntptime
import socket
import time
import ers_tx
import math
from umqtt.simple import MQTTClient
try:
    import os
except ImportError:
    import uos as os

try:
    import ujson as json
except ImportError:
    import json

try:
    import ustruct as struct
except ImportError:
    import struct

# --- Configuration ---
WIFI_SSID = "DOMOTIC"
WIFI_PASSWORD = "Hello!?123"
WIFI_MODE = "sta"
WIFI_AP_SSID = "Frisquet-ERS-Control"
WIFI_AP_PASSWORD = "frisquet123"
WIFI_CONFIG_PATH = "/wifi.json"
wifi_reboot_ms = None
HTTP_PORT = 80
WDT_TIMEOUT_MS = 20000      # watchdog matériel/logiciel de la tâche principale

# Capteurs d'environnement intérieur et extérieur sur le serveur MQTT
MQTT_HOST = "192.168.1.7"
MQTT_PORT = 1883
MQTT_TOPIC = "tele/LAMPESALON/SENSOR"
MQTT_TOPIC_BYTES = MQTT_TOPIC.encode()
MQTT_TOPIC_WIND = "tele/WIND/SENSOR"
MQTT_TOPIC_WIND_BYTES = MQTT_TOPIC_WIND.encode()
MQTT_CLIENT_ID = b"frisquet-ers-control"
MQTT_KEEPALIVE = 60
MQTT_RECONNECT_MS = 5000
MQTT_PING_MS = 20000

# Historique graphique : 3 heures, un échantillon toutes les 30 s
HISTORY_WINDOW_MS = 3 * 3600 * 1000
HISTORY_SAMPLE_MS = 30000
HISTORY_MAX_SAMPLES = HISTORY_WINDOW_MS // HISTORY_SAMPLE_MS + 2
HISTORY_CHUNK = 120
TEMP_SENTINEL = -32768
CMD_SENTINEL = -32768

# Péremption des capteurs MQTT (échantillonnage capteur ~30 s)
INDOOR_STALE_MS = 3 * 60 * 1000
OUTDOOR_STALE_MS = 5 * 60 * 1000
CONTROL_PERIOD_MS = 10 * 60 * 1000
CONFIG_PATH = "/config.json"
BOOT_LOG_PATH = "/boots.json"
BOOT_LOG_MAX = 8
ESTIM_PATH = "/estim.json"
ESTIM_SAMPLE_MS = 5 * 60 * 1000
ESTIM_MIN_SAMPLES = 12
ESTIM_TEXT_RATE_MIN = 0.5
ESTIM_SAVE_PERIOD_MS = 3600 * 1000
SESSION_COOKIE_NAME = "frisquet_auth"
SESSION_TTL_MS = 12 * 3600 * 1000
MAX_SESSIONS = 4
PASSWORD_MAX_LEN = 64
DEFAULT_WEB_PASSWORD = "pwd"
# Serveur HTTP non bloquant à une seule connexion cliente et un seul
# émetteur de réponse à la fois : les tampons lwIP restent bornés même avec
# un client WAN lent, sans jamais bloquer la boucle principale ni le WDT.
HTTP_MAX_CLIENTS = 1
HTTP_READ_TIMEOUT_MS = 800
HTTP_RESPONSE_MAX_MS = 10000
HTTP_WRITE_STALL_MS = 2000
HTTP_LINGER_MS = 4000
HTTP_CHUNK = 512
HTTP_STREAM_CHUNK = 300
# Une seule écriture réseau toutes les N ms : évite de remplir la file TX de
# lwIP avec des pbufs qui affameraient le tas IDF et bloqueraient la pile WiFi.
HTTP_SEND_PACE_MS = 10
# En-têtes lus en flux, ligne par ligne : seuls la ligne de requête et les
# quelques en-têtes utiles sont conservés (avec des tailles bornées). Les
# autres en-têtes (User-Agent, sec-ch-ua, etc.) sont parcourus puis ignorés
# jusqu'à la ligne vide de fin d'en-tête, sans être stockés en mémoire.
HTTP_MAX_HEAD = 32768          # total d'octets d'en-têtes parcourus
HTTP_MAX_LINE = 4096           # préfixe conservé d'une ligne (requête/en-tête)
HTTP_MAX_COOKIE = 2048         # valeur Cookie conservée
HTTP_MAX_HEADER_VALUE = 128    # autres en-têtes utiles (gzip, CL, Ajax)
HTTP_MAX_BODY = 4096
# Déclenche le GC avant que le tas MicroPython ne s'étende dans le tas IDF
# utilisé par WiFi/lwIP.
GC_THRESHOLD_BYTES = 8000

# Découverte automatique par mDNS : http://frisquet-ers-control.local/
MDNS_HOSTNAME = "frisquet-ers-control"
MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
MDNS_TTL = 120
# Sur ESP32 MicroPython, le répondeur mDNS est intégré (port 5353 déjà occupé) :
# on utilise network.hostname() au lieu du répondeur maison.
USE_CUSTOM_MDNS = False

# LED intégrée ESP32 : GPIO22 sur cette carte, active à l'état bas.
# Mettre LED_ACTIVE_LOW = False si la LED de votre carte est active à l'état haut.
LED_PIN = 22
LED_ACTIVE_LOW = True
LED_ON = 0 if LED_ACTIVE_LOW else 1
LED_OFF = 1 if LED_ACTIVE_LOW else 0
LED_ON_MS = 200

# Commande chaudière depuis la page web : batterie toujours OK (0).
ERS_BATTERY = 0
ERS_COMMAND_INTERVAL_US = 30000000  # 30 s entre débuts des 2 groupes
# Par défaut le WiFi reste actif pendant l'émission (RMT n'est pas perturbé).
# Mettre True pour couper le WiFi uniquement pendant chaque groupe.
ERS_CUT_WIFI_DURING_TX = False
AUTO_REPEAT_PERIOD_MS = CONTROL_PERIOD_MS
MODE_NAMES = {0: "ECO", 3: "CONFORT", 4: "HORS GEL"}
MODE_KEYS = {0: "eco", 3: "confort", 4: "hors_gel"}
AUTO_MODES = (0, 3, 4)
OPERATING_MODES = ("stop", "manual", "auto", "day_night")

# --- État global du capteur / page web ---
valid_count = 0          # compteur 16 bits : 0..65535
last_temp = None
last_hum = None
last_press = None
last_error = "en attente MQTT"
last_read_utc = "--"     # heure UTC de la dernière lecture valide
last_int_ms = None       # ticks_ms de la dernière mesure intérieure valide
ntp_synced = False
mqtt_event_pending = False  # clignotement LED sur mesure MQTT valide

# Environnement extérieur (topic tele/WIND/SENSOR)
ext_temp = None
ext_hum = None
ext_dew = None
ext_temp_unit = "C"
ext_last_read_utc = "--"
last_ext_ms = None       # ticks_ms de la dernière mesure extérieure valide
wind_speed_act = None
wind_speed_avg = None
wind_speed_max = None
wind_dir_card = None
wind_dir_deg = None
wind_speed_unit = "m/s"

# --- Configuration persistée (pilotage / régulation) ---
# control_mode : "stop" (arrêt), "manual" (manuel), "auto" (régulation MPC
# consigne unique) ou "day_night" (régulation MPC jour/nuit).
control_mode = "auto"
auto_mode = 0            # mode de commande auto : 0=ECO, 3=CONFORT, 4=HORS GEL
# Mode Jour/Nuit : consignes, heures UTC de changement, rampe de montée
# centrée sur le passage nuit→jour ; passage jour→nuit direct (sans rampe).
dn_day_setpoint_c = 20.0
dn_night_setpoint_c = 17.0
dn_day_start_min = 7 * 60    # passage nuit -> jour (07:00 UTC)
dn_night_start_min = 22 * 60  # passage jour -> nuit (22:00 UTC)
dn_transition_h = 3.0
dn_steps = 4
web_password = DEFAULT_WEB_PASSWORD
sessions = {}
session_seq = 0
hyst_enabled = 1
hyst_delta_c = 0.2
hyst_min_on_min = 10
hyst_min_off_min = 10
hyst_min_cmd_pct = 10
text_trend_window_h = 2.0
last_text_slope_c_per_h = 0.0
circulator_on = None
circulator_last_switch_ms = None
auto_setpoint_c = 18.0   # consigne température intérieure demandée (°C)
max_cmd_pct = 100        # commande maximale paramétrable (%)
manual_mode = 0          # 0=ECO, 3=CONFORT, 4=HORS GEL
manual_setpoint = 0      # consigne manuelle (%)
has_manual_command = False
config_loaded = False
config_msg = ""
auto_msg = ""
failsafe_active = False
boot_ms = None
# --- Paramètres de sécurité ---
web_watchdog_enabled = 1     # 1=actif, 0=inactif
web_watchdog_hours = 24.0    # durée sans connexion web avant arrêt (h)
temp_stop_enabled = 1        # 1=actif, 0=inactif
temp_stop_c = 20.0           # seuil de température intérieure (°C)
web_last_seen_ms = None      # dernière requête web reçue
security_msg = ""
safety_status = "Aucune"
# --- Historique des démarrages ---
boot_log = []                # [[cause_code, epoch_s ou None], ...]
_boot_start_ticks_ms = None
_boot_log_index = None
_boot_log_stamped = None

# Paramètres MPC réglables (bornes), les tailles max de buffers, le pas de
# temps, la quantification capteur et la calibration actionneur sont figés.
# (nom, libellé, entier, défaut, min, max, pas)
MPC_FIELD_DEFS = (
    ("n_pred", "Horizon prédiction Np (pas)", True, 12, 1, 48, 1),
    ("n_ctrl", "Horizon commande Nu (pas)", True, 6, 1, 24, 1),
    ("delay_samples", "Retard d (pas)", True, 0, 0, 24, 1),
    ("tau_outdoor_h", "Constante extérieur (h)", False, 18.0, 4.0, 72.0, 0.5),
    ("pred_weight_base", "Base poids prédiction", False, 1.35, 1.0, 3.0, 0.01),
    ("pred_weight_gain", "Gain poids prédiction", False, 75.0, 1.0, 500.0, 1.0),
    ("cmd_weight_base", "Base poids commande", False, 0.8, 0.3, 1.0, 0.01),
    ("cmd_weight_gain", "Gain poids commande", False, 0.075, 0.001, 5.0, 0.001),
    ("level_weight", "Poids niveau commande", False, 0.005, 0.0, 0.5, 0.001),
)

# Paramètres thermiques propres à chaque mode de commande (0=ECO, 3=CONFORT,
# 4=HORS GEL). Même format que MPC_FIELD_DEFS.
MODE_MPC_FIELD_DEFS = (
    ("tau_heating_h", "Constante chauffage (h)", False, 2.0, 0.5, 12.0, 0.1),
    ("gain_heating", "Gain K_h", False, 0.35, 0.05, 0.95, 0.01),
    ("gain_outdoor", "Gain K_o", False, 0.65, 0.05, 0.95, 0.01),
)

# Paramètres du cyclage du circulateur et de la tendance Text.
EXTRA_FIELD_DEFS = (
    ("hyst_enabled", "Cyclage circulateur (1=actif, 0=inactif)", True, 1, 0, 1, 1),
    ("hyst_delta_c", "Demi-bande delta_T (deg C)", False, 0.2, 0.1, 2.0, 0.1),
    ("hyst_min_on_min", "Duree min de marche (min)", True, 10, 0, 120, 10),
    ("hyst_min_off_min", "Duree min d'arret (min)", True, 10, 0, 120, 10),
    ("hyst_min_cmd_pct", "Commande min active (%)", True, 10, 0, 50, 1),
    ("text_trend_window_h", "Fenetre tendance Text (h)", False, 2.0, 0.5, 6.0, 0.5),
)


def _new_mode_defaults():
    d = {}
    for field in MODE_MPC_FIELD_DEFS:
        d[field[0]] = field[3]
    return d


def _new_all_mode_params():
    out = {}
    for m in AUTO_MODES:
        out[m] = _new_mode_defaults()
    return out


mpc_mode_params = _new_all_mode_params()

# --- État de la commande ERS / régulation ---
cmd_status = "Aucune commande"
pending_group1 = None    # (mode, setpoint, source)
pending_group2 = None    # (mode, setpoint, deadline_us, source)
last_sent_setpoint = 0   # dernière consigne envoyée (%)
last_sent_mode = 0       # dernier mode envoyé (0=ECO, 3=CONFORT, 4=HORS GEL)
last_cmd_start_ms = None # T0 du 1er groupe de la dernière commande
next_periodic_ms = None  # prochaine commande logique périodique (10 min)
next_auto_ms = None      # auto-répétition manuelle (10 min)
last_manual_mode = None  # dernière commande manuelle (pour l'auto-répétition)
last_manual_setpoint = 0
mpc_status = "en attente"
MPCController = None
mpc = None
active_cmd_pct = None    # dernière commande logique appliquée (%) ou None
active_cmd_mode = None
last_auto_pct = None
last_auto_model = None

# Historique circulaire 3 h (30 s) : Tint, Text, commande %, Tchauffage
# théorique lié à la commande (sans plancher Tint)
# (alloué après l'initialisation WiFi pour préserver la mémoire du driver)
history_t = None
history_in = None
history_out = None
history_cmd = None
history_tw = None
history_head = 0
history_count = 0

# Estimation indicative des paramètres (moindres carrés accumulés, info only)
estim_heat = None
estim_text = None
estim_cache_heat = None
estim_cache_text = None
estim_cache_dirty = True
estim_next_ms = None
estim_last_save_ms = None
estim_prev_time_ms = None
estim_prev_tint = None
estim_prev_text = None
estim_prev_teau = None
estim_prev_cmd = None
estim_dirty = False


def is_valid_measure(temp_c, hum_pct, press_hpa):
    if temp_c is None or press_hpa is None:
        return False
    if temp_c < -40.0 or temp_c > 85.0:
        return False
    if press_hpa < 300.0 or press_hpa > 1100.0:
        return False
    if hum_pct is not None and (hum_pct < 0.0 or hum_pct > 100.0):
        return False
    return True


def _json_number(obj, keys):
    for key in keys:
        try:
            value = obj.get(key)
        except Exception:
            value = None
        if value is None:
            continue
        try:
            return float(value)
        except Exception:
            pass
    return None


def parse_sensor_payload(payload):
    "Extrait (temp, hum, press) d'un payload JSON Tasmota (BME280/BMP280)."
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "replace")
    try:
        data = json.loads(payload)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    candidates = []
    for key in ("BME280", "BMP280", "BME680", "AM2301", "SHT3X", "DHT22", "Sensor"):
        value = data.get(key)
        if isinstance(value, dict):
            candidates.append(value)
    candidates.append(data)
    for sub in candidates:
        temp = _json_number(sub, ("Temperature", "Temp", "temperature", "temp"))
        hum = _json_number(sub, ("Humidity", "Hum", "humidity", "hum"))
        press = _json_number(sub, ("Pressure", "Press", "pressure", "press"))
        if temp is not None and (hum is not None or press is not None):
            return temp, hum, press
    return None


def parse_outdoor_payload(payload):
    'Extrait température/humidité/vent du payload Tasmota de tele/WIND/SENSOR.'
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "replace")
    try:
        data = json.loads(payload)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None

    temp = hum = dew = None
    for key in ("SHT3X", "BME280", "BMP280", "AM2301", "DHT22", "Sensor"):
        sub = data.get(key)
        if isinstance(sub, dict):
            if temp is None:
                temp = _json_number(sub, ("Temperature", "Temp", "temperature", "temp"))
            if hum is None:
                hum = _json_number(sub, ("Humidity", "Hum", "humidity", "hum"))
            if dew is None:
                dew = _json_number(sub, ("DewPoint", "Dew", "dewpoint"))
    if temp is None:
        temp = _json_number(data, ("Temperature", "Temp", "temperature", "temp"))
    if hum is None:
        hum = _json_number(data, ("Humidity", "Hum", "humidity", "hum"))
    if dew is None:
        dew = _json_number(data, ("DewPoint", "Dew", "dewpoint"))

    speed_act = speed_avg = speed_max = None
    dir_card = dir_deg = None
    tx20 = data.get("TX20")
    if isinstance(tx20, dict):
        speed = tx20.get("Speed")
        if isinstance(speed, dict):
            speed_act = _json_number(speed, ("Act", "act", "Actual"))
            speed_avg = _json_number(speed, ("Avg", "avg"))
            speed_max = _json_number(speed, ("Max", "max"))
        direction = tx20.get("Dir")
        if isinstance(direction, dict):
            card = direction.get("Card")
            if card is not None:
                if isinstance(card, (bytes, bytearray)):
                    card = card.decode("utf-8", "replace")
                else:
                    card = str(card)
                dir_card = card
            dir_deg = _json_number(direction, ("Deg", "deg"))

    temp_unit = data.get("TempUnit")
    if not isinstance(temp_unit, str) or not temp_unit:
        temp_unit = None
    speed_unit = data.get("SpeedUnit")
    if not isinstance(speed_unit, str) or not speed_unit:
        speed_unit = None
    return (temp, hum, dew, speed_act, speed_avg, speed_max,
            dir_card, dir_deg, temp_unit, speed_unit)


def is_valid_outdoor(temp_c, hum_pct):
    if temp_c is None:
        return False
    if temp_c < -60.0 or temp_c > 60.0:
        return False
    if hum_pct is not None and (hum_pct < 0.0 or hum_pct > 100.0):
        return False
    return True


def on_mqtt_message(topic, msg):
    global valid_count, last_temp, last_hum, last_press, last_error
    global last_read_utc, mqtt_event_pending, last_int_ms, last_ext_ms
    global ext_temp, ext_hum, ext_dew, ext_temp_unit, ext_last_read_utc
    global wind_speed_act, wind_speed_avg, wind_speed_max
    global wind_dir_card, wind_dir_deg, wind_speed_unit

    if topic == MQTT_TOPIC_WIND_BYTES:
        parsed = parse_outdoor_payload(msg)
        if parsed is None:
            print("WIND INVALID", msg)
            return
        (et, eh, ed, wsa, wsavg, wsmax, card, deg, tunit, sunit) = parsed
        if not is_valid_outdoor(et, eh):
            print("ERR WIND INVALID", et, eh)
            return
        ext_temp = et
        last_ext_ms = time.ticks_ms()
        if eh is not None:
            ext_hum = eh
        if ed is not None:
            ext_dew = ed
        if wsa is not None:
            wind_speed_act = wsa
        if wsavg is not None:
            wind_speed_avg = wsavg
        if wsmax is not None:
            wind_speed_max = wsmax
        if card is not None:
            wind_dir_card = card
        if deg is not None:
            wind_dir_deg = deg
        if tunit is not None:
            ext_temp_unit = tunit
        if sunit is not None:
            wind_speed_unit = sunit
        if ntp_synced:
            ext_last_read_utc = utc_now_str()
        mqtt_event_pending = True
        eh_s = "--" if eh is None else "%.2f" % eh
        wsavg_s = "--" if wsavg is None else "%.2f" % wsavg
        wsmax_s = "--" if wsmax is None else "%.2f" % wsmax
        card_s = "--" if card is None else str(card)
        print("EXT TEMP=%.2f,HUM=%s,WIND_AVG=%s,WIND_MAX=%s,DIR=%s" % (
            et, eh_s, wsavg_s, wsmax_s, card_s))
        return

    if topic != MQTT_TOPIC_BYTES:
        return
    parsed = parse_sensor_payload(msg)
    if parsed is None:
        last_error = "payload MQTT invalide"
        print("MQTT INVALID", msg)
        return
    temp_c, hum_pct, press_hpa = parsed
    if not is_valid_measure(temp_c, hum_pct, press_hpa):
        last_error = "mesure MQTT invalide"
        print("ERR MQTT INVALID", temp_c, hum_pct, press_hpa)
        return
    valid_count = (valid_count + 1) & 0xFFFF
    last_temp = temp_c
    last_hum = hum_pct
    last_press = press_hpa
    last_error = None
    last_int_ms = time.ticks_ms()
    if ntp_synced:
        last_read_utc = utc_now_str()
    mqtt_event_pending = True
    if hum_pct is None:
        print("TEMP=%.2f,PRESS=%.2f" % (temp_c, press_hpa))
    else:
        print("TEMP=%.2f,HUM=%.2f,PRESS=%.2f" % (temp_c, hum_pct, press_hpa))


def connect_wifi(timeout_ms=15000):
    try:
        network.hostname(MDNS_HOSTNAME)
    except Exception as e:
        print("MDNS CFG ERR", e)
    ap = network.WLAN(network.AP_IF)
    ap.active(False)
    sta = network.WLAN(network.STA_IF)
    sta.active(True)
    try:
        # Latence WiFi réduite : désactive l'économie d'énergie du modem.
        sta.config(pm=0)
    except Exception as e:
        print("WIFI PM ERR", e)
    if not sta.isconnected():
        sta.connect(WIFI_SSID, WIFI_PASSWORD)
        t0 = time.ticks_ms()
        while not sta.isconnected():
            if time.ticks_diff(time.ticks_ms(), t0) > timeout_ms:
                break
            time.sleep_ms(100)
    if sta.isconnected():
        ip = sta.ifconfig()[0]
        print("WIFI OK", ip)
        if not USE_CUSTOM_MDNS:
            print("MDNS OK http://%s.local/ (natif)" % MDNS_HOSTNAME)
        return sta
    print("WIFI FAIL")
    return sta


def utc_now_str():
    t = time.gmtime()
    return "%04d-%02d-%02d %02d:%02d:%02d" % (t[0], t[1], t[2], t[3], t[4], t[5])


def sync_ntp():
    try:
        ntptime.host = "pool.ntp.org"
        try:
            ntptime.timeout = 2
        except Exception:
            pass
        ntptime.settime()
        return True
    except Exception as e:
        print("NTP ERR", e)
        return False


def _mqtt_ping_nonblocking(client):
    'Envoie PINGREQ sans jamais bloquer la boucle principale.'
    try:
        sock = getattr(client, "sock", None)
        if sock is None:
            return False
        sock.setblocking(False)
        written = sock.write(b"\xc0\x00")
        return written == 2
    except OSError as e:
        err = e.args[0] if e.args else 0
        if err == 11:  # EAGAIN
            return False
        raise


def indoor_sensor_ok(now_ms):
    if last_temp is None or last_int_ms is None:
        return False
    age = time.ticks_diff(now_ms, last_int_ms)
    return age <= INDOOR_STALE_MS


def outdoor_sensor_ok(now_ms):
    if ext_temp is None or last_ext_ms is None:
        return False
    age = time.ticks_diff(now_ms, last_ext_ms)
    return age <= OUTDOOR_STALE_MS


def indoor_sensor_lost(now_ms):
    if last_int_ms is not None:
        return time.ticks_diff(now_ms, last_int_ms) > INDOOR_STALE_MS
    if boot_ms is not None:
        return time.ticks_diff(now_ms, boot_ms) > INDOOR_STALE_MS
    return False


def record_history_sample(now_ms):
    global history_head, history_count
    history_t[history_head] = now_ms
    history_in[history_head] = (
        TEMP_SENTINEL if last_temp is None else int(round(last_temp * 100))
    )
    history_out[history_head] = (
        TEMP_SENTINEL if ext_temp is None else int(round(ext_temp * 100))
    )
    pct = active_cmd_pct
    if pct is None:
        history_cmd[history_head] = CMD_SENTINEL
        history_tw[history_head] = TEMP_SENTINEL
    else:
        history_cmd[history_head] = int(pct)
        # Tchauffage théorique lié à la commande en % (identique au bandeau),
        # sans plancher Tint : (u + 41) / 1,9, y compris à 0 %.
        tw = (float(pct) + mpc.water_offset_c) / mpc.water_gain
        history_tw[history_head] = int(round(tw * 100))
    history_head = (history_head + 1) % HISTORY_MAX_SAMPLES
    if history_count < HISTORY_MAX_SAMPLES:
        history_count += 1


def estimate_text_slope_c_per_h(now_ms, window_ms):
    "Pente linéaire de Text (°C/h) sur les mesures de l'historique récent."
    if history_t is None or history_out is None or history_count < 3:
        return 0.0
    start = (history_head - history_count) % HISTORY_MAX_SAMPLES
    n = 0
    st = 0.0
    sy = 0.0
    stt = 0.0
    sty = 0.0
    for k in range(history_count):
        idx = (start + k) % HISTORY_MAX_SAMPLES
        age_ms = time.ticks_diff(now_ms, history_t[idx])
        if age_ms < 0 or age_ms > window_ms:
            continue
        raw = history_out[idx]
        if raw == TEMP_SENTINEL:
            continue
        t_s = -age_ms / 1000.0
        y = raw / 100.0
        n += 1
        st += t_s
        sy += y
        stt += t_s * t_s
        sty += t_s * y
    if n < 3:
        return 0.0
    denom = n * stt - st * st
    if denom <= 1e-6:
        return 0.0
    slope_c_s = (n * sty - st * sy) / denom
    return slope_c_s * 3600.0


def _estim_new_stats():
    return {"n": 0, "xtx": [0.0] * 16, "xty": [0.0] * 4, "yty": 0.0}


def init_estimator():
    global estim_heat, estim_text, estim_cache_heat, estim_cache_text
    global estim_cache_dirty, estim_next_ms, estim_last_save_ms
    global estim_prev_time_ms, estim_prev_tint, estim_prev_text
    global estim_prev_teau, estim_prev_cmd, estim_dirty
    estim_heat = _estim_new_stats()
    estim_text = _estim_new_stats()
    estim_cache_heat = None
    estim_cache_text = None
    estim_cache_dirty = True
    estim_next_ms = None
    estim_last_save_ms = time.ticks_ms()
    estim_prev_time_ms = None
    estim_prev_tint = None
    estim_prev_text = None
    estim_prev_teau = None
    estim_prev_cmd = None
    estim_dirty = False
    try:
        with open(ESTIM_PATH, "r") as fh:
            data = json.loads(fh.read())
        if isinstance(data, dict):
            for key, st in (("heat", estim_heat), ("text", estim_text)):
                raw = data.get(key)
                if not isinstance(raw, dict):
                    continue
                try:
                    n = int(raw.get("n", 0))
                    xtx = raw.get("xtx")
                    xty = raw.get("xty")
                    yty = float(raw.get("yty", 0.0))
                    if (n >= 0 and isinstance(xtx, list) and len(xtx) == 16 and
                            isinstance(xty, list) and len(xty) == 4):
                        st["n"] = n
                        for i in range(16):
                            st["xtx"][i] = float(xtx[i])
                        for i in range(4):
                            st["xty"][i] = float(xty[i])
                        st["yty"] = yty
                except Exception:
                    st["n"] = 0
                    st["xtx"] = [0.0] * 16
                    st["xty"] = [0.0] * 4
                    st["yty"] = 0.0
    except Exception:
        pass


def _estim_save():
    global estim_dirty, estim_last_save_ms
    try:
        data = {"heat": estim_heat, "text": estim_text}
        with open(ESTIM_PATH, "w") as fh:
            fh.write(json.dumps(data))
        estim_dirty = False
    except Exception as e:
        print("ESTIM SAVE ERR", e)
    estim_last_save_ms = time.ticks_ms()


def _stats_add(st, x, y):
    st["n"] += 1
    xtx = st["xtx"]
    xty = st["xty"]
    for i in range(4):
        xi = x[i]
        xty[i] += xi * y
        base = i * 4
        for j in range(4):
            xtx[base + j] += xi * x[j]
    st["yty"] += y * y


def _stats_estimate(st, kind):
    if st is None:
        return None
    n = st["n"]
    if n < ESTIM_MIN_SAMPLES:
        return None
    xtx = st["xtx"]
    xty = st["xty"]
    M = []
    for i in range(4):
        row = [0.0] * 8
        base = i * 4
        for j in range(4):
            row[j] = xtx[base + j]
        row[4 + i] = 1.0
        M.append(row)
    for col in range(4):
        piv = col
        best = abs(M[col][col])
        for r in range(col + 1, 4):
            v = abs(M[r][col])
            if v > best:
                best = v
                piv = r
        if best < 1e-12:
            return None
        if piv != col:
            tmp = M[col]
            M[col] = M[piv]
            M[piv] = tmp
        inv_p = 1.0 / M[col][col]
        for j in range(8):
            M[col][j] *= inv_p
        for r in range(4):
            if r == col:
                continue
            f = M[r][col]
            if f != 0.0:
                for j in range(8):
                    M[r][j] -= f * M[col][j]
    theta = [0.0, 0.0, 0.0, 0.0]
    for i in range(4):
        total = 0.0
        for j in range(4):
            total += M[i][4 + j] * xty[j]
        theta[i] = total
    ss = 0.0
    for i in range(4):
        ss += theta[i] * xty[i]
    sse = st["yty"] - ss
    if sse < 0.0:
        sse = 0.0
    dof = n - 4
    if dof <= 0:
        return None
    sigma2 = sse / dof
    var_a = sigma2 * M[0][4]
    var_b = sigma2 * M[1][5]
    cov_ab = sigma2 * M[0][5]
    if var_a < 0.0:
        var_a = 0.0
    if var_b < 0.0:
        var_b = 0.0
    a = theta[0]
    b = theta[1]
    if a <= 0.000001 or a >= 0.999999:
        return None
    loga = math.log(a)
    dt_h = ESTIM_SAMPLE_MS / 3600000.0
    tau = -dt_h / loga
    if tau != tau or tau <= 0.02 or tau > 500.0:
        return None
    denom = 1.0 - a
    gain = b / denom
    if gain != gain or abs(gain) > 10.0:
        return None
    sigma_a = math.sqrt(var_a)
    sigma_b = math.sqrt(var_b)
    dtau_da = dt_h / (a * loga * loga)
    tau_sigma = abs(dtau_da) * sigma_a
    dg_db = 1.0 / denom
    dg_da = b / (denom * denom)
    var_g = (dg_db * dg_db * var_b +
             dg_da * dg_da * var_a +
             2.0 * dg_da * dg_db * cov_ab)
    if var_g < 0.0:
        var_g = 0.0
    gain_sigma = math.sqrt(var_g)
    if (tau_sigma != tau_sigma or gain_sigma != gain_sigma or
            abs(tau_sigma) > 1e20 or abs(gain_sigma) > 1e20):
        return None
    return (tau, tau_sigma, gain, gain_sigma)


def update_estimator(now_ms):
    global estim_next_ms, estim_prev_time_ms, estim_prev_tint
    global estim_prev_text, estim_prev_teau, estim_prev_cmd
    global estim_dirty, estim_cache_dirty
    if estim_heat is None or estim_text is None:
        init_estimator()
    if estim_next_ms is None:
        estim_next_ms = time.ticks_add(now_ms, ESTIM_SAMPLE_MS)
    if (estim_dirty and estim_last_save_ms is not None and
            time.ticks_diff(now_ms, estim_last_save_ms) >= ESTIM_SAVE_PERIOD_MS):
        _estim_save()
    if time.ticks_diff(now_ms, estim_next_ms) < 0:
        return
    next_ms = time.ticks_add(estim_next_ms, ESTIM_SAMPLE_MS)
    if time.ticks_diff(now_ms, next_ms) >= 0:
        next_ms = time.ticks_add(now_ms, ESTIM_SAMPLE_MS)
    estim_next_ms = next_ms
    if (last_temp is None or ext_temp is None or
            not indoor_sensor_ok(now_ms) or not outdoor_sensor_ok(now_ms)):
        estim_prev_time_ms = None
        return
    tint = float(last_temp)
    text = float(ext_temp)
    u_pct = active_cmd_pct
    if u_pct is None:
        u_pct = 0.0
    try:
        teau = float(mpc.effective_water_temp(u_pct, tint))
    except Exception:
        teau = tint
    if estim_prev_time_ms is not None and estim_prev_tint is not None:
        dt_s = time.ticks_diff(now_ms, estim_prev_time_ms) / 1000.0
        max_dt = (ESTIM_SAMPLE_MS / 1000.0) * 2.5
        if dt_s > 0.0 and dt_s <= max_dt:
            y = (tint - 20.0) / 10.0
            p_tint = (estim_prev_tint - 20.0) / 10.0
            p_teau = (estim_prev_teau - 20.0) / 10.0
            p_text = (estim_prev_text - 20.0) / 10.0
            if estim_prev_cmd is not None and float(estim_prev_cmd) > 10.0:
                _stats_add(estim_heat, [p_tint, p_teau, p_text, 1.0], y)
                estim_dirty = True
                estim_cache_dirty = True
            rate = abs(text - estim_prev_text) / dt_s * 3600.0
            if rate >= ESTIM_TEXT_RATE_MIN:
                _stats_add(estim_text, [p_tint, p_text, p_teau, 1.0], y)
                estim_dirty = True
                estim_cache_dirty = True
    estim_prev_time_ms = now_ms
    estim_prev_tint = tint
    estim_prev_text = text
    estim_prev_teau = teau
    estim_prev_cmd = float(u_pct)


def _estim_item_json(st, est):
    n = 0
    if st is not None:
        try:
            n = int(st.get("n", 0))
        except Exception:
            n = 0
    if est is None:
        return '{"n":%d,"ready":false}' % n
    return ('{"n":%d,"ready":true,"tau":%.4f,"tau_sigma":%.4f,'
            '"gain":%.6f,"gain_sigma":%.6f}') % (
        n, est[0], est[1], est[2], est[3])


def _estim_json():
    global estim_cache_heat, estim_cache_text, estim_cache_dirty
    if estim_heat is None or estim_text is None:
        init_estimator()
    if estim_cache_dirty:
        estim_cache_heat = _stats_estimate(estim_heat, "heat")
        estim_cache_text = _stats_estimate(estim_text, "text")
        estim_cache_dirty = False
    return '{"heat":%s,"text":%s}' % (
        _estim_item_json(estim_heat, estim_cache_heat),
        _estim_item_json(estim_text, estim_cache_text))


def init_runtime():
    "Charge le MPC et alloue l'historique après l'init WiFi."
    global MPCController, mpc, history_t, history_in, history_out
    global history_cmd, history_tw, history_head, history_count
    if MPCController is None:
        from control import MPCController as _MPC
        MPCController = _MPC
    if mpc is None:
        mpc = MPCController()
    if history_t is None:
        history_t = array.array('i', [0] * HISTORY_MAX_SAMPLES)
        history_in = array.array('h', [TEMP_SENTINEL] * HISTORY_MAX_SAMPLES)
        history_out = array.array('h', [TEMP_SENTINEL] * HISTORY_MAX_SAMPLES)
        history_cmd = array.array('h', [CMD_SENTINEL] * HISTORY_MAX_SAMPLES)
        history_tw = array.array('h', [TEMP_SENTINEL] * HISTORY_MAX_SAMPLES)
        history_head = 0
        history_count = 0
    if estim_heat is None:
        init_estimator()


def reset_mpc_runtime():
    "Réinitialise l'observateur MPC et la ligne de retard d'eau."
    global mpc_status
    if mpc is None:
        return
    now_ms = time.ticks_ms()
    tint = last_temp
    if active_cmd_pct is not None:
        u_pct = active_cmd_pct
    else:
        u_pct = last_sent_setpoint
    if tint is not None:
        tw = mpc.water_from_pct(u_pct, tint)
        if tw is None:
            tw = float(tint)
        mpc.reset_water_history(tw)
        if outdoor_sensor_ok(now_ms):
            mpc.reset_observer(tint, ext_temp)
        else:
            mpc.reset_observer(tint, None)
    else:
        tw = mpc.water_from_pct(30.0, None)
        if tw is None:
            tw = 30.0
        mpc.reset_water_history(tw)
        mpc.reset_observer()


def _mpc_defaults():
    out = {}
    for field in MPC_FIELD_DEFS:
        out[field[0]] = field[3]
    return out


def _clamp(value, lo, hi):
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value


def _mpc_values_from_current():
    vals = {}
    for field in MPC_FIELD_DEFS:
        name = field[0]
        val = getattr(mpc, name)
        vals[name] = int(val) if field[2] else float(val)
    return vals


def _copy_mode_params():
    out = {}
    for m in AUTO_MODES:
        src = mpc_mode_params.get(m) if isinstance(mpc_mode_params, dict) else None
        dest = _new_mode_defaults()
        if isinstance(src, dict):
            for field in MODE_MPC_FIELD_DEFS:
                name = field[0]
                if name in src:
                    try:
                        v = float(src[name])
                        dest[name] = _clamp(v, field[4], field[5])
                    except Exception:
                        pass
        out[m] = dest
    return out


def _build_mpc(vals, mode_vals):
    kwargs = {}
    for field in MPC_FIELD_DEFS:
        name = field[0]
        val = vals[name]
        kwargs[name] = int(val) if field[2] else float(val)
    for field in MODE_MPC_FIELD_DEFS:
        kwargs[field[0]] = float(mode_vals[field[0]])
    return MPCController(**kwargs)


def _get_extra_params():
    return {
        "hyst_enabled": int(1 if hyst_enabled else 0),
        "hyst_delta_c": float(hyst_delta_c),
        "hyst_min_on_min": int(hyst_min_on_min),
        "hyst_min_off_min": int(hyst_min_off_min),
        "hyst_min_cmd_pct": int(hyst_min_cmd_pct),
        "text_trend_window_h": float(text_trend_window_h),
    }


def _reset_circulator_state():
    global circulator_on, circulator_last_switch_ms
    circulator_on = None
    circulator_last_switch_ms = None


def _fmt_hm(minutes):
    minutes = int(minutes) % 1440
    return "%02d:%02d" % (minutes // 60, minutes % 60)


def _parse_hm(value):
    if value is None:
        return None
    try:
        s = str(value).strip()
    except Exception:
        return None
    if ":" not in s:
        return None
    parts = s.split(":")
    if len(parts) != 2:
        return None
    try:
        h = int(parts[0])
        m = int(parts[1])
    except Exception:
        return None
    if h < 0 or h > 23 or m < 0 or m > 59:
        return None
    return h * 60 + m


def _dn_defaults():
    return {
        "day_setpoint": 20.0,
        "night_setpoint": 17.0,
        "day_start_min": 7 * 60,
        "night_start_min": 22 * 60,
        "transition_h": 3.0,
        "steps": 4,
    }


def _dn_snapshot():
    return {
        "day_setpoint": float(dn_day_setpoint_c),
        "night_setpoint": float(dn_night_setpoint_c),
        "day_start_min": int(dn_day_start_min),
        "night_start_min": int(dn_night_start_min),
        "transition_h": float(dn_transition_h),
        "steps": int(dn_steps),
    }


def _set_dn_config(dn):
    global dn_day_setpoint_c, dn_night_setpoint_c
    global dn_day_start_min, dn_night_start_min, dn_transition_h, dn_steps
    dn_day_setpoint_c = float(dn["day_setpoint"])
    dn_night_setpoint_c = float(dn["night_setpoint"])
    dn_day_start_min = int(dn["day_start_min"])
    dn_night_start_min = int(dn["night_start_min"])
    dn_transition_h = float(dn["transition_h"])
    dn_steps = int(dn["steps"])


def _dn_max_transition_h(day_min, night_min):
    if day_min == night_min:
        return 0.0
    gap = (night_min - day_min) % 1440
    if gap == 0:
        return 0.0
    max_h = 2.0 * min(gap, 1440 - gap) / 60.0
    if max_h > 12.0:
        max_h = 12.0
    return max_h


def _dn_schedule_valid(day_min, night_min, transition_h):
    if day_min == night_min:
        return False
    gap = (night_min - day_min) % 1440
    if gap == 0:
        return False
    return transition_h <= 2.0 * min(gap, 1440 - gap) / 60.0 + 1e-9


def day_night_setpoint_for(now_sec):
    """Consigne Jour/Nuit à un instant donné (secondes depuis minuit UTC).

    La montée nuit→jour de durée D est centrée sur l'heure de changement ;
    elle comporte N pas de durée D/N, à pente constante (escalier régulier).
    Le passage jour→nuit est direct (sans rampe) : le chauffage est coupé et
    l'inertie thermique du logement assure la descente progressive.
    Retourne (consigne_°C, phase).
    """
    try:
        now_sec = int(now_sec) % 86400
    except Exception:
        now_sec = 0
    day_s = int(dn_day_start_min) * 60
    night_s = int(dn_night_start_min) * 60
    dur_s = float(dn_transition_h) * 3600.0
    half = dur_s / 2.0
    n_steps = int(dn_steps)
    if n_steps < 1:
        n_steps = 1
    day_sp = float(dn_day_setpoint_c)
    night_sp = float(dn_night_setpoint_c)

    d_day = (now_sec - day_s) % 86400
    if d_day >= 43200:
        d_day -= 86400
    in_day = dur_s > 0 and (-half <= d_day < half)
    if in_day:
        progress = (d_day + half) / dur_s
        idx = int(progress * n_steps)
        if idx < 0:
            idx = 0
        if idx >= n_steps:
            idx = n_steps - 1
        sp = night_sp + (day_sp - night_sp) * idx / float(n_steps)
        return sp, "transition nuit\u2192jour"
    if day_s < night_s:
        is_day = day_s <= now_sec < night_s
    else:
        is_day = now_sec >= day_s or now_sec < night_s
    if is_day:
        return day_sp, "jour"
    return night_sp, "nuit"


def current_day_night():
    tm = time.gmtime()
    sec = int(tm[3]) * 3600 + int(tm[4]) * 60 + int(tm[5])
    return day_night_setpoint_for(sec)


def save_config():
    # Écriture incrémentale : évite de construire simultanément les dicts et
    # la grosse chaîne JSON complète, ce qui pouvait déclencher une extension
    # du tas MicroPython vers le tas IDF (WiFi/lwIP) sur un tas fragmenté.
    try:
        with open(CONFIG_PATH, "w") as fh:
            w = fh.write
            w('{"control_mode":')
            w(_json_str(control_mode))
            w(',"web_password":')
            w(_json_str(web_password))
            w(',"auto_mode":%d' % int(auto_mode))
            w(',"auto_setpoint_c":%s' % str(float(auto_setpoint_c)))
            w(',"max_cmd_pct":%d' % int(max_cmd_pct))
            w(',"manual_mode":%d' % int(manual_mode))
            w(',"manual_setpoint":%d' % int(manual_setpoint))
            w(',"has_manual_command":')
            w("true" if has_manual_command else "false")
            w(',"dn_day_setpoint":%s' % str(float(dn_day_setpoint_c)))
            w(',"dn_night_setpoint":%s' % str(float(dn_night_setpoint_c)))
            w(',"dn_day_start":')
            w(_json_str(_fmt_hm(dn_day_start_min)))
            w(',"dn_night_start":')
            w(_json_str(_fmt_hm(dn_night_start_min)))
            w(',"dn_transition_h":%s' % str(float(dn_transition_h)))
            w(',"dn_steps":%d' % int(dn_steps))
            w(',"web_watchdog_enabled":%d' % int(1 if web_watchdog_enabled else 0))
            w(',"web_watchdog_hours":%s' % str(float(web_watchdog_hours)))
            w(',"temp_stop_enabled":%d' % int(1 if temp_stop_enabled else 0))
            w(',"temp_stop_c":%s' % str(float(temp_stop_c)))
            w(',"mpc":{')
            first = True
            for field in MPC_FIELD_DEFS:
                name = field[0]
                if not first:
                    w(",")
                first = False
                if field[2]:
                    w('"%s":%d' % (name, int(getattr(mpc, name))))
                else:
                    w('"%s":%s' % (name, str(float(getattr(mpc, name)))))
            w('},"mpc_modes":{')
            first = True
            for m in AUTO_MODES:
                if not first:
                    w(",")
                first = False
                src = mpc_mode_params.get(m) if isinstance(mpc_mode_params, dict) else None
                if not isinstance(src, dict):
                    src = _new_mode_defaults()
                w('"%s":{' % MODE_KEYS[m])
                firstf = True
                for field in MODE_MPC_FIELD_DEFS:
                    name = field[0]
                    if not firstf:
                        w(",")
                    firstf = False
                    try:
                        val = float(src.get(name, field[3]))
                    except Exception:
                        val = float(field[3])
                    w('"%s":%s' % (name, str(val)))
                w("}")
            w("}")
            hyst = _get_extra_params()
            for field in EXTRA_FIELD_DEFS:
                name = field[0]
                val = hyst[name]
                if field[2]:
                    w(',"%s":%d' % (name, int(val)))
                else:
                    w(',"%s":%s' % (name, str(float(val))))
            w("}")
    except Exception as e:
        print("CONFIG SAVE ERR", e)

def load_config():
    global control_mode, auto_mode, auto_setpoint_c, max_cmd_pct, manual_mode
    global manual_setpoint, has_manual_command, mpc, mpc_mode_params
    global config_loaded, web_password
    global hyst_enabled, hyst_delta_c, hyst_min_on_min
    global hyst_min_off_min, hyst_min_cmd_pct, text_trend_window_h
    global web_watchdog_enabled, web_watchdog_hours
    global temp_stop_enabled, temp_stop_c
    cfg = {}
    try:
        with open(CONFIG_PATH, "r") as fh:
            parsed = json.loads(fh.read())
        if isinstance(parsed, dict):
            cfg = parsed
    except Exception:
        cfg = {}

    raw_control_mode = cfg.get("control_mode")
    if raw_control_mode in OPERATING_MODES:
        control_mode = raw_control_mode
    elif raw_control_mode == "manual":
        control_mode = "manual"
    else:
        control_mode = "auto"
    try:
        raw_pw = cfg.get("web_password")
    except Exception:
        raw_pw = None
    if isinstance(raw_pw, str) and 1 <= len(raw_pw) <= PASSWORD_MAX_LEN:
        web_password = raw_pw
    else:
        web_password = DEFAULT_WEB_PASSWORD
    try:
        auto_mode = int(cfg.get("auto_mode", 0))
    except Exception:
        auto_mode = 0
    if auto_mode not in AUTO_MODES:
        auto_mode = 0
    try:
        auto_setpoint_c = _clamp(float(cfg.get("auto_setpoint_c", 18.0)),
                                 5.0, 30.0)
    except Exception:
        auto_setpoint_c = 18.0
    try:
        max_cmd_pct = int(_clamp(int(cfg.get("max_cmd_pct", 100)), 0, 100))
    except Exception:
        max_cmd_pct = 100
    try:
        manual_mode = int(cfg.get("manual_mode", 0))
    except Exception:
        manual_mode = 0
    if manual_mode not in (0, 3, 4):
        manual_mode = 0
    try:
        manual_setpoint = int(_clamp(int(cfg.get("manual_setpoint", 0)),
                                     0, 100))
    except Exception:
        manual_setpoint = 0
    has_manual_command = bool(cfg.get("has_manual_command", False))

    new_hyst = {}
    for field in EXTRA_FIELD_DEFS:
        name, label, is_int, default, lo, hi, step = field
        raw = cfg.get(name, default)
        try:
            if is_int:
                v = int(raw)
            else:
                v = float(raw)
        except Exception:
            v = default
        v = _clamp(v, lo, hi)
        if name == "hyst_enabled":
            v = 1 if v else 0
        new_hyst[name] = int(v) if is_int else float(v)
    hyst_enabled = new_hyst["hyst_enabled"]
    hyst_delta_c = new_hyst["hyst_delta_c"]
    hyst_min_on_min = new_hyst["hyst_min_on_min"]
    hyst_min_off_min = new_hyst["hyst_min_off_min"]
    hyst_min_cmd_pct = new_hyst["hyst_min_cmd_pct"]
    text_trend_window_h = new_hyst["text_trend_window_h"]

    try:
        web_watchdog_enabled = 1 if int(cfg.get("web_watchdog_enabled", 1)) else 0
    except Exception:
        web_watchdog_enabled = 1
    try:
        web_watchdog_hours = _clamp(
            float(cfg.get("web_watchdog_hours", 24.0)), 1.0, 720.0)
    except Exception:
        web_watchdog_hours = 24.0
    try:
        temp_stop_enabled = 1 if int(cfg.get("temp_stop_enabled", 1)) else 0
    except Exception:
        temp_stop_enabled = 1
    try:
        temp_stop_c = _clamp(
            float(cfg.get("temp_stop_c", 20.0)), 5.0, 40.0)
    except Exception:
        temp_stop_c = 20.0

    dn = _dn_defaults()
    try:
        dn["day_setpoint"] = _clamp(
            float(cfg.get("dn_day_setpoint", dn["day_setpoint"])), 5.0, 30.0)
    except Exception:
        pass
    try:
        dn["night_setpoint"] = _clamp(
            float(cfg.get("dn_night_setpoint", dn["night_setpoint"])), 5.0, 30.0)
    except Exception:
        pass
    day_hm = _parse_hm(cfg.get("dn_day_start"))
    if day_hm is not None:
        dn["day_start_min"] = day_hm
    night_hm = _parse_hm(cfg.get("dn_night_start"))
    if night_hm is not None:
        dn["night_start_min"] = night_hm
    try:
        dn["transition_h"] = _clamp(
            float(cfg.get("dn_transition_h", dn["transition_h"])), 0.5, 12.0)
    except Exception:
        pass
    try:
        dn["steps"] = int(_clamp(
            int(cfg.get("dn_steps", dn["steps"])), 1, 24))
    except Exception:
        pass
    if not _dn_schedule_valid(dn["day_start_min"], dn["night_start_min"],
                              dn["transition_h"]):
        dn = _dn_defaults()
    _set_dn_config(dn)

    vals = _mpc_defaults()
    raw_mpc = cfg.get("mpc")
    if not isinstance(raw_mpc, dict):
        raw_mpc = {}
    for field in MPC_FIELD_DEFS:
        name = field[0]
        if name not in raw_mpc:
            continue
        try:
            if field[2]:
                v = int(raw_mpc[name])
            else:
                v = float(raw_mpc[name])
        except Exception:
            continue
        lo = field[4]
        hi = field[5]
        if name == "n_ctrl":
            hi = min(hi, int(vals.get("n_pred", 12)))
        vals[name] = int(_clamp(v, lo, hi)) if field[2] else _clamp(v, lo, hi)
    if vals["n_ctrl"] > vals["n_pred"]:
        vals["n_ctrl"] = vals["n_pred"]

    # Migration de l'ancien format : les anciens champs thermiques globaux
    # deviennent les valeurs par défaut des 3 modes, puis sont surchargés par
    # "mpc_modes" s'il existe.
    legacy_mode = _new_mode_defaults()
    for field in MODE_MPC_FIELD_DEFS:
        name = field[0]
        if name not in raw_mpc:
            continue
        try:
            v = float(raw_mpc[name])
        except Exception:
            continue
        legacy_mode[name] = _clamp(v, field[4], field[5])

    raw_modes = cfg.get("mpc_modes")
    if not isinstance(raw_modes, dict):
        raw_modes = {}
    new_modes = {}
    for m in AUTO_MODES:
        mv = {}
        for field in MODE_MPC_FIELD_DEFS:
            mv[field[0]] = legacy_mode[field[0]]
        raw_m = raw_modes.get(MODE_KEYS[m])
        if isinstance(raw_m, dict):
            for field in MODE_MPC_FIELD_DEFS:
                name = field[0]
                if name not in raw_m:
                    continue
                try:
                    v = float(raw_m[name])
                except Exception:
                    continue
                mv[name] = _clamp(v, field[4], field[5])
        new_modes[m] = mv
    mpc_mode_params = new_modes
    mpc = _build_mpc(vals, mpc_mode_params[auto_mode])
    _reset_circulator_state()
    config_loaded = True


def _fmt2(value):
    return "--" if value is None else "%.2f" % value


def _temp_unit_text(unit):
    unit = unit or "C"
    if len(unit) == 1:
        return "\u00b0" + unit
    return unit


def _wind_dir_text():
    if wind_dir_card is None and wind_dir_deg is None:
        return "--"
    parts = []
    if wind_dir_card is not None:
        parts.append(str(wind_dir_card))
    if wind_dir_deg is not None:
        parts.append("%.1f\u00b0" % wind_dir_deg)
    return " ".join(parts)


def _status_text():
    if pending_group2 is not None:
        rem_us = time.ticks_diff(pending_group2[2], time.ticks_us())
        rem_s = (rem_us + 999999) // 1000000 if rem_us > 0 else 0
        return "%s (groupe 2 dans %d s)" % (cmd_status, rem_s)
    return cmd_status


def _elapsed_text():
    if last_cmd_start_ms is None:
        return "--"
    elapsed_ms = time.ticks_diff(time.ticks_ms(), last_cmd_start_ms)
    if elapsed_ms < 0:
        elapsed_ms = 0
    total_s = elapsed_ms // 1000
    return "%d min %02d s" % (total_s // 60, total_s % 60)


def _next_cmd_text(now_ms):
    if control_mode in ("auto", "day_night"):
        target = next_periodic_ms
    elif control_mode == "manual":
        target = next_auto_ms
    else:
        target = None
    if target is None:
        return "--"
    rem_ms = time.ticks_diff(target, now_ms)
    if rem_ms <= 0:
        return "imminente"
    rem_s = (rem_ms + 999) // 1000
    return "%d min %02d s" % (rem_s // 60, rem_s % 60)


def _model_text(model):
    if model == "reduced":
        return "Tint seul"
    if model == "full":
        return "complet"
    return str(model)


def _json_str(value):
    s = str(value)
    s = s.replace("\\", "\\\\").replace('"', '\\"')
    s = s.replace("\n", "\\n").replace("\r", "\\r")
    return '"' + s + '"'


def _mpc_params_stream():
    yield "{"
    first = True
    for field in MPC_FIELD_DEFS:
        name = field[0]
        if not first:
            yield ","
        first = False
        if field[2]:
            yield '"%s":%d' % (name, int(getattr(mpc, name)))
        else:
            yield '"%s":%s' % (name, str(float(getattr(mpc, name))))
    # Compatibilité : valeurs du mode auto actif sans suffixe.
    for field in MODE_MPC_FIELD_DEFS:
        name = field[0]
        yield ',"%s":%s' % (name, str(float(getattr(mpc, name))))
    for m in AUTO_MODES:
        suffix = MODE_KEYS[m]
        mv = mpc_mode_params.get(m) if isinstance(mpc_mode_params, dict) else None
        for field in MODE_MPC_FIELD_DEFS:
            name = field[0]
            val = field[3]
            if isinstance(mv, dict) and name in mv:
                try:
                    val = float(mv[name])
                except Exception:
                    pass
            yield ',"%s_%s":%s' % (name, suffix, str(float(val)))
    hyst = _get_extra_params()
    for field in EXTRA_FIELD_DEFS:
        name = field[0]
        val = hyst[name]
        if field[2]:
            yield ',"%s":%d' % (name, int(val))
        else:
            yield ',"%s":%s' % (name, str(float(val)))
    yield ',"dn_day_setpoint":%s' % str(float(dn_day_setpoint_c))
    yield ',"dn_night_setpoint":%s' % str(float(dn_night_setpoint_c))
    yield ',"dn_day_start":%s' % _json_str(_fmt_hm(dn_day_start_min))
    yield ',"dn_night_start":%s' % _json_str(_fmt_hm(dn_night_start_min))
    yield ',"dn_transition_h":%s' % str(float(dn_transition_h))
    yield ',"dn_steps":%d' % int(dn_steps)
    yield "}"

def _read_reset_cause():
    try:
        import machine
        if hasattr(machine, "reset_cause"):
            return machine.reset_cause()
    except Exception:
        pass
    return None


def _reset_cause_code(cause):
    if cause is None:
        return "UNKNOWN"
    try:
        import machine
        if cause == getattr(machine, "WDT_RESET", -999):
            return "WDT"
        if cause == getattr(machine, "PWRON_RESET", -999):
            return "PWRON"
        if cause == getattr(machine, "HARD_RESET", -999):
            return "HARD"
        if cause == getattr(machine, "SOFT_RESET", -999):
            return "SOFT"
        if cause == getattr(machine, "DEEPSLEEP_RESET", -999):
            return "DEEPSLEEP"
    except Exception:
        pass
    return "UNKNOWN"


def _boot_log_load():
    global boot_log
    boot_log = []
    try:
        with open(BOOT_LOG_PATH, "r") as fh:
            raw = json.loads(fh.read())
        if isinstance(raw, list):
            for item in raw[-BOOT_LOG_MAX:]:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    c = str(item[0])
                    t = item[1]
                    try:
                        t = int(t) if t is not None else None
                    except Exception:
                        t = None
                    boot_log.append([c, t])
    except Exception:
        boot_log = []


def _boot_log_save():
    try:
        with open(BOOT_LOG_PATH, "w") as fh:
            fh.write(json.dumps(boot_log))
    except Exception as e:
        print("BOOT LOG SAVE ERR", repr(e))


def _boot_log_record(ticks_ms, cause):
    global boot_log, _boot_start_ticks_ms, _boot_log_index, _boot_log_stamped
    _boot_log_load()
    code = _reset_cause_code(cause)
    _boot_start_ticks_ms = ticks_ms
    _boot_log_stamped = None
    boot_log.append([code, None])
    if len(boot_log) > BOOT_LOG_MAX:
        boot_log = boot_log[-BOOT_LOG_MAX:]
    _boot_log_index = len(boot_log) - 1
    _boot_log_save()
    print("BOOT", code)


def _boot_log_stamp():
    global boot_log, _boot_log_stamped
    if _boot_log_stamped is not None:
        return
    if _boot_start_ticks_ms is None or _boot_log_index is None:
        return
    try:
        now_ms = time.ticks_ms()
        # Calcul en entiers : les floats MicroPython ESP32 sont en simple
        # précision (arrondi de plusieurs secondes sur un timestamp epoch).
        elapsed_ms = time.ticks_diff(now_ms, _boot_start_ticks_ms)
        epoch_s = int(time.time()) - int(elapsed_ms) // 1000
        if 0 <= _boot_log_index < len(boot_log):
            boot_log[_boot_log_index][1] = epoch_s
        _boot_log_stamped = epoch_s
        _boot_log_save()
    except Exception as e:
        print("BOOT LOG TIME ERR", repr(e))


def _utc_str_from_epoch(epoch_s):
    if epoch_s is None:
        return None
    try:
        t = time.gmtime(int(epoch_s))
        return "%04d-%02d-%02d %02d:%02d:%02d" % (
            t[0], t[1], t[2], t[3], t[4], t[5])
    except Exception:
        return None


def _boot_log_stream():
    yield "["
    first = True
    for item in boot_log:
        if not first:
            yield ","
        first = False
        code = str(item[0]) if item and len(item) > 0 else "UNKNOWN"
        ts = _utc_str_from_epoch(item[1]) if item and len(item) > 1 else None
        yield '{"cause":%s,"time":%s}' % (
            _json_str(code), "null" if ts is None else _json_str(ts))
    yield "]"

def stream_data_json(is_admin=False, full=False):
    now_ms = time.ticks_ms()
    err = "Aucune" if last_error is None else last_error
    indoor_ok = indoor_sensor_ok(now_ms)
    outdoor_ok = outdoor_sensor_ok(now_ms)
    if active_cmd_pct is None:
        active_cmd_s = "null"
        active_tw_s = "null"
        active_tw_theory_s = "null"
    else:
        active_cmd_s = str(int(active_cmd_pct))
        tw = mpc.water_from_pct(active_cmd_pct, last_temp)
        active_tw_s = "null" if tw is None else "%.2f" % tw
        tw_th = (float(active_cmd_pct) + mpc.water_offset_c) / mpc.water_gain
        active_tw_theory_s = "%.2f" % tw_th
    if last_auto_pct is None:
        mpc_last_s = "null"
    else:
        mpc_last_s = str(int(last_auto_pct))
    model = last_auto_model if last_auto_model is not None else mpc.last_model
    indoor_s = "true" if indoor_ok else "false"
    outdoor_s = "true" if outdoor_ok else "false"
    admin_s = "true" if is_admin else "false"
    if (not hyst_enabled) or circulator_on is None:
        circulator_s = "null"
    elif circulator_on:
        circulator_s = "true"
    else:
        circulator_s = "false"
    dn_sp, dn_phase = current_day_night()
    if control_mode == "auto":
        eff_sp_s = "%.2f" % float(auto_setpoint_c)
    elif control_mode == "day_night":
        eff_sp_s = "%.2f" % dn_sp
    else:
        eff_sp_s = "null"
    # Génère le JSON par petits fragments : aucune grosse chaîne temporaire
    # n'est allouée, ce qui évite de déclencher l'extension du tas Python
    # vers le tas IDF (WiFi/lwIP) sur un tas GC fragmenté.
    yield '{"utc":'
    yield _json_str(utc_now_str())
    yield ',"valid_count":'
    yield str(valid_count)
    yield ',"last_read_utc":'
    yield _json_str(last_read_utc)
    yield ',"int_temp":'
    yield _json_str(_fmt2(last_temp))
    yield ',"int_hum":'
    yield _json_str(_fmt2(last_hum))
    yield ',"int_press":'
    yield _json_str(_fmt2(last_press))
    yield ',"ext_temp":'
    yield _json_str(_fmt2(ext_temp))
    yield ',"ext_unit":'
    yield _json_str(_temp_unit_text(ext_temp_unit))
    yield ',"ext_hum":'
    yield _json_str(_fmt2(ext_hum))
    yield ',"wind_act":'
    yield _json_str(_fmt2(wind_speed_act))
    yield ',"wind_avg":'
    yield _json_str(_fmt2(wind_speed_avg))
    yield ',"wind_max":'
    yield _json_str(_fmt2(wind_speed_max))
    yield ',"wind_unit":'
    yield _json_str(wind_speed_unit or "")
    yield ',"wind_dir":'
    yield _json_str(_wind_dir_text())
    yield ',"ext_last_utc":'
    yield _json_str(ext_last_read_utc)
    yield ',"err":'
    yield _json_str(err)
    yield ',"status":'
    yield _json_str(_status_text())
    yield ',"elapsed":'
    yield _json_str(_elapsed_text())
    yield ',"control_mode":'
    yield _json_str(control_mode)
    yield ',"auto_mode":'
    yield str(int(auto_mode))
    yield ',"auto_setpoint":'
    yield "%.2f" % float(auto_setpoint_c)
    yield ',"max_cmd":'
    yield str(int(max_cmd_pct))
    yield ',"manual_mode":'
    yield str(int(manual_mode))
    yield ',"manual_setpoint":'
    yield str(int(manual_setpoint))
    yield ',"dn_day_setpoint":'
    yield "%.2f" % float(dn_day_setpoint_c)
    yield ',"dn_night_setpoint":'
    yield "%.2f" % float(dn_night_setpoint_c)
    yield ',"dn_day_start":'
    yield _json_str(_fmt_hm(dn_day_start_min))
    yield ',"dn_night_start":'
    yield _json_str(_fmt_hm(dn_night_start_min))
    yield ',"dn_transition_h":'
    yield "%.2f" % float(dn_transition_h)
    yield ',"dn_steps":'
    yield str(int(dn_steps))
    yield ',"dn_current_setpoint":'
    yield "%.2f" % dn_sp
    yield ',"dn_phase":'
    yield _json_str(dn_phase)
    yield ',"effective_setpoint":'
    yield eff_sp_s
    yield ',"mpc_status":'
    yield _json_str(mpc_status)
    yield ',"mpc_model":'
    yield _json_str(_model_text(model))
    yield ',"mpc_last":'
    yield mpc_last_s
    yield ',"indoor_ok":'
    yield indoor_s
    yield ',"outdoor_ok":'
    yield outdoor_s
    yield ',"active_cmd":'
    yield active_cmd_s
    yield ',"active_tw":'
    yield active_tw_s
    yield ',"active_tw_theory":'
    yield active_tw_theory_s
    yield ',"circulator_on":'
    yield circulator_s
    yield ',"text_trend_c_per_h":'
    yield "%.4f" % float(last_text_slope_c_per_h)
    yield ',"next_cmd":'
    yield _json_str(_next_cmd_text(now_ms))
    yield ',"config_msg":'
    yield _json_str(config_msg)
    yield ',"auto_msg":'
    yield _json_str(auto_msg)
    yield ',"boot_log":'
    for piece in _boot_log_stream():
        yield piece
    yield ',"web_watchdog_enabled":'
    yield str(int(1 if web_watchdog_enabled else 0))
    yield ',"web_watchdog_hours":'
    yield "%.2f" % float(web_watchdog_hours)
    yield ',"temp_stop_enabled":'
    yield str(int(1 if temp_stop_enabled else 0))
    yield ',"temp_stop_c":'
    yield "%.1f" % float(temp_stop_c)
    yield ',"security_msg":'
    yield _json_str(security_msg)
    yield ',"safety_status":'
    yield _json_str(safety_status)
    yield ',"mpc_params":'
    if is_admin and full:
        for piece in _mpc_params_stream():
            yield piece
    else:
        yield "null"
    yield ',"last_sent_setpoint":'
    yield str(last_sent_setpoint)
    yield ',"last_sent_mode":'
    yield str(last_sent_mode)
    yield ',"is_admin":'
    yield admin_s
    yield ',"wifi_mode":'
    if is_admin and full:
        yield _json_str(WIFI_MODE)
    else:
        yield "null"
    yield ',"wifi_ssid":'
    if is_admin and full:
        yield _json_str(WIFI_SSID)
    else:
        yield "null"
    yield ',"wifi_ap_ssid":'
    if is_admin and full:
        yield _json_str(WIFI_AP_SSID)
    else:
        yield "null"
    yield ',"estim":'
    yield _estim_json()
    yield ',"mem":'
    for piece in stream_mem_json():
        yield piece
    yield "}"

def stream_mem_json():
    gc.collect()
    try:
        import esp32
        hi = esp32.idf_heap_info(esp32.HEAP_DATA)[-1]
        idf_total = hi[0]
        idf_free = hi[1]
        idf_largest = hi[2]
        idf_min = hi[3]
    except Exception:
        idf_total = idf_free = idf_largest = idf_min = 0
    yield '{"gc_free":'
    yield str(gc.mem_free())
    yield ',"gc_alloc":'
    yield str(gc.mem_alloc())
    yield ',"idf_total":'
    yield str(idf_total)
    yield ',"idf_free":'
    yield str(idf_free)
    yield ',"idf_largest":'
    yield str(idf_largest)
    yield ',"idf_min":'
    yield str(idf_min)
    yield "}"


def stream_history_json(part=0):
    now_ms = time.ticks_ms()
    win_s = HISTORY_WINDOW_MS // 1000
    start = (history_head - history_count) % HISTORY_MAX_SAMPLES
    first_valid = 0
    while first_valid < history_count:
        idx = (start + first_valid) % HISTORY_MAX_SAMPLES
        if time.ticks_diff(now_ms, history_t[idx]) <= HISTORY_WINDOW_MS:
            break
        first_valid += 1
    valid_total = history_count - first_valid
    parts = (valid_total + HISTORY_CHUNK - 1) // HISTORY_CHUNK
    if parts < 1:
        parts = 1
    if part < 0:
        part = 0
    if part >= parts:
        part = parts - 1
    c0 = first_valid + part * HISTORY_CHUNK
    c1 = c0 + HISTORY_CHUNK
    if c1 > history_count:
        c1 = history_count
    yield '{"window":'
    yield str(win_s)
    yield ',"parts":'
    yield str(parts)
    yield ',"p":'
    yield str(part)
    yield ',"samples":['
    first = True
    for k in range(c0, c1):
        idx = (start + k) % HISTORY_MAX_SAMPLES
        age_s = -time.ticks_diff(now_ms, history_t[idx]) / 1000.0
        tin = history_in[idx]
        tout = history_out[idx]
        cmd = history_cmd[idx]
        tw = history_tw[idx]
        tin_s = "null" if tin == TEMP_SENTINEL else "%.2f" % (tin / 100.0)
        tout_s = "null" if tout == TEMP_SENTINEL else "%.2f" % (tout / 100.0)
        cmd_s = "null" if cmd == CMD_SENTINEL else str(int(cmd))
        tw_s = "null" if tw == TEMP_SENTINEL else "%.2f" % (tw / 100.0)
        if not first:
            yield ","
        first = False
        yield "[%.1f,%s,%s,%s,%s]" % (age_s, tin_s, tout_s, cmd_s, tw_s)
    yield "]}"

def parse_int(value):
    if value is None:
        return None
    try:
        return int(value)
    except Exception:
        try:
            return int(float(value))
        except Exception:
            return None


def parse_float(value):
    if value is None:
        return None
    try:
        return float(value.replace(",", "."))
    except Exception:
        return None


def _hex_val(c):
    o = ord(c)
    if 48 <= o <= 57:
        return o - 48
    if 65 <= o <= 70:
        return o - 55
    if 97 <= o <= 102:
        return o - 87
    return -1


def _url_decode(value):
    s = value.replace("+", " ")
    if "%" not in s:
        return s
    out = bytearray()
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c == "%" and i + 2 < n:
            hi = _hex_val(s[i + 1])
            lo = _hex_val(s[i + 2])
            if hi >= 0 and lo >= 0:
                out.append((hi << 4) | lo)
                i += 3
                continue
        if ord(c) < 128:
            out.append(ord(c))
        else:
            out.extend(c.encode("utf-8"))
        i += 1
    try:
        return out.decode("utf-8")
    except Exception:
        return s


def parse_query(query):
    params = {}
    for item in query.split("&"):
        if not item:
            continue
        if "=" in item:
            key, value = item.split("=", 1)
        else:
            key, value = item, ""
        params[_url_decode(key)] = _url_decode(value)
    return params


def _password_ok(candidate):
    if candidate is None:
        return False
    try:
        a = str(candidate)
        b = str(web_password)
    except Exception:
        return False
    if len(a) != len(b):
        return False
    diff = 0
    for i in range(len(a)):
        diff |= ord(a[i]) ^ ord(b[i])
    return diff == 0


def _cleanup_sessions(now_ms):
    expired = []
    for tok in sessions:
        if time.ticks_diff(now_ms, sessions[tok]) > SESSION_TTL_MS:
            expired.append(tok)
    for tok in expired:
        try:
            del sessions[tok]
        except Exception:
            pass


def _create_session():
    global session_seq
    now_ms = time.ticks_ms()
    _cleanup_sessions(now_ms)
    session_seq += 1
    token = None
    try:
        raw = os.urandom(12)
        parts = []
        for b in raw:
            parts.append("%02x" % b)
        token = "".join(parts)
    except Exception:
        token = None
    if not token:
        token = "%08x%08x%04x" % (
            time.ticks_ms() & 0xffffffff,
            time.ticks_us() & 0xffffffff,
            session_seq & 0xffff,
        )
    while len(sessions) >= MAX_SESSIONS:
        oldest = None
        oldest_ts = None
        for tok in sessions:
            ts = sessions[tok]
            if oldest is None or time.ticks_diff(ts, oldest_ts) < 0:
                oldest = tok
                oldest_ts = ts
        if oldest is None:
            break
        try:
            del sessions[oldest]
        except Exception:
            break
    sessions[token] = now_ms
    return token


def _session_valid(token):
    if not token or token not in sessions:
        return False
    now_ms = time.ticks_ms()
    if time.ticks_diff(now_ms, sessions[token]) > SESSION_TTL_MS:
        try:
            del sessions[token]
        except Exception:
            pass
        return False
    sessions[token] = now_ms
    return True


def _destroy_session(token):
    if token and token in sessions:
        try:
            del sessions[token]
        except Exception:
            pass


def _invalidate_sessions_except(keep_token):
    to_del = []
    for tok in sessions:
        if tok != keep_token:
            to_del.append(tok)
    for tok in to_del:
        try:
            del sessions[tok]
        except Exception:
            pass


def _extract_cookie(cookie_header, name):
    if not cookie_header:
        return None
    for part in cookie_header.split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() == name:
                return v.strip()
    return None


def _auth_cookie_header(token, max_age_seconds=SESSION_TTL_MS // 1000):
    return "Set-Cookie: %s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d\r\n" % (
        SESSION_COOKIE_NAME, token, max_age_seconds)


def _parse_dn_params(params, base):
    'Retourne (nouveau_dict, changed) ou (None, message_erreur).'
    new_dn = dict(base)
    changed = False
    raw = params.get("dn_day_setpoint")
    if raw is not None:
        value = parse_float(raw)
        if value is None or value < 5.0 or value > 30.0:
            return None, "Erreur config : dn_day_setpoint invalide (5..30 °C)"
        new_dn["day_setpoint"] = float(value)
        changed = True
    raw = params.get("dn_night_setpoint")
    if raw is not None:
        value = parse_float(raw)
        if value is None or value < 5.0 or value > 30.0:
            return None, "Erreur config : dn_night_setpoint invalide (5..30 °C)"
        new_dn["night_setpoint"] = float(value)
        changed = True
    raw = params.get("dn_day_start")
    if raw is not None:
        value = _parse_hm(raw)
        if value is None:
            return None, "Erreur config : dn_day_start invalide (HH:MM)"
        new_dn["day_start_min"] = int(value)
        changed = True
    raw = params.get("dn_night_start")
    if raw is not None:
        value = _parse_hm(raw)
        if value is None:
            return None, "Erreur config : dn_night_start invalide (HH:MM)"
        new_dn["night_start_min"] = int(value)
        changed = True
    raw = params.get("dn_transition_h")
    if raw is not None:
        value = parse_float(raw)
        if value is None or value < 0.5 or value > 12.0:
            return None, "Erreur config : dn_transition_h hors bornes (0.5..12 h)"
        new_dn["transition_h"] = float(value)
        changed = True
    raw = params.get("dn_steps")
    if raw is not None:
        value = parse_int(raw)
        if value is None or value < 1 or value > 24:
            return None, "Erreur config : dn_steps hors bornes (1..24)"
        new_dn["steps"] = int(value)
        changed = True
    if changed and not _dn_schedule_valid(
            new_dn["day_start_min"], new_dn["night_start_min"],
            new_dn["transition_h"]):
        if new_dn["day_start_min"] == new_dn["night_start_min"]:
            return None, "Erreur config : heures de passage jour et nuit identiques"
        max_h = _dn_max_transition_h(
            new_dn["day_start_min"], new_dn["night_start_min"])
        return None, (
            "Erreur config : duree de transition trop longue (max %.1f h "
            "pour ces heures)" % max_h)
    return new_dn, changed


def apply_mpc_config(query):
    global mpc, mpc_mode_params, config_msg, next_periodic_ms
    global hyst_enabled, hyst_delta_c, hyst_min_on_min
    global hyst_min_off_min, hyst_min_cmd_pct, text_trend_window_h
    params = parse_query(query)
    new_vals = _mpc_values_from_current()
    new_modes = _copy_mode_params()
    new_hyst = _get_extra_params()
    changed = False
    for field in MPC_FIELD_DEFS:
        name, label, is_int, default, lo, hi, step = field
        if name not in params:
            continue
        raw = params[name]
        if is_int:
            value = parse_int(raw)
            if value is None:
                config_msg = "Erreur config : %s invalide" % name
                return False
            if value < lo or value > hi:
                config_msg = "Erreur config : %s hors bornes (%s..%s)" % (
                    name, lo, hi)
                return False
            new_vals[name] = int(value)
        else:
            value = parse_float(raw)
            if value is None:
                config_msg = "Erreur config : %s invalide" % name
                return False
            if value < lo or value > hi:
                config_msg = "Erreur config : %s hors bornes (%s..%s)" % (
                    name, lo, hi)
                return False
            new_vals[name] = float(value)
        changed = True

    # Champs thermiques par mode : soit le nom suffixé (ex.
    # tau_heating_h_eco), soit l'ancien nom global appliqué aux 3 modes.
    for field in MODE_MPC_FIELD_DEFS:
        name, label, is_int, default, lo, hi, step = field
        if name in params:
            value = parse_float(params[name])
            if value is None:
                config_msg = "Erreur config : %s invalide" % name
                return False
            if value < lo or value > hi:
                config_msg = "Erreur config : %s hors bornes (%s..%s)" % (
                    name, lo, hi)
                return False
            for m in AUTO_MODES:
                new_modes[m][name] = float(value)
            changed = True
    for m in AUTO_MODES:
        suffix = MODE_KEYS[m]
        for field in MODE_MPC_FIELD_DEFS:
            name, label, is_int, default, lo, hi, step = field
            key = "%s_%s" % (name, suffix)
            if key not in params:
                continue
            value = parse_float(params[key])
            if value is None:
                config_msg = "Erreur config : %s invalide" % key
                return False
            if value < lo or value > hi:
                config_msg = "Erreur config : %s hors bornes (%s..%s)" % (
                    key, lo, hi)
                return False
            new_modes[m][name] = float(value)
            changed = True

    for field in EXTRA_FIELD_DEFS:
        name, label, is_int, default, lo, hi, step = field
        if name not in params:
            continue
        raw = params[name]
        if is_int:
            value = parse_int(raw)
            if value is None:
                config_msg = "Erreur config : %s invalide" % name
                return False
            if value < lo or value > hi:
                config_msg = "Erreur config : %s hors bornes (%s..%s)" % (
                    name, lo, hi)
                return False
            if name == "hyst_enabled":
                value = 1 if value else 0
            new_hyst[name] = int(value)
        else:
            value = parse_float(raw)
            if value is None:
                config_msg = "Erreur config : %s invalide" % name
                return False
            if value < lo or value > hi:
                config_msg = "Erreur config : %s hors bornes (%s..%s)" % (
                    name, lo, hi)
                return False
            new_hyst[name] = float(value)
        changed = True

    parsed_dn = _parse_dn_params(params, _dn_snapshot())
    if parsed_dn[0] is None:
        config_msg = parsed_dn[1]
        return False
    new_dn = parsed_dn[0]
    if parsed_dn[1]:
        changed = True

    if not changed:
        config_msg = "Erreur config : aucun paramètre fourni"
        return False
    if new_vals["n_ctrl"] > new_vals["n_pred"]:
        config_msg = "Erreur config : Nu doit être <= Np"
        return False
    try:
        new_mpc = _build_mpc(new_vals, new_modes[auto_mode])
    except Exception as e:
        config_msg = "Erreur config : %s" % e
        return False
    mpc = new_mpc
    mpc_mode_params = new_modes
    hyst_enabled = new_hyst["hyst_enabled"]
    hyst_delta_c = new_hyst["hyst_delta_c"]
    hyst_min_on_min = new_hyst["hyst_min_on_min"]
    hyst_min_off_min = new_hyst["hyst_min_off_min"]
    hyst_min_cmd_pct = new_hyst["hyst_min_cmd_pct"]
    text_trend_window_h = new_hyst["text_trend_window_h"]
    _set_dn_config(new_dn)
    _reset_circulator_state()
    reset_mpc_runtime()
    config_msg = "Configuration MPC appliquée"
    params = None
    new_vals = None
    new_hyst = None
    new_dn = None
    gc.collect()
    save_config()
    if control_mode in ("auto", "day_night") and not failsafe_active:
        next_periodic_ms = time.ticks_ms()
    return True


def apply_security_config(query):
    global web_watchdog_enabled, web_watchdog_hours
    global temp_stop_enabled, temp_stop_c, security_msg
    params = parse_query(query)
    changed = False
    if "web_watchdog_enabled" in params:
        v = parse_int(params.get("web_watchdog_enabled"))
        if v not in (0, 1):
            security_msg = "Erreur sécurité : activation veille web invalide (0/1)"
            return False
        web_watchdog_enabled = int(v)
        changed = True
    if "web_watchdog_hours" in params:
        v = parse_float(params.get("web_watchdog_hours"))
        if v is None or v < 1.0 or v > 720.0:
            security_msg = "Erreur sécurité : durée sans connexion web invalide (1..720 h)"
            return False
        web_watchdog_hours = float(v)
        changed = True
    if "temp_stop_enabled" in params:
        v = parse_int(params.get("temp_stop_enabled"))
        if v not in (0, 1):
            security_msg = "Erreur sécurité : activation seuil température invalide (0/1)"
            return False
        temp_stop_enabled = int(v)
        changed = True
    if "temp_stop_c" in params:
        v = parse_float(params.get("temp_stop_c"))
        if v is None or v < 5.0 or v > 40.0:
            security_msg = "Erreur sécurité : seuil température invalide (5..40 °C)"
            return False
        temp_stop_c = float(v)
        changed = True
    if not changed:
        security_msg = "Erreur sécurité : paramètres manquants"
        return False
    save_config()
    security_msg = "Paramètres de sécurité appliqués"
    return True


def apply_auto_config(query):
    global control_mode, auto_mode, auto_setpoint_c, max_cmd_pct
    global next_periodic_ms, next_auto_ms, last_manual_mode
    global failsafe_active, auto_msg, pending_group1, pending_group2, mpc
    global has_manual_command
    params = parse_query(query)
    changed = False
    mode_changed = False
    new_mode = auto_mode
    new_sp = auto_setpoint_c
    new_max = max_cmd_pct

    raw_mode = params.get("mode")
    if raw_mode is None:
        raw_mode = params.get("auto_mode")
    if raw_mode is not None:
        value = parse_int(raw_mode)
        if value not in AUTO_MODES:
            auto_msg = "Erreur : mode de commande invalide (0, 3 ou 4)"
            return False
        if value != new_mode:
            new_mode = int(value)
            mode_changed = True
        changed = True

    raw_sp = params.get("consigne")
    if raw_sp is None:
        raw_sp = params.get("setpoint")
    if raw_sp is not None:
        value = parse_float(raw_sp)
        if value is None or value < 5.0 or value > 30.0:
            auto_msg = "Erreur : consigne intérieure invalide (5..30 °C)"
            return False
        new_sp = float(value)
        changed = True
    raw_max = params.get("max_cmd")
    if raw_max is None:
        raw_max = params.get("max")
    if raw_max is not None:
        value = parse_int(raw_max)
        if value is None or value < 0 or value > 100:
            auto_msg = "Erreur : commande max invalide (0..100 %)"
            return False
        new_max = int(value)
        changed = True
    if not changed:
        auto_msg = "Erreur : paramètres de régulation manquants"
        return False

    auto_mode = new_mode
    auto_setpoint_c = new_sp
    max_cmd_pct = new_max
    if mode_changed and mpc is not None:
        try:
            mpc = _build_mpc(_mpc_values_from_current(),
                             mpc_mode_params[auto_mode])
        except Exception as e:
            auto_msg = "Erreur : reconstruction MPC : %s" % e
            return False
    control_mode = "auto"
    next_auto_ms = None
    last_manual_mode = None
    has_manual_command = False
    failsafe_active = False
    pending_group1 = None
    pending_group2 = None
    next_periodic_ms = time.ticks_ms()
    _reset_circulator_state()
    reset_mpc_runtime()
    auto_msg = "Régulation activée : mode %s, consigne %.1f °C, commande max %d %%" % (
        MODE_NAMES[auto_mode], auto_setpoint_c, max_cmd_pct)
    save_config()
    return True


def apply_day_night_config(query):
    global control_mode, auto_mode, max_cmd_pct
    global next_periodic_ms, next_auto_ms, last_manual_mode
    global failsafe_active, auto_msg, pending_group1, pending_group2, mpc
    global has_manual_command, mpc_status
    params = parse_query(query)
    parsed = _parse_dn_params(params, _dn_snapshot())
    if parsed[0] is None:
        auto_msg = parsed[1]
        return False
    new_dn = parsed[0]
    new_mode = auto_mode
    mode_changed = False
    raw_mode = params.get("mode")
    if raw_mode is None:
        raw_mode = params.get("auto_mode")
    if raw_mode is not None:
        value = parse_int(raw_mode)
        if value not in AUTO_MODES:
            auto_msg = "Erreur : mode de commande invalide (0, 3 ou 4)"
            return False
        if value != new_mode:
            new_mode = int(value)
            mode_changed = True
    new_max = max_cmd_pct
    raw_max = params.get("max_cmd")
    if raw_max is None:
        raw_max = params.get("max")
    if raw_max is not None:
        value = parse_int(raw_max)
        if value is None or value < 0 or value > 100:
            auto_msg = "Erreur : commande max invalide (0..100 %)"
            return False
        new_max = int(value)
    new_mpc = mpc
    if mode_changed and mpc is not None:
        try:
            new_mpc = _build_mpc(
                _mpc_values_from_current(), mpc_mode_params[new_mode])
        except Exception as e:
            auto_msg = "Erreur : reconstruction MPC : %s" % e
            return False
    _set_dn_config(new_dn)
    auto_mode = new_mode
    max_cmd_pct = new_max
    if mode_changed and new_mpc is not None:
        mpc = new_mpc
    control_mode = "day_night"
    next_auto_ms = None
    last_manual_mode = None
    has_manual_command = False
    failsafe_active = False
    pending_group1 = None
    pending_group2 = None
    next_periodic_ms = time.ticks_ms()
    _reset_circulator_state()
    reset_mpc_runtime()
    mpc_status = "Jour/Nuit : en attente"
    auto_msg = (
        "Mode Jour/Nuit activé : jour %.1f °C (passage nuit\u2192jour %s), "
        "nuit %.1f °C (passage jour\u2192nuit %s), rampe montée %.1f h en %d pas "
        "(descente directe)"
    ) % (
        dn_day_setpoint_c, _fmt_hm(dn_day_start_min),
        dn_night_setpoint_c, _fmt_hm(dn_night_start_min),
        dn_transition_h, int(dn_steps))
    save_config()
    return True


def enter_stop_mode():
    global control_mode, next_periodic_ms, next_auto_ms, last_manual_mode
    global failsafe_active, pending_group1, pending_group2, auto_msg
    global has_manual_command, cmd_status, mpc_status
    was_stop = (control_mode == "stop")
    control_mode = "stop"
    next_periodic_ms = None
    next_auto_ms = None
    last_manual_mode = None
    failsafe_active = False
    has_manual_command = False
    pending_group1 = None
    pending_group2 = None
    _reset_circulator_state()
    if not was_stop:
        pending_group1 = (4, 0, "stop")
        cmd_status = "HORS GEL 0% (arrêt) : commande reçue"
        mpc_status = "Mode Arrêt : HORS GEL 0 % puis plus aucune commande"
        auto_msg = (
            "Mode Arrêt activé : HORS GEL 0 % envoyé puis plus aucune commande")
    else:
        mpc_status = "Mode Arrêt : aucun envoi de commande"
        auto_msg = "Mode Arrêt déjà actif : aucun envoi de commande"
    save_config()
    return True


def schedule_command(query):
    global control_mode, manual_mode, manual_setpoint, has_manual_command
    global pending_group1, pending_group2, cmd_status, next_periodic_ms
    global next_auto_ms, failsafe_active, mpc_status
    params = parse_query(query)

    mode = parse_int(params.get("mode"))
    setpoint = parse_int(params.get("consigne"))
    if mode not in (0, 3, 4):
        cmd_status = "Erreur : mode invalide"
        return False
    if setpoint is None or setpoint < 0 or setpoint > 100:
        cmd_status = "Erreur : consigne invalide (0..100)"
        return False

    control_mode = "manual"
    manual_mode = mode
    manual_setpoint = setpoint
    has_manual_command = True
    pending_group2 = None
    pending_group1 = (mode, setpoint, "manual")
    next_periodic_ms = None
    next_auto_ms = None
    failsafe_active = False
    mpc_status = "Régulation désactivée (manuel %s %d%%)" % (
        MODE_NAMES[mode], setpoint)
    cmd_status = "%s %d%% : commande reçue" % (MODE_NAMES[mode], setpoint)
    save_config()
    return True


def send_ers_group(mode, setpoint):
    tx = ers_tx.ERSTransmitter()
    wifi_state = None
    if ERS_CUT_WIFI_DURING_TX:
        wifi_state = ers_tx.pause_wifi()
    try:
        tx.send_group(mode, setpoint, ERS_BATTERY)
    finally:
        tx.close()
        if ERS_CUT_WIFI_DURING_TX:
            ers_tx.resume_wifi(wifi_state, WIFI_SSID, WIFI_PASSWORD)


def _http_stream_header(content_type):
    return (
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: %s\r\n"
        "Cache-Control: no-store\r\n"
        "Transfer-Encoding: chunked\r\n"
        "Connection: close\r\n\r\n" % content_type
    ).encode("utf-8")


def _http_status_response(status, content_type, body, extra_headers="",
                          keep_alive=True, cache_control="no-store"):
    conn_hdr = "keep-alive" if keep_alive else "close"
    header = (
        "HTTP/1.1 %s\r\n"
        "Content-Type: %s\r\n"
        "Content-Length: %d\r\n"
        "%s"
        "%s"
        "Connection: %s\r\n\r\n"
        % (status, content_type, len(body),
           ("Cache-Control: %s\r\n" % cache_control) if cache_control else "",
           extra_headers, conn_hdr)
    )
    return header.encode("utf-8") + body


def _http_json_response(status, json_text, extra_headers="", keep_alive=True):
    return _http_status_response(
        status, "application/json; charset=utf-8", json_text.encode("utf-8"),
        extra_headers, keep_alive)


def _http_redirect_response(keep_alive=True, extra_headers=""):
    body = b"Commande enregistree"
    conn_hdr = "keep-alive" if keep_alive else "close"
    header = (
        "HTTP/1.1 303 See Other\r\n"
        "Location: /\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "Content-Length: %d\r\n"
        "%s"
        "Connection: %s\r\n\r\n" % (len(body), extra_headers, conn_hdr)
    )
    return header.encode("utf-8") + body


def _http_action_response(ajax, ok, keep_alive=True, extra_headers=""):
    if ajax:
        return _http_json_response(
            "200 OK", '{"ok":true}' if ok else '{"ok":false}',
            extra_headers, keep_alive)
    return _http_redirect_response(keep_alive, extra_headers)


_static_handles = {}


def _http_open_static(path):
    return open(path, "rb")


def _http_static_reader(path):
    # Un seul descripteur ouvert par ressource statique, réutilisé par seek :
    # évite les ouvertures/fermetures FatFS répétées qui fragmentent le tas
    # système de l'ESP32.
    fh = _static_handles.get(path)
    if fh is None:
        fh = _http_open_static(path)
        _static_handles[path] = fh
    try:
        fh.seek(0)
    except Exception:
        pass
    return fh


def _http_static_plan(route, headers, keep_alive):
    use_gzip = "gzip" in headers.get("accept-encoding", "").lower()
    if route == "/style.css":
        path = "/static/style.css.gz" if use_gzip else "/static/style.css"
        content_type = "text/css; charset=utf-8"
    elif route == "/app.js":
        path = "/static/app.js.gz" if use_gzip else "/static/app.js"
        content_type = "application/javascript; charset=utf-8"
    elif (route.startswith("/app_") and route.endswith(".js") and
          route[5:-3].isdigit()):
        path = "/static" + route + (".gz" if use_gzip else "")
        content_type = "application/javascript; charset=utf-8"
    elif route == "/etat.js":
        path = "/static/etat.js.gz" if use_gzip else "/static/etat.js"
        content_type = "application/javascript; charset=utf-8"
    elif route == "/etat" or route == "/etat.html":
        path = "/static/etat.html.gz" if use_gzip else "/static/etat.html"
        content_type = "text/html; charset=utf-8"
    elif route == "/aide" or route == "/aide.html":
        path = "/static/aide.html.gz" if use_gzip else "/static/aide.html"
        content_type = "text/html; charset=utf-8"
    else:
        path = "/static/index.html.gz" if use_gzip else "/static/index.html"
        content_type = "text/html; charset=utf-8"
    try:
        file_size = int(os.stat(path)[6])
    except Exception:
        return _http_status_response(
            "200 OK", content_type, b"", "", keep_alive)
    header_extra = "Content-Encoding: gzip\r\n" if use_gzip else ""
    # Les assets versionnés (?v=N) peuvent rester en cache navigateur : un
    # rafraîchissement ne retélécharge plus CSS/JS et ne sature plus lwIP.
    # La page racine et les routes dynamiques restent en no-store.
    is_asset = (route == "/style.css" or route == "/app.js" or
                route == "/etat.js" or
                (route.startswith("/app_") and route.endswith(".js") and
                 route[5:-3].isdigit()))
    if is_asset:
        cache_control = "public, max-age=31536000, immutable"
    elif route in ("/aide", "/aide.html", "/etat", "/etat.html"):
        cache_control = "public, max-age=3600"
    else:
        cache_control = "no-store"
    # Fichier statique : fermeture systématique après la réponse (le client
    # ferme le premier, l'ESP32 conserve un seul gros transfert à la fois).
    conn_hdr = "close"
    header = (
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: %s\r\n"
        "Content-Length: %d\r\n"
        "Cache-Control: %s\r\n"
        "Vary: Accept-Encoding\r\n"
        "%s"
        "Connection: %s\r\n\r\n"
        % (content_type, file_size, cache_control, header_extra, conn_hdr)
    )
    return (header.encode("utf-8"), path, file_size)


def _http_dispatch(method, path, headers, body_text, keep_alive):
    global web_last_seen_ms
    web_last_seen_ms = time.ticks_ms()
    if "?" in path:
        route, query = path.split("?", 1)
    else:
        route, query = path, ""

    cookie_token = _extract_cookie(headers.get("cookie", ""),
                                   SESSION_COOKIE_NAME)
    is_admin = _session_valid(cookie_token)

    if route == "/login":
        if method != "POST":
            return _http_json_response(
                "405 Method Not Allowed", '{"ok":false,"error":"POST requis"}',
                "", keep_alive)
        params = parse_query(body_text)
        if _password_ok(params.get("password")):
            token = _create_session()
            return _http_json_response(
                "200 OK", '{"ok":true}', _auth_cookie_header(token),
                keep_alive)
        return _http_json_response(
            "401 Unauthorized",
            '{"ok":false,"error":"Mot de passe incorrect"}', "", keep_alive)
    if route == "/logout":
        _destroy_session(cookie_token)
        if headers.get("x-requested-with", "").lower() == "fetch":
            return _http_json_response(
                "200 OK", '{"ok":true}', _auth_cookie_header("", 0),
                keep_alive)
        return _http_redirect_response(keep_alive, _auth_cookie_header("", 0))
    if route == "/password":
        if not is_admin:
            return _http_json_response(
                "403 Forbidden",
                '{"ok":false,"error":"Administrateur requis"}', "", keep_alive)
        if method != "POST":
            return _http_json_response(
                "405 Method Not Allowed", '{"ok":false,"error":"POST requis"}',
                "", keep_alive)
        params = parse_query(body_text)
        new_pw = params.get("new_password")
        if (new_pw is None or len(new_pw) < 1 or
                len(new_pw) > PASSWORD_MAX_LEN):
            return _http_json_response(
                "400 Bad Request",
                '{"ok":false,"error":"Mot de passe invalide (1..64 caracteres)"}',
                "", keep_alive)
        web_password = new_pw
        save_config()
        _invalidate_sessions_except(cookie_token)
        return _http_json_response(
            "200 OK", '{"ok":true}', "", keep_alive)

    if route in ("/cmd", "/manual", "/auto", "/day_night", "/stop", "/config", "/security", "/wifi"):
        if not is_admin:
            return _http_json_response(
                "403 Forbidden",
                '{"ok":false,"error":"Administrateur requis"}', "", keep_alive)

    if route == "/wifi":
        if method != "POST":
            return _http_json_response(
                "405 Method Not Allowed", '{"ok":false,"error":"POST requis"}',
                "", keep_alive)
        global WIFI_SSID, WIFI_PASSWORD, WIFI_MODE
        global WIFI_AP_SSID, WIFI_AP_PASSWORD, wifi_reboot_ms
        params = parse_query(body_text)
        mode = params.get("mode", "sta")
        if mode not in ("sta", "ap"):
            return _http_json_response(
                "400 Bad Request",
                '{"ok":false,"error":"Mode WiFi invalide (sta/ap)"}',
                "", keep_alive)
        ssid = params.get("ssid")
        ap_ssid = params.get("ap_ssid")
        if ssid is None:
            ssid = WIFI_SSID
        if ap_ssid is None:
            ap_ssid = WIFI_AP_SSID
        if len(ssid.encode("utf-8")) < 1 or len(ssid.encode("utf-8")) > 32:
            return _http_json_response(
                "400 Bad Request",
                '{"ok":false,"error":"SSID STA invalide (1..32 octets)"}',
                "", keep_alive)
        if (len(ap_ssid.encode("utf-8")) < 1 or
                len(ap_ssid.encode("utf-8")) > 32):
            return _http_json_response(
                "400 Bad Request",
                '{"ok":false,"error":"SSID AP invalide (1..32 octets)"}',
                "", keep_alive)
        password = params.get("password")
        if password is None or password == "":
            password = WIFI_PASSWORD
        elif len(password.encode("utf-8")) > 64:
            return _http_json_response(
                "400 Bad Request",
                '{"ok":false,"error":"Mot de passe STA trop long (max 64 octets)"}',
                "", keep_alive)
        ap_password = params.get("ap_password")
        if ap_password is None or ap_password == "":
            ap_password = WIFI_AP_PASSWORD
        else:
            ap_len = len(ap_password.encode("utf-8"))
            if ap_len < 8 or ap_len > 63:
                return _http_json_response(
                    "400 Bad Request",
                    '{"ok":false,"error":"Mot de passe AP invalide (8..63 octets)"}',
                    "", keep_alive)
        try:
            with open(WIFI_CONFIG_PATH, "w") as fh:
                fh.write(
                    '{"mode":%s,"ssid":%s,"password":%s,'
                    '"ap_ssid":%s,"ap_password":%s}' % (
                        _json_str(mode), _json_str(ssid),
                        _json_str(password), _json_str(ap_ssid),
                        _json_str(ap_password)))
        except Exception as e:
            return _http_json_response(
                "500 Internal Server Error",
                '{"ok":false,"error":"Erreur sauvegarde WiFi"}',
                "", keep_alive)
        WIFI_MODE = mode
        WIFI_SSID = ssid
        WIFI_PASSWORD = password
        WIFI_AP_SSID = ap_ssid
        WIFI_AP_PASSWORD = ap_password
        try:
            import wifi_boot
            wifi_boot.WIFI_MODE = mode
            wifi_boot.WIFI_SSID = ssid
            wifi_boot.WIFI_PASSWORD = password
            wifi_boot.WIFI_AP_SSID = ap_ssid
            wifi_boot.WIFI_AP_PASSWORD = ap_password
        except Exception:
            pass
        wifi_reboot_ms = time.ticks_add(time.ticks_ms(), 1500)
        return _http_json_response("200 OK", '{"ok":true}', "", keep_alive)

    ajax = headers.get("x-requested-with", "").lower() == "fetch"
    if route == "/cmd" or route == "/manual":
        ok = schedule_command(query)
        return _http_action_response(ajax, ok, keep_alive)
    if route == "/auto":
        ok = apply_auto_config(query)
        return _http_action_response(ajax, ok, keep_alive)
    if route == "/day_night":
        ok = apply_day_night_config(query)
        return _http_action_response(ajax, ok, keep_alive)
    if route == "/stop":
        enter_stop_mode()
        return _http_action_response(ajax, True, keep_alive)
    if route == "/config":
        ok = apply_mpc_config(query)
        return _http_action_response(ajax, ok, keep_alive)
    if route == "/security":
        ok = apply_security_config(query)
        return _http_action_response(ajax, ok, keep_alive)

    if route == "/favicon.ico":
        return _http_status_response(
            "204 No Content", "text/plain", b"", "", keep_alive)

    if route == "/data":
        full = False
        if query:
            for item in query.split("&"):
                if item == "full=1":
                    full = True
        gc.collect()
        return (_http_stream_header("application/json; charset=utf-8"),
                stream_data_json(is_admin, full))
    if route == "/history":
        part = 0
        if query:
            for item in query.split("&"):
                if item.startswith("p="):
                    try:
                        part = int(item[2:])
                    except Exception:
                        part = 0
        gc.collect()
        return (_http_stream_header("application/json; charset=utf-8"),
                stream_history_json(part))
    return _http_static_plan(route, headers, keep_alive)


# États d'une session HTTP (une seule session peut être en émission à la
# fois, les autres attendent leur tour ou la fermeture passive du client).
_HTTP_READ = 1
_HTTP_READY = 2
_HTTP_SEND = 3
_HTTP_FIN = 4
_HTTP_CLOSED = 0
_http_clients = []
_http_sender = None


class _HttpConn:
    pass


def _http_drop(c):
    global _http_sender
    c.state = _HTTP_CLOSED
    c.gen = None
    c.body = None
    c.fh = None
    c.out = b""
    c.req = b""
    c.headers = None
    c.first_line = None
    c.hdr_stage = 0
    if _http_sender is c:
        _http_sender = None
    try:
        _http_clients.remove(c)
    except ValueError:
        pass
    try:
        c.conn.close()
    except Exception:
        pass


def _http_finish_line(c):
    """Traite une ligne HTTP complète (demande ou en-tête) et remet le tampon
    de ligne à zéro. Les en-têtes inconnus sont ignorés après avoir été lus."""
    line = bytes(c.req)
    truncated = c.line_truncated
    c.req = bytearray()
    c.line_truncated = False
    c.line_skip = False
    if line.endswith(b"\r"):
        line = line[:-1]
    if c.hdr_stage == 0:
        # Ligne de requête : "METHOD /chemin?query HTTP/1.1".
        if truncated:
            _http_drop(c)
            return False
        if not line:
            # Tolère d'éventuels CRLF initiaux avant la ligne de requête.
            return True
        c.first_line = line.decode("utf-8", "replace")
        c.hdr_stage = 1
        return True
    if not line:
        # Ligne vide : fin des en-têtes, passage à la lecture du corps.
        cl = 0
        raw_cl = c.headers.get("content-length")
        if raw_cl is not None:
            try:
                cl = int(raw_cl)
            except Exception:
                cl = 0
        if cl < 0:
            cl = 0
        if cl > HTTP_MAX_BODY:
            cl = HTTP_MAX_BODY
        c.need_len = cl
        c.req = bytearray()
        c.hdr_stage = 2 if cl > 0 else 3
        return True
    colon = line.find(b":")
    if colon > 0:
        name = line[:colon].strip().lower()
        cap = 0
        key = None
        if name == b"cookie":
            cap = HTTP_MAX_COOKIE
            key = "cookie"
        elif name == b"accept-encoding":
            cap = HTTP_MAX_HEADER_VALUE
            key = "accept-encoding"
        elif name == b"content-length":
            cap = HTTP_MAX_HEADER_VALUE
            key = "content-length"
        elif name == b"x-requested-with":
            cap = HTTP_MAX_HEADER_VALUE
            key = "x-requested-with"
        if cap:
            value = line[colon + 1:].strip()
            if len(value) > cap:
                value = value[:cap]
            c.headers[key] = value.decode("utf-8", "replace")
    return True


def _http_begin_request(c, first_line, headers, body_text, now):
    parts = first_line.split()
    method = parts[0].upper() if len(parts) > 0 else "GET"
    path = parts[1] if len(parts) > 1 else "/"
    gc.collect()
    try:
        plan = _http_dispatch(method, path, headers, body_text, False)
    except Exception as e:
        print("HTTP DISP ERR", repr(e))
        _http_drop(c)
        return
    gc.collect()
    c.plan_type = 0
    c.header = b""
    c.body = None
    c.gen = None
    c.gen_done = False
    c.file_path = None
    c.remaining = 0
    c.fh = None
    if plan.__class__ is tuple:
        if len(plan) == 3:
            c.plan_type = 1
            c.header = plan[0]
            c.file_path = plan[1]
            c.remaining = plan[2]
        else:
            c.plan_type = 2
            c.header = plan[0]
            c.gen = plan[1]
    else:
        c.body = plan
    c.header_done = False
    c.out = b""
    c.out_pos = 0
    c.state = _HTTP_READY


def _http_next_chunk(c):
    if not c.header_done:
        c.header_done = True
        if c.header:
            return c.header
    if c.plan_type == 0:
        body = c.body
        c.body = None
        if body:
            return body
        return None
    if c.plan_type == 1:
        if c.remaining <= 0:
            return None
        if c.fh is None:
            c.fh = _http_static_reader(c.file_path)
        n = HTTP_CHUNK
        if c.remaining < n:
            n = c.remaining
        chunk = c.fh.read(n)
        if not chunk:
            return None
        c.remaining -= len(chunk)
        return chunk
    # Flux JSON chunked, généré par petits morceaux.
    if c.gen is None:
        return None
    buf = bytearray()
    try:
        while len(buf) < HTTP_STREAM_CHUNK:
            piece = next(c.gen)
            if piece:
                buf.extend(piece.encode("utf-8"))
    except StopIteration:
        c.gen_done = True
    except Exception as e:
        print("HTTP GEN ERR", repr(e))
        c.gen = None
        return None
    if buf:
        return (("%x\r\n" % len(buf)).encode("utf-8") + bytes(buf) +
                b"\r\n")
    if c.gen_done:
        c.gen = None
        return b"0\r\n\r\n"
    return None


def _http_start_send(c, now):
    global _http_sender
    _http_sender = c
    c.state = _HTTP_SEND
    c.deadline = time.ticks_add(now, HTTP_RESPONSE_MAX_MS)
    c.last_tx = now
    c.next_send_ms = now


def _http_promote_sender(now):
    if _http_sender is not None:
        return
    for o in _http_clients:
        if o.state == _HTTP_READY:
            _http_start_send(o, now)
            return


def _http_step_read(c, now):
    if time.ticks_diff(now, c.read_deadline) >= 0:
        _http_drop(c)
        return
    try:
        chunk = c.conn.recv(1024)
    except OSError as e:
        err = e.args[0] if e.args else 0
        if err in (11, 35):
            return
        _http_drop(c)
        return
    if chunk is None:
        return
    if chunk == b"":
        _http_drop(c)
        return
    pos = 0
    n = len(chunk)
    while pos < n:
        if c.hdr_stage == 3:
            break
        if c.hdr_stage == 2:
            # Corps de requête (POST formulaire), borné par HTTP_MAX_BODY.
            need = c.need_len - len(c.req)
            if need <= 0:
                c.hdr_stage = 3
                break
            take = n - pos
            if take > need:
                take = need
            c.req.extend(chunk[pos:pos + take])
            pos += take
            if len(c.req) >= c.need_len:
                c.hdr_stage = 3
                break
            continue
        if c.line_skip:
            # Fin d'une ligne trop longue ou d'un en-tête ignoré : on saute
            # les octets jusqu'au prochain saut de ligne sans les stocker.
            nl = chunk.find(b"\n", pos)
            if nl < 0:
                c.head_bytes += n - pos
                if c.head_bytes > HTTP_MAX_HEAD:
                    _http_drop(c)
                    return
                pos = n
                break
            c.head_bytes += nl + 1 - pos
            if c.head_bytes > HTTP_MAX_HEAD:
                _http_drop(c)
                return
            pos = nl + 1
            if not _http_finish_line(c):
                return
            continue
        nl = chunk.find(b"\n", pos)
        end = n if nl < 0 else nl
        seg_len = end - pos
        c.head_bytes += seg_len + (1 if nl >= 0 else 0)
        if c.head_bytes > HTTP_MAX_HEAD:
            _http_drop(c)
            return
        room = HTTP_MAX_LINE - len(c.req)
        if seg_len > room:
            if room > 0:
                c.req.extend(chunk[pos:pos + room])
            c.line_truncated = True
            c.line_skip = True
        elif seg_len > 0:
            c.req.extend(chunk[pos:end])
        if nl < 0:
            pos = n
            break
        pos = nl + 1
        if not _http_finish_line(c):
            return
    if c.hdr_stage == 3 and c.state == _HTTP_READ:
        body_text = bytes(c.req).decode("utf-8", "replace") if c.need_len > 0 else ""
        first_line = c.first_line
        headers = c.headers
        c.first_line = None
        c.headers = None
        c.req = bytearray()
        c.hdr_stage = 0
        c.head_bytes = 0
        c.line_truncated = False
        c.line_skip = False
        c.need_len = 0
        _http_begin_request(c, first_line, headers, body_text, now)


def _http_step_send(c, now):
    global _http_sender
    if time.ticks_diff(now, c.next_send_ms) < 0:
        return
    while True:
        if not c.out:
            try:
                chunk = _http_next_chunk(c)
            except Exception as e:
                print("HTTP ERR", repr(e))
                _http_drop(c)
                return
            if chunk is None:
                c.state = _HTTP_FIN
                c.fin_deadline = time.ticks_add(now, HTTP_LINGER_MS)
                c.gen = None
                c.body = None
                c.fh = None
                c.out = b""
                c.out_pos = 0
                if _http_sender is c:
                    _http_sender = None
                return
            c.out = chunk
            c.out_pos = 0
        try:
            # Écriture directe du tampon restant : pas de tranche allouée à
            # chaque EAGAIN pendant qu'un client lent draine la réponse.
            n = c.conn.write(c.out)
        except OSError as e:
            err = e.args[0] if e.args else 0
            if err in (11, 35):
                n = 0
            else:
                _http_drop(c)
                return
        if n is None:
            n = 0
        if n > 0:
            if n >= len(c.out):
                c.out = b""
            else:
                c.out = c.out[n:]
            c.out_pos += n
            c.last_tx = now
            c.next_send_ms = time.ticks_add(now, HTTP_SEND_PACE_MS)
            return
        if (time.ticks_diff(now, c.deadline) >= 0 or
                time.ticks_diff(now, c.last_tx) >= HTTP_WRITE_STALL_MS):
            _http_drop(c)
            return
        return


def _http_step_fin(c, now):
    try:
        d = c.conn.recv(64)
        if d == b"":
            _http_drop(c)
            return
    except OSError as e:
        err = e.args[0] if e.args else 0
        if err not in (11, 35):
            _http_drop(c)
            return
    if time.ticks_diff(now, c.fin_deadline) >= 0:
        _http_drop(c)


def handle_http(srv, wdt=None, poll=None):
    now = time.ticks_ms()
    if len(_http_clients) < HTTP_MAX_CLIENTS:
        ready = True
        if poll is not None:
            try:
                ready = bool(poll.poll(0))
            except Exception:
                ready = True
        conn = None
        if ready:
            try:
                conn, addr = srv.accept()
            except OSError:
                conn = None
        if conn is not None:
            try:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except Exception:
                pass
            try:
                conn.setblocking(False)
            except Exception:
                pass
            c = _HttpConn()
            c.conn = conn
            c.state = _HTTP_READ
            c.req = bytearray()
            c.need_len = 0
            c.hdr_stage = 0
            c.first_line = None
            c.headers = {}
            c.head_bytes = 0
            c.line_truncated = False
            c.line_skip = False
            c.read_deadline = time.ticks_add(now, HTTP_READ_TIMEOUT_MS)
            c.header = b""
            c.body = None
            c.gen = None
            c.gen_done = False
            c.out = b""
            c.out_pos = 0
            c.plan_type = 0
            c.header_done = False
            c.file_path = None
            c.fh = None
            c.remaining = 0
            c.deadline = now
            c.last_tx = now
            c.next_send_ms = now
            c.fin_deadline = now
            _http_clients.append(c)
    if _http_clients:
        c = _http_clients[0]
        st = c.state
        try:
            if st == _HTTP_READ:
                _http_step_read(c, now)
            elif st == _HTTP_SEND:
                _http_step_send(c, now)
            elif st == _HTTP_FIN:
                _http_step_fin(c, now)
        except Exception as e:
            print("HTTP ERR", repr(e))
            _http_drop(c)
    _http_promote_sender(now)


def start_web_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", HTTP_PORT))
    # File d'attente minimale : un seul client HTTP à la fois, pour limiter
    # les PCB/pbufs lwIP alloués par les connexions parallèles du navigateur.
    srv.listen(1)
    srv.setblocking(False)
    return srv


def _encode_dns_name(name):
    out = bytearray()
    for label in name.split("."):
        b = label.encode()
        out.append(len(b))
        out.extend(b)
    out.append(0)
    return bytes(out)


def _parse_dns_name(pkt, off):
    labels = []
    n = len(pkt)
    end_off = None
    jumps = 0
    while off < n:
        ln = pkt[off]
        if ln == 0:
            off += 1
            break
        if (ln & 0xC0) == 0xC0:
            if off + 1 >= n:
                return None, off
            ptr = ((ln & 0x3F) << 8) | pkt[off + 1]
            if end_off is None:
                end_off = off + 2
            off = ptr
            jumps += 1
            if jumps > 4:
                return None, off
            continue
        off += 1
        if off + ln > n:
            return None, off
        try:
            labels.append(pkt[off:off + ln].decode())
        except Exception:
            labels.append("")
        off += ln
    if end_off is not None:
        off = end_off
    return ".".join(labels).lower(), off


def build_mdns_response(pkt, ip_bytes, legacy=False):
    if len(pkt) < 12:
        return None
    if pkt[2] & 0x80:  # réponse -> ne pas répondre aux réponses
        return None

    qid = (pkt[0] << 8) | pkt[1]
    qdcount = (pkt[4] << 8) | pkt[5]
    target = (MDNS_HOSTNAME + ".local").lower()
    off = 12
    matched = False
    matched_qclass = 0x0001

    for _ in range(qdcount):
        name, off = _parse_dns_name(pkt, off)
        if name is None or off + 4 > len(pkt):
            break
        qtype = (pkt[off] << 8) | pkt[off + 1]
        qclass = (pkt[off + 2] << 8) | pkt[off + 3]
        off += 4
        if qtype == 1 and name == target:  # A record
            matched = True
            matched_qclass = qclass
            break

    if not matched:
        return None

    qname = _encode_dns_name(target)
    if legacy:
        # Réponse unicast legacy : question reprise, ID repris
        header = struct.pack(">HHHHHH", qid, 0x8400, 1, 1, 0, 0)
        question = qname + struct.pack(">HH", 1, matched_qclass)
        answer_name = b"\xc0\x0c"
    else:
        # Réponse mDNS multicast (RFC 6762) : QDCOUNT=0, nom complet
        header = struct.pack(">HHHHHH", 0, 0x8400, 0, 1, 0, 0)
        question = b""
        answer_name = qname

    answer = (
        answer_name
        + b"\x00\x01"
        + b"\x80\x01"
        + struct.pack(">IH", MDNS_TTL, 4)
        + ip_bytes
    )
    return header + question + answer


def start_mdns(ip_str):
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except Exception:
            pass
        sock.bind(("0.0.0.0", MDNS_PORT))

        group = bytes([224, 0, 0, 251])
        parts = [int(x) for x in ip_str.split(".")]
        iface = bytes(parts)
        proto = getattr(socket, "IPPROTO_IP", 0)
        opt = getattr(socket, "IP_ADD_MEMBERSHIP", 35)
        sock.setsockopt(proto, opt, group + iface)

        # mDNS exige un TTL multicast de 255 (Avahi ignore les paquets TTL=1)
        ttl_opt = getattr(socket, "IP_MULTICAST_TTL", 33)
        try:
            sock.setsockopt(proto, ttl_opt, 255)
        except Exception:
            version = getattr(socket, "IP_MULTICAST_TTL", 33)
            sock.setsockopt(proto, version, bytes([255]))

        sock.setblocking(False)
        print("MDNS OK http://%s.local/" % MDNS_HOSTNAME)
        return sock
    except Exception as e:
        print("MDNS ERR", e)
        return None


def handle_mdns(mdns_sock, ip_bytes):
    if mdns_sock is None:
        return
    try:
        pkt, addr = mdns_sock.recvfrom(512)
    except OSError:
        return

    port = addr[1]
    resp = build_mdns_response(pkt, ip_bytes, legacy=(port != MDNS_PORT))
    if resp is None:
        return

    if port != MDNS_PORT:
        try:
            mdns_sock.sendto(resp, addr)
        except Exception:
            pass
        return

    # Requête mDNS depuis le port 5353 : réponse multicast + unicast
    # (utile pour les requêtes QU/Avahi).
    try:
        mdns_sock.sendto(resp, (MDNS_ADDR, MDNS_PORT))
    except Exception:
        pass
    try:
        mdns_sock.sendto(resp, addr)
    except Exception:
        pass


def main():
    global valid_count, last_temp, last_hum, last_press, last_error
    global last_read_utc, ntp_synced
    global cmd_status, pending_group1, pending_group2, last_sent_setpoint
    global last_sent_mode, last_cmd_start_ms, last_manual_mode
    global last_manual_setpoint, next_auto_ms, next_periodic_ms
    global mqtt_event_pending, active_cmd_pct, active_cmd_mode
    global mpc_status, last_auto_pct, last_auto_model, failsafe_active
    global boot_ms, circulator_on, circulator_last_switch_ms
    global last_text_slope_c_per_h
    global auto_msg, web_last_seen_ms, safety_status
    global WIFI_SSID, WIFI_PASSWORD, WIFI_MODE
    global WIFI_AP_SSID, WIFI_AP_PASSWORD, wifi_reboot_ms

    # Émetteur OOK 433 MHz : DATA sur GPIO5, forcé à LOW au repos
    tx_off = Pin(5, Pin.OUT, value=0)
    led = Pin(LED_PIN, Pin.OUT, value=LED_OFF)

    # WiFi déjà initialisé par main.py via wifi_boot.py avant le chargement de
    # app.py : réutiliser l'interface évite « WiFi Out of Memory » sur ESP32.
    sta = None
    boot_ticks_ms = None
    boot_reset_cause = None
    wifi_ap_mode = False
    try:
        import wifi_boot
        WIFI_MODE = getattr(wifi_boot, "WIFI_MODE", WIFI_MODE)
        WIFI_SSID = getattr(wifi_boot, "WIFI_SSID", WIFI_SSID)
        WIFI_PASSWORD = getattr(wifi_boot, "WIFI_PASSWORD", WIFI_PASSWORD)
        WIFI_AP_SSID = getattr(wifi_boot, "WIFI_AP_SSID", WIFI_AP_SSID)
        WIFI_AP_PASSWORD = getattr(wifi_boot, "WIFI_AP_PASSWORD",
                                   WIFI_AP_PASSWORD)
        wifi_ap_mode = getattr(wifi_boot, "active_mode", "sta") == "ap"
        sta = wifi_boot.get_sta()
        boot_ticks_ms = getattr(wifi_boot, "boot_ticks_ms", None)
        boot_reset_cause = getattr(wifi_boot, "boot_reset_cause", None)
    except Exception as e:
        print("WIFI BOOT REUSE ERR", e)
        sta = None
    if sta is None:
        sta = connect_wifi()
    init_runtime()
    if not config_loaded:
        load_config()
    boot_ms = time.ticks_ms()
    if boot_ticks_ms is None:
        boot_ticks_ms = boot_ms
    if boot_reset_cause is None:
        boot_reset_cause = _read_reset_cause()
    _boot_log_record(boot_ticks_ms, boot_reset_cause)
    web_last_seen_ms = boot_ms
    safety_status = "Aucune"
    reset_mpc_runtime()
    _reset_circulator_state()

    next_periodic_ms = None
    next_auto_ms = None
    failsafe_active = False
    if control_mode in ("auto", "day_night"):
        mpc_status = "en attente"
        next_periodic_ms = time.ticks_ms()
    elif control_mode == "manual":
        if has_manual_command:
            last_manual_mode = manual_mode
            last_manual_setpoint = manual_setpoint
            pending_group1 = (manual_mode, manual_setpoint, "manual")
            cmd_status = "%s %d%% : reprise manuelle" % (
                MODE_NAMES[manual_mode], manual_setpoint)
        mpc_status = "Régulation désactivée (manuel)"
    else:
        # Mode Arrêt : une seule commande HORS GEL 0 % au démarrage, puis
        # plus aucun envoi.
        pending_group1 = (4, 0, "stop")
        cmd_status = "HORS GEL 0% (arrêt) : commande reçue"
        mpc_status = "Mode Arrêt : HORS GEL 0 % puis plus aucune commande"

    srv = start_web_server()
    http_poll = None
    try:
        import select
        http_poll = select.poll()
        http_poll.register(srv, select.POLLIN)
    except Exception:
        http_poll = None
    station_ip = sta.ifconfig()[0] if sta.isconnected() else None
    mdns_sock = None
    if USE_CUSTOM_MDNS and station_ip is not None and station_ip != "0.0.0.0":
        mdns_sock = start_mdns(station_ip)

    # Watchdog de la tâche principale : créé avant la synchro NTP pour
    # couvrir aussi une éventuelle blocage DNS/NTP au démarrage.
    wdt = None
    try:
        import machine as _machine
        if hasattr(_machine, "WDT"):
            wdt = _machine.WDT(0, WDT_TIMEOUT_MS)
            print("WDT OK", WDT_TIMEOUT_MS)
    except Exception as e:
        print("WDT ERR", repr(e))

    if sta.isconnected() and sync_ntp():
        ntp_synced = True
        print("NTP OK", utc_now_str())
    next_ntp_ms = time.ticks_add(time.ticks_ms(), 6 * 3600 * 1000 if ntp_synced else 10000)

    mqtt_client = None
    next_mqtt_ms = time.ticks_ms()
    next_mqtt_ping_ms = time.ticks_add(time.ticks_ms(), MQTT_PING_MS)
    led_off_ms = None
    next_wifi_ms = time.ticks_add(time.ticks_ms(), 10000)
    next_history_ms = time.ticks_add(time.ticks_ms(), HISTORY_SAMPLE_MS)
    next_gc_ms = time.ticks_add(time.ticks_ms(), 3000)
    try:
        gc.collect()
        gc.threshold(GC_THRESHOLD_BYTES)
    except Exception:
        pass

    while True:
        now_ms = time.ticks_ms()

        # Serveur web
        handle_http(srv, wdt, http_poll)
        if mdns_sock is not None:
            handle_mdns(mdns_sock, bytes([int(x) for x in station_ip.split(".")]))

        # Client MQTT : capteurs intérieur et extérieur
        if mqtt_client is None:
            if sta.isconnected() and time.ticks_diff(time.ticks_ms(), next_mqtt_ms) >= 0:
                client = None
                try:
                    client = MQTTClient(
                        MQTT_CLIENT_ID, MQTT_HOST,
                        port=MQTT_PORT, keepalive=MQTT_KEEPALIVE)
                    client.set_callback(on_mqtt_message)
                    client.connect(timeout=3)
                    client.subscribe(MQTT_TOPIC_BYTES)
                    client.subscribe(MQTT_TOPIC_WIND_BYTES)
                    mqtt_client = client
                    next_mqtt_ping_ms = time.ticks_add(time.ticks_ms(), MQTT_PING_MS)
                    if last_temp is None:
                        last_error = "en attente MQTT"
                    else:
                        last_error = None
                    print("MQTT OK", MQTT_HOST, MQTT_TOPIC, MQTT_TOPIC_WIND)
                except Exception as e:
                    # Ferme le socket éventuellement créé avant l'échec pour
                    # ne pas laisser de PCB lwIP en attente du ramasse-miettes.
                    try:
                        if client is not None and getattr(client, "sock", None):
                            client.sock.close()
                    except Exception:
                        pass
                    mqtt_client = None
                    last_error = "MQTT: %s" % e
                    print("MQTT ERR", e)
                    next_mqtt_ms = time.ticks_add(time.ticks_ms(), MQTT_RECONNECT_MS)
        else:
            try:
                if not sta.isconnected():
                    raise OSError("WiFi down")
                mqtt_client.check_msg()
                if time.ticks_diff(time.ticks_ms(), next_mqtt_ping_ms) >= 0:
                    if _mqtt_ping_nonblocking(mqtt_client):
                        next_mqtt_ping_ms = time.ticks_add(
                            time.ticks_ms(), MQTT_PING_MS)
                    else:
                        # Réessaie dans 1 s sans bloquer si le tampon lwIP
                        # est temporairement plein (client web lent/WAN).
                        next_mqtt_ping_ms = time.ticks_add(
                            time.ticks_ms(), 1000)
            except Exception as e:
                print("MQTT LOST", e)
                try:
                    mqtt_client.disconnect()
                except Exception:
                    pass
                mqtt_client = None
                last_error = "MQTT déconnecté"
                next_mqtt_ms = time.ticks_add(time.ticks_ms(), MQTT_RECONNECT_MS)

        if mqtt_event_pending:
            mqtt_event_pending = False
            led.value(LED_ON)
            led_off_ms = time.ticks_add(time.ticks_ms(), LED_ON_MS)

        # --- Sécurités automatiques ---
        if control_mode != "stop":
            now_safe = time.ticks_ms()
            if web_last_seen_ms is None:
                web_last_seen_ms = now_safe
            if (web_watchdog_enabled and
                    time.ticks_diff(now_safe, web_last_seen_ms) >=
                    int(float(web_watchdog_hours) * 3600000.0)):
                enter_stop_mode()
                safety_status = (
                    "Arrêt sécurité : aucune connexion web depuis %.1f h" %
                    float(web_watchdog_hours))
                auto_msg = safety_status
                mpc_status = safety_status
                print("SAFETY STOP WEB")
            elif (temp_stop_enabled and last_temp is not None and
                    indoor_sensor_ok(now_safe) and
                    float(last_temp) > float(temp_stop_c)):
                enter_stop_mode()
                safety_status = (
                    "Arrêt sécurité : température intérieure %.1f °C > seuil %.1f °C" %
                    (float(last_temp), float(temp_stop_c)))
                auto_msg = safety_status
                mpc_status = safety_status
                print("SAFETY STOP TEMP %.1f" % float(last_temp))

        # --- Régulation automatique (Régulation / Jour-Nuit) / manuelle ---
        now_ctrl = time.ticks_ms()
        if control_mode in ("auto", "day_night"):
            ok_in = indoor_sensor_ok(now_ctrl)
            lost_in = indoor_sensor_lost(now_ctrl)
            if not ok_in and lost_in and not failsafe_active:
                failsafe_active = True
                pending_group2 = None
                pending_group1 = (4, 0, "failsafe")
                next_periodic_ms = time.ticks_add(now_ctrl, CONTROL_PERIOD_MS)
                _reset_circulator_state()
                mpc_status = "Capteur intérieur perdu : HORS GEL 0 %"
                print("CTRL INDOOR LOST -> HORS GEL 0%")
            elif ok_in and failsafe_active:
                failsafe_active = False
                _reset_circulator_state()
                reset_mpc_runtime()
                mpc_status = "Capteur intérieur revenu : reprise MPC"
                next_periodic_ms = now_ctrl
                print("CTRL INDOOR OK -> MPC")
            if ok_in and mpc_status == "en attente capteur intérieur":
                next_periodic_ms = now_ctrl

            if (next_periodic_ms is not None and pending_group1 is None and
                    pending_group2 is None and
                    time.ticks_diff(now_ctrl, next_periodic_ms) >= 0):
                if not ok_in:
                    if lost_in:
                        failsafe_active = True
                        _reset_circulator_state()
                        pending_group1 = (4, 0, "failsafe")
                        next_periodic_ms = time.ticks_add(now_ctrl, CONTROL_PERIOD_MS)
                        mpc_status = "Capteur intérieur perdu : HORS GEL 0 %"
                    else:
                        mpc_status = "en attente capteur intérieur"
                        next_periodic_ms = time.ticks_add(now_ctrl, 30000)
                else:
                    text_arg = ext_temp if outdoor_sensor_ok(now_ctrl) else None
                    u_prev = active_cmd_pct
                    if u_prev is None:
                        u_prev = last_sent_setpoint
                    if control_mode == "day_night":
                        base_sp, _dn_phase = current_day_night()
                    else:
                        base_sp = float(auto_setpoint_c)
                    target_sp = float(base_sp)
                    command_forced_zero = False
                    if hyst_enabled:
                        delta = float(hyst_delta_c)
                        upper = float(base_sp) + delta
                        lower = float(base_sp) - delta
                        if circulator_on is None:
                            if float(last_temp) <= lower:
                                circulator_on = True
                            else:
                                circulator_on = False
                            circulator_last_switch_ms = now_ctrl
                        elapsed_ms = 0
                        if circulator_last_switch_ms is not None:
                            elapsed_ms = time.ticks_diff(
                                now_ctrl, circulator_last_switch_ms)
                        if circulator_on:
                            if (float(last_temp) >= upper and
                                    elapsed_ms >= int(hyst_min_on_min) * 60000):
                                circulator_on = False
                                circulator_last_switch_ms = now_ctrl
                        else:
                            if (float(last_temp) <= lower and
                                    elapsed_ms >= int(hyst_min_off_min) * 60000):
                                circulator_on = True
                                circulator_last_switch_ms = now_ctrl
                                reset_mpc_runtime()
                        if not circulator_on:
                            command_forced_zero = True
                            last_auto_pct = 0
                            mpc_status = (
                                "Cyclage : circulateur ARRET (Tint %.1f, "
                                "plage %.1f..%.1f C)" % (
                                    float(last_temp), lower, upper))
                            pending_group1 = (auto_mode, 0, "mpc")
                        else:
                            target_sp = upper
                    if not command_forced_zero:
                        try:
                            text_slope = 0.0
                            if text_arg is not None:
                                text_slope = estimate_text_slope_c_per_h(
                                    now_ctrl,
                                    int(float(text_trend_window_h) * 3600000.0))
                            last_text_slope_c_per_h = text_slope
                            u_raw, model = mpc.compute(
                                last_temp, text_arg, target_sp, max_cmd_pct,
                                u_prev, text_slope)
                            u_int = int(round(u_raw))
                            if u_int < 0:
                                u_int = 0
                            max_i = int(max_cmd_pct)
                            if u_int > max_i:
                                u_int = max_i
                            if u_int > 100:
                                u_int = 100
                            if (hyst_enabled and circulator_on and u_int > 0 and
                                    int(hyst_min_cmd_pct) > 0 and
                                    u_int < int(hyst_min_cmd_pct)):
                                u_int = int(hyst_min_cmd_pct)
                                if u_int > max_i:
                                    u_int = max_i
                                if u_int > 100:
                                    u_int = 100
                            if hyst_enabled and circulator_on and u_int <= 0:
                                elapsed_on = 0
                                if circulator_last_switch_ms is not None:
                                    elapsed_on = time.ticks_diff(
                                        now_ctrl, circulator_last_switch_ms)
                                if elapsed_on < int(hyst_min_on_min) * 60000:
                                    hold = int(hyst_min_cmd_pct)
                                    if (active_cmd_pct is not None and
                                            int(active_cmd_pct) > hold):
                                        hold = int(active_cmd_pct)
                                    if hold < 1:
                                        hold = 1
                                    u_int = hold
                                    if u_int > max_i:
                                        u_int = max_i
                                    if u_int > 100:
                                        u_int = 100
                            last_auto_pct = u_int
                            last_auto_model = model
                            if model == "reduced":
                                if hyst_enabled:
                                    mpc_status = (
                                        "MPC Tint seul (cible %.1f C) : "
                                        "%.1f -> %d %%" % (
                                            target_sp, float(last_temp), u_int))
                                else:
                                    mpc_status = "MPC Tint seul : %.1f -> %d %%" % (
                                        float(last_temp), u_int)
                            else:
                                if hyst_enabled:
                                    mpc_status = (
                                        "MPC complet (cible %.1f C) : "
                                        "%.1f -> %d %%" % (
                                            target_sp, float(last_temp), u_int))
                                else:
                                    mpc_status = "MPC complet : %.1f -> %d %%" % (
                                        float(last_temp), u_int)
                            pending_group1 = (auto_mode, u_int, "mpc")
                        except Exception as e:
                            mpc_status = "Erreur MPC : %s" % e
                            print("MPC ERR", repr(e))
                            pending_group1 = (4, 0, "failsafe")
                            failsafe_active = True
                    next_periodic_ms = time.ticks_add(now_ctrl, CONTROL_PERIOD_MS)
        elif control_mode == "manual":
            # Mode manuel : auto-répétition de la dernière commande manuelle
            if (last_manual_mode is not None and pending_group1 is None and
                    pending_group2 is None and next_auto_ms is not None and
                    time.ticks_diff(now_ctrl, next_auto_ms) >= 0):
                pending_group1 = (last_manual_mode, last_manual_setpoint, "repeat")
                next_auto_ms = time.ticks_add(next_auto_ms, AUTO_REPEAT_PERIOD_MS)
                if time.ticks_diff(now_ctrl, next_auto_ms) >= 0:
                    next_auto_ms = time.ticks_add(now_ctrl, AUTO_REPEAT_PERIOD_MS)
        # Mode Arrêt : aucun nouvel envoi de commande (seule la commande
        # HORS GEL 0 % émise au passage dans le mode est terminée).

        # Commande ERS : groupe 1 puis groupe 2 30 s plus tard, sans bloquer
        # le serveur web pendant l'attente.
        if pending_group1 is not None:
            mode, setpoint, source = pending_group1
            pending_group1 = None
            last_sent_setpoint = setpoint
            last_sent_mode = mode
            active_cmd_pct = setpoint
            active_cmd_mode = mode
            if (source in ("mpc", "failsafe") and
                    control_mode in ("auto", "day_night") and
                    last_temp is not None):
                try:
                    mpc.record_water_command(setpoint, last_temp)
                except Exception as e:
                    print("MPC REC ERR", repr(e))
            cmd_start_ms = time.ticks_ms()
            last_cmd_start_ms = cmd_start_ms
            if source == "manual":
                last_manual_mode = mode
                last_manual_setpoint = setpoint
                next_auto_ms = time.ticks_add(cmd_start_ms, AUTO_REPEAT_PERIOD_MS)
                cmd_status = "%s %d%% : groupe 1/2 envoyé" % (
                    MODE_NAMES[mode], setpoint)
                print("ERS MANUAL GROUP1 mode=%d setpoint=%d battery=%d" % (
                    mode, setpoint, ERS_BATTERY))
            elif source == "repeat":
                cmd_status = "%s %d%% (répétition) : groupe 1/2 envoyé" % (
                    MODE_NAMES[mode], setpoint)
                print("ERS REPEAT GROUP1 mode=%d setpoint=%d battery=%d" % (
                    mode, setpoint, ERS_BATTERY))
            elif source == "mpc":
                cmd_status = "Auto %s %d%% : groupe 1/2 envoyé" % (
                    MODE_NAMES[mode], setpoint)
                print("ERS AUTO GROUP1 mode=%d setpoint=%d battery=%d" % (
                    mode, setpoint, ERS_BATTERY))
            elif source == "stop":
                cmd_status = "HORS GEL 0% (arrêt) : groupe 1/2 envoyé"
                print("ERS STOP GROUP1 mode=4 setpoint=0 battery=%d" % (
                    ERS_BATTERY))
            else:
                cmd_status = "Auto HORS GEL 0% : groupe 1/2 envoyé"
                print("ERS FAILSAFE GROUP1 mode=4 setpoint=0 battery=%d" % (
                    ERS_BATTERY))
            cmd_start_us = time.ticks_us()
            send_ers_group(mode, setpoint)
            if ERS_CUT_WIFI_DURING_TX:
                next_wifi_ms = time.ticks_add(time.ticks_ms(), 10000)
            pending_group2 = (
                mode,
                setpoint,
                time.ticks_add(cmd_start_us, ERS_COMMAND_INTERVAL_US),
                source,
            )

        if pending_group2 is not None:
            mode, setpoint, deadline_us, source = pending_group2
            if time.ticks_diff(time.ticks_us(), deadline_us) >= 0:
                pending_group2 = None
                send_ers_group(mode, setpoint)
                if ERS_CUT_WIFI_DURING_TX:
                    next_wifi_ms = time.ticks_add(time.ticks_ms(), 10000)
                if source == "manual":
                    cmd_status = "%s %d%% : envoyé (2 groupes)" % (
                        MODE_NAMES[mode], setpoint)
                    print("ERS MANUAL GROUP2 mode=%d setpoint=%d battery=%d" % (
                        mode, setpoint, ERS_BATTERY))
                elif source == "repeat":
                    cmd_status = "%s %d%% (répétition) : envoyé (2 groupes)" % (
                        MODE_NAMES[mode], setpoint)
                    print("ERS REPEAT GROUP2 mode=%d setpoint=%d battery=%d" % (
                        mode, setpoint, ERS_BATTERY))
                elif source == "mpc":
                    cmd_status = "Auto %s %d%% : envoyé (2 groupes)" % (
                        MODE_NAMES[mode], setpoint)
                    print("ERS AUTO GROUP2 mode=%d setpoint=%d battery=%d" % (
                        mode, setpoint, ERS_BATTERY))
                elif source == "stop":
                    cmd_status = "HORS GEL 0% (arrêt) : envoyé (2 groupes)"
                    print("ERS STOP GROUP2 mode=4 setpoint=0 battery=%d" % (
                        ERS_BATTERY))
                else:
                    cmd_status = "Auto HORS GEL 0% : envoyé (2 groupes)"
                    print("ERS FAILSAFE GROUP2 mode=4 setpoint=0 battery=%d" % (
                        ERS_BATTERY))

        # Extinction de la LED après 200 ms
        if led_off_ms is not None and time.ticks_diff(time.ticks_ms(), led_off_ms) >= 0:
            led.value(LED_OFF)
            led_off_ms = None

        # Échantillonnage de l'historique graphique toutes les 30 s
        if time.ticks_diff(time.ticks_ms(), next_history_ms) >= 0:
            sample_ms = time.ticks_ms()
            next_history_ms = time.ticks_add(next_history_ms, HISTORY_SAMPLE_MS)
            if time.ticks_diff(sample_ms, next_history_ms) >= 0:
                next_history_ms = time.ticks_add(sample_ms, HISTORY_SAMPLE_MS)
            record_history_sample(sample_ms)

        # Estimation indicative des paramètres du modèle (info uniquement)
        update_estimator(time.ticks_ms())

        # Collecte mémoire périodique (serveur web + MQTT + historique)
        if time.ticks_diff(time.ticks_ms(), next_gc_ms) >= 0:
            gc.collect()
            next_gc_ms = time.ticks_add(time.ticks_ms(), 3000)

        # Reconnexion WiFi périodique si nécessaire (pas en mode AP)
        if (not wifi_ap_mode and not sta.isconnected() and
                time.ticks_diff(time.ticks_ms(), next_wifi_ms) >= 0):
            print("WIFI reconnect...")
            sta.disconnect()
            sta.connect(WIFI_SSID, WIFI_PASSWORD)
            next_wifi_ms = time.ticks_add(time.ticks_ms(), 10000)

        if sta.isconnected():
            new_ip = sta.ifconfig()[0]
            if new_ip != "0.0.0.0" and new_ip != station_ip:
                station_ip = new_ip
                if USE_CUSTOM_MDNS and mdns_sock is None:
                    mdns_sock = start_mdns(station_ip)
            if time.ticks_diff(time.ticks_ms(), next_ntp_ms) >= 0:
                if sync_ntp():
                    if not ntp_synced:
                        print("NTP OK", utc_now_str())
                    ntp_synced = True
                    next_ntp_ms = time.ticks_add(time.ticks_ms(), 6 * 3600 * 1000)
                else:
                    next_ntp_ms = time.ticks_add(time.ticks_ms(), 10000)

        # Horodate le démarrage courant une fois l'horloge NTP stabilisée
        # (l'écriture se fait une seule fois par démarrage).
        if ntp_synced and _boot_log_stamped is None:
            _boot_log_stamp()

        if wifi_reboot_ms is not None and time.ticks_diff(
                time.ticks_ms(), wifi_reboot_ms) >= 0:
            wifi_reboot_ms = None
            print("WIFI REBOOT")
            try:
                import machine as _mreset
                _mreset.reset()
            except Exception:
                pass

        if wdt is not None:
            try:
                wdt.feed()
            except Exception as e:
                print("WDT FEED ERR", repr(e))
                wdt = None
        # Laisse du temps aux tâches WiFi/lwIP et évite les exceptions
        # EAGAIN répétées d'accept()/recvfrom() à chaque tour.
        try:
            if _http_clients:
                time.sleep_ms(1)
            else:
                time.sleep_ms(5)
        except Exception:
            time.sleep_ms(5)


def run_app():
    "Relance automatiquement l'application en cas d'erreur non gérée."
    import sys
    while True:
        try:
            main()
        except Exception as e:
            print("APP CRASH", repr(e))
            try:
                sys.print_exception(e)
            except Exception:
                pass
            try:
                with open("/error.log", "w") as f:
                    f.write(repr(e))
                    f.write("\n")
                    try:
                        sys.print_exception(e, f)
                    except Exception:
                        pass
            except Exception:
                pass
            time.sleep_ms(500)
            try:
                import machine
                machine.reset()
            except Exception:
                time.sleep(2)


run_app()
