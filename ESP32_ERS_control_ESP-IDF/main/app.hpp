#pragma once

#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include "mpc.hpp"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

constexpr int HTTP_PORT = 80;
#if CONFIG_ERS_QEMU_TEST
constexpr const char *MQTT_HOST = "10.0.2.2";
constexpr int MQTT_PORT = 1883;
#else
constexpr const char *MQTT_HOST = "192.168.1.7";
constexpr int MQTT_PORT = 1883;
#endif
constexpr const char *MQTT_TOPIC = "tele/LAMPESALON/SENSOR";
constexpr const char *MQTT_TOPIC_WIND = "tele/WIND/SENSOR";
constexpr const char *MQTT_CLIENT_ID = "frisquet-ers-control";
constexpr int MQTT_KEEPALIVE = 60;
constexpr int64_t MQTT_RECONNECT_MS = 5000;
constexpr int64_t MQTT_PING_MS = 20000;

constexpr int64_t HISTORY_WINDOW_MS = 3LL * 3600 * 1000;
constexpr int64_t HISTORY_SAMPLE_MS = 30000;
constexpr int HISTORY_MAX_SAMPLES = (int)(HISTORY_WINDOW_MS / HISTORY_SAMPLE_MS) + 2;
constexpr int HISTORY_CHUNK = 120;
constexpr int16_t TEMP_SENTINEL = -32768;
constexpr int16_t CMD_SENTINEL = -32768;

constexpr int64_t INDOOR_STALE_MS = 3LL * 60 * 1000;
constexpr int64_t OUTDOOR_STALE_MS = 5LL * 60 * 1000;
constexpr int64_t CONTROL_PERIOD_MS = 10LL * 60 * 1000;
constexpr int BOOT_LOG_MAX = 8;
constexpr int64_t ESTIM_SAMPLE_MS = 5LL * 60 * 1000;
constexpr int ESTIM_MIN_SAMPLES = 12;
constexpr double ESTIM_TEXT_RATE_MIN = 0.5;
constexpr int64_t ESTIM_SAVE_PERIOD_MS = 3600LL * 1000;
constexpr const char *SESSION_COOKIE_NAME = "frisquet_auth";
constexpr int64_t SESSION_TTL_MS = 12LL * 3600 * 1000;
constexpr int MAX_SESSIONS = 4;
constexpr int PASSWORD_MAX_LEN = 64;
constexpr const char *DEFAULT_WEB_PASSWORD = "pwd";

constexpr int LED_PIN = 22;
constexpr bool LED_ACTIVE_LOW = true;
constexpr int LED_ON = LED_ACTIVE_LOW ? 0 : 1;
constexpr int LED_OFF = LED_ACTIVE_LOW ? 1 : 0;
constexpr int LED_ON_MS = 200;

constexpr int ERS_BATTERY = 0;
constexpr int64_t ERS_COMMAND_INTERVAL_US = 30000000LL;
constexpr int64_t AUTO_REPEAT_PERIOD_MS = CONTROL_PERIOD_MS;
constexpr const char *MDNS_HOSTNAME = "frisquet-ers-control";
#if CONFIG_ERS_QEMU_TEST
constexpr char MQTT_BROKER_URI[] = CONFIG_ERS_QEMU_MQTT_URI;
#else
constexpr char MQTT_BROKER_URI[] = "mqtt://192.168.1.7:1883";
#endif

constexpr int64_t WDT_TIMEOUT_MS = 20000;

inline const char *mode_name(int mode) {
    switch (mode) {
        case 0: return "ECO";
        case 3: return "CONFORT";
        case 4: return "HORS GEL";
        default: return "?";
    }
}
inline const char *mode_key(int mode) {
    switch (mode) {
        case 0: return "eco";
        case 3: return "confort";
        case 4: return "hors_gel";
        default: return "eco";
    }
}
inline int mode_index(int mode) { return mode == 0 ? 0 : (mode == 3 ? 1 : 2); }
inline int index_mode(int idx) { return idx == 0 ? 0 : (idx == 1 ? 3 : 4); }
inline bool is_auto_mode(int mode) { return mode == 0 || mode == 3 || mode == 4; }

struct FieldDef {
    const char *name;
    const char *label;
    bool is_int;
    double def;
    double lo;
    double hi;
    double step;
};

extern const FieldDef MPC_FIELD_DEFS[9];
extern const FieldDef MODE_MPC_FIELD_DEFS[3];
extern const FieldDef EXTRA_FIELD_DEFS[6];

struct ModeThermal {
    double tau_heating_h = 2.0;
    double gain_heating = 0.35;
    double gain_outdoor = 0.65;
};

struct MPCVals {
    int n_pred = 12;
    int n_ctrl = 6;
    int delay_samples = 0;
    double tau_outdoor_h = 18.0;
    double pred_weight_base = 1.35;
    double pred_weight_gain = 75.0;
    double cmd_weight_base = 0.80;
    double cmd_weight_gain = 0.075;
    double level_weight = 0.005;
};

