# Émetteur Frisquet ERS pour module ESP32 sous MicroPython
# --------------------------------------------------------
# Commande de l'émetteur OOK 433 MHz : GPIO5
#
# Un appel à send_group(mode, setpoint, battery) émet un groupe de 3 trames
# ERS espacées de 250 ms (début à début), comme le satellite / l'Arduino :
#   - trame 0 : numéro 0, octet mode = 0x80 | mode, épilogue 0x80
#   - trame 1 : numéro 1, octet mode = 0x80 | mode, épilogue 0x80
#   - trame 2 : numéro 2, octet mode = mode,        épilogue 0x00
# Manchester différentiel, demi-bit 825 us, bit-stuffing octets 4..14.
#
# Le signal est généré par le périphérique RMT de l'ESP32 (résolution 1 us) :
# impulsions précises sans gigue, contrairement à time.sleep_us() qui ajoute
# ~23 us par demi-bit et ~13 us de gigue sur ESP32 (débit ~1,6 % trop lent,
# ce qui faisait rejeter les trames par la chaudière).
#
# Paramètres : mode 0=éco/réduit, 3=confort, 4=hors gel
#              setpoint 0..100 (%)
#              battery 0=OK, 1=faible

from machine import Pin
import time

TX_PIN = 5
HALF_BIT_US = 825            # demi-bit Manchester (protocole ERS / satellite)
# Repli logiciel uniquement si RMT indisponible : calibré pour que le demi-bit
# réel (overhead MicroPython inclus) reste proche de celui de l'Arduino.
SOFT_HALF_BIT_US = 812
FRAME_INTERVAL_US = 250000   # 250 ms entre débuts de trames

BOILER_ID_HIGH = 0x75
BOILER_ID_LOW = 0x9F

VALID_MODES = (0, 3, 4)


def build_frame(frame_index, mode, setpoint, battery):
    frame = bytearray(16)
    frame[0] = 0x00
    frame[1] = 0x00
    frame[2] = 0x7E
    frame[3] = BOILER_ID_HIGH
    frame[4] = BOILER_ID_LOW
    frame[5] = 0x00
    frame[6] = 0x20
    frame[7] = 0x00
    frame[8] = frame_index
    if frame_index == 2:
        frame[9] = mode
    else:
        frame[9] = 0x80 | mode
    frame[10] = setpoint
    frame[11] = battery

    checksum = (-sum(frame[3:12])) & 0xFFFF
    frame[12] = checksum >> 8
    frame[13] = checksum & 0xFF

    frame[14] = 0xFF
    frame[15] = 0x00 if frame_index == 2 else 0x80
    return frame


# Valeurs de durées mises en cache : une trame ne comporte que quelques
# longueurs d'impulsion différentes (multiples du demi-bit). Réutiliser ces
# objets entiers évite de créer des centaines d'objets Python à chaque
# émission, ce qui pouvait faire grandir le tas MicroPython aux dépens du
# tas IDF utilisé par le WiFi/lwIP.
_PULSE_VALUE_CACHE = {}
_RMT_PULSE_VALUES = tuple(i * HALF_BIT_US for i in range(8))
_MAX_PULSES = 192
_PULSE_BUF = [0] * _MAX_PULSES


def _pulse_value(cells, half_bit_us):
    if half_bit_us == HALF_BIT_US and cells < 8:
        return _RMT_PULSE_VALUES[cells]
    key = (half_bit_us, cells)
    val = _PULSE_VALUE_CACHE.get(key)
    if val is None:
        val = cells * half_bit_us
        _PULSE_VALUE_CACHE[key] = val
    return val


def frame_pulse_durations(frame, half_bit_us=HALF_BIT_US):
    """Retourne la liste des durées (en unités RMT) des niveaux successifs.

    Le signal commence à l'état HIGH et alterne à chaque durée ; il se termine
    à l'état LOW (idle_level=False du RMT). Les demi-bits consécutifs de même
    niveau sont fusionnés en une seule impulsion (durées de 1 ou 2 demi-bits).
    """
    runs = []  # [niveau, nombre de demi-bits]
    state = 0
    bitstuff_count = 0

    def add_cell(level):
        if runs and runs[-1][0] == level:
            runs[-1][1] += 1
        else:
            runs.append([level, 1])

    for byte_index in range(1, 17):
        value = frame[byte_index - 1]
        for n in range(8):
            bit = (value >> n) & 1

            # Transition systématique en début de bit
            state ^= 1
            add_cell(state)

            # Bit 1 : transition supplémentaire au milieu du bit
            if bit:
                state ^= 1
            add_cell(state)

            # Bit-stuffing : 0 inséré après cinq 1 consécutifs (octets 4..14)
            if 4 <= byte_index <= 14:
                if bit:
                    bitstuff_count += 1
                else:
                    bitstuff_count = 0
                if bitstuff_count >= 5:
                    # writeBit(0)
                    state ^= 1
                    add_cell(state)
                    add_cell(state)
                    bitstuff_count = 0

    return [_pulse_value(cells, half_bit_us) for _, cells in runs]


