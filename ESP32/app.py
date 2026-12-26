# Moniteur chaudière ERS / capteur d'environnement intérieur sur ESP32
# --------------------------------------------------------------------
# - Capteur d'environnement intérieur via MQTT : 192.168.1.7:1883,
#   topic "tele/LAMPESALON/SENSOR" (JSON Tasmota BME280/BMP280)
# - LED intégrée : GPIO22 (active LOW sur cette carte), allumée 200 ms à
#   chaque mesure valide reçue par MQTT
# - WiFi station : DOMOTIC / Hello!?123
# - Serveur web HTTP port 80 :
#     compteur 16 bits des lectures valides (0..65535, rebouclé)
#     température, humidité (BME280), pression
# - Sortie série 115200 bauds :
#     TEMP=17.20,HUM=55.80,PRESS=1011.33   (BME280)
#     TEMP=17.20,PRESS=1011.33             (BMP280)

from machine import Pin
import array
import gc
import network
import ntptime
import socket
import time
import ers_tx
from umqtt.simple import MQTTClient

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
HTTP_PORT = 80

# Capteurs d'environnement intérieur et extérieur sur le serveur MQTT
MQTT_HOST = "192.168.1.7"
MQTT_PORT = 1883
MQTT_TOPIC = "tele/LAMPESALON/SENSOR"
MQTT_TOPIC_BYTES = MQTT_TOPIC.encode()
MQTT_TOPIC_WIND = "tele/WIND/SENSOR"
MQTT_TOPIC_WIND_BYTES = MQTT_TOPIC_WIND.encode()
MQTT_CLIENT_ID = b"ers-sensor-esp32"
MQTT_KEEPALIVE = 60
MQTT_RECONNECT_MS = 5000
MQTT_PING_MS = 20000

# Historique graphique : 3 heures, un échantillon toutes les 30 s
HISTORY_WINDOW_MS = 3 * 3600 * 1000
HISTORY_SAMPLE_MS = 30000
HISTORY_MAX_SAMPLES = HISTORY_WINDOW_MS // HISTORY_SAMPLE_MS + 2
TEMP_SENTINEL = -32768
MAX_CMD_EVENTS = 256

# Découverte automatique par mDNS : http://ers-sensor.local/
MDNS_HOSTNAME = "ers-sensor"
MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
MDNS_TTL = 120
# Sur ESP32 MicroPython, le répondeur mDNS est intégré (port 5353 déjà occupé) :
# on utilise network.hostname() au lieu du répondeur maison.
USE_CUSTOM_MDNS = False

SDA_PIN = 21
SCL_PIN = 19
I2C_FREQ = 100000

# LED intégrée ESP32 : GPIO22 sur cette carte, active à l'état bas.
# Mettre LED_ACTIVE_LOW = False si la LED de votre carte est active à l'état haut.
LED_PIN = 22
LED_ACTIVE_LOW = True
LED_ON = 0 if LED_ACTIVE_LOW else 1
LED_OFF = 1 if LED_ACTIVE_LOW else 0
LED_ON_MS = 200
READ_PERIOD_MS = 1000

# Commande chaudière depuis la page web : batterie toujours OK (0).
ERS_BATTERY = 0
ERS_COMMAND_INTERVAL_US = 30000000  # 30 s entre débuts des 2 groupes
# Par défaut le WiFi reste actif pendant l'émission (RMT n'est pas perturbé).
# Mettre True pour couper le WiFi uniquement pendant chaque groupe.
ERS_CUT_WIFI_DURING_TX = False
AUTO_REPEAT_PERIOD_MS = 10 * 60 * 1000  # renvoi auto toutes les 10 min
MODE_NAMES = {0: "ECO", 3: "CONFORT", 4: "HORS GEL"}

REG_ID = 0xD0
REG_CALIB = 0x88      # 0x88..0x9F : 24 octets (T + P)
REG_CALIB_H1 = 0xA1   # BME280 uniquement
REG_CALIB_H2 = 0xE1   # BME280 : 0xE1..0xE7 (7 octets)
REG_STATUS = 0xF3
REG_CTRL_HUM = 0xF2
REG_CTRL_MEAS = 0xF4
REG_CONFIG = 0xF5
REG_DATA = 0xF7       # 6 octets (BMP280) ou 8 octets (BME280)

CHIP_NAMES = {
    0x58: "BMP280",
    0x60: "BME280",
}

# --- État global du capteur / page web ---
valid_count = 0          # compteur 16 bits : 0..65535
last_temp = None
last_hum = None
last_press = None
last_error = "en attente MQTT"
last_read_utc = "--"     # heure UTC de la dernière lecture valide
ntp_synced = False
mqtt_event_pending = False  # clignotement LED sur mesure MQTT valide