struct DnConfig {
    double day_setpoint = 20.0;
    double night_setpoint = 17.0;
    int day_start_min = 7 * 60;
    int night_start_min = 22 * 60;
    double transition_h = 3.0;
    int steps = 4;
};

struct Session {
    std::string token;
    int64_t last_ms = 0;
};

struct PendingGroup {
    bool active = false;
    int mode = 0;
    int setpoint = 0;
    std::string source;
};

struct PendingGroup2 {
    bool active = false;
    int mode = 0;
    int setpoint = 0;
    int64_t deadline_us = 0;
    std::string source;
};

struct BootEntry {
    std::string cause;
    bool has_time = false;
    int64_t epoch_s = 0;
};

struct EstimStats {
    int n = 0;
    double xtx[16] = {};
    double xty[4] = {};
    double yty = 0.0;
};

struct EstimResult {
    bool ready = false;
    double tau = 0.0;
    double tau_sigma = 0.0;
    double gain = 0.0;
    double gain_sigma = 0.0;
};

struct EstimCache {
    bool cache_dirty = true;
    EstimResult heat;
    EstimResult text;
    int64_t next_ms = -1;
    int64_t last_save_ms = 0;
    bool has_prev_time = false;
    int64_t prev_time_ms = 0;
    bool has_prev_tint = false;
    double prev_tint = 0.0;
    bool has_prev_text = false;
    double prev_text = 0.0;
    bool has_prev_teau = false;
    double prev_teau = 0.0;
    bool has_prev_cmd = false;
    double prev_cmd = 0.0;
    bool dirty = false;
};

class App {
public:
    // WiFi config
    std::string wifi_ssid = "DOMOTIC";
    std::string wifi_password = "Hello!?123";
    std::string wifi_mode = "sta";
    std::string wifi_ap_ssid = "Frisquet-ERS-Control";
    std::string wifi_ap_password = "frisquet123";
    std::string active_wifi_mode = "sta";
    bool wifi_ap_mode = false;
    bool wifi_sta_connected = false;
    std::string station_ip;
    int64_t wifi_reboot_ms = -1;

    // Sensor state
    uint16_t valid_count = 0;
    bool has_temp = false;
    double last_temp = 0.0;
    bool has_hum = false;
    double last_hum = 0.0;
    bool has_press = false;
    double last_press = 0.0;
    bool has_error = false;
    std::string last_error = "en attente MQTT";
    std::string last_read_utc = "--";
    bool has_last_int_ms = false;
    int64_t last_int_ms = 0;
    bool ntp_synced = false;
    bool mqtt_event_pending = false;

    bool has_ext_temp = false;
    double ext_temp = 0.0;
    bool has_ext_hum = false;
    double ext_hum = 0.0;
    bool has_ext_dew = false;
    double ext_dew = 0.0;
    std::string ext_temp_unit = "C";
    std::string ext_last_read_utc = "--";
    bool has_last_ext_ms = false;
    int64_t last_ext_ms = 0;
    bool has_wind_act = false, has_wind_avg = false, has_wind_max = false;
    double wind_speed_act = 0.0, wind_speed_avg = 0.0, wind_speed_max = 0.0;
    bool has_wind_card = false;
    std::string wind_dir_card;
    bool has_wind_deg = false;
    double wind_dir_deg = 0.0;
    std::string wind_speed_unit = "m/s";

    // Persisted configuration and runtime state
    std::string control_mode = "auto";
    int auto_mode = 0;
    DnConfig dn;
    std::string web_password = DEFAULT_WEB_PASSWORD;
    std::vector<Session> sessions;
    uint32_t session_seq = 0;
    int hyst_enabled = 1;
    double hyst_delta_c = 0.2;
    int hyst_min_on_min = 10;
    int hyst_min_off_min = 10;
    int hyst_min_cmd_pct = 10;
    double text_trend_window_h = 2.0;
    double last_text_slope_c_per_h = 0.0;
    int circulator_on = -1;  // -1 unknown, 0/1
    bool has_circulator_last_switch = false;
    int64_t circulator_last_switch_ms = 0;
    double auto_setpoint_c = 18.0;
    int max_cmd_pct = 100;
    int manual_mode = 0;
    int manual_setpoint = 0;
    bool has_manual_command = false;
    bool config_loaded = false;
    std::string config_msg;
    std::string auto_msg;
    bool failsafe_active = false;
    int64_t boot_ms = 0;

    int web_watchdog_enabled = 1;
    double web_watchdog_hours = 24.0;
    int temp_stop_enabled = 1;
    double temp_stop_c = 20.0;
    bool has_web_last_seen = false;
    int64_t web_last_seen_ms = 0;
    std::string security_msg;
    std::string safety_status = "Aucune";

    std::vector<BootEntry> boot_log;
    bool has_boot_start_ticks = false;
    int64_t boot_start_ticks_ms = 0;
    int boot_log_index = -1;
    bool boot_log_stamped = false;

