# Capteur SHT35 sur Wemos D1 mini (ESP8266) sous MicroPython
# -----------------------------------------------------------
# - I2C : SDA = GPIO4 (D2), SCL = GPIO5 (D1)
# - LED intégrée D1 mini : GPIO2 (D4), active à l'état bas, 200 ms
# - WiFi station : DOMOTIC / Hello!?123
# - Mesures Température / Humidité actualisées toutes les 2 s
# - Page web « SHT35-Sensor » (charte Frisquet-ERS-control), /data toutes les 2 s
# - Nom réseau par défaut « sensor » -> http://sensor.local/,
#   modifiable depuis la section « Paramètres réseau » (persisté /config.json)

from machine import Pin, I2C
import array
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

# --- Configuration ---
WIFI_SSID = "DOMOTIC"
WIFI_PASSWORD = "Hello!?123"
HTTP_PORT = 80

DEFAULT_DEVICE_NAME = "sensor"
CONFIG_PATH = "/config.json"
STATIC_DIR = "/static"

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

# --- Capteur Sensirion SHT35 (famille SHT3x-DIS) ---
SHT_ADDRS = (0x44, 0x45)
SHT_CMD_SOFT_RESET = b"\x30\xA2"
SHT_CMD_MEAS_HIGH = b"\x24\x00"  # répétabilité haute, sans clock stretching
SHT_MEAS_DELAY_MS = 20  # conversion max 15 ms
SHT_CRC_POLY = 0x31

# --- État global du capteur / page web ---
device_name = DEFAULT_DEVICE_NAME
config_msg = ""
valid_count = 0
last_temp = None
last_hum = None
last_error = None
last_read_utc = "--"
last_epoch = 0
ntp_synced = False
hist_epoch = None
hist_temp = None
hist_hum = None
hist_head = 0
hist_count = 0


def _crc8(data, n):
    crc = 0xFF
    i = 0
    while i < n:
        crc ^= data[i]
        j = 0
        while j < 8:
            if crc & 0x80:
                crc = ((crc << 1) ^ SHT_CRC_POLY) & 0xFF
            else:
                crc = (crc << 1) & 0xFF
            j += 1
        i += 1
    return crc


def _sht_read_raw(i2c, addr):
    i2c.writeto(addr, SHT_CMD_MEAS_HIGH)
    time.sleep_ms(SHT_MEAS_DELAY_MS)
    data = i2c.readfrom(addr, 6)
    if len(data) != 6:
        return None
    if _crc8(data, 2) != data[2]:
        return None
    if _crc8(data[3:], 2) != data[5]:
        return None
    raw_t = (data[0] << 8) | data[1]
    raw_h = (data[3] << 8) | data[4]
    return raw_t, raw_h


class SHT35:
    def __init__(self, i2c, addr):
        self.i2c = i2c
        self.addr = addr
        self.i2c.writeto(self.addr, SHT_CMD_SOFT_RESET)
        time.sleep_ms(5)

    def read(self):
        raw = _sht_read_raw(self.i2c, self.addr)
        if raw is None:
            raise OSError("SHT35: trame ou CRC invalide")
        raw_t, raw_h = raw
        temp_c = -45.0 + 175.0 * raw_t / 65535.0
        hum_pct = 100.0 * raw_h / 65535.0
        return temp_c, hum_pct


def detect_sensor(i2c):
    for addr in SHT_ADDRS:
        try:
            raw = _sht_read_raw(i2c, addr)
            if raw is not None:
                return addr
        except OSError:
            pass
    return None


def is_valid_measure(temp_c, hum_pct):
    if temp_c is None or hum_pct is None:
        return False
    if temp_c < -40.0 or temp_c > 125.0:
        return False
    if hum_pct < 0.0 or hum_pct > 100.0:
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
    global device_name
    try:
        with open(CONFIG_PATH, "r") as fh:
            cfg = json.loads(fh.read())
        if isinstance(cfg, dict):
            n = normalize_device_name(cfg.get("name"))
            if n is not None:
                device_name = n
    except Exception:
        pass


