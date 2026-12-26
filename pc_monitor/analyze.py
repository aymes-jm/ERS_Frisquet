#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Analyse des constantes de temps à partir de la base collectée par monitor.py.

Modèle identifié (superposition de deux systèmes du premier ordre) :

    Tin(t) = c + Kh * F(consigne, tau_chauffage)
               + Ko * F(Text, tau_exterieur)

où F(u, tau) est un filtre passe-bas du premier ordre de constante de temps
tau et de gain unitaire en continu. On estime simultanément tau_chauffage
(ordre de 1 h ou moins) et tau_exterieur (ordre de 5 à 6 h) par moindres
carrés à erreur de sortie (variable projection : les gains Kh, Ko et l'offset
c sont résolus linéairement pour chaque couple (tau_chauffage, tau_extérieur)).

Exemples :
    .venv/bin/python pc_monitor/analyze.py --db pc_monitor/data/ers_monitor.sqlite
    .venv/bin/python pc_monitor/analyze.py --hours 12 --json resultat.json
    .venv/bin/python pc_monitor/analyze.py --plot pc_monitor/data/analyse.png
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import sqlite3
import sys
from pathlib import Path

import numpy as np
from scipy.optimize import minimize
from scipy.signal import lfilter

DEFAULT_DB = Path(__file__).resolve().parent / "data" / "ers_monitor.sqlite"


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Identification des constantes de temps chauffage/extérieur",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--db", type=Path, default=DEFAULT_DB, help="Base SQLite monitor.py")
    p.add_argument("--boiler-id", default="759F",
                   help="ID chaudière à retenir (ou 'all' pour toutes les trames)")
    p.add_argument("--hours", type=float, default=0.0,
                   help="Limiter l'analyse aux N dernières heures (0 = tout)")
    p.add_argument("--resample", type=float, default=60.0,
                   help="Pas de rééchantillonnage en secondes")
    p.add_argument("--max-gap", type=float, default=600.0,
                   help="Trou maximal toléré entre deux mesures (s)")
    p.add_argument("--tau-h-min", type=float, default=300.0,
                   help="Borne basse tau chauffage (s)")
    p.add_argument("--tau-h-max", type=float, default=4 * 3600.0,
                   help="Borne haute tau chauffage (s)")
    p.add_argument("--tau-o-min", type=float, default=1800.0,
                   help="Borne basse tau extérieur (s)")
    p.add_argument("--tau-o-max", type=float, default=24 * 3600.0,
                   help="Borne haute tau extérieur (s)")
    p.add_argument("--min-points", type=int, default=30,
                   help="Nombre minimal de points valides pour l'ajustement")
    p.add_argument("--json", type=Path, default=None,
                   help="Fichier JSON de sortie des résultats")
    p.add_argument("--csv", type=Path, default=None,
                   help="Export CSV de la série rééchantillonnée et du modèle")
    p.add_argument("--plot", type=Path, default=None,
                   help="Graphique PNG optionnel (nécessite matplotlib)")
    return p.parse_args(argv)


def iso_utc(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).isoformat(timespec="seconds")


def format_duration(seconds: float) -> str:
    h = seconds / 3600.0
    minutes = seconds / 60.0
    return f"{h:.2f} h ({minutes:.1f} min)"


def load_samples(conn, hours: float):
    rows = conn.execute(
        "SELECT ts, indoor_temp, outdoor_temp FROM samples "
        "WHERE indoor_temp IS NOT NULL AND outdoor_temp IS NOT NULL "
        "AND indoor_temp BETWEEN -50 AND 60 "
        "AND outdoor_temp BETWEEN -60 AND 60 "
        "ORDER BY ts"
    ).fetchall()
    if not rows:
        return [], [], []
    if hours and hours > 0:
        tmax = max(r[0] for r in rows)
        tmin = tmax - hours * 3600.0
        rows = [r for r in rows if r[0] >= tmin]
    ts = [float(r[0]) for r in rows]
    tin = [float(r[1]) for r in rows]
    tout = [float(r[2]) for r in rows]
    return ts, tin, tout


