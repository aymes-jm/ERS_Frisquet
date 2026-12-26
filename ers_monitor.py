#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Monitorage continu des commandes radio Frisquet Eco Radio System (ERS)
=======================================================================

Écoute en continu la fréquence 433,42 MHz avec un HackRF One (via SoapySDR),
démodule le signal OOK, décode les trames Manchester différentiel + bit-stuffing
et journalise chaque trame de commande :

    date/heure précise | ID chaudière | n° de trame | mode | consigne | batterie | checksum

Prérequis :
    - SoapySDR + module HackRF (paquet python SoapySDR)
    - numpy, scipy
    - HackRF One branché en USB

Exemples :
    python3 ers_monitor.py
    python3 ers_monitor.py --freq 433.42e6 --log ers_commands.log
    python3 ers_monitor.py --lna 40 --vga 50 --amp 14 --status-interval 10
    python3 ers_monitor.py --self-test

Remarques :
    - La fréquence réelle du ERS est 433,42 MHz (433,425 MHz), PAS 433,92 MHz.
    - L'horodatage est rattaché à l'échantillon où la trame se termine
      (précision de l'ordre de la milliseconde, limitée par la latence USB).
    - Les 3 trames d'un burst sont journalisées séparément (numéro 0, 1, 2).
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import sys
import time
from pathlib import Path

import numpy as np
from scipy.signal import firwin, lfilter

# ---------------------------------------------------------------------------
# Paramètres du protocole ERS
# ---------------------------------------------------------------------------

DEFAULT_FREQ_HZ = 433_420_000.0
DEFAULT_SAMPLE_RATE = 2_000_000.0
DEFAULT_LO_OFFSET_HZ = 200_000.0  # décalage LO pour éliminer l'offset DC du HackRF

HALF_BIT_S = 825e-6  # demi-bit Manchester différentiel
# Fenêtres de tolérance pour les impulsions (en secondes)
# Fenêtres élargies pour accepter les émetteurs OOK dont le délai de démarrage
# raccourcit les impulsions hautes et allonge les impulsions basses.
SHORT_MIN_S, SHORT_MAX_S = 500e-6, 1_280e-6   # ~1 demi-bit
LONG_MIN_S, LONG_MAX_S = 1_295e-6, 2_200e-6   # ~2 demi-bits
GAP_RESET_S = 2_800e-6                         # au-delà : fin de trame / silence

MODE_NAMES = {
    0: "éco/réduit",
    3: "confort",
    4: "hors gel",
}

# ---------------------------------------------------------------------------
# Régulation automatique de gain (AGC)
# ---------------------------------------------------------------------------
# 1) Calibration initiale sur le bruit de fond (sigma I/Q en LSB ADC 8 bits)
NOISE_TARGET_SIGMA_LSB = 3.0
NOISE_MIN_SIGMA_LSB = 2.2
NOISE_MAX_SIGMA_LSB = 4.0
NOISE_CALIB_CHUNKS = 6          # ~0,4 s de bruit par mesure
NOISE_CALIB_MAX_ITER = 6

# 2) Ajustement sur réception d'une trame valide (niveau de crête OOK en LSB)
SIGNAL_TARGET_COUNTS = 40.0
SIGNAL_MIN_COUNTS = 22.0
SIGNAL_MAX_COUNTS = 68.0
CLIP_FRAC_THRESHOLD = 0.0005    # 0,05 % d'échantillons I/Q saturés
AGC_SIGNAL_COOLDOWN_S = 1.0
AGC_PENDING_TIMEOUT_NS = 1_000_000_000

# ---------------------------------------------------------------------------
# Décodage des trames
# ---------------------------------------------------------------------------


def decode_frame_fields(frame: bytes) -> dict:
    """Extrait les champs d'une trame ERS de 16 octets (préambule inclus)."""
    if len(frame) != 16:
        raise ValueError("Une trame ERS doit faire 16 octets")

    boiler_id = f"{frame[3]:02X}{frame[4]:02X}"
    frame_num = frame[8]
    mode_raw = frame[9] & 0x7F
    mode_name = MODE_NAMES.get(mode_raw, f"inconnu({mode_raw})")
    setpoint = frame[10]
    if frame[11] == 0:
        battery = "OK"
    elif frame[11] == 1:
        battery = "LOW"
    else:
        battery = f"INCONNU(0x{frame[11]:02X})"

    cs_recv = (frame[12] << 8) | frame[13]
    cs_calc = (-sum(frame[3:12])) & 0xFFFF
    checksum_ok = cs_recv == cs_calc

    return {
        "boiler_id": boiler_id,
        "frame_num": frame_num,
        "mode_raw": mode_raw,
        "mode_name": mode_name,
        "setpoint": setpoint,
        "battery": battery,
        "checksum_ok": checksum_ok,
        "checksum_recv": cs_recv,
        "checksum_calc": cs_calc,
    }


def format_frame_line(timestamp_ns: int, frame: bytes) -> str:
    """Formate une ligne de log lisible pour une trame décodée."""
    f = decode_frame_fields(frame)
    local_dt = dt.datetime.fromtimestamp(timestamp_ns / 1e9).astimezone()
    ts = local_dt.isoformat(timespec="microseconds")
    cs = "OK" if f["checksum_ok"] else "KO"
    raw = " ".join(f"{b:02X}" for b in frame)
    return (
        f"{ts} | ID={f['boiler_id']} | trame={f['frame_num']} | "
        f"mode={f['mode_name']} ({f['mode_raw']}) | consigne={f['setpoint']}% | "
        f"batterie={f['battery']} | checksum={cs} | brute={raw}"
    )


class ERSFrameParser:
    """Décode le flux de pulses OOK en trames ERS (Manchester diff. + stuffing)."""

    # Suite de bits (LSB first) correspondant aux 3 premiers octets 00 00 7E
    # 8 zéros + 8 zéros + 0x7E (01111110) = 24 bits dont la valeur binaire vaut 0x7E
    SYNC_VALUE = 0x7E
    SYNC_BITS = 24
    STUFFED_LOGICAL_BITS = 11 * 8  # octets 4..14 = 11 octets bit-stuffés
    FRAME_LOGICAL_BITS = 13 * 8    # octets 4..16 = 13 octets

    def __init__(self, on_frame, fs_env: float = 250_000.0):
        self.on_frame = on_frame
        self.fs_env = float(fs_env)
        self._reset_all()

    def _reset_all(self):
        self._half_pair = []
        self._synced = False
        self._sync_acc = 0
        self._sync_count = 0
        self._logical_count = 0
        self._bit_pos = 0
        self._cur_byte = 0
        self._bytes = []
        self._ones = 0

    def reset_burst(self):
        """Réinitialise l'état de décodage (silence, gap ou impulsion invalide)."""
        self._reset_all()

    def pending_half_bits(self) -> int:
        """Nombre de demi-bits manquants en fin de burst (0, 1 ou 2)."""
        if len(self._half_pair) == 1:
            # Dernier bit 1 : le second demi-bit est resté au niveau courant
            return 1
        if (
            len(self._half_pair) == 0
            and self._synced
            and len(self._bytes) == 12
            and self._bit_pos == 7
            and self._logical_count == self.FRAME_LOGICAL_BITS - 1
        ):
            # Dernier bit 0 : impulsion longue (2 demi-bits) restée au niveau
            # courant, sans front de fin (cas de la trame n°2 réelle).
            return 2
        return 0

    def finish_burst(self, level: int, event_index: int):
        """Finalise un burst : complète un éventuel demi-bit en attente puis réinitialise.

        En fin d'émission, la dernière impulsion peut se prolonger dans le
        silence (niveau bas, porteuse coupée) sans front de clôture :
        - dernier bit 1 : un demi-bit est en attente (compléter par 1 demi-bit) ;
        - dernier bit 0 : une impulsion longue entière est en attente
          (compléter par 2 demi-bits au niveau courant).
        """
        n_pending = self.pending_half_bits()
        for _ in range(n_pending):
            self._feed_half_bit(level, event_index)
        self.reset_burst()

    def _emit_frame(self, event_index: int):
        frame = bytes([0x00, 0x00, 0x7E] + self._bytes)
        self.on_frame(frame, event_index)
        self._reset_all()

    def _feed_bit(self, bit: int, event_index: int):
        if not self._synced:
            self._sync_acc = ((self._sync_acc << 1) | bit) & ((1 << self.SYNC_BITS) - 1)
            self._sync_count += 1
            # La valeur 0x7E (derniers 24 bits = 0x00007E) impose déjà
            # 16 zéros avant 01111110 ; on n'exige pas 24 bits comptés pour
            # tolérer un ou plusieurs zéros de préambule perdus (début de
            # burst tronqué ou premier demi-bit fusionné avec le silence).
            if self._sync_count >= 8 and self._sync_acc == self.SYNC_VALUE:
                self._synced = True
                self._logical_count = 0
                self._bit_pos = 0
                self._cur_byte = 0
                self._bytes = []
                self._ones = 0
            return

        # Suppression du bit de stuffing (uniquement octets 4..14)
        if self._logical_count < self.STUFFED_LOGICAL_BITS:
            if self._ones == 5 and bit == 0:
                self._ones = 0
                return  # bit de stuffing ignoré
            self._ones = self._ones + 1 if bit == 1 else 0

        # Accumulation LSB-first dans l'octet courant
        self._cur_byte |= (bit & 1) << self._bit_pos
        self._bit_pos += 1
        self._logical_count += 1

        if self._bit_pos == 8:
            self._bytes.append(self._cur_byte)
            self._cur_byte = 0
            self._bit_pos = 0
            if len(self._bytes) == 13:  # octets 4 à 16
                self._emit_frame(event_index)

    def _feed_half_bit(self, level: int, event_index: int):
        self._half_pair.append(level)
        if len(self._half_pair) == 2:
            a, b = self._half_pair
            self._half_pair.clear()
            # Manchester différentiel : transition = 1, pas de transition = 0
            self._feed_bit(1 if a != b else 0, event_index)

    def feed_pulse(self, level: int, duration_s: float, event_index: int):
        """Reçoit une impulsion (niveaustable bas/haut et sa durée)."""
        if duration_s >= GAP_RESET_S:
            # Si un demi-bit était en attente, la transition qui a introduit
            # ce long silence a bien commencé le demi-bit suivant : on le
            # complète avec le niveau courant avant de réinitialiser.
            gap_start_idx = event_index - int(round(duration_s * self.fs_env))
            n_pending = max(1, self.pending_half_bits())
            half_bit_end_idx = gap_start_idx + n_pending * int(round(HALF_BIT_S * self.fs_env))
            self.finish_burst(level, half_bit_end_idx)
            return

        if SHORT_MIN_S <= duration_s <= SHORT_MAX_S:
            self._feed_half_bit(level, event_index)
        elif LONG_MIN_S <= duration_s <= LONG_MAX_S:
            self._feed_half_bit(level, event_index)
            self._feed_half_bit(level, event_index)
        else:
            # Durée incohérente : on abandonne la trame en cours
            self.reset_burst()


# ---------------------------------------------------------------------------
# Démodulation OOK + détection des pulses
# ---------------------------------------------------------------------------


class ERSDemodulator:
    """Transforme un flux IQ HackRF en trames ERS."""

    # Décimation : on travaille à ~250 kéch/s après filtrage
    TARGET_ENV_RATE = 250_000.0

    ACTIVE_FACTOR = 1.8       # seuil de détection de burst vs plancher de bruit
    CONTRAST_FACTOR = 7.5     # rapport p99/p10 caractéristique d'un signal OOK présent
    SMOOTH_LEN = 8            # lissage léger de l'enveloppe (32 µs à 250 kéch/s)

    def __init__(self, sample_rate: float, lo_offset_hz: float,
                 on_frame, fir_cutoff_hz: float = 20_000.0,
                 debug: bool = False):
        self.sample_rate = float(sample_rate)
        self.lo_offset_hz = float(lo_offset_hz)
        self.on_frame = on_frame
        self.debug = debug

        self.decim = max(1, int(round(self.sample_rate / self.TARGET_ENV_RATE)))
        self.fs_env = self.sample_rate / self.decim

        # Filtre passe-bas FIR (linéaire en phase) pour isoler l'enveloppe
        self.fir_taps = 95
        self.fir_b = firwin(
            self.fir_taps, fir_cutoff_hz, fs=self.sample_rate, window="hamming"
        ).astype(np.float32)
        self.fir_zi = np.zeros(self.fir_taps - 1, dtype=np.complex64)

        # Lissage de l'enveloppe (moyenne glissante)
        self.smooth_b = np.ones(self.SMOOTH_LEN, dtype=np.float32) / self.SMOOTH_LEN
        self.smooth_zi = np.zeros(self.SMOOTH_LEN - 1, dtype=np.float32)

        # Mélange numérique pour ramener la porteuse à 0 Hz
        self._mix_step = 2.0 * np.pi * self.lo_offset_hz / self.sample_rate
        self._mix_phase = 0.0

        # État de détection des pulses
        self.env_index = 0
        self.state = 0
        self.last_change_env_index = None
        self.th_high = None
        self.th_low = None
        self.noise_peak = None
        self.prev_active = False
        self.noise_floor_ref = None

        # Statut
        self.chunks_total = 0
        self.chunks_active = 0
        self.last_p99 = 0.0
        self.last_chunk_had_signal = False

        # Mesures du burst courant (pour l'AGC sur trame valide)
        self.burst_signal_p99 = None
        self.burst_clip_frac = 0.0

        self.decoder = ERSFrameParser(
            on_frame=lambda frame, idx: self._frame_decoded(frame, idx),
            fs_env=self.fs_env,
        )

        # Ancrage temporel du chunk courant (pour horodatage des trames)
        self._cur_chunk_env_end = 0
        self._cur_chunk_wall_end_ns = 0

    # ------------------------------------------------------------------
    def _frame_decoded(self, frame: bytes, event_env_index: int):
        # Timestamp rattaché à l'échantillon de fin de trame
        delta_env = max(0, self._cur_chunk_env_end - event_env_index)
        ts_ns = self._cur_chunk_wall_end_ns - int(delta_env / self.fs_env * 1e9)
        self.on_frame(frame, ts_ns)

    # ------------------------------------------------------------------
    def _process_active_chunk(self, mag: np.ndarray, chunk_env_start: int,
                              th_high: float, th_low: float):
        state = self.state
        last = self.last_change_env_index
        decoder = self.decoder
        fs_env = self.fs_env
        env_idx = chunk_env_start

        # Boucle sur les échantillons d'enveloppe (16 kéch. par chunk de 65 ms)
        for j in range(len(mag)):
            v = mag[j]
            if state == 0:
                if v > th_high:
                    idx = env_idx + j
                    if last is not None:
                        decoder.feed_pulse(0, (idx - last) / fs_env, idx)
                    state = 1
                    last = idx
            else:
                if v < th_low:
                    idx = env_idx + j
                    decoder.feed_pulse(1, (idx - last) / fs_env, idx)
                    state = 0
                    last = idx

        self.state = state
        self.last_change_env_index = last

    # ------------------------------------------------------------------
    def reset_after_gain_change(self):
        """Réinitialise la démodulation après un changement de gain HackRF."""
        self.state = 0
        self.last_change_env_index = None
        self.th_high = None
        self.th_low = None
        self.noise_peak = None
        self.noise_floor_ref = None
        self.prev_active = False
        self.decoder.reset_burst()
        self.fir_zi = np.zeros(self.fir_taps - 1, dtype=np.complex64)
        self.smooth_zi = np.zeros(self.SMOOTH_LEN - 1, dtype=np.float32)
        self.burst_signal_p99 = None
        self.burst_clip_frac = 0.0
        self.last_chunk_had_signal = False

    # ------------------------------------------------------------------
    def process_chunk(self, iq: np.ndarray, chunk_wall_end_ns: int,
                      clip_frac: float = 0.0) -> bool:
        """Traite un chunk IQ complexe (float32/64, normalisé) ; retourne actif ou non."""
        n = len(iq)
        if n == 0:
            return False

        self.chunks_total += 1
        chunk_start_env = self.env_index
        chunk_wall_start_ns = chunk_wall_end_ns - int(n / self.sample_rate * 1e9)

        # Mélange numérique (phase continue entre chunks)
        phases = self._mix_phase + self._mix_step * np.arange(n, dtype=np.float64)
        mix = np.exp(1j * phases).astype(np.complex64)
        self._mix_phase = float((self._mix_phase + self._mix_step * n) % (2.0 * np.pi))

        z = (iq * mix).astype(np.complex64, copy=False)

        # Filtre passe-bas avec état continu
        y, self.fir_zi = lfilter(self.fir_b, [1.0], z, zi=self.fir_zi)

        # Décimation
        env_complex = y[:: self.decim]
        m = len(env_complex)
        if m == 0:
            return False

        mag = np.abs(env_complex).astype(np.float32)
        # Lissage avec état continu
        mag_s, self.smooth_zi = lfilter(self.smooth_b, [1.0], mag, zi=self.smooth_zi)

        self.env_index += m
        self._cur_chunk_env_end = self.env_index
        self._cur_chunk_wall_end_ns = chunk_wall_end_ns

        # Statistiques du chunk pour le seuil adaptatif
        p10, p99 = np.percentile(mag_s, [10.0, 99.0])
        p10 = float(p10)
        p99 = float(p99)
        self.last_p99 = p99

        contrast = p99 / max(p10, 1e-12)
        if self.noise_peak is None:
            active = contrast > self.CONTRAST_FACTOR
            if not active:
                self.noise_peak = max(p99, 1e-9)
        else:
            active = (p99 > self.noise_peak * self.ACTIVE_FACTOR) or (
                contrast > self.CONTRAST_FACTOR and p99 > self.noise_peak * 1.25
            )

        if active:
            self.chunks_active += 1
            if p99 > p10:
                self.th_low = p10 + 0.40 * (p99 - p10)
                self.th_high = p10 + 0.60 * (p99 - p10)
            else:
                self.th_high = p10 * 1.2
                self.th_low = p10 * 0.8

            # Mesures du burst courant (p99 = niveau haut OOK)
            if not self.prev_active or self.burst_signal_p99 is None:
                self.burst_signal_p99 = p99
                self.burst_clip_frac = float(clip_frac)
            else:
                self.burst_signal_p99 = max(self.burst_signal_p99, p99)
                self.burst_clip_frac = max(self.burst_clip_frac, float(clip_frac))
            self.last_chunk_had_signal = True

            self._process_active_chunk(mag_s, chunk_start_env, self.th_high, self.th_low)
            self.prev_active = True
            if self.debug:
                print(
                    f"[dbg] chunk ACTIF t={chunk_wall_end_ns/1e9:.3f} p10={p10:.4f} "
                    f"p99={p99:.4f} bruit={(self.noise_peak or 0.0):.4f}",
                    file=sys.stderr,
                )
            return True

        if self.prev_active and self.th_high is not None:
            # Chunk de "queue" après la fin du signal : on traite encore avec
            # les seuils précédents pour terminer une impulsion à cheval.
            self.last_chunk_had_signal = True
            self.burst_clip_frac = max(self.burst_clip_frac, float(clip_frac))
            self._process_active_chunk(mag_s, chunk_start_env, self.th_high, self.th_low)
            # Fin du signal : finaliser un éventuel demi-bit en attente
            # (dernière trame se terminant sur un niveau bas prolongé par le silence)
            pending_idx = self.last_change_env_index
            if pending_idx is None:
                pending_idx = chunk_start_env
            n_pending = max(1, self.decoder.pending_half_bits())
            half_bit_end_idx = pending_idx + n_pending * int(round(HALF_BIT_S * self.fs_env))
            self.decoder.finish_burst(self.state, half_bit_end_idx)
            self.prev_active = False
            # Fin du signal : on réinitialise pour le prochain burst
            self.state = 0
            self.last_change_env_index = None
            self._update_noise_floor(p99, chunk_wall_start_ns)
            return False

        # Chunk inactif (bruit seul)
        self.last_chunk_had_signal = False
        self.state = 0
        self.last_change_env_index = None
        self.decoder.reset_burst()
        self.burst_signal_p99 = None
        self.burst_clip_frac = 0.0
        self._update_noise_floor(p99, chunk_wall_start_ns)
        if self.debug:
            print(
                f"[dbg] chunk inactif t={chunk_wall_end_ns/1e9:.3f} p10={p10:.4f} "
                f"p99={p99:.4f} bruit={(self.noise_peak or 0.0):.4f}",
                file=sys.stderr,
            )
        return False

    def _update_noise_floor(self, p99: float, chunk_wall_start_ns: int):
        if self.noise_peak is None:
            self.noise_peak = max(p99, 1e-9)
        elif p99 < self.noise_peak:
            self.noise_peak = 0.70 * self.noise_peak + 0.30 * p99
        else:
            # légère dérive à la hausse, bornée
            self.noise_peak = 0.98 * self.noise_peak + 0.02 * min(p99, 2.0 * self.noise_peak)
        self.noise_floor_ref = self.noise_peak


# ---------------------------------------------------------------------------
# Source HackRF via SoapySDR
# ---------------------------------------------------------------------------


def open_hackrf(args):
    import SoapySDR
    from SoapySDR import SOAPY_SDR_RX, SOAPY_SDR_CS8

    try:
        SoapySDR.setLogLevel(SoapySDR.SOAPY_SDR_FATAL)
    except Exception:
        pass

    try:
        # Ouvre directement le pilote HackRF (évite de sonder les autres modules SoapySDR)
        sdr = SoapySDR.Device("driver=hackrf")
    except Exception:
        devs = SoapySDR.Device.enumerate()
        hackrf_devs = []
        for d in devs:
            info = {k: v for k, v in d.items()} if hasattr(d, "items") else {}
            driver = info.get("driver", "")
            label = info.get("label", "")
            if driver.lower() == "hackrf" or "hackrf" in label.lower():
                hackrf_devs.append(d)
        if not hackrf_devs:
            raise RuntimeError(
                "Aucun HackRF détecté par SoapySDR. Vérifiez la connexion USB et le module SoapySDR HackRF."
            )
        sdr = SoapySDR.Device(hackrf_devs[0])

    rx = 0
    hw_freq = args.freq + args.lo_offset
    sdr.setSampleRate(SOAPY_SDR_RX, rx, args.sample_rate)
    sdr.setFrequency(SOAPY_SDR_RX, rx, hw_freq)
    try:
        sdr.setBandwidth(SOAPY_SDR_RX, rx, args.sample_rate)
    except Exception:
        pass

    gains = {"LNA": args.lna, "VGA": args.vga, "AMP": args.amp}
    available = set(sdr.listGains(SOAPY_SDR_RX, rx))
    for name, val in gains.items():
        if name in available:
            try:
                sdr.setGain(SOAPY_SDR_RX, rx, name, val)
            except Exception as e:
                print(f"[avertissement] réglage gain {name}={val} impossible : {e}", file=sys.stderr)
        else:
            print(f"[avertissement] gain {name} indisponible sur ce HackRF", file=sys.stderr)

    stream = sdr.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CS8, [rx])
    sdr.activateStream(stream)
    return sdr, stream


