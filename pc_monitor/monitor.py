#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Moniteur PC des commandes ERS (SDR HackRF) et des températures MQTT.

Enregistre dans une base SQLite :
  - les trames ERS valides décodées par le SDR (mode, consigne, batterie, ID) ;
  - des échantillons périodiques des températures/humidités intérieure et
    extérieure (et du vent) lus sur le broker MQTT.

Le serveur MQTT est lu via la commande système `mosquitto_sub` (pas de
dépendance Python supplémentaire). Le SDR réutilise le décodeur et la boucle
AGC de `ers_monitor.py` (SoapySDR + HackRF + numpy/scipy).

Exemples :
    .venv/bin/python pc_monitor/monitor.py
    .venv/bin/python pc_monitor/monitor.py --db pc_monitor/data/ers.sqlite
    .venv/bin/python pc_monitor/monitor.py --duration 10 --no-sdr  # test MQTT
    .venv/bin/python pc_monitor/monitor.py --duration 15            # test complet

Arrêt : Ctrl+C (fermeture propre de la base).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import queue
import select
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import ers_monitor  # noqa: E402

DEFAULT_DB = Path(__file__).resolve().parent / "data" / "ers_monitor.sqlite"
DEFAULT_INDOOR_TOPIC = "tele/LAMPESALON/SENSOR"
DEFAULT_OUTDOOR_TOPIC = "tele/WIND/SENSOR"


# ---------------------------------------------------------------------------
# Parsing des payloads MQTT (Tasmota)
# ---------------------------------------------------------------------------

def _number(obj, keys):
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


def parse_indoor_payload(payload: str) -> dict | None:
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
        temp = _number(sub, ("Temperature", "Temp", "temperature", "temp"))
        hum = _number(sub, ("Humidity", "Hum", "humidity", "hum"))
        press = _number(sub, ("Pressure", "Press", "pressure", "press"))
        if temp is not None and (hum is not None or press is not None):
            return {"temperature": temp, "humidity": hum, "pressure": press}
    return None


def parse_outdoor_payload(payload: str) -> dict | None:
    try:
        data = json.loads(payload)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None

    temp = hum = dew = None
    for key in ("SHT3X", "BME280", "BMP280", "AM2301", "DHT22", "Sensor"):
        sub = data.get(key)
        if not isinstance(sub, dict):
            continue
        if temp is None:
            temp = _number(sub, ("Temperature", "Temp", "temperature", "temp"))
        if hum is None:
            hum = _number(sub, ("Humidity", "Hum", "humidity", "hum"))
        if dew is None:
            dew = _number(sub, ("DewPoint", "Dew", "dewpoint"))
    if temp is None:
        temp = _number(data, ("Temperature", "Temp", "temperature", "temp"))
    if hum is None:
        hum = _number(data, ("Humidity", "Hum", "humidity", "hum"))
    if dew is None:
        dew = _number(data, ("DewPoint", "Dew", "dewpoint"))

    wind_act = wind_avg = wind_max = wind_deg = None
    wind_dir = None
    tx20 = data.get("TX20")
    if isinstance(tx20, dict):
        speed = tx20.get("Speed")
        if isinstance(speed, dict):
            wind_act = _number(speed, ("Act", "act", "Actual"))
            wind_avg = _number(speed, ("Avg", "avg"))
            wind_max = _number(speed, ("Max", "max"))
        direction = tx20.get("Dir")
        if isinstance(direction, dict):
            card = direction.get("Card")
            if card is not None:
                wind_dir = str(card)
            wind_deg = _number(direction, ("Deg", "deg"))

    if temp is None and hum is None and wind_avg is None:
        return None
    return {
        "temperature": temp,
        "humidity": hum,
        "dewpoint": dew,
        "wind_act": wind_act,
        "wind_avg": wind_avg,
        "wind_max": wind_max,
        "wind_dir": wind_dir,
        "wind_dir_deg": wind_deg,
    }


# ---------------------------------------------------------------------------
# Collecte MQTT via mosquitto_sub
# ---------------------------------------------------------------------------

