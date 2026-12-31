#!/usr/bin/env python3
"""Run the original MicroPython application in Espressif QEMU and test it.

The firmware is MicroPython v1.29.0 built for ESP32 with the emulated
OpenCores Ethernet MAC. The application files are the original project files
(compiled with build_strings.py + mpy-cross like flash_micropython.sh); only
wifi_boot.py and ntptime.py in overlay/ are test shims. QEMU slirp uses
192.168.1.0/24 with host 192.168.1.7 so the original MQTT_HOST works as-is.

Tested: DHCP/Ethernet, NTP, MQTT reception, /data, login, admin /data?full=1,
gzip asset, /history, automatic and manual ERS groups (software fallback).
"""

from __future__ import annotations

import argparse
import json
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from build_qemu_image import DEFAULT_BUILD_DIR, prepare_image  # noqa: E402
from mqtt_broker_sim import MQTTBroker, SensorSimulator  # noqa: E402
from qemu_common import (  # noqa: E402
    build_qemu_cmd,
    find_qemu,
    http_request,
    log,
    wait_for_http,
    wait_for_http_data,
    wait_for_log,
)


def start_qemu(
    qemu: str,
    flash_image: Path,
    efuse: Path,
    http_port: int,
    log_file: Path,
    stderr_path: Path,
) -> tuple[subprocess.Popen, object, list[str]]:
    if log_file.exists():
        log_file.unlink()
    stderr_handle = stderr_path.open("wb")
    qemu_cmd = build_qemu_cmd(qemu, flash_image, efuse, http_port, log_file)
    log("QEMU: " + " ".join(qemu_cmd))
    qemu_proc = subprocess.Popen(
        qemu_cmd,
        stdout=subprocess.DEVNULL,
        stderr=stderr_handle,
        stdin=subprocess.DEVNULL,
    )
    return qemu_proc, stderr_handle, qemu_cmd


