#include "mpc.hpp"

#include <algorithm>
#include <cmath>

std::string MPCController::init(const MPCParams &params) {
    p = params;
    n_pred = params.n_pred;
    n_ctrl = params.n_ctrl;
    delay = params.delay_samples;
    delay_samples = delay;
    tau_heating_h = params.tau_heating_h;
    tau_outdoor_h = params.tau_outdoor_h;
    gain_heating = params.gain_heating;
    gain_outdoor = params.gain_outdoor;
    quantization_c = params.quantization_c;
    water_offset_c = params.water_offset_c;
    water_gain = params.water_gain;
    u_min = params.u_min;
    u_max = params.u_max;
    pred_weight_base = params.pred_weight_base;
    pred_weight_gain = params.pred_weight_gain;
    cmd_weight_base = params.cmd_weight_base;
    cmd_weight_gain = params.cmd_weight_gain;
    level_weight = params.level_weight;

    if (n_pred < 1 || n_pred > MAX_N_PRED) return "n_pred hors bornes";
    if (n_ctrl < 1 || n_ctrl > MAX_N_CTRL) return "n_ctrl hors bornes";
    if (n_ctrl > n_pred) return "n_ctrl doit etre <= n_pred";
    if (delay < 0 || delay > MAX_DELAY) return "retard invalide";
    if (gain_heating <= 0.0 || gain_outdoor < 0.0) return "gains invalides";
    if (tau_heating_h <= 0.0 || tau_outdoor_h <= 0.0) return "constantes de temps invalides";
    if (water_gain == 0.0) return "water_gain invalide";
    if (pred_weight_base <= 0 || cmd_weight_base <= 0) return "bases de ponderation invalides";

    ah = std::exp(-params.dt_s / (tau_heating_h * 3600.0));
    ao = std::exp(-params.dt_s / (tau_outdoor_h * 3600.0));
    total_pred = delay + n_pred;

    std::vector<double> raw_pred;
    double sp = 0.0;
    for (int i = 0; i < n_pred; ++i) {
        double v = std::pow(pred_weight_base, (double)i);
        raw_pred.push_back(v);
        sp += v;
    }
    w_pred.clear();
    for (int i = 0; i < n_pred; ++i) w_pred.push_back(pred_weight_gain * raw_pred[i] / sp);

    std::vector<double> raw_cmd;
    double sc = 0.0;
    for (int j = 0; j < n_ctrl; ++j) {
        double v = std::pow(cmd_weight_base, (double)j);
        raw_cmd.push_back(v);
        sc += v;
    }
    w_cmd.clear();
    for (int j = 0; j < n_ctrl; ++j) w_cmd.push_back(cmd_weight_gain * raw_cmd[j] / sc);

    water_history.assign(delay, 0.0);
    obs_delay_line.assign(delay, 0.0);
    pending_observer_water_valid = false;
    pending_observer_water = 0.0;
    xh_only = 0.0;
    xh_hat = 0.0;
    xo_hat = 0.0;
    initialized = false;
    was_full = false;
    last_u = 0.0;
    last_model = "full";
    _text_slope_step = 0.0;
    last_text_slope_c_per_h = 0.0;
    return "";
}

double MPCController::quantize(double value) const {
    double q = quantization_c;
    if (q <= 0.0) return value;
    return std::round(value / q) * q;
}

double MPCController::effective_water_temp(double u_pct, double tint_c) const {
    double tw;
    if (u_pct <= 1e-9) {
        tw = tint_c;
    } else {
        tw = (u_pct + water_offset_c) / water_gain;
    }
    return std::max(tw, tint_c);
}

bool MPCController::water_from_pct(double u_pct, bool has_tint, double tint_c,
                                   double *tw_out) const {
    if (u_pct < 0.0) return false;
    if (u_pct <= 1e-9) {
        if (!has_tint) return false;
        *tw_out = tint_c;
        return true;
    }
    double tw = (u_pct + water_offset_c) / water_gain;
    if (has_tint) tw = std::max(tw, tint_c);
    *tw_out = tw;
    return true;
}

void MPCController::reset_water_history(double twater0) {
    water_history.assign(delay, twater0);
    obs_delay_line.assign(delay, twater0);
    pending_observer_water_valid = false;
    initialized = false;
    was_full = false;
    last_model = "full";
}

void MPCController::reset_observer() {
    initialized = false;
    was_full = false;
}

