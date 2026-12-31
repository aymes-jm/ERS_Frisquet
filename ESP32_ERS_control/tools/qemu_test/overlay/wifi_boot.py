# Shim de simulation QEMU pour wifi_boot.py.
#
# Ce fichier remplace uniquement l'initialisation reseau dans l'image de test
# QEMU : le code applicatif original (main.py, app.py, control.py, ers_tx.py,
# umqtt/, static/) n'est pas modifie. QEMU n'emule pas le WiFi ; on expose donc
# l'interface Ethernet OpenCores (openeth) de QEMU derriere une petite classe
# compatible avec l'API "station" utilisee par app.py.

import gc
import network
import time

WIFI_SSID = "DOMOTIC"
WIFI_PASSWORD = "Hello!?123"
WIFI_MODE = "sta"
WIFI_AP_SSID = "Frisquet-ERS-Control"
WIFI_AP_PASSWORD = "frisquet123"
WIFI_CONFIG_PATH = "/wifi.json"
MDNS_HOSTNAME = "frisquet-ers-control"

active_mode = "sta"
_sta = None
boot_ticks_ms = None
boot_reset_cause = None


def _install_strings_cache():
    """Cache /strings.bin en RAM pour QEMU.

    Le code original compile par build_strings.py lit ses chaines dans
    /strings.bin via open()+seek()+read()+close() a chaque appel de _S().
    Sur QEMU, chaque lecture FAT declenche une lecture de flash emulee tres
    lente (~60 ms), ce qui ralentit artificiellement toute la boucle
    principale. Ce shim de test sert uniquement les ouvertures en lecture de
    /strings.bin depuis une copie RAM ; le comportement de l'application est
    inchange.
    """
    try:
        import builtins
        real_open = builtins.open
        with real_open("/strings.bin", "rb") as fh:
            data = fh.read()
    except Exception:
        return

    class _RamFile:
        def __init__(self, payload):
            self._payload = payload
            self._pos = 0

        def seek(self, offset, whence=0):
            if whence == 1:
                offset += self._pos
            elif whence == 2:
                offset += len(self._payload)
            if offset < 0:
                offset = 0
            elif offset > len(self._payload):
                offset = len(self._payload)
            self._pos = offset
            return offset

        def read(self, size=-1):
            if size is None or size < 0:
                end = len(self._payload)
            else:
                end = self._pos + size
                if end > len(self._payload):
                    end = len(self._payload)
            chunk = self._payload[self._pos:end]
            self._pos = end
            return chunk

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def _qemu_open(path, mode="r", *args, **kwargs):
        if path == "/strings.bin" and mode == "rb":
            return _RamFile(data)
        return real_open(path, mode, *args, **kwargs)

    builtins.open = _qemu_open
    print("QEMU SHIM strings.bin RAM OK")


_install_strings_cache()


class _OpenEthStation:
    """Adaptateur station Ethernet QEMU avec l'API attendue par app.py."""

    def __init__(self):
        self._lan = None
        self._active = False

    def active(self, state=None):
        if state is None:
            return self._active
        state = bool(state)
        if state:
            if self._lan is None:
                # PHY_OPENETH est le MAC OpenCores emule par QEMU.
                self._lan = network.LAN(
                    phy_type=network.PHY_OPENETH, phy_addr=1)
            if not self._active:
                self._lan.active(True)
                self._active = True
        else:
            if self._lan is not None and self._active:
                self._lan.active(False)
            self._active = False
        return self._active

    def config(self, *args, **kwargs):
        # Les options WiFi (pm=...) n'ont pas de sens sur Ethernet.
        return None

    def status(self):
        if self._lan is None:
            return 0
        try:
            return self._lan.status()
        except Exception:
            return 0

    def isconnected(self):
        if not self._active or self._lan is None:
            return False
        try:
            if not self._lan.isconnected():
                return False
            ip = self._lan.ifconfig()[0]
            return ip != "0.0.0.0"
        except Exception:
            return False

    def ifconfig(self, *args):
        if self._lan is None:
            return ("0.0.0.0", "0.0.0.0", "0.0.0.0", "0.0.0.0")
        return self._lan.ifconfig()

    def connect(self, *args, **kwargs):
        self.active(True)
        deadline = time.ticks_add(time.ticks_ms(), 15000)
        while not self.isconnected():
            if time.ticks_diff(deadline, time.ticks_ms()) <= 0:
                break
            gc.collect()
            time.sleep_ms(100)
        return self.isconnected()

    def disconnect(self, *args, **kwargs):
        # Le lien slirp de QEMU reste actif ; on ne coupe pas l'interface pour
        # que la boucle de reconnexion de app.py retrouve immediatement le lien.
        return None


def load_wifi_config():
    # La configuration WiFi persistee n'est pas appliquee en simulation QEMU :
    # le lien Ethernet openeth reste toujours en mode station.
    return WIFI_MODE, WIFI_SSID, WIFI_PASSWORD


def connect(timeout_ms=5000):
    global _sta, active_mode
    sta = _OpenEthStation()
    sta.active(True)
    if not sta.isconnected():
        t0 = time.ticks_ms()
        while not sta.isconnected():
            if time.ticks_diff(time.ticks_ms(), t0) > 15000:
                break
            gc.collect()
            time.sleep_ms(100)
    active_mode = "sta"
    _sta = sta
    if sta.isconnected():
        print("QEMU ETH OPENETH OK")
        print("WIFI OK", sta.ifconfig()[0])
        return sta
    print("WIFI FAIL (QEMU openeth sans bail DHCP)")
    return sta


def get_sta():
    return _sta
