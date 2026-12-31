#!/usr/bin/env python3
"""Shared helpers for the MicroPython QEMU simulation."""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import time
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SCRIPT_DIR.parent.parent
DEFAULT_BUILD_DIR = SCRIPT_DIR / "build"


def log(message: str) -> None:
    print(f"[qemu-mpy] {message}", flush=True)


def find_chrome() -> str | None:
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    return None


def find_qemu() -> str:
    candidates: list[str] = []
    for env_name in ("QEMU_XTENSA", "ESP_QEMU"):
        if os.environ.get(env_name):
            candidates.append(os.environ[env_name])
    tools_dir = Path.home() / ".espressif" / "tools" / "qemu-xtensa"
    if tools_dir.exists():
        candidates.extend(
            str(path)
            for path in sorted(
                tools_dir.glob("*/qemu/bin/qemu-system-xtensa"), reverse=True
            )
        )
    candidates.append("/home/aymes/.espressif/tools/qemu-xtensa/esp_develop_9.0.0_20240606/qemu/bin/qemu-system-xtensa")
    for candidate in candidates:
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    which = shutil.which("qemu-system-xtensa")
    if which:
        return which
    raise RuntimeError(
        "QEMU Espressif introuvable (installez qemu-xtensa ou definissez QEMU_XTENSA)"
    )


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
        req_headers = {"User-Agent": "frisquet-mpy-qemu-test"}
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


def wait_for_http(port: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.3)
    return False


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


def build_qemu_cmd(
    qemu: str,
    flash_image: Path,
    efuse: Path,
    http_port: int,
    log_file: Path,
) -> list[str]:
    # Le reseau slirp personnalise expose l'hote QEMU en 192.168.1.7, adresse
    # MQTT par defaut de l'application MicroPython originale.
    return [
        qemu,
        "-M", "esp32",
        "-m", "4M",
        "-drive", f"file={flash_image},if=mtd,format=raw",
        "-drive", f"file={efuse},if=none,format=raw,id=efuse",
        "-global", "driver=nvram.esp32.efuse,property=drive,value=efuse",
        "-global", "driver=timer.esp32.timg,property=wdt_disable,value=true",
        "-nic",
        (
            "user,model=open_eth,net=192.168.1.0/24,host=192.168.1.7,"
            f"dhcpstart=192.168.1.15,hostfwd=tcp:127.0.0.1:{http_port}-:80"
        ),
        "-display", "none",
        "-monitor", "none",
        "-serial", f"file:{log_file}",
    ]