class GainController:
    """Régule les étages de gain HackRF (VGA fin 2 dB, puis LNA 8 dB)."""

    def __init__(self, sdr, rx: int, lna: int, vga: int, amp: int):
        from SoapySDR import SOAPY_SDR_RX

        self.sdr = sdr
        self.rx = rx
        self.available = set(sdr.listGains(SOAPY_SDR_RX, rx))
        self.lna = int(lna)
        self.vga = int(vga)
        self.amp = int(amp)
        # Relever les valeurs réellement appliquées par le matériel
        for name in ("LNA", "VGA", "AMP"):
            if name in self.available:
                try:
                    value = int(round(sdr.getGain(SOAPY_SDR_RX, rx, name)))
                    setattr(self, name.lower(), value)
                except Exception:
                    pass

    def snapshot(self):
        return (self.lna, self.vga, self.amp)

    def total_db(self) -> float:
        return float(self.lna + self.vga + self.amp)

    def format_gains(self) -> str:
        return f"LNA={self.lna} VGA={self.vga} AMP={self.amp}"

    def describe_change(self, before) -> str:
        parts = []
        if before[0] != self.lna:
            parts.append(f"LNA {before[0]}->{self.lna}")
        if before[1] != self.vga:
            parts.append(f"VGA {before[1]}->{self.vga}")
        if before[2] != self.amp:
            parts.append(f"AMP {before[2]}->{self.amp}")
        return ", ".join(parts) if parts else "inchangé"

    def _set_stage(self, name: str, value: int) -> bool:
        from SoapySDR import SOAPY_SDR_RX

        if name not in self.available:
            return False
        attr = name.lower()
        value = int(value)
        if getattr(self, attr) == value:
            return True
        try:
            self.sdr.setGain(SOAPY_SDR_RX, self.rx, name, value)
            setattr(self, attr, value)
            return True
        except Exception as e:
            print(f"[AGC] Échec réglage {name}={value} : {e}", file=sys.stderr, flush=True)
            return False

    def adjust_db(self, delta_db: float):
        """Ajuste le gain total d'environ delta_db ; retourne (delta réel, modifié, avant)."""
        before = self.snapshot()
        old_total = self.total_db()
        if delta_db > 0:
            nsteps = max(1, int(round(delta_db / 2.0)))
            while nsteps > 0:
                if self.vga <= 60 and "VGA" in self.available:
                    if not self._set_stage("VGA", self.vga + 2):
                        break
                    nsteps -= 1
                elif self.lna <= 32 and "LNA" in self.available:
                    if not self._set_stage("LNA", self.lna + 8):
                        break
                    nsteps -= 4
                else:
                    break
        elif delta_db < 0:
            nsteps = max(1, int(round(abs(delta_db) / 2.0)))
            while nsteps > 0:
                if self.vga >= 2 and "VGA" in self.available:
                    if not self._set_stage("VGA", self.vga - 2):
                        break
                    nsteps -= 1
                elif self.lna >= 8 and "LNA" in self.available:
                    if not self._set_stage("LNA", self.lna - 8):
                        break
                    nsteps -= 4
                else:
                    break
        actual = self.total_db() - old_total
        return actual, self.snapshot() != before, before


