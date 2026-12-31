#include "app.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>

#include "cJSON.h"
#include "driver/gpio.h"
#include "esp_event.h"
#if CONFIG_ERS_QEMU_TEST
#include "esp_eth.h"
#endif
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_netif_sntp.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "mdns.h"
#include "mqtt_client.h"
#include "nvs.h"
#include "nvs_flash.h"

#include "ers_tx.hpp"
#include "web.hpp"

static const char *TAG = "frisquet";

App g_app;

const FieldDef MPC_FIELD_DEFS[9] = {
    {"n_pred", "Horizon prediction Np (pas)", true, 12, 1, 48, 1},
    {"n_ctrl", "Horizon commande Nu (pas)", true, 6, 1, 24, 1},
    {"delay_samples", "Retard d (pas)", true, 0, 0, 24, 1},
    {"tau_outdoor_h", "Constante exterieur (h)", false, 18.0, 4.0, 72.0, 0.5},
    {"pred_weight_base", "Base poids prediction", false, 1.35, 1.0, 3.0, 0.01},
    {"pred_weight_gain", "Gain poids prediction", false, 75.0, 1.0, 500.0, 1.0},
    {"cmd_weight_base", "Base poids commande", false, 0.8, 0.3, 1.0, 0.01},
    {"cmd_weight_gain", "Gain poids commande", false, 0.075, 0.001, 5.0, 0.001},
    {"level_weight", "Poids niveau commande", false, 0.005, 0.0, 0.5, 0.001},
};

const FieldDef MODE_MPC_FIELD_DEFS[3] = {
    {"tau_heating_h", "Constante chauffage (h)", false, 2.0, 0.5, 12.0, 0.1},
    {"gain_heating", "Gain K_h", false, 0.35, 0.05, 0.95, 0.01},
    {"gain_outdoor", "Gain K_o", false, 0.65, 0.05, 0.95, 0.01},
};

const FieldDef EXTRA_FIELD_DEFS[6] = {
    {"hyst_enabled", "Cyclage circulateur (1=actif, 0=inactif)", true, 1, 0, 1, 1},
    {"hyst_delta_c", "Demi-bande delta_T (deg C)", false, 0.2, 0.1, 2.0, 0.1},
    {"hyst_min_on_min", "Duree min de marche (min)", true, 10, 0, 120, 10},
    {"hyst_min_off_min", "Duree min d'arret (min)", true, 10, 0, 120, 10},
    {"hyst_min_cmd_pct", "Commande min active (%)", true, 10, 0, 50, 1},
    {"text_trend_window_h", "Fenetre tendance Text (h)", false, 2.0, 0.5, 6.0, 0.5},
};

// ---------------------------------------------------------------- utilities
int64_t App::now_ms() { return esp_timer_get_time() / 1000; }
int64_t App::now_us() { return esp_timer_get_time(); }

void App::init_sync() {
    if (!state_mutex) {
        state_mutex = xSemaphoreCreateRecursiveMutex();
    }
}

void App::lock() const {
    if (state_mutex) {
        xSemaphoreTakeRecursive(state_mutex, portMAX_DELAY);
    }
}

void App::unlock() const {
    if (state_mutex) {
        xSemaphoreGiveRecursive(state_mutex);
    }
}

std::string App::utc_now_str() {
    time_t now = time(nullptr);
    struct tm tm_info;
    gmtime_r(&now, &tm_info);
    char buf[48];
    snprintf(buf, sizeof(buf), "%04d-%02d-%02d %02d:%02d:%02d",
             tm_info.tm_year + 1900, tm_info.tm_mon + 1, tm_info.tm_mday,
             tm_info.tm_hour, tm_info.tm_min, tm_info.tm_sec);
    return buf;
}

std::string App::utc_str_from_epoch(int64_t epoch_s) {
    time_t t = (time_t)epoch_s;
    struct tm tm_info;
    gmtime_r(&t, &tm_info);
    char buf[48];
    snprintf(buf, sizeof(buf), "%04d-%02d-%02d %02d:%02d:%02d",
             tm_info.tm_year + 1900, tm_info.tm_mon + 1, tm_info.tm_mday,
             tm_info.tm_hour, tm_info.tm_min, tm_info.tm_sec);
    return buf;
}

bool App::parse_number(const std::string &s, double *out) {
    if (s.empty()) return false;
    std::string t = s;
    for (char &c : t) {
        if (c == ',') c = '.';
    }
    char *end = nullptr;
    double v = strtod(t.c_str(), &end);
    if (end == t.c_str() || *end != '\0') return false;
    if (std::isnan(v) || std::isinf(v)) return false;
    *out = v;
    return true;
}

bool App::parse_intval(const std::string &s, int *out) {
    if (s.empty()) return false;
    double d;
    if (!parse_number(s, &d)) return false;
    *out = (int)d;
    return true;
}

static void nvs_save_str(const char *key, const std::string &value) {
    nvs_handle_t h;
    if (nvs_open("frisquet", NVS_READWRITE, &h) != ESP_OK) return;
    nvs_set_str(h, key, value.c_str());
    nvs_commit(h);
    nvs_close(h);
}

static bool nvs_load_str(const char *key, std::string *out) {
    nvs_handle_t h;
    if (nvs_open("frisquet", NVS_READONLY, &h) != ESP_OK) return false;
    size_t len = 0;
    esp_err_t err = nvs_get_str(h, key, nullptr, &len);
    if (err != ESP_OK || len == 0) {
        nvs_close(h);
        return false;
    }
    std::string buf(len, '\0');
    err = nvs_get_str(h, key, &buf[0], &len);
    nvs_close(h);
    if (err != ESP_OK) return false;
    if (!buf.empty() && buf.back() == '\0') buf.pop_back();
    *out = buf;
    return true;
}

static cJSON *obj_get(cJSON *obj, const char *key) {
    if (!obj || !cJSON_IsObject(obj)) return nullptr;
    return cJSON_GetObjectItemCaseSensitive(obj, key);
}

static double json_num_or(cJSON *obj, const char *key, double def) {
    cJSON *it = obj_get(obj, key);
    if (!it) return def;
    if (cJSON_IsNumber(it)) return it->valuedouble;
    if (cJSON_IsString(it) && it->valuestring) {
        double v;
        if (App::parse_number(it->valuestring, &v)) return v;
    }
    return def;
}

static int json_int_or(cJSON *obj, const char *key, int def) {
    double v = json_num_or(obj, key, (double)def);
    return (int)v;
}

static bool json_bool_or(cJSON *obj, const char *key, bool def) {
    cJSON *it = obj_get(obj, key);
    if (!it) return def;
    if (cJSON_IsBool(it)) return cJSON_IsTrue(it);
    if (cJSON_IsNumber(it)) return it->valuedouble != 0.0;
    if (cJSON_IsString(it) && it->valuestring) {
        return std::string(it->valuestring) == "true" || std::string(it->valuestring) == "1";
    }
    return def;
}

static double clampd(double v, double lo, double hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

// ---------------------------------------------------------------- Réseau (WiFi ou Ethernet QEMU)
#if !CONFIG_ERS_QEMU_TEST
static esp_netif_t *s_sta_netif = nullptr;
static esp_netif_t *s_ap_netif = nullptr;
static esp_event_handler_instance_t s_wifi_ev_any = nullptr;
static esp_event_handler_instance_t s_wifi_ev_got_ip = nullptr;
#endif
static esp_mqtt_client_handle_t s_mqtt_client = nullptr;
static bool s_mqtt_connected = false;
static bool s_mdns_started = false;
static bool s_sntp_started = false;

void App::load_wifi_config() {
    std::string raw;
    if (!nvs_load_str("wifi", &raw)) return;
    cJSON *root = cJSON_Parse(raw.c_str());
    if (!root) return;
    cJSON *it = obj_get(root, "mode");
    if (it && cJSON_IsString(it) &&
        (std::string(it->valuestring) == "sta" || std::string(it->valuestring) == "ap")) {
        wifi_mode = it->valuestring;
    }
    it = obj_get(root, "ssid");
    if (it && cJSON_IsString(it) && it->valuestring) {
        size_t l = strlen(it->valuestring);
        if (l >= 1 && l <= 32) wifi_ssid = it->valuestring;
    }
    it = obj_get(root, "password");
    if (it && cJSON_IsString(it) && it->valuestring) {
        if (strlen(it->valuestring) <= 64) wifi_password = it->valuestring;
    }
    it = obj_get(root, "ap_ssid");
    if (it && cJSON_IsString(it) && it->valuestring) {
        size_t l = strlen(it->valuestring);
        if (l >= 1 && l <= 32) wifi_ap_ssid = it->valuestring;
    }
    it = obj_get(root, "ap_password");
    if (it && cJSON_IsString(it) && it->valuestring) {
        if (strlen(it->valuestring) <= 64) wifi_ap_password = it->valuestring;
    }
    cJSON_Delete(root);
}

bool App::save_wifi_config() {
    AppLock lk(*this);
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "mode", wifi_mode.c_str());
    cJSON_AddStringToObject(root, "ssid", wifi_ssid.c_str());
    cJSON_AddStringToObject(root, "password", wifi_password.c_str());
    cJSON_AddStringToObject(root, "ap_ssid", wifi_ap_ssid.c_str());
    cJSON_AddStringToObject(root, "ap_password", wifi_ap_password.c_str());
    char *s = cJSON_PrintUnformatted(root);
    bool ok = s != nullptr;
    if (s) {
        nvs_save_str("wifi", s);
        cJSON_free(s);
    }
    cJSON_Delete(root);
    return ok;
}

#if !CONFIG_ERS_QEMU_TEST
static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data) {
    (void)arg;
    AppLock lk(g_app);
    if (base == WIFI_EVENT) {
        if (id == WIFI_EVENT_STA_START) {
            // connection is requested explicitly after start
        } else if (id == WIFI_EVENT_STA_DISCONNECTED) {
            g_app.wifi_sta_connected = false;
        } else if (id == WIFI_EVENT_AP_START) {
            g_app.wifi_ap_mode = true;
            g_app.active_wifi_mode = "ap";
        }
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *ev = (ip_event_got_ip_t *)data;
        char buf[32];
        snprintf(buf, sizeof(buf), IPSTR, IP2STR(&ev->ip_info.ip));
        g_app.station_ip = buf;
        g_app.wifi_sta_connected = true;
    }
}

static bool wifi_start_sta_once(App *app, int timeout_ms) {
    std::string ssid, password;
    {
        AppLock lk(*app);
        ssid = app->wifi_ssid;
        password = app->wifi_password;
    }
    wifi_config_t cfg = {};
    strncpy((char *)cfg.sta.ssid, ssid.c_str(), sizeof(cfg.sta.ssid));
    strncpy((char *)cfg.sta.password, password.c_str(), sizeof(cfg.sta.password));
    cfg.sta.threshold.authmode = WIFI_AUTH_OPEN;
    cfg.sta.pmf_cfg.capable = true;
    esp_wifi_set_config(WIFI_IF_STA, &cfg);
    esp_wifi_disconnect();
    esp_wifi_connect();
    int waited = 0;
    while (waited < timeout_ms) {
        bool connected;
        {
            AppLock lk(*app);
            connected = app->wifi_sta_connected;
        }
        if (connected) {
            return true;
        }
        vTaskDelay(pdMS_TO_TICKS(100));
        waited += 100;
    }
    return false;
}

static void wifi_start_ap_mode(App *app) {
    std::string ap_ssid, ap_password;
    {
        AppLock lk(*app);
        ap_ssid = app->wifi_ap_ssid;
        ap_password = app->wifi_ap_password;
    }
    wifi_config_t ap_cfg = {};
    strncpy((char *)ap_cfg.ap.ssid, ap_ssid.c_str(), sizeof(ap_cfg.ap.ssid));
    ap_cfg.ap.ssid_len = (uint8_t)ap_ssid.size();
    if (!ap_password.empty()) {
        strncpy((char *)ap_cfg.ap.password, ap_password.c_str(),
                sizeof(ap_cfg.ap.password));
        ap_cfg.ap.authmode = WIFI_AUTH_WPA2_PSK;
    } else {
        ap_cfg.ap.authmode = WIFI_AUTH_OPEN;
    }
    ap_cfg.ap.max_connection = 4;
    ap_cfg.ap.channel = 1;
    esp_wifi_set_mode(WIFI_MODE_AP);
    esp_wifi_set_config(WIFI_IF_AP, &ap_cfg);
    esp_wifi_start();
    {
        AppLock lk(*app);
        app->active_wifi_mode = "ap";
        app->wifi_ap_mode = true;
    }
    ESP_LOGI(TAG, "WIFI AP OK %s 192.168.4.1", ap_ssid.c_str());
}
#else
static void qemu_eth_event_handler(void *arg, esp_event_base_t base, int32_t id,
                                   void *data) {
    (void)arg;
    if (base == IP_EVENT && id == IP_EVENT_ETH_GOT_IP) {
        AppLock lk(g_app);
        ip_event_got_ip_t *ev = (ip_event_got_ip_t *)data;
        char buf[32];
        snprintf(buf, sizeof(buf), IPSTR, IP2STR(&ev->ip_info.ip));
        g_app.station_ip = buf;
        g_app.wifi_sta_connected = true;
        g_app.wifi_ap_mode = false;
        g_app.active_wifi_mode = "eth";
        ESP_LOGI(TAG, "ETH OK %s", buf);
    } else if (base == ETH_EVENT && id == ETHERNET_EVENT_CONNECTED) {
        ESP_LOGI(TAG, "ETH LINK UP");
    } else if (base == ETH_EVENT && id == ETHERNET_EVENT_DISCONNECTED) {
        {
            AppLock lk(g_app);
            g_app.wifi_sta_connected = false;
        }
        ESP_LOGW(TAG, "ETH LINK DOWN");
    }
}

static void init_qemu_ethernet(App *app) {
    esp_netif_config_t netif_cfg = ESP_NETIF_DEFAULT_ETH();
    esp_netif_t *eth_netif = esp_netif_new(&netif_cfg);
    if (!eth_netif) {
        ESP_LOGE(TAG, "ETH netif allocation failed");
        return;
    }
    esp_netif_set_hostname(eth_netif, MDNS_HOSTNAME);

    eth_mac_config_t mac_config = ETH_MAC_DEFAULT_CONFIG();
    eth_phy_config_t phy_config = ETH_PHY_DEFAULT_CONFIG();
    phy_config.autonego_timeout_ms = 100;
    esp_eth_mac_t *mac = esp_eth_mac_new_openeth(&mac_config);
    esp_eth_phy_t *phy = esp_eth_phy_new_dp83848(&phy_config);
    if (!mac || !phy) {
        ESP_LOGE(TAG, "ETH openeth MAC/PHY creation failed");
        esp_netif_destroy(eth_netif);
        return;
    }
    esp_eth_config_t eth_config = ETH_DEFAULT_CONFIG(mac, phy);
    esp_eth_handle_t eth_handle = nullptr;
    esp_err_t err = esp_eth_driver_install(&eth_config, &eth_handle);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "ETH driver install failed: %s", esp_err_to_name(err));
        mac->del(mac);
        phy->del(phy);
        esp_netif_destroy(eth_netif);
        return;
    }
    esp_eth_netif_glue_handle_t glue = esp_eth_new_netif_glue(eth_handle);
    esp_netif_attach(eth_netif, glue);
    esp_event_handler_instance_register(IP_EVENT, IP_EVENT_ETH_GOT_IP,
                                        &qemu_eth_event_handler, nullptr, nullptr);
    esp_event_handler_instance_register(ETH_EVENT, ESP_EVENT_ANY_ID,
                                        &qemu_eth_event_handler, nullptr, nullptr);
    err = esp_eth_start(eth_handle);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "ETH start failed: %s", esp_err_to_name(err));
        return;
    }
    int waited = 0;
    bool connected = false;
    while (waited < 10000) {
        {
            AppLock lk(*app);
            connected = app->wifi_sta_connected;
        }
        if (connected) break;
        vTaskDelay(pdMS_TO_TICKS(100));
        waited += 100;
    }
    if (!connected) {
        ESP_LOGE(TAG, "ETH DHCP timeout");
    }
}
#endif