# Environnement extérieur (topic tele/WIND/SENSOR)
ext_temp = None
ext_hum = None
ext_dew = None
ext_temp_unit = "C"
ext_last_read_utc = "--"
wind_speed_act = None
wind_speed_avg = None
wind_speed_max = None
wind_dir_card = None
wind_dir_deg = None
wind_speed_unit = "m/s"

# État de la commande ERS déclenchée depuis la page web
cmd_status = "Aucune commande"
pending_group1 = None    # (mode, setpoint, is_auto)
pending_group2 = None    # (mode, setpoint, deadline_us, is_auto)
last_sent_setpoint = 0   # dernière consigne envoyée, affichée dans le formulaire
last_cmd_start_ms = None # T0 du 1er groupe de la dernière commande
last_manual_mode = None  # dernière commande manuelle (pour l'auto-répétition)
last_manual_setpoint = 0
next_auto_ms = None      # échéance du prochain renvoi automatique

# Historique circulaire des mesures (30 s) et des consignes envoyées
history_t = array.array('i', [0] * HISTORY_MAX_SAMPLES)
history_in = array.array('h', [TEMP_SENTINEL] * HISTORY_MAX_SAMPLES)
history_out = array.array('h', [TEMP_SENTINEL] * HISTORY_MAX_SAMPLES)
history_head = 0
history_count = 0
cmd_t = array.array('i', [0] * MAX_CMD_EVENTS)
cmd_sp = array.array('h', [0] * MAX_CMD_EVENTS)
cmd_head = 0
cmd_count = 0


def _u16(data, i):
    return data[i] | (data[i + 1] << 8)


def _s16(data, i):
    v = data[i] | (data[i + 1] << 8)
    return v - 65536 if v >= 32768 else v


class BMx280:
    def __init__(self, i2c, addr, chip_id):
        self.i2c = i2c
        self.addr = addr
        self.chip_id = chip_id
        self.is_bme = (chip_id == 0x60)
        self._load_calibration()
        self.i2c.writeto_mem(self.addr, REG_CONFIG, b"\x00")

    def _read_regs(self, reg, n):
        return self.i2c.readfrom_mem(self.addr, reg, n)

    def _load_calibration(self):
        c = self._read_regs(REG_CALIB, 24)
        self.dig_T1 = _u16(c, 0)
        self.dig_T2 = _s16(c, 2)
        self.dig_T3 = _s16(c, 4)
        self.dig_P1 = _u16(c, 6)
        self.dig_P2 = _s16(c, 8)
        self.dig_P3 = _s16(c, 10)
        self.dig_P4 = _s16(c, 12)
        self.dig_P5 = _s16(c, 14)
        self.dig_P6 = _s16(c, 16)
        self.dig_P7 = _s16(c, 18)
        self.dig_P8 = _s16(c, 20)
        self.dig_P9 = _s16(c, 22)
        self.t_fine = 0

        if self.is_bme:
            self.dig_H1 = self._read_regs(REG_CALIB_H1, 1)[0]
            h = self._read_regs(REG_CALIB_H2, 7)
            self.dig_H2 = _s16(h, 0)
            self.dig_H3 = h[2]

            h4 = (h[3] << 4) | (h[4] & 0x0F)
            if h4 & 0x0800:
                h4 -= 0x1000
            self.dig_H4 = h4

            h5 = (h[5] << 4) | (h[4] >> 4)
            if h5 & 0x0800:
                h5 -= 0x1000
            self.dig_H5 = h5

            h6 = h[6]
            if h6 >= 128:
                h6 -= 256
            self.dig_H6 = h6

    def _compensate_temperature(self, adc_T):
        var1 = (adc_T / 16384.0 - self.dig_T1 / 1024.0) * self.dig_T2
        var2 = ((adc_T / 131072.0 - self.dig_T1 / 8192.0) ** 2) * self.dig_T3
        self.t_fine = int(var1 + var2)
        return (var1 + var2) / 5120.0

    def _compensate_pressure(self, adc_P):
        var1 = self.t_fine / 2.0 - 64000.0
        var2 = var1 * var1 * self.dig_P6 / 32768.0
        var2 = var2 + var1 * self.dig_P5 * 2.0
        var2 = var2 / 4.0 + self.dig_P4 * 65536.0
        var1 = (self.dig_P3 * var1 * var1 / 524288.0 + self.dig_P2 * var1) / 524288.0
        var1 = (1.0 + var1 / 32768.0) * self.dig_P1
        if var1 == 0:
            return None
        p = 1048576.0 - adc_P
        p = (p - var2 / 4096.0) * 6250.0 / var1
        var1 = self.dig_P9 * p * p / 2147483648.0
        var2 = p * self.dig_P8 / 32768.0
        p = p + (var1 + var2 + self.dig_P7) / 16.0
        return p / 100.0  # hPa

    def _compensate_humidity(self, adc_H):
        var_H = self.t_fine - 76800.0
        if var_H == 0.0:
            return 0.0
        var_H = (adc_H - (self.dig_H4 * 64.0 + self.dig_H5 / 16384.0 * var_H)) * (
            self.dig_H2 / 65536.0 * (
                1.0 + self.dig_H6 / 67108864.0 * var_H *
                (1.0 + self.dig_H3 / 67108864.0 * var_H)
            )
        )
        var_H = var_H * (1.0 - self.dig_H1 * var_H / 524288.0)
        if var_H < 0.0:
            return 0.0
        if var_H > 100.0:
            return 100.0
        return var_H

    def read(self):
        if self.is_bme:
            self.i2c.writeto_mem(self.addr, REG_CTRL_HUM, b"\x01")
        self.i2c.writeto_mem(self.addr, REG_CTRL_MEAS, b"\x25")
        time.sleep_ms(20)

        n = 8 if self.is_bme else 6
        data = self._read_regs(REG_DATA, n)

        adc_P = (data[0] << 12) | (data[1] << 4) | (data[2] >> 4)
        adc_T = (data[3] << 12) | (data[4] << 4) | (data[5] >> 4)

        temp_c = self._compensate_temperature(adc_T)
        press_hpa = self._compensate_pressure(adc_P)
        hum_pct = None
        if self.is_bme:
            adc_H = (data[6] << 8) | data[7]
            hum_pct = self._compensate_humidity(adc_H)
        return temp_c, hum_pct, press_hpa


