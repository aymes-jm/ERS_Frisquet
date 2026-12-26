#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GUI Tkinter de monitoring et d'estimation des constantes de temps.

Fonctions :
  - démarre / arrête la collecte (sous-processus monitor.py : SDR + MQTT) ;
  - affiche l'évolution des 3 paramètres : température intérieure, température
    extérieure et consigne de chauffage (0–100 %) ;
  - lance périodiquement l'estimation des constantes de temps (analyze.py) et
    affiche τ_chauffage et τ_extérieur avec leur marge d'erreur (IC 95 %).
    L'estimation n'est réalisée que lorsque les critères de disponibilité sont
    remplis (assez de points, de durée et de variations).

Utilisation :
    .venv/bin/python pc_monitor/gui.py
"""

from __future__ import annotations

import datetime as dt
import math
import queue
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import analyze  # noqa: E402

MONITOR_SCRIPT = HERE / "monitor.py"
DEFAULT_DB = analyze.DEFAULT_DB


MODE_COLORS = {
    0: "#f59e0b",   # ECO / réduit : orange
    3: "#dc2626",   # CONFORT : rouge
    4: "#2563eb",   # HORS GEL : bleu
}
MODE_LABELS = {0: "ECO", 3: "CONFORT", 4: "HORS GEL"}


def mode_color(mode_raw):
    try:
        return MODE_COLORS.get(int(mode_raw), "#7c3aed")
    except Exception:
        return "#7c3aed"


class PlotCanvas(tk.Canvas):
    """Graphique Tkinter : températures (°C, axe gauche) + consigne (%, axe droit)."""

    def __init__(self, master, **kwargs):
        super().__init__(master, background="white", highlightthickness=1,
                         highlightbackground="#cbd5e1", **kwargs)
        self.samples = []
        self.commands = []
        self.start_ts = None
        self.end_ts = None
        self.bind("<Configure>", lambda _evt: self.redraw())

    def set_data(self, samples, commands, start_ts, end_ts):
        self.samples = samples
        self.commands = commands
        self.start_ts = start_ts
        self.end_ts = end_ts
        self.redraw()

    def redraw(self):
        self.delete("all")
        w = max(100, self.winfo_width())
        h = max(100, self.winfo_height())
        if w < 200 or h < 150:
            return
        left, right, top, bottom = 62, 62, 54, 36
        pw = w - left - right
        ph = h - top - bottom
        if pw <= 10 or ph <= 10:
            return

        if not self.samples or self.start_ts is None or self.end_ts is None:
            self.create_text(w / 2, h / 2, text="En attente de données…",
                             fill="#64748b", font=("TkDefaultFont", 11))
            return

        start = float(self.start_ts)
        end = float(self.end_ts)
        if end <= start:
            end = start + 1.0

        temps = []
        for ts, tin, tout in self.samples:
            if tin is not None:
                temps.append(float(tin))
            if tout is not None:
                temps.append(float(tout))
        if temps:
            tmin, tmax = min(temps), max(temps)
            if tmax - tmin < 2.0:
                mid = (tmax + tmin) / 2.0
                tmin, tmax = mid - 1.0, mid + 1.0
            else:
                pad = 0.08 * (tmax - tmin)
                tmin -= pad
                tmax += pad
        else:
            tmin, tmax = 0.0, 30.0

        def x_of(ts):
            return left + (float(ts) - start) / (end - start) * pw

        def y_temp(v):
            return top + (tmax - float(v)) / (tmax - tmin) * ph

        def y_set(v):
            return top + (100.0 - float(v)) / 100.0 * ph

        # grille et graduations
        for g in range(5):
            y = top + g * ph / 4.0
            self.create_line(left, y, left + pw, y, fill="#e2e8f0")
            tv = tmax - g * (tmax - tmin) / 4.0
            self.create_text(left - 8, y, text=f"{tv:.1f}", anchor="e",
                             fill="#334155", font=("TkDefaultFont", 9))
            self.create_text(left + pw + 8, y, text=f"{100 - g * 25:.0f}",
                             anchor="w", fill="#334155",
                             font=("TkDefaultFont", 9))

        span_s = end - start
        if span_s > 36 * 3600:
            fmt = "%d/%m %H:%M"
        else:
            fmt = "%H:%M"
        for k in range(5):
            ts = start + k * span_s / 4.0
            x = left + k * pw / 4.0
            label = dt.datetime.fromtimestamp(ts).strftime(fmt)
            self.create_text(x, top + ph + 8, text=label, anchor="n",
                             fill="#334155", font=("TkDefaultFont", 9))

        self.create_rectangle(left, top, left + pw, top + ph, outline="#94a3b8")

        # températures : segments continus
        def draw_temp(index, color):
            pts = []
            for row in self.samples:
                ts = float(row[0])
                val = row[index]
                if val is None:
                    if len(pts) >= 2:
                        self.create_line(*pts, fill=color, width=2)
                    pts = []
                    continue
                pts.extend((x_of(ts), y_temp(val)))
            if len(pts) >= 2:
                self.create_line(*pts, fill=color, width=2)

        draw_temp(1, "#1f77b4")  # intérieur
        draw_temp(2, "#2ca02c")  # extérieur

        # consigne en escalier, colorée selon le mode actif
        ev = [c for c in self.commands if c["ts"] <= end]
        states = []
        for c in ev:
            state = (int(c.get("mode_raw", 0)), int(c["setpoint"]))
            if not states or state != states[-1][1]:
                states.append((float(c["ts"]), state))
        current = None
        first_ts = None
        for ts, state in states:
            if ts <= start:
                current = state
            else:
                first_ts = ts
                break
        if current is not None:
            x1 = left
        else:
            x1 = None
        for ts, state in states:
            if ts <= start:
                continue
            x = x_of(ts)
            if current is not None and x1 is not None:
                self.create_line(
                    x1, y_set(current[1]), x, y_set(current[1]),
                    fill=mode_color(current[0]), width=2, capstyle="projecting"
                )
                if state != current:
                    self.create_line(
                        x, y_set(current[1]), x, y_set(state[1]),
                        fill=mode_color(state[0]), width=2
                    )
            current = state
            x1 = x
        if current is not None:
            if x1 is None:
                x1 = x_of(first_ts) if first_ts is not None else left + pw
            self.create_line(
                x1, y_set(current[1]), left + pw, y_set(current[1]),
                fill=mode_color(current[0]), width=2, capstyle="projecting"
            )

        # légende : températures
        lx = left
        self.create_line(lx, 14, lx + 18, 14, fill="#1f77b4", width=2)
        self.create_text(lx + 23, 14, text="Intérieur", anchor="w",
                         fill="#334155", font=("TkDefaultFont", 9))
        lx += 95
        self.create_line(lx, 14, lx + 18, 14, fill="#2ca02c", width=2)
        self.create_text(lx + 23, 14, text="Extérieur", anchor="w",
                         fill="#334155", font=("TkDefaultFont", 9))
        lx += 95
        self.create_text(lx, 14, text="Consigne :", anchor="w",
                         fill="#334155", font=("TkDefaultFont", 9))
        lx += 68
        # légende : modes de la consigne
        for mode_val in (0, 3, 4):
            col = mode_color(mode_val)
            self.create_line(lx, 34, lx + 18, 34, fill=col, width=3)
            label = MODE_LABELS[mode_val]
            self.create_text(lx + 23, 34, text=label, anchor="w",
                             fill="#334155", font=("TkDefaultFont", 9))
            lx += 92


def _db_plot_data(db_path, window_label, collecting, boiler_id):
    """Lit SQLite et retourne (samples, commands, start, end, latest_sample, last_cmd)."""
    path = Path(db_path).expanduser()
    if not path.exists() or path.stat().st_size == 0:
        return [], [], None, None, None, None
    conn = sqlite3.connect(str(path), timeout=2.0)
    try:
        latest_ts = conn.execute("SELECT MAX(ts) FROM samples").fetchone()[0]
        if latest_ts is None:
            latest_ts = conn.execute("SELECT MAX(ts) FROM ers_frames").fetchone()[0]
        if latest_ts is None:
            return [], [], None, None, None, None
        now = time.time()
        end = now if collecting else float(latest_ts)
        if end < float(latest_ts):
            end = float(latest_ts)
        if window_label == "Tout":
            min_ts = conn.execute("SELECT MIN(ts) FROM samples").fetchone()[0]
            start = float(min_ts) if min_ts is not None else end - 12 * 3600.0
            if start > end:
                start = end - 3600.0
        else:
            hours = float(window_label.split()[0])
            start = end - hours * 3600.0
        rows = conn.execute(
            "SELECT ts, indoor_temp, outdoor_temp FROM samples "
            "WHERE ts >= ? AND ts <= ? ORDER BY ts",
            (start, end),
        ).fetchall()
        if len(rows) > 2000:
            step = int(math.ceil(len(rows) / 2000.0))
            rows = rows[::step]
        samples = [(float(r[0]), r[1], r[2]) for r in rows]
        commands = analyze.load_commands(conn, boiler_id)
        latest = conn.execute(
            "SELECT ts, indoor_temp, outdoor_temp FROM samples "
            "WHERE indoor_temp IS NOT NULL OR outdoor_temp IS NOT NULL "
            "ORDER BY ts DESC LIMIT 1"
        ).fetchone()
        latest_sample = (float(latest[0]), latest[1], latest[2]) if latest else None
        last_cmd = None
        for c in commands:
            if c["ts"] <= end:
                last_cmd = c
        return samples, commands, start, end, latest_sample, last_cmd
    finally:
        conn.close()


class MonitorGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("ERS Monitor PC — collecte et constantes de temps")
        self.root.geometry("1250x880")
        self.root.minsize(900, 650)
        self.proc = None
        self.stop_deadline = None
        self.last_proc_line = ""
        self.estimation_running = False
        self.est_queue = queue.Queue()
        self.last_est_result = None

        self.db_var = tk.StringVar(value=str(DEFAULT_DB))
        self.sdr_var = tk.BooleanVar(value=True)
        self.boiler_var = tk.StringVar(value="759F")
        self.sample_var = tk.StringVar(value="30")
        self.window_var = tk.StringVar(value="12 h")
        self.status_var = tk.StringVar(value="Collecte arrêtée")
        self.readout_var = tk.StringVar(value="—")
        self.log_var = tk.StringVar(value="")
        self.tau_h_var = tk.StringVar(value="τ chauffage : —")
        self.tau_o_var = tk.StringVar(value="τ extérieur : —")
        self.est_status_var = tk.StringVar(value="En attente de données…")
        self.est_details_var = tk.StringVar(value="")

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(500, self._refresh_data)
        self.root.after(800, self._auto_estimate_tick)
        self.root.after(300, self._poll_estimate_queue)

    def _build_ui(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        top = ttk.Frame(self.root, padding=(10, 8))
        top.pack(fill="x")

        row1 = ttk.Frame(top)
        row1.pack(fill="x")
        self.toggle_btn = ttk.Button(row1, text="Démarrer la collecte",
                                     command=self._toggle_collect)
        self.toggle_btn.pack(side="left")
        ttk.Button(row1, text="Réestimer maintenant",
                   command=lambda: self._start_estimation(manual=True)).pack(side="left", padx=(8, 0))
        ttk.Label(row1, textvariable=self.status_var,
                  font=("TkDefaultFont", 10, "bold")).pack(side="left", padx=(14, 0))
        ttk.Label(row1, textvariable=self.log_var, foreground="#64748b").pack(
            side="left", padx=(12, 0), fill="x", expand=True)

        row2 = ttk.Frame(top)
        row2.pack(fill="x", pady=(6, 0))
        ttk.Label(row2, text="Base SQLite :").pack(side="left")
        ttk.Entry(row2, textvariable=self.db_var, width=40).pack(side="left", padx=(4, 10))
        ttk.Checkbutton(row2, text="HackRF (SDR)", variable=self.sdr_var).pack(
            side="left", padx=(0, 10))
        ttk.Label(row2, text="ID chaudière :").pack(side="left")
        ttk.Entry(row2, textvariable=self.boiler_var, width=7).pack(side="left", padx=(4, 10))
        ttk.Label(row2, text="Échant. (s) :").pack(side="left")
        ttk.Entry(row2, textvariable=self.sample_var, width=5).pack(side="left", padx=(4, 10))
        ttk.Label(row2, text="Fenêtre :").pack(side="left")
        cb = ttk.Combobox(row2, textvariable=self.window_var, width=6, state="readonly",
                          values=("3 h", "6 h", "12 h", "24 h", "48 h", "Tout"))
        cb.pack(side="left", padx=(4, 0))
        cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_data())

        readout = ttk.Frame(self.root, padding=(10, 0, 10, 6))
        readout.pack(fill="x")
        ttk.Label(readout, textvariable=self.readout_var,
                  font=("TkDefaultFont", 11)).pack(side="left")

        self.plot = PlotCanvas(self.root, height=430)
        self.plot.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        est = ttk.LabelFrame(self.root, text="Estimation courante des constantes de temps",
                             padding=(10, 6))
        est.pack(fill="x", padx=10, pady=(0, 10))
        ttk.Label(est, textvariable=self.tau_h_var,
                  font=("TkDefaultFont", 13, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(est, textvariable=self.tau_o_var,
                  font=("TkDefaultFont", 13, "bold")).grid(row=1, column=0, sticky="w")
        ttk.Label(est, textvariable=self.est_status_var, foreground="#b45309",
                  wraplength=1120, justify="left").grid(
            row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Label(est, textvariable=self.est_details_var, foreground="#334155",
                  wraplength=1120, justify="left").grid(
            row=3, column=0, sticky="w", pady=(4, 0))

    # ------------------------------------------------------------------
    # Collecte (sous-processus monitor.py)
    # ------------------------------------------------------------------
    def _is_collecting(self):
        return self.proc is not None and self.proc.poll() is None

    def _read_process_output(self, proc):
        try:
            for line in proc.stdout:
                self.last_proc_line = line.rstrip()
        except Exception:
            pass

    def _start_collection(self):
        db_path = Path(self.db_var.get()).expanduser()
        try:
            sample_interval = float(self.sample_var.get())
            if sample_interval <= 0:
                raise ValueError
        except Exception:
            messagebox.showerror("Paramètre invalide", "L'intervalle d'échantillonnage doit être > 0.")
            return
        boiler = self.boiler_var.get().strip() or "759F"
        cmd = [
            sys.executable, str(MONITOR_SCRIPT),
            "--db", str(db_path),
            "--boiler-id", boiler,
            "--sample-interval", str(sample_interval),
            "--status-interval", "30",
        ]
        if not self.sdr_var.get():
            cmd.append("--no-sdr")
        try:
            self.proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1,
            )
        except Exception as exc:
            messagebox.showerror("Erreur lancement", f"Impossible de lancer la collecte :\n{exc}")
            return
        self.stop_deadline = None
        self.last_proc_line = ""
        self.toggle_btn.config(text="Arrêter la collecte")
        self.status_var.set("Collecte en cours")
        threading.Thread(target=self._read_process_output, args=(self.proc,), daemon=True).start()

    def _stop_collection(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.SIGINT)
            except Exception:
                try:
                    self.proc.terminate()
                except Exception:
                    pass
            self.stop_deadline = time.monotonic() + 5.0
            self.toggle_btn.config(text="Arrêt…", state="disabled")
            self.status_var.set("Arrêt de la collecte…")

    def _toggle_collect(self):
        if self._is_collecting():
            self._stop_collection()
        else:
            self._start_collection()

    def _update_process_state(self):
        if self.proc is None:
            return
        rc = self.proc.poll()
        if rc is not None:
            self.proc = None
            self.stop_deadline = None
            self.toggle_btn.config(text="Démarrer la collecte", state="normal")
            self.status_var.set("Collecte arrêtée")
            if self.last_proc_line:
                self.log_var.set(self.last_proc_line)
        elif self.stop_deadline is not None and time.monotonic() > self.stop_deadline:
            try:
                self.proc.terminate()
            except Exception:
                pass
            self.stop_deadline = time.monotonic() + 2.0
        else:
            if self.last_proc_line:
                self.log_var.set(self.last_proc_line[:150])

    # ------------------------------------------------------------------
    # Rafraîchissement du graphique et des valeurs courantes
    # ------------------------------------------------------------------
    def _refresh_data(self):
        self._update_process_state()
        try:
            collecting = self._is_collecting()
            boiler = self.boiler_var.get().strip() or "759F"
            samples, commands, start, end, latest, last_cmd = _db_plot_data(
                self.db_var.get(), self.window_var.get(), collecting, boiler
            )
            self.plot.set_data(samples, commands, start, end)
            if latest is not None:
                ts, tin, tout = latest
                tin_s = f"{tin:.2f} °C" if tin is not None else "--"
                tout_s = f"{tout:.2f} °C" if tout is not None else "--"
            else:
                tin_s = tout_s = "--"
            cmd_s = "aucune"
            if last_cmd is not None:
                tcmd = dt.datetime.fromtimestamp(last_cmd["ts"]).strftime("%H:%M:%S")
                cmd_s = (f"{last_cmd['mode_name']} {last_cmd['setpoint']} % "
                         f"({last_cmd['mode_raw']}) à {tcmd}")
            self.readout_var.set(
                f"Intérieur : {tin_s}   |   Extérieur : {tout_s}   |   "
                f"Dernière consigne : {cmd_s}"
            )
        except Exception as exc:
            self.readout_var.set(f"Lecture base impossible : {exc!r}")
        self.root.after(2000, self._refresh_data)

    # ------------------------------------------------------------------
    # Estimation périodique en arrière-plan
    # ------------------------------------------------------------------
    def _auto_estimate_tick(self):
        if not self.estimation_running:
            self._start_estimation(manual=False)
        self.root.after(30000, self._auto_estimate_tick)

    def _start_estimation(self, manual=False):
        if self.estimation_running:
            return
        db_path = Path(self.db_var.get()).expanduser()
        if not db_path.exists() or db_path.stat().st_size == 0:
            self._show_estimation({
                "ready": False,
                "reasons": ["base SQLite absente ou vide — démarrez la collecte"],
                "db": str(db_path),
            })
            return
        try:
            args = analyze.parse_args([])
        except SystemExit:
            return
        args.db = db_path
        args.boiler_id = self.boiler_var.get().strip() or "759F"
        args.hours = 0.0
        args.bootstrap = 30
        args.force = False
        self.estimation_running = True
        if manual:
            self.est_status_var.set("Estimation en cours…")
        else:
            self.est_status_var.set("Mise à jour de l'estimation…")
        threading.Thread(target=self._estimate_worker, args=(args,), daemon=True).start()

    def _estimate_worker(self, args):
        try:
            result = analyze.compute_analysis(args)
        except Exception as exc:
            result = {"ready": False, "reasons": [f"erreur d'analyse : {exc!r}"]}
        self.est_queue.put(result)

    def _poll_estimate_queue(self):
        try:
            while True:
                result = self.est_queue.get_nowait()
                self.estimation_running = False
                self.last_est_result = result
                self._show_estimation(result)
        except queue.Empty:
            pass
        self.root.after(300, self._poll_estimate_queue)

    def _show_estimation(self, result):
        if not result.get("ready"):
            self.tau_h_var.set("τ chauffage : —")
            self.tau_o_var.set("τ extérieur : —")
            reasons = result.get("reasons", [])
            lines = ["Estimation non réalisée (données ou variations insuffisantes) :"]
            for reason in reasons:
                lines.append(f"  • {reason}")
            stats = []
            if result.get("n_fit_points") is not None:
                stats.append(f"points valides={result['n_fit_points']}")
            if result.get("window_hours") is not None:
                stats.append(f"durée={result['window_hours']:.1f} h")
            if result.get("setpoint_changes") is not None:
                stats.append(f"changements consigne={result['setpoint_changes']}")
            if result.get("outdoor_range_c") is not None:
                stats.append(f"variation extérieure={result['outdoor_range_c']:.2f} °C")
            self.est_status_var.set("\n".join(lines))
            self.est_details_var.set(" | ".join(stats))
            return

        estimated = result.get("estimated", [])
        heating_ok = "heating" in estimated
        outdoor_ok = "outdoor" in estimated
        avail = result.get("availability", {})

        if heating_ok:
            tau_h = result["tau_heating_hours"]
            mh = result.get("tau_heating_margin_hours", float("nan"))
            cih = result.get("tau_heating_ci95_hours", [float("nan")] * 2)
            mh_s = f"± {mh:.2f} h" if isinstance(mh, (int, float)) and math.isfinite(mh) else "± ?"
            self.tau_h_var.set(f"τ chauffage : {tau_h:.2f} h  {mh_s}  "
                               f"(IC95 {cih[0]:.2f}–{cih[1]:.2f} h)")
        else:
            reasons = result.get("heating_reasons") or avail.get("heating", {}).get("reasons", [])
            self.tau_h_var.set("τ chauffage : indisponible — " + " ; ".join(reasons))

        if outdoor_ok:
            tau_o = result["tau_outdoor_hours"]
            mo = result.get("tau_outdoor_margin_hours", float("nan"))
            cio = result.get("tau_outdoor_ci95_hours", [float("nan")] * 2)
            mo_s = f"± {mo:.2f} h" if isinstance(mo, (int, float)) and math.isfinite(mo) else "± ?"
            self.tau_o_var.set(f"τ extérieur : {tau_o:.2f} h  {mo_s}  "
                               f"(IC95 {cio[0]:.2f}–{cio[1]:.2f} h)")
        else:
            reasons = result.get("outdoor_reasons") or avail.get("outdoor", {}).get("reasons", [])
            self.tau_o_var.set("τ extérieur : indisponible — " + " ; ".join(reasons))

        labels = []
        if heating_ok:
            labels.append("chauffage")
        if outdoor_ok:
            labels.append("extérieur")
        self.est_status_var.set("Estimation disponible : " + " + ".join(labels))
        gain_parts = []
        if heating_ok:
            gain_parts.append(
                f"Kh={result['gain_heating_c_per_percent']:.4f} °C/% "
                f"({result['gain_heating_fullscale_c']:.2f} °C/100 %)"
            )
        if outdoor_ok:
            gain_parts.append(f"Ko={result['gain_outdoor_c_per_c']:.4f} °C/°C")
        gain_parts.append(f"offset={result['offset_c']:.2f} °C")
        ci_parts = []
        for name, label in (("heating", "chauffage"), ("outdoor", "extérieur")):
            ci = result.get("ci", {}).get(name)
            if ci:
                ci_parts.append(f"{label}: {ci.get('method')}")
        details = [
            "Gains : " + ", ".join(gain_parts),
            f"Qualité : R²={result['r2']:.4f}, RMSE={result['rmse_c']:.3f} °C, "
            f"points={result['n_fit_points']}, "
            f"fenêtre={result['window_start_utc']} → {result['window_end_utc']}",
            "Marge : " + " | ".join(ci_parts) +
            f" | dernière estimation {result.get('generated_utc', '')}",
        ]
        if result.get("warnings"):
            details.append("Avertissements : " + " ; ".join(result["warnings"]))
        self.est_details_var.set("\n".join(details))

    def _on_close(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.SIGINT)
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.terminate()
                except Exception:
                    pass
        self.root.destroy()


def main():
    root = tk.Tk()
    MonitorGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