void MPCController::reset_observer(double tint_c, bool has_text, double text_c) {
    double tint = quantize(tint_c);
    if (has_text) {
        double text = quantize(text_c);
        xo_hat = text;
        xh_hat = (tint - gain_outdoor * text) / gain_heating;
        xh_only = xh_hat;
        was_full = true;
    } else {
        xh_only = tint;
        xh_hat = tint;
        xo_hat = tint;
        was_full = false;
    }
    initialized = true;
}

void MPCController::record_water_command(double u_pct, double tint_before_c) {
    double u = u_pct;
    double tw = effective_water_temp(u, tint_before_c);
    last_u = u;
    int d = delay;
    double used = tw;
    if (d > 0) {
        water_history.push_back(tw);
        if ((int)water_history.size() > d) water_history.erase(water_history.begin());
        used = obs_delay_line.front();
        obs_delay_line.erase(obs_delay_line.begin());
        obs_delay_line.push_back(tw);
    }
    pending_observer_water = used;
    pending_observer_water_valid = true;
}

std::vector<double> MPCController::delay_buffer(double xh0) const {
    int d = delay;
    if (d <= 0) return {};
    std::vector<double> buf = water_history;
    if ((int)buf.size() < d) {
        double fill = buf.empty() ? xh0 : buf[0];
        buf.insert(buf.begin(), d - (int)buf.size(), fill);
    }
    if ((int)buf.size() > d) {
        buf.erase(buf.begin(), buf.end() - d);
    }
    return buf;
}

std::vector<double> MPCController::rollout_full(double xh0, double xo0,
                                                double text_value,
                                                const std::vector<double> &u_seq) const {
    double p_ah = ah;
    double p_ao = ao;
    double Kh = gain_heating;
    double Ko = gain_outdoor;
    int d = delay;
    int nc = n_ctrl;
    std::vector<double> buf = delay_buffer(xh0);
    double xh = xh0;
    double xo = xo0;
    std::vector<double> pred;
    pred.reserve(n_pred);
    double slope_step = _text_slope_step;
    for (int i = 0; i < total_pred; ++i) {
        double uk = u_seq[i < nc ? i : nc - 1];
        double tint_now = Kh * xh + Ko * xo;
        double tw_eff = effective_water_temp(uk, tint_now);
        double tw_used;
        if (d > 0) {
            tw_used = buf.front();
            buf.erase(buf.begin());
            buf.push_back(tw_eff);
        } else {
            tw_used = tw_eff;
        }
        xh = p_ah * xh + (1.0 - p_ah) * tw_used;
        double text_i = text_value + slope_step * i;
        if (text_i < -40.0) text_i = -40.0;
        else if (text_i > 80.0) text_i = 80.0;
        xo = p_ao * xo + (1.0 - p_ao) * text_i;
        if (i >= d) pred.push_back(Kh * xh + Ko * xo);
    }
    return pred;
}

std::vector<double> MPCController::rollout_observer(double xh0, double disturbance,
                                                    const std::vector<double> &u_seq) const {
    double p_ah = ah;
    double Kh = gain_heating;
    int d = delay;
    int nc = n_ctrl;
    std::vector<double> buf = delay_buffer(xh0);
    double xh = xh0;
    std::vector<double> pred;
    pred.reserve(n_pred);
    for (int i = 0; i < total_pred; ++i) {
        double uk = u_seq[i < nc ? i : nc - 1];
        double tint_now = Kh * xh + disturbance;
        double tw_eff = effective_water_temp(uk, tint_now);
        double tw_used;
        if (d > 0) {
            tw_used = buf.front();
            buf.erase(buf.begin());
            buf.push_back(tw_eff);
        } else {
            tw_used = tw_eff;
        }
        xh = p_ah * xh + (1.0 - p_ah) * tw_used;
        if (i >= d) pred.push_back(Kh * xh + disturbance);
    }
    return pred;
}

double MPCController::cost(const std::vector<double> &u_seq, bool reduced,
                           double xh0, double xo0_or_d, double text_value,
                           double tint_ref, double u_prev) const {
    std::vector<double> pred = reduced
        ? rollout_observer(xh0, xo0_or_d, u_seq)
        : rollout_full(xh0, xo0_or_d, text_value, u_seq);
    double j = 0.0;
    for (int i = 0; i < n_pred; ++i) {
        double e = pred[i] - tint_ref;
        j += w_pred[i] * e * e;
    }
    double prev = u_prev;
    for (int k = 0; k < n_ctrl; ++k) {
        double uk = u_seq[k];
        double du = uk - prev;
        j += w_cmd[k] * (du * du + level_weight * uk * uk);
        prev = uk;
    }
    return j;
}