def detect_sensor(i2c):
    for addr in (0x76, 0x77):
        try:
            chip_id = i2c.readfrom_mem(addr, REG_ID, 1)[0]
            if chip_id in CHIP_NAMES:
                return addr, chip_id
        except OSError:
            pass
    return None, None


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
    """Extrait (temp, hum, press) d'un payload JSON Tasmota (BME280/BMP280)."""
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
    """Extrait température/humidité/vent du payload Tasmota de tele/WIND/SENSOR."""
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
    global last_read_utc, mqtt_event_pending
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


def record_history_sample(now_ms):
    global history_head, history_count
    history_t[history_head] = now_ms
    history_in[history_head] = (
        TEMP_SENTINEL if last_temp is None else int(round(last_temp * 100))
    )
    history_out[history_head] = (
        TEMP_SENTINEL if ext_temp is None else int(round(ext_temp * 100))
    )
    history_head = (history_head + 1) % HISTORY_MAX_SAMPLES
    if history_count < HISTORY_MAX_SAMPLES:
        history_count += 1


def record_setpoint_event(now_ms, setpoint):
    global cmd_head, cmd_count
    if cmd_count > 0:
        last_idx = (cmd_head - 1) % MAX_CMD_EVENTS
        if cmd_sp[last_idx] == setpoint:
            return
    cmd_t[cmd_head] = now_ms
    cmd_sp[cmd_head] = setpoint
    cmd_head = (cmd_head + 1) % MAX_CMD_EVENTS
    if cmd_count < MAX_CMD_EVENTS:
        cmd_count += 1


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


def build_data_json():
    return json.dumps({
        "utc": utc_now_str(),
        "valid_count": valid_count,
        "last_read_utc": last_read_utc,
        "int_temp": _fmt2(last_temp),
        "int_hum": _fmt2(last_hum),
        "int_press": _fmt2(last_press),
        "ext_temp": _fmt2(ext_temp),
        "ext_unit": _temp_unit_text(ext_temp_unit),
        "ext_hum": _fmt2(ext_hum),
        "wind_act": _fmt2(wind_speed_act),
        "wind_avg": _fmt2(wind_speed_avg),
        "wind_max": _fmt2(wind_speed_max),
        "wind_unit": wind_speed_unit or "",
        "wind_dir": _wind_dir_text(),
        "ext_last_utc": ext_last_read_utc,
        "err": "Aucune" if last_error is None else last_error,
        "status": _status_text(),
        "elapsed": _elapsed_text(),
        "last_sent_setpoint": last_sent_setpoint,
    })