def save_config():
    try:
        with open(CONFIG_PATH, "w") as fh:
            fh.write(json.dumps({"name": device_name}))
    except Exception as e:
        print("CONFIG SAVE ERR", e)


def apply_network_name():
    try:
        network.hostname(device_name)
    except Exception:
        pass


def connect_wifi(timeout_ms=15000):
    ap = network.WLAN(network.AP_IF)
    ap.active(False)
    sta = network.WLAN(network.STA_IF)
    sta.active(True)
    apply_network_name()
    if not sta.isconnected():
        sta.connect(WIFI_SSID, WIFI_PASSWORD)
        t0 = time.ticks_ms()
        while not sta.isconnected():
            if time.ticks_diff(time.ticks_ms(), t0) > timeout_ms:
                break
            time.sleep_ms(100)
    if sta.isconnected():
        print("WIFI OK", sta.ifconfig()[0])
        return sta
    print("WIFI FAIL")
    return sta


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


def build_data_json():
    return json.dumps({
        "utc": utc_now_str() if ntp_synced else "--",
        "name": device_name,
        "mdns_url": "http://%s.local/" % device_name,
        "temp": None if last_temp is None else round(last_temp, 2),
        "hum": None if last_hum is None else round(last_hum, 2),
        "valid_count": valid_count,
        "last_read_utc": last_read_utc,
        "err": "Aucune" if last_error is None else last_error,
        "config_msg": config_msg,
    })


def init_history():
    global hist_epoch, hist_temp, hist_hum, hist_head, hist_count
    hist_epoch = array.array('i', [0] * HISTORY_MAX)
    hist_temp = array.array('h', [0] * HISTORY_MAX)
    hist_hum = array.array('h', [0] * HISTORY_MAX)
    hist_head = 0
    hist_count = 0


def record_measurement(epoch, temp_c, hum_pct):
    global hist_head, hist_count
    if hist_epoch is None:
        init_history()
    hist_epoch[hist_head] = int(epoch) if epoch else 0
    hist_temp[hist_head] = int(round(temp_c * 100.0))
    hist_hum[hist_head] = int(round(hum_pct * 100.0))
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


def _api_measure(epoch, temp_c, hum_pct):
    return {
        "date": _iso_date(epoch),
        "epoch": _unix_epoch(epoch),
        "temperature_c": None if temp_c is None else round(float(temp_c), 2),
        "humidity_pct": None if hum_pct is None else round(float(hum_pct), 2),
    }


def build_api_latest_json():
    data = _api_measure(last_epoch, last_temp, last_hum)
    data["device"] = device_name
    data["valid_count"] = valid_count
    data["error"] = last_error
    return json.dumps(data)


def build_api_history_json(limit):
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
        item = _api_measure(
            epoch,
            hist_temp[idx] / 100.0,
            hist_hum[idx] / 100.0,
        )
        items.append(item)
    return json.dumps({
        "device": device_name,
        "count": len(items),
        "measurements": items,
    })


def send_api_json(conn, payload, status="200 OK"):
    body = payload.encode("utf-8")
    header = (
        "HTTP/1.1 %s\r\n"
        "Content-Type: application/json; charset=utf-8\r\n"
        "Content-Length: %d\r\n"
        "Cache-Control: no-store\r\n"
        "Access-Control-Allow-Origin: *\r\n"
        "Connection: close\r\n\r\n" % (status, len(body))
    )
    conn.sendall(header.encode("utf-8"))
    conn.sendall(body)