    ModeThermal mode_params[3];
    MPCController mpc;
    MPCVals mpc_vals;

    std::string cmd_status = "Aucune commande";
    PendingGroup pending_group1;
    PendingGroup2 pending_group2;
    int last_sent_setpoint = 0;
    int last_sent_mode = 0;
    bool has_last_cmd_start = false;
    int64_t last_cmd_start_ms = 0;
    bool has_next_periodic = false;
    int64_t next_periodic_ms = 0;
    bool has_next_auto = false;
    int64_t next_auto_ms = 0;
    bool has_last_manual_mode = false;
    int last_manual_mode = 0;
    int last_manual_setpoint = 0;
    std::string mpc_status = "en attente";
    int active_cmd_pct = -1;  // -1 = none
    int active_cmd_mode = -1;
    bool has_last_auto_pct = false;
    int last_auto_pct = 0;
    bool has_last_auto_model = false;
    std::string last_auto_model;

    // History ring
    int64_t history_t[HISTORY_MAX_SAMPLES];
    int16_t history_in[HISTORY_MAX_SAMPLES];
    int16_t history_out[HISTORY_MAX_SAMPLES];
    int16_t history_cmd[HISTORY_MAX_SAMPLES];
    int16_t history_tw[HISTORY_MAX_SAMPLES];
    int history_head = 0;
    int history_count = 0;

    // Estimator
    EstimStats estim_heat;
    EstimStats estim_text;
    EstimCache estim_cache;

    // Timestamp helpers
    static int64_t now_ms();
    static int64_t now_us();
    static std::string utc_now_str();
    static std::string utc_str_from_epoch(int64_t epoch_s);
    static bool parse_number(const std::string &s, double *out);
    static bool parse_intval(const std::string &s, int *out);

    // Setup & persistence
    void init_runtime();
    void load_wifi_config();
    bool save_wifi_config();
    void load_config();
    void save_config();
    void load_boot_log();
    void save_boot_log();
    void record_boot(int64_t ticks_ms, int reset_cause);
    void stamp_boot_log();
    void init_estimator();
    void load_estim();
    void save_estim();

    // Config actions
    MPCVals mpc_values_from_current() const;
    MPCController build_mpc(const MPCVals &v, const ModeThermal &m) const;
    ModeThermal copy_mode_params(int idx) const;
    void apply_mode_to_mpc();
    void reset_mpc_runtime();
    void reset_circulator_state();
    void set_dn_config(const DnConfig &d);
    DnConfig dn_defaults() const;
    DnConfig dn_snapshot() const;
    std::pair<double, std::string> day_night_setpoint_for(int64_t now_sec) const;
    std::pair<double, std::string> current_day_night() const;
    bool apply_mpc_config(const std::map<std::string, std::string> &params);
    bool apply_security_config(const std::map<std::string, std::string> &params);
    bool apply_auto_config(const std::map<std::string, std::string> &params);
    bool apply_day_night_config(const std::map<std::string, std::string> &params);
    bool enter_stop_mode();
    bool schedule_command(const std::map<std::string, std::string> &params);

    // Sensors / MQTT
    void on_mqtt_message(const std::string &topic, const std::string &payload);

    // History / estimator
    void record_history_sample(int64_t now);
    double estimate_text_slope_c_per_h(int64_t now, int64_t window_ms) const;
    void update_estimator(int64_t now);
    std::string estim_json();

    // Auth
    std::string create_session();
    bool session_valid(const std::string &token);
    void destroy_session(const std::string &token);
    void invalidate_sessions_except(const std::string &keep);
    bool password_ok(const std::string &candidate) const;

    // Sensor status
    bool indoor_sensor_ok(int64_t now) const;
    bool outdoor_sensor_ok(int64_t now) const;
    bool indoor_sensor_lost(int64_t now) const;

    // JSON
    std::string stream_data_json(bool is_admin, bool full);
    std::string stream_history_json(int part);
    std::string status_text();
    std::string elapsed_text();
    std::string next_cmd_text(int64_t now);
    std::string wind_dir_text() const;

    // Synchronisation et boucles par coeur
    // (core 0 : reseau/web, core 1 : regulation/ERS).
    SemaphoreHandle_t state_mutex = nullptr;
    void init_sync();
    void lock() const;
    void unlock() const;
    void handle_mqtt();
    void network_loop();
    void run_loop();
};

class AppLock {
public:
    explicit AppLock(const App &app) : app_(app), held_(true) { app_.lock(); }
    ~AppLock() { if (held_) app_.unlock(); }
    AppLock(const AppLock &) = delete;
    AppLock &operator=(const AppLock &) = delete;
    void unlock() { if (held_) { app_.unlock(); held_ = false; } }
    void lock() { if (!held_) { app_.lock(); held_ = true; } }
private:
    const App &app_;
    bool held_;
};

extern App g_app;