def build_history_json():
    now_ms = time.ticks_ms()
    win_s = HISTORY_WINDOW_MS // 1000
    parts = ['{"window":', str(win_s), ',"samples":[']
    start = (history_head - history_count) % HISTORY_MAX_SAMPLES
    first = True
    for k in range(history_count):
        idx = (start + k) % HISTORY_MAX_SAMPLES
        sample_ms = history_t[idx]
        if time.ticks_diff(now_ms, sample_ms) > HISTORY_WINDOW_MS:
            continue
        age_s = -time.ticks_diff(now_ms, sample_ms) / 1000.0
        tin = history_in[idx]
        tout = history_out[idx]
        tin_s = "null" if tin == TEMP_SENTINEL else "%.2f" % (tin / 100.0)
        tout_s = "null" if tout == TEMP_SENTINEL else "%.2f" % (tout / 100.0)
        if not first:
            parts.append(",")
        first = False
        parts.append("[%.1f,%s,%s]" % (age_s, tin_s, tout_s))
    parts.append('],"setpoints":[')
    if cmd_count > 0:
        cstart = (cmd_head - cmd_count) % MAX_CMD_EVENTS
        anchor_t = None
        anchor_v = 0
        events = []
        for k in range(cmd_count):
            idx = (cstart + k) % MAX_CMD_EVENTS
            t = cmd_t[idx]
            v = cmd_sp[idx]
            if time.ticks_diff(now_ms, t) > HISTORY_WINDOW_MS:
                anchor_t = t
                anchor_v = v
            else:
                events.append((t, v))
        if anchor_t is not None:
            events.insert(0, (anchor_t, anchor_v))
        first = True
        for t, v in events:
            age_s = -time.ticks_diff(now_ms, t) / 1000.0
            if not first:
                parts.append(",")
            first = False
            parts.append("[%.1f,%d]" % (age_s, v))
    parts.append("]}")
    return "".join(parts)