class MqttCollector(threading.Thread):
    def __init__(self, host, port, indoor_topic, outdoor_topic,
                 latest, latest_lock, stop_event):
        super().__init__(name="mqtt", daemon=True)
        self.host = host
        self.port = int(port)
        self.indoor_topic = indoor_topic
        self.outdoor_topic = outdoor_topic
        self.latest = latest
        self.lock = latest_lock
        self.stop_event = stop_event
        self.last_error = None

    def _handle_line(self, line: str):
        parts = line.rstrip("\r\n").split(" ", 2)
        if len(parts) < 3:
            return
        try:
            ts = float(parts[0])
        except Exception:
            ts = time.time()
        topic = parts[1]
        payload = parts[2]
        if topic == self.indoor_topic:
            parsed = parse_indoor_payload(payload)
            if parsed is None:
                return
            with self.lock:
                self.latest["indoor_ts"] = ts
                self.latest["indoor_temp"] = parsed["temperature"]
                self.latest["indoor_hum"] = parsed["humidity"]
                self.latest["indoor_press"] = parsed["pressure"]
        elif topic == self.outdoor_topic:
            parsed = parse_outdoor_payload(payload)
            if parsed is None:
                return
            with self.lock:
                self.latest["outdoor_ts"] = ts
                self.latest["outdoor_temp"] = parsed["temperature"]
                self.latest["outdoor_hum"] = parsed["humidity"]
                self.latest["outdoor_dew"] = parsed["dewpoint"]
                self.latest["wind_act"] = parsed["wind_act"]
                self.latest["wind_avg"] = parsed["wind_avg"]
                self.latest["wind_max"] = parsed["wind_max"]
                self.latest["wind_dir"] = parsed["wind_dir"]
                self.latest["wind_dir_deg"] = parsed["wind_dir_deg"]

    def run(self):
        cmd = [
            "mosquitto_sub",
            "-h", self.host,
            "-p", str(self.port),
            "-t", self.indoor_topic,
            "-t", self.outdoor_topic,
            "-F", "%U %t %p",
        ]
        while not self.stop_event.is_set():
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
            except FileNotFoundError:
                print("[monitor] ERREUR : mosquitto_sub introuvable", file=sys.stderr, flush=True)
                return
            except Exception as exc:
                print(f"[monitor] MQTT lancement impossible : {exc}", file=sys.stderr, flush=True)
                self.stop_event.wait(2.0)
                continue

            try:
                while not self.stop_event.is_set():
                    try:
                        ready, _, _ = select.select([proc.stdout], [], [], 0.3)
                    except Exception:
                        ready = []
                    if not ready:
                        if proc.poll() is not None:
                            break
                        continue
                    line = proc.stdout.readline()
                    if not line:
                        break
                    self._handle_line(line)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        proc.kill()
                else:
                    try:
                        proc.wait(timeout=1)
                    except Exception:
                        pass
            if not self.stop_event.is_set():
                self.stop_event.wait(2.0)