def compute_signal_gain_action(level_norm, clip_frac: float):
    """Calcule la correction de gain à partir d'une trame valide."""
    if level_norm is None:
        return 0.0, "niveau inconnu"
    level_counts = float(level_norm) * 128.0
    if clip_frac > CLIP_FRAC_THRESHOLD:
        delta = -12.0 if clip_frac > 0.01 else -6.0
        return delta, f"saturation ADC ({clip_frac * 100.0:.3f}%) sur signal valide"
    if level_counts > SIGNAL_MAX_COUNTS:
        delta = 20.0 * math.log10(SIGNAL_TARGET_COUNTS / level_counts)
        delta = max(-12.0, min(-2.0, delta))
        return delta, f"signal trop fort ({level_counts:.1f} LSB)"
    if level_counts < SIGNAL_MIN_COUNTS:
        delta = 20.0 * math.log10(SIGNAL_TARGET_COUNTS / max(level_counts, 0.5))
        delta = max(2.0, min(12.0, delta))
        return delta, f"signal trop faible ({level_counts:.1f} LSB)"
    return 0.0, f"niveau dans la plage cible ({level_counts:.1f} LSB)"


def run_live(args, log_file, on_frame_cb):
    import SoapySDR

    sdr, stream = open_hackrf(args)
    rx = 0
    gain_ctrl = GainController(sdr, rx, args.lna, args.vga, args.amp)
    demod = args._demod
    chunk_samples = int(args.chunk_samples)
    buf = np.empty(chunk_samples * 2, dtype=np.int8)

    print(
        f"[ers_monitor] Écoute continue sur {args.freq/1e6:.3f} MHz "
        f"(LO {args.freq/1e6:.3f}+{args.lo_offset/1e3:.0f} kHz, "
        f"Fs={args.sample_rate/1e6:.1f} Msps, gains {gain_ctrl.format_gains()})",
        file=sys.stderr,
        flush=True,
    )
    print(f"[ers_monitor] Journalisation dans : {log_file.name}", file=sys.stderr, flush=True)
    print("[ers_monitor] Ctrl+C pour arrêter.", file=sys.stderr, flush=True)

    consecutive_errors = 0

    def read_chunk():
        """Lit et démodule un chunk ; retourne le chunk IQ et ses métriques."""
        nonlocal consecutive_errors
        while True:
            sr = sdr.readStream(stream, [buf], chunk_samples, timeoutUs=500_000)
            now_ns = time.time_ns()
            if sr.ret > 0:
                consecutive_errors = 0
                n = sr.ret
                raw = buf[: n * 2].astype(np.float32)
                clipped = int(np.count_nonzero((raw == 127.0) | (raw == -128.0)))
                clip_frac = clipped / float(2 * n)
                iq = (raw[0::2] + 1j * raw[1::2]).astype(np.complex64) / 128.0
                return iq, clip_frac, now_ns, sr.flags, n
            if sr.ret == -1:  # timeout
                continue
            consecutive_errors += 1
            print(
                f"[avertissement] readStream ret={sr.ret} flags={sr.flags}",
                file=sys.stderr,
                flush=True,
            )
            if consecutive_errors >= 10:
                raise RuntimeError(
                    f"Erreur de lecture SoapySDR répétée (ret={sr.ret}, flags={sr.flags})"
                )
            time.sleep(0.05)

    last_status = time.monotonic()
    frames_start = args._frames_count
    dropped = 0
    saturation_chunks = 0
    last_gain_adjust_mono = 0.0

    try:
        # ------------------------------------------------------------------
        # 1) Régulation initiale des gains sur le bruit de fond
        # ------------------------------------------------------------------
        args._calibrating = True
        print("[AGC] Calibration initiale du gain sur le bruit de fond…", file=sys.stderr, flush=True)
        for _iteration in range(NOISE_CALIB_MAX_ITER):
            samples = []
            clips = []
            attempts = 0
            max_attempts = NOISE_CALIB_CHUNKS * 8
            while len(samples) < NOISE_CALIB_CHUNKS and attempts < max_attempts:
                iq, clip_frac, now_ns, _flags, _n = read_chunk()
                demod.process_chunk(iq, now_ns, clip_frac=clip_frac)
                attempts += 1
                if not demod.last_chunk_had_signal:
                    var_i = float(np.var(iq.real))
                    var_q = float(np.var(iq.imag))
                    sigma_lsb = math.sqrt(0.5 * (var_i + var_q)) * 128.0
                    samples.append(sigma_lsb)
                    clips.append(clip_frac)

            if not samples:
                print(
                    "[AGC] Aucun chunk de bruit exploitable (signal ou interférence continu) — gains inchangés.",
                    file=sys.stderr,
                    flush=True,
                )
                break

            sigma = float(np.median(samples))
            max_clip = float(max(clips))
            if max_clip > CLIP_FRAC_THRESHOLD:
                delta = -12.0 if max_clip > 0.01 else -6.0
                reason = f"saturation ADC sur bruit ({max_clip * 100.0:.2f}%)"
            elif sigma > NOISE_MAX_SIGMA_LSB:
                delta = 20.0 * math.log10(NOISE_TARGET_SIGMA_LSB / sigma)
                reason = "bruit de fond trop élevé"
            elif sigma < NOISE_MIN_SIGMA_LSB:
                delta = 20.0 * math.log10(NOISE_TARGET_SIGMA_LSB / max(sigma, 0.05))
                reason = "bruit de fond trop faible"
            else:
                print(
                    f"[AGC] Bruit de fond OK : sigma={sigma:.2f} LSB "
                    f"(cible {NOISE_TARGET_SIGMA_LSB:.1f}, plage "
                    f"{NOISE_MIN_SIGMA_LSB:.1f}-{NOISE_MAX_SIGMA_LSB:.1f}) | gains {gain_ctrl.format_gains()}",
                    file=sys.stderr,
                    flush=True,
                )
                break

            actual, changed, before = gain_ctrl.adjust_db(delta)
            if not changed:
                print(
                    f"[AGC] Bruit de fond : sigma={sigma:.2f} LSB ({reason}) mais aucun gain ajustable | "
                    f"{gain_ctrl.format_gains()}",
                    file=sys.stderr,
                    flush=True,
                )
                break

            demod.reset_after_gain_change()
            print(
                f"[AGC] Calibration bruit : sigma={sigma:.2f} LSB ({reason}) -> "
                f"{actual:+.0f} dB ({gain_ctrl.describe_change(before)}) | gains {gain_ctrl.format_gains()}",
                file=sys.stderr,
                flush=True,
            )
            # Laisser le matériel se stabiliser : écouler un chunk sans l'utiliser pour la mesure
            iq_s, clip_s, now_s, _flags_s, _n_s = read_chunk()
            demod.process_chunk(iq_s, now_s, clip_frac=clip_s)

        args._calibrating = False
        print(
            f"[AGC] Gains après calibration : {gain_ctrl.format_gains()}",
            file=sys.stderr,
            flush=True,
        )

        # ------------------------------------------------------------------
        # 2) Boucle de monitoring + AGC sur trames valides
        # ------------------------------------------------------------------
        while True:
            iq, clip_frac, now_ns, flags, n = read_chunk()

            if flags & getattr(SoapySDR, "SOAPY_SDR_OVERFLOW", 0):
                dropped += 1
            if clip_frac > CLIP_FRAC_THRESHOLD:
                saturation_chunks += 1

            demod.process_chunk(iq, now_ns, clip_frac=clip_frac)

            # AGC sur signal pertinent : décision prise sur trame valide,
            # appliquée en fin de burst pour ne pas perturber les trames 0..2.
            pending = args._pending_agc
            if pending is not None:
                burst_ended = not demod.last_chunk_had_signal
                timed_out = (time.time_ns() - pending["last_seen_ns"]) > AGC_PENDING_TIMEOUT_NS
                if burst_ended or timed_out:
                    if (time.monotonic() - last_gain_adjust_mono) >= AGC_SIGNAL_COOLDOWN_S:
                        level_norm = pending["level"]
                        clip = pending["clip"]
                        level_counts = level_norm * 128.0 if level_norm is not None else float("nan")
                        delta, reason = compute_signal_gain_action(level_norm, clip)
                        if abs(delta) >= 0.5:
                            actual, changed, before = gain_ctrl.adjust_db(delta)
                            if changed:
                                demod.reset_after_gain_change()
                                last_gain_adjust_mono = time.monotonic()
                                print(
                                    f"[AGC] Trame valide ID={pending['id']} : p99={level_counts:.1f} LSB, "
                                    f"clip={clip * 100.0:.3f}% ({reason}) -> {actual:+.0f} dB "
                                    f"({gain_ctrl.describe_change(before)}) | gains {gain_ctrl.format_gains()}",
                                    file=sys.stderr,
                                    flush=True,
                                )
                            else:
                                print(
                                    f"[AGC] Trame valide ID={pending['id']} : {reason} mais aucun gain ajustable | "
                                    f"{gain_ctrl.format_gains()}",
                                    file=sys.stderr,
                                    flush=True,
                                )
                        elif args.debug:
                            print(
                                f"[AGC] Trame valide ID={pending['id']} : {reason}, gains inchangés | "
                                f"{gain_ctrl.format_gains()}",
                                file=sys.stderr,
                                flush=True,
                            )
                    elif args.debug:
                        print("[AGC] Ajustement différé (cooldown actif).", file=sys.stderr, flush=True)
                    args._pending_agc = None

            # Statut périodique
            if args.status_interval > 0:
                now_mono = time.monotonic()
                if now_mono - last_status >= args.status_interval:
                    elapsed = now_mono - last_status
                    frames = args._frames_count - frames_start
                    sat = " | SATURATION possible" if saturation_chunks else ""
                    over = f" | overflow={dropped}" if dropped else ""
                    print(
                        f"[status] {dt.datetime.now().astimezone().isoformat(timespec='seconds')} | "
                        f"{args.freq/1e6:.3f} MHz | trames={frames} ({frames/elapsed:.2f}/s) | "
                        f"OK={args._ok_count} KO={args._ko_count} | chunks actifs={demod.chunks_active}/{demod.chunks_total} | "
                        f"p99={demod.last_p99:.3f} bruit={demod.noise_peak or 0:.3f} | "
                        f"gains {gain_ctrl.format_gains()}{over}{sat}",
                        file=sys.stderr,
                        flush=True,
                    )
                    last_status = now_mono
                    frames_start = args._frames_count
                    saturation_chunks = 0

    except KeyboardInterrupt:
        print("\n[ers_monitor] Arrêt demandé.", file=sys.stderr, flush=True)
    finally:
        args._calibrating = False
        try:
            sdr.deactivateStream(stream)
        except Exception:
            pass
        try:
            sdr.closeStream(stream)
        except Exception:
            pass
        print(
            f"[ers_monitor] Terminé : {args._frames_count} trame(s) journalisée(s) "
            f"(checksum OK : {args._ok_count}, KO : {args._ko_count}).",
            file=sys.stderr,
            flush=True,
        )


