#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Analyse des constantes de temps à partir de la base collectée par monitor.py.

Modèle identifié (superposition de deux systèmes du premier ordre) :

    Tin(t) = c + Kh * F(consigne, tau_chauffage)
               + Ko * F(Text, tau_exterieur)

où F(u, tau) est un filtre passe-bas du premier ordre de constante de temps
tau et de gain unitaire en continu. On estime simultanément tau_chauffage
(ordre de 1 h ou moins) et tau_extérieur (ordre de 5 à 6 h) par moindres
carrés à erreur de sortie (variable projection : les gains Kh, Ko et l'offset
c sont résolus linéairement pour chaque couple (tau_chauffage, tau_extérieur)).

La marge d'erreur est obtenue par bootstrap par blocs des résidus (IC 95 %),
avec repli sur une approximation locale par jacobien si le bootstrap échoue.

L'estimation n'est effectuée que si la base contient suffisamment de points,
de durée et de variations (consigne et température extérieure) ; sinon le
script indique les conditions manquantes (option --force pour outrepasser).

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
    p.add_argument("--min-points", type=int, default=120,
                   help="Nombre minimal de points valides pour l'ajustement")
    p.add_argument("--min-hours", type=float, default=6.0,
                   help="Durée minimale exploitable (h) après la 1re commande")
    p.add_argument("--min-setpoint-changes", type=int, default=2,
                   help="Nombre minimal de changements de consigne")
    p.add_argument("--min-setpoint-range", type=float, default=10.0,
                   help="Écart minimal entre consignes extrêmes (%%/100)")
    p.add_argument("--min-outdoor-range", type=float, default=1.0,
                   help="Variation minimale de température extérieure (°C)")
    p.add_argument("--bootstrap", type=int, default=30,
                   help="Nombre de répliques bootstrap pour la marge d'erreur (0=non)")
    p.add_argument("--bootstrap-block", type=float, default=1800.0,
                   help="Longueur des blocs bootstrap (s)")
    p.add_argument("--force", action="store_true",
                   help="Forcer l'estimation même si les critères de disponibilité ne sont pas remplis")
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


def _coalesce_setpoints(commands):
    out = []
    last = None
    for c in commands:
        if c["setpoint"] != last:
            out.append(c)
            last = c["setpoint"]
    return out


