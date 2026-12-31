#!/usr/bin/env python3
"""Run the Frisquet ERS firmware in Espressif QEMU and exercise it.

Prerequisites:
  * Build the QEMU firmware first:
      source $IDF_PATH/export.sh
      idf.py -B build_qemu -DSDKCONFIG=build_qemu/sdkconfig \\
          -DSDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.qemu.defaults" build
  * QEMU Espressif fork available in PATH (idf_tools.py install qemu-xtensa)

The script:
  1. starts a small MQTT broker publishing Tasmota indoor/wind payloads,
  2. boots the firmware in QEMU with Ethernet openeth + HTTP port forward,
  3. checks MQTT reception through /data, web login, /history,
  4. sends a manual ERS command and verifies the ERS logs,
  5. leaves all artifacts in build_qemu/qemu_test/.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

from mqtt_broker_sim import MQTTBroker, SensorSimulator  # noqa: E402


def log(message: str) -> None:
    print(f"[qemu-test] {message}", flush=True)


def find_qemu() -> str:
    candidates = []
    for env_name in ("QEMU_XTENSA", "ESP_QEMU"):
        if os.environ.get(env_name):
            candidates.append(os.environ[env_name])
    tools_dir = Path.home() / ".espressif" / "tools" / "qemu-xtensa"
    if tools_dir.exists():
        candidates.extend(
            str(path)
            for path in sorted(tools_dir.glob("*/qemu/bin/qemu-system-xtensa"), reverse=True)
        )
    which = shutil.which("qemu-system-xtensa")
    if which:
        candidates.append(which)
    for candidate in candidates:
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return "qemu-system-xtensa"


def build_flash_image(build_dir: Path) -> Path:
    flash_image = build_dir / "flash_image.bin"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "esptool",
            "--chip=esp32",
            "merge_bin",
            "--output",
            str(flash_image),
            "--fill-flash-size=4MB",
            "@flash_args",
        ],
        cwd=build_dir,
        check=True,
    )
    efuse = build_dir / "qemu_efuse.bin"
    if not efuse.exists():
        idf_path = os.environ.get("IDF_PATH", "/home/aymes/esp/esp-idf")
        qemu_ext = Path(idf_path) / "tools" / "idf_py_actions" / "qemu_ext.py"
        source = qemu_ext.read_text()
        match = re.search(
            r"'esp32': QemuTarget\(\s*'esp32',.*?binascii\.unhexlify\(\s*(.*?)\)",
            source,
            re.S,
        )
        if not match:
            raise RuntimeError("unable to extract ESP32 default efuse image")
        hex_data = "".join(re.findall(r"'([0-9a-f]+)'", match.group(1)))
        efuse.write_bytes(bytes.fromhex(hex_data))
    return flash_image


def http_request(
    port: int,
    method: str,
    path: str,
    body: str | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 3.0,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        req_headers = {"User-Agent": "frisquet-qemu-test"}
        if headers:
            req_headers.update(headers)
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


def wait_for_log(log_file: Path, pattern: str, timeout: float, start: int = 0) -> tuple[bool, int]:
    regex = re.compile(pattern)
    deadline = time.time() + timeout
    while time.time() < deadline:
        text = log_file.read_text(errors="replace") if log_file.exists() else ""
        search_text = text[start:]
        match = regex.search(search_text)
        if match:
            return True, start + match.end()
        time.sleep(0.2)
    return False, start


def wait_for_http_data(
    port: int,
    cookie: str | None,
    predicate,
    timeout: float,
) -> dict:
    deadline = time.time() + timeout
    last_error = None
    last_data = None
    while time.time() < deadline:
        try:
            headers = {"Cookie": cookie} if cookie else None
            status, _, body = http_request(port, "GET", "/data", headers=headers)
            if status == 200:
                data = json.loads(body.decode("utf-8"))
                last_data = data
                if predicate(data):
                    return data
            else:
                last_error = f"HTTP {status}"
        except Exception as exc:
            last_error = str(exc)
        time.sleep(0.5)
    raise AssertionError(f"/data condition timeout; last={last_data!r}; error={last_error!r}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--build-dir", default=str(PROJECT_DIR / "build_qemu"))
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--sensor-interval", type=float, default=1.0)
    parser.add_argument("--boot-timeout", type=float, default=40.0)
    parser.add_argument("--qemu", default=find_qemu())
    args = parser.parse_args()

    build_dir = Path(args.build_dir).resolve()
    flash_image = build_flash_image(build_dir)
    efuse = build_dir / "qemu_efuse.bin"
    out_dir = build_dir / "qemu_test"
    out_dir.mkdir(exist_ok=True)
    log_file = out_dir / "serial.log"
    qemu_stderr = out_dir / "qemu.stderr.log"
    if log_file.exists():
        log_file.unlink()

    broker = MQTTBroker("0.0.0.0", args.mqtt_port)
    sim = SensorSimulator(broker, interval=args.sensor_interval)
    broker.start()
    sim.start()

    stderr_handle = qemu_stderr.open("wb")
    qemu_cmd = [
        args.qemu,
        "-M", "esp32",
        "-m", "4M",
        "-drive", f"file={flash_image},if=mtd,format=raw",
        "-drive", f"file={efuse},if=none,format=raw,id=efuse",
        "-global", "driver=nvram.esp32.efuse,property=drive,value=efuse",
        "-global", "driver=timer.esp32.timg,property=wdt_disable,value=true",
        "-nic",
        f"user,model=open_eth,hostfwd=tcp:127.0.0.1:{args.http_port}-:80",
        "-display", "none",
        "-monitor", "none",
        "-serial", f"file:{log_file}",
    ]
    log("QEMU: " + " ".join(qemu_cmd))
    qemu_proc = subprocess.Popen(
        qemu_cmd,
        stdout=subprocess.DEVNULL,
        stderr=stderr_handle,
        stdin=subprocess.DEVNULL,
    )

    success = False
    try:
        ok, _ = wait_for_log(log_file, r"HTTP server started on port 80", args.boot_timeout)
        if not ok:
            raise AssertionError("HTTP server did not start")
        log("firmware web server started")

        for pattern, label in (
            (r"HTTP server started on port 80 \(core 0\)", "httpd core 0"),
            (r"NETWORK task core=0", "network task core 0"),
            (r"CONTROL task core=1", "control task core 1"),
        ):
            ok, _ = wait_for_log(log_file, pattern, args.boot_timeout)
            if not ok:
                raise AssertionError(f"dual-core pinning missing: {label}")
        log("dual-core pinning OK: web/network core 0, regulation/TX core 1")

        ok, _ = wait_for_log(log_file, r"MQTT OK 10\.0\.2\.2", args.boot_timeout)
        if not ok:
            raise AssertionError("MQTT did not connect to simulated broker")
        log("MQTT connected")

        # Wait until both simulated sensors have been consumed.
        data = wait_for_http_data(
            args.http_port,
            None,
            lambda d: (
                d.get("int_temp") == "16.50"
                and d.get("ext_temp") == "5.00"
                and d.get("err") == "Aucune"
                and d.get("valid_count", 0) >= 1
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
        assert data["outdoor_ok"] is True
        assert data["indoor_ok"] is True

        # Login and verify full admin /data + static asset.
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

        # Wait for at least one history sample (sampling period is 30 s).
        history_deadline = time.time() + 40.0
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

        # Check the automatic ERS group emitted after sensor reception.
        ok, _ = wait_for_log(log_file, r"ERS AUTO GROUP1 mode=\d+ setpoint=\d+", 10.0)
        if not ok:
            raise AssertionError("automatic ERS group was not emitted")
        log("automatic ERS group logged")

        # Manual command via API: CONFORT (3) at 55 %.
        status, headers, body = http_request(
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
            lambda d: d.get("control_mode") == "manual"
            and d.get("active_cmd") == 55
            and d.get("last_sent_mode") == 3,
            15.0,
        )
        log(
            f"manual state OK: mode={data['control_mode']} active_cmd={data['active_cmd']} "
            f"last_sent_mode={data['last_sent_mode']}"
        )

        ok, pos = wait_for_log(
            log_file, r"ERS MANUAL GROUP1 mode=3 setpoint=55 battery=0", 15.0
        )
        assert ok, "manual ERS group 1 not logged"
        log("manual ERS group 1 logged")

        # Le serveur web (core 0) doit rester disponible pendant l'emission
        # ERS (core 1) : verifier une requete HTTP juste apres le log groupe 1.
        tx_start = time.time()
        status, _, body = http_request(args.http_port, "GET", "/data", timeout=3.0)
        assert status == 200, (status, body[:100])
        log(f"HTTP /data pendant ERS TX OK ({time.time() - tx_start:.2f}s)")

        # Group 2 is emitted 30 s after group 1.
        ok, _ = wait_for_log(
            log_file, r"ERS MANUAL GROUP2 mode=3 setpoint=55 battery=0", 45.0, start=pos
        )
        assert ok, "manual ERS group 2 not logged"
        log("manual ERS group 2 logged")

        # Verify persistence / API config and reboot log via /data.
        data = wait_for_http_data(
            args.http_port,
            None,
            lambda d: d.get("control_mode") == "manual"
            and d.get("manual_mode") == 3
            and d.get("manual_setpoint") == 55
            and len(d.get("boot_log", [])) >= 1,
            5.0,
        )
        assert data["boot_log"][0]["cause"] in ("PWRON", "SW", "UNKNOWN", "HARD")
        log("boot log exposed in /data OK")

        # Confirm the broker saw a client and MQTT traffic.
        assert broker.published_count > 0
        log(f"broker published_count={broker.published_count}")
        success = True
        log("ALL QEMU TESTS PASSED")
        return 0
    except Exception as exc:
        log(f"TEST FAILED: {exc}")
        return 1
    finally:
        try:
            qemu_proc.send_signal(signal.SIGTERM)
            qemu_proc.wait(timeout=5)
        except Exception:
            qemu_proc.kill()
        stderr_handle.close()
        sim.stop()
        broker.stop()
        if log_file.exists():
            text = log_file.read_text(errors="replace")
            tail = "\n".join(text.splitlines()[-40:])
            print(f"[qemu-test] ---- serial log tail ----\n{tail}\n[qemu-test] ---- end ----", flush=True)
        if not success and qemu_stderr.exists():
            err = qemu_stderr.read_text(errors="replace")
            if err.strip():
                print(f"[qemu-test] QEMU stderr:\n{err}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
