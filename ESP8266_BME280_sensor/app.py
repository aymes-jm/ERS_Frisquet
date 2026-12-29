# Capteur BME280 sur Wemos D1 mini (ESP8266) sous MicroPython
# -----------------------------------------------------------
# - I2C : SDA = GPIO4 (D2), SCL = GPIO5 (D1)
# - LED intégrée D1 mini : GPIO2 (D4), active à l'état bas, 200 ms
# - WiFi STA (défaut DOMOTIC / Hello!?123) ou AP, bascule AP automatique
#   après 3 échecs STA ; configuration persistée dans /wifi.json
# - Mesures Température / Humidité / Pression actualisées toutes les 2 s
# - Page web « BME280-Sensor » : mode standard (lecture seule) ou admin
#   (mot de passe par défaut « pwd »), section WiFi et nom réseau en admin
# - Nom réseau par défaut « sensor » -> http://sensor.local/ (persisté /config.json)

from machine import Pin, I2C
import array
import machine
import network
import ntptime
import socket
import time

try:
    import ujson as json
except ImportError:
    import json

try:
    import ustruct as struct
except ImportError:
    import struct

try:
    import os
except ImportError:
    import uos as os

# --- Configuration ---
WIFI_SSID = "DOMOTIC"
WIFI_PASSWORD = "Hello!?123"
WIFI_MODE = "sta"
WIFI_AP_SSID = "BME280-Sensor"
WIFI_AP_PASSWORD = "bme280123"
WIFI_CONFIG_PATH = "/wifi.json"
WIFI_ATTEMPTS = 3
WIFI_ATTEMPT_TIMEOUT_MS = 12000
wifi_active_mode = "sta"
wifi_ip = None
wifi_reboot_ms = None

HTTP_PORT = 80
HTTP_MAX_BODY = 2048

DEFAULT_DEVICE_NAME = "sensor"
CONFIG_PATH = "/config.json"
STATIC_DIR = "/static"

SESSION_COOKIE_NAME = "sensor_auth"
SESSION_TTL_MS = 12 * 3600 * 1000
MAX_SESSIONS = 4
PASSWORD_MAX_LEN = 64
DEFAULT_WEB_PASSWORD = "pwd"

MDNS_ADDR = "224.0.0.251"
MDNS_PORT = 5353
MDNS_TTL = 120

SDA_PIN = 4
SCL_PIN = 5
I2C_FREQ = 100000

LED_PIN = 2
LED_ON_MS = 200
READ_PERIOD_MS = 2000

# API REST JSON : historique en RAM des dernières mesures datées
HISTORY_MAX = 60
API_HISTORY_DEFAULT = 20
API_HISTORY_MAX = 32

# --- Capteur Bosch BME280 (compatible BMP280) ---
HUM_SENTINEL = -32768

REG_ID = 0xD0
REG_CALIB = 0x88
REG_CALIB_H1 = 0xA1
REG_CALIB_H2 = 0xE1
REG_CTRL_HUM = 0xF2
REG_CTRL_MEAS = 0xF4
REG_CONFIG = 0xF5
REG_DATA = 0xF7

CHIP_NAMES = {
    0x58: "BMP280",
    0x60: "BME280",
}

# --- État global du capteur / page web ---
device_name = DEFAULT_DEVICE_NAME
web_password = DEFAULT_WEB_PASSWORD
sessions = {}
session_seq = 0
config_msg = ""
valid_count = 0
last_temp = None
last_hum = None
last_press = None
last_error = None
last_read_utc = "--"
last_epoch = 0
ntp_synced = False
hist_epoch = None
hist_temp = None
hist_hum = None
hist_press = None
hist_head = 0
hist_count = 0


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
        return p / 100.0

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