def build_page():
    now_utc = utc_now_str()
    err = "" if last_error is None else last_error
    err_s = err if err else "Aucune"
    status_s = _status_text()
    elapsed_s = _elapsed_text()
    style_css = (
        "body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;"
        "background:#eef2f7;color:#1f2937;margin:0;padding:18px;}"
        ".wrap{max-width:960px;margin:0 auto;}"
        "h1{text-align:center;color:#0f4c81;margin:0 0 6px;font-size:28px;}"
        ".clock{text-align:center;font-size:15px;color:#475569;margin:0 0 16px;}"
        "h2{font-size:17px;color:#0f4c81;margin:0 0 10px;}"
        ".card{background:#fff;border-radius:12px;"
        "box-shadow:0 2px 10px rgba(0,0,0,.08);padding:14px 18px;"
        "margin-bottom:14px;}"
        ".line{margin:7px 0;line-height:1.5;font-size:15px;}"
        ".sub{margin:8px 0 0;color:#64748b;font-size:13px;}"
        ".val{font-weight:600;color:#0f172a;}"
        ".err{color:#b91c1c;}"
        "form{display:flex;flex-wrap:wrap;gap:10px;align-items:center;"
        "margin:8px 0 12px;}"
        "label{font-size:14px;}"
        "select,input{font-size:15px;padding:7px 9px;border:1px solid #cbd5e1;"
        "border-radius:7px;background:#fff;color:#0f172a;margin-left:4px;}"
        "input[type=number]{width:80px;}"
        "button{background:#0f4c81;color:#fff;border:0;border-radius:7px;"
        "padding:8px 16px;font-size:15px;cursor:pointer;}"
        "button:hover{background:#0b3a63;}"
        "canvas{width:100%;max-width:900px;height:auto;display:block;"
        "margin:0 auto;border-radius:8px;}"
        "@media(max-width:600px){body{padding:10px;}.card{padding:12px;}"
        "h1{font-size:23px;}}"
    )
    int_html = (
        "<p class='line'>Intérieur : Température : "
        "<span class='val' id='int_temp'>%s</span> °C | "
        "Humidité : <span class='val' id='int_hum'>%s</span> %% | "
        "Pression : <span class='val' id='int_press'>%s</span> hPa</p>"
        % (_fmt2(last_temp), _fmt2(last_hum), _fmt2(last_press))
    )
    ext_html = (
        "<p class='line'>Extérieur : Température : "
        "<span class='val' id='ext_temp'>%s</span> <span id='ext_unit'>%s</span> | "
        "Humidité : <span class='val' id='ext_hum'>%s</span> %%</p>"
        "<p class='line'>Vent : actuel <span class='val' id='wind_act'>%s</span> "
        "<span id='wind_unit'>%s</span> | moyen <span class='val' id='wind_avg'>%s</span> | "
        "rafale <span class='val' id='wind_max'>%s</span> | direction "
        "<span class='val' id='wind_dir'>%s</span></p>"
        "<p class='sub'>Dernière lecture extérieure UTC : "
        "<span id='ext_last_utc'>%s</span></p>"
        % (_fmt2(ext_temp), _temp_unit_text(ext_temp_unit), _fmt2(ext_hum),
           _fmt2(wind_speed_act), wind_speed_unit, _fmt2(wind_speed_avg),
           _fmt2(wind_speed_max), _wind_dir_text(), ext_last_read_utc)
    )
    html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<noscript><meta http-equiv='refresh' content='1'></noscript>"
        "<title>ERS-SENSOR</title><style>%s</style></head>"
        "<body><div class='wrap'>"
        "<h1>ERS-SENSOR</h1>"
        "<p class='clock'>Heure UTC : <span id='utc'>%s</span></p>"
        "<div class='card'>"
        "<h2>Environnement intérieur</h2>"
        "%s"
        "<p class='sub'>Lectures valides : <span id='valid_count'>%d</span> | "
        "Dernière lecture UTC : <span id='last_read_utc'>%s</span></p>"
        "</div>"
        "<div class='card'>"
        "<h2>Environnement extérieur</h2>"
        "%s"
        "</div>"
        "<div class='card'>"
        "<h2>État</h2>"
        "<p class='line'>Erreur : <span id='err' class='err'>%s</span></p>"
        "<p class='line'>Batterie : <span class='val'>OK</span></p>"
        "</div>"
        "<div class='card'>"
        "<h2>Commande chaudière</h2>"
        "<form method='get' action='/cmd'>"
        "<label>Mode : <select id='mode' name='mode'>"
        "<option value='0'>ECO / réduit</option>"
        "<option value='3'>CONFORT</option>"
        "<option value='4'>HORS GEL</option>"
        "</select></label>"
        "<label>Consigne : <input id='consigne' type='number' name='consigne' "
        "min='0' max='100' value='%d'> %%</label>"
        "<button type='submit'>Envoyer</button>"
        "</form>"
        "<p class='line'>Commande : <span id='cmd_status'>%s</span></p>"
        "<p class='line'>Temps depuis la dernière consigne : "
        "<span id='elapsed'>%s</span></p>"
        "</div>"
        "<div class='card'>"
        "<h2>Températures et consignes (3 dernières heures)</h2>"
        "<canvas id='chart' width='900' height='320'></canvas>"
        "</div>"
        "<script>"
        "function setText(id,v){var e=document.getElementById(id);"
        "if(e){e.textContent=v;}}"
        "var dirty=false;"
        "var c=document.getElementById('consigne');"
        "var md=document.getElementById('mode');"
        "if(c){c.addEventListener('input',function(){dirty=true;});}"
        "if(md){md.addEventListener('change',function(){dirty=true;});}"
        "function setConsigne(v){if(!c||dirty){return;}"
        "if(document.activeElement===c){return;}"
        "var s=String(v);if(c.value!==s){c.value=s;}}"
        "function refreshData(){fetch('/data',{cache:'no-store'})"
        ".then(function(r){return r.json();}).then(function(d){"
        "setText('utc',d.utc);"
        "setText('valid_count',d.valid_count);"
        "setText('last_read_utc',d.last_read_utc);"
        "setText('int_temp',d.int_temp);"
        "setText('int_hum',d.int_hum);"
        "setText('int_press',d.int_press);"
        "setText('ext_temp',d.ext_temp);"
        "setText('ext_unit',d.ext_unit);"
        "setText('ext_hum',d.ext_hum);"
        "setText('wind_act',d.wind_act);"
        "setText('wind_unit',d.wind_unit);"
        "setText('wind_avg',d.wind_avg);"
        "setText('wind_max',d.wind_max);"
        "setText('wind_dir',d.wind_dir);"
        "setText('ext_last_utc',d.ext_last_utc);"
        "setText('err',d.err);"
        "setText('cmd_status',d.status);"
        "setText('elapsed',d.elapsed);"
        "setConsigne(d.last_sent_setpoint);"
        "}).catch(function(){});}"
        "setInterval(refreshData,1000);"
        "refreshData();"
        "var chartWindow=10800;"
        "var chartData=null;"
        "function xPos(age,left,pw,W){var a=age;"
        "if(a<-W){a=-W;}if(a>0){a=0;}return left+(a+W)/W*pw;}"
        "function drawChart(){"
        "var cv=document.getElementById('chart');if(!cv){return;}"
        "var ctx=cv.getContext('2d');var CW=cv.width;var CH=cv.height;"
        "ctx.clearRect(0,0,CW,CH);ctx.fillStyle='#ffffff';ctx.fillRect(0,0,CW,CH);"
        "var left=55;var right=55;var top=32;var bottom=34;"
        "var pw=CW-left-right;var ph=CH-top-bottom;"
        "ctx.font='12px sans-serif';"
        "if(!chartData||!chartData.samples||chartData.samples.length===0){"
        "ctx.fillStyle='#666';ctx.textAlign='center';ctx.textBaseline='middle';"
        "ctx.fillText('Pas encore de données (échantillonnage toutes les 30 s)',"
        "CW/2,CH/2);return;}"
        "var samples=chartData.samples;var W=chartWindow;"
        "var events=chartData.setpoints||[];"
        "var tmin=null;var tmax=null;"
        "for(var i=0;i<samples.length;i++){var vi=samples[i][1];"
        "var vo=samples[i][2];"
        "if(vi!==null){if(tmin===null||vi<tmin){tmin=vi;}"
        "if(tmax===null||vi>tmax){tmax=vi;}}"
        "if(vo!==null){if(tmin===null||vo<tmin){tmin=vo;}"
        "if(tmax===null||vo>tmax){tmax=vo;}}}"
        "if(tmin===null){tmin=-10;tmax=30;}else{tmin=Math.floor(tmin-1);"
        "tmax=Math.ceil(tmax+1);if(tmax-tmin<2){tmax=tmin+2;}}"
        "function yTemp(v){return top+(tmax-v)/(tmax-tmin)*ph;}"
        "function ySet(v){return top+(100-v)/100*ph;}"
        "ctx.strokeStyle='#e0e0e0';ctx.lineWidth=1;"
        "for(var g=0;g<=4;g++){var y=top+g*ph/4;ctx.beginPath();"
        "ctx.moveTo(left,y);ctx.lineTo(left+pw,y);ctx.stroke();"
        "var tv=tmax-g*(tmax-tmin)/4;ctx.fillStyle='#333';"
        "ctx.textAlign='right';ctx.textBaseline='middle';"
        "ctx.fillText(tv.toFixed(1),left-6,y);ctx.textAlign='left';"
        "ctx.fillText(String(100-g*25),left+pw+6,y);}"
        "var xl=[left,left+pw/3,left+2*pw/3,left+pw];"
        "var xlab=['-3 h','-2 h','-1 h','maintenant'];"
        "ctx.fillStyle='#333';ctx.textAlign='center';ctx.textBaseline='top';"
        "for(var k=0;k<4;k++){ctx.fillText(xlab[k],xl[k],top+ph+8);}"
        "ctx.strokeStyle='#999';ctx.beginPath();ctx.moveTo(left,top);"
        "ctx.lineTo(left,top+ph);ctx.lineTo(left+pw,top+ph);"
        "ctx.lineTo(left+pw,top);ctx.stroke();"
        "function drawTemp(idx,color){ctx.strokeStyle=color;ctx.lineWidth=2;"
        "ctx.beginPath();var started=false;for(var i=0;i<samples.length;i++){"
        "var v=samples[i][idx];if(v===null){started=false;continue;}"
        "var x=xPos(samples[i][0],left,pw,W);var y=yTemp(v);"
        "if(!started){ctx.moveTo(x,y);started=true;}else{ctx.lineTo(x,y);}}"
        "ctx.stroke();}"
        "drawTemp(1,'#1f77b4');drawTemp(2,'#2ca02c');"
        "var pts=[];var current=null;var preVal=null;"
        "for(var e=0;e<events.length;e++){var age=events[e][0];"
        "var val=events[e][1];if(age<-W){current=val;preVal=val;continue;}"
        "if(age>0){age=0;}"
        "if(current===null){current=val;"
        "pts.push([xPos(age,left,pw,W),ySet(val)]);}"
        "else if(val!==current){"
        "pts.push([xPos(age,left,pw,W),ySet(current)]);"
        "pts.push([xPos(age,left,pw,W),ySet(val)]);current=val;}}"
        "if(current!==null){if(preVal!==null){"
        "pts.unshift([left,ySet(preVal)]);}"
        "pts.push([left+pw,ySet(current)]);}"
        "if(pts.length>0){ctx.strokeStyle='#d62728';ctx.lineWidth=2;"
        "ctx.beginPath();ctx.moveTo(pts[0][0],pts[0][1]);"
        "for(var p=1;p<pts.length;p++){ctx.lineTo(pts[p][0],pts[p][1]);}"
        "ctx.stroke();}"
        "ctx.textAlign='left';ctx.textBaseline='middle';"
        "var lx=left;var ly=14;"
        "ctx.fillStyle='#1f77b4';ctx.fillRect(lx,ly-1,14,3);"
        "ctx.fillStyle='#333';ctx.fillText('Intérieur',lx+18,ly);"
        "lx+=105;ctx.fillStyle='#2ca02c';ctx.fillRect(lx,ly-1,14,3);"
        "ctx.fillStyle='#333';ctx.fillText('Extérieur',lx+18,ly);"
        "lx+=105;ctx.fillStyle='#d62728';ctx.fillRect(lx,ly-1,14,3);"
        "ctx.fillStyle='#333';ctx.fillText('Consigne 0-100',lx+18,ly);"
        "}"
        "function refreshHistory(){fetch('/history',{cache:'no-store'})"
        ".then(function(r){return r.json();}).then(function(d){"
        "chartData=d;chartWindow=d.window||10800;drawChart();})"
        ".catch(function(){});}"
        "setInterval(refreshHistory,30000);refreshHistory();"
        "</script>"
        "</div></body></html>"
        % (style_css, now_utc, int_html, valid_count, last_read_utc,
           ext_html, err_s, last_sent_setpoint, status_s, elapsed_s)
    )
    return html