def compute_analysis(args):
    """Calcule (ou refuse) l'estimation et retourne un dictionnaire résultat."""
    db_path = args.db.expanduser().resolve()
    if not db_path.exists():
        raise FileNotFoundError(f"Base introuvable : {db_path}")
    conn = sqlite3.connect(str(db_path))
    try:
        ts, tin, tout = load_samples(conn, args.hours)
        commands = load_commands(conn, args.boiler_id)
    finally:
        conn.close()

    result = {
        "ready": False,
        "reasons": [],
        "db": str(db_path),
        "boiler_id": args.boiler_id,
        "commands_count": len(commands),
    }

    if not ts:
        result["reasons"].append(
            "Aucun échantillon de température exploitable (intérieur + extérieur)"
        )
        return result
    if not commands:
        result["reasons"].append(
            f"Aucune commande ERS valide trouvée pour ID={args.boiler_id}"
        )
        return result

    try:
        grid, ti_g, to_g, u, mask = build_resampled(ts, tin, tout, commands, args)
    except Exception as exc:
        result["reasons"].append(str(exc))
        return result

    coalesced = _coalesce_setpoints(commands)
    distinct_sp = sorted(set(int(c["setpoint"]) for c in coalesced))
    setpoint_changes = max(0, len(coalesced) - 1)
    setpoint_range = (
        float(max(distinct_sp) - min(distinct_sp)) if distinct_sp else 0.0
    )
    valid_points = int(mask.sum())
    window_hours = float((grid[-1] - grid[0]) / 3600.0) if len(grid) > 1 else 0.0
    if valid_points > 0:
        outdoor_range = float(np.max(to_g[mask]) - np.min(to_g[mask]))
    else:
        outdoor_range = 0.0

    result.update({
        "window_start_utc": iso_utc(float(grid[0])),
        "window_end_utc": iso_utc(float(grid[-1])),
        "window_hours": window_hours,
        "resample_s": float(args.resample),
        "n_fit_points": valid_points,
        "setpoint_values": distinct_sp,
        "setpoint_changes": setpoint_changes,
        "setpoint_range": setpoint_range,
        "outdoor_range_c": outdoor_range,
        "commands_count": len(commands),
    })

    reasons = []
    if valid_points < args.min_points:
        reasons.append(
            f"mesures valides : {valid_points}/{args.min_points} points"
        )
    if window_hours < args.min_hours:
        reasons.append(
            f"durée exploitable : {window_hours:.1f} h / {args.min_hours:.1f} h"
        )
    if len(distinct_sp) < 2 or setpoint_range < args.min_setpoint_range:
        reasons.append(
            f"variation de consigne insuffisante : plage {setpoint_range:.0f} % "
            f"(min {args.min_setpoint_range:.0f} %, au moins 2 consignes)"
        )
    if setpoint_changes < args.min_setpoint_changes:
        reasons.append(
            f"changements de consigne : {setpoint_changes}/{args.min_setpoint_changes}"
        )
    if outdoor_range < args.min_outdoor_range:
        reasons.append(
            f"variation extérieure insuffisante : {outdoor_range:.2f} °C "
            f"(min {args.min_outdoor_range:.1f} °C)"
        )
    result["reasons"] = reasons
    if reasons and not args.force:
        return result

    dt_step = float(args.resample)
    th_min, th_max = float(args.tau_h_min), float(args.tau_h_max)
    to_min, to_max = float(args.tau_o_min), float(args.tau_o_max)
    if not (0 < th_min < th_max) or not (0 < to_min < to_max):
        result["reasons"] = ["Bornes de constantes de temps invalides"]
        return result

    lth_lo, lth_hi = math.log(th_min), math.log(th_max)
    lto_lo, lto_hi = math.log(to_min), math.log(to_max)
    bounds = [(lth_lo, lth_hi), (lto_lo, lto_hi)]
    ymask = ti_g[mask]

    def solve_for(target_masked, log_taus):
        tau_h = math.exp(float(log_taus[0]))
        tau_o = math.exp(float(log_taus[1]))
        xh = first_order_filter(u, dt_step, tau_h)
        xo = first_order_filter(to_g, dt_step, tau_o)
        X = np.column_stack((np.ones_like(u), xh, xo))
        Xm = X[mask]
        coef, *_ = np.linalg.lstsq(Xm, target_masked, rcond=None)
        res = Xm @ coef - target_masked
        return float(np.dot(res, res)), coef, X, res

    def objective(log_taus):
        return solve_for(ymask, log_taus)[0]

    # recherche grossière sur un petit maillage log, puis Powell
    best_sse = None
    best_x = None
    for lth in np.linspace(lth_lo, lth_hi, 7):
        for lto in np.linspace(lto_lo, lto_hi, 7):
            try:
                sse = objective((lth, lto))
            except Exception:
                continue
            if best_sse is None or sse < best_sse:
                best_sse = sse
                best_x = [float(lth), float(lto)]
    if best_x is None:
        result["reasons"] = ["Impossible d'évaluer le modèle"]
        return result

    opt = minimize(
        objective,
        x0=best_x,
        method="Powell",
        bounds=bounds,
        options={"xtol": 1e-4, "ftol": 1e-5, "maxiter": 200},
    )
    p_opt = opt.x if np.all(np.isfinite(opt.x)) else np.asarray(best_x)
    sse, coef, X, res = solve_for(ymask, p_opt)
    tau_h = math.exp(float(p_opt[0]))
    tau_o = math.exp(float(p_opt[1]))
    offset, kh, ko = [float(v) for v in coef]

    sst = float(np.sum((ymask - np.mean(ymask)) ** 2))
    r2 = 1.0 - sse / sst if sst > 0 else float("nan")
    rmse = math.sqrt(sse / max(1, int(mask.sum())))
    cond = float(np.linalg.cond(X[mask])) if mask.sum() > 0 else float("inf")
    fitted = X @ coef

    warnings = []
    if abs(math.log(tau_h / th_min)) < 0.05 or abs(math.log(tau_h / th_max)) < 0.05:
        warnings.append("tau_chauffage touche une borne")
    if abs(math.log(tau_o / to_min)) < 0.05 or abs(math.log(tau_o / to_max)) < 0.05:
        warnings.append("tau_extérieur touche une borne")

    # ------------------------------------------------------------------
    # Marge d'erreur : bootstrap par blocs des résidus (IC 95 %)
    # ------------------------------------------------------------------
    ci = {
        "ci_method": "indisponible",
        "bootstrap_n": 0,
        "tau_heating_ci95_hours": [float("nan"), float("nan")],
        "tau_heating_margin_hours": float("nan"),
        "tau_outdoor_ci95_hours": [float("nan"), float("nan")],
        "tau_outdoor_margin_hours": float("nan"),
    }

    def local_ci():
        """Repli : covariance locale par jacobien en log(tau)."""
        try:
            hstep = 1e-3
            def rvec(p):
                return solve_for(ymask, p)[3]
            cols = []
            for j in range(2):
                p1 = np.array(p_opt, dtype=float)
                p2 = np.array(p_opt, dtype=float)
                p1[j] += hstep
                p2[j] -= hstep
                cols.append((rvec(p1) - rvec(p2)) / (2 * hstep))
            J = np.column_stack(cols)
            dof = max(1, len(res) - 5)
            sigma2 = float(np.dot(res, res)) / dof
            cov = sigma2 * np.linalg.inv(J.T @ J)
            se = np.sqrt(np.maximum(np.diag(cov), 0.0))
            lo_h = math.exp(p_opt[0] - 1.96 * se[0])
            hi_h = math.exp(p_opt[0] + 1.96 * se[0])
            lo_o = math.exp(p_opt[1] - 1.96 * se[1])
            hi_o = math.exp(p_opt[1] + 1.96 * se[1])
            ci.update({
                "ci_method": "approximation locale (jacobien)",
                "tau_heating_ci95_hours": [lo_h / 3600.0, hi_h / 3600.0],
                "tau_heating_margin_hours": (hi_h - lo_h) / 7200.0,
                "tau_outdoor_ci95_hours": [lo_o / 3600.0, hi_o / 3600.0],
                "tau_outdoor_margin_hours": (hi_o - lo_o) / 7200.0,
            })
        except Exception:
            pass

    n_boot = int(getattr(args, "bootstrap", 0) or 0)
    if n_boot > 0 and len(res) >= 10:
        block_s = float(getattr(args, "bootstrap_block", 1800.0) or 1800.0)
        block_len = max(2, int(round(block_s / dt_step)))
        n_valid = len(res)
        if block_len > n_valid:
            block_len = n_valid
        n_blocks = int(math.ceil(n_valid / block_len))
        rng = np.random.default_rng(12345)
        boot_h = []
        boot_o = []
        for _ in range(n_boot):
            starts = rng.integers(0, n_valid, size=n_blocks)
            pieces = [
                np.take(res, np.arange(int(s), int(s) + block_len), mode="wrap")
                for s in starts
            ]
            boot_res = np.concatenate(pieces)[:n_valid]
            ystar = fitted.copy()
            ystar[mask] = fitted[mask] + boot_res
            target_star = ystar[mask]
            try:
                opt_b = minimize(
                    lambda p: solve_for(target_star, p)[0],
                    x0=p_opt,
                    method="Powell",
                    bounds=bounds,
                    options={"xtol": 1e-3, "ftol": 1e-4, "maxiter": 80},
                )
                if np.all(np.isfinite(opt_b.x)):
                    boot_h.append(math.exp(float(opt_b.x[0])))
                    boot_o.append(math.exp(float(opt_b.x[1])))
            except Exception:
                pass
        if len(boot_h) >= max(5, n_boot // 2):
            arr_h = np.asarray(boot_h)
            arr_o = np.asarray(boot_o)
            lo_h, hi_h = np.percentile(arr_h, [2.5, 97.5])
            lo_o, hi_o = np.percentile(arr_o, [2.5, 97.5])
            ci.update({
                "ci_method": f"bootstrap par blocs ({len(boot_h)} répliques, "
                             f"blocs {block_len * dt_step / 60:.0f} min)",
                "bootstrap_n": len(boot_h),
                "tau_heating_ci95_hours": [float(lo_h) / 3600.0, float(hi_h) / 3600.0],
                "tau_heating_margin_hours": float(hi_h - lo_h) / 7200.0,
                "tau_outdoor_ci95_hours": [float(lo_o) / 3600.0, float(hi_o) / 3600.0],
                "tau_outdoor_margin_hours": float(hi_o - lo_o) / 7200.0,
            })
        else:
            local_ci()
    else:
        local_ci()

    result.update({
        "ready": True,
        "reasons": [],
        "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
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
        **ci,
    })
    return result


def analyze(args):
    result = compute_analysis(args)
    if not result.get("ready"):
        print("\n=== Estimation non réalisée ===")
        print(f"Base : {result.get('db')}")
        for reason in result.get("reasons", []):
            print(f"  - {reason}")
        if result.get("warnings"):
            for w in result["warnings"]:
                print(f"  - {w}")
        return None

    db_path = Path(result["db"])
    tau_h = result["tau_heating_s"]
    tau_o = result["tau_outdoor_s"]
    kh = result["gain_heating_c_per_percent"]
    ko = result["gain_outdoor_c_per_c"]
    offset = result["offset_c"]
    r2 = result["r2"]
    rmse = result["rmse_c"]
    cond = result["design_condition"]

    if args.json:
        out = args.json.expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, ensure_ascii=False)
        print(f"[analyse] JSON écrit : {out}")

    if args.csv:
        out = args.csv.expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        try:
            ts, tin, tout = load_samples(conn, args.hours)
            commands = load_commands(conn, args.boiler_id)
        finally:
            conn.close()
        grid, ti_g, to_g, u, mask = build_resampled(ts, tin, tout, commands, args)
        step_s = float(args.resample)
        xh = first_order_filter(u, step_s, tau_h)
        xo = first_order_filter(to_g, step_s, tau_o)
        fitted = offset + kh * xh + ko * xo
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
            conn = sqlite3.connect(str(db_path))
            try:
                ts, tin, tout = load_samples(conn, args.hours)
                commands = load_commands(conn, args.boiler_id)
            finally:
                conn.close()
            grid, ti_g, to_g, u, mask = build_resampled(ts, tin, tout, commands, args)
            step_s = float(args.resample)
            fitted = (offset
                      + kh * first_order_filter(u, step_s, tau_h)
                      + ko * first_order_filter(to_g, step_s, tau_o))
            times = [dt.datetime.fromtimestamp(float(x), dt.timezone.utc) for x in grid]
            fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 7), sharex=True,
                                           gridspec_kw={"height_ratios": [3, 1]})
            ax1.plot(times, ti_g, label="Intérieur mesuré", color="#1f77b4", lw=1.5)
            ax1.plot(times, fitted, label="Modèle identifié",
                     color="#d62728", lw=1.2, ls="--")
            ax1.plot(times, to_g, label="Extérieur", color="#2ca02c", lw=1.2)
            ax1.set_ylabel("Température (°C)")
            ax1.grid(True, alpha=0.3)
            ax1.legend(loc="best")
            ax1.set_title(
                f"tau_chauffage={tau_h/3600:.2f} h ± "
                f"{result.get('tau_heating_margin_hours', float('nan')):.2f} h | "
                f"tau_extérieur={tau_o/3600:.2f} h ± "
                f"{result.get('tau_outdoor_margin_hours', float('nan')):.2f} h | "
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
    print(f"Points valides      : {result['n_fit_points']} (pas {result['resample_s']:.0f} s)")
    print(f"Commandes ERS       : {result['commands_count']} groupe(s), "
          f"consignes {result['setpoint_values']}, "
          f"{result['setpoint_changes']} changement(s), "
          f"plage {result['setpoint_range']:.0f} %")
    print(f"Variation extérieure: {result['outdoor_range_c']:.2f} °C")
    mh = result.get("tau_heating_margin_hours", float("nan"))
    mo = result.get("tau_outdoor_margin_hours", float("nan"))
    cih = result.get("tau_heating_ci95_hours", [float("nan")] * 2)
    cio = result.get("tau_outdoor_ci95_hours", [float("nan")] * 2)
    print(f"tau_chauffage       : {format_duration(tau_h)} ± {mh:.2f} h "
          f"(IC95 {cih[0]:.2f}–{cih[1]:.2f} h)")
    print(f"tau_extérieur       : {format_duration(tau_o)} ± {mo:.2f} h "
          f"(IC95 {cio[0]:.2f}–{cio[1]:.2f} h)")
    print(f"Marge d'erreur      : {result.get('ci_method')}")
    print(f"Gain chauffage Kh   : {kh:.4f} °C/%  ({kh * 100.0:.3f} °C pour 100 %)")
    print(f"Gain extérieur Ko   : {ko:.4f} °C/°C")
    print(f"Offset c            : {offset:.3f} °C")
    print(f"Qualité             : R²={r2:.4f}, RMSE={rmse:.3f} °C, cond={cond:.2e}")
    for msg in result.get("warnings", []):
        print(f"AVERTISSEMENT       : {msg}")
    return result


def main(argv=None):
    args = parse_args(argv)
    try:
        result = analyze(args)
    except Exception as exc:
        print(f"[analyse] ERREUR : {exc}", file=sys.stderr)
        return 1
    return 0 if result is not None else 2


if __name__ == "__main__":
    sys.exit(main())
