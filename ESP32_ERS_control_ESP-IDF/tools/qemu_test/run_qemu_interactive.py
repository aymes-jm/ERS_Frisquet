#!/usr/bin/env python3
"""Launch the QEMU firmware interactively for browser testing.

Starts the simulated Tasmota MQTT broker and QEMU (Ethernet openeth + HTTP port
forward), waits for the web server and MQTT connection, then optionally opens
Chrome on http://127.0.0.1:8080. Press Ctrl-C to stop QEMU and the broker.
"""

from __future__ import annotations

import argparse
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

from mqtt_broker_sim import MQTTBroker, SensorSimulator  # noqa: E402
from run_qemu_test import build_flash_image, wait_for_log  # noqa: E402


def log(message: str) -> None:
    print(f"[qemu-interactive] {message}", flush=True)


def find_chrome() -> str | None:
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="QEMU interactif pour test dans Chrome")
    parser.add_argument("--build-dir", default=str(PROJECT_DIR / "build_qemu"))
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--sensor-interval", type=float, default=1.0)
    parser.add_argument("--boot-timeout", type=float, default=40.0)
    parser.add_argument("--no-browser", action="store_true", help="ne pas lancer Chrome")
    parser.add_argument(
        "--qemu",
        default=shutil.which("qemu-system-xtensa") or "qemu-system-xtensa",
    )
    args = parser.parse_args()

    build_dir = Path(args.build_dir).resolve()
    if not (build_dir / "frisquet_ers_control.bin").exists():
        log(
            f"Firmware absent dans {build_dir}. Construisez d'abord avec "
            "idf.py -B build_qemu -DSDKCONFIG=build_qemu/sdkconfig "
            '-DSDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.qemu.defaults" build'
        )
        return 1
    flash_image = build_flash_image(build_dir)
    efuse = build_dir / "qemu_efuse.bin"
    out_dir = build_dir / "qemu_test"
    out_dir.mkdir(exist_ok=True)
    log_file = out_dir / "serial_interactive.log"
    qemu_stderr = out_dir / "qemu_interactive.stderr.log"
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

    stop_event = threading.Event()

    def on_signal(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    url = f"http://127.0.0.1:{args.http_port}/"
    chrome_proc = None
    try:
        ok, _ = wait_for_log(log_file, r"HTTP server started on port 80", args.boot_timeout)
        if not ok:
            log("Le serveur web n'a pas démarré. Voir " + str(log_file))
            return 1
        ok, _ = wait_for_log(log_file, r"MQTT OK 10\.0\.2\.2", args.boot_timeout)
        if not ok:
            log("MQTT ne s'est pas connecté. Voir " + str(log_file))
            return 1

        # Confirm the slirp port forward actually answers.
        deadline = time.time() + 10.0
        while time.time() < deadline:
            if stop_event.is_set():
                return 1
            try:
                with urllib.request.urlopen(url, timeout=1.0) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.3)
        else:
            log(f"{url} ne répond pas. Voir {log_file}")
            return 1

        log(f"Application prête : {url}  (mot de passe web par défaut : pwd)")
        log(f"Journal série : {log_file}")
        log("Appuyez sur Ctrl-C pour arrêter QEMU et le broker MQTT.")

        if not args.no_browser:
            chrome = find_chrome()
            if chrome:
                log(f"Ouverture de Chrome : {chrome}")
                chrome_proc = subprocess.Popen(
                    [chrome, "--new-window", url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                log("Chrome introuvable ; ouvrez l'URL manuellement dans votre navigateur.")

        while not stop_event.is_set():
            if qemu_proc.poll() is not None:
                log(f"QEMU s'est arrêté (code {qemu_proc.returncode}). Voir {log_file}")
                break
            stop_event.wait(0.25)
        return 0
    finally:
        try:
            qemu_proc.terminate()
            qemu_proc.wait(timeout=5)
        except Exception:
            qemu_proc.kill()
        stderr_handle.close()
        sim.stop()
        broker.stop()
        log("QEMU et broker MQTT arrêtés.")
        if chrome_proc is not None:
            log("Chrome laissé ouvert ; fermez l'onglet manuellement si besoin.")


if __name__ == "__main__":
    raise SystemExit(main())
