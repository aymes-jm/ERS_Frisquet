#!/usr/bin/env python3
"""Launch the original MicroPython application in QEMU for browser testing.

Builds (if needed) the MicroPython v1.29.0 QEMU firmware + application flash
image, starts the simulated Tasmota MQTT broker and QEMU (emulated openeth
Ethernet + slirp forwarding HTTP to 127.0.0.1:8080), waits for the web server
and MQTT connection, then optionally opens Chrome. Press Ctrl-C to stop QEMU
and the broker.
"""

from __future__ import annotations

import argparse
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from build_qemu_image import DEFAULT_BUILD_DIR, prepare_image  # noqa: E402
from mqtt_broker_sim import MQTTBroker, SensorSimulator  # noqa: E402
from qemu_common import (  # noqa: E402
    build_qemu_cmd,
    find_chrome,
    find_qemu,
    log,
    wait_for_log,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="QEMU interactif MicroPython pour test dans Chrome"
    )
    parser.add_argument("--build-dir", default=str(DEFAULT_BUILD_DIR))
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--sensor-interval", type=float, default=1.0)
    parser.add_argument("--boot-timeout", type=float, default=45.0)
    parser.add_argument(
        "--micropython-src",
        default=None,
        help="Source MicroPython v1.29.0 deja extraite (sinon telechargement)",
    )
    parser.add_argument(
        "--force-firmware",
        action="store_true",
        help="Reconstruit le firmware MicroPython QEMU avant de lancer",
    )
    parser.add_argument("--no-browser", action="store_true", help="ne pas lancer Chrome")
    parser.add_argument("--qemu", default=None)
    args = parser.parse_args()

    build_dir = Path(args.build_dir).resolve()
    flash_image, _, efuse = prepare_image(
        build_dir,
        force_firmware=args.force_firmware,
        source=Path(args.micropython_src) if args.micropython_src else None,
    )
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

    qemu = args.qemu or find_qemu()
    qemu_cmd = build_qemu_cmd(qemu, flash_image, efuse, args.http_port, log_file)
    log("QEMU: " + " ".join(qemu_cmd))
    stderr_handle = qemu_stderr.open("wb")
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
        ok, _ = wait_for_log(log_file, r"WIFI OK 192\.168\.1\.\d+", args.boot_timeout)
        if not ok:
            log("Le reseau openeth/DHCP n'a pas demarre. Voir " + str(log_file))
            return 1
        ok, _ = wait_for_log(log_file, r"MQTT OK 192\.168\.1\.7", args.boot_timeout)
        if not ok:
            log("MQTT ne s'est pas connecte. Voir " + str(log_file))
            return 1

        # Confirm the slirp port forward actually answers.
        deadline = time.time() + 15.0
        while time.time() < deadline:
            if stop_event.is_set():
                return 1
            try:
                with urllib.request.urlopen(url, timeout=3.0) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.3)
        else:
            log(f"{url} ne repond pas. Voir {log_file}")
            return 1

        log(f"Application prete : {url}  (mot de passe web par defaut : pwd)")
        log(f"Journal serie : {log_file}")
        log("Appuyez sur Ctrl-C pour arreter QEMU et le broker MQTT.")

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
                log(f"QEMU s'est arrete (code {qemu_proc.returncode}). Voir {log_file}")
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
        log("QEMU et broker MQTT arretes.")
        if chrome_proc is not None:
            log("Chrome laisse ouvert ; fermez l'onglet manuellement si besoin.")


if __name__ == "__main__":
    raise SystemExit(main())