void init_wifi_app(App *app) {
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        nvs_flash_erase();
        nvs_flash_init();
    }
    esp_netif_init();
    esp_event_loop_create_default();

#if CONFIG_ERS_QEMU_TEST
    ESP_LOGI(TAG, "QEMU TEST MODE: Ethernet openeth (WiFi desactive)");
    app->wifi_ap_mode = false;
    app->active_wifi_mode = "eth";
    init_qemu_ethernet(app);
#else
    s_sta_netif = esp_netif_create_default_wifi_sta();
    s_ap_netif = esp_netif_create_default_wifi_ap();
    esp_netif_set_hostname(s_sta_netif, MDNS_HOSTNAME);
    esp_netif_set_hostname(s_ap_netif, MDNS_HOSTNAME);

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    esp_wifi_init(&cfg);
    esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler,
                                        nullptr, &s_wifi_ev_any);
    esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &wifi_event_handler,
                                        nullptr, &s_wifi_ev_got_ip);

    app->load_wifi_config();
    if (app->wifi_mode == "ap") {
        wifi_start_ap_mode(app);
    } else {
        esp_wifi_set_mode(WIFI_MODE_STA);
        esp_wifi_set_ps(WIFI_PS_NONE);
        esp_wifi_start();
        bool connected = false;
        for (int attempt = 1; attempt <= 3 && !connected; ++attempt) {
            connected = wifi_start_sta_once(app, 5000);
            if (!connected) {
                ESP_LOGI(TAG, "WIFI TRY %d/3 FAIL", attempt);
            }
        }
        if (connected) {
            app->active_wifi_mode = "sta";
            app->wifi_ap_mode = false;
            ESP_LOGI(TAG, "WIFI OK %s", app->station_ip.c_str());
        } else {
            ESP_LOGI(TAG, "WIFI STA FAIL -> AP");
            esp_wifi_stop();
            wifi_start_ap_mode(app);
        }
    }
#endif

    esp_err_t merr = mdns_init();
    if (merr == ESP_OK) {
        mdns_hostname_set(MDNS_HOSTNAME);
        mdns_instance_name_set("Frisquet-ERS-control");
        s_mdns_started = true;
        ESP_LOGI(TAG, "MDNS OK http://%s.local/", MDNS_HOSTNAME);
    }
}

// ---------------------------------------------------------------- MQTT
static bool json_get_number_field(cJSON *obj, const char *const *keys, int nkeys,
                                  double *out) {
    if (!obj || !cJSON_IsObject(obj)) return false;
    for (int i = 0; i < nkeys; ++i) {
        cJSON *it = obj_get(obj, keys[i]);
        if (!it) continue;
        if (cJSON_IsNumber(it)) {
            *out = it->valuedouble;
            return true;
        }
        if (cJSON_IsString(it) && it->valuestring) {
            double v;
            if (App::parse_number(it->valuestring, &v)) {
                *out = v;
                return true;
            }
        }
    }
    return false;
}

static bool parse_sensor_payload(const std::string &payload, double *temp,
                                 bool *has_hum, double *hum,
                                 bool *has_press, double *press) {
    cJSON *data = cJSON_Parse(payload.c_str());
    if (!data) return false;
    if (!cJSON_IsObject(data)) {
        cJSON_Delete(data);
        return false;
    }
    const char *subkeys[] = {"BME280", "BMP280", "BME680", "AM2301", "SHT3X", "DHT22", "Sensor"};
    cJSON *cands[8];
    int nc = 0;
    for (auto k : subkeys) {
        cJSON *it = obj_get(data, k);
        if (it && cJSON_IsObject(it)) cands[nc++] = it;
    }
    cands[nc++] = data;
    const char *tkeys[] = {"Temperature", "Temp", "temperature", "temp"};
    const char *hkeys[] = {"Humidity", "Hum", "humidity", "hum"};
    const char *pkeys[] = {"Pressure", "Press", "pressure", "press"};
    bool found = false;
    for (int i = 0; i < nc; ++i) {
        double t = 0, h = 0, p = 0;
        bool ht = json_get_number_field(cands[i], tkeys, 4, &t);
        bool hh = json_get_number_field(cands[i], hkeys, 4, &h);
        bool hp = json_get_number_field(cands[i], pkeys, 4, &p);
        if (ht && (hh || hp)) {
            *temp = t;
            *has_hum = hh;
            *hum = h;
            *has_press = hp;
            *press = p;
            found = true;
            break;
        }
    }
    cJSON_Delete(data);
    return found;
}

void App::on_mqtt_message(const std::string &topic, const std::string &payload) {
    AppLock lk(*this);
    if (topic == MQTT_TOPIC_WIND) {
        cJSON *data = cJSON_Parse(payload.c_str());
        if (!data || !cJSON_IsObject(data)) {
            if (data) cJSON_Delete(data);
            ESP_LOGW(TAG, "WIND INVALID %s", payload.c_str());
            return;
        }
        double t = 0, h = 0, d = 0;
        bool ht = false, hh = false, hd = false;
        const char *subkeys[] = {"SHT3X", "BME280", "BMP280", "AM2301", "DHT22", "Sensor"};
        const char *tkeys[] = {"Temperature", "Temp", "temperature", "temp"};
        const char *hkeys[] = {"Humidity", "Hum", "humidity", "hum"};
        const char *dkeys[] = {"DewPoint", "Dew", "dewpoint"};
        for (auto k : subkeys) {
            cJSON *sub = obj_get(data, k);
            if (sub && cJSON_IsObject(sub)) {
                if (!ht) ht = json_get_number_field(sub, tkeys, 4, &t);
                if (!hh) hh = json_get_number_field(sub, hkeys, 4, &h);
                if (!hd) hd = json_get_number_field(sub, dkeys, 3, &d);
            }
        }
        if (!ht) ht = json_get_number_field(data, tkeys, 4, &t);
        if (!hh) hh = json_get_number_field(data, hkeys, 4, &h);
        if (!hd) hd = json_get_number_field(data, dkeys, 3, &d);

        double wsa = 0, wsavg = 0, wsmax = 0, deg = 0;
        bool hwsa = false, hwsavg = false, hwsmax = false, hdeg = false;
        bool hcard = false;
        std::string card;
        cJSON *tx20 = obj_get(data, "TX20");
        if (tx20 && cJSON_IsObject(tx20)) {
            cJSON *speed = obj_get(tx20, "Speed");
            if (speed && cJSON_IsObject(speed)) {
                const char *akeys[] = {"Act", "act", "Actual"};
                const char *avkeys[] = {"Avg", "avg"};
                const char *mkeys[] = {"Max", "max"};
                hwsa = json_get_number_field(speed, akeys, 3, &wsa);
                hwsavg = json_get_number_field(speed, avkeys, 2, &wsavg);
                hwsmax = json_get_number_field(speed, mkeys, 2, &wsmax);
            }
            cJSON *dir = obj_get(tx20, "Dir");
            if (dir && cJSON_IsObject(dir)) {
                cJSON *c = obj_get(dir, "Card");
                if (c && cJSON_IsString(c) && c->valuestring) {
                    card = c->valuestring;
                    hcard = true;
                }
                const char *dkeys2[] = {"Deg", "deg"};
                hdeg = json_get_number_field(dir, dkeys2, 2, &deg);
            }
        }
        std::string tunit, sunit;
        cJSON *tu = obj_get(data, "TempUnit");
        if (tu && cJSON_IsString(tu) && tu->valuestring && tu->valuestring[0]) tunit = tu->valuestring;
        cJSON *su = obj_get(data, "SpeedUnit");
        if (su && cJSON_IsString(su) && su->valuestring && su->valuestring[0]) sunit = su->valuestring;
        cJSON_Delete(data);

        if (!ht) {
            ESP_LOGW(TAG, "WIND INVALID missing temp");
            return;
        }
        if (t < -60.0 || t > 60.0 || (hh && (h < 0.0 || h > 100.0))) {
            ESP_LOGW(TAG, "ERR WIND INVALID");
            return;
        }
        ext_temp = t;
        has_ext_temp = true;
        last_ext_ms = now_ms();
        has_last_ext_ms = true;
        if (hh) { ext_hum = h; has_ext_hum = true; }
        if (hd) { ext_dew = d; has_ext_dew = true; }
        if (hwsa) { wind_speed_act = wsa; has_wind_act = true; }
        if (hwsavg) { wind_speed_avg = wsavg; has_wind_avg = true; }
        if (hwsmax) { wind_speed_max = wsmax; has_wind_max = true; }
        if (hcard) { wind_dir_card = card; has_wind_card = true; }
        if (hdeg) { wind_dir_deg = deg; has_wind_deg = true; }
        if (!tunit.empty()) ext_temp_unit = tunit;
        if (!sunit.empty()) wind_speed_unit = sunit;
        if (ntp_synced) ext_last_read_utc = utc_now_str();
        mqtt_event_pending = true;
        ESP_LOGI(TAG, "EXT TEMP=%.2f", t);
        return;
    }
    if (topic != MQTT_TOPIC) return;
    double t = 0, h = 0, p = 0;
    bool hh = false, hp = false;
    if (!parse_sensor_payload(payload, &t, &hh, &h, &hp, &p)) {
        has_error = true;
        last_error = "payload MQTT invalide";
        ESP_LOGW(TAG, "MQTT INVALID %s", payload.c_str());
        return;
    }
    bool valid = true;
    if (t < -40.0 || t > 85.0) valid = false;
    if (!hp || p < 300.0 || p > 1100.0) valid = false;
    if (hh && (h < 0.0 || h > 100.0)) valid = false;
    if (!valid) {
        has_error = true;
        last_error = "mesure MQTT invalide";
        ESP_LOGW(TAG, "ERR MQTT INVALID");
        return;
    }
    valid_count = (uint16_t)((valid_count + 1) & 0xFFFF);
    last_temp = t;
    has_temp = true;
    has_hum = hh;
    if (hh) last_hum = h;
    last_press = p;
    has_press = true;
    has_error = false;
    last_error.clear();
    last_int_ms = now_ms();
    has_last_int_ms = true;
    if (ntp_synced) last_read_utc = utc_now_str();
    mqtt_event_pending = true;
    ESP_LOGI(TAG, "TEMP=%.2f", t);
}

static void mqtt_event_handler(void *handler_args, esp_event_base_t base,
                               int32_t event_id, void *event_data) {
    (void)handler_args;
    (void)base;
    esp_mqtt_event_handle_t event = (esp_mqtt_event_handle_t)event_data;
    switch ((esp_mqtt_event_id_t)event_id) {
        case MQTT_EVENT_CONNECTED: {
            s_mqtt_connected = true;
            esp_mqtt_client_subscribe(event->client, MQTT_TOPIC, 0);
            esp_mqtt_client_subscribe(event->client, MQTT_TOPIC_WIND, 0);
            {
                AppLock lk(g_app);
                g_app.has_error = !g_app.has_temp;
                if (g_app.has_temp) g_app.last_error.clear();
                else g_app.last_error = "en attente MQTT";
            }
            ESP_LOGI(TAG, "MQTT OK %s", MQTT_HOST);
            break;
        }
        case MQTT_EVENT_DISCONNECTED: {
            s_mqtt_connected = false;
            {
                AppLock lk(g_app);
                g_app.has_error = true;
                g_app.last_error = "MQTT déconnecté";
            }
            ESP_LOGW(TAG, "MQTT LOST");
            break;
        }
        case MQTT_EVENT_DATA: {
            std::string topic(event->topic, event->topic_len);
            std::string payload(event->data, event->data_len);
            g_app.on_mqtt_message(topic, payload);
            break;
        }
        case MQTT_EVENT_ERROR: {
            s_mqtt_connected = false;
            AppLock lk(g_app);
            g_app.has_error = true;
            g_app.last_error = "MQTT erreur";
            break;
        }
        default:
            break;
    }
}

void App::handle_mqtt() {
    int64_t now = now_ms();
    bool wifi_connected;
    {
        AppLock lk(*this);
        wifi_connected = wifi_sta_connected;
    }
    if (!s_mqtt_client) {
        if (wifi_connected) {
            static int64_t next_mqtt_ms = 0;
            if (now < next_mqtt_ms) return;
            esp_mqtt_client_config_t cfg = {};
            cfg.broker.address.uri = MQTT_BROKER_URI;
            cfg.credentials.client_id = MQTT_CLIENT_ID;
            cfg.session.keepalive = MQTT_KEEPALIVE;
            cfg.network.reconnect_timeout_ms = MQTT_RECONNECT_MS;
            s_mqtt_client = esp_mqtt_client_init(&cfg);
            if (s_mqtt_client) {
                esp_mqtt_client_register_event(s_mqtt_client, MQTT_EVENT_ANY,
                                               mqtt_event_handler, nullptr);
                esp_mqtt_client_start(s_mqtt_client);
            } else {
                next_mqtt_ms = now + MQTT_RECONNECT_MS;
            }
        }
        return;
    }
    if (!wifi_connected) {
        esp_mqtt_client_stop(s_mqtt_client);
        esp_mqtt_client_destroy(s_mqtt_client);
        s_mqtt_client = nullptr;
        s_mqtt_connected = false;
        AppLock lk(*this);
        has_error = true;
        last_error = "MQTT déconnecté";
    }
}

