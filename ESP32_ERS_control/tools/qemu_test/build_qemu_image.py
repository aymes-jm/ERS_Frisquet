#!/usr/bin/env python3
"""Build MicroPython v1.29.0 QEMU firmware and the application flash image.

The script prepares, outside the application code:
  * a MicroPython ESP32_GENERIC/QEMU variant using the emulated openeth MAC
    (CONFIG_ETH_USE_OPENETH=y) instead of WiFi;
  * minimal idempotent patches to MicroPython v1.29.0 (QEMU build only):
      - network_lan.c: do not use the internal ESP32 EMAC for PHY_OPENETH;
      - esp32_rmt.c: report RMT as unavailable in QEMU so the original
        ers_tx.py uses its built-in software fallback;
      - modsocket.c: raise the listen backlog under QEMU so parallel browser
        connections (Chrome) complete their TCP handshake promptly;
  * a 2 MiB FAT (4 KiB sectors, matching MicroPython ESP32 Partition block
    size) VFS partition containing the original application files (compiled
    like flash_micropython.sh with build_strings.py + mpy-cross) and isolated
    test shims from overlay/;
  * a 4 MiB QEMU flash image and a default ESP32 efuse image.

The original project files are never modified. Build outputs go to
tools/qemu_test/build/ (ignored by git).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SCRIPT_DIR.parent.parent
OVERLAY_DIR = SCRIPT_DIR / "overlay"
DEFAULT_BUILD_DIR = SCRIPT_DIR / "build"

MICROPYTHON_VERSION = "1.29.0"
SOURCE_URL = (
    f"https://micropython.org/resources/source/micropython-{MICROPYTHON_VERSION}.tar.xz"
)
FLASH_SIZE = 4 * 1024 * 1024
VFS_OFFSET = 0x200000
VFS_SIZE = 2 * 1024 * 1024
EFUSE_SIZE = 124

NVAR_OPENETH_PATCH_OLD = """    #if CONFIG_IDF_TARGET_ESP32 || CONFIG_IDF_TARGET_ESP32P4
    if (!IS_SPI_PHY(args[ARG_phy_type].u_int)) {
        if (self->mdc_pin == -1 || self->mdio_pin == -1) {"""

NVAR_OPENETH_PATCH_NEW = """    #if CONFIG_IDF_TARGET_ESP32 || CONFIG_IDF_TARGET_ESP32P4
    // SPI PHYs and the emulated OpenCores MAC don't use the internal EMAC.
    bool use_internal_emac = !IS_SPI_PHY(args[ARG_phy_type].u_int);
    #if CONFIG_ETH_USE_OPENETH
    use_internal_emac = use_internal_emac && args[ARG_phy_type].u_int != PHY_OPENETH;
    #endif
    if (use_internal_emac) {
        if (self->mdc_pin == -1 || self->mdio_pin == -1) {"""

RMT_PATCH_MARKER = "RMT non emule par QEMU"
RMT_PATCH_OLD = """static mp_obj_t esp32_rmt_make_new(const mp_obj_type_t *type, size_t n_args, size_t n_kw, const mp_obj_t *all_args) {
    static const mp_arg_t allowed_args[] = {"""
RMT_PATCH_NEW = """static mp_obj_t esp32_rmt_make_new(const mp_obj_type_t *type, size_t n_args, size_t n_kw, const mp_obj_t *all_args) {
    #if CONFIG_ETH_USE_OPENETH
    // QEMU n'emule pas le peripherique RMT : rendre RMT indisponible pour que
    // ers_tx.py original utilise son repli logiciel (test harness QEMU).
    mp_raise_msg(&mp_type_OSError, MP_ERROR_TEXT("RMT non emule par QEMU"));
    #endif
    static const mp_arg_t allowed_args[] = {"""

BACKLOG_PATCH_MARKER = "QEMU slirp hostfwd"
BACKLOG_PATCH_OLD = """    self->state = SOCKET_STATE_CONNECTED;
    int r = lwip_listen(self->fd, backlog);"""
BACKLOG_PATCH_NEW = """    self->state = SOCKET_STATE_CONNECTED;
    #if CONFIG_ETH_USE_OPENETH
    // QEMU slirp hostfwd : Chrome ouvre plusieurs connexions HTTP en parallele
    // alors que app.py ecoute avec backlog=1 pour borner les pbufs lwIP. Sous
    // QEMU, un backlog de 1 fait perdre/retarder les SYN des connexions
    // suivantes. Augmenter uniquement la file d'ecoute dans le firmware QEMU ;
    // l'application continue de servir un seul client HTTP a la fois.
    if (backlog < 8) {
        backlog = 8;
    }
    #endif
    int r = lwip_listen(self->fd, backlog);"""

SDKCONFIG_QEMU = """# OpenCores Ethernet MAC emulated by Espressif QEMU (no WiFi in QEMU).
CONFIG_ETH_USE_OPENETH=y
CONFIG_ETH_OPENETH_DMA_RX_BUFFER_NUM=8
CONFIG_ETH_OPENETH_DMA_TX_BUFFER_NUM=4
CONFIG_ETH_USE_SPI_ETHERNET=n
# Reduce firmware size/build time: BLE is not used by the simulation.
CONFIG_BT_ENABLED=n
CONFIG_BT_NIMBLE_ENABLED=n
CONFIG_BT_CONTROLLER_ENABLED=n
"""

MPCONFIGVARIANT_QEMU = """set(MICROPY_PY_BTREE OFF)

list(APPEND SDKCONFIG_DEFAULTS
    boards/ESP32_GENERIC/sdkconfig.qemu
)

list(APPEND MICROPY_DEF_BOARD
    MICROPY_HW_BOARD_NAME="Generic ESP32 module with QEMU"
    MICROPY_HW_ENABLE_UART_REPL=1
    MICROPY_PY_BLUETOOTH=0
)
"""

MANIFEST_QEMU = """freeze("$(PORT_DIR)/modules")
"""


def log(message: str) -> None:
    print(f"[qemu-build] {message}", flush=True)


def find_idf_path() -> Path:
    candidates = []
    if os.environ.get("IDF_PATH"):
        candidates.append(Path(os.environ["IDF_PATH"]))
    candidates.extend([Path.home() / "esp" / "esp-idf", Path("/home/aymes/esp/esp-idf")])
    for candidate in candidates:
        if (candidate / "export.sh").exists():
            return candidate
    raise RuntimeError(
        "ESP-IDF introuvable (definissez IDF_PATH ou installez ESP-IDF v5.3.x)"
    )


def run(cmd: list[str], cwd: Path | None = None) -> None:
    subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=True)


def run_idf_shell(idf_path: Path, command: str, cwd: Path | None = None) -> None:
    shell_cmd = f'source "{idf_path}/export.sh" >/dev/null 2>&1 && {command}'
    subprocess.run(
        ["bash", "-c", shell_cmd],
        cwd=str(cwd) if cwd else None,
        check=True,
    )


def ensure_source(build_dir: Path, source: Path | None) -> Path:
    if source is not None:
        source = source.resolve()
        if not (source / "ports" / "esp32" / "network_lan.c").exists():
            raise RuntimeError(f"Source MicroPython invalide : {source}")
        return source
    src_dir = build_dir / "src"
    extracted = src_dir / f"micropython-{MICROPYTHON_VERSION}"
    if (extracted / "ports" / "esp32" / "network_lan.c").exists():
        return extracted
    src_dir.mkdir(parents=True, exist_ok=True)
    archive = src_dir / f"micropython-{MICROPYTHON_VERSION}.tar.xz"
    if not archive.exists():
        log(f"Téléchargement de MicroPython v{MICROPYTHON_VERSION}...")
        urllib.request.urlretrieve(SOURCE_URL, archive)
    log(f"Extraction de {archive.name}...")
    with tarfile.open(archive, "r:xz") as tar:
        tar.extractall(src_dir)
    if not extracted.exists():
        # Certaines archives ont un nom de dossier avec un suffixe.
        matches = list(src_dir.glob(f"micropython-{MICROPYTHON_VERSION}*"))
        dirs = [p for p in matches if p.is_dir() and (p / "ports").is_dir()]
        if not dirs:
            raise RuntimeError("Dossier source MicroPython introuvable après extraction")
        extracted = dirs[0]
    return extracted


def apply_patches(src: Path) -> None:
    lan_path = src / "ports" / "esp32" / "network_lan.c"
    text = lan_path.read_text()
    if NVAR_OPENETH_PATCH_NEW not in text:
        if NVAR_OPENETH_PATCH_OLD not in text:
            raise RuntimeError(
                "Contexte network_lan.c introuvable pour le patch PHY_OPENETH"
            )
        lan_path.write_text(text.replace(NVAR_OPENETH_PATCH_OLD, NVAR_OPENETH_PATCH_NEW, 1))
        log("Patch network_lan.c (PHY_OPENETH sans EMAC interne ESP32) appliqué")
    else:
        log("Patch network_lan.c déjà appliqué")

    rmt_path = src / "ports" / "esp32" / "esp32_rmt.c"
    text = rmt_path.read_text()
    if RMT_PATCH_MARKER not in text:
        if RMT_PATCH_OLD not in text:
            raise RuntimeError("Contexte esp32_rmt.c introuvable pour le patch QEMU")
        rmt_path.write_text(text.replace(RMT_PATCH_OLD, RMT_PATCH_NEW, 1))
        log("Patch esp32_rmt.c (RMT indisponible sous QEMU) appliqué")
    else:
        log("Patch esp32_rmt.c déjà appliqué")

    sock_path = src / "ports" / "esp32" / "modsocket.c"
    text = sock_path.read_text()
    if BACKLOG_PATCH_MARKER not in text:
        if BACKLOG_PATCH_OLD not in text:
            raise RuntimeError("Contexte modsocket.c introuvable pour le patch QEMU")
        sock_path.write_text(text.replace(BACKLOG_PATCH_OLD, BACKLOG_PATCH_NEW, 1))
        log("Patch modsocket.c (backlog listen QEMU) appliqué")
    else:
        log("Patch modsocket.c déjà appliqué")


def prepare_variant(src: Path, manifest_path: Path) -> None:
    board_dir = src / "ports" / "esp32" / "boards" / "ESP32_GENERIC"
    (board_dir / "sdkconfig.qemu").write_text(SDKCONFIG_QEMU)
    (board_dir / "mpconfigvariant_QEMU.cmake").write_text(MPCONFIGVARIANT_QEMU)
    manifest_path.write_text(MANIFEST_QEMU)

    # Le manifeste minimal ne requiert pas micropython-lib, mais le système de
    # build vérifie la présence de ce marqueur.
    mpy_lib = src / "lib" / "micropython-lib"
    if not (mpy_lib / "README.md").exists():
        mpy_lib.mkdir(parents=True, exist_ok=True)
        (mpy_lib / "README.md").write_text(
            "placeholder for minimal QEMU frozen manifest\n"
        )


def build_firmware(src: Path, build_dir: Path, manifest_path: Path) -> None:
    idf_path = find_idf_path()
    prepare_variant(src, manifest_path)
    apply_patches(src)

    mpy_cross = src / "mpy-cross" / "build" / "mpy-cross"
    if not mpy_cross.exists():
        log("Compilation de mpy-cross...")
        run_idf_shell(idf_path, f'make -C "{src}/mpy-cross" -j4')
    if not mpy_cross.exists():
        raise RuntimeError("mpy-cross introuvable après compilation")

    log("Compilation du firmware MicroPython QEMU (peut prendre plusieurs minutes)...")
    run_idf_shell(
        idf_path,
        (
            f'cd "{src}/ports/esp32" && '
            f'make BOARD=ESP32_GENERIC BOARD_VARIANT=QEMU '
            f'FROZEN_MANIFEST="{manifest_path}" -j4'
        ),
    )


def copy_firmware_artifacts(src: Path, build_dir: Path) -> None:
    fw_build = src / "ports" / "esp32" / "build-ESP32_GENERIC-QEMU"
    artifacts_dir = build_dir / "firmware"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    mapping = {
        "bootloader.bin": fw_build / "bootloader" / "bootloader.bin",
        "partition-table.bin": fw_build / "partition_table" / "partition-table.bin",
        "micropython.bin": fw_build / "micropython.bin",
    }
    for name, src_path in mapping.items():
        if not src_path.exists():
            raise RuntimeError(f"Artefact firmware absent : {src_path}")
        shutil.copy2(src_path, artifacts_dir / name)
    mpy_cross = src / "mpy-cross" / "build" / "mpy-cross"
    if mpy_cross.exists():
        shutil.copy2(mpy_cross, build_dir / "mpy-cross")
        os.chmod(build_dir / "mpy-cross", 0o755)


def firmware_ready(build_dir: Path) -> bool:
    fw_dir = build_dir / "firmware"
    return all(
        (fw_dir / name).exists()
        for name in ("bootloader.bin", "partition-table.bin", "micropython.bin")
    )


def ensure_mpy_cross(build_dir: Path, src: Path | None) -> Path:
    target = build_dir / "mpy-cross"
    if target.exists():
        return target
    if src is not None:
        candidate = src / "mpy-cross" / "build" / "mpy-cross"
        if candidate.exists():
            shutil.copy2(candidate, target)
            os.chmod(target, 0o755)
            return target
        idf_path = find_idf_path()
        run_idf_shell(idf_path, f'make -C "{src}/mpy-cross" -j4')
        if candidate.exists():
            shutil.copy2(candidate, target)
            os.chmod(target, 0o755)
            return target
    raise RuntimeError(
        "mpy-cross absent dans tools/qemu_test/build ; relancez sans --skip-firmware-build"
    )


def make_base_flash(build_dir: Path) -> bytes:
    fw_dir = build_dir / "firmware"
    image = bytearray(b"\xff" * FLASH_SIZE)
    for name, offset in (
        ("bootloader.bin", 0x1000),
        ("partition-table.bin", 0x8000),
        ("micropython.bin", 0x10000),
    ):
        data = (fw_dir / name).read_bytes()
        if offset + len(data) > VFS_OFFSET:
            raise RuntimeError(f"{name} chevauche la partition VFS")
        image[offset : offset + len(data)] = data
    return bytes(image)


def ensure_efuse(build_dir: Path) -> Path:
    efuse = build_dir / "qemu_efuse.bin"
    if efuse.exists():
        return efuse
    idf_path = find_idf_path()
    qemu_ext = idf_path / "tools" / "idf_py_actions" / "qemu_ext.py"
    source = qemu_ext.read_text()
    match = re.search(
        r"'esp32': QemuTarget\(\s*'esp32',.*?binascii\.unhexlify\(\s*(.*?)\)",
        source,
        re.S,
    )
    if match:
        hex_data = "".join(re.findall(r"'([0-9a-f]+)'", match.group(1)))
        data = bytes.fromhex(hex_data)
    else:
        # Repli : contenu par défaut d'une eFuse ESP32 vierge sous QEMU.
        data = bytes.fromhex("00" * EFUSE_SIZE)
    efuse.write_bytes(data[:EFUSE_SIZE].ljust(EFUSE_SIZE, b"\x00"))
    return efuse


def compile_application(build_dir: Path, mpy_cross: Path) -> Path:
    fs_build = build_dir / "fs_build"
    if fs_build.exists():
        shutil.rmtree(fs_build)
    fs_build.mkdir(parents=True)
    strings_bin = fs_build / "strings.bin"
    app_build_py = fs_build / "app_build.py"
    log("Préparation des chaînes et compilation .mpy (build_strings.py + mpy-cross)...")
    run(
        [
            sys.executable,
            str(PROJECT_DIR / "build_strings.py"),
            str(PROJECT_DIR / "app.py"),
            str(app_build_py),
            str(strings_bin),
        ]
    )
    for module in ("app", "control", "ers_tx"):
        source = app_build_py if module == "app" else PROJECT_DIR / f"{module}.py"
        run(
            [
                str(mpy_cross),
                "-O3",
                "-X",
                "no-source-lines",
                "-s",
                f"{module}.py",
                "-o",
                str(fs_build / f"{module}.mpy"),
                str(source),
            ]
        )
    return fs_build


def create_vfs_image(build_dir: Path, fs_build: Path) -> Path:
    vfs_image = build_dir / "vfs.img"
    if vfs_image.exists():
        vfs_image.unlink()
    with vfs_image.open("wb") as handle:
        handle.truncate(VFS_SIZE)
    # MicroPython ESP32 utilise des blocs de 4096 octets pour Partition(vfs).
    run(["mkfs.fat", "-S", "4096", "-F", "12", "-n", "VFS", str(vfs_image)])

    def mcopy(source: Path, dest: str) -> None:
        run(["mcopy", "-i", str(vfs_image), str(source), dest])

    run(["mmd", "-i", str(vfs_image), "::/umqtt", "::/static"])
    for name in ("app.mpy", "control.mpy", "ers_tx.mpy", "strings.bin"):
        mcopy(fs_build / name, f"::/{name}")
    # Code original non modifié.
    mcopy(PROJECT_DIR / "main.py", "::/main.py")
    mcopy(PROJECT_DIR / "umqtt" / "__init__.py", "::/umqtt/__init__.py")
    mcopy(PROJECT_DIR / "umqtt" / "simple.py", "::/umqtt/simple.py")
    for path in sorted((PROJECT_DIR / "static").iterdir()):
        if not path.is_file() or path.name.endswith(".template.html"):
            continue
        mcopy(path, f"::/static/{path.name}")
    # Shims isolés pour QEMU : wifi_boot Ethernet + ntptime du firmware standard.
    mcopy(OVERLAY_DIR / "wifi_boot.py", "::/wifi_boot.py")
    mcopy(OVERLAY_DIR / "ntptime.py", "::/ntptime.py")
    return vfs_image


def prepare_image(
    build_dir: Path,
    force_firmware: bool = False,
    source: Path | None = None,
    build_if_missing: bool = True,
) -> tuple[Path, Path, Path]:
    build_dir = build_dir.resolve()
    build_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = build_dir / "manifest_qemu.py"

    need_build = force_firmware or not firmware_ready(build_dir) or not (build_dir / "mpy-cross").exists()
    src: Path | None = None
    if need_build:
        if not build_if_missing:
            raise RuntimeError("Firmware MicroPython QEMU absent ; lancez build_qemu_image.py")
        src = ensure_source(build_dir, source)
        build_firmware(src, build_dir, manifest_path)
        copy_firmware_artifacts(src, build_dir)
    elif source is not None:
        src = source.resolve()

    mpy_cross = ensure_mpy_cross(build_dir, src)
    fs_build = compile_application(build_dir, mpy_cross)
    vfs_image = create_vfs_image(build_dir, fs_build)
    flash_image = build_dir / "flash_image.bin"
    base = make_base_flash(build_dir)
    if len(vfs_image.read_bytes()) != VFS_SIZE:
        raise RuntimeError("Taille de l'image VFS inattendue")
    image = bytearray(base)
    image[VFS_OFFSET : VFS_OFFSET + VFS_SIZE] = vfs_image.read_bytes()
    flash_image.write_bytes(image)
    efuse = ensure_efuse(build_dir)
    return flash_image, vfs_image, efuse


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Construit MicroPython QEMU et l'image flash de l'application"
    )
    parser.add_argument("--build-dir", default=str(DEFAULT_BUILD_DIR))
    parser.add_argument(
        "--micropython-src",
        default=None,
        help="Source MicroPython v1.29.0 déjà extraite (sinon téléchargement)",
    )
    parser.add_argument(
        "--force-firmware",
        action="store_true",
        help="Reconstruit le firmware MicroPython même si les binaires existent",
    )
    args = parser.parse_args()
    start = time.time()
    flash_image, vfs_image, efuse = prepare_image(
        Path(args.build_dir),
        force_firmware=args.force_firmware,
        source=Path(args.micropython_src) if args.micropython_src else None,
    )
    log(f"Image flash prête : {flash_image}")
    log(f"Partition VFS FAT  : {vfs_image}")
    log(f"eFuse QEMU         : {efuse}")
    log(f"Terminé en {time.time() - start:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
