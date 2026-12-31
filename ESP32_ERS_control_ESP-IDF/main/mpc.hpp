#pragma once

#include <string>
#include <vector>

constexpr int MAX_N_PRED = 48;
constexpr int MAX_N_CTRL = 24;
constexpr int MAX_DELAY = 24;

struct MPCParams {
    double dt_s = 600.0;
    int n_pred = 12;
    int n_ctrl = 6;
    int delay_samples = 0;
    double tau_heating_h = 2.0;
    double tau_outdoor_h = 18.0;
    double gain_heating = 0.35;
    double gain_outdoor = 0.65;
    double quantization_c = 0.1;
    double water_offset_c = 41.0;
    double water_gain = 1.9;
    double u_min = 0.0;
    double u_max = 100.0;
    double pred_weight_base = 1.35;
    double pred_weight_gain = 75.0;
    double cmd_weight_base = 0.80;
    double cmd_weight_gain = 0.075;
    double level_weight = 0.005;
};

class MPCController {
public:
    MPCParams p;

    int n_pred = 12;
    int n_ctrl = 6;
    int delay = 0;
    int delay_samples = 0;
    double tau_heating_h = 2.0;
    double tau_outdoor_h = 18.0;
    double gain_heating = 0.35;
    double gain_outdoor = 0.65;
    double quantization_c = 0.1;
    double water_offset_c = 41.0;
    double water_gain = 1.9;
    double u_min = 0.0;
    double u_max = 100.0;
    double pred_weight_base = 1.35;
    double pred_weight_gain = 75.0;
    double cmd_weight_base = 0.80;
    double cmd_weight_gain = 0.075;
    double level_weight = 0.005;

    std::string last_model = "full";
    double last_u = 0.0;
    double last_text_slope_c_per_h = 0.0;

    MPCController() { init(MPCParams()); }
    explicit MPCController(const MPCParams &params) { init(params); }
    // Returns empty string on success, error message otherwise.
    std::string init(const MPCParams &params);

    double quantize(double value) const;
    double effective_water_temp(double u_pct, double tint_c) const;
    // Returns false if u_pct < 0; tw output.
    bool water_from_pct(double u_pct, bool has_tint, double tint_c, double *tw_out) const;
    void reset_water_history(double twater0);
    void reset_observer();
    void reset_observer(double tint_c, bool has_text, double text_c);
    void record_water_command(double u_pct, double tint_before_c);

    // Compute command. If has_text == false, reduced model is used.
    // Returns false and writes error on invalid inputs.
    bool compute(double tint_meas_c, bool has_text, double text_meas_c,
                 double tint_ref_c, double u_max_pct, bool has_u_prev,
                 double u_prev, double text_slope_c_per_h,
                 double *u_out, std::string *model_out);

private:
    double ah = 0.0;
    double ao = 0.0;
    int total_pred = 12;
    std::vector<double> w_pred;
    std::vector<double> w_cmd;

    std::vector<double> water_history;
    std::vector<double> obs_delay_line;
    bool pending_observer_water_valid = false;
    double pending_observer_water = 0.0;
    double xh_only = 0.0;
    double xh_hat = 0.0;
    double xo_hat = 0.0;
    bool initialized = false;
    bool was_full = false;
    double _text_slope_step = 0.0;
    double _last_u_prev = 0.0;

    std::vector<double> delay_buffer(double xh0) const;
    std::vector<double> rollout_full(double xh0, double xo0, double text_value,
                                     const std::vector<double> &u_seq) const;
    std::vector<double> rollout_observer(double xh0, double disturbance,
                                         const std::vector<double> &u_seq) const;
    double cost(const std::vector<double> &u_seq, bool reduced, double xh0,
                double xo0_or_d, double text_value, double tint_ref,
                double u_prev) const;
    std::vector<double> optimize(bool reduced, double xh0, double xo0_or_d,
                                 double text_value, double tint_ref,
                                 double u_prev, double u_max_pct) const;
};