def stop_qemu(qemu_proc: subprocess.Popen, stderr_handle) -> None:
    try:
        qemu_proc.send_signal(signal.SIGTERM)
        qemu_proc.wait(timeout=5)
    except Exception:
        qemu_proc.kill()
    try:
        stderr_handle.close()
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Suite de test QEMU MicroPython")
    parser.add_argument("--build-dir", default=str(DEFAULT_BUILD_DIR))
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--sensor-interval", type=float, default=1.0)
    parser.add_argument("--boot-timeout", type=float, default=40.0)
    parser.add_argument("--qemu", default=None)
    args = parser.parse_args()

    build_dir = Path(args.build_dir).resolve()
    flash_image, _, efuse = prepare_image(build_dir)
    out_dir = build_dir / "qemu_test"
    out_dir.mkdir(exist_ok=True)
    log_file = out_dir / "serial.log"
    qemu_stderr = out_dir / "qemu.stderr.log"

    qemu = args.qemu or find_qemu()
    broker = MQTTBroker("0.0.0.0", args.mqtt_port)
    sim = SensorSimulator(broker, interval=args.sensor_interval)
    broker.start()
    sim.start()

    qemu_proc, stderr_handle, _ = start_qemu(
        qemu, flash_image, efuse, args.http_port, log_file, qemu_stderr
    )

    success = False
    try:
        ok, _ = wait_for_log(log_file, r"WIFI OK 192\.168\.1\.\d+", args.boot_timeout)
        if not ok:
            raise AssertionError("Ethernet/DHCP (WIFI OK ...) did not start")
        log("Ethernet openeth + DHCP OK")

        ok, _ = wait_for_log(log_file, r"MQTT OK 192\.168\.1\.7", args.boot_timeout)
        if not ok:
            raise AssertionError("MQTT did not connect to simulated broker")
        log("MQTT connected to 192.168.1.7:1883")

        if not wait_for_http(args.http_port, 10.0):
            raise AssertionError("HTTP server did not answer on forwarded port")
        log("web server OK")

        ok, _ = wait_for_log(log_file, r"RMT indisponible, repli logiciel", 10.0)
        if not ok:
            raise AssertionError("ERS software fallback was not used")
        log("ERS RMT -> software fallback OK")

        data = wait_for_http_data(
            args.http_port,
            None,
            lambda d: (
                d.get("int_temp") == "16.50"
                and d.get("ext_temp") == "5.00"
                and d.get("err") == "Aucune"
                and d.get("valid_count", 0) >= 1
                and d.get("indoor_ok") is True
                and d.get("outdoor_ok") is True
            ),
            args.boot_timeout,
        )
        log(
            f"HTTP /data sensors OK: int={data['int_temp']} hum={data['int_hum']} "
            f"press={data['int_press']} ext={data['ext_temp']} wind={data['wind_act']} "
            f"dir={data['wind_dir']}"
        )
        assert data["int_hum"] == "50.00"
        assert data["int_press"] == "1013.00"
        assert data["ext_hum"] == "80.00"
        assert data["wind_act"] == "3.20"
        assert data["wind_avg"] == "2.56"
        assert data["wind_max"] == "4.80"
        assert "N" in data["wind_dir"]

        status, headers, body = http_request(
            args.http_port,
            "POST",
            "/login",
            body="password=pwd",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert status == 200, (status, body)
        set_cookie = headers.get("set-cookie", "")
        match = re.search(r"frisquet_auth=([0-9a-f]+)", set_cookie)
        assert match, f"missing auth cookie: {headers}"
        cookie = f"frisquet_auth={match.group(1)}"
        log("web login OK")

        status, _, body = http_request(
            args.http_port, "GET", "/data?full=1", headers={"Cookie": cookie}
        )
        assert status == 200
        admin_data = json.loads(body)
        assert admin_data["is_admin"] is True
        assert admin_data["mpc_params"] is not None
        assert admin_data["wifi_mode"] == "sta"
        log("admin /data?full=1 OK")

        # En-têtes volumineux (lignes > HTTP_MAX_LINE et total > ancienne
        # limite de 8192 octets) : les lignes inutiles sont ignorées en flux
        # et le Cookie placé après elles reste interprété.
        status, _, body = http_request(
            args.http_port,
            "GET",
            "/data?full=1",
            headers={
                "X-Big-Ignored-1": "a" * 5000,
                "X-Big-Ignored-2": "b" * 7000,
                "Cookie": cookie,
            },
            timeout=10.0,
        )
        assert status == 200, (status, body[:200])
        assert json.loads(body)["is_admin"] is True
        log("en-têtes HTTP volumineux ignorés, Cookie conservé OK")

        status, headers, body = http_request(
            args.http_port,
            "GET",
            "/",
            headers={"Accept-Encoding": "gzip"},
        )
        assert status == 200
        assert headers.get("content-encoding") == "gzip"
        assert body[:2] == b"\x1f\x8b"
        log("static gzip asset OK")

        # Automatic ERS group emitted after the first valid sensor readings.
        ok, pos1 = wait_for_log(
            log_file, r"ERS AUTO GROUP1 mode=\d+ setpoint=\d+", 20.0
        )
        if not ok:
            raise AssertionError("automatic ERS group 1 was not emitted")
        log("automatic ERS group 1 logged")

        ok, _ = wait_for_log(
            log_file,
            r"ERS AUTO GROUP2 mode=\d+ setpoint=\d+",
            45.0,
            start=pos1,
        )
        if not ok:
            raise AssertionError("automatic ERS group 2 was not emitted")
        log("automatic ERS group 2 logged")

        # Wait for at least one history sample (sampling period is 30 s).
        history_deadline = time.time() + 15.0
        history_ok = False
        last_history = None
        while time.time() < history_deadline:
            status, _, body = http_request(args.http_port, "GET", "/history")
            if status == 200:
                hist = json.loads(body)
                last_history = hist
                if hist.get("samples"):
                    history_ok = True
                    break
            time.sleep(1.0)
        assert history_ok, f"no history sample received: {last_history!r}"
        log(f"history sample received ({len(last_history['samples'])} samples)")

        # Manual command via API: CONFORT (3) at 55 %.
        status, _, body = http_request(
            args.http_port,
            "POST",
            "/cmd?mode=3&consigne=55",
            headers={
                "Cookie": cookie,
                "X-Requested-With": "fetch",
            },
        )
        assert status == 200, (status, body)
        assert json.loads(body).get("ok") is True
        log("manual /cmd accepted")

        data = wait_for_http_data(
            args.http_port,
            cookie,
            lambda d: (
                d.get("control_mode") == "manual"
                and str(d.get("active_cmd")) == "55"
                and str(d.get("last_sent_mode")) == "3"
            ),
            15.0,
        )
        log(
            f"manual state OK: mode={data['control_mode']} "
            f"active_cmd={data['active_cmd']} last_sent_mode={data['last_sent_mode']}"
        )

        ok, pos_manual = wait_for_log(
            log_file, r"ERS MANUAL GROUP1 mode=3 setpoint=55 battery=0", 15.0
        )
        assert ok, "manual ERS group 1 not logged"
        log("manual ERS group 1 logged")

        ok, _ = wait_for_log(
            log_file,
            r"ERS MANUAL GROUP2 mode=3 setpoint=55 battery=0",
            45.0,
            start=pos_manual,
        )
        assert ok, "manual ERS group 2 not logged"
        log("manual ERS group 2 logged")

        data = wait_for_http_data(
            args.http_port,
            None,
            lambda d: (
                d.get("control_mode") == "manual"
                and str(d.get("manual_mode")) == "3"
                and str(d.get("manual_setpoint")) == "55"
                and len(d.get("boot_log", [])) >= 1
            ),
            5.0,
        )
        assert data["boot_log"][0]["cause"] in ("PWRON", "SW", "UNKNOWN", "HARD")
        log("boot log and persisted manual command exposed in /data OK")

        assert broker.published_count > 0
        log(f"broker published_count={broker.published_count}")

        # Persistance FAT : redémarrer QEMU avec la même image flash et
        # vérifier que le mode manuel (3 / 55 %) et le journal de démarrage
        # sont rechargés depuis /config.json et /boot_log.json.
        log("Vérification de la persistance FAT (redémarrage QEMU)...")
        stop_qemu(qemu_proc, stderr_handle)
        reboot_log = out_dir / "serial_reboot.log"
        reboot_stderr = out_dir / "qemu_reboot.stderr.log"
        qemu_proc, stderr_handle, _ = start_qemu(
            qemu, flash_image, efuse, args.http_port, reboot_log, reboot_stderr
        )
        ok, _ = wait_for_log(
            reboot_log, r"WIFI OK 192\.168\.1\.\d+", args.boot_timeout
        )
        if not ok:
            raise AssertionError("reboot Ethernet/DHCP did not start")
        ok, _ = wait_for_log(
            reboot_log, r"MQTT OK 192\.168\.1\.7", args.boot_timeout
        )
        if not ok:
            raise AssertionError("reboot MQTT did not connect")
        if not wait_for_http(args.http_port, 10.0):
            raise AssertionError("reboot HTTP server did not answer")
        data = wait_for_http_data(
            args.http_port,
            None,
            lambda d: (
                d.get("control_mode") == "manual"
                and str(d.get("manual_mode")) == "3"
                and str(d.get("manual_setpoint")) == "55"
                and len(d.get("boot_log", [])) >= 2
            ),
            20.0,
        )
        log(
            "persistance FAT OK après redémarrage : mode="
            f"{data['control_mode']} {data['manual_mode']}/{data['manual_setpoint']} "
            f"boot_log={len(data['boot_log'])}"
        )

        success = True
        log("ALL QEMU MICROPYTHON TESTS PASSED")
        return 0
    except Exception as exc:
        log(f"TEST FAILED: {exc}")
        return 1
    finally:
        stop_qemu(qemu_proc, stderr_handle)
        sim.stop()
        broker.stop()
        if log_file.exists():
            text = log_file.read_text(errors="replace")
            tail = "\n".join(text.splitlines()[-50:])
            print(
                f"[qemu-mpy] ---- serial log tail ----\n{tail}\n[qemu-mpy] ---- end ----",
                flush=True,
            )
        if not success and qemu_stderr.exists():
            err_text = qemu_stderr.read_text(errors="replace")
            if err_text.strip():
                err_tail = "\n".join(err_text.splitlines()[-30:])
                print(
                    f"[qemu-mpy] ---- qemu stderr tail ----\n{err_tail}\n"
                    f"[qemu-mpy] ---- end ----",
                    flush=True,
                )


if __name__ == "__main__":
    raise SystemExit(main())