def load_commands(conn, boiler_id: str):
    """Regroupe les trames ERS en groupes (burst de 3 trames)."""
    rows = conn.execute(
        "SELECT ts, boiler_id, frame_num, mode_raw, mode_name, setpoint "
        "FROM ers_frames WHERE checksum_ok = 1 ORDER BY ts"
    ).fetchall()
    bid = None if boiler_id.lower() == "all" else boiler_id.upper()
    filtered = []
    for row in rows:
        if bid is not None and str(row[1]).upper() != bid:
            continue
        filtered.append(row)
    if not filtered:
        return []

    groups = []
    current = []
    last_ts = None
    for row in filtered:
        ts = float(row[0])
        if current and last_ts is not None and (ts - last_ts) > 2.0:
            groups.append(current)
            current = []
        current.append(row)
        last_ts = ts
    if current:
        groups.append(current)

    commands = []
    for group in groups:
        # privilégier la trame 0 (début de groupe), sinon la première reçue
        chosen = None
        for row in group:
            if int(row[2]) == 0:
                chosen = row
                break
        if chosen is None:
            chosen = group[0]
        ts = min(float(r[0]) for r in group)
        commands.append({
            "ts": ts,
            "boiler_id": str(chosen[1]).upper(),
            "frame_num": int(chosen[2]),
            "mode_raw": int(chosen[3]),
            "mode_name": str(chosen[4]),
            "setpoint": int(chosen[5]),
        })
    commands.sort(key=lambda c: c["ts"])
    return commands


def first_order_filter(u: np.ndarray, dt: float, tau: float) -> np.ndarray:
    a = math.exp(-dt / tau)
    b = -math.expm1(-dt / tau)  # 1 - a, précis pour dt/tau petit
    y, _ = lfilter([b], [1.0, -a], u, zi=[a * float(u[0])])
    return y


def build_resampled(ts, tin, tout, commands, args):
    t = np.asarray(ts, dtype=float)
    ti = np.asarray(tin, dtype=float)
    to = np.asarray(tout, dtype=float)
    dt = float(args.resample)
    if dt <= 0:
        raise ValueError("--resample doit être positif")
    if len(t) < 2:
        raise ValueError("Pas assez d'échantillons de température")

    # déduplique les horodatages et garde le dernier
    keep = np.concatenate(([True], np.diff(t) > 0))
    t, ti, to = t[keep], ti[keep], to[keep]

    first_cmd_ts = min(c["ts"] for c in commands) if commands else t[0]
    start = math.ceil(max(t[0], first_cmd_ts) / dt) * dt
    end = math.floor(t[-1] / dt) * dt
    if end <= start:
        raise ValueError("Fenêtre temporelle trop courte après la première commande")
    grid = np.arange(start, end + 0.5 * dt, dt)

    ti_g = np.interp(grid, t, ti)
    to_g = np.interp(grid, t, to)

    # masque les points trop éloignés d'une mesure réelle
    idx = np.searchsorted(t, grid)
    left = np.clip(idx - 1, 0, len(t) - 1)
    right = np.clip(idx, 0, len(t) - 1)
    gap = np.minimum(np.abs(grid - t[left]), np.abs(grid - t[right]))
    mask = gap <= float(args.max_gap)

    # timeline de consigne : escalier à partir des groupes ERS
    if commands:
        cmd_t = np.asarray([c["ts"] for c in commands], dtype=float)
        cmd_v = np.asarray([c["setpoint"] for c in commands], dtype=float)
        ci = np.searchsorted(cmd_t, grid, side="right") - 1
        u = np.where(ci >= 0, cmd_v[np.clip(ci, 0, len(cmd_v) - 1)], 0.0)
    else:
        u = np.zeros_like(grid)
    return grid, ti_g, to_g, u, mask


