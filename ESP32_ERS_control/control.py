# Régulateur prédictif (MPC) pour ESP32 / MicroPython
# ---------------------------------------------------
# Modèle thermique du local (réponses du premier ordre) :
#   dx_h/dt = (T_eau   - x_h) / tau_chauffage   (2 h par défaut)
#   dx_o/dt = (T_ext   - x_o) / tau_extérieur   (18 h par défaut)
#   T_int   = K_h * x_h + K_o * x_o
#
# La commande u (%) est reliée à la température d'eau par :
#   T_eau = (u + 41) / 1.9, avec plancher T_eau >= T_int
#   et u = 0 : chauffage arrêté, T_eau = T_int.
#
# Le contrôleur est autonome : pas de numpy/scipy. L'optimisation bornée
# 0 <= u <= u_max est une descente par coordonnées avec recherche par
# section dorée sur les sorties réellement commandables t+d .. t+d+Np-1.
#
# En cas de perte de Text, le régulateur bascule sur un modèle d'observation
# utilisant uniquement Tint : x_h est suivi par le modèle et la perturbation
# extérieure est estimée par d = Tint - K_h*x_h, maintenue constante sur
# l'horizon de prédiction.

import math

# Tailles maximales figées des horizons / buffers du contrôleur embarqué.
MAX_N_PRED = 48
MAX_N_CTRL = 24
MAX_DELAY = 24


