#!/usr/bin/env python3
"""Simulation de la commande prédictive (MPC) du chauffage Frisquet.

Modèle du local (réponses du premier ordre) :
    dx_h/dt = (T_eau   - x_h) / tau_chauffage   (tau_chauffage = 2 h)
    dx_o/dt = (T_ext   - x_o) / tau_extérieur   (tau_extérieur = 18 h)
    T_int   = K_h * x_h + K_o * x_o

La commande est le pourcentage chauffage u ∈ [0, 100] %, relié à la
température d'eau de consigne par la calibration du dossier docs/ :
    T_eau (°C) = (u + 41) / 1.9
    u (%)     = T_eau * 1.9 - 41

Commande prédictive :
    - période d'échantillonnage : 10 min ;
    - retard de réponse du système : d = delay_samples pas ;
    - horizon de prédiction : N_p = n_pred sorties réellement commandables,
      pondérées de t+d à t+d+N_p-1 (la fenêtre totale simulée fait d+N_p pas) ;
    - horizon de commande : N_u = n_ctrl pas (N_u <= N_p), dernière commande
      maintenue au-delà ;
    - poids de prédiction : croissance exponentielle normalisée sur les N_p
      sorties commandables, multipliée par pred_weight_gain ;
    - poids de commande : décroissance exponentielle normalisée sur l'horizon
      de commande, multipliée par cmd_weight_gain, avec pénalisation des
      variations (lissage) et du niveau (économie d'énergie).

Le script lance les deux simulations demandées, affiche quelques indicateurs
et enregistre les graphiques dans control_simulation/results/.
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass, asdict
from pathlib import Path

import numpy as np
from scipy.optimize import lsq_linear, minimize


# ---------------------------------------------------------------------------
# Paramètres du modèle et du contrôleur
# ---------------------------------------------------------------------------


@dataclass
class Params:
    # Modèle thermique
    tau_heating_h: float = 2.0       # alignement sur l'eau de chauffage
    tau_outdoor_h: float = 18.0      # alignement sur la température extérieure
    gain_heating: float = 0.35       # poids de la voie chauffage
    gain_outdoor: float = 0.65       # poids de la voie extérieure
    quantization_c: float = 0.1      # quantification des mesures Tint / Text

    # Échantillonnage, horizons et retard du système
    dt_s: float = 600.0              # 10 minutes
    n_pred: int = 12                 # 2 h de sorties commandables pondérées
    n_ctrl: int = 6                  # 1 h de commandes libres (n_ctrl <= n_pred)
    delay_samples: int = 0           # retard de réponse du système (nb de pas)

    # Calibration commande (%) <-> température d'eau (°C)
    water_offset_c: float = 41.0
    water_gain: float = 1.9
    u_min: float = 0.0
    u_max: float = 100.0

    # Pondérations normalisées (profil exponentiel de somme 1) x gain
    pred_weight_base: float = 1.35   # croissance exponentielle à partir de t+2
    pred_weight_gain: float = 75.0   # gain facteur des poids de prédiction
    cmd_weight_base: float = 0.80    # décroissance sur les pas de commande
    cmd_weight_gain: float = 0.075   # gain facteur des poids de commande
    level_weight: float = 0.005      # poids relatif du niveau u² / aux Δu²

    @property
    def dt_h(self) -> float:
        return self.dt_s / 3600.0

    @property
    def total_pred_steps(self) -> int:
        """Fenêtre totale de prédiction : retard + horizon commandable."""
        return int(self.delay_samples) + int(self.n_pred)

    @property
    def tau_heating_s(self) -> float:
        return self.tau_heating_h * 3600.0

    @property
    def tau_outdoor_s(self) -> float:
        return self.tau_outdoor_h * 3600.0

    @property
    def a_heating(self) -> float:
        return math.exp(-self.dt_s / self.tau_heating_s)

    @property
    def a_outdoor(self) -> float:
        return math.exp(-self.dt_s / self.tau_outdoor_s)

    def pct_to_water(self, u_pct):
        return (np.asarray(u_pct, dtype=float) + self.water_offset_c) / self.water_gain

    def water_to_pct(self, t_water_c):
        return np.asarray(t_water_c, dtype=float) * self.water_gain - self.water_offset_c

    def effective_water_temp(self, u_pct: float, tint_c: float) -> float:
        """Température d'eau réelle pour une commande u et une Tint donnée.

        À 0 %, la chaudière est arrêtée : l'eau se met à la température
        intérieure (elle ne descend pas plus bas, réchauffée par l'air).
        Au-delà, on applique la calibration (%) -> (°C), avec le même plancher
        physique T_eau >= T_int.
        """
        if u_pct <= 1e-9:
            t_water = float(tint_c)
        else:
            t_water = (float(u_pct) + self.water_offset_c) / self.water_gain
        return max(t_water, float(tint_c))

    def quantize_temp(self, value_c):
        q = self.quantization_c
        if q <= 0:
            return np.asarray(value_c, dtype=float)
        return np.round(np.asarray(value_c, dtype=float) / q) * q


# ---------------------------------------------------------------------------
# Modèle du local (discrétisé exactement, entrées maintenues sur chaque pas)
# ---------------------------------------------------------------------------


class Plant:
    def __init__(self, params: Params, tint0: float, text0: float, twater0: float):
        self.p = params
        # Les états internes sont initialisés à Tint0 : les deux voies
        # participent alors exactement à la température intérieure initiale.
        self.xh = float(tint0)
        self.xo = float(tint0)
        self.twater = float(twater0)
        self.tint = float(tint0)
        self.text = float(text0)
        # Ligne de retard de la température d'eau appliquée au circuit
        # (retard de réponse du système en nombre de pas d'échantillonnage).
        self.water_delay_line = [float(twater0)] * int(params.delay_samples)

    def output(self) -> float:
        return self.p.gain_heating * self.xh + self.p.gain_outdoor * self.xo

    def step(self, u_pct: float, text_c: float) -> tuple[float, float, float]:
        """Applique u pendant un pas d'échantillonnage et met à jour l'état."""
        p = self.p
        tint_before = self.output()
        tw_eff = float(p.effective_water_temp(u_pct, tint_before))
        self.twater = tw_eff
        if p.delay_samples > 0:
            tw_used = self.water_delay_line.pop(0)
            self.water_delay_line.append(tw_eff)
        else:
            tw_used = tw_eff
        self.twater_used = tw_used
        self.text = float(text_c)
        ah, ao = p.a_heating, p.a_outdoor
        self.xh = ah * self.xh + (1.0 - ah) * tw_used
        self.xo = ao * self.xo + (1.0 - ao) * self.text
        self.tint = self.output()
        return self.tint, self.twater, self.text


# ---------------------------------------------------------------------------
# Commande prédictive
# ---------------------------------------------------------------------------


class MPCController:
    def __init__(self, params: Params):
        self.p = params
        p = params
        ah, ao = p.a_heating, p.a_outdoor
        n_pred, n_ctrl = p.n_pred, p.n_ctrl
        delay = int(p.delay_samples)
        if n_pred < 1 or n_ctrl < 1:
            raise ValueError("Les horizons de prédiction et de commande doivent être >= 1")
        if n_ctrl > n_pred:
            raise ValueError("L'horizon de commande doit être <= à l'horizon de prédiction")
        if delay < 0:
            raise ValueError("Le retard de réponse doit être >= 0 échantillon")

        # Fenêtre totale : d sorties non commandables (retard) puis N_p
        # sorties réellement commandables et pondérées.
        self.total_pred = delay + n_pred

        # Poids de prédiction : normalisés (somme 1) sur les N_p sorties
        # commandables de t+d à t+d+N_p-1, puis multipliés par le gain.
        raw_pred = p.pred_weight_base ** np.arange(n_pred)
        self.w_pred = p.pred_weight_gain * raw_pred / np.sum(raw_pred)

        # Poids de commande normalisés (somme 1) x gain.
        raw_cmd = p.cmd_weight_base ** np.arange(n_ctrl)
        self.profile_cmd = raw_cmd / np.sum(raw_cmd)
        self.w_cmd = p.cmd_weight_gain * self.profile_cmd

        self.water_history: list[float] = [0.0] * delay

        # Modèle affine utilisé pour initialiser l'optimisation non linéaire
        # (prise en compte de la saturation/du plancher T_eau >= T_int).
        # Les prédictions couvrent la fenêtre totale d + N_p ; seules les
        # sorties à partir du pas d sont commandables et pondérées.
        total = self.total_pred
        self.A_pow_h = ah ** np.arange(1, total + 1)
        self.M_h = np.zeros((total, total))
        for i in range(total):
            for k in range(i + 1):
                self.M_h[i, k] = (ah ** (i - k)) * (1.0 - ah)
        self.S_u = np.zeros((total, n_ctrl))
        for k in range(delay, total):
            self.S_u[k, min(k - delay, n_ctrl - 1)] = 1.0
        self.P = p.gain_heating * (self.M_h @ self.S_u) / p.water_gain
        self.P = self.P[delay:, :]
        self.tw_base = p.water_offset_c / p.water_gain
        self._bounds = [(p.u_min, p.u_max)] * n_ctrl

    def _delay_buffer(self, xh0: float) -> list[float]:
        delay = int(self.p.delay_samples)
        if delay <= 0:
            return []
        buf = list(self.water_history)
        if len(buf) < delay:
            fill = float(buf[0]) if buf else float(xh0)
            buf = [fill] * (delay - len(buf)) + buf
        return buf[-delay:]

    def reset_water_history(self, twater0: float) -> None:
        self.water_history = [float(twater0)] * int(self.p.delay_samples)

    def record_water_command(self, u_pct: float, tint_before_c: float) -> None:
        """Enregistre la température d'eau effective pour le retard futur."""
        d = int(self.p.delay_samples)
        if d <= 0:
            return
        tw = self.p.effective_water_temp(u_pct, tint_before_c)
        self.water_history.append(float(tw))
        if len(self.water_history) > d:
            self.water_history.pop(0)

    def _predict_outdoor(self, xo0: float, text_seq: np.ndarray) -> np.ndarray:
        p = self.p
        ao = p.a_outdoor
        total = self.total_pred
        xo_pred = np.zeros(total)
        m = 1.0 - ao
        for i in range(total):
            xo_pred[i] = (ao ** (i + 1)) * xo0 + m * sum(
                (ao ** (i - k)) * float(text_seq[k]) for k in range(i + 1)
            )
        return xo_pred

    def _affine_initial(self, xh0, xo0, xo_pred, text_seq, tint_ref, u_prev):
        p = self.p
        n_ctrl = p.n_ctrl
        delay = int(p.delay_samples)
        # Pendant le retard, la température d'eau appliquée est connue
        # (historique) ; ensuite on utilise la commande affine tw_base + u/gain.
        tw_used_base = np.full(self.total_pred, self.tw_base)
        if delay > 0:
            tw_used_base[:delay] = self._delay_buffer(xh0)
        xh_base = self.A_pow_h * xh0 + self.M_h @ tw_used_base
        q_all = p.gain_heating * xh_base + p.gain_outdoor * xo_pred
        # Ne conserver que les sorties réellement commandables t+d .. t+d+N_p-1.
        q = q_all[delay:]
        rows = []
        rhs = []
        sw = np.sqrt(self.w_pred)[:, None]
        rows.append(sw * self.P)
        rhs.append(-sw[:, 0] * (q - tint_ref))
        lam_move = self.w_cmd
        A_move = np.zeros((n_ctrl, n_ctrl))
        b_move = np.zeros(n_ctrl)
        for j in range(n_ctrl):
            A_move[j, j] = 1.0
            if j > 0:
                A_move[j, j - 1] = -1.0
            else:
                b_move[j] = u_prev
        rows.append(np.sqrt(lam_move)[:, None] * A_move)
        rhs.append(np.sqrt(lam_move) * b_move)
        lam_level = p.level_weight * self.w_cmd
        rows.append(np.diag(np.sqrt(lam_level)))
        rhs.append(np.zeros(n_ctrl))
        A = np.vstack(rows)
        b = np.concatenate(rhs)
        sol = lsq_linear(A, b, bounds=(p.u_min, p.u_max), method="trf",
                         tol=1e-10, max_iter=500)
        return np.clip(sol.x, p.u_min, p.u_max)

    def _rollout(self, xh0, xo0, text_seq, u_seq):
        p = self.p
        ah, ao = p.a_heating, p.a_outdoor
        n_ctrl = p.n_ctrl
        delay = int(p.delay_samples)
        total = self.total_pred
        buf = self._delay_buffer(xh0)
        pred = np.empty(total)
        xh, xo = float(xh0), float(xo0)
        for i in range(total):
            uk = float(u_seq[min(i, n_ctrl - 1)])
            tint_now = p.gain_heating * xh + p.gain_outdoor * xo
            tw_eff = p.effective_water_temp(uk, tint_now)
            if delay > 0:
                tw_used = buf.pop(0)
                buf.append(tw_eff)
            else:
                tw_used = tw_eff
            xh = ah * xh + (1.0 - ah) * tw_used
            xo = ao * xo + (1.0 - ao) * float(text_seq[i])
            pred[i] = p.gain_heating * xh + p.gain_outdoor * xo
        # Retourne uniquement les sorties réellement commandables et pondérées.
        return pred[delay:]

    def _cost(self, u_seq, xh0, xo0, text_seq, tint_ref, u_prev):
        p = self.p
        pred = self._rollout(xh0, xo0, text_seq, u_seq)
        err = pred - tint_ref
        j = float(np.sum(self.w_pred * err * err))
        du = np.empty(p.n_ctrl)
        du[0] = u_seq[0] - u_prev
        if p.n_ctrl > 1:
            du[1:] = np.diff(u_seq)
        j += float(np.sum(self.w_cmd * du * du))
        j += float(p.level_weight * np.sum(self.w_cmd * u_seq * u_seq))
        return j

    def compute(self, state: tuple[float, float], text_forecast: np.ndarray,
                tint_ref: float, u_prev: float) -> np.ndarray:
        """Retourne la séquence de commande optimale u[0..n_ctrl-1] en %."""
        p = self.p
        xh0, xo0 = state
        text_seq = np.asarray(text_forecast, dtype=float)
        if text_seq.size < self.total_pred:
            raise ValueError(
                f"Prévision Text trop courte : {text_seq.size} pas fournis, "
                f"{self.total_pred} requis (d + N_p)"
            )
        text_seq = text_seq[:self.total_pred]
        xo_pred = self._predict_outdoor(xo0, text_seq)
        x0 = self._affine_initial(xh0, xo0, xo_pred, text_seq, tint_ref, u_prev)
        # Raffinement avec le modèle réel (plancher T_eau >= T_int et arrêt à 0 %).
        opt = minimize(
            self._cost, x0,
            args=(xh0, xo0, text_seq, tint_ref, u_prev),
            method="SLSQP",
            bounds=self._bounds,
            options={"maxiter": 80, "ftol": 1e-9},
        )
        u = opt.x if np.all(np.isfinite(opt.x)) else x0
        return np.clip(u, p.u_min, p.u_max)


# ---------------------------------------------------------------------------
# Simulation en boucle fermée
# ---------------------------------------------------------------------------


def run_simulation(params: Params, name: str, tint0: float, text0: float,
                   twater0: float, duration_h: float, tint_ref: float,
                   outdoor_fn, verbose: bool = True) -> dict:
    p = params
    n_steps = int(round(duration_h * 3600.0 / p.dt_s))
    plant = Plant(p, tint0, text0, twater0)
    ctrl = MPCController(p)
    ctrl.reset_water_history(twater0)

    times_s = np.arange(n_steps + 1) * p.dt_s
    text_true = np.array([outdoor_fn(t / 3600.0) for t in times_s])
    text_meas = p.quantize_temp(text_true)

    tint_true = np.zeros(n_steps + 1)
    tint_meas = np.zeros(n_steps + 1)
    twater_eff_intervals = np.zeros(n_steps)
    u_intervals = np.zeros(n_steps)

    tint_true[0] = plant.tint
    tint_meas[0] = float(p.quantize_temp(plant.tint))

    # Estimation d'état par le contrôleur à partir des seules mesures
    # quantifiées à 0,1 °C : xo est filtré avec Text mesuré, xh est déduit de
    # la mesure de Tint et de la relation Tint = Kh*xh + Ko*xo.
    xo_hat = float(tint_meas[0])
    xh_hat = (float(tint_meas[0]) - p.gain_outdoor * xo_hat) / p.gain_heating

    # Avant la première décision, pas de commande précédente (0 %).
    u_prev = 0.0

    for k in range(n_steps):
        # Prévision de Text sur la fenêtre totale (retard + sorties
        # commandables), elle aussi quantifiée à 0,1 °C.
        fc = p.quantize_temp(np.array([
            outdoor_fn((times_s[k] + j * p.dt_s) / 3600.0)
            for j in range(p.total_pred_steps)
        ]))
        u_seq = ctrl.compute(
            state=(xh_hat, xo_hat),
            text_forecast=fc,
            tint_ref=tint_ref,
            u_prev=u_prev,
        )
        u0 = float(u_seq[0])
        u_intervals[k] = u0
        est_tint_before = p.gain_heating * xh_hat + p.gain_outdoor * xo_hat
        ctrl.record_water_command(u0, est_tint_before)
        # Le modèle reçoit Text vrai du début de l'intervalle [k, k+1].
        tint_new, twater_new, _ = plant.step(u0, text_true[k])
        twater_eff_intervals[k] = twater_new
        tint_true[k + 1] = tint_new
        tint_meas[k + 1] = float(p.quantize_temp(tint_new))
        u_prev = u0

        # Mise à jour de l'estimateur pour le pas suivant avec les mesures
        # quantifiées (Text de l'intervalle écoulé et nouvelle mesure Tint).
        xo_hat = p.a_outdoor * xo_hat + (1.0 - p.a_outdoor) * float(text_meas[k])
        xh_hat = (float(tint_meas[k + 1]) - p.gain_outdoor * xo_hat) / p.gain_heating

    # Entrées appliquées sur chaque intervalle [k, k+1] (pour un tracé en
    # escalier) ; le dernier point prolonge la dernière commande.
    u_applied = np.concatenate([u_intervals, u_intervals[-1:]])
    twater_cmd = np.concatenate([twater_eff_intervals, twater_eff_intervals[-1:]])
    text = text_true.copy()

    res = {
        "name": name,
        "params": asdict(p),
        "tint0": tint0, "text0": text0, "twater0": twater0,
        "tint_ref": tint_ref,
        "duration_h": duration_h,
        "time_h": times_s / 3600.0,
        "tint": tint_true,
        "tint_meas": tint_meas,
        "text": text,
        "text_meas": text_meas,
        "twater_cmd": twater_cmd,
        "twater_state": plant.twater,
        "u_pct": u_applied,
    }

    if verbose:
        final = -1
        err = tint_true - tint_ref
        res["metrics"] = {
            "tint_final_c": float(tint_true[final]),
            "tint_measured_final_c": float(tint_meas[final]),
            "tint_max_c": float(np.max(tint_true)),
            "tint_min_c": float(np.min(tint_true)),
            "depassement_c": float(max(0.0, np.max(tint_true) - tint_ref)),
            "erreur_finale_c": float(tint_true[final] - tint_ref),
            "erreur_abs_moyenne_c": float(np.mean(np.abs(err))),
            "u_max_pct": float(np.max(u_intervals)),
            "u_moyen_pct": float(np.mean(u_intervals)),
            "twater_max_c": float(np.max(twater_eff_intervals)),
            "saturation_haute": bool(np.any(u_intervals >= p.u_max - 0.1)),
            "saturation_basse": bool(np.any(u_intervals <= p.u_min + 0.1)),
        }
    return res


# ---------------------------------------------------------------------------
# Graphiques et sorties
# ---------------------------------------------------------------------------


def save_csv(res: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = np.column_stack([
        res["time_h"], res["tint_meas"], res["text_meas"],
        res["twater_cmd"], res["u_pct"], res["tint"], res["text"],
    ])
    header = "temps_h,Tint_mesuree_C,Text_mesure_C,Tchauffage_C,commande_pct,Tint_vraie_C,Text_vraie_C"
    np.savetxt(path, data, delimiter=",", header=header, comments="", fmt="%.4f")


def plot_result(res: dict, path: Path, show: bool = False) -> None:
    import matplotlib
    if not show:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    t = res["time_h"]
    fig, ax = plt.subplots(figsize=(11, 6.4))
    ax.step(t, res["tint_meas"], where="post",
            label="Tint mesurée (0,1 °C)", color="#1f77b4", lw=2)
    ax.step(t, res["text_meas"], where="post",
            label="Text mesurée (0,1 °C)", color="#2ca02c", lw=1.8)
    ax.step(t, res["twater_cmd"], where="post", label="Tchauffage (°C)",
            color="#d62728", lw=1.8)
    # État initial d'eau avant la première commande
    ax.plot([t[0]], [res["twater0"]], marker="o", ms=5, color="#d62728",
            markerfacecolor="white", linestyle="none",
            label="Tchauffage initial (t=0)")
    ax.axhline(res["tint_ref"], color="#1f77b4", ls="--", lw=1,
               alpha=0.6, label=f"Consigne Tint = {res['tint_ref']:.1f} °C")
    ax.set_xlabel("Temps (h)")
    ax.set_ylabel("Température (°C)")
    ax.grid(True, alpha=0.3)
    ax.set_xlim(t[0], t[-1])

    ax2 = ax.twinx()
    ax2.step(t, res["u_pct"], where="post", color="#7c3aed", lw=1.6,
             alpha=0.85, label="Commande (%)")
    ax2.set_ylabel("Commande (%)")
    ax2.set_ylim(-2, 102)

    lines1, labels1 = ax.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    fig.legend(lines1 + lines2, labels1 + labels2, loc="lower center",
               bbox_to_anchor=(0.5, 0.01), ncol=3, frameon=True)
    ax.set_title(res["name"])
    fig.tight_layout(rect=[0, 0.13, 1, 1])
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=150)
    if show:
        plt.show()
    plt.close(fig)


def print_report(res: dict) -> None:
    m = res["metrics"]
    print(f"\n=== {res['name']} ===")
    print(f"Durée simulée        : {res['duration_h']:.1f} h")
    print(f"Tint finale          : {m['tint_final_c']:.2f} °C "
          f"(consigne {res['tint_ref']:.2f} °C)")
    print(f"Tint min / max       : {m['tint_min_c']:.2f} / {m['tint_max_c']:.2f} °C")
    print(f"Dépassement max      : {m['depassement_c']:.3f} °C")
    print(f"Erreur finale        : {m['erreur_finale_c']:+.3f} °C")
    print(f"Erreur abs. moyenne  : {m['erreur_abs_moyenne_c']:.3f} °C")
    print(f"Commande max / moy.  : {m['u_max_pct']:.1f} % / {m['u_moyen_pct']:.1f} %")
    print(f"Tchauffage max       : {m['twater_max_c']:.1f} °C")
    print(f"Saturation haute/basse : {m['saturation_haute']} / {m['saturation_basse']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulation MPC chauffage Frisquet")
    parser.add_argument("--outdir", type=Path,
                        default=Path(__file__).resolve().parent / "results")
    parser.add_argument("--show", action="store_true", help="Afficher les figures")
    parser.add_argument("--duration1", type=float, default=12.0,
                        help="Durée simulation 1 (h)")
    parser.add_argument("--duration2", type=float, default=12.0,
                        help="Durée simulation 2 (h)")
    args = parser.parse_args()

    p = Params()

    # Simulation 1 : montée de 16 à 18 °C, extérieur constant à 5 °C.
    sim1 = run_simulation(
        p,
        name="Simulation 1 — Tint 16→18 °C, Text = 5 °C",
        tint0=16.0, text0=5.0, twater0=16.0,
        duration_h=args.duration1,
        tint_ref=18.0,
        outdoor_fn=lambda th: 5.0,
    )

    # Simulation 2 : maintien à 18 °C, l'extérieur part de 10 °C et chute de
    # 2 °C par heure (donc Text(t) = 10 - 2 t, t en heures).
    sim2 = run_simulation(
        p,
        name="Simulation 2 — maintien 18 °C, Text = 10 °C − 2 °C/h",
        tint0=18.0, text0=10.0, twater0=18.0,
        duration_h=args.duration2,
        tint_ref=18.0,
        outdoor_fn=lambda th: 10.0 - 2.0 * th,
    )

    for idx, res in enumerate((sim1, sim2), start=1):
        print_report(res)
        save_csv(res, args.outdir / f"simulation{idx}.csv")
        plot_result(res, args.outdir / f"simulation{idx}.png", show=args.show)
        print(f"Graphique : {args.outdir / f'simulation{idx}.png'}")


if __name__ == "__main__":
    main()