def _fill_frame_pulses(frame, out, half_bit_us=HALF_BIT_US):
    'Remplit out[0:count] des durées de trame et retourne count.'
    count = 0
    state = 0
    bitstuff_count = 0
    cur_level = -1
    cur_cells = 0
    for byte_index in range(1, 17):
        value = frame[byte_index - 1]
        for n in range(8):
            bit = (value >> n) & 1

            state ^= 1
            if state == cur_level:
                cur_cells += 1
            else:
                if cur_cells:
                    out[count] = _pulse_value(cur_cells, half_bit_us)
                    count += 1
                cur_level = state
                cur_cells = 1

            if bit:
                state ^= 1
            if state == cur_level:
                cur_cells += 1
            else:
                out[count] = _pulse_value(cur_cells, half_bit_us)
                count += 1
                cur_level = state
                cur_cells = 1

            if 4 <= byte_index <= 14:
                if bit:
                    bitstuff_count += 1
                else:
                    bitstuff_count = 0
                if bitstuff_count >= 5:
                    state ^= 1
                    if state == cur_level:
                        cur_cells += 1
                    else:
                        out[count] = _pulse_value(cur_cells, half_bit_us)
                        count += 1
                        cur_level = state
                        cur_cells = 1
                    cur_cells += 1
                    bitstuff_count = 0
    if cur_cells:
        out[count] = _pulse_value(cur_cells, half_bit_us)
        count += 1
    return count


def _frame_pulse_list(frame, half_bit_us=HALF_BIT_US):
    out = [0] * _MAX_PULSES
    n = _fill_frame_pulses(frame, out, half_bit_us)
    del out[n:]
    return out


def _prepare_pulse_buf(frame, half_bit_us=HALF_BIT_US):
    'Prépare la liste réutilisée _PULSE_BUF (longueur exacte, sans allouer).'
    while len(_PULSE_BUF) < _MAX_PULSES:
        _PULSE_BUF.append(0)
    n = _fill_frame_pulses(frame, _PULSE_BUF, half_bit_us)
    if len(_PULSE_BUF) > n:
        del _PULSE_BUF[n:]
    return _PULSE_BUF