// ---------------------------------------------------------------- config persistence
void App::save_config() {
    AppLock lk(*this);
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "control_mode", control_mode.c_str());
    cJSON_AddStringToObject(root, "web_password", web_password.c_str());
    cJSON_AddNumberToObject(root, "auto_mode", auto_mode);
    cJSON_AddNumberToObject(root, "auto_setpoint_c", auto_setpoint_c);
    cJSON_AddNumberToObject(root, "max_cmd_pct", max_cmd_pct);
    cJSON_AddNumberToObject(root, "manual_mode", manual_mode);
    cJSON_AddNumberToObject(root, "manual_setpoint", manual_setpoint);
    cJSON_AddBoolToObject(root, "has_manual_command", has_manual_command);
    cJSON_AddNumberToObject(root, "dn_day_setpoint", dn.day_setpoint);
    cJSON_AddNumberToObject(root, "dn_night_setpoint", dn.night_setpoint);
    char hm[16];
    snprintf(hm, sizeof(hm), "%02d:%02d", dn.day_start_min / 60, dn.day_start_min % 60);
    cJSON_AddStringToObject(root, "dn_day_start", hm);
    snprintf(hm, sizeof(hm), "%02d:%02d", dn.night_start_min / 60, dn.night_start_min % 60);
    cJSON_AddStringToObject(root, "dn_night_start", hm);
    cJSON_AddNumberToObject(root, "dn_transition_h", dn.transition_h);
    cJSON_AddNumberToObject(root, "dn_steps", dn.steps);
    cJSON_AddNumberToObject(root, "web_watchdog_enabled", web_watchdog_enabled ? 1 : 0);
    cJSON_AddNumberToObject(root, "web_watchdog_hours", web_watchdog_hours);
    cJSON_AddNumberToObject(root, "temp_stop_enabled", temp_stop_enabled ? 1 : 0);
    cJSON_AddNumberToObject(root, "temp_stop_c", temp_stop_c);

    cJSON *mpc_obj = cJSON_AddObjectToObject(root, "mpc");
    cJSON_AddNumberToObject(mpc_obj, "n_pred", mpc_vals.n_pred);
    cJSON_AddNumberToObject(mpc_obj, "n_ctrl", mpc_vals.n_ctrl);
    cJSON_AddNumberToObject(mpc_obj, "delay_samples", mpc_vals.delay_samples);
    cJSON_AddNumberToObject(mpc_obj, "tau_outdoor_h", mpc_vals.tau_outdoor_h);
    cJSON_AddNumberToObject(mpc_obj, "pred_weight_base", mpc_vals.pred_weight_base);
    cJSON_AddNumberToObject(mpc_obj, "pred_weight_gain", mpc_vals.pred_weight_gain);
    cJSON_AddNumberToObject(mpc_obj, "cmd_weight_base", mpc_vals.cmd_weight_base);
    cJSON_AddNumberToObject(mpc_obj, "cmd_weight_gain", mpc_vals.cmd_weight_gain);
    cJSON_AddNumberToObject(mpc_obj, "level_weight", mpc_vals.level_weight);

    cJSON *modes = cJSON_AddObjectToObject(root, "mpc_modes");
    for (int i = 0; i < 3; ++i) {
        int m = index_mode(i);
        cJSON *mo = cJSON_AddObjectToObject(modes, mode_key(m));
        cJSON_AddNumberToObject(mo, "tau_heating_h", mode_params[i].tau_heating_h);
        cJSON_AddNumberToObject(mo, "gain_heating", mode_params[i].gain_heating);
        cJSON_AddNumberToObject(mo, "gain_outdoor", mode_params[i].gain_outdoor);
    }
    cJSON_AddNumberToObject(root, "hyst_enabled", hyst_enabled ? 1 : 0);
    cJSON_AddNumberToObject(root, "hyst_delta_c", hyst_delta_c);
    cJSON_AddNumberToObject(root, "hyst_min_on_min", hyst_min_on_min);
    cJSON_AddNumberToObject(root, "hyst_min_off_min", hyst_min_off_min);
    cJSON_AddNumberToObject(root, "hyst_min_cmd_pct", hyst_min_cmd_pct);
    cJSON_AddNumberToObject(root, "text_trend_window_h", text_trend_window_h);

    char *s = cJSON_PrintUnformatted(root);
    if (s) {
        nvs_save_str("config", s);
        cJSON_free(s);
    }
    cJSON_Delete(root);
}

static int parse_hm_str(const std::string *value) {
    if (!value || value->empty()) return -1;
    const std::string &s = *value;
    size_t pos = s.find(':');
    if (pos == std::string::npos) return -1;
    std::string hs = s.substr(0, pos);
    std::string ms = s.substr(pos + 1);
    if (ms.find(':') != std::string::npos) return -1;
    int h = 0, m = 0;
    if (!App::parse_intval(hs, &h) || !App::parse_intval(ms, &m)) return -1;
    if (h < 0 || h > 23 || m < 0 || m > 59) return -1;
    return h * 60 + m;
}

static bool dn_schedule_valid(int day_min, int night_min, double transition_h) {
    if (day_min == night_min) return false;
    int gap = (night_min - day_min) % 1440;
    if (gap < 0) gap += 1440;
    if (gap == 0) return false;
    int mn = std::min(gap, 1440 - gap);
    return transition_h <= 2.0 * mn / 60.0 + 1e-9;
}

static double dn_max_transition_h(int day_min, int night_min) {
    if (day_min == night_min) return 0.0;
    int gap = (night_min - day_min) % 1440;
    if (gap < 0) gap += 1440;
    if (gap == 0) return 0.0;
    double max_h = 2.0 * std::min(gap, 1440 - gap) / 60.0;
    if (max_h > 12.0) max_h = 12.0;
    return max_h;
}

DnConfig App::dn_defaults() const {
    DnConfig d;
    d.day_setpoint = 20.0;
    d.night_setpoint = 17.0;
    d.day_start_min = 7 * 60;
    d.night_start_min = 22 * 60;
    d.transition_h = 3.0;
    d.steps = 4;
    return d;
}

DnConfig App::dn_snapshot() const { return dn; }

void App::set_dn_config(const DnConfig &d) { dn = d; }

void App::load_config() {
    std::string raw;
    cJSON *root = nullptr;
    if (nvs_load_str("config", &raw)) {
        root = cJSON_Parse(raw.c_str());
    }
    if (!root || !cJSON_IsObject(root)) {
        if (root) cJSON_Delete(root);
        root = cJSON_CreateObject();
    }
    cJSON *it = obj_get(root, "control_mode");
    if (it && cJSON_IsString(it) && it->valuestring) {
        std::string cm = it->valuestring;
        if (cm == "stop" || cm == "manual" || cm == "auto" || cm == "day_night") {
            control_mode = cm;
        } else {
            control_mode = "auto";
        }
    } else {
        control_mode = "auto";
    }
    it = obj_get(root, "web_password");
    if (it && cJSON_IsString(it) && it->valuestring) {
        size_t l = strlen(it->valuestring);
        if (l >= 1 && l <= PASSWORD_MAX_LEN) web_password = it->valuestring;
        else web_password = DEFAULT_WEB_PASSWORD;
    } else {
        web_password = DEFAULT_WEB_PASSWORD;
    }
    auto_mode = json_int_or(root, "auto_mode", 0);
    if (!is_auto_mode(auto_mode)) auto_mode = 0;
    auto_setpoint_c = clampd(json_num_or(root, "auto_setpoint_c", 18.0), 5.0, 30.0);
    max_cmd_pct = (int)clampd(json_num_or(root, "max_cmd_pct", 100), 0, 100);
    manual_mode = json_int_or(root, "manual_mode", 0);
    if (!is_auto_mode(manual_mode)) manual_mode = 0;
    manual_setpoint = (int)clampd(json_num_or(root, "manual_setpoint", 0), 0, 100);
    has_manual_command = json_bool_or(root, "has_manual_command", false);

    hyst_enabled = json_int_or(root, "hyst_enabled", 1) ? 1 : 0;
    hyst_delta_c = clampd(json_num_or(root, "hyst_delta_c", 0.2), 0.1, 2.0);
    hyst_min_on_min = (int)clampd(json_num_or(root, "hyst_min_on_min", 10), 0, 120);
    hyst_min_off_min = (int)clampd(json_num_or(root, "hyst_min_off_min", 10), 0, 120);
    hyst_min_cmd_pct = (int)clampd(json_num_or(root, "hyst_min_cmd_pct", 10), 0, 50);
    text_trend_window_h = clampd(json_num_or(root, "text_trend_window_h", 2.0), 0.5, 6.0);

    web_watchdog_enabled = json_int_or(root, "web_watchdog_enabled", 1) ? 1 : 0;
    web_watchdog_hours = clampd(json_num_or(root, "web_watchdog_hours", 24.0), 1.0, 720.0);
    temp_stop_enabled = json_int_or(root, "temp_stop_enabled", 1) ? 1 : 0;
    temp_stop_c = clampd(json_num_or(root, "temp_stop_c", 20.0), 5.0, 40.0);

    DnConfig d = dn_defaults();
    d.day_setpoint = clampd(json_num_or(root, "dn_day_setpoint", d.day_setpoint), 5.0, 30.0);
    d.night_setpoint = clampd(json_num_or(root, "dn_night_setpoint", d.night_setpoint), 5.0, 30.0);
    cJSON *dhm = obj_get(root, "dn_day_start");
    if (dhm && cJSON_IsString(dhm) && dhm->valuestring) {
        std::string s = dhm->valuestring;
        int hm = parse_hm_str(&s);
        if (hm >= 0) d.day_start_min = hm;
    }
    dhm = obj_get(root, "dn_night_start");
    if (dhm && cJSON_IsString(dhm) && dhm->valuestring) {
        std::string s = dhm->valuestring;
        int hm = parse_hm_str(&s);
        if (hm >= 0) d.night_start_min = hm;
    }
    d.transition_h = clampd(json_num_or(root, "dn_transition_h", d.transition_h), 0.5, 12.0);
    d.steps = (int)clampd(json_num_or(root, "dn_steps", d.steps), 1, 24);
    if (!dn_schedule_valid(d.day_start_min, d.night_start_min, d.transition_h)) {
        d = dn_defaults();
    }
    dn = d;

    MPCVals vals;
    cJSON *raw_mpc = obj_get(root, "mpc");
    if (!raw_mpc || !cJSON_IsObject(raw_mpc)) raw_mpc = nullptr;
    if (raw_mpc) {
        if (obj_get(raw_mpc, "n_pred")) vals.n_pred = (int)clampd(json_num_or(raw_mpc, "n_pred", 12), 1, 48);
        if (obj_get(raw_mpc, "n_ctrl")) vals.n_ctrl = (int)clampd(json_num_or(raw_mpc, "n_ctrl", 6), 1, std::min(24, vals.n_pred));
        if (obj_get(raw_mpc, "delay_samples")) vals.delay_samples = (int)clampd(json_num_or(raw_mpc, "delay_samples", 0), 0, 24);
        if (obj_get(raw_mpc, "tau_outdoor_h")) vals.tau_outdoor_h = clampd(json_num_or(raw_mpc, "tau_outdoor_h", 18.0), 4.0, 72.0);
        if (obj_get(raw_mpc, "pred_weight_base")) vals.pred_weight_base = clampd(json_num_or(raw_mpc, "pred_weight_base", 1.35), 1.0, 3.0);
        if (obj_get(raw_mpc, "pred_weight_gain")) vals.pred_weight_gain = clampd(json_num_or(raw_mpc, "pred_weight_gain", 75.0), 1.0, 500.0);
        if (obj_get(raw_mpc, "cmd_weight_base")) vals.cmd_weight_base = clampd(json_num_or(raw_mpc, "cmd_weight_base", 0.8), 0.3, 1.0);
        if (obj_get(raw_mpc, "cmd_weight_gain")) vals.cmd_weight_gain = clampd(json_num_or(raw_mpc, "cmd_weight_gain", 0.075), 0.001, 5.0);
        if (obj_get(raw_mpc, "level_weight")) vals.level_weight = clampd(json_num_or(raw_mpc, "level_weight", 0.005), 0.0, 0.5);
    }
    if (vals.n_ctrl > vals.n_pred) vals.n_ctrl = vals.n_pred;

    ModeThermal legacy;
    if (raw_mpc) {
        legacy.tau_heating_h = clampd(json_num_or(raw_mpc, "tau_heating_h", legacy.tau_heating_h), 0.5, 12.0);
        legacy.gain_heating = clampd(json_num_or(raw_mpc, "gain_heating", legacy.gain_heating), 0.05, 0.95);
        legacy.gain_outdoor = clampd(json_num_or(raw_mpc, "gain_outdoor", legacy.gain_outdoor), 0.05, 0.95);
    }
    cJSON *raw_modes = obj_get(root, "mpc_modes");
    if (!raw_modes || !cJSON_IsObject(raw_modes)) raw_modes = nullptr;
    for (int i = 0; i < 3; ++i) {
        ModeThermal mv = legacy;
        int m = index_mode(i);
        if (raw_modes) {
            cJSON *rm = obj_get(raw_modes, mode_key(m));
            if (rm && cJSON_IsObject(rm)) {
                if (obj_get(rm, "tau_heating_h")) mv.tau_heating_h = clampd(json_num_or(rm, "tau_heating_h", mv.tau_heating_h), 0.5, 12.0);
                if (obj_get(rm, "gain_heating")) mv.gain_heating = clampd(json_num_or(rm, "gain_heating", mv.gain_heating), 0.05, 0.95);
                if (obj_get(rm, "gain_outdoor")) mv.gain_outdoor = clampd(json_num_or(rm, "gain_outdoor", mv.gain_outdoor), 0.05, 0.95);
            }
        }
        mode_params[i] = mv;
    }
    cJSON_Delete(root);
    mpc_vals = vals;
    apply_mode_to_mpc();
    reset_circulator_state();
    config_loaded = true;
}

MPCVals App::mpc_values_from_current() const { return mpc_vals; }

ModeThermal App::copy_mode_params(int idx) const {
    ModeThermal m;
    if (idx < 0 || idx >= 3) return m;
    m = mode_params[idx];
    m.tau_heating_h = clampd(m.tau_heating_h, 0.5, 12.0);
    m.gain_heating = clampd(m.gain_heating, 0.05, 0.95);
    m.gain_outdoor = clampd(m.gain_outdoor, 0.05, 0.95);
    return m;
}

MPCController App::build_mpc(const MPCVals &v, const ModeThermal &m) const {
    MPCParams p;
    p.n_pred = v.n_pred;
    p.n_ctrl = v.n_ctrl;
    p.delay_samples = v.delay_samples;
    p.tau_outdoor_h = v.tau_outdoor_h;
    p.pred_weight_base = v.pred_weight_base;
    p.pred_weight_gain = v.pred_weight_gain;
    p.cmd_weight_base = v.cmd_weight_base;
    p.cmd_weight_gain = v.cmd_weight_gain;
    p.level_weight = v.level_weight;
    p.tau_heating_h = m.tau_heating_h;
    p.gain_heating = m.gain_heating;
    p.gain_outdoor = m.gain_outdoor;
    MPCController c;
    c.init(p);
    return c;
}

void App::apply_mode_to_mpc() {
    mpc = build_mpc(mpc_vals, mode_params[mode_index(auto_mode)]);
}

void App::reset_circulator_state() {
    circulator_on = -1;
    has_circulator_last_switch = false;
    circulator_last_switch_ms = 0;
}

void App::reset_mpc_runtime() {
    int64_t now = now_ms();
    int u_pct = active_cmd_pct >= 0 ? active_cmd_pct : last_sent_setpoint;
    if (has_temp) {
        double tw = 0.0;
        if (!mpc.water_from_pct((double)u_pct, true, last_temp, &tw)) tw = last_temp;
        mpc.reset_water_history(tw);
        if (outdoor_sensor_ok(now)) mpc.reset_observer(last_temp, true, ext_temp);
        else mpc.reset_observer(last_temp, false, 0.0);
    } else {
        double tw = 0.0;
        if (!mpc.water_from_pct(30.0, false, 0.0, &tw)) tw = 30.0;
        mpc.reset_water_history(tw);
        mpc.reset_observer();
    }
}