std::vector<double> MPCController::optimize(bool reduced, double xh0,
                                            double xo0_or_d, double text_value,
                                            double tint_ref, double u_prev,
                                            double u_max_pct) const {
    double lo = u_min;
    double hi = std::min(u_max_pct, 100.0);
    if (hi < lo) hi = lo;
    int nc = n_ctrl;

    bool have_best = false;
    double best_j = 0.0;
    std::vector<double> best_u(nc, lo);
    double step = (hi - lo) / 4.0;
    std::vector<double> seeds = {lo, lo + step, lo + 2.0 * step, lo + 3.0 * step, hi};
    double up = std::min(std::max(u_prev, lo), hi);
    seeds.push_back(up);
    for (double cand : seeds) {
        std::vector<double> uu(nc, cand);
        double j = cost(uu, reduced, xh0, xo0_or_d, text_value, tint_ref, u_prev);
        if (!have_best || j < best_j) {
            have_best = true;
            best_j = j;
            best_u = uu;
        }
    }
    std::vector<double> u = best_u;

    const double gr = (std::sqrt(5.0) - 1.0) / 2.0;
    for (int _sweep = 0; _sweep < 3; ++_sweep) {
        bool changed = false;
        for (int idx = 0; idx < nc; ++idx) {
            double old = u[idx];
            double a = lo;
            double b = hi;
            double c = b - gr * (b - a);
            double dd = a + gr * (b - a);
            u[idx] = c;
            double fc = cost(u, reduced, xh0, xo0_or_d, text_value, tint_ref, u_prev);
            u[idx] = dd;
            double fd = cost(u, reduced, xh0, xo0_or_d, text_value, tint_ref, u_prev);
            for (int _it = 0; _it < 14; ++_it) {
                if (fc < fd) {
                    b = dd;
                    dd = c;
                    fd = fc;
                    c = b - gr * (b - a);
                    u[idx] = c;
                    fc = cost(u, reduced, xh0, xo0_or_d, text_value, tint_ref, u_prev);
                } else {
                    a = c;
                    c = dd;
                    fc = fd;
                    dd = a + gr * (b - a);
                    u[idx] = dd;
                    fd = cost(u, reduced, xh0, xo0_or_d, text_value, tint_ref, u_prev);
                }
            }
            double xbest = (a + b) / 2.0;
            u[idx] = xbest;
            double fbest = cost(u, reduced, xh0, xo0_or_d, text_value, tint_ref, u_prev);
            double cands[3] = {lo, hi, old};
            for (double cand : cands) {
                u[idx] = cand;
                double fcand = cost(u, reduced, xh0, xo0_or_d, text_value, tint_ref, u_prev);
                if (fcand < fbest) {
                    fbest = fcand;
                    xbest = cand;
                }
            }
            u[idx] = xbest;
            if (std::fabs(xbest - old) > 0.02) changed = true;
        }
        if (!changed) break;
    }
    return u;
}

bool MPCController::compute(double tint_meas_c, bool has_text, double text_meas_c,
                            double tint_ref_c, double u_max_pct, bool has_u_prev,
                            double u_prev, double text_slope_c_per_h,
                            double *u_out, std::string *model_out) {
    if (!has_u_prev) u_prev = last_u;
    double tint = quantize(tint_meas_c);
    double slope_c_h = text_slope_c_per_h;
    if (!std::isfinite(slope_c_h)) slope_c_h = 0.0;
    last_text_slope_c_per_h = slope_c_h;
    _text_slope_step = slope_c_h * (p.dt_s / 3600.0);

    if (initialized && pending_observer_water_valid) {
        xh_only = ah * xh_only + (1.0 - ah) * pending_observer_water;
    }
    pending_observer_water_valid = false;

    std::vector<double> u;
    if (has_text) {
        double text = quantize(text_meas_c);
        if (!initialized || !was_full) {
            xo_hat = text;
        } else {
            xo_hat = ao * xo_hat + (1.0 - ao) * text;
        }
        xh_hat = (tint - gain_outdoor * xo_hat) / gain_heating;
        xh_only = xh_hat;
        initialized = true;
        was_full = true;
        last_model = "full";
        u = optimize(false, xh_hat, xo_hat, text, tint_ref_c, u_prev, u_max_pct);
    } else {
        if (!initialized) {
            xh_only = tint;
            xh_hat = tint;
            xo_hat = tint;
            initialized = true;
        }
        double disturbance = tint - gain_heating * xh_only;
        was_full = false;
        last_model = "reduced";
        u = optimize(true, xh_only, disturbance, 0.0, tint_ref_c, u_prev, u_max_pct);
    }
    last_u = u[0];
    if (u_out) *u_out = last_u;
    if (model_out) *model_out = last_model;
    return true;
}