def parse_int(value):
    try:
        return int(value)
    except Exception:
        return None


def schedule_command(query):
    global pending_group1, pending_group2, cmd_status
    params = {}
    for item in query.split("&"):
        if not item:
            continue
        if "=" in item:
            key, value = item.split("=", 1)
        else:
            key, value = item, ""
        params[key] = value

    mode = parse_int(params.get("mode"))
    setpoint = parse_int(params.get("consigne"))
    if mode not in (0, 3, 4):
        cmd_status = "Erreur : mode invalide"
        return False
    if setpoint is None or setpoint < 0 or setpoint > 100:
        cmd_status = "Erreur : consigne invalide (0..100)"
        return False

    # Une nouvelle commande remplace une éventuelle 2e trame en attente.
    pending_group2 = None
    pending_group1 = (mode, setpoint, False)
    cmd_status = "%s %d%% : commande reçue" % (MODE_NAMES[mode], setpoint)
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


def send_http_redirect(conn):
    body = b"Commande enregistree"
    header = (
        "HTTP/1.1 303 See Other\r\n"
        "Location: /\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "Content-Length: %d\r\n"
        "Connection: close\r\n\r\n" % len(body)
    )
    conn.sendall(header.encode("utf-8"))
    conn.sendall(body)


def handle_http(srv):
    try:
        conn, addr = srv.accept()
    except OSError:
        return
    try:
        conn.settimeout(0.5)
        request = b""
        try:
            request = conn.recv(1024)
        except Exception:
            pass
        first_line = request.split(b"\r\n", 1)[0].decode("utf-8", "replace")
        parts = first_line.split()
        path = parts[1] if len(parts) > 1 else "/"
        if "?" in path:
            route, query = path.split("?", 1)
        else:
            route, query = path, ""

        if route == "/cmd":
            schedule_command(query)
            send_http_redirect(conn)
            return

        if route == "/data":
            body_bytes = build_data_json().encode("utf-8")
            content_type = "application/json; charset=utf-8"
        elif route == "/history":
            body_bytes = build_history_json().encode("utf-8")
            content_type = "application/json; charset=utf-8"
        else:
            body_bytes = build_page().encode("utf-8")
            content_type = "text/html; charset=utf-8"
        header = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: %s\r\n"
            "Content-Length: %d\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n" % (content_type, len(body_bytes))
        )
        conn.sendall(header.encode("utf-8"))
        conn.sendall(body_bytes)
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def start_web_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", HTTP_PORT))
    srv.listen(2)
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
    global last_cmd_start_ms, last_manual_mode, last_manual_setpoint, next_auto_ms
    global mqtt_event_pending

    # Émetteur OOK 433 MHz : DATA sur GPIO5, forcé à LOW au repos
    tx_off = Pin(5, Pin.OUT, value=0)
    led = Pin(LED_PIN, Pin.OUT, value=LED_OFF)

    sta = connect_wifi()
    srv = start_web_server()
    station_ip = sta.ifconfig()[0] if sta.isconnected() else None
    mdns_sock = None
    if USE_CUSTOM_MDNS and station_ip is not None and station_ip != "0.0.0.0":
        mdns_sock = start_mdns(station_ip)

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
    next_gc_ms = time.ticks_add(time.ticks_ms(), 30000)

    while True:
        now_ms = time.ticks_ms()

        # Serveur web non bloquant
        handle_http(srv)
        if mdns_sock is not None:
            handle_mdns(mdns_sock, bytes([int(x) for x in station_ip.split(".")]))

        # Client MQTT : capteur d'environnement intérieur
        if mqtt_client is None:
            if sta.isconnected() and time.ticks_diff(time.ticks_ms(), next_mqtt_ms) >= 0:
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
                    mqtt_client.ping()
                    next_mqtt_ping_ms = time.ticks_add(time.ticks_ms(), MQTT_PING_MS)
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

        # Commande ERS : groupe 1 puis groupe 2 30 s plus tard, sans bloquer
        # le serveur web pendant l'attente.
        if pending_group1 is not None:
            mode, setpoint, is_auto = pending_group1
            pending_group1 = None
            last_sent_setpoint = setpoint
            if is_auto:
                cmd_status = "Auto %s %d%% : groupe 1/2 envoyé" % (
                    MODE_NAMES[mode], setpoint)
                print("ERS AUTO GROUP1 mode=%d setpoint=%d battery=%d" % (
                    mode, setpoint, ERS_BATTERY))
            else:
                cmd_status = "%s %d%% : groupe 1/2 envoyé" % (
                    MODE_NAMES[mode], setpoint)
                print("ERS GROUP1 mode=%d setpoint=%d battery=%d" % (
                    mode, setpoint, ERS_BATTERY))
            cmd_start_ms = time.ticks_ms()
            last_cmd_start_ms = cmd_start_ms
            record_setpoint_event(cmd_start_ms, setpoint)
            if not is_auto:
                # L'auto-répétition est ancrée sur le dernier envoi manuel :
                # prochains renvois à +10 min, +20 min, +30 min, etc.
                last_manual_mode = mode
                last_manual_setpoint = setpoint
                next_auto_ms = time.ticks_add(cmd_start_ms, AUTO_REPEAT_PERIOD_MS)
            cmd_start_us = time.ticks_us()
            send_ers_group(mode, setpoint)
            if ERS_CUT_WIFI_DURING_TX:
                next_wifi_ms = time.ticks_add(time.ticks_ms(), 10000)
            pending_group2 = (
                mode,
                setpoint,
                time.ticks_add(cmd_start_us, ERS_COMMAND_INTERVAL_US),
                is_auto,
            )

        if pending_group2 is not None:
            mode, setpoint, deadline_us, is_auto = pending_group2
            if time.ticks_diff(time.ticks_us(), deadline_us) >= 0:
                pending_group2 = None
                send_ers_group(mode, setpoint)
                if ERS_CUT_WIFI_DURING_TX:
                    next_wifi_ms = time.ticks_add(time.ticks_ms(), 10000)
                if is_auto:
                    cmd_status = "Auto %s %d%% : envoyé (2 groupes)" % (
                        MODE_NAMES[mode], setpoint)
                    print("ERS AUTO GROUP2 mode=%d setpoint=%d battery=%d" % (
                        mode, setpoint, ERS_BATTERY))
                else:
                    cmd_status = "%s %d%% : envoyé (2 groupes)" % (
                        MODE_NAMES[mode], setpoint)
                    print("ERS GROUP2 mode=%d setpoint=%d battery=%d" % (
                        mode, setpoint, ERS_BATTERY))

        # Renvoi automatique de la dernière commande manuelle toutes les
        # 10 minutes (ancrage fixe sur T0 du dernier envoi manuel).
        if (last_manual_mode is not None and pending_group1 is None and
                pending_group2 is None and next_auto_ms is not None and
                time.ticks_diff(time.ticks_ms(), next_auto_ms) >= 0):
            pending_group1 = (last_manual_mode, last_manual_setpoint, True)
            next_auto_ms = time.ticks_add(next_auto_ms, AUTO_REPEAT_PERIOD_MS)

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

        # Collecte mémoire périodique (serveur web + MQTT + historique)
        if time.ticks_diff(time.ticks_ms(), next_gc_ms) >= 0:
            gc.collect()
            next_gc_ms = time.ticks_add(time.ticks_ms(), 30000)

        # Reconnexion WiFi périodique si nécessaire
        if not sta.isconnected() and time.ticks_diff(time.ticks_ms(), next_wifi_ms) >= 0:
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

        time.sleep_ms(5)


def run_app():
    """Relance automatiquement l'application en cas d'erreur non gérée."""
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