std::string App::wind_dir_text() const {
    if (!has_wind_card && !has_wind_deg) return "--";
    std::string out;
    if (has_wind_card) out += wind_dir_card;
    if (has_wind_card && has_wind_deg) out += " ";
    if (has_wind_deg) {
        char buf[32];
        snprintf(buf, sizeof(buf), "%.1f°", wind_dir_deg);
        out += buf;
    }
    return out;
}

std::pair<double, std::string> App::day_night_setpoint_for(int64_t now_sec) const {
    int now = (int)(now_sec % 86400);
    if (now < 0) now += 86400;
    int day_s = dn.day_start_min * 60;
    int night_s = dn.night_start_min * 60;
    double dur_s = dn.transition_h * 3600.0;
    double half = dur_s / 2.0;
    int n_steps = dn.steps < 1 ? 1 : dn.steps;
    double day_sp = dn.day_setpoint;
    double night_sp = dn.night_setpoint;

    int d_day = (now - day_s) % 86400;
    if (d_day < 0) d_day += 86400;
    if (d_day >= 43200) d_day -= 86400;
    bool in_day = dur_s > 0 && (-half <= (double)d_day && (double)d_day < half);
    if (in_day) {
        double progress = ((double)d_day + half) / dur_s;
        int idx = (int)(progress * n_steps);
        if (idx < 0) idx = 0;
        if (idx >= n_steps) idx = n_steps - 1;
        double sp = night_sp + (day_sp - night_sp) * idx / (double)n_steps;
        return {sp, "transition nuit\xE2\x86\x92jour"};
    }
    bool is_day;
    if (day_s < night_s) is_day = (day_s <= now && now < night_s);
    else is_day = (now >= day_s || now < night_s);
    if (is_day) return {day_sp, "jour"};
    return {night_sp, "nuit"};
}

std::pair<double, std::string> App::current_day_night() const {
    time_t t = time(nullptr);
    struct tm tm_info;
    gmtime_r(&t, &tm_info);
    int sec = tm_info.tm_hour * 3600 + tm_info.tm_min * 60 + tm_info.tm_sec;
    return day_night_setpoint_for(sec);
}

// ---------------------------------------------------------------- config actions
static bool parse_dn_params(const std::map<std::string, std::string> &params,
                            const DnConfig &base, DnConfig *out, bool *changed_out,
                            std::string *err) {
    DnConfig d = base;
    bool changed = false;
    auto has = [&](const char *k, std::string *v) {
        auto it = params.find(k);
        if (it == params.end()) return false;
        *v = it->second;
        return true;
    };
    std::string raw;
    if (has("dn_day_setpoint", &raw)) {
        double v;
        if (!App::parse_number(raw, &v) || v < 5.0 || v > 30.0) {
            *err = "Erreur config : dn_day_setpoint invalide (5..30 °C)";
            return false;
        }
        d.day_setpoint = v;
        changed = true;
    }
    if (has("dn_night_setpoint", &raw)) {
        double v;
        if (!App::parse_number(raw, &v) || v < 5.0 || v > 30.0) {
            *err = "Erreur config : dn_night_setpoint invalide (5..30 °C)";
            return false;
        }
        d.night_setpoint = v;
        changed = true;
    }
    if (has("dn_day_start", &raw)) {
        int hm = parse_hm_str(&raw);
        if (hm < 0) {
            *err = "Erreur config : dn_day_start invalide (HH:MM)";
            return false;
        }
        d.day_start_min = hm;
        changed = true;
    }
    if (has("dn_night_start", &raw)) {
        int hm = parse_hm_str(&raw);
        if (hm < 0) {
            *err = "Erreur config : dn_night_start invalide (HH:MM)";
            return false;
        }
        d.night_start_min = hm;
        changed = true;
    }
    if (has("dn_transition_h", &raw)) {
        double v;
        if (!App::parse_number(raw, &v) || v < 0.5 || v > 12.0) {
            *err = "Erreur config : dn_transition_h hors bornes (0.5..12 h)";
            return false;
        }
        d.transition_h = v;
        changed = true;
    }
    if (has("dn_steps", &raw)) {
        int v;
        if (!App::parse_intval(raw, &v) || v < 1 || v > 24) {
            *err = "Erreur config : dn_steps hors bornes (1..24)";
            return false;
        }
        d.steps = v;
        changed = true;
    }
    if (changed && !dn_schedule_valid(d.day_start_min, d.night_start_min, d.transition_h)) {
        if (d.day_start_min == d.night_start_min) {
            *err = "Erreur config : heures de passage jour et nuit identiques";
        } else {
            char buf[160];
            snprintf(buf, sizeof(buf),
                     "Erreur config : duree de transition trop longue (max %.1f h pour ces heures)",
                     dn_max_transition_h(d.day_start_min, d.night_start_min));
            *err = buf;
        }
        return false;
    }
    *out = d;
    *changed_out = changed;
    return true;
}

bool App::apply_mpc_config(const std::map<std::string, std::string> &params) {
    AppLock lk(*this);
    MPCVals nv = mpc_vals;
    ModeThermal nm[3] = {copy_mode_params(0), copy_mode_params(1), copy_mode_params(2)};
    int nhyst_enabled = hyst_enabled;
    double nhyst_delta = hyst_delta_c;
    int nhyst_on = hyst_min_on_min;
    int nhyst_off = hyst_min_off_min;
    int nhyst_cmd = hyst_min_cmd_pct;
    double ntext_window = text_trend_window_h;
    bool changed = false;

    auto check_range = [&](const std::string &name, double v, const FieldDef &f) -> bool {
        if (v < f.lo || v > f.hi) {
            char buf[160];
            if (f.is_int) {
                snprintf(buf, sizeof(buf), "Erreur config : %s hors bornes (%.0f..%.0f)",
                         name.c_str(), f.lo, f.hi);
            } else {
                snprintf(buf, sizeof(buf), "Erreur config : %s hors bornes (%g..%g)",
                         name.c_str(), f.lo, f.hi);
            }
            config_msg = buf;
            return false;
        }
        return true;
    };

    for (const FieldDef &f : MPC_FIELD_DEFS) {
        auto it = params.find(f.name);
        if (it == params.end()) continue;
        double v;
        if (f.is_int) {
            int iv;
            if (!parse_intval(it->second, &iv)) {
                config_msg = std::string("Erreur config : ") + f.name + " invalide";
                return false;
            }
            if (!check_range(f.name, iv, f)) return false;
            if (std::string(f.name) == "n_pred") nv.n_pred = iv;
            else if (std::string(f.name) == "n_ctrl") nv.n_ctrl = iv;
            else if (std::string(f.name) == "delay_samples") nv.delay_samples = iv;
        } else {
            if (!parse_number(it->second, &v)) {
                config_msg = std::string("Erreur config : ") + f.name + " invalide";
                return false;
            }
            if (!check_range(f.name, v, f)) return false;
            std::string n = f.name;
            if (n == "tau_outdoor_h") nv.tau_outdoor_h = v;
            else if (n == "pred_weight_base") nv.pred_weight_base = v;
            else if (n == "pred_weight_gain") nv.pred_weight_gain = v;
            else if (n == "cmd_weight_base") nv.cmd_weight_base = v;
            else if (n == "cmd_weight_gain") nv.cmd_weight_gain = v;
            else if (n == "level_weight") nv.level_weight = v;
        }
        changed = true;
    }

    for (const FieldDef &f : MODE_MPC_FIELD_DEFS) {
        if (params.count(f.name)) {
            double v;
            if (!parse_number(params.at(f.name), &v)) {
                config_msg = std::string("Erreur config : ") + f.name + " invalide";
                return false;
            }
            if (!check_range(f.name, v, f)) return false;
            for (int i = 0; i < 3; ++i) {
                std::string n = f.name;
                if (n == "tau_heating_h") nm[i].tau_heating_h = v;
                else if (n == "gain_heating") nm[i].gain_heating = v;
                else if (n == "gain_outdoor") nm[i].gain_outdoor = v;
            }
            changed = true;
        }
    }
    for (int i = 0; i < 3; ++i) {
        int m = index_mode(i);
        for (const FieldDef &f : MODE_MPC_FIELD_DEFS) {
            std::string key = std::string(f.name) + "_" + mode_key(m);
            auto it = params.find(key);
            if (it == params.end()) continue;
            double v;
            if (!parse_number(it->second, &v)) {
                config_msg = "Erreur config : " + key + " invalide";
                return false;
            }
            if (!check_range(key, v, f)) return false;
            std::string n = f.name;
            if (n == "tau_heating_h") nm[i].tau_heating_h = v;
            else if (n == "gain_heating") nm[i].gain_heating = v;
            else if (n == "gain_outdoor") nm[i].gain_outdoor = v;
            changed = true;
        }
    }
    for (const FieldDef &f : EXTRA_FIELD_DEFS) {
        auto it = params.find(f.name);
        if (it == params.end()) continue;
        std::string name = f.name;
        if (f.is_int) {
            int v;
            if (!parse_intval(it->second, &v)) {
                config_msg = "Erreur config : " + name + " invalide";
                return false;
            }
            if (!check_range(name, v, f)) return false;
            if (name == "hyst_enabled") {
                nhyst_enabled = v ? 1 : 0;
            } else if (name == "hyst_min_on_min") nhyst_on = v;
            else if (name == "hyst_min_off_min") nhyst_off = v;
            else if (name == "hyst_min_cmd_pct") nhyst_cmd = v;
        } else {
            double v;
            if (!parse_number(it->second, &v)) {
                config_msg = "Erreur config : " + name + " invalide";
                return false;
            }
            if (!check_range(name, v, f)) return false;
            if (name == "hyst_delta_c") nhyst_delta = v;
            else if (name == "text_trend_window_h") ntext_window = v;
        }
        changed = true;
    }

    DnConfig new_dn;
    bool dn_changed = false;
    std::string dn_err;
    if (!parse_dn_params(params, dn_snapshot(), &new_dn, &dn_changed, &dn_err)) {
        config_msg = dn_err;
        return false;
    }
    if (dn_changed) changed = true;
    if (!changed) {
        config_msg = "Erreur config : aucun paramètre fourni";
        return false;
    }
    if (nv.n_ctrl > nv.n_pred) {
        config_msg = "Erreur config : Nu doit être <= Np";
        return false;
    }
    if (nv.n_pred < 1 || nv.n_pred > MAX_N_PRED || nv.n_ctrl < 1 ||
        nv.n_ctrl > MAX_N_CTRL || nv.n_ctrl > nv.n_pred ||
        nv.delay_samples < 0 || nv.delay_samples > MAX_DELAY) {
        config_msg = "Erreur config : paramètres MPC invalides";
        return false;
    }
    mpc_vals = nv;
    for (int i = 0; i < 3; ++i) mode_params[i] = nm[i];
    mpc = build_mpc(mpc_vals, mode_params[mode_index(auto_mode)]);
    hyst_enabled = nhyst_enabled;
    hyst_delta_c = nhyst_delta;
    hyst_min_on_min = nhyst_on;
    hyst_min_off_min = nhyst_off;
    hyst_min_cmd_pct = nhyst_cmd;
    text_trend_window_h = ntext_window;
    set_dn_config(new_dn);
    reset_circulator_state();
    reset_mpc_runtime();
    config_msg = "Configuration MPC appliquée";
    save_config();
    if ((control_mode == "auto" || control_mode == "day_night") && !failsafe_active) {
        next_periodic_ms = now_ms();
        has_next_periodic = true;
    }
    return true;
}

bool App::apply_security_config(const std::map<std::string, std::string> &params) {
    AppLock lk(*this);
    bool changed = false;
    if (params.count("web_watchdog_enabled")) {
        int v;
        if (!parse_intval(params.at("web_watchdog_enabled"), &v) || (v != 0 && v != 1)) {
            security_msg = "Erreur sécurité : activation veille web invalide (0/1)";
            return false;
        }
        web_watchdog_enabled = v;
        changed = true;
    }
    if (params.count("web_watchdog_hours")) {
        double v;
        if (!parse_number(params.at("web_watchdog_hours"), &v) || v < 1.0 || v > 720.0) {
            security_msg = "Erreur sécurité : durée sans connexion web invalide (1..720 h)";
            return false;
        }
        web_watchdog_hours = v;
        changed = true;
    }
    if (params.count("temp_stop_enabled")) {
        int v;
        if (!parse_intval(params.at("temp_stop_enabled"), &v) || (v != 0 && v != 1)) {
            security_msg = "Erreur sécurité : activation seuil température invalide (0/1)";
            return false;
        }
        temp_stop_enabled = v;
        changed = true;
    }
    if (params.count("temp_stop_c")) {
        double v;
        if (!parse_number(params.at("temp_stop_c"), &v) || v < 5.0 || v > 40.0) {
            security_msg = "Erreur sécurité : seuil température invalide (5..40 °C)";
            return false;
        }
        temp_stop_c = v;
        changed = true;
    }
    if (!changed) {
        security_msg = "Erreur sécurité : paramètres manquants";
        return false;
    }
    save_config();
    security_msg = "Paramètres de sécurité appliqués";
    return true;
}

bool App::apply_auto_config(const std::map<std::string, std::string> &params) {
    AppLock lk(*this);
    bool changed = false;
    bool mode_changed = false;
    int new_mode = auto_mode;
    double new_sp = auto_setpoint_c;
    int new_max = max_cmd_pct;

    auto it = params.find("mode");
    if (it == params.end()) it = params.find("auto_mode");
    if (it != params.end()) {
        int v;
        if (!parse_intval(it->second, &v) || !is_auto_mode(v)) {
            auto_msg = "Erreur : mode de commande invalide (0, 3 ou 4)";
            return false;
        }
        if (v != new_mode) {
            new_mode = v;
            mode_changed = true;
        }
        changed = true;
    }
    it = params.find("consigne");
    if (it == params.end()) it = params.find("setpoint");
    if (it != params.end()) {
        double v;
        if (!parse_number(it->second, &v) || v < 5.0 || v > 30.0) {
            auto_msg = "Erreur : consigne intérieure invalide (5..30 °C)";
            return false;
        }
        new_sp = v;
        changed = true;
    }
    it = params.find("max_cmd");
    if (it == params.end()) it = params.find("max");
    if (it != params.end()) {
        int v;
        if (!parse_intval(it->second, &v) || v < 0 || v > 100) {
            auto_msg = "Erreur : commande max invalide (0..100 %)";
            return false;
        }
        new_max = v;
        changed = true;
    }
    if (!changed) {
        auto_msg = "Erreur : paramètres de régulation manquants";
        return false;
    }
    auto_mode = new_mode;
    auto_setpoint_c = new_sp;
    max_cmd_pct = new_max;
    if (mode_changed) mpc = build_mpc(mpc_vals, mode_params[mode_index(auto_mode)]);
    control_mode = "auto";
    has_next_auto = false;
    has_last_manual_mode = false;
    has_manual_command = false;
    failsafe_active = false;
    pending_group1.active = false;
    pending_group2.active = false;
    next_periodic_ms = now_ms();
    has_next_periodic = true;
    reset_circulator_state();
    reset_mpc_runtime();
    char buf[200];
    snprintf(buf, sizeof(buf), "Régulation activée : mode %s, consigne %.1f °C, commande max %d %%",
             mode_name(auto_mode), auto_setpoint_c, max_cmd_pct);
    auto_msg = buf;
    save_config();
    return true;
}

