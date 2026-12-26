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
    """Calcule l'estimation sur un ou deux paramètres et retourne un résultat."""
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
        "estimated": [],
        "availability": {
            "heating": {"ready": False, "reasons": []},
            "outdoor": {"ready": False, "reasons": []},
        },
    }

    if not ts:
        result["reasons"].append(
            "Aucun échantillon de température exploitable (intérieur + extérieur)"
        )
        result["availability"]["heating"]["reasons"] = list(result["reasons"])
        result["availability"]["outdoor"]["reasons"] = list(result["reasons"])
        return result
    try:
        grid, ti_g, to_g, u, mask = build_resampled(ts, tin, tout, commands, args)
    except Exception as exc:
        result["reasons"].append(str(exc))
        result["availability"]["heating"]["reasons"] = list(result["reasons"])
        result["availability"]["outdoor"]["reasons"] = list(result["reasons"])
        return result

    coalesced = _coalesce_setpoints(commands)
    distinct_sp = sorted(set(int(c["setpoint"]) for c in coalesced))
    setpoint_changes = max(0, len(coalesced) - 1)
    setpoint_range = float(max(distinct_sp) - min(distinct_sp)) if distinct_sp else 0.0
    valid_points = int(mask.sum())
    window_hours = float((grid[-1] - grid[0]) / 3600.0) if len(grid) > 1 else 0.0
    if valid_points > 0:
        outdoor_range = float(np.max(to_g[mask]) - np.min(to_g[mask]))
    else:
        outdoor_range = 0.0
    modes = sorted(set(str(c["mode_name"]) for c in commands))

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
        "modes": modes,
        "commands_count": len(commands),
    })

    data_reasons = []
    if valid_points < args.min_points:
        data_reasons.append(f"mesures valides : {valid_points}/{args.min_points} points")
    if window_hours < args.min_hours:
        data_reasons.append(f"durée exploitable : {window_hours:.1f} h / {args.min_hours:.1f} h")

    heating_reasons = list(data_reasons)
    if not commands:
        heating_reasons.append(
            f"aucune commande ERS valide trouvée pour ID={args.boiler_id}"
        )
    else:
        if len(distinct_sp) < 2 or setpoint_range < args.min_setpoint_range:
            heating_reasons.append(
                f"variation de consigne insuffisante : plage {setpoint_range:.0f} % "
                f"(min {args.min_setpoint_range:.0f} %, au moins 2 consignes)"
            )
        if setpoint_changes < args.min_setpoint_changes:
            heating_reasons.append(
                f"changements de consigne : {setpoint_changes}/{args.min_setpoint_changes}"
            )

    outdoor_reasons = list(data_reasons)
    if outdoor_range < args.min_outdoor_range:
        outdoor_reasons.append(
            f"variation extérieure insuffisante : {outdoor_range:.2f} °C "
            f"(min {args.min_outdoor_range:.1f} °C)"
        )

    if args.force:
        heating_ok = True
        outdoor_ok = True
        heating_reasons = []
        outdoor_reasons = []
    else:
        heating_ok = len(heating_reasons) == 0
        outdoor_ok = len(outdoor_reasons) == 0

    result["availability"] = {
        "heating": {"ready": heating_ok, "reasons": heating_reasons},
        "outdoor": {"ready": outdoor_ok, "reasons": outdoor_reasons},
    }
    result["heating_reasons"] = heating_reasons
    result["outdoor_reasons"] = outdoor_reasons

    if not heating_ok and not outdoor_ok:
        reasons = list(data_reasons)
        for r in heating_reasons:
            if r not in reasons:
                reasons.append("chauffage : " + r)
        for r in outdoor_reasons:
            if r not in reasons and ("extérieur : " + r) not in reasons:
                reasons.append("extérieur : " + r)
        result["reasons"] = reasons
        return result

    active = []
    if heating_ok:
        active.append("heating")
    if outdoor_ok:
        active.append("outdoor")
    result["estimated"] = active

    step_s = float(args.resample)
    th_min, th_max = float(args.tau_h_min), float(args.tau_h_max)
    to_min, to_max = float(args.tau_o_min), float(args.tau_o_max)
    if not (0 < th_min < th_max) or not (0 < to_min < to_max):
        result["reasons"] = ["Bornes de constantes de temps invalides"]
        result["ready"] = False
        return result

    param_bounds = []
    param_index = {}
    if heating_ok:
        param_index["heating"] = len(param_bounds)
        param_bounds.append((math.log(th_min), math.log(th_max)))
    if outdoor_ok:
        param_index["outdoor"] = len(param_bounds)
        param_bounds.append((math.log(to_min), math.log(to_max)))

    ymask = ti_g[mask]

    def solve_for(target_masked, log_params, need_columns=False):
        columns = [np.ones_like(u)]
        tau_h_local = tau_o_local = None
        if heating_ok:
            tau_h_local = math.exp(float(log_params[param_index["heating"]]))
            columns.append(first_order_filter(u, step_s, tau_h_local))
        if outdoor_ok:
            tau_o_local = math.exp(float(log_params[param_index["outdoor"]]))
            columns.append(first_order_filter(to_g, step_s, tau_o_local))
        X = np.column_stack(columns)
        Xm = X[mask]
        coef, *_ = np.linalg.lstsq(Xm, target_masked, rcond=None)
        res = Xm @ coef - target_masked
        return float(np.dot(res, res)), coef, X, res, tau_h_local, tau_o_local

    def objective(log_params):
        return solve_for(ymask, log_params)[0]

    # recherche grossière sur maillage log, puis Powell
    best_sse = None
    best_x = None
    dims = len(param_bounds)
    if dims == 2:
        grid_h = np.linspace(param_bounds[0][0], param_bounds[0][1], 7)
        grid_o = np.linspace(param_bounds[1][0], param_bounds[1][1], 7)
        for lth in grid_h:
            for lto in grid_o:
                try:
                    sse = objective((lth, lto))
                except Exception:
                    continue
                if best_sse is None or sse < best_sse:
                    best_sse = sse
                    best_x = [float(lth), float(lto)]
    else:
        lo, hi = param_bounds[0]
        for val in np.linspace(lo, hi, 15):
            try:
                sse = objective((float(val),))
            except Exception:
                continue
            if best_sse is None or sse < best_sse:
                best_sse = sse
                best_x = [float(val)]
    if best_x is None:
        result["reasons"] = ["Impossible d'évaluer le modèle"]
        result["ready"] = False
        return result

    opt = minimize(
        objective,
        x0=best_x,
        method="Powell",
        bounds=param_bounds,
        options={"xtol": 1e-4, "ftol": 1e-5, "maxiter": 200},
    )
    p_opt = opt.x if np.all(np.isfinite(opt.x)) else np.asarray(best_x)
    sse, coef, X, res, tau_h, tau_o = solve_for(ymask, p_opt)
    offset = float(coef[0])
    cidx = 1
    kh = ko = None
    if heating_ok:
        kh = float(coef[cidx])
        cidx += 1
    if outdoor_ok:
        ko = float(coef[cidx])
        cidx += 1

    sst = float(np.sum((ymask - np.mean(ymask)) ** 2))
    r2 = 1.0 - sse / sst if sst > 0 else float("nan")
    rmse = math.sqrt(sse / max(1, int(mask.sum())))
    cond = float(np.linalg.cond(X[mask])) if mask.sum() > 0 else float("inf")
    fitted = X @ coef

    warnings = []
    if heating_ok and (
        abs(math.log(tau_h / th_min)) < 0.05 or abs(math.log(tau_h / th_max)) < 0.05
    ):
        warnings.append("tau_chauffage touche une borne")
    if outdoor_ok and (
        abs(math.log(tau_o / to_min)) < 0.05 or abs(math.log(tau_o / to_max)) < 0.05
    ):
        warnings.append("tau_extérieur touche une borne")

    # ------------------------------------------------------------------
    # Marges d'erreur par paramètre actif (bootstrap par blocs ou jacobien)
    # ------------------------------------------------------------------
    ci_by_param = {}
    for name in active:
        ci_by_param[name] = {
            "method": "indisponible",
            "bootstrap_n": 0,
            "margin_hours": float("nan"),
            "ci95_hours": [float("nan"), float("nan")],
        }

    def fill_local_ci():
        try:
            hstep = 1e-3
            def rvec(p):
                return solve_for(ymask, p)[3]
            cols = []
            for j in range(len(p_opt)):
                p1 = np.array(p_opt, dtype=float)
                p2 = np.array(p_opt, dtype=float)
                p1[j] += hstep
                p2[j] -= hstep
                cols.append((rvec(p1) - rvec(p2)) / (2 * hstep))
            J = np.column_stack(cols)
            dof = max(1, len(res) - (3 + len(p_opt)))
            sigma2 = float(np.dot(res, res)) / dof
            cov = sigma2 * np.linalg.inv(J.T @ J)
            se = np.sqrt(np.maximum(np.diag(cov), 0.0))
            for name in active:
                j = param_index[name]
                lo = math.exp(float(p_opt[j]) - 1.96 * float(se[j]))
                hi = math.exp(float(p_opt[j]) + 1.96 * float(se[j]))
                ci_by_param[name] = {
                    "method": "approximation locale (jacobien)",
                    "bootstrap_n": 0,
                    "margin_hours": (hi - lo) / 7200.0,
                    "ci95_hours": [lo / 3600.0, hi / 3600.0],
                }
        except Exception:
            pass

    n_boot = int(getattr(args, "bootstrap", 0) or 0)
    if n_boot > 0 and len(res) >= 10:
        block_s = float(getattr(args, "bootstrap_block", 1800.0) or 1800.0)
        block_len = max(2, int(round(block_s / step_s)))
        n_valid = len(res)
        if block_len > n_valid:
            block_len = n_valid
        n_blocks = int(math.ceil(n_valid / block_len))
        rng = np.random.default_rng(12345)
        boot_vals = {name: [] for name in active}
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
                    bounds=param_bounds,
                    options={"xtol": 1e-3, "ftol": 1e-4, "maxiter": 80},
                )
                if np.all(np.isfinite(opt_b.x)):
                    for name in active:
                        j = param_index[name]
                        boot_vals[name].append(math.exp(float(opt_b.x[j])))
            except Exception:
                pass
        min_ok = max(5, n_boot // 2)
        if all(len(boot_vals[name]) >= min_ok for name in active):
            method_txt = (f"bootstrap par blocs ({len(boot_vals[active[0]])} répliques, "
                          f"blocs {block_len * step_s / 60:.0f} min)")
            for name in active:
                arr = np.asarray(boot_vals[name])
                lo, hi = np.percentile(arr, [2.5, 97.5])
                ci_by_param[name] = {
                    "method": method_txt,
                    "bootstrap_n": len(boot_vals[name]),
                    "margin_hours": float(hi - lo) / 7200.0,
                    "ci95_hours": [float(lo) / 3600.0, float(hi) / 3600.0],
                }
        else:
            fill_local_ci()
    else:
        fill_local_ci()

    result.update({
        "ready": True,
        "reasons": [],
        "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "tau_heating_s": tau_h,
        "tau_heating_hours": (tau_h / 3600.0) if tau_h is not None else None,
        "tau_outdoor_s": tau_o,
        "tau_outdoor_hours": (tau_o / 3600.0) if tau_o is not None else None,
        "gain_heating_c_per_percent": kh,
        "gain_heating_fullscale_c": (kh * 100.0) if kh is not None else None,
        "gain_outdoor_c_per_c": ko,
        "offset_c": offset,
        "r2": r2,
        "rmse_c": rmse,
        "design_condition": cond,
        "warnings": warnings,
        "ci": ci_by_param,
        "tau_heating_margin_hours": (
            ci_by_param["heating"]["margin_hours"] if "heating" in ci_by_param else None
        ),
        "tau_heating_ci95_hours": (
            ci_by_param["heating"]["ci95_hours"] if "heating" in ci_by_param else None
        ),
        "tau_outdoor_margin_hours": (
            ci_by_param["outdoor"]["margin_hours"] if "outdoor" in ci_by_param else None
        ),
        "tau_outdoor_ci95_hours": (
            ci_by_param["outdoor"]["ci95_hours"] if "outdoor" in ci_by_param else None
        ),
        "ci_method": (
            ci_by_param[active[0]]["method"] if active else "indisponible"
        ),
    })
    return result


def analyze(args):
    result = compute_analysis(args)
    if not result.get("ready"):
        print("\n=== Estimation non réalisée ===")
        print(f"Base : {result.get('db')}")
        for reason in result.get("reasons", []):
            print(f"  - {reason}")
        return None

    db_path = Path(result["db"])
    heating_ok = "heating" in result.get("estimated", [])
    outdoor_ok = "outdoor" in result.get("estimated", [])
    tau_h = result.get("tau_heating_s")
    tau_o = result.get("tau_outdoor_s")
    kh = result.get("gain_heating_c_per_percent")
    ko = result.get("gain_outdoor_c_per_c")
    offset = result.get("offset_c")
    r2 = result.get("r2")
    rmse = result.get("rmse_c")
    cond = result.get("design_condition")

    if args.json:
        out = args.json.expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, ensure_ascii=False)
        print(f"[analyse] JSON écrit : {out}")

    if args.csv or args.plot:
        conn = sqlite3.connect(str(db_path))
        try:
            ts, tin, tout = load_samples(conn, args.hours)
            commands = load_commands(conn, args.boiler_id)
        finally:
            conn.close()
        grid, ti_g, to_g, u, mask = build_resampled(ts, tin, tout, commands, args)
        step_s = float(args.resample)
        fitted = np.full_like(ti_g, float(offset))
        if heating_ok and tau_h is not None:
            fitted = fitted + kh * first_order_filter(u, step_s, tau_h)
        if outdoor_ok and tau_o is not None:
            fitted = fitted + ko * first_order_filter(to_g, step_s, tau_o)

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
                title_parts = []
                if heating_ok:
                    title_parts.append(
                        f"tau_chauffage={tau_h/3600:.2f} h ± "
                        f"{result.get('tau_heating_margin_hours', float('nan')):.2f} h"
                    )
                if outdoor_ok:
                    title_parts.append(
                        f"tau_extérieur={tau_o/3600:.2f} h ± "
                        f"{result.get('tau_outdoor_margin_hours', float('nan')):.2f} h"
                    )
                title_parts.append(f"R²={r2:.4f} | RMSE={rmse:.2f} °C")
                ax1.set_title(" | ".join(title_parts))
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
          f"plage {result['setpoint_range']:.0f} %, modes {result.get('modes', [])}")
    print(f"Variation extérieure: {result['outdoor_range_c']:.2f} °C")
    print(f"Paramètres estimés  : {', '.join(result.get('estimated', []))}")

    if heating_ok:
        mh = result.get("tau_heating_margin_hours", float("nan"))
        cih = result.get("tau_heating_ci95_hours", [float("nan")] * 2)
        print(f"tau_chauffage       : {format_duration(tau_h)} ± {mh:.2f} h "
              f"(IC95 {cih[0]:.2f}–{cih[1]:.2f} h)")
    else:
        reasons = result.get("heating_reasons", [])
        print(f"tau_chauffage       : indisponible ({'; '.join(reasons)})")
    if outdoor_ok:
        mo = result.get("tau_outdoor_margin_hours", float("nan"))
        cio = result.get("tau_outdoor_ci95_hours", [float("nan")] * 2)
        print(f"tau_extérieur       : {format_duration(tau_o)} ± {mo:.2f} h "
              f"(IC95 {cio[0]:.2f}–{cio[1]:.2f} h)")
    else:
        reasons = result.get("outdoor_reasons", [])
        print(f"tau_extérieur       : indisponible ({'; '.join(reasons)})")
    print(f"Marge d'erreur      : {result.get('ci_method')}")
    if heating_ok:
        print(f"Gain chauffage Kh   : {kh:.4f} °C/%  ({kh * 100.0:.3f} °C pour 100 %)")
    if outdoor_ok:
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