# ---------------------------------------------------------------------------
# Stockage SQLite
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts REAL PRIMARY KEY,
    indoor_temp REAL,
    indoor_hum REAL,
    indoor_press REAL,
    outdoor_temp REAL,
    outdoor_hum REAL,
    outdoor_dew REAL,
    wind_act REAL,
    wind_avg REAL,
    wind_max REAL,
    wind_dir TEXT,
    wind_dir_deg REAL,
    mode_raw INTEGER,
    mode_name TEXT
);
CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);
CREATE TABLE IF NOT EXISTS ers_frames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    boiler_id TEXT NOT NULL,
    frame_num INTEGER,
    mode_raw INTEGER,
    mode_name TEXT,
    setpoint INTEGER,
    battery TEXT,
    checksum_ok INTEGER,
    raw TEXT
);
CREATE INDEX IF NOT EXISTS idx_frames_ts ON ers_frames(ts);
"""


class StorageWriter(threading.Thread):
    def __init__(self, db_path, sample_interval, latest, latest_lock,
                 event_queue, stop_event, status_interval=30.0):
        super().__init__(name="storage", daemon=True)
        self.db_path = Path(db_path)
        self.sample_interval = float(sample_interval)
        self.latest = latest
        self.lock = latest_lock
        self.events = event_queue
        self.stop_event = stop_event
        self.status_interval = float(status_interval)
        self.error = None
        self.sample_count = 0
        self.frame_count = 0
        self.last_command = None
        self.current_mode_raw = None
        self.current_mode_name = None

    def _connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(SCHEMA)
        # migration douce pour les bases existantes créées avant l'ajout du mode
        cols = {row[1] for row in conn.execute("PRAGMA table_info(samples)")}
        if "mode_raw" not in cols:
            conn.execute("ALTER TABLE samples ADD COLUMN mode_raw INTEGER")
        if "mode_name" not in cols:
            conn.execute("ALTER TABLE samples ADD COLUMN mode_name TEXT")
        conn.commit()
        try:
            row = conn.execute(
                "SELECT mode_raw, mode_name FROM ers_frames "
                "WHERE checksum_ok = 1 ORDER BY ts DESC LIMIT 1"
            ).fetchone()
            if row is not None:
                self.current_mode_raw, self.current_mode_name = row[0], row[1]
        except Exception:
            pass
        return conn

    def _drain_frames(self, conn):
        while True:
            try:
                item = self.events.get_nowait()
            except queue.Empty:
                break
            if not item:
                continue
            kind, ts, fields, raw_hex = item
            if kind != "frame":
                continue
            conn.execute(
                "INSERT INTO ers_frames "
                "(ts, boiler_id, frame_num, mode_raw, mode_name, setpoint, battery, checksum_ok, raw) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ts,
                    fields["boiler_id"],
                    fields["frame_num"],
                    fields["mode_raw"],
                    fields["mode_name"],
                    fields["setpoint"],
                    fields["battery"],
                    1 if fields["checksum_ok"] else 0,
                    raw_hex,
                ),
            )
            self.frame_count += 1
            if fields["checksum_ok"]:
                self.current_mode_raw = fields["mode_raw"]
                self.current_mode_name = fields["mode_name"]
            self.last_command = {
                "ts": ts,
                "boiler_id": fields["boiler_id"],
                "frame_num": fields["frame_num"],
                "mode_name": fields["mode_name"],
                "mode_raw": fields["mode_raw"],
                "setpoint": fields["setpoint"],
            }

    def _write_sample(self, conn):
        with self.lock:
            snap = dict(self.latest)
        if snap.get("indoor_temp") is None and snap.get("outdoor_temp") is None:
            return False
        now = time.time()
        conn.execute(
            "INSERT OR REPLACE INTO samples "
            "(ts, indoor_temp, indoor_hum, indoor_press, outdoor_temp, outdoor_hum, "
            "outdoor_dew, wind_act, wind_avg, wind_max, wind_dir, wind_dir_deg, "
            "mode_raw, mode_name) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                now,
                snap.get("indoor_temp"),
                snap.get("indoor_hum"),
                snap.get("indoor_press"),
                snap.get("outdoor_temp"),
                snap.get("outdoor_hum"),
                snap.get("outdoor_dew"),
                snap.get("wind_act"),
                snap.get("wind_avg"),
                snap.get("wind_max"),
                snap.get("wind_dir"),
                snap.get("wind_dir_deg"),
                self.current_mode_raw,
                self.current_mode_name,
            ),
        )
        self.sample_count += 1
        return True

    def _status(self):
        with self.lock:
            snap = dict(self.latest)
        now_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        indoor = snap.get("indoor_temp")
        outdoor = snap.get("outdoor_temp")
        last = self.last_command
        cmd_s = "aucune"
        if last:
            cmd_s = (
                f"ID={last['boiler_id']} mode={last['mode_name']} "
                f"consigne={last['setpoint']}% trame={last['frame_num']}"
            )
        print(
            f"[monitor] {now_iso} | samples={self.sample_count} "
            f"frames={self.frame_count} | Tin={indoor if indoor is not None else '--'}°C "
            f"Text={outdoor if outdoor is not None else '--'}°C | dernière commande: {cmd_s}",
            flush=True,
        )

    def run(self):
        conn = None
        try:
            conn = self._connect()
            now_mono = time.monotonic()
            next_sample = now_mono + self.sample_interval
            last_status = now_mono
            while not self.stop_event.is_set() or not self.events.empty():
                self._drain_frames(conn)
                now_mono = time.monotonic()
                if now_mono >= next_sample:
                    self._write_sample(conn)
                    next_sample += self.sample_interval
                    if now_mono >= next_sample:
                        next_sample = now_mono + self.sample_interval
                if self.status_interval > 0 and now_mono - last_status >= self.status_interval:
                    self._status()
                    last_status = now_mono
                conn.commit()
                self.stop_event.wait(0.1)
            # vidage final
            self._drain_frames(conn)
            conn.commit()
        except Exception as exc:
            self.error = exc
            print(f"[monitor] ERREUR stockage : {exc!r}", file=sys.stderr, flush=True)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            # terminer proprement le thread principal si le stockage échoue
            if self.error is not None:
                self.stop_event.set()


# ---------------------------------------------------------------------------
# Enregistrement SDR (réutilise ers_monitor.run_live)
# ---------------------------------------------------------------------------

def build_sdr_args(args, demod, on_frame):
    ns = SimpleNamespace(
        freq=args.freq,
        sample_rate=args.sample_rate,
        lo_offset=args.lo_offset,
        lna=args.lna,
        vga=args.vga,
        amp=args.amp,
        chunk_samples=args.chunk_samples,
        debug=args.debug,
        status_interval=args.status_interval,
        _demod=demod,
        _calibrating=False,
        _pending_agc=None,
        _frames_count=0,
        _ok_count=0,
        _ko_count=0,
    )
    return ns


class _AlarmStop:
    """Transforme SIGALRM en KeyboardInterrupt (arrêt propre de run_live)."""

    def __init__(self, seconds):
        self.seconds = float(seconds)
        self._old = None

    def __enter__(self):
        if self.seconds <= 0 or not hasattr(signal, "SIGALRM"):
            return self
        def _handler(_signum, _frame):
            raise KeyboardInterrupt
        self._old = signal.signal(signal.SIGALRM, _handler)
        signal.setitimer(signal.ITIMER_REAL, self.seconds)
        return self

    def __exit__(self, exc_type, exc, tb):
        if hasattr(signal, "SIGALRM"):
            signal.setitimer(signal.ITIMER_REAL, 0)
            if self._old is not None:
                signal.signal(signal.SIGALRM, self._old)
        return False


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Moniteur PC ERS (SDR HackRF) + températures MQTT",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--db", type=Path, default=DEFAULT_DB,
                   help="Base SQLite de sortie")
    p.add_argument("--sample-interval", type=float, default=30.0,
                   help="Intervalle d'échantillonnage MQTT (s)")
    p.add_argument("--status-interval", type=float, default=30.0,
                   help="Intervalle d'affichage du statut (s, 0=aucun)")
    p.add_argument("--mqtt-host", default="192.168.1.7", help="Broker MQTT")
    p.add_argument("--mqtt-port", type=int, default=1883, help="Port MQTT")
    p.add_argument("--indoor-topic", default=DEFAULT_INDOOR_TOPIC,
                   help="Topic MQTT intérieur")
    p.add_argument("--outdoor-topic", default=DEFAULT_OUTDOOR_TOPIC,
                   help="Topic MQTT extérieur")
    p.add_argument("--boiler-id", default="759F",
                   help="ID chaudière ERS à journaliser (ou 'all')")
    p.add_argument("--freq", type=float, default=ers_monitor.DEFAULT_FREQ_HZ,
                   help="Fréquence ERS (Hz)")
    p.add_argument("--sample-rate", type=float, default=ers_monitor.DEFAULT_SAMPLE_RATE,
                   help="Fréquence d'échantillonnage HackRF")
    p.add_argument("--lo-offset", type=float, default=ers_monitor.DEFAULT_LO_OFFSET_HZ,
                   help="Décalage LO HackRF")
    p.add_argument("--lna", type=int, default=32, help="Gain LNA HackRF")
    p.add_argument("--vga", type=int, default=40, help="Gain VGA HackRF")
    p.add_argument("--amp", type=int, default=0, help="Amplificateur HackRF (0/14)")
    p.add_argument("--chunk-samples", type=int, default=131072,
                   help="Échantillons IQ par lecture SDR")
    p.add_argument("--debug", action="store_true", help="Sortie debug SDR")
    p.add_argument("--no-sdr", action="store_true",
                   help="Ne pas ouvrir le HackRF (MQTT seul, pour tests)")
    p.add_argument("--duration", type=float, default=0.0,
                   help="Durée limitée en secondes (0 = illimité)")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.chunk_samples % 16 != 0:
        args.chunk_samples = max(16, (args.chunk_samples // 16) * 16)

    db_path = args.db.expanduser().resolve()
    latest = {
        "indoor_ts": None, "indoor_temp": None, "indoor_hum": None, "indoor_press": None,
        "outdoor_ts": None, "outdoor_temp": None, "outdoor_hum": None, "outdoor_dew": None,
        "wind_act": None, "wind_avg": None, "wind_max": None,
        "wind_dir": None, "wind_dir_deg": None,
    }
    latest_lock = threading.Lock()
    event_queue = queue.Queue()
    stop_event = threading.Event()

    writer = StorageWriter(
        db_path=db_path,
        sample_interval=args.sample_interval,
        latest=latest,
        latest_lock=latest_lock,
        event_queue=event_queue,
        stop_event=stop_event,
        status_interval=args.status_interval,
    )
    mqtt = MqttCollector(
        host=args.mqtt_host,
        port=args.mqtt_port,
        indoor_topic=args.indoor_topic,
        outdoor_topic=args.outdoor_topic,
        latest=latest,
        latest_lock=latest_lock,
        stop_event=stop_event,
    )

    print(f"[monitor] Base SQLite : {db_path}", flush=True)
    print(f"[monitor] MQTT : {args.mqtt_host}:{args.mqtt_port} "
          f"{args.indoor_topic} + {args.outdoor_topic}", flush=True)
    if args.no_sdr:
        print("[monitor] SDR désactivé (--no-sdr)", flush=True)
    else:
        print(f"[monitor] SDR : {args.freq / 1e6:.3f} MHz "
              f"(LO+{args.lo_offset / 1e3:.0f} kHz, "
              f"fs={args.sample_rate / 1e6:.2f} Msps, "
              f"LNA={args.lna} VGA={args.vga} AMP={args.amp})", flush=True)

    writer.start()
    mqtt.start()

    try:
        if args.no_sdr:
            if args.duration > 0:
                time.sleep(args.duration)
            else:
                while not stop_event.is_set():
                    time.sleep(0.5)
        else:
            stats = {"frames": 0, "ok": 0, "ko": 0}

            def on_frame(frame: bytes, ts_ns: int):
                fields = ers_monitor.decode_frame_fields(frame)
                ts = ts_ns / 1e9
                want_all = args.boiler_id.lower() == "all"
                if want_all or fields["boiler_id"].upper() == args.boiler_id.upper():
                    event_queue.put(("frame", ts, fields, frame.hex()))
                stats["frames"] += 1
                if fields["checksum_ok"]:
                    stats["ok"] += 1
                else:
                    stats["ko"] += 1
                sdr_args._frames_count = stats["frames"]
                sdr_args._ok_count = stats["ok"]
                sdr_args._ko_count = stats["ko"]
                if fields["checksum_ok"] and not sdr_args._calibrating:
                    demod = getattr(sdr_args, "_demod", None)
                    if demod is not None:
                        level = demod.burst_signal_p99
                        clip = demod.burst_clip_frac
                        pending = sdr_args._pending_agc
                        if pending is None:
                            sdr_args._pending_agc = {
                                "id": fields["boiler_id"],
                                "level": level,
                                "clip": clip,
                                "last_seen_ns": time.time_ns(),
                            }
                        else:
                            if level is not None and (
                                pending["level"] is None or level > pending["level"]
                            ):
                                pending["level"] = level
                            pending["clip"] = max(pending["clip"], clip)
                            pending["last_seen_ns"] = time.time_ns()
                            pending["id"] = fields["boiler_id"]

            demod = ers_monitor.ERSDemodulator(
                args.sample_rate, args.lo_offset, on_frame=on_frame, debug=args.debug
            )
            sdr_args = build_sdr_args(args, demod, on_frame)

            with _AlarmStop(args.duration):
                ers_monitor.run_live(
                    sdr_args,
                    SimpleNamespace(name=str(db_path) + " (SDR)"),
                    on_frame,
                )
    except KeyboardInterrupt:
        print("\n[monitor] Arrêt demandé.", flush=True)
    except Exception as exc:
        print(f"[monitor] ERREUR SDR/monitor : {exc!r}", file=sys.stderr, flush=True)
        return 1
    finally:
        stop_event.set()
        writer.join(timeout=5)
        mqtt.join(timeout=2)
        print(
            f"[monitor] Terminé : {writer.sample_count} échantillon(s), "
            f"{writer.frame_count} trame(s) ERS, base {db_path}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