# ---------------------------------------------------------------------------
# Auto-test (génère une séquence ERS synthétique et vérifie le décodage)
# ---------------------------------------------------------------------------


def _serialize_frame_halfbits(frame: bytes, init_state: int = 0) -> list[int]:
    """Sérialise une trame ERS en demi-bits (niveaux 0/1) avec bit-stuffing."""
    half_bits: list[int] = []
    state = int(init_state)
    ones = 0

    def write_bit(bit: int):
        nonlocal state, ones
        state ^= 1
        half_bits.append(state)
        if bit:
            state ^= 1
            half_bits.append(state)
        else:
            half_bits.append(state)

    for byte_idx, byte in enumerate(frame, start=1):
        for bit_idx in range(8):
            bit = (byte >> bit_idx) & 1
            write_bit(bit)
            if 4 <= byte_idx <= 14:
                ones = ones + 1 if bit else 0
                if ones >= 5:
                    write_bit(0)
                    ones = 0
    return half_bits


def build_synthetic_iq(fs: float, lo_offset: float, frames: list[bytes],
                       lead_s: float = 0.05, inter_frame_s: float = 0.033,
                       tail_s: float = 0.05, noise_std: float = 0.012,
                       amplitude: float = 0.25, dc_offset: complex = 0.09 - 0.12j,
                       seed: int = 1, init_state: int = 0) -> np.ndarray:
    """Construit un signal IQ synthétique (porteuse à -lo_offset + bruit + DC)."""
    rng = np.random.default_rng(seed)
    half_s = HALF_BIT_S
    # Construction du train d'enveloppes (une valeur par demi-bit)
    envelope_bits: list[int] = [0] * int(round(lead_s / half_s))
    for i, frame in enumerate(frames):
        envelope_bits.extend(_serialize_frame_halfbits(frame, init_state=init_state))
        if i != len(frames) - 1:
            envelope_bits.extend([0] * int(round(inter_frame_s / half_s)))
    envelope_bits.extend([0] * int(round(tail_s / half_s)))

    upsample = int(round(half_s * fs))
    env = np.repeat(np.asarray(envelope_bits, dtype=np.float32), upsample)
    n = len(env)
    t = np.arange(n, dtype=np.float64) / fs
    carrier = np.exp(-1j * 2.0 * np.pi * lo_offset * t).astype(np.complex64)
    iq = amplitude * env.astype(np.complex64) * carrier
    iq += dc_offset
    iq += (rng.normal(0, noise_std, n) + 1j * rng.normal(0, noise_std, n)).astype(np.complex64)
    return iq.astype(np.complex64)