class ERSTransmitter:
    def __init__(self, pin_no=TX_PIN, use_rmt=True):
        self.pin_no = pin_no
        self.pin = Pin(pin_no, Pin.OUT, value=0)
        self.state = 0
        self.bitstuff_count = 0
        self.half_bit_us = SOFT_HALF_BIT_US
        self._rmt = None
        if use_rmt:
            try:
                import esp32
                self._rmt = esp32.RMT(
                    pin=self.pin,
                    resolution_hz=1000000,  # 1 tick = 1 us
                    idle_level=False,
                    num_symbols=192,        # assez pour une trame complète (~174 impulsions)
                )
                self.half_bit_us = HALF_BIT_US
            except Exception as e:
                print("RMT indisponible, repli logiciel:", e)
                self._rmt = None
                self.pin = Pin(pin_no, Pin.OUT, value=0)

    # --- Émission par RMT (chemin normal ESP32) ---
    def _send_frame_rmt(self, frame, durations=None):
        if durations is None:
            durations = _prepare_pulse_buf(frame, HALF_BIT_US)
        self._rmt.write_pulses(durations, True)
        # Une trame dure ~0,25 s : borner l'attente pour ne jamais bloquer
        # indéfiniment la boucle principale si le périphérique RMT se bloque.
        done = self._rmt.wait_done(timeout=1000)
        if not done:
            print("RMT TIMEOUT")
            try:
                self._rmt.active(False)
            except Exception:
                pass

    # --- Repli logiciel (si RMT indisponible) ---
    def _write_bit(self, bit):
        # Transition systématique en début de bit
        self.state ^= 1
        self.pin.value(self.state)
        time.sleep_us(self.half_bit_us)

        # Bit 1 : transition supplémentaire au milieu du bit
        if bit:
            self.state ^= 1
            self.pin.value(self.state)
        time.sleep_us(self.half_bit_us)

    def _serialize_byte(self, value, byte_index):
        for n in range(8):
            bit = (value >> n) & 1
            self._write_bit(bit)

            # Bit-stuffing : 0 inséré après cinq 1 consécutifs,
            # uniquement sur les octets 4 à 14.
            if 4 <= byte_index <= 14:
                if bit:
                    self.bitstuff_count += 1
                else:
                    self.bitstuff_count = 0
                if self.bitstuff_count >= 5:
                    self._write_bit(0)
                    self.bitstuff_count = 0

    def send_frame(self, frame):
        if self._rmt is not None:
            self._send_frame_rmt(frame)
            return
        # Même polarité que le satellite réel : premier demi-bit HIGH
        self.state = 0
        self.bitstuff_count = 0
        for byte_index in range(1, 17):
            self._serialize_byte(frame[byte_index - 1], byte_index)
        self.pin.value(0)
        self.state = 0
        self.bitstuff_count = 0

    def send_group(self, mode=0, setpoint=20, battery=0):
        if mode not in VALID_MODES:
            raise ValueError("mode invalide")
        if not (0 <= setpoint <= 100):
            raise ValueError("consigne invalide")
        if battery not in (0, 1):
            raise ValueError("batterie invalide")

        frames = [build_frame(idx, mode, setpoint, battery) for idx in range(3)]
        # Liste de durées réutilisée d'une trame à l'autre (capacité conservée
        # après troncature) : aucune allocation de liste pendant l'émission.
        if self._rmt is not None:
            _prepare_pulse_buf(frames[0], HALF_BIT_US)

        for idx in range(3):
            start_us = time.ticks_us()
            if self._rmt is not None:
                self._send_frame_rmt(frames[idx], _PULSE_BUF)
            else:
                self.send_frame(frames[idx])

            if idx < 2:
                deadline = time.ticks_add(start_us, FRAME_INTERVAL_US)
                if self._rmt is not None:
                    _prepare_pulse_buf(frames[idx + 1], HALF_BIT_US)
                while True:
                    remaining = time.ticks_diff(deadline, time.ticks_us())
                    if remaining <= 0:
                        break
                    if remaining > 2000:
                        time.sleep_ms(1)
                    elif remaining > 100:
                        time.sleep_us(50)

        if self._rmt is None:
            self.pin.value(0)

    def close(self):
        if self._rmt is not None:
            try:
                self._rmt.deinit()
            except Exception:
                pass
            self._rmt = None
        self.pin = Pin(self.pin_no, Pin.OUT, value=0)


def pause_wifi():
    """Coupe WiFi/AP pour la durée d'un groupe ERS.

    Retourne (sta_active, ap_active) afin de pouvoir restaurer l'état ensuite.
    """
    state = (False, False)
    try:
        import network
        sta = network.WLAN(network.STA_IF)
        ap = network.WLAN(network.AP_IF)
        state = (sta.active(), ap.active())
        if state[0]:
            sta.active(False)
        if state[1]:
            ap.active(False)
    except Exception:
        pass
    return state


def resume_wifi(state=None, ssid=None, password=None):
    """Réactive WiFi/AP après un groupe ; reconnecte si SSID fourni.

    Permet de ne couper le WiFi que pendant l'émission d'un groupe, pas
    pendant l'intervalle de 30 s entre deux groupes.
    """
    try:
        import network
        sta_was_active, ap_was_active = state if state is not None else (True, False)
        sta = network.WLAN(network.STA_IF)
        ap = network.WLAN(network.AP_IF)
        if sta_was_active:
            sta.active(True)
            if ssid is not None and not sta.isconnected():
                sta.connect(ssid, password or "")
        if ap_was_active:
            ap.active(True)
    except Exception:
        pass


def test(mode=0, setpoint=20, battery=0, pause_wifi_during_tx=False,
         ssid=None, password=None):
    # Par défaut, le WiFi reste actif pendant l'émission (RMT n'est pas
    # perturbé). Mettre pause_wifi_during_tx=True pour couper le WiFi pendant
    # le groupe puis le restaurer immédiatement après.
    tx = ERSTransmitter(TX_PIN)
    state = pause_wifi() if pause_wifi_during_tx else None
    try:
        print("ERS TX: mode=%d setpoint=%d battery=%d" % (mode, setpoint, battery))
        tx.send_group(mode, setpoint, battery)
        print("ERS TX DONE")
    finally:
        tx.close()
        if pause_wifi_during_tx:
            resume_wifi(state, ssid, password)


if __name__ == "__main__":
    test()