bool App::apply_day_night_config(const std::map<std::string, std::string> &params) {
    AppLock lk(*this);
    DnConfig new_dn;
    bool dn_changed = false;
    std::string err;
    if (!parse_dn_params(params, dn_snapshot(), &new_dn, &dn_changed, &err)) {
        auto_msg = err;
        return false;
    }
    int new_mode = auto_mode;
    bool mode_changed = false;
    auto it = params.find("mode");
    if (it == params.end()) it = params.find("auto_mode");
    if (it != params.end()) {
        int v;
        if (!parse_intval(it->second, &v) || !is_auto_mode(v)) {
            auto_msg = "Erreur : mode de commande invalide (0, 3 ou 4)";
            return false;
        }
        if (v != new_mode) {
            new_mode = v;
            mode_changed = true;
        }
    }
    int new_max = max_cmd_pct;
    if (params.count("max_cmd")) {
        int v;
        if (!parse_intval(params.at("max_cmd"), &v) || v < 0 || v > 100) {
            auto_msg = "Erreur : commande max invalide (0..100 %)";
            return false;
        }
        new_max = v;
    } else if (params.count("max")) {
        int v;
        if (!parse_intval(params.at("max"), &v) || v < 0 || v > 100) {
            auto_msg = "Erreur : commande max invalide (0..100 %)";
            return false;
        }
        new_max = v;
    }
    set_dn_config(new_dn);
    auto_mode = new_mode;
    max_cmd_pct = new_max;
    if (mode_changed) mpc = build_mpc(mpc_vals, mode_params[mode_index(auto_mode)]);
    control_mode = "day_night";
    has_next_auto = false;
    has_last_manual_mode = false;
    has_manual_command = false;
    failsafe_active = false;
    pending_group1.active = false;
    pending_group2.active = false;
    next_periodic_ms = now_ms();
    has_next_periodic = true;
    reset_circulator_state();
    reset_mpc_runtime();
    mpc_status = "Jour/Nuit : en attente";
    char h1[16], h2[16];
    snprintf(h1, sizeof(h1), "%02d:%02d", dn.day_start_min / 60, dn.day_start_min % 60);
    snprintf(h2, sizeof(h2), "%02d:%02d", dn.night_start_min / 60, dn.night_start_min % 60);
    char buf[260];
    snprintf(buf, sizeof(buf),
             "Mode Jour/Nuit activé : jour %.1f °C (passage nuit→jour %s), nuit %.1f °C "
             "(passage jour→nuit %s), rampe montée %.1f h en %d pas (descente directe)",
             dn.day_setpoint, h1, dn.night_setpoint, h2, dn.transition_h, dn.steps);
    auto_msg = buf;
    save_config();
    return true;
}

bool App::enter_stop_mode() {
    AppLock lk(*this);
    bool was_stop = (control_mode == "stop");
    control_mode = "stop";
    has_next_periodic = false;
    has_next_auto = false;
    has_last_manual_mode = false;
    failsafe_active = false;
    has_manual_command = false;
    pending_group1.active = false;
    pending_group2.active = false;
    reset_circulator_state();
    if (!was_stop) {
        pending_group1.active = true;
        pending_group1.mode = 4;
        pending_group1.setpoint = 0;
        pending_group1.source = "stop";
        cmd_status = "HORS GEL 0% (arrêt) : commande reçue";
        mpc_status = "Mode Arrêt : HORS GEL 0 % puis plus aucune commande";
        auto_msg = "Mode Arrêt activé : HORS GEL 0 % envoyé puis plus aucune commande";
    } else {
        mpc_status = "Mode Arrêt : aucun envoi de commande";
        auto_msg = "Mode Arrêt déjà actif : aucun envoi de commande";
    }
    save_config();
    return true;
}

bool App::schedule_command(const std::map<std::string, std::string> &params) {
    AppLock lk(*this);
    auto im = params.find("mode");
    auto is = params.find("consigne");
    int mode = -1, setpoint = -1;
    if (im == params.end() || !parse_intval(im->second, &mode) || !is_auto_mode(mode)) {
        cmd_status = "Erreur : mode invalide";
        return false;
    }
    if (is == params.end() || !parse_intval(is->second, &setpoint) ||
        setpoint < 0 || setpoint > 100) {
        cmd_status = "Erreur : consigne invalide (0..100)";
        return false;
    }
    control_mode = "manual";
    manual_mode = mode;
    manual_setpoint = setpoint;
    has_manual_command = true;
    pending_group2.active = false;
    pending_group1.active = true;
    pending_group1.mode = mode;
    pending_group1.setpoint = setpoint;
    pending_group1.source = "manual";
    has_next_periodic = false;
    has_next_auto = false;
    failsafe_active = false;
    char buf[160];
    snprintf(buf, sizeof(buf), "Régulation désactivée (manuel %s %d%%)", mode_name(mode), setpoint);
    mpc_status = buf;
    snprintf(buf, sizeof(buf), "%s %d%% : commande reçue", mode_name(mode), setpoint);
    cmd_status = buf;
    save_config();
    return true;
}

// ---------------------------------------------------------------- estimator
static void stats_add(EstimStats &st, const double x[4], double y) {
    st.n++;
    for (int i = 0; i < 4; ++i) {
        double xi = x[i];
        st.xty[i] += xi * y;
        int base = i * 4;
        for (int j = 0; j < 4; ++j) st.xtx[base + j] += xi * x[j];
    }
    st.yty += y * y;
}

static EstimResult stats_estimate(const EstimStats &st) {
    EstimResult r;
    if (st.n < ESTIM_MIN_SAMPLES) return r;
    double M[4][8];
    for (int i = 0; i < 4; ++i) {
        for (int j = 0; j < 8; ++j) M[i][j] = 0.0;
        for (int j = 0; j < 4; ++j) M[i][j] = st.xtx[i * 4 + j];
        M[i][4 + i] = 1.0;
    }
    for (int col = 0; col < 4; ++col) {
        int piv = col;
        double best = std::fabs(M[col][col]);
        for (int r2 = col + 1; r2 < 4; ++r2) {
            double v = std::fabs(M[r2][col]);
            if (v > best) {
                best = v;
                piv = r2;
            }
        }
        if (best < 1e-12) return r;
        if (piv != col) {
            for (int j = 0; j < 8; ++j) std::swap(M[col][j], M[piv][j]);
        }
        double inv_p = 1.0 / M[col][col];
        for (int j = 0; j < 8; ++j) M[col][j] *= inv_p;
        for (int r2 = 0; r2 < 4; ++r2) {
            if (r2 == col) continue;
            double f = M[r2][col];
            if (f != 0.0) {
                for (int j = 0; j < 8; ++j) M[r2][j] -= f * M[col][j];
            }
        }
    }
    double theta[4];
    for (int i = 0; i < 4; ++i) {
        double total = 0.0;
        for (int j = 0; j < 4; ++j) total += M[i][4 + j] * st.xty[j];
        theta[i] = total;
    }
    double ss = 0.0;
    for (int i = 0; i < 4; ++i) ss += theta[i] * st.xty[i];
    double sse = st.yty - ss;
    if (sse < 0.0) sse = 0.0;
    int dof = st.n - 4;
    if (dof <= 0) return r;
    double sigma2 = sse / dof;
    double var_a = sigma2 * M[0][4];
    double var_b = sigma2 * M[1][5];
    double cov_ab = sigma2 * M[0][5];
    if (var_a < 0.0) var_a = 0.0;
    if (var_b < 0.0) var_b = 0.0;
    double a = theta[0];
    double b = theta[1];
    if (a <= 0.000001 || a >= 0.999999) return r;
    double loga = std::log(a);
    double dt_h = ESTIM_SAMPLE_MS / 3600000.0;
    double tau = -dt_h / loga;
    if (!std::isfinite(tau) || tau <= 0.02 || tau > 500.0) return r;
    double denom = 1.0 - a;
    double gain = b / denom;
    if (!std::isfinite(gain) || std::fabs(gain) > 10.0) return r;
    double sigma_a = std::sqrt(var_a);
    double dtau_da = dt_h / (a * loga * loga);
    double tau_sigma = std::fabs(dtau_da) * sigma_a;
    double dg_db = 1.0 / denom;
    double dg_da = b / (denom * denom);
    double var_g = dg_db * dg_db * var_b + dg_da * dg_da * var_a +
                   2.0 * dg_da * dg_db * cov_ab;
    if (var_g < 0.0) var_g = 0.0;
    double gain_sigma = std::sqrt(var_g);
    if (!std::isfinite(tau_sigma) || !std::isfinite(gain_sigma) ||
        std::fabs(tau_sigma) > 1e20 || std::fabs(gain_sigma) > 1e20) {
        return r;
    }
    r.ready = true;
    r.tau = tau;
    r.tau_sigma = tau_sigma;
    r.gain = gain;
    r.gain_sigma = gain_sigma;
    return r;
}

void App::load_estim() {
    std::string raw;
    if (!nvs_load_str("estim", &raw)) return;
    cJSON *root = cJSON_Parse(raw.c_str());
    if (!root || !cJSON_IsObject(root)) {
        if (root) cJSON_Delete(root);
        return;
    }
    auto load_st = [&](const char *key, EstimStats &st) {
        cJSON *o = obj_get(root, key);
        if (!o || !cJSON_IsObject(o)) return;
        int n = json_int_or(o, "n", 0);
        cJSON *xtx = obj_get(o, "xtx");
        cJSON *xty = obj_get(o, "xty");
        if (n < 0 || !xtx || !cJSON_IsArray(xtx) || cJSON_GetArraySize(xtx) != 16 ||
            !xty || !cJSON_IsArray(xty) || cJSON_GetArraySize(xty) != 4) {
            return;
        }
        EstimStats tmp;
        tmp.n = n;
        for (int i = 0; i < 16; ++i) {
            cJSON *it = cJSON_GetArrayItem(xtx, i);
            if (!cJSON_IsNumber(it)) return;
            tmp.xtx[i] = it->valuedouble;
        }
        for (int i = 0; i < 4; ++i) {
            cJSON *it = cJSON_GetArrayItem(xty, i);
            if (!cJSON_IsNumber(it)) return;
            tmp.xty[i] = it->valuedouble;
        }
        tmp.yty = json_num_or(o, "yty", 0.0);
        st = tmp;
    };
    load_st("heat", estim_heat);
    load_st("text", estim_text);
    cJSON_Delete(root);
}

void App::init_estimator() {
    estim_heat = EstimStats();
    estim_text = EstimStats();
    estim_cache = EstimCache();
    estim_cache.last_save_ms = now_ms();
    load_estim();
}

void App::save_estim() {
    cJSON *root = cJSON_CreateObject();
    auto save_st = [&](const char *key, const EstimStats &st) {
        cJSON *o = cJSON_AddObjectToObject(root, key);
        cJSON_AddNumberToObject(o, "n", st.n);
        cJSON *xtx = cJSON_AddArrayToObject(o, "xtx");
        for (int i = 0; i < 16; ++i) cJSON_AddItemToArray(xtx, cJSON_CreateNumber(st.xtx[i]));
        cJSON *xty = cJSON_AddArrayToObject(o, "xty");
        for (int i = 0; i < 4; ++i) cJSON_AddItemToArray(xty, cJSON_CreateNumber(st.xty[i]));
        cJSON_AddNumberToObject(o, "yty", st.yty);
    };
    save_st("heat", estim_heat);
    save_st("text", estim_text);
    char *s = cJSON_PrintUnformatted(root);
    if (s) {
        nvs_save_str("estim", s);
        cJSON_free(s);
    }
    cJSON_Delete(root);
    estim_cache.dirty = false;
    estim_cache.last_save_ms = now_ms();
}

void App::update_estimator(int64_t now) {
    if (estim_cache.next_ms < 0) estim_cache.next_ms = now + ESTIM_SAMPLE_MS;
    if (estim_cache.dirty &&
        now - estim_cache.last_save_ms >= ESTIM_SAVE_PERIOD_MS) {
        save_estim();
    }
    if (now < estim_cache.next_ms) return;
    int64_t next = estim_cache.next_ms + ESTIM_SAMPLE_MS;
    if (now >= next) next = now + ESTIM_SAMPLE_MS;
    estim_cache.next_ms = next;
    if (!has_temp || !has_ext_temp || !indoor_sensor_ok(now) || !outdoor_sensor_ok(now)) {
        estim_cache.has_prev_time = false;
        return;
    }
    double tint = last_temp;
    double text = ext_temp;
    double u_pct = active_cmd_pct >= 0 ? (double)active_cmd_pct : 0.0;
    double teau = mpc.effective_water_temp(u_pct, tint);
    if (estim_cache.has_prev_time && estim_cache.has_prev_tint) {
        double dt_s = (now - estim_cache.prev_time_ms) / 1000.0;
        double max_dt = (ESTIM_SAMPLE_MS / 1000.0) * 2.5;
        if (dt_s > 0.0 && dt_s <= max_dt) {
            double y = (tint - 20.0) / 10.0;
            double p_tint = (estim_cache.prev_tint - 20.0) / 10.0;
            double p_teau = (estim_cache.prev_teau - 20.0) / 10.0;
            double p_text = (estim_cache.prev_text - 20.0) / 10.0;
            if (estim_cache.has_prev_cmd && estim_cache.prev_cmd > 10.0) {
                double x[4] = {p_tint, p_teau, p_text, 1.0};
                stats_add(estim_heat, x, y);
                estim_cache.dirty = true;
                estim_cache.cache_dirty = true;
            }
            double rate = std::fabs(text - estim_cache.prev_text) / dt_s * 3600.0;
            if (rate >= ESTIM_TEXT_RATE_MIN) {
                double x[4] = {p_tint, p_text, p_teau, 1.0};
                stats_add(estim_text, x, y);
                estim_cache.dirty = true;
                estim_cache.cache_dirty = true;
            }
        }
    }
    estim_cache.prev_time_ms = now;
    estim_cache.has_prev_time = true;
    estim_cache.prev_tint = tint;
    estim_cache.has_prev_tint = true;
    estim_cache.prev_text = text;
    estim_cache.has_prev_text = true;
    estim_cache.prev_teau = teau;
    estim_cache.has_prev_teau = true;
    estim_cache.prev_cmd = u_pct;
    estim_cache.has_prev_cmd = true;
}