def run_self_test(args):
    print("[self-test] Génération d'un burst synthétique de 3 trames ERS…", file=sys.stderr)
    frames = []
    for msg in range(3):
        b = bytearray(16)
        b[0] = 0x00; b[1] = 0x00; b[2] = 0x7E
        b[3] = 0x03; b[4] = 0xB9
        b[5] = 0x00; b[6] = 0x20; b[7] = 0x00
        b[8] = msg
        b[9] = (0x80 | 3) if msg < 2 else 3
        b[10] = 100
        b[11] = 0
        cs = (-sum(b[3:12])) & 0xFFFF
        b[12] = (cs >> 8) & 0xFF
        b[13] = cs & 0xFF
        b[14] = 0xFF
        b[15] = 0x80
        frames.append(bytes(b))

    fs = 2_000_000.0
    lo = 200_000.0

    all_ok = True
    # Tester les deux polarités de départ et les deux cas réels de fin de burst :
    # - trame 2 avec épilogue 0x80 (dernier bit 1, demi-bit bas prolongé) ;
    # - trame 2 avec épilogue 0x00 (dernier bit 0, impulsion longue basse
    #   prolongée dans le silence), cas observé sur le satellite réel.
    for epilogue in (0x80, 0x00):
        frames_case = list(frames)
        last = bytearray(frames_case[-1])
        last[15] = epilogue
        frames_case[-1] = bytes(last)
        for init_state in (0, 1):
            iq = build_synthetic_iq(fs, lo, frames_case, init_state=init_state, seed=1 + init_state)
            captured: list[tuple[bytes, int]] = []

            def on_frame(frame: bytes, ts_ns: int):
                captured.append((frame, ts_ns))
                print(format_frame_line(ts_ns, frame))

            demod = ERSDemodulator(fs, lo, on_frame=on_frame, debug=args.debug)
            chunk = 131072
            t0 = time.time_ns()
            for start in range(0, len(iq), chunk):
                part = iq[start:start + chunk]
                end_ns = t0 + int((start + len(part)) / fs * 1e9)
                demod.process_chunk(part, end_ns)

            valid = 0
            frame_nums = []
            for frame, _ in captured:
                f = decode_frame_fields(frame)
                if f["boiler_id"] == "03B9" and f["checksum_ok"]:
                    valid += 1
                    frame_nums.append(f["frame_num"])
            ok = len(captured) == 3 and valid == 3 and sorted(frame_nums) == [0, 1, 2]
            all_ok = all_ok and ok
            print(
                f"[self-test] épilogue trame2=0x{epilogue:02X}, polarité init={init_state} : "
                f"{len(captured)} trame(s), {valid} valide(s), numéros={sorted(frame_nums)} — "
                f"{'SUCCÈS' if ok else 'ÉCHEC'}",
                file=sys.stderr,
            )

    print(
        f"[self-test] Résultat global : {'SUCCÈS' if all_ok else 'ÉCHEC'}",
        file=sys.stderr,
    )
    return 0 if all_ok else 1


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Monitorage continu des commandes radio Frisquet ERS (HackRF One)",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--freq", type=float, default=DEFAULT_FREQ_HZ,
                   help="Fréquence d'écoute en Hz")
    p.add_argument("--sample-rate", type=float, default=DEFAULT_SAMPLE_RATE,
                   help="Fréquence d'échantillonnage HackRF (Hz)")
    p.add_argument("--lo-offset", type=float, default=DEFAULT_LO_OFFSET_HZ,
                   help="Décalage LO en Hz (porteuse décalée pour éviter l'offset DC)")
    p.add_argument("--lna", type=int, default=32, help="Gain LNA HackRF (0..40, pas de 8)")
    p.add_argument("--vga", type=int, default=40, help="Gain VGA HackRF (0..62, pas de 2)")
    p.add_argument("--amp", type=int, default=0, help="Amplificateur HackRF (0 ou 14 dB)")
    p.add_argument("--chunk-samples", type=int, default=131072,
                   help="Nombre d'échantillons IQ par lecture (multiple de 16)")
    p.add_argument("--log", type=Path, default=Path("ers_commands.log"),
                   help="Fichier de journal des commandes")
    p.add_argument("--status-interval", type=float, default=30.0,
                   help="Intervalle d'affichage du statut en secondes (0 = désactivé)")
    p.add_argument("--debug", action="store_true", help="Afficher les statistiques de chunks")
    p.add_argument("--self-test", action="store_true",
                   help="Tester le décodeur avec un signal synthétique (sans HackRF)")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)

    if args.self_test:
        return run_self_test(args)

    if args.chunk_samples % 16 != 0:
        args.chunk_samples = (args.chunk_samples // 16) * 16
        if args.chunk_samples == 0:
            args.chunk_samples = 16

    log_path: Path = args.log
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, "a", encoding="utf-8", buffering=1)

    stats = {"frames": 0, "ok": 0, "ko": 0}

    def on_frame(frame: bytes, ts_ns: int):
        line = format_frame_line(ts_ns, frame)
        print(line, flush=True)
        log_file.write(line + "\n")
        log_file.flush()
        stats["frames"] += 1
        if decode_frame_fields(frame)["checksum_ok"]:
            stats["ok"] += 1
        else:
            stats["ko"] += 1

    # Exposer les compteurs et le démodulateur pour run_live / statut
    args._frames_count = 0
    args._ok_count = 0
    args._ko_count = 0
    args._calibrating = False
    args._pending_agc = None

    def _hook_on_frame(frame, ts_ns):
        on_frame(frame, ts_ns)
        args._frames_count = stats["frames"]
        args._ok_count = stats["ok"]
        args._ko_count = stats["ko"]

        fields = decode_frame_fields(frame)
        # Ajustement de gain uniquement sur trame valide (checksum OK), hors calibration
        if fields["checksum_ok"] and not args._calibrating:
            demod = getattr(args, "_demod", None)
            if demod is not None:
                level = demod.burst_signal_p99
                clip = demod.burst_clip_frac
                pending = args._pending_agc
                if pending is None:
                    args._pending_agc = {
                        "id": fields["boiler_id"],
                        "level": level,
                        "clip": clip,
                        "last_seen_ns": time.time_ns(),
                    }
                else:
                    if level is not None and (pending["level"] is None or level > pending["level"]):
                        pending["level"] = level
                    pending["clip"] = max(pending["clip"], clip)
                    pending["last_seen_ns"] = time.time_ns()
                    pending["id"] = fields["boiler_id"]

    args._demod = ERSDemodulator(
        args.sample_rate, args.lo_offset, on_frame=_hook_on_frame, debug=args.debug
    )

    try:
        run_live(args, log_file, _hook_on_frame)
    finally:
        log_file.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
