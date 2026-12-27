#!/usr/bin/env python3
"""GUI Tkinter des simulations MPC du chauffage.

Présente les deux simulations empilées (gauche) et tous les paramètres
ajustables (droite). Les réponses ne sont recalculées qu'à l'appui du bouton
« Recalculer les réponses ».
"""

from __future__ import annotations

import math
import time
import tkinter as tk
from tkinter import ttk

try:
    import matplotlib
    matplotlib.use("TkAgg")
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    from matplotlib.figure import Figure
except ImportError as exc:  # pragma: no cover
    raise SystemExit(
        "matplotlib est requis pour la GUI (utiliser l'environnement virtuel, "
        "ex. : .venv/bin/python control_simulation/gui.py)\n"
        f"Détail : {exc}"
    )

try:
    from .mpc_simulation import Params, run_simulation
except ImportError:
    from mpc_simulation import Params, run_simulation


# ---------------------------------------------------------------------------
# Définition des champs éditables
# ---------------------------------------------------------------------------


def _field_specs():
    p = Params()
    return [
        ("Modèle thermique", [
            ("tau_heating_h", "Constante de temps chauffage", "h", "float", p.tau_heating_h),
            ("tau_outdoor_h", "Constante de temps extérieure", "h", "float", p.tau_outdoor_h),
            ("gain_heating", "Gain voie chauffage Kh", "", "float", p.gain_heating),
            ("gain_outdoor", "Gain voie extérieure Ko", "", "float", p.gain_outdoor),
            ("quantization_c", "Quantification des mesures", "°C", "float", p.quantization_c),
        ]),
        ("Échantillonnage et horizons", [
            ("dt_s", "Période d'échantillonnage", "s", "float", p.dt_s),
            ("n_pred", "Horizon prédiction commandable", "pas", "int", p.n_pred),
            ("n_ctrl", "Horizon de commande", "pas", "int", p.n_ctrl),
            ("delay_samples", "Retard système d", "pas", "int", p.delay_samples),
        ]),
        ("Actionneur et bornes", [
            ("water_offset_c", "Offset calibration eau", "°C", "float", p.water_offset_c),
            ("water_gain", "Gain calibration eau", "", "float", p.water_gain),
            ("u_min", "Commande minimale", "%", "float", p.u_min),
            ("u_max", "Commande maximale", "%", "float", p.u_max),
        ]),
        ("Pondérations MPC", [
            ("pred_weight_base", "Base exp. prédiction", "", "float", p.pred_weight_base),
            ("pred_weight_gain", "Gain poids prédiction", "", "float", p.pred_weight_gain),
            ("cmd_weight_base", "Base exp. commande", "", "float", p.cmd_weight_base),
            ("cmd_weight_gain", "Gain poids commande", "", "float", p.cmd_weight_gain),
            ("level_weight", "Poids relatif niveau u²", "", "float", p.level_weight),
        ]),
        ("Simulation 1", [
            ("sim1_tint0", "Tint initiale", "°C", "float", 16.0),
            ("sim1_text0", "Text initiale", "°C", "float", 5.0),
            ("sim1_text_ramp", "Pente Text", "°C/h", "float", 0.0),
            ("sim1_twater0", "Tchauffage initial", "°C", "float", 16.0),
            ("sim1_tint_ref", "Consigne Tint", "°C", "float", 18.0),
            ("sim1_duration_h", "Durée simulée", "h", "float", 12.0),
        ]),
        ("Simulation 2", [
            ("sim2_tint0", "Tint initiale", "°C", "float", 18.0),
            ("sim2_text0", "Text initiale", "°C", "float", 10.0),
            ("sim2_text_ramp", "Pente Text", "°C/h", "float", -2.0),
            ("sim2_twater0", "Tchauffage initial", "°C", "float", 18.0),
            ("sim2_tint_ref", "Consigne Tint", "°C", "float", 18.0),
            ("sim2_duration_h", "Durée simulée", "h", "float", 12.0),
        ]),
    ]


PARAM_KEYS = {
    "tau_heating_h", "tau_outdoor_h", "gain_heating", "gain_outdoor",
    "quantization_c", "dt_s", "n_pred", "n_ctrl", "delay_samples",
    "water_offset_c", "water_gain", "u_min", "u_max",
    "pred_weight_base", "pred_weight_gain", "cmd_weight_base",
    "cmd_weight_gain", "level_weight",
}


# ---------------------------------------------------------------------------
# Interface
# ---------------------------------------------------------------------------


class SimulationGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Simulation MPC chauffage Frisquet")
        self.root.geometry("1500x950")
        self.root.minsize(1100, 720)

        self.vars: dict[str, tk.StringVar] = {}
        self.field_meta: dict[str, tuple[str, str]] = {}
        self.last_results = None
        self._figure_legend = None

        self.root.columnconfigure(0, weight=1)
        self.root.columnconfigure(1, weight=0)
        self.root.rowconfigure(0, weight=1)

        self._build_left_plot()
        self._build_right_panel()
        self._init_fields()

        self.recalculate()

    # ------------------------------------------------------------------ plot
    def _build_left_plot(self):
        self.left_frame = ttk.Frame(self.root, padding=(8, 8, 4, 8))
        self.left_frame.grid(row=0, column=0, sticky="nsew")
        self.left_frame.columnconfigure(0, weight=1)
        self.left_frame.rowconfigure(0, weight=1)

        self.figure = Figure(figsize=(9.5, 8.5), dpi=100)
        self.ax1 = self.figure.add_subplot(2, 1, 1)
        self.ax2 = self.figure.add_subplot(2, 1, 2)
        self.ax1_right = self.ax1.twinx()
        self.ax2_right = self.ax2.twinx()

        self.canvas = FigureCanvasTkAgg(self.figure, master=self.left_frame)
        self.canvas_widget = self.canvas.get_tk_widget()
        self.canvas_widget.grid(row=0, column=0, sticky="nsew")

    # ------------------------------------------------------------- right panel
    def _build_right_panel(self):
        self.right_frame = ttk.Frame(self.root, width=450, padding=(4, 8, 8, 8))
        self.right_frame.grid(row=0, column=1, sticky="ns")
        self.right_frame.grid_propagate(False)
        self.right_frame.rowconfigure(0, weight=1)
        self.right_frame.columnconfigure(0, weight=1)

        self.scroll_canvas = tk.Canvas(self.right_frame, highlightthickness=0,
                                       width=430)
        self.scroll_canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar = ttk.Scrollbar(
            self.right_frame, orient="vertical", command=self.scroll_canvas.yview
        )
        self.scrollbar.grid(row=0, column=1, sticky="ns")
        self.scroll_canvas.configure(yscrollcommand=self.scrollbar.set)

        self.inner = ttk.Frame(self.scroll_canvas)
        self._inner_window = self.scroll_canvas.create_window(
            (0, 0), window=self.inner, anchor="nw"
        )
        self.inner.bind(
            "<Configure>",
            lambda _e: self.scroll_canvas.configure(
                scrollregion=self.scroll_canvas.bbox("all")
            ),
        )
        self.scroll_canvas.bind(
            "<Configure>",
            lambda e: self.scroll_canvas.itemconfigure(
                self._inner_window, width=e.width
            ),
        )
        for widget in (self.scroll_canvas, self.inner):
            widget.bind("<Button-4>", self._on_wheel)
            widget.bind("<Button-5>", self._on_wheel)
            widget.bind("<MouseWheel>", self._on_wheel)

        # Bouton et zone de statut fixes en bas du volet droit
        self.bottom_frame = ttk.Frame(self.right_frame, padding=(0, 8, 0, 0))
        self.bottom_frame.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.recalc_button = ttk.Button(
            self.bottom_frame, text="Recalculer les réponses",
            command=self.recalculate,
        )
        self.recalc_button.pack(fill="x", pady=(0, 6))

        self.status_var = tk.StringVar(value="")
        self.status_label = ttk.Label(
            self.bottom_frame, textvariable=self.status_var,
            wraplength=420, justify="left",
        )
        self.status_label.pack(fill="x")

    def _on_wheel(self, event):
        if event.num == 4:
            delta = -1
        elif event.num == 5:
            delta = 1
        elif event.delta:
            delta = -1 if event.delta > 0 else 1
        else:
            return
        self.scroll_canvas.yview_scroll(delta * 3, "units")

    def _init_fields(self):
        for section, specs in _field_specs():
            frame = ttk.LabelFrame(self.inner, text=section, padding=(6, 4))
            frame.pack(fill="x", padx=4, pady=(0, 8))
            frame.columnconfigure(0, weight=1)
            for row, (key, label, unit, kind, default) in enumerate(specs):
                if kind == "int":
                    raw_default = str(int(default))
                else:
                    raw_default = f"{float(default):g}"
                var = tk.StringVar(value=raw_default)
                self.vars[key] = var
                self.field_meta[key] = (label, kind)

                ttk.Label(frame, text=label).grid(
                    row=row, column=0, sticky="w", padx=(2, 8), pady=2
                )
                entry = ttk.Entry(frame, textvariable=var, width=13,
                                  justify="right")
                entry.grid(row=row, column=1, sticky="ew", pady=2)
                ttk.Label(frame, text=unit, width=6).grid(
                    row=row, column=2, sticky="w", padx=(4, 0), pady=2
                )

    # --------------------------------------------------------------- inputs
    def _read_value(self, key: str):
        label, kind = self.field_meta[key]
        raw = self.vars[key].get().strip().replace(",", ".")
        if not raw:
            raise ValueError(f"« {label} » est vide")
        try:
            value = float(raw)
        except ValueError:
            raise ValueError(f"« {label} » : nombre attendu (reçu {raw!r})")
        if not math.isfinite(value):
            raise ValueError(f"« {label} » : valeur non finie")
        if kind == "int":
            if not float(value).is_integer():
                raise ValueError(f"« {label} » : entier attendu")
            return int(round(value))
        return value

    def _read_inputs(self):
        vals = {key: self._read_value(key) for key in self.vars}

        # Validations simples
        if vals["tau_heating_h"] <= 0 or vals["tau_outdoor_h"] <= 0:
            raise ValueError("les constantes de temps doivent être > 0")
        if vals["gain_heating"] <= 0 or vals["gain_outdoor"] <= 0:
            raise ValueError("les gains doivent être > 0")
        if vals["quantization_c"] < 0:
            raise ValueError("la quantification doit être ≥ 0")
        if vals["dt_s"] <= 0:
            raise ValueError("la période d'échantillonnage doit être > 0")
        if vals["n_pred"] < 1 or vals["n_ctrl"] < 1:
            raise ValueError("n_pred et n_ctrl doivent être ≥ 1 pas")
        if vals["n_ctrl"] > vals["n_pred"]:
            raise ValueError(
                "l'horizon de commande doit être ≤ à l'horizon de prédiction commandable"
            )
        if vals["delay_samples"] < 0:
            raise ValueError("le retard de réponse doit être ≥ 0 échantillon")
        if vals["water_gain"] <= 0:
            raise ValueError("le gain de calibration eau doit être > 0")
        if vals["u_min"] >= vals["u_max"]:
            raise ValueError("u_min doit être strictement inférieur à u_max")
        if vals["pred_weight_base"] <= 0 or vals["cmd_weight_base"] <= 0:
            raise ValueError("les bases des pondérations doivent être > 0")
        if vals["pred_weight_gain"] < 0 or vals["cmd_weight_gain"] < 0:
            raise ValueError("les gains de pondération doivent être ≥ 0")
        if vals["level_weight"] < 0:
            raise ValueError("le poids relatif du niveau u² doit être ≥ 0")
        for idx in (1, 2):
            if vals[f"sim{idx}_duration_h"] <= 0:
                raise ValueError(f"la durée de la simulation {idx} doit être > 0")
        return vals

    # --------------------------------------------------------------- compute
    def recalculate(self):
        try:
            vals = self._read_inputs()
        except ValueError as exc:
            self._set_status(f"Paramètres invalides : {exc}", error=True)
            return

        params_kwargs = {k: vals[k] for k in PARAM_KEYS}
        params = Params(**params_kwargs)

        t0 = time.perf_counter()
        self._set_status("Calcul en cours…", error=False)
        self.root.update_idletasks()

        name1 = self._scenario_name(1, vals)
        name2 = self._scenario_name(2, vals)
        try:
            sim1 = run_simulation(
                params,
                name=name1,
                tint0=vals["sim1_tint0"],
                text0=vals["sim1_text0"],
                twater0=vals["sim1_twater0"],
                duration_h=vals["sim1_duration_h"],
                tint_ref=vals["sim1_tint_ref"],
                outdoor_fn=(
                    lambda th, t0=vals["sim1_text0"],
                    ramp=vals["sim1_text_ramp"]: t0 + ramp * th
                ),
            )
            sim2 = run_simulation(
                params,
                name=name2,
                tint0=vals["sim2_tint0"],
                text0=vals["sim2_text0"],
                twater0=vals["sim2_twater0"],
                duration_h=vals["sim2_duration_h"],
                tint_ref=vals["sim2_tint_ref"],
                outdoor_fn=(
                    lambda th, t0=vals["sim2_text0"],
                    ramp=vals["sim2_text_ramp"]: t0 + ramp * th
                ),
            )
        except Exception as exc:
            self._set_status(f"Erreur de simulation : {exc}", error=True)
            return

        self.last_results = (sim1, sim2)
        self._draw_results(sim1, sim2)
        elapsed = time.perf_counter() - t0
        m1, m2 = sim1["metrics"], sim2["metrics"]
        self._set_status(
            f"Réponses recalculées en {elapsed:.2f} s\n"
            f"Sim 1 : Tint finale {m1['tint_final_c']:.2f} °C, "
            f"u max {m1['u_max_pct']:.1f} %\n"
            f"Sim 2 : Tint finale {m2['tint_final_c']:.2f} °C, "
            f"u max {m2['u_max_pct']:.1f} %, "
            f"dépassement {m2['depassement_c']:.2f} °C",
            error=False,
        )

    def _scenario_name(self, idx: int, vals: dict) -> str:
        tint0 = vals[f"sim{idx}_tint0"]
        text0 = vals[f"sim{idx}_text0"]
        ramp = vals[f"sim{idx}_text_ramp"]
        ref = vals[f"sim{idx}_tint_ref"]
        dur = vals[f"sim{idx}_duration_h"]
        base = f"Simulation {idx} — Tint {tint0:g}→{ref:g} °C"
        if abs(ramp) < 1e-12:
            ext = f"Text = {text0:g} °C"
        else:
            sign = "+" if ramp > 0 else "−"
            ext = f"Text = {text0:g} {sign} {abs(ramp):g} t °C"
        return f"{base}, {ext} ({dur:g} h)"

    def _set_status(self, message: str, error: bool = False):
        self.status_var.set(message)
        try:
            self.status_label.configure(
                foreground="#b91c1c" if error else ""
            )
        except tk.TclError:
            pass

    # ----------------------------------------------------------------- plot
    @staticmethod
    def _draw_axis(ax, ax_right, res):
        ax.clear()
        ax_right.clear()
        # clear() réinitialise la position du label de l'axe twinx à gauche
        ax_right.yaxis.set_label_position("right")
        ax_right.yaxis.set_ticks_position("right")
        t = res["time_h"]
        p = res["params"]
        q = p.get("quantization_c", 0.1)
        q_label = f"{q:g} °C" if q else "brute"

        ax.step(t, res["tint_meas"], where="post", color="#1f77b4", lw=2,
                label=f"Tint mesurée ({q_label})")
        ax.step(t, res["text_meas"], where="post", color="#2ca02c", lw=1.8,
                label=f"Text mesurée ({q_label})")
        ax.step(t, res["twater_cmd"], where="post", color="#d62728", lw=1.8,
                label="Tchauffage (°C)")
        ax.plot([t[0]], [res["twater0"]], marker="o", ms=5, color="#d62728",
                markerfacecolor="white", linestyle="none",
                label="Tchauffage initial (t=0)")
        ax.axhline(res["tint_ref"], color="#1f77b4", ls="--", lw=1,
                   alpha=0.6, label=f"Consigne Tint = {res['tint_ref']:g} °C")
        ax.set_xlabel("Temps (h)")
        ax.set_ylabel("Température (°C)")
        ax.grid(True, alpha=0.3)
        ax.set_xlim(t[0], t[-1])
        ax.set_title(res["name"], fontsize=10)

        ax_right.step(t, res["u_pct"], where="post", color="#7c3aed",
                      lw=1.6, alpha=0.85, label="Commande (%)")
        ax_right.set_ylabel("Commande (%)")
        ax_right.set_ylim(-2, 102)

    def _draw_results(self, sim1, sim2):
        self._draw_axis(self.ax1, self.ax1_right, sim1)
        self._draw_axis(self.ax2, self.ax2_right, sim2)

        if self._figure_legend is not None:
            try:
                self._figure_legend.remove()
            except Exception:
                pass
        handles1, labels1 = self.ax1.get_legend_handles_labels()
        handles2, labels2 = self.ax1_right.get_legend_handles_labels()
        self._figure_legend = self.figure.legend(
            handles1 + handles2, labels1 + labels2,
            loc="lower center", bbox_to_anchor=(0.5, 0.005),
            ncol=4, fontsize=8, frameon=True,
        )
        self.figure.subplots_adjust(
            left=0.09, right=0.9, top=0.95, bottom=0.13, hspace=0.42
        )
        self.canvas.draw_idle()


def main():
    root = tk.Tk()
    SimulationGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