def handle_http(srv):
    global device_name, config_msg
    try:
        conn, addr = srv.accept()
    except OSError:
        return
    try:
        conn.settimeout(1.0)
        request = b""
        try:
            request = conn.recv(1024)
        except Exception:
            pass
        if not request:
            return
        first_line = request.split(b"\r\n", 1)[0].decode("utf-8", "replace")
        parts = first_line.split()
        path = parts[1] if len(parts) > 1 else "/"
        if "?" in path:
            route, query = path.split("?", 1)
        else:
            route, query = path, ""

        if route == "/config":
            params = parse_query(query)
            norm = normalize_device_name(params.get("name"))
            if norm is None:
                config_msg = "Erreur : nom invalide (1..32 caractères, lettres/chiffres/tirets)"
            else:
                device_name = norm
                save_config()
                apply_network_name()
                config_msg = "Nom réseau enregistré : %s.local" % device_name
                print("MDNS RENAME http://%s.local/" % device_name)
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
            return

        if route == "/data":
            body = build_data_json().encode("utf-8")
            header = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: application/json; charset=utf-8\r\n"
                "Content-Length: %d\r\n"
                "Cache-Control: no-store\r\n"
                "Connection: close\r\n\r\n" % len(body)
            )
            conn.sendall(header.encode("utf-8"))
            conn.sendall(body)
            return

        if route == "/api/measures" or route == "/api/measurements":
            params = parse_query(query)
            if "limit" in params:
                raw_limit = params.get("limit")
                try:
                    limit = int(raw_limit)
                except Exception:
                    limit = API_HISTORY_DEFAULT
                send_api_json(conn, build_api_history_json(limit))
            else:
                send_api_json(conn, build_api_latest_json())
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
    global valid_count, last_temp, last_hum, last_error
    global last_read_utc, last_epoch, ntp_synced, device_name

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
    station_ip = sta.ifconfig()[0] if sta.isconnected() else None
    mdns_sock = None
    if station_ip is not None and station_ip != "0.0.0.0":
        mdns_sock = start_mdns(station_ip)

    if sta.isconnected() and sync_ntp():
        ntp_synced = True
        print("NTP OK", utc_now_str())
    next_ntp_ms = time.ticks_add(
        time.ticks_ms(), 6 * 3600 * 1000 if ntp_synced else 10000)

    addr = detect_sensor(i2c)
    sensor = None
    if addr is not None:
        sensor = SHT35(i2c, addr)
        print("SENSOR READY addr=0x%02X (SHT35)" % addr)
    else:
        print("ERR SENSOR_NOT_FOUND")

    next_read_ms = time.ticks_ms()
    led_off_ms = None
    next_wifi_ms = time.ticks_add(time.ticks_ms(), 10000)

    while True:
        now_ms = time.ticks_ms()

        handle_http(srv)
        if mdns_sock is not None:
            handle_mdns(mdns_sock, bytes([int(x) for x in station_ip.split(".")]))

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
                addr = detect_sensor(i2c)
                if addr is not None:
                    sensor = SHT35(i2c, addr)
                    print("SENSOR READY addr=0x%02X (SHT35)" % addr)

            if sensor is None:
                last_error = "capteur absent"
                print("ERR SENSOR_NOT_FOUND")
            else:
                try:
                    temp_c, hum_pct = sensor.read()
                    if is_valid_measure(temp_c, hum_pct):
                        valid_count = (valid_count + 1) & 0xFFFF
                        last_temp = temp_c
                        last_hum = hum_pct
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
                        record_measurement(epoch, temp_c, hum_pct)
                        print("TEMP=%.2f,HUM=%.2f" % (temp_c, hum_pct))
                    else:
                        last_error = "mesure invalide"
                        print("ERR INVALID")
                except Exception as e:
                    last_error = repr(e)
                    print("ERR READ", e)

        if not sta.isconnected() and time.ticks_diff(time.ticks_ms(), next_wifi_ms) >= 0:
            print("WIFI reconnect...")
            sta.disconnect()
            sta.connect(WIFI_SSID, WIFI_PASSWORD)
            next_wifi_ms = time.ticks_add(time.ticks_ms(), 10000)

        if sta.isconnected():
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

        time.sleep_ms(5)


main()