std::string App::estim_json() {
    if (estim_cache.cache_dirty) {
        estim_cache.heat = stats_estimate(estim_heat);
        estim_cache.text = stats_estimate(estim_text);
        estim_cache.cache_dirty = false;
    }
    char buf[512];
    auto item = [](char *out, size_t sz, int n, const EstimResult &r) {
        if (!r.ready) {
            snprintf(out, sz, "{\"n\":%d,\"ready\":false}", n);
        } else {
            snprintf(out, sz,
                     "{\"n\":%d,\"ready\":true,\"tau\":%.4f,\"tau_sigma\":%.4f,"
                     "\"gain\":%.6f,\"gain_sigma\":%.6f}",
                     n, r.tau, r.tau_sigma, r.gain, r.gain_sigma);
        }
    };
    char h[240], t[240];
    item(h, sizeof(h), estim_heat.n, estim_cache.heat);
    item(t, sizeof(t), estim_text.n, estim_cache.text);
    snprintf(buf, sizeof(buf), "{\"heat\":%s,\"text\":%s}", h, t);
    return buf;
}

void App::init_runtime() {
    history_head = 0;
    history_count = 0;
    for (int i = 0; i < HISTORY_MAX_SAMPLES; ++i) {
        history_t[i] = 0;
        history_in[i] = TEMP_SENTINEL;
        history_out[i] = TEMP_SENTINEL;
        history_cmd[i] = CMD_SENTINEL;
        history_tw[i] = TEMP_SENTINEL;
    }
    init_estimator();
}

// ---------------------------------------------------------------- history
void App::record_history_sample(int64_t now) {
    history_t[history_head] = now;
    history_in[history_head] = has_temp ? (int16_t)lround(last_temp * 100.0) : TEMP_SENTINEL;
    history_out[history_head] = has_ext_temp ? (int16_t)lround(ext_temp * 100.0) : TEMP_SENTINEL;
    if (active_cmd_pct < 0) {
        history_cmd[history_head] = CMD_SENTINEL;
        history_tw[history_head] = TEMP_SENTINEL;
    } else {
        history_cmd[history_head] = (int16_t)active_cmd_pct;
        double tw = (active_cmd_pct + mpc.water_offset_c) / mpc.water_gain;
        history_tw[history_head] = (int16_t)lround(tw * 100.0);
    }
    history_head = (history_head + 1) % HISTORY_MAX_SAMPLES;
    if (history_count < HISTORY_MAX_SAMPLES) history_count++;
}

double App::estimate_text_slope_c_per_h(int64_t now, int64_t window_ms) const {
    if (history_count < 3) return 0.0;
    int start = (history_head - history_count) % HISTORY_MAX_SAMPLES;
    if (start < 0) start += HISTORY_MAX_SAMPLES;
    int n = 0;
    double st = 0.0, sy = 0.0, stt = 0.0, sty = 0.0;
    for (int k = 0; k < history_count; ++k) {
        int idx = (start + k) % HISTORY_MAX_SAMPLES;
        int64_t age_ms = now - history_t[idx];
        if (age_ms < 0 || age_ms > window_ms) continue;
        int16_t raw = history_out[idx];
        if (raw == TEMP_SENTINEL) continue;
        double t_s = -age_ms / 1000.0;
        double y = raw / 100.0;
        n++;
        st += t_s;
        sy += y;
        stt += t_s * t_s;
        sty += t_s * y;
    }
    if (n < 3) return 0.0;
    double denom = n * stt - st * st;
    if (denom <= 1e-6) return 0.0;
    double slope_c_s = (n * sty - st * sy) / denom;
    return slope_c_s * 3600.0;
}

// ---------------------------------------------------------------- boot log
void App::load_boot_log() {
    boot_log.clear();
    std::string raw;
    if (!nvs_load_str("boots", &raw)) return;
    cJSON *root = cJSON_Parse(raw.c_str());
    if (!root) return;
    if (cJSON_IsArray(root)) {
        int n = cJSON_GetArraySize(root);
        int start = n > BOOT_LOG_MAX ? n - BOOT_LOG_MAX : 0;
        for (int i = start; i < n; ++i) {
            cJSON *item = cJSON_GetArrayItem(root, i);
            if (!cJSON_IsArray(item) || cJSON_GetArraySize(item) < 2) continue;
            cJSON *c = cJSON_GetArrayItem(item, 0);
            cJSON *t = cJSON_GetArrayItem(item, 1);
            BootEntry e;
            if (cJSON_IsString(c) && c->valuestring) e.cause = c->valuestring;
            else e.cause = "UNKNOWN";
            if (cJSON_IsNumber(t)) {
                e.has_time = true;
                e.epoch_s = (int64_t)t->valuedouble;
            }
            boot_log.push_back(e);
        }
    }
    cJSON_Delete(root);
}

void App::save_boot_log() {
    cJSON *root = cJSON_CreateArray();
    for (const auto &e : boot_log) {
        cJSON *item = cJSON_CreateArray();
        cJSON_AddItemToArray(item, cJSON_CreateString(e.cause.c_str()));
        if (e.has_time) cJSON_AddItemToArray(item, cJSON_CreateNumber((double)e.epoch_s));
        else cJSON_AddItemToArray(item, cJSON_CreateNull());
        cJSON_AddItemToArray(root, item);
    }
    char *s = cJSON_PrintUnformatted(root);
    if (s) {
        nvs_save_str("boots", s);
        cJSON_free(s);
    }
    cJSON_Delete(root);
}

static const char *reset_cause_code(esp_reset_reason_t r) {
    switch (r) {
        case ESP_RST_TASK_WDT:
        case ESP_RST_INT_WDT:
        case ESP_RST_WDT:
            return "WDT";
        case ESP_RST_POWERON:
            return "PWRON";
        case ESP_RST_PANIC:
        case ESP_RST_BROWNOUT:
            return "HARD";
        case ESP_RST_SW:
            return "SOFT";
        case ESP_RST_DEEPSLEEP:
            return "DEEPSLEEP";
        default:
            return "UNKNOWN";
    }
}

void App::record_boot(int64_t ticks_ms, int reset_cause) {
    load_boot_log();
    boot_start_ticks_ms = ticks_ms;
    has_boot_start_ticks = true;
    boot_log_stamped = false;
    BootEntry e;
    e.cause = reset_cause_code((esp_reset_reason_t)reset_cause);
    boot_log.push_back(e);
    while ((int)boot_log.size() > BOOT_LOG_MAX) boot_log.erase(boot_log.begin());
    boot_log_index = (int)boot_log.size() - 1;
    save_boot_log();
    ESP_LOGI(TAG, "BOOT %s", e.cause.c_str());
}

void App::stamp_boot_log() {
    if (boot_log_stamped) return;
    if (!has_boot_start_ticks || boot_log_index < 0) return;
    int64_t now = now_ms();
    int64_t elapsed_ms = now - boot_start_ticks_ms;
    int64_t epoch_s = (int64_t)time(nullptr) - elapsed_ms / 1000;
    if (boot_log_index < (int)boot_log.size()) {
        boot_log[boot_log_index].has_time = true;
        boot_log[boot_log_index].epoch_s = epoch_s;
    }
    boot_log_stamped = true;
    save_boot_log();
}

// ---------------------------------------------------------------- auth
bool App::password_ok(const std::string &candidate) const {
    AppLock lk(*this);
    const std::string &b = web_password;
    if (candidate.size() != b.size()) return false;
    unsigned char diff = 0;
    for (size_t i = 0; i < candidate.size(); ++i) {
        diff |= (unsigned char)(candidate[i] ^ b[i]);
    }
    return diff == 0;
}

std::string App::create_session() {
    AppLock lk(*this);
    int64_t now = now_ms();
    sessions.erase(std::remove_if(sessions.begin(), sessions.end(),
                                  [&](const Session &s) {
                                      return now - s.last_ms > SESSION_TTL_MS;
                                  }),
                   sessions.end());
    session_seq++;
    char tok[32];
    uint32_t r[3];
    for (int i = 0; i < 3; ++i) r[i] = esp_random();
    snprintf(tok, sizeof(tok), "%08x%08x%08x", (unsigned)r[0], (unsigned)r[1],
             (unsigned)r[2]);
    while ((int)sessions.size() >= MAX_SESSIONS) {
        auto oldest = sessions.begin();
        for (auto it = sessions.begin(); it != sessions.end(); ++it) {
            if (it->last_ms < oldest->last_ms) oldest = it;
        }
        sessions.erase(oldest);
    }
    Session s;
    s.token = tok;
    s.last_ms = now;
    sessions.push_back(s);
    return s.token;
}

bool App::session_valid(const std::string &token) {
    AppLock lk(*this);
    if (token.empty()) return false;
    int64_t now = now_ms();
    for (auto it = sessions.begin(); it != sessions.end(); ++it) {
        if (it->token == token) {
            if (now - it->last_ms > SESSION_TTL_MS) {
                sessions.erase(it);
                return false;
            }
            it->last_ms = now;
            return true;
        }
    }
    return false;
}

void App::destroy_session(const std::string &token) {
    AppLock lk(*this);
    sessions.erase(std::remove_if(sessions.begin(), sessions.end(),
                                  [&](const Session &s) { return s.token == token; }),
                   sessions.end());
}

void App::invalidate_sessions_except(const std::string &keep) {
    AppLock lk(*this);
    sessions.erase(std::remove_if(sessions.begin(), sessions.end(),
                                  [&](const Session &s) { return s.token != keep; }),
                   sessions.end());
}

// ---------------------------------------------------------------- sensor status
bool App::indoor_sensor_ok(int64_t now) const {
    if (!has_temp || !has_last_int_ms) return false;
    return now - last_int_ms <= INDOOR_STALE_MS;
}

bool App::outdoor_sensor_ok(int64_t now) const {
    if (!has_ext_temp || !has_last_ext_ms) return false;
    return now - last_ext_ms <= OUTDOOR_STALE_MS;
}

bool App::indoor_sensor_lost(int64_t now) const {
    if (has_last_int_ms) return now - last_int_ms > INDOOR_STALE_MS;
    return now - boot_ms > INDOOR_STALE_MS;
}

std::string App::status_text() {
    if (pending_group2.active) {
        int64_t rem_us = pending_group2.deadline_us - now_us();
        int64_t rem_s = rem_us > 0 ? (rem_us + 999999) / 1000000 : 0;
        char buf[200];
        snprintf(buf, sizeof(buf), "%s (groupe 2 dans %lld s)", cmd_status.c_str(),
                 (long long)rem_s);
        return buf;
    }
    return cmd_status;
}

std::string App::elapsed_text() {
    if (!has_last_cmd_start) return "--";
    int64_t elapsed_ms = now_ms() - last_cmd_start_ms;
    if (elapsed_ms < 0) elapsed_ms = 0;
    int64_t total_s = elapsed_ms / 1000;
    char buf[64];
    snprintf(buf, sizeof(buf), "%lld min %02lld s", (long long)(total_s / 60),
             (long long)(total_s % 60));
    return buf;
}

std::string App::next_cmd_text(int64_t now) {
    bool has_target = false;
    int64_t target = 0;
    if (control_mode == "auto" || control_mode == "day_night") {
        has_target = has_next_periodic;
        target = next_periodic_ms;
    } else if (control_mode == "manual") {
        has_target = has_next_auto;
        target = next_auto_ms;
    }
    if (!has_target) return "--";
    int64_t rem_ms = target - now;
    if (rem_ms <= 0) return "imminente";
    int64_t rem_s = (rem_ms + 999) / 1000;
    char buf[64];
    snprintf(buf, sizeof(buf), "%lld min %02lld s", (long long)(rem_s / 60),
             (long long)(rem_s % 60));
    return buf;
}

static std::string fmt2(bool has, double v) {
    if (!has) return "--";
    char buf[32];
    snprintf(buf, sizeof(buf), "%.2f", v);
    return buf;
}

static std::string temp_unit_text(const std::string &unit) {
    std::string u = unit.empty() ? "C" : unit;
    if (u.size() == 1) return "°" + u;
    return u;
}

static void add_str_or_null(cJSON *obj, const char *key, const std::string &v) {
    cJSON_AddStringToObject(obj, key, v.c_str());
}