class MPCController:
    def __init__(self, dt_s=600.0, n_pred=12, n_ctrl=6, delay_samples=0,
                 tau_heating_h=2.0, tau_outdoor_h=18.0,
                 gain_heating=0.35, gain_outdoor=0.65,
                 quantization_c=0.1,
                 water_offset_c=41.0, water_gain=1.9,
                 u_min=0.0, u_max=100.0,
                 pred_weight_base=1.35, pred_weight_gain=75.0,
                 cmd_weight_base=0.80, cmd_weight_gain=0.075,
                 level_weight=0.005):
        self.dt_s = float(dt_s)
        self.n_pred = int(n_pred)
        self.n_ctrl = int(n_ctrl)
        self.delay = int(delay_samples)
        self.delay_samples = self.delay
        self.tau_heating_h = float(tau_heating_h)
        self.tau_outdoor_h = float(tau_outdoor_h)
        self.gain_heating = float(gain_heating)
        self.gain_outdoor = float(gain_outdoor)
        self.quantization_c = float(quantization_c)
        self.water_offset_c = float(water_offset_c)
        self.water_gain = float(water_gain)
        self.u_min = float(u_min)
        self.u_max = float(u_max)
        self.pred_weight_base = float(pred_weight_base)
        self.pred_weight_gain = float(pred_weight_gain)
        self.cmd_weight_base = float(cmd_weight_base)
        self.cmd_weight_gain = float(cmd_weight_gain)
        self.level_weight = float(level_weight)

        if self.n_pred < 1 or self.n_pred > MAX_N_PRED:
            raise ValueError("n_pred hors bornes")
        if self.n_ctrl < 1 or self.n_ctrl > MAX_N_CTRL:
            raise ValueError("n_ctrl hors bornes")
        if self.n_ctrl > self.n_pred:
            raise ValueError("n_ctrl doit etre <= n_pred")
        if self.delay < 0 or self.delay > MAX_DELAY:
            raise ValueError("retard invalide")
        if self.gain_heating <= 0.0 or self.gain_outdoor < 0.0:
            raise ValueError("gains invalides")
        if self.tau_heating_h <= 0.0 or self.tau_outdoor_h <= 0.0:
            raise ValueError("constantes de temps invalides")
        if self.water_gain == 0.0:
            raise ValueError("water_gain invalide")
        if self.pred_weight_base <= 0 or self.cmd_weight_base <= 0:
            raise ValueError("bases de ponderation invalides")

        self.ah = math.exp(-self.dt_s / (self.tau_heating_h * 3600.0))
        self.ao = math.exp(-self.dt_s / (self.tau_outdoor_h * 3600.0))
        self.total_pred = self.delay + self.n_pred

        raw_pred = [self.pred_weight_base ** i for i in range(self.n_pred)]
        sp = sum(raw_pred)
        self.w_pred = [self.pred_weight_gain * x / sp for x in raw_pred]

        raw_cmd = [self.cmd_weight_base ** j for j in range(self.n_ctrl)]
        sc = sum(raw_cmd)
        self.w_cmd = [self.cmd_weight_gain * x / sc for x in raw_cmd]

        # Historique du retard de la température d'eau pour la prédiction MPC.
        self.water_history = [0.0] * self.delay
        # Ligne de retard + eau réellement appliquée pour l'observateur Tint seul.
        self.obs_delay_line = [0.0] * self.delay
        self.pending_observer_water = None
        self.xh_only = 0.0
        self.xh_hat = 0.0
        self.xo_hat = 0.0
        self.initialized = False
        self.was_full = False
        self.last_u = 0.0
        self.last_model = "full"
        self._text_slope_step = 0.0
        self.last_text_slope_c_per_h = 0.0

    # ------------------------------------------------------------------ modèle
    def quantize(self, value):
        q = self.quantization_c
        if q <= 0:
            return float(value)
        return round(float(value) / q) * q

    def effective_water_temp(self, u_pct, tint_c):
        if u_pct <= 1e-9:
            tw = float(tint_c)
        else:
            tw = (float(u_pct) + self.water_offset_c) / self.water_gain
        return max(tw, float(tint_c))

    def water_from_pct(self, u_pct, tint_c=None):
        """Conversion % -> Tchauffage pour le monitoring (plancher Tint)."""
        if u_pct is None or u_pct < 0:
            return None
        if u_pct <= 1e-9:
            if tint_c is None:
                return None
            return float(tint_c)
        tw = (float(u_pct) + self.water_offset_c) / self.water_gain
        if tint_c is not None:
            tw = max(tw, float(tint_c))
        return tw

    def reset_water_history(self, twater0):
        tw = float(twater0)
        self.water_history = [tw] * self.delay
        self.obs_delay_line = [tw] * self.delay
        self.pending_observer_water = None
        self.initialized = False
        self.was_full = False
        self.last_model = "full"

    def reset_observer(self, tint_c=None, text_c=None):
        """Réinitialise les états internes (changement de mode, reprise)."""
        if tint_c is None:
            self.initialized = False
            self.was_full = False
            return
        tint = self.quantize(tint_c)
        if text_c is not None:
            text = self.quantize(text_c)
            self.xo_hat = text
            self.xh_hat = (tint - self.gain_outdoor * text) / self.gain_heating
            self.xh_only = self.xh_hat
            self.was_full = True
        else:
            self.xh_only = tint
            self.xh_hat = tint
            self.xo_hat = tint
            self.was_full = False
        self.initialized = True

    def _delay_buffer(self, xh0):
        d = self.delay
        if d <= 0:
            return []
        buf = list(self.water_history)
        if len(buf) < d:
            fill = buf[0] if buf else float(xh0)
            buf = [fill] * (d - len(buf)) + buf
        return buf[-d:]

    def record_water_command(self, u_pct, tint_before_c):
        """À appeler après chaque commande envoyée : historique retard + obs."""
        u = float(u_pct)
        tw = self.effective_water_temp(u, tint_before_c)
        self.last_u = u
        d = self.delay
        if d > 0:
            self.water_history.append(tw)
            if len(self.water_history) > d:
                self.water_history.pop(0)
            used = self.obs_delay_line.pop(0)
            self.obs_delay_line.append(tw)
        else:
            used = tw
        self.pending_observer_water = used

    # ------------------------------------------------------------- prédiction
    def _rollout_full(self, xh0, xo0, text_value, u_seq):
        p_ah = self.ah
        p_ao = self.ao
        Kh = self.gain_heating
        Ko = self.gain_outdoor
        d = self.delay
        nc = self.n_ctrl
        total = self.total_pred
        buf = self._delay_buffer(xh0)
        xh = float(xh0)
        xo = float(xo0)
        pred = []
        slope_step = self._text_slope_step
        for i in range(total):
            uk = float(u_seq[i if i < nc else nc - 1])
            tint_now = Kh * xh + Ko * xo
            tw_eff = self.effective_water_temp(uk, tint_now)
            if d > 0:
                tw_used = buf.pop(0)
                buf.append(tw_eff)
            else:
                tw_used = tw_eff
            xh = p_ah * xh + (1.0 - p_ah) * tw_used
            text_i = float(text_value) + slope_step * i
            if text_i < -40.0:
                text_i = -40.0
            elif text_i > 80.0:
                text_i = 80.0
            xo = p_ao * xo + (1.0 - p_ao) * text_i
            if i >= d:
                pred.append(Kh * xh + Ko * xo)
        return pred

    def _rollout_observer(self, xh0, disturbance, u_seq):
        ah = self.ah
        Kh = self.gain_heating
        d = self.delay
        nc = self.n_ctrl
        total = self.total_pred
        buf = self._delay_buffer(xh0)
        xh = float(xh0)
        pred = []
        for i in range(total):
            uk = float(u_seq[i if i < nc else nc - 1])
            tint_now = Kh * xh + disturbance
            tw_eff = self.effective_water_temp(uk, tint_now)
            if d > 0:
                tw_used = buf.pop(0)
                buf.append(tw_eff)
            else:
                tw_used = tw_eff
            xh = ah * xh + (1.0 - ah) * tw_used
            if i >= d:
                pred.append(Kh * xh + disturbance)
        return pred

    def _cost(self, u_seq, reduced, xh0, xo0_or_d, text_value,
              tint_ref, u_prev):
        if reduced:
            pred = self._rollout_observer(xh0, xo0_or_d, u_seq)
        else:
            pred = self._rollout_full(xh0, xo0_or_d, text_value, u_seq)
        j = 0.0
        for i in range(self.n_pred):
            e = pred[i] - tint_ref
            j += self.w_pred[i] * e * e
        prev = u_prev
        for k in range(self.n_ctrl):
            uk = u_seq[k]
            du = uk - prev
            j += self.w_cmd[k] * (du * du + self.level_weight * uk * uk)
            prev = uk
        return j

    def _optimize(self, reduced, xh0, xo0_or_d, text_value, tint_ref,
                  u_prev, u_max_pct):
        lo = self.u_min
        hi = min(float(u_max_pct), 100.0)
        if hi < lo:
            hi = lo
        nc = self.n_ctrl

        # Quelques commandes constantes pour initialiser la recherche.
        best_j = None
        best_u = None
        step = (hi - lo) / 4.0
        seeds = [lo, lo + step, lo + 2.0 * step, lo + 3.0 * step, hi]
        up = min(max(float(u_prev), lo), hi)
        seeds.append(up)
        for cand in seeds:
            uu = [cand] * nc
            j = self._cost(uu, reduced, xh0, xo0_or_d, text_value,
                           tint_ref, u_prev)
            if best_j is None or j < best_j:
                best_j = j
                best_u = uu
        u = list(best_u)

        # Descente par coordonnées : section dorée + vérification des bornes.
        gr = (math.sqrt(5.0) - 1.0) / 2.0
        for _sweep in range(3):
            changed = False
            for idx in range(nc):
                old = u[idx]
                a = lo
                b = hi
                c = b - gr * (b - a)
                dd = a + gr * (b - a)
                u[idx] = c
                fc = self._cost(u, reduced, xh0, xo0_or_d, text_value,
                                tint_ref, u_prev)
                u[idx] = dd
                fd = self._cost(u, reduced, xh0, xo0_or_d, text_value,
                                tint_ref, u_prev)
                for _it in range(14):
                    if fc < fd:
                        b = dd
                        dd = c
                        fd = fc
                        c = b - gr * (b - a)
                        u[idx] = c
                        fc = self._cost(u, reduced, xh0, xo0_or_d,
                                        text_value, tint_ref, u_prev)
                    else:
                        a = c
                        c = dd
                        fc = fd
                        dd = a + gr * (b - a)
                        u[idx] = dd
                        fd = self._cost(u, reduced, xh0, xo0_or_d,
                                        text_value, tint_ref, u_prev)
                xbest = (a + b) / 2.0
                u[idx] = xbest
                fbest = self._cost(u, reduced, xh0, xo0_or_d, text_value,
                                   tint_ref, u_prev)
                for cand in (lo, hi, old):
                    u[idx] = cand
                    fcand = self._cost(u, reduced, xh0, xo0_or_d,
                                       text_value, tint_ref, u_prev)
                    if fcand < fbest:
                        fbest = fcand
                        xbest = cand
                u[idx] = xbest
                if abs(xbest - old) > 0.02:
                    changed = True
            if not changed:
                break
        return u

    # ------------------------------------------------------------------- API
    def compute(self, tint_meas_c, text_meas_c, tint_ref_c, u_max_pct,
                u_prev=None, text_slope_c_per_h=0.0):
        """Calcule la commande (%) à partir des mesures disponibles.

        tint_meas_c : température intérieure mesurée (°C)
        text_meas_c : température extérieure mesurée (°C), ou None si perdue
        tint_ref_c  : consigne de température intérieure (°C)
        u_max_pct   : commande maximale (%) paramétrable
        u_prev      : dernière commande appliquée (%), ou None
        text_slope_c_per_h : tendance linéaire passée de Text (°C/h)
        Retourne (u_pct_float, mode) avec mode = 'full' ou 'reduced'.
        """
        if u_prev is None:
            u_prev = self.last_u
        if u_prev is None:
            u_prev = 0.0

        tint = self.quantize(tint_meas_c)
        try:
            slope_c_h = float(text_slope_c_per_h)
            if slope_c_h != slope_c_h:
                slope_c_h = 0.0
        except Exception:
            slope_c_h = 0.0
        self.last_text_slope_c_per_h = slope_c_h
        self._text_slope_step = slope_c_h * (self.dt_s / 3600.0)

        # Avance l'observateur Tint-seul de l'intervalle écoulé.
        if self.initialized and self.pending_observer_water is not None:
            self.xh_only = (self.ah * self.xh_only +
                            (1.0 - self.ah) * self.pending_observer_water)
        self.pending_observer_water = None

        if text_meas_c is not None:
            text = self.quantize(text_meas_c)
            if (not self.initialized) or (not self.was_full):
                self.xo_hat = text
            else:
                self.xo_hat = (self.ao * self.xo_hat +
                               (1.0 - self.ao) * text)
            self.xh_hat = ((tint - self.gain_outdoor * self.xo_hat) /
                           self.gain_heating)
            self.xh_only = self.xh_hat
            self.initialized = True
            self.was_full = True
            self.last_model = "full"
            u = self._optimize(False, self.xh_hat, self.xo_hat, text,
                               float(tint_ref_c), float(u_prev),
                               float(u_max_pct))
        else:
            if not self.initialized:
                self.xh_only = tint
                self.xh_hat = tint
                self.xo_hat = tint
                self.initialized = True
            disturbance = tint - self.gain_heating * self.xh_only
            self.was_full = False
            self.last_model = "reduced"
            u = self._optimize(True, self.xh_only, disturbance, 0.0,
                               float(tint_ref_c), float(u_prev),
                               float(u_max_pct))
        self.last_u = float(u[0])
        return self.last_u, self.last_model