def normalize_device_name(raw):
    if raw is None:
        return None
    s = raw.strip().lower()
    if s.endswith(".local"):
        s = s[:-6]
    if len(s) < 1 or len(s) > 32:
        return None
    if s[0] == "-" or s[-1] == "-":
        return None
    for ch in s:
        if not (("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "-"):
            return None
    return s


def load_config():
    global device_name, web_password
    device_name = DEFAULT_DEVICE_NAME
    web_password = DEFAULT_WEB_PASSWORD
    try:
        with open(CONFIG_PATH, "r") as fh:
            cfg = json.loads(fh.read())
        if isinstance(cfg, dict):
            n = normalize_device_name(cfg.get("name"))
            if n is not None:
                device_name = n
            raw_pw = cfg.get("web_password")
            if (isinstance(raw_pw, str) and
                    len(raw_pw) >= 1 and len(raw_pw) <= PASSWORD_MAX_LEN):
                web_password = raw_pw
    except Exception:
        pass


def save_config():
    try:
        with open(CONFIG_PATH, "w") as fh:
            fh.write(json.dumps({
                "name": device_name,
                "web_password": web_password,
            }))
        return True
    except Exception as e:
        print("CONFIG SAVE ERR", e)
        return False


def load_wifi_config():
    global WIFI_SSID, WIFI_PASSWORD, WIFI_MODE
    global WIFI_AP_SSID, WIFI_AP_PASSWORD
    try:
        with open(WIFI_CONFIG_PATH, "r") as fh:
            data = json.loads(fh.read())
        if not isinstance(data, dict):
            return
        mode = data.get("mode")
        if mode in ("sta", "ap"):
            WIFI_MODE = mode
        ssid = data.get("ssid")
        pwd = data.get("password")
        if (isinstance(ssid, str) and
                len(ssid.encode("utf-8")) >= 1 and
                len(ssid.encode("utf-8")) <= 32):
            WIFI_SSID = ssid
        if isinstance(pwd, str) and len(pwd.encode("utf-8")) <= 64:
            WIFI_PASSWORD = pwd
        ap_ssid = data.get("ap_ssid")
        ap_pwd = data.get("ap_password")
        if (isinstance(ap_ssid, str) and
                len(ap_ssid.encode("utf-8")) >= 1 and
                len(ap_ssid.encode("utf-8")) <= 32):
            WIFI_AP_SSID = ap_ssid
        if isinstance(ap_pwd, str) and len(ap_pwd.encode("utf-8")) <= 64:
            WIFI_AP_PASSWORD = ap_pwd
    except Exception:
        pass


def apply_network_name():
    try:
        network.hostname(device_name)
    except Exception:
        pass


def _start_ap(sta, ap):
    global wifi_active_mode, wifi_ip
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
    wifi_active_mode = "ap"
    ip = "0.0.0.0"
    try:
        ip = ap.ifconfig()[0]
    except Exception:
        pass
    wifi_ip = ip
    print("WIFI AP OK", WIFI_AP_SSID, ip)
    return sta


def connect_wifi():
    global wifi_active_mode, wifi_ip
    load_wifi_config()
    apply_network_name()
    wifi_ip = None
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
                if time.ticks_diff(time.ticks_ms(), t0) > WIFI_ATTEMPT_TIMEOUT_MS:
                    break
                time.sleep_ms(100)
            if sta.isconnected():
                connected = True
                break
            print("WIFI TRY %d/%d FAIL" % (attempt, WIFI_ATTEMPTS))
    if connected:
        wifi_active_mode = "sta"
        wifi_ip = sta.ifconfig()[0]
        print("WIFI OK", wifi_ip)
        return sta
    print("WIFI STA FAIL -> AP")
    return _start_ap(sta, ap)


def utc_now_str():
    t = time.gmtime()
    return "%04d-%02d-%02d %02d:%02d:%02d" % (
        t[0], t[1], t[2], t[3], t[4], t[5])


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
    return ("Set-Cookie: %s=%s; Path=/; HttpOnly; SameSite=Strict; "
            "Max-Age=%d\r\n" % (SESSION_COOKIE_NAME, token, max_age_seconds))


def build_data_json(is_admin=False, full=False):
    admin_fields = bool(is_admin and full)
    return json.dumps({
        "utc": utc_now_str() if ntp_synced else "--",
        "name": device_name if admin_fields else None,
        "mdns_url": ("http://%s.local/" % device_name) if admin_fields else None,
        "temp": None if last_temp is None else round(last_temp, 2),
        "hum": None if last_hum is None else round(last_hum, 2),
        "press": None if last_press is None else round(last_press, 2),
        "valid_count": valid_count,
        "last_read_utc": last_read_utc,
        "err": "Aucune" if last_error is None else last_error,
        "is_admin": bool(is_admin),
        "wifi_mode": WIFI_MODE if admin_fields else None,
        "wifi_ssid": WIFI_SSID if admin_fields else None,
        "wifi_ap_ssid": WIFI_AP_SSID if admin_fields else None,
        "config_msg": config_msg if is_admin else "",
    })


def init_history():
    global hist_epoch, hist_temp, hist_hum, hist_press, hist_head, hist_count
    hist_epoch = array.array('i', [0] * HISTORY_MAX)
    hist_temp = array.array('h', [0] * HISTORY_MAX)
    hist_hum = array.array('h', [0] * HISTORY_MAX)
    hist_press = array.array('i', [0] * HISTORY_MAX)
    hist_head = 0
    hist_count = 0


def record_measurement(epoch, temp_c, hum_pct, press_hpa):
    global hist_head, hist_count
    if hist_epoch is None:
        init_history()
    hist_epoch[hist_head] = int(epoch) if epoch else 0
    hist_temp[hist_head] = int(round(temp_c * 100.0))
    hist_hum[hist_head] = (
        HUM_SENTINEL if hum_pct is None else int(round(hum_pct * 100.0)))
    hist_press[hist_head] = int(round(press_hpa * 100.0))
    hist_head = (hist_head + 1) % HISTORY_MAX
    if hist_count < HISTORY_MAX:
        hist_count += 1


def _iso_date(epoch):
    if not epoch:
        return None
    t = time.gmtime(epoch)
    return "%04d-%02d-%02dT%02d:%02d:%02dZ" % (
        t[0], t[1], t[2], t[3], t[4], t[5])


def _unix_epoch(epoch):
    if not epoch:
        return None
    try:
        if time.gmtime(0)[0] == 2000:
            return int(epoch) + 946684800
    except Exception:
        pass
    return int(epoch)


def _api_measure(epoch, temp_c, hum_pct, press_hpa):
    return {
        "date": _iso_date(epoch),
        "epoch": _unix_epoch(epoch),
        "temperature_c": None if temp_c is None else round(float(temp_c), 2),
        "humidity_pct": None if hum_pct is None else round(float(hum_pct), 2),
        "pressure_hpa": None if press_hpa is None else round(float(press_hpa), 2),
    }


def build_api_latest_json(is_admin=False):
    data = _api_measure(last_epoch, last_temp, last_hum, last_press)
    data["device"] = device_name if is_admin else None
    data["valid_count"] = valid_count
    data["error"] = last_error
    return json.dumps(data)


def build_api_history_json(limit, is_admin=False):
    if hist_epoch is None:
        init_history()
    if limit < 1:
        limit = API_HISTORY_DEFAULT
    if limit > API_HISTORY_MAX:
        limit = API_HISTORY_MAX
    start_count = hist_count - limit
    if start_count < 0:
        start_count = 0
    base = (hist_head - hist_count) % HISTORY_MAX
    items = []
    for n in range(start_count, hist_count):
        idx = (base + n) % HISTORY_MAX
        epoch = hist_epoch[idx]
        hum_raw = hist_hum[idx]
        hum_val = None if hum_raw == HUM_SENTINEL else hum_raw / 100.0
        item = _api_measure(
            epoch,
            hist_temp[idx] / 100.0,
            hum_val,
            hist_press[idx] / 100.0,
        )
        items.append(item)
    return json.dumps({
        "device": device_name if is_admin else None,
        "count": len(items),
        "measurements": items,
    })


def send_json_response(conn, payload, status="200 OK", extra_headers="",
                       cors=False):
    body = payload.encode("utf-8")
    cors_hdr = "Access-Control-Allow-Origin: *\r\n" if cors else ""
    header = (
        "HTTP/1.1 %s\r\n"
        "Content-Type: application/json; charset=utf-8\r\n"
        "Content-Length: %d\r\n"
        "Cache-Control: no-store\r\n"
        "%s%s"
        "Connection: close\r\n\r\n" % (
            status, len(body), cors_hdr, extra_headers)
    )
    conn.sendall(header.encode("utf-8"))
    conn.sendall(body)


def send_api_json(conn, payload, status="200 OK"):
    send_json_response(conn, payload, status, cors=True)


def send_redirect(conn, location, extra_headers=""):
    body = b"Redirection"
    header = (
        "HTTP/1.1 303 See Other\r\n"
        "Location: %s\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "Content-Length: %d\r\n"
        "%s"
        "Connection: close\r\n\r\n" % (location, len(body), extra_headers)
    )
    conn.sendall(header.encode("utf-8"))
    conn.sendall(body)


def handle_http(srv):
    global device_name, config_msg, web_password, wifi_reboot_ms
    global WIFI_MODE, WIFI_SSID, WIFI_PASSWORD, WIFI_AP_SSID, WIFI_AP_PASSWORD
    try:
        conn, addr = srv.accept()
    except OSError:
        return
    try:
        conn.settimeout(1.0)
        request = b""
        try:
            while len(request) < 2048:
                if b"\r\n\r\n" in request:
                    break
                chunk = conn.recv(512)
                if not chunk:
                    break
                request += chunk
        except Exception:
            pass
        if not request:
            return

        idx = request.find(b"\r\n\r\n")
        if idx >= 0:
            head = request[:idx]
            raw_body = request[idx + 4:]
        else:
            head = request
            raw_body = b""
        lines = head.split(b"\r\n")
        first_line = lines[0].decode("utf-8", "replace")
        parts = first_line.split()
        method = parts[0] if len(parts) > 0 else "GET"
        path = parts[1] if len(parts) > 1 else "/"
        headers = {}
        for line in lines[1:]:
            if b":" in line:
                k, v = line.split(b":", 1)
                key = k.strip().lower().decode("utf-8", "replace")
                headers[key] = v.strip().decode("utf-8", "replace")
        try:
            content_length = int(headers.get("content-length", "0") or "0")
        except Exception:
            content_length = 0
        if content_length < 0:
            content_length = 0
        if content_length > HTTP_MAX_BODY:
            content_length = HTTP_MAX_BODY
        while len(raw_body) < content_length:
            try:
                chunk = conn.recv(512)
            except Exception:
                break
            if not chunk:
                break
            raw_body += chunk
        if content_length > 0:
            body_text = raw_body[:content_length].decode("utf-8", "replace")
        else:
            body_text = ""

        if "?" in path:
            route, query = path.split("?", 1)
        else:
            route, query = path, ""

        cookie_token = _extract_cookie(headers.get("cookie", ""),
                                       SESSION_COOKIE_NAME)
        is_admin = _session_valid(cookie_token)
        ajax = headers.get("x-requested-with", "").lower() == "fetch"

        if route == "/login":
            if method != "POST":
                send_json_response(
                    conn, '{"ok":false,"error":"POST requis"}',
                    "405 Method Not Allowed")
                return
            params = parse_query(body_text)
            if _password_ok(params.get("password")):
                token = _create_session()
                send_json_response(conn, '{"ok":true}', "200 OK",
                                   _auth_cookie_header(token))
            else:
                send_json_response(
                    conn, '{"ok":false,"error":"Mot de passe incorrect"}',
                    "401 Unauthorized")
            return

        if route == "/logout":
            _destroy_session(cookie_token)
            clear_hdr = _auth_cookie_header("", 0)
            if ajax:
                send_json_response(conn, '{"ok":true}', "200 OK", clear_hdr)
            else:
                send_redirect(conn, "/", clear_hdr)
            return

        if route in ("/password", "/config", "/wifi") and not is_admin:
            send_json_response(
                conn, '{"ok":false,"error":"Administrateur requis"}',
                "403 Forbidden")
            return

        if route == "/password":
            if method != "POST":
                send_json_response(
                    conn, '{"ok":false,"error":"POST requis"}',
                    "405 Method Not Allowed")
                return
            params = parse_query(body_text)
            new_pw = params.get("new_password")
            if (new_pw is None or len(new_pw) < 1 or
                    len(new_pw) > PASSWORD_MAX_LEN):
                send_json_response(
                    conn,
                    '{"ok":false,"error":"Mot de passe invalide (1..64 caracteres)"}',
                    "400 Bad Request")
                return
            old_pw = web_password
            web_password = new_pw
            if not save_config():
                web_password = old_pw
                send_json_response(
                    conn, '{"ok":false,"error":"Erreur sauvegarde configuration"}',
                    "500 Internal Server Error")
                return
            _invalidate_sessions_except(cookie_token)
            send_json_response(conn, '{"ok":true}')
            return

        if route == "/config":
            if method == "POST":
                params = parse_query(body_text)
            else:
                params = parse_query(query)
            norm = normalize_device_name(params.get("name"))
            if norm is None:
                config_msg = ("Erreur : nom invalide (1..32 caractères, "
                              "lettres/chiffres/tirets)")
                if ajax:
                    send_json_response(
                        conn,
                        json.dumps({"ok": False, "error": config_msg}),
                        "400 Bad Request")
                else:
                    send_redirect(conn, "/")
                return
            old_name = device_name
            device_name = norm
            if not save_config():
                device_name = old_name
                config_msg = "Erreur sauvegarde configuration"
                if ajax:
                    send_json_response(
                        conn,
                        json.dumps({"ok": False, "error": config_msg}),
                        "500 Internal Server Error")
                else:
                    send_redirect(conn, "/")
                return
            apply_network_name()
            config_msg = "Nom réseau enregistré : %s.local" % device_name
            print("MDNS RENAME http://%s.local/" % device_name)
            if ajax:
                send_json_response(conn, json.dumps({
                    "ok": True,
                    "message": config_msg,
                    "name": device_name,
                    "mdns_url": "http://%s.local/" % device_name,
                }))
            else:
                send_redirect(conn, "/")
            return

        if route == "/wifi":
            if method != "POST":
                send_json_response(
                    conn, '{"ok":false,"error":"POST requis"}',
                    "405 Method Not Allowed")
                return
            params = parse_query(body_text)
            mode = params.get("mode", "sta")
            if mode not in ("sta", "ap"):
                send_json_response(
                    conn, '{"ok":false,"error":"Mode WiFi invalide (sta/ap)"}',
                    "400 Bad Request")
                return
            ssid = params.get("ssid")
            ap_ssid = params.get("ap_ssid")
            if ssid is None:
                ssid = WIFI_SSID
            if ap_ssid is None:
                ap_ssid = WIFI_AP_SSID
            if len(ssid.encode("utf-8")) < 1 or len(ssid.encode("utf-8")) > 32:
                send_json_response(
                    conn, '{"ok":false,"error":"SSID STA invalide (1..32 octets)"}',
                    "400 Bad Request")
                return
            if (len(ap_ssid.encode("utf-8")) < 1 or
                    len(ap_ssid.encode("utf-8")) > 32):
                send_json_response(
                    conn, '{"ok":false,"error":"SSID AP invalide (1..32 octets)"}',
                    "400 Bad Request")
                return
            password = params.get("password")
            if password is None or password == "":
                password = WIFI_PASSWORD
            elif len(password.encode("utf-8")) > 64:
                send_json_response(
                    conn,
                    '{"ok":false,"error":"Mot de passe STA trop long (max 64 octets)"}',
                    "400 Bad Request")
                return
            ap_password = params.get("ap_password")
            if ap_password is None or ap_password == "":
                ap_password = WIFI_AP_PASSWORD
            else:
                ap_len = len(ap_password.encode("utf-8"))
                if ap_len < 8 or ap_len > 63:
                    send_json_response(
                        conn,
                        '{"ok":false,"error":"Mot de passe AP invalide (8..63 octets)"}',
                        "400 Bad Request")
                    return
            try:
                with open(WIFI_CONFIG_PATH, "w") as fh:
                    fh.write(json.dumps({
                        "mode": mode,
                        "ssid": ssid,
                        "password": password,
                        "ap_ssid": ap_ssid,
                        "ap_password": ap_password,
                    }))
            except Exception as e:
                print("WIFI CONFIG SAVE ERR", e)
                send_json_response(
                    conn, '{"ok":false,"error":"Erreur sauvegarde WiFi"}',
                    "500 Internal Server Error")
                return
            WIFI_MODE = mode
            WIFI_SSID = ssid
            WIFI_PASSWORD = password
            WIFI_AP_SSID = ap_ssid
            WIFI_AP_PASSWORD = ap_password
            wifi_reboot_ms = time.ticks_add(time.ticks_ms(), 1500)
            send_json_response(conn, '{"ok":true}')
            return

        if route == "/data":
            params = parse_query(query)
            full = params.get("full") == "1"
            send_json_response(conn, build_data_json(is_admin, full))
            return

        if route == "/api/measures" or route == "/api/measurements":
            params = parse_query(query)
            if "limit" in params:
                raw_limit = params.get("limit")
                try:
                    limit = int(raw_limit)
                except Exception:
                    limit = API_HISTORY_DEFAULT
                send_api_json(conn, build_api_history_json(limit, is_admin))
            else:
                send_api_json(conn, build_api_latest_json(is_admin))
            return

        static_map = {
            "/": (STATIC_DIR + "/index.html", "text/html; charset=utf-8"),
            "/index.html": (STATIC_DIR + "/index.html", "text/html; charset=utf-8"),
            "/style.css": (STATIC_DIR + "/style.css", "text/css; charset=utf-8"),
            "/app.js": (STATIC_DIR + "/app.js", "application/javascript; charset=utf-8"),
        }
        entry = static_map.get(route)
        if entry is None:
            body = b"Not found"
            header = (
                "HTTP/1.1 404 Not Found\r\n"
                "Content-Type: text/plain; charset=utf-8\r\n"
                "Content-Length: %d\r\n"
                "Connection: close\r\n\r\n" % len(body)
            )
            conn.sendall(header.encode("utf-8"))
            conn.sendall(body)
            return

        file_path, content_type = entry
        with open(file_path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(0)
            header = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: %s\r\n"
                "Content-Length: %d\r\n"
                "Cache-Control: no-store\r\n"
                "Connection: close\r\n\r\n" % (content_type, size)
            )
            conn.sendall(header.encode("utf-8"))
            while True:
                chunk = fh.read(512)
                if not chunk:
                    break
                conn.sendall(chunk)
    except Exception as e:
        print("HTTP ERR", repr(e))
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
    if pkt[2] & 0x80:
        return None
    qid = (pkt[0] << 8) | pkt[1]
    qdcount = (pkt[4] << 8) | pkt[5]
    target = (device_name + ".local").lower()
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
        if qtype == 1 and name == target:
            matched = True
            matched_qclass = qclass
            break
    if not matched:
        return None
    qname = _encode_dns_name(target)
    if legacy:
        header = struct.pack(">HHHHHH", qid, 0x8400, 1, 1, 0, 0)
        question = qname + struct.pack(">HH", 1, matched_qclass)
        answer_name = b"\xc0\x0c"
    else:
        header = struct.pack(">HHHHHH", 0, 0x8400, 0, 1, 0, 0)
        question = b""
        answer_name = qname
    answer = (
        answer_name + b"\x00\x01" + b"\x80\x01" +
        struct.pack(">IH", MDNS_TTL, 4) + ip_bytes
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
        ttl_opt = getattr(socket, "IP_MULTICAST_TTL", 33)
        try:
            sock.setsockopt(proto, ttl_opt, 255)
        except Exception:
            version = getattr(socket, "IP_MULTICAST_TTL", 33)
            sock.setsockopt(proto, version, bytes([255]))
        sock.setblocking(False)
        print("MDNS OK http://%s.local/" % device_name)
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
    global last_read_utc, last_epoch, ntp_synced, device_name
    global wifi_reboot_ms

    load_config()
    init_history()
    i2c = I2C(
        scl=Pin(SCL_PIN, Pin.IN, Pin.PULL_UP),
        sda=Pin(SDA_PIN, Pin.IN, Pin.PULL_UP),
        freq=I2C_FREQ,
    )
    led = Pin(LED_PIN, Pin.OUT, value=1)

    sta = connect_wifi()
    srv = start_web_server()
    station_ip = wifi_ip
    wifi_ap_mode = (wifi_active_mode == "ap")
    mdns_sock = None
    if station_ip is not None and station_ip != "0.0.0.0":
        mdns_sock = start_mdns(station_ip)

    if sta.isconnected() and sync_ntp():
        ntp_synced = True
        print("NTP OK", utc_now_str())
    next_ntp_ms = time.ticks_add(
        time.ticks_ms(), 6 * 3600 * 1000 if ntp_synced else 10000)

    addr, chip_id = detect_sensor(i2c)
    sensor = None
    if addr is not None:
        sensor = BMx280(i2c, addr, chip_id)
        print("SENSOR READY addr=0x%02X chip=0x%02X (%s)" % (
            addr, chip_id, CHIP_NAMES[chip_id]))
    else:
        print("ERR SENSOR_NOT_FOUND")

    next_read_ms = time.ticks_ms()
    led_off_ms = None
    next_wifi_ms = time.ticks_add(time.ticks_ms(), 10000)

    while True:
        now_ms = time.ticks_ms()

        handle_http(srv)
        if mdns_sock is not None and station_ip is not None:
            handle_mdns(mdns_sock,
                        bytes([int(x) for x in station_ip.split(".")]))

        if led_off_ms is not None and time.ticks_diff(now_ms, led_off_ms) >= 0:
            led.value(1)
            led_off_ms = None

        if time.ticks_diff(now_ms, next_read_ms) >= 0:
            next_read_ms = time.ticks_add(next_read_ms, READ_PERIOD_MS)
            if time.ticks_diff(now_ms, next_read_ms) >= 0:
                next_read_ms = time.ticks_add(now_ms, READ_PERIOD_MS)

            led.value(0)
            led_off_ms = time.ticks_add(time.ticks_ms(), LED_ON_MS)

            if sensor is None:
                addr, chip_id = detect_sensor(i2c)
                if addr is not None:
                    sensor = BMx280(i2c, addr, chip_id)
                    print("SENSOR READY addr=0x%02X chip=0x%02X (%s)" % (
                        addr, chip_id, CHIP_NAMES[chip_id]))

            if sensor is None:
                last_error = "capteur absent"
                print("ERR SENSOR_NOT_FOUND")
            else:
                try:
                    temp_c, hum_pct, press_hpa = sensor.read()
                    if is_valid_measure(temp_c, hum_pct, press_hpa):
                        valid_count = (valid_count + 1) & 0xFFFF
                        last_temp = temp_c
                        last_hum = hum_pct
                        last_press = press_hpa
                        last_error = None
                        epoch = 0
                        if ntp_synced:
                            try:
                                epoch = int(time.time())
                            except Exception:
                                epoch = 0
                            if epoch:
                                last_read_utc = utc_now_str()
                        last_epoch = epoch
                        record_measurement(epoch, temp_c, hum_pct, press_hpa)
                        if hum_pct is None:
                            print("TEMP=%.2f,PRESS=%.2f" % (
                                temp_c, press_hpa))
                        else:
                            print("TEMP=%.2f,HUM=%.2f,PRESS=%.2f" % (
                                temp_c, hum_pct, press_hpa))
                    else:
                        last_error = "mesure invalide"
                        print("ERR INVALID")
                except Exception as e:
                    last_error = repr(e)
                    print("ERR READ", e)

        if (not wifi_ap_mode and not sta.isconnected() and
                time.ticks_diff(time.ticks_ms(), next_wifi_ms) >= 0):
            print("WIFI reconnect...")
            sta.disconnect()
            sta.connect(WIFI_SSID, WIFI_PASSWORD)
            next_wifi_ms = time.ticks_add(time.ticks_ms(), 10000)

        if not wifi_ap_mode and sta.isconnected():
            new_ip = sta.ifconfig()[0]
            if new_ip != "0.0.0.0" and new_ip != station_ip:
                station_ip = new_ip
                if mdns_sock is None:
                    mdns_sock = start_mdns(station_ip)
            if time.ticks_diff(time.ticks_ms(), next_ntp_ms) >= 0:
                if sync_ntp():
                    if not ntp_synced:
                        print("NTP OK", utc_now_str())
                    ntp_synced = True
                    next_ntp_ms = time.ticks_add(time.ticks_ms(), 6 * 3600 * 1000)
                else:
                    next_ntp_ms = time.ticks_add(time.ticks_ms(), 10000)

        if (wifi_reboot_ms is not None and
                time.ticks_diff(time.ticks_ms(), wifi_reboot_ms) >= 0):
            wifi_reboot_ms = None
            print("WIFI REBOOT")
            try:
                machine.reset()
            except Exception:
                pass

        time.sleep_ms(5)


main()