std::string App::stream_data_json(bool is_admin, bool full) {
    AppLock lk(*this);
    int64_t now = now_ms();
    cJSON *root = cJSON_CreateObject();
    add_str_or_null(root, "utc", utc_now_str());
    cJSON_AddNumberToObject(root, "valid_count", valid_count);
    add_str_or_null(root, "last_read_utc", last_read_utc);
    add_str_or_null(root, "int_temp", fmt2(has_temp, last_temp));
    add_str_or_null(root, "int_hum", fmt2(has_hum, last_hum));
    add_str_or_null(root, "int_press", fmt2(has_press, last_press));
    add_str_or_null(root, "ext_temp", fmt2(has_ext_temp, ext_temp));
    add_str_or_null(root, "ext_unit", temp_unit_text(ext_temp_unit));
    add_str_or_null(root, "ext_hum", fmt2(has_ext_hum, ext_hum));
    add_str_or_null(root, "wind_act", fmt2(has_wind_act, wind_speed_act));
    add_str_or_null(root, "wind_avg", fmt2(has_wind_avg, wind_speed_avg));
    add_str_or_null(root, "wind_max", fmt2(has_wind_max, wind_speed_max));
    add_str_or_null(root, "wind_unit", wind_speed_unit);
    add_str_or_null(root, "wind_dir", wind_dir_text());
    add_str_or_null(root, "ext_last_utc", ext_last_read_utc);
    add_str_or_null(root, "err", has_error ? last_error : std::string("Aucune"));
    add_str_or_null(root, "status", status_text());
    add_str_or_null(root, "elapsed", elapsed_text());
    add_str_or_null(root, "control_mode", control_mode);
    cJSON_AddNumberToObject(root, "auto_mode", auto_mode);
    cJSON_AddNumberToObject(root, "auto_setpoint", auto_setpoint_c);
    cJSON_AddNumberToObject(root, "max_cmd", max_cmd_pct);
    cJSON_AddNumberToObject(root, "manual_mode", manual_mode);
    cJSON_AddNumberToObject(root, "manual_setpoint", manual_setpoint);
    cJSON_AddNumberToObject(root, "dn_day_setpoint", dn.day_setpoint);
    cJSON_AddNumberToObject(root, "dn_night_setpoint", dn.night_setpoint);
    char hm[16];
    snprintf(hm, sizeof(hm), "%02d:%02d", dn.day_start_min / 60, dn.day_start_min % 60);
    add_str_or_null(root, "dn_day_start", hm);
    snprintf(hm, sizeof(hm), "%02d:%02d", dn.night_start_min / 60, dn.night_start_min % 60);
    add_str_or_null(root, "dn_night_start", hm);
    cJSON_AddNumberToObject(root, "dn_transition_h", dn.transition_h);
    cJSON_AddNumberToObject(root, "dn_steps", dn.steps);
    auto dn_cur = current_day_night();
    cJSON_AddNumberToObject(root, "dn_current_setpoint", dn_cur.first);
    add_str_or_null(root, "dn_phase", dn_cur.second);
    if (control_mode == "auto") cJSON_AddNumberToObject(root, "effective_setpoint", auto_setpoint_c);
    else if (control_mode == "day_night") cJSON_AddNumberToObject(root, "effective_setpoint", dn_cur.first);
    else cJSON_AddNullToObject(root, "effective_setpoint");
    add_str_or_null(root, "mpc_status", mpc_status);
    std::string model = has_last_auto_model ? last_auto_model : mpc.last_model;
    std::string model_text = model == "reduced" ? "Tint seul" : (model == "full" ? "complet" : model);
    add_str_or_null(root, "mpc_model", model_text);
    if (has_last_auto_pct) cJSON_AddNumberToObject(root, "mpc_last", last_auto_pct);
    else cJSON_AddNullToObject(root, "mpc_last");
    cJSON_AddBoolToObject(root, "indoor_ok", indoor_sensor_ok(now));
    cJSON_AddBoolToObject(root, "outdoor_ok", outdoor_sensor_ok(now));
    if (active_cmd_pct < 0) {
        cJSON_AddNullToObject(root, "active_cmd");
        cJSON_AddNullToObject(root, "active_tw");
        cJSON_AddNullToObject(root, "active_tw_theory");
    } else {
        cJSON_AddNumberToObject(root, "active_cmd", active_cmd_pct);
        double tw = 0.0;
        if (mpc.water_from_pct((double)active_cmd_pct, has_temp, last_temp, &tw))
            cJSON_AddNumberToObject(root, "active_tw", tw);
        else
            cJSON_AddNullToObject(root, "active_tw");
        double tw_th = ((double)active_cmd_pct + mpc.water_offset_c) / mpc.water_gain;
        cJSON_AddNumberToObject(root, "active_tw_theory", tw_th);
    }
    if (!hyst_enabled || circulator_on < 0) cJSON_AddNullToObject(root, "circulator_on");
    else cJSON_AddBoolToObject(root, "circulator_on", circulator_on != 0);
    cJSON_AddNumberToObject(root, "text_trend_c_per_h", last_text_slope_c_per_h);
    add_str_or_null(root, "next_cmd", next_cmd_text(now));
    add_str_or_null(root, "config_msg", config_msg);
    add_str_or_null(root, "auto_msg", auto_msg);
    cJSON *bl = cJSON_AddArrayToObject(root, "boot_log");
    for (const auto &e : boot_log) {
        cJSON *item = cJSON_CreateObject();
        cJSON_AddItemToArray(bl, item);
        cJSON_AddStringToObject(item, "cause", e.cause.c_str());
        if (e.has_time) cJSON_AddStringToObject(item, "time", utc_str_from_epoch(e.epoch_s).c_str());
        else cJSON_AddNullToObject(item, "time");
    }
    cJSON_AddNumberToObject(root, "web_watchdog_enabled", web_watchdog_enabled ? 1 : 0);
    cJSON_AddNumberToObject(root, "web_watchdog_hours", web_watchdog_hours);
    cJSON_AddNumberToObject(root, "temp_stop_enabled", temp_stop_enabled ? 1 : 0);
    cJSON_AddNumberToObject(root, "temp_stop_c", temp_stop_c);
    add_str_or_null(root, "security_msg", security_msg);
    add_str_or_null(root, "safety_status", safety_status);
    if (is_admin && full) {
        cJSON *mp = cJSON_AddObjectToObject(root, "mpc_params");
        cJSON_AddNumberToObject(mp, "n_pred", mpc_vals.n_pred);
        cJSON_AddNumberToObject(mp, "n_ctrl", mpc_vals.n_ctrl);
        cJSON_AddNumberToObject(mp, "delay_samples", mpc_vals.delay_samples);
        cJSON_AddNumberToObject(mp, "tau_outdoor_h", mpc_vals.tau_outdoor_h);
        cJSON_AddNumberToObject(mp, "pred_weight_base", mpc_vals.pred_weight_base);
        cJSON_AddNumberToObject(mp, "pred_weight_gain", mpc_vals.pred_weight_gain);
        cJSON_AddNumberToObject(mp, "cmd_weight_base", mpc_vals.cmd_weight_base);
        cJSON_AddNumberToObject(mp, "cmd_weight_gain", mpc_vals.cmd_weight_gain);
        cJSON_AddNumberToObject(mp, "level_weight", mpc_vals.level_weight);
        cJSON_AddNumberToObject(mp, "tau_heating_h", mpc.tau_heating_h);
        cJSON_AddNumberToObject(mp, "gain_heating", mpc.gain_heating);
        cJSON_AddNumberToObject(mp, "gain_outdoor", mpc.gain_outdoor);
        for (int i = 0; i < 3; ++i) {
            int m = index_mode(i);
            std::string sfx = std::string("_") + mode_key(m);
            cJSON_AddNumberToObject(mp, ("tau_heating_h" + sfx).c_str(), mode_params[i].tau_heating_h);
            cJSON_AddNumberToObject(mp, ("gain_heating" + sfx).c_str(), mode_params[i].gain_heating);
            cJSON_AddNumberToObject(mp, ("gain_outdoor" + sfx).c_str(), mode_params[i].gain_outdoor);
        }
        cJSON_AddNumberToObject(mp, "hyst_enabled", hyst_enabled ? 1 : 0);
        cJSON_AddNumberToObject(mp, "hyst_delta_c", hyst_delta_c);
        cJSON_AddNumberToObject(mp, "hyst_min_on_min", hyst_min_on_min);
        cJSON_AddNumberToObject(mp, "hyst_min_off_min", hyst_min_off_min);
        cJSON_AddNumberToObject(mp, "hyst_min_cmd_pct", hyst_min_cmd_pct);
        cJSON_AddNumberToObject(mp, "text_trend_window_h", text_trend_window_h);
        cJSON_AddNumberToObject(mp, "dn_day_setpoint", dn.day_setpoint);
        cJSON_AddNumberToObject(mp, "dn_night_setpoint", dn.night_setpoint);
        snprintf(hm, sizeof(hm), "%02d:%02d", dn.day_start_min / 60, dn.day_start_min % 60);
        add_str_or_null(mp, "dn_day_start", hm);
        snprintf(hm, sizeof(hm), "%02d:%02d", dn.night_start_min / 60, dn.night_start_min % 60);
        add_str_or_null(mp, "dn_night_start", hm);
        cJSON_AddNumberToObject(mp, "dn_transition_h", dn.transition_h);
        cJSON_AddNumberToObject(mp, "dn_steps", dn.steps);
    } else {
        cJSON_AddNullToObject(root, "mpc_params");
    }
    cJSON_AddNumberToObject(root, "last_sent_setpoint", last_sent_setpoint);
    cJSON_AddNumberToObject(root, "last_sent_mode", last_sent_mode);
    cJSON_AddBoolToObject(root, "is_admin", is_admin);
    if (is_admin && full) {
        add_str_or_null(root, "wifi_mode", wifi_mode);
        add_str_or_null(root, "wifi_ssid", wifi_ssid);
        add_str_or_null(root, "wifi_ap_ssid", wifi_ap_ssid);
    } else {
        cJSON_AddNullToObject(root, "wifi_mode");
        cJSON_AddNullToObject(root, "wifi_ssid");
        cJSON_AddNullToObject(root, "wifi_ap_ssid");
    }
    std::string ej = estim_json();
    cJSON *est = cJSON_Parse(ej.c_str());
    if (est) {
        cJSON_AddItemToObject(root, "estim", est);
    } else {
        cJSON_AddNullToObject(root, "estim");
    }
    cJSON *mem = cJSON_AddObjectToObject(root, "mem");
    size_t free_heap = esp_get_free_heap_size();
    size_t total8 = heap_caps_get_total_size(MALLOC_CAP_8BIT);
    size_t free8 = heap_caps_get_free_size(MALLOC_CAP_8BIT);
    size_t largest8 = heap_caps_get_largest_free_block(MALLOC_CAP_8BIT);
    size_t min8 = heap_caps_get_minimum_free_size(MALLOC_CAP_8BIT);
    cJSON_AddNumberToObject(mem, "gc_free", (double)free_heap);
    cJSON_AddNumberToObject(mem, "gc_alloc", (double)(total8 - free8));
    cJSON_AddNumberToObject(mem, "idf_total", (double)total8);
    cJSON_AddNumberToObject(mem, "idf_free", (double)free8);
    cJSON_AddNumberToObject(mem, "idf_largest", (double)largest8);
    cJSON_AddNumberToObject(mem, "idf_min", (double)min8);

    char *s = cJSON_PrintUnformatted(root);
    std::string out = s ? s : "{}";
    if (s) cJSON_free(s);
    cJSON_Delete(root);
    return out;
}

std::string App::stream_history_json(int part) {
    AppLock lk(*this);
    int64_t now = now_ms();
    int win_s = (int)(HISTORY_WINDOW_MS / 1000);
    int start = (history_head - history_count) % HISTORY_MAX_SAMPLES;
    if (start < 0) start += HISTORY_MAX_SAMPLES;
    int first_valid = 0;
    while (first_valid < history_count) {
        int idx = (start + first_valid) % HISTORY_MAX_SAMPLES;
        if (now - history_t[idx] <= HISTORY_WINDOW_MS) break;
        first_valid++;
    }
    int valid_total = history_count - first_valid;
    int parts = (valid_total + HISTORY_CHUNK - 1) / HISTORY_CHUNK;
    if (parts < 1) parts = 1;
    if (part < 0) part = 0;
    if (part >= parts) part = parts - 1;
    int c0 = first_valid + part * HISTORY_CHUNK;
    int c1 = c0 + HISTORY_CHUNK;
    if (c1 > history_count) c1 = history_count;

    std::string out;
    char buf[256];
    snprintf(buf, sizeof(buf), "{\"window\":%d,\"parts\":%d,\"p\":%d,\"samples\":[",
             win_s, parts, part);
    out += buf;
    bool first = true;
    for (int k = c0; k < c1; ++k) {
        int idx = (start + k) % HISTORY_MAX_SAMPLES;
        double age_s = -(now - history_t[idx]) / 1000.0;
        int16_t tin = history_in[idx];
        int16_t tout = history_out[idx];
        int16_t cmd = history_cmd[idx];
        int16_t tw = history_tw[idx];
        char tin_s[32], tout_s[32], cmd_s[32], tw_s[32], sample[256];
        if (tin == TEMP_SENTINEL) snprintf(tin_s, sizeof(tin_s), "null");
        else snprintf(tin_s, sizeof(tin_s), "%.2f", tin / 100.0);
        if (tout == TEMP_SENTINEL) snprintf(tout_s, sizeof(tout_s), "null");
        else snprintf(tout_s, sizeof(tout_s), "%.2f", tout / 100.0);
        if (cmd == CMD_SENTINEL) snprintf(cmd_s, sizeof(cmd_s), "null");
        else snprintf(cmd_s, sizeof(cmd_s), "%d", (int)cmd);
        if (tw == TEMP_SENTINEL) snprintf(tw_s, sizeof(tw_s), "null");
        else snprintf(tw_s, sizeof(tw_s), "%.2f", tw / 100.0);
        snprintf(sample, sizeof(sample), "[%.1f,%s,%s,%s,%s]", age_s, tin_s, tout_s,
                 cmd_s, tw_s);
        if (!first) out += ",";
        first = false;
        out += sample;
    }
    out += "]}";
    return out;
}

// ---------------------------------------------------------------- control loop
static void send_ers_group(int mode, int setpoint) {
    ERSTransmitter tx;
    tx.send_group(mode, setpoint, ERS_BATTERY);
}