def analyze(args):
    db_path = args.db.expanduser().resolve()
    if not db_path.exists():
        raise FileNotFoundError(f"Base introuvable : {db_path}")
    conn = sqlite3.connect(str(db_path))
    try:
        ts, tin, tout = load_samples(conn, args.hours)
        commands = load_commands(conn, args.boiler_id)
    finally:
        conn.close()

    if not ts:
        raise ValueError("Aucun échantillon de température exploitable (intérieur + extérieur)")
    if not commands:
        raise ValueError(
            "Aucune commande ERS valide trouvée dans ers_frames "
            f"(ID={args.boiler_id}). Vérifiez la réception SDR ou --boiler-id."
        )

    grid, ti_g, to_g, u, mask = build_resampled(ts, tin, tout, commands, args)
    if int(mask.sum()) < args.min_points:
        raise ValueError(
            f"Seulement {int(mask.sum())} points valides (minimum {args.min_points})"
        )

    step_s = float(args.resample)
    ti_fit_target = ti_g
    # au moins deux consignes distinctes pour identifier le chauffage
    distinct_sp = sorted(set(int(c["setpoint"]) for c in commands))
    warnings = []
    if len(distinct_sp) < 2:
        warnings.append(
            "Une seule valeur de consigne rencontrée : la constante de temps "
            "de chauffage risque de ne pas être identifiable."
        )

    th_min, th_max = float(args.tau_h_min), float(args.tau_h_max)
    to_min, to_max = float(args.tau_o_min), float(args.tau_o_max)
    if not (0 < th_min < th_max) or not (0 < to_min < to_max):
        raise ValueError("Bornes de constantes de temps invalides")

    lth_lo, lth_hi = math.log(th_min), math.log(th_max)
    lto_lo, lto_hi = math.log(to_min), math.log(to_max)

    def residual_for(log_taus):
        tau_h = math.exp(float(log_taus[0]))
        tau_o = math.exp(float(log_taus[1]))
        xh = first_order_filter(u, step_s, tau_h)
        xo = first_order_filter(to_g, step_s, tau_o)
        X = np.column_stack((np.ones_like(u), xh, xo))
        Xm = X[mask]
        ym = ti_fit_target[mask]
        coef, *_ = np.linalg.lstsq(Xm, ym, rcond=None)
        res = Xm @ coef - ym
        return float(np.dot(res, res)), coef, X, res

    # recherche grossière sur un petit maillage log, puis Powell
    best_sse = None
    best_x = None
    for lth in np.linspace(lth_lo, lth_hi, 7):
        for lto in np.linspace(lto_lo, lto_hi, 7):
            try:
                sse = residual_for((lth, lto))[0]
            except Exception:
                continue
            if best_sse is None or sse < best_sse:
                best_sse = sse
                best_x = [float(lth), float(lto)]
    if best_x is None:
        raise ValueError("Impossible d'évaluer le modèle")

    opt = minimize(
        lambda p: residual_for(p)[0],
        x0=best_x,
        method="Powell",
        bounds=[(lth_lo, lth_hi), (lto_lo, lto_hi)],
        options={"xtol": 1e-4, "ftol": 1e-5, "maxiter": 200},
    )
    p_opt = opt.x if np.all(np.isfinite(opt.x)) else np.asarray(best_x)
    sse, coef, X, res = residual_for(p_opt)
    tau_h = math.exp(float(p_opt[0]))
    tau_o = math.exp(float(p_opt[1]))
    offset, kh, ko = [float(v) for v in coef]

    ym = ti_fit_target[mask]
    sst = float(np.sum((ym - np.mean(ym)) ** 2))
    r2 = 1.0 - sse / sst if sst > 0 else float("nan")
    rmse = math.sqrt(sse / max(1, int(mask.sum())))
    cond = float(np.linalg.cond(X[mask])) if mask.sum() > 0 else float("inf")
    fitted = X @ coef

    if abs(math.log(tau_h / th_min)) < 0.05 or abs(math.log(tau_h / th_max)) < 0.05:
        warnings.append("tau_chauffage touche une borne ; élargir les bornes ou collecter plus de variations.")
    if abs(math.log(tau_o / to_min)) < 0.05 or abs(math.log(tau_o / to_max)) < 0.05:
        warnings.append("tau_extérieur touche une borne ; élargir les bornes ou collecter plus longtemps.")

    result = {
        "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "db": str(db_path),
        "boiler_id": args.boiler_id,
        "window_start_utc": iso_utc(float(grid[0])),
        "window_end_utc": iso_utc(float(grid[-1])),
        "window_hours": float((grid[-1] - grid[0]) / 3600.0),
        "resample_s": step_s,
        "n_fit_points": int(mask.sum()),
        "commands_count": len(commands),
        "setpoint_values": distinct_sp,
        "tau_heating_s": tau_h,
        "tau_heating_hours": tau_h / 3600.0,
        "tau_outdoor_s": tau_o,
        "tau_outdoor_hours": tau_o / 3600.0,
        "gain_heating_c_per_percent": kh,
        "gain_heating_fullscale_c": kh * 100.0,
        "gain_outdoor_c_per_c": ko,
        "offset_c": offset,
        "r2": r2,
        "rmse_c": rmse,
        "design_condition": cond,
        "warnings": warnings,
    }

    if args.json:
        out = args.json.expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, ensure_ascii=False)
        print(f"[analyse] JSON écrit : {out}")

    if args.csv:
        out = args.csv.expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow([
                "ts", "utc", "indoor_temp", "outdoor_temp",
                "setpoint", "indoor_fit", "valid",
            ])
            for i in range(len(grid)):
                w.writerow([
                    f"{grid[i]:.3f}",
                    iso_utc(float(grid[i])),
                    f"{ti_g[i]:.4f}",
                    f"{to_g[i]:.4f}",
                    f"{u[i]:.2f}",
                    f"{fitted[i]:.4f}",
                    1 if mask[i] else 0,
                ])
        print(f"[analyse] CSV écrit : {out}")

    if args.plot:
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
            times = [
                dt.datetime.fromtimestamp(float(x), dt.timezone.utc)
                for x in grid
            ]
            fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 7), sharex=True,
                                           gridspec_kw={"height_ratios": [3, 1]})
            ax1.plot(times, ti_g, label="Intérieur mesuré", color="#1f77b4", lw=1.5)
            ax1.plot(times[mask], fitted[mask], label="Modèle identifié",
                     color="#d62728", lw=1.2, ls="--")
            ax1.plot(times, to_g, label="Extérieur", color="#2ca02c", lw=1.2)
            ax1.set_ylabel("Température (°C)")
            ax1.grid(True, alpha=0.3)
            ax1.legend(loc="best")
            ax1.set_title(
                f"tau_chauffage={tau_h/3600:.2f} h | tau_extérieur={tau_o/3600:.2f} h | "
                f"R²={r2:.4f} | RMSE={rmse:.2f} °C"
            )
            ax2.step(times, u, where="post", color="#9467bd", lw=1.5)
            ax2.set_ylabel("Consigne (%)")
            ax2.set_ylim(-2, 102)
            ax2.grid(True, alpha=0.3)
            out = args.plot.expanduser()
            out.parent.mkdir(parents=True, exist_ok=True)
            fig.tight_layout()
            fig.savefig(out, dpi=140)
            print(f"[analyse] Graphique écrit : {out}")
        except Exception as exc:
            print(f"[analyse] Graphique non généré : {exc}", file=sys.stderr)

    print("\n=== Identification des constantes de temps ===")
    print(f"Base                : {db_path}")
    print(f"Fenêtre analysée    : {result['window_start_utc']} → {result['window_end_utc']} "
          f"({result['window_hours']:.2f} h)")
    print(f"Points valides      : {result['n_fit_points']} (pas {step_s:.0f} s)")
    print(f"Commandes ERS       : {len(commands)} groupe(s), consignes {distinct_sp}")
    print(f"tau_chauffage       : {format_duration(tau_h)}")
    print(f"tau_extérieur       : {format_duration(tau_o)}")
    print(f"Gain chauffage Kh   : {kh:.4f} °C/%  ({kh * 100.0:.3f} °C pour 100 %)")
    print(f"Gain extérieur Ko   : {ko:.4f} °C/°C")
    print(f"Offset c            : {offset:.3f} °C")
    print(f"Qualité             : R²={r2:.4f}, RMSE={rmse:.3f} °C, cond={cond:.2e}")
    for msg in warnings:
        print(f"AVERTISSEMENT       : {msg}")
    return result


def main(argv=None):
    args = parse_args(argv)
    try:
        analyze(args)
    except Exception as exc:
        print(f"[analyse] ERREUR : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