void App::network_loop() {
    if (!s_sntp_started) {
        esp_sntp_config_t cfg = ESP_NETIF_SNTP_DEFAULT_CONFIG("pool.ntp.org");
        esp_netif_sntp_init(&cfg);
        s_sntp_started = true;
    }
    int64_t next_ntp_ms = 0;
    bool wifi_connected;
    {
        AppLock lk(*this);
        wifi_connected = wifi_sta_connected;
    }
    if (wifi_connected) {
        if (esp_netif_sntp_sync_wait(pdMS_TO_TICKS(2000)) == ESP_OK) {
            {
                AppLock lk(*this);
                ntp_synced = true;
            }
            next_ntp_ms = now_ms() + 6LL * 3600 * 1000;
            ESP_LOGI(TAG, "NTP OK %s", utc_now_str().c_str());
        } else {
            next_ntp_ms = now_ms() + 10000;
        }
    }
    int64_t next_wifi_ms = now_ms() + 10000;
    while (true) {
        int64_t now = now_ms();
        handle_mqtt();
        bool ap_mode;
        {
            AppLock lk(*this);
            wifi_connected = wifi_sta_connected;
            ap_mode = wifi_ap_mode;
        }
        if (!ap_mode && !wifi_connected && now >= next_wifi_ms) {
#if !CONFIG_ERS_QEMU_TEST
            ESP_LOGI(TAG, "WIFI reconnect...");
            esp_wifi_disconnect();
            esp_wifi_connect();
#endif
            next_wifi_ms = now + 10000;
        }
        if (wifi_connected && now >= next_ntp_ms) {
            if (esp_netif_sntp_sync_wait(pdMS_TO_TICKS(2000)) == ESP_OK) {
                bool was_synced;
                {
                    AppLock lk(*this);
                    was_synced = ntp_synced;
                    ntp_synced = true;
                }
                if (!was_synced) ESP_LOGI(TAG, "NTP OK %s", utc_now_str().c_str());
                next_ntp_ms = now_ms() + 6LL * 3600 * 1000;
            } else {
                next_ntp_ms = now_ms() + 10000;
            }
        }
        bool reboot = false;
        {
            AppLock lk(*this);
            if (wifi_reboot_ms >= 0 && now_ms() >= wifi_reboot_ms) {
                wifi_reboot_ms = -1;
                reboot = true;
            }
        }
        if (reboot) {
            ESP_LOGI(TAG, "WIFI REBOOT");
            esp_restart();
        }
        esp_task_wdt_reset();
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

void App::run_loop() {
    gpio_config_t led_conf = {};
    led_conf.pin_bit_mask = 1ULL << LED_PIN;
    led_conf.mode = GPIO_MODE_OUTPUT;
    led_conf.pull_up_en = GPIO_PULLUP_DISABLE;
    led_conf.pull_down_en = GPIO_PULLDOWN_DISABLE;
    led_conf.intr_type = GPIO_INTR_DISABLE;
    gpio_config(&led_conf);
    gpio_set_level((gpio_num_t)LED_PIN, LED_OFF);

    int64_t next_history_ms = now_ms() + HISTORY_SAMPLE_MS;
    int64_t led_off_ms = -1;

    {
        AppLock lk(*this);
        if (control_mode == "auto" || control_mode == "day_night") {
            mpc_status = "en attente";
            next_periodic_ms = now_ms();
            has_next_periodic = true;
        } else if (control_mode == "manual") {
            if (has_manual_command) {
                has_last_manual_mode = true;
                last_manual_mode = manual_mode;
                last_manual_setpoint = manual_setpoint;
                pending_group1.active = true;
                pending_group1.mode = manual_mode;
                pending_group1.setpoint = manual_setpoint;
                pending_group1.source = "manual";
                char buf[128];
                snprintf(buf, sizeof(buf), "%s %d%% : reprise manuelle",
                         mode_name(manual_mode), manual_setpoint);
                cmd_status = buf;
            }
            mpc_status = "Régulation désactivée (manuel)";
        } else {
            pending_group1.active = true;
            pending_group1.mode = 4;
            pending_group1.setpoint = 0;
            pending_group1.source = "stop";
            cmd_status = "HORS GEL 0% (arrêt) : commande reçue";
            mpc_status = "Mode Arrêt : HORS GEL 0 % puis plus aucune commande";
        }
    }

    while (true) {
        AppLock lk(*this);
        int64_t now = now_ms();

        if (mqtt_event_pending) {
            mqtt_event_pending = false;
            gpio_set_level((gpio_num_t)LED_PIN, LED_ON);
            led_off_ms = now + LED_ON_MS;
        }

        // Automatic safety stops
        if (control_mode != "stop") {
            int64_t now_safe = now_ms();
            if (!has_web_last_seen) {
                web_last_seen_ms = now_safe;
                has_web_last_seen = true;
            }
            if (web_watchdog_enabled &&
                now_safe - web_last_seen_ms >= (int64_t)(web_watchdog_hours * 3600000.0)) {
                enter_stop_mode();
                char buf[160];
                snprintf(buf, sizeof(buf),
                         "Arrêt sécurité : aucune connexion web depuis %.1f h",
                         web_watchdog_hours);
                safety_status = buf;
                auto_msg = safety_status;
                mpc_status = safety_status;
                ESP_LOGW(TAG, "SAFETY STOP WEB");
            } else if (temp_stop_enabled && has_temp && indoor_sensor_ok(now_safe) &&
                       last_temp > temp_stop_c) {
                enter_stop_mode();
                char buf[200];
                snprintf(buf, sizeof(buf),
                         "Arrêt sécurité : température intérieure %.1f °C > seuil %.1f °C",
                         last_temp, temp_stop_c);
                safety_status = buf;
                auto_msg = safety_status;
                mpc_status = safety_status;
                ESP_LOGW(TAG, "SAFETY STOP TEMP %.1f", last_temp);
            }
        }

        // Regulation / day-night / manual scheduling
        int64_t now_ctrl = now_ms();
        if (control_mode == "auto" || control_mode == "day_night") {
            bool ok_in = indoor_sensor_ok(now_ctrl);
            bool lost_in = indoor_sensor_lost(now_ctrl);
            if (!ok_in && lost_in && !failsafe_active) {
                failsafe_active = true;
                pending_group2.active = false;
                pending_group1.active = true;
                pending_group1.mode = 4;
                pending_group1.setpoint = 0;
                pending_group1.source = "failsafe";
                next_periodic_ms = now_ctrl + CONTROL_PERIOD_MS;
                has_next_periodic = true;
                reset_circulator_state();
                mpc_status = "Capteur intérieur perdu : HORS GEL 0 %";
                ESP_LOGW(TAG, "CTRL INDOOR LOST -> HORS GEL 0%%");
            } else if (ok_in && failsafe_active) {
                failsafe_active = false;
                reset_circulator_state();
                reset_mpc_runtime();
                mpc_status = "Capteur intérieur revenu : reprise MPC";
                next_periodic_ms = now_ctrl;
                has_next_periodic = true;
                ESP_LOGI(TAG, "CTRL INDOOR OK -> MPC");
            }
            if (ok_in && mpc_status == "en attente capteur intérieur") {
                next_periodic_ms = now_ctrl;
                has_next_periodic = true;
            }

            if (has_next_periodic && !pending_group1.active && !pending_group2.active &&
                now_ctrl >= next_periodic_ms) {
                if (!ok_in) {
                    if (lost_in) {
                        failsafe_active = true;
                        reset_circulator_state();
                        pending_group1.active = true;
                        pending_group1.mode = 4;
                        pending_group1.setpoint = 0;
                        pending_group1.source = "failsafe";
                        next_periodic_ms = now_ctrl + CONTROL_PERIOD_MS;
                        mpc_status = "Capteur intérieur perdu : HORS GEL 0 %";
                    } else {
                        mpc_status = "en attente capteur intérieur";
                        next_periodic_ms = now_ctrl + 30000;
                    }
                } else {
                    bool has_text = has_ext_temp && outdoor_sensor_ok(now_ctrl);
                    int u_prev = active_cmd_pct >= 0 ? active_cmd_pct : last_sent_setpoint;
                    double base_sp;
                    if (control_mode == "day_night") {
                        base_sp = current_day_night().first;
                    } else {
                        base_sp = auto_setpoint_c;
                    }
                    double target_sp = base_sp;
                    bool command_forced_zero = false;
                    if (hyst_enabled) {
                        double delta = hyst_delta_c;
                        double upper = base_sp + delta;
                        double lower = base_sp - delta;
                        if (circulator_on < 0) {
                            circulator_on = (last_temp <= lower) ? 1 : 0;
                            circulator_last_switch_ms = now_ctrl;
                            has_circulator_last_switch = true;
                        }
                        int64_t elapsed_ms = has_circulator_last_switch
                                                 ? now_ctrl - circulator_last_switch_ms
                                                 : 0;
                        if (circulator_on) {
                            if (last_temp >= upper &&
                                elapsed_ms >= (int64_t)hyst_min_on_min * 60000) {
                                circulator_on = 0;
                                circulator_last_switch_ms = now_ctrl;
                                has_circulator_last_switch = true;
                            }
                        } else {
                            if (last_temp <= lower &&
                                elapsed_ms >= (int64_t)hyst_min_off_min * 60000) {
                                circulator_on = 1;
                                circulator_last_switch_ms = now_ctrl;
                                has_circulator_last_switch = true;
                                reset_mpc_runtime();
                            }
                        }
                        if (!circulator_on) {
                            command_forced_zero = true;
                            last_auto_pct = 0;
                            has_last_auto_pct = true;
                            char buf[160];
                            snprintf(buf, sizeof(buf),
                                     "Cyclage : circulateur ARRET (Tint %.1f, plage %.1f..%.1f C)",
                                     last_temp, lower, upper);
                            mpc_status = buf;
                            pending_group1.active = true;
                            pending_group1.mode = auto_mode;
                            pending_group1.setpoint = 0;
                            pending_group1.source = "mpc";
                        } else {
                            target_sp = upper;
                        }
                    }
                    if (!command_forced_zero) {
                        double text_slope = 0.0;
                        if (has_text) {
                            text_slope = estimate_text_slope_c_per_h(
                                now_ctrl, (int64_t)(text_trend_window_h * 3600000.0));
                        }
                        last_text_slope_c_per_h = text_slope;
                        double u_raw = 0.0;
                        std::string model;
                        mpc.compute(last_temp, has_text, ext_temp, target_sp,
                                    (double)max_cmd_pct, true, (double)u_prev,
                                    text_slope, &u_raw, &model);
                        int u_int = (int)lround(u_raw);
                        if (u_int < 0) u_int = 0;
                        int max_i = max_cmd_pct;
                        if (u_int > max_i) u_int = max_i;
                        if (u_int > 100) u_int = 100;
                        if (hyst_enabled && circulator_on && u_int > 0 &&
                            hyst_min_cmd_pct > 0 && u_int < hyst_min_cmd_pct) {
                            u_int = hyst_min_cmd_pct;
                            if (u_int > max_i) u_int = max_i;
                            if (u_int > 100) u_int = 100;
                        }
                        if (hyst_enabled && circulator_on && u_int <= 0) {
                            int64_t elapsed_on = has_circulator_last_switch
                                                     ? now_ctrl - circulator_last_switch_ms
                                                     : 0;
                            if (elapsed_on < (int64_t)hyst_min_on_min * 60000) {
                                int hold = hyst_min_cmd_pct;
                                if (active_cmd_pct >= 0 && active_cmd_pct > hold)
                                    hold = active_cmd_pct;
                                if (hold < 1) hold = 1;
                                u_int = hold;
                                if (u_int > max_i) u_int = max_i;
                                if (u_int > 100) u_int = 100;
                            }
                        }
                        last_auto_pct = u_int;
                        has_last_auto_pct = true;
                        last_auto_model = model;
                        has_last_auto_model = true;
                        char buf[200];
                        if (model == "reduced") {
                            if (hyst_enabled) {
                                snprintf(buf, sizeof(buf),
                                         "MPC Tint seul (cible %.1f C) : %.1f -> %d %%",
                                         target_sp, last_temp, u_int);
                            } else {
                                snprintf(buf, sizeof(buf), "MPC Tint seul : %.1f -> %d %%",
                                         last_temp, u_int);
                            }
                        } else {
                            if (hyst_enabled) {
                                snprintf(buf, sizeof(buf),
                                         "MPC complet (cible %.1f C) : %.1f -> %d %%",
                                         target_sp, last_temp, u_int);
                            } else {
                                snprintf(buf, sizeof(buf), "MPC complet : %.1f -> %d %%",
                                         last_temp, u_int);
                            }
                        }
                        mpc_status = buf;
                        pending_group1.active = true;
                        pending_group1.mode = auto_mode;
                        pending_group1.setpoint = u_int;
                        pending_group1.source = "mpc";
                    }
                }
                next_periodic_ms = now_ctrl + CONTROL_PERIOD_MS;
                has_next_periodic = true;
            }
        } else if (control_mode == "manual") {
            if (has_last_manual_mode && !pending_group1.active &&
                !pending_group2.active && has_next_auto && now_ctrl >= next_auto_ms) {
                pending_group1.active = true;
                pending_group1.mode = last_manual_mode;
                pending_group1.setpoint = last_manual_setpoint;
                pending_group1.source = "repeat";
                next_auto_ms += AUTO_REPEAT_PERIOD_MS;
                if (now_ctrl >= next_auto_ms) next_auto_ms = now_ctrl + AUTO_REPEAT_PERIOD_MS;
            }
        }

        // ERS group 1 then group 2 30 s later
        if (pending_group1.active) {
            int mode = pending_group1.mode;
            int setpoint = pending_group1.setpoint;
            std::string source = pending_group1.source;
            pending_group1.active = false;
            last_sent_setpoint = setpoint;
            last_sent_mode = mode;
            active_cmd_pct = setpoint;
            active_cmd_mode = mode;
            if ((source == "mpc" || source == "failsafe") &&
                (control_mode == "auto" || control_mode == "day_night") && has_temp) {
                mpc.record_water_command((double)setpoint, last_temp);
            }
            int64_t cmd_start_ms = now_ms();
            last_cmd_start_ms = cmd_start_ms;
            has_last_cmd_start = true;
            char buf[200];
            if (source == "manual") {
                has_last_manual_mode = true;
                last_manual_mode = mode;
                last_manual_setpoint = setpoint;
                next_auto_ms = cmd_start_ms + AUTO_REPEAT_PERIOD_MS;
                has_next_auto = true;
                snprintf(buf, sizeof(buf), "%s %d%% : groupe 1/2 envoyé",
                         mode_name(mode), setpoint);
                cmd_status = buf;
                ESP_LOGI(TAG, "ERS MANUAL GROUP1 mode=%d setpoint=%d battery=%d",
                         mode, setpoint, ERS_BATTERY);
            } else if (source == "repeat") {
                snprintf(buf, sizeof(buf), "%s %d%% (répétition) : groupe 1/2 envoyé",
                         mode_name(mode), setpoint);
                cmd_status = buf;
                ESP_LOGI(TAG, "ERS REPEAT GROUP1 mode=%d setpoint=%d battery=%d",
                         mode, setpoint, ERS_BATTERY);
            } else if (source == "mpc") {
                snprintf(buf, sizeof(buf), "Auto %s %d%% : groupe 1/2 envoyé",
                         mode_name(mode), setpoint);
                cmd_status = buf;
                ESP_LOGI(TAG, "ERS AUTO GROUP1 mode=%d setpoint=%d battery=%d",
                         mode, setpoint, ERS_BATTERY);
            } else if (source == "stop") {
                cmd_status = "HORS GEL 0% (arrêt) : groupe 1/2 envoyé";
                ESP_LOGI(TAG, "ERS STOP GROUP1 mode=4 setpoint=0 battery=%d", ERS_BATTERY);
            } else {
                cmd_status = "Auto HORS GEL 0% : groupe 1/2 envoyé";
                ESP_LOGI(TAG, "ERS FAILSAFE GROUP1 mode=4 setpoint=0 battery=%d",
                         ERS_BATTERY);
            }
            int64_t cmd_start_us = now_us();
            lk.unlock();
            send_ers_group(mode, setpoint);
            lk.lock();
            pending_group2.active = true;
            pending_group2.mode = mode;
            pending_group2.setpoint = setpoint;
            pending_group2.deadline_us = cmd_start_us + ERS_COMMAND_INTERVAL_US;
            pending_group2.source = source;
        }

        if (pending_group2.active && now_us() >= pending_group2.deadline_us) {
            int mode = pending_group2.mode;
            int setpoint = pending_group2.setpoint;
            std::string source = pending_group2.source;
            pending_group2.active = false;
            lk.unlock();
            send_ers_group(mode, setpoint);
            lk.lock();
            char buf[200];
            if (source == "manual") {
                snprintf(buf, sizeof(buf), "%s %d%% : envoyé (2 groupes)",
                         mode_name(mode), setpoint);
                cmd_status = buf;
                ESP_LOGI(TAG, "ERS MANUAL GROUP2 mode=%d setpoint=%d battery=%d",
                         mode, setpoint, ERS_BATTERY);
            } else if (source == "repeat") {
                snprintf(buf, sizeof(buf), "%s %d%% (répétition) : envoyé (2 groupes)",
                         mode_name(mode), setpoint);
                cmd_status = buf;
                ESP_LOGI(TAG, "ERS REPEAT GROUP2 mode=%d setpoint=%d battery=%d",
                         mode, setpoint, ERS_BATTERY);
            } else if (source == "mpc") {
                snprintf(buf, sizeof(buf), "Auto %s %d%% : envoyé (2 groupes)",
                         mode_name(mode), setpoint);
                cmd_status = buf;
                ESP_LOGI(TAG, "ERS AUTO GROUP2 mode=%d setpoint=%d battery=%d",
                         mode, setpoint, ERS_BATTERY);
            } else if (source == "stop") {
                cmd_status = "HORS GEL 0% (arrêt) : envoyé (2 groupes)";
                ESP_LOGI(TAG, "ERS STOP GROUP2 mode=4 setpoint=0 battery=%d", ERS_BATTERY);
            } else {
                cmd_status = "Auto HORS GEL 0% : envoyé (2 groupes)";
                ESP_LOGI(TAG, "ERS FAILSAFE GROUP2 mode=4 setpoint=0 battery=%d",
                         ERS_BATTERY);
            }
        }

        if (led_off_ms >= 0 && now_ms() >= led_off_ms) {
            gpio_set_level((gpio_num_t)LED_PIN, LED_OFF);
            led_off_ms = -1;
        }

        if (now_ms() >= next_history_ms) {
            int64_t sample_ms = now_ms();
            next_history_ms += HISTORY_SAMPLE_MS;
            if (sample_ms >= next_history_ms) next_history_ms = sample_ms + HISTORY_SAMPLE_MS;
            record_history_sample(sample_ms);
        }

        update_estimator(now_ms());

        if (ntp_synced && !boot_log_stamped) {
            stamp_boot_log();
        }

        esp_task_wdt_reset();
        lk.unlock();
        vTaskDelay(pdMS_TO_TICKS(5));
    }
}
