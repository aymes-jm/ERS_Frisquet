#include "app.hpp"
#include "web.hpp"

#include "esp_log.h"
#include "esp_system.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"

#include "nvs_flash.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char *TAG = "main";

void init_wifi_app(App *app);

static void network_task_entry(void *arg) {
    (void)arg;
    esp_task_wdt_add(nullptr);
    ESP_LOGI(TAG, "NETWORK task core=%d", (int)xPortGetCoreID());
    g_app.network_loop();
    vTaskDelete(nullptr);
}

static void control_task_entry(void *arg) {
    (void)arg;
    esp_task_wdt_add(nullptr);
    ESP_LOGI(TAG, "CONTROL task core=%d", (int)xPortGetCoreID());
    ESP_LOGI(TAG, "WDT OK %d", (int)WDT_TIMEOUT_MS);
    g_app.run_loop();
    vTaskDelete(nullptr);
}

extern "C" void app_main(void) {
    g_app.init_sync();
    int64_t boot_ticks_ms = esp_timer_get_time() / 1000;
    esp_reset_reason_t reset_reason = esp_reset_reason();

    ESP_LOGI(TAG, "Frisquet-ERS-control ESP-IDF starting");

    init_wifi_app(&g_app);

    g_app.init_runtime();
    g_app.load_config();
    g_app.boot_ms = App::now_ms();
    g_app.record_boot(boot_ticks_ms, (int)reset_reason);
    g_app.web_last_seen_ms = g_app.boot_ms;
    g_app.has_web_last_seen = true;
    g_app.safety_status = "Aucune";
    g_app.reset_mpc_runtime();
    g_app.reset_circulator_state();

    if (!start_web_server()) {
        ESP_LOGE(TAG, "Impossible de démarrer le serveur web");
    }

    esp_task_wdt_config_t wdt_cfg = {};
    wdt_cfg.timeout_ms = WDT_TIMEOUT_MS;
    wdt_cfg.idle_core_mask = 0;
    wdt_cfg.trigger_panic = true;
    esp_err_t werr = esp_task_wdt_init(&wdt_cfg);
    if (werr == ESP_ERR_INVALID_STATE) {
        esp_task_wdt_reconfigure(&wdt_cfg);
    }
    // Chaque tache s'enregistre aupres du TWDT dans son point d'entree.
    BaseType_t net_ok = xTaskCreatePinnedToCore(
        network_task_entry, "net_web", 6144, nullptr, 5, nullptr, 0);
    BaseType_t ctl_ok = xTaskCreatePinnedToCore(
        control_task_entry, "control", 10240, nullptr, 6, nullptr, 1);
    if (net_ok != pdPASS || ctl_ok != pdPASS) {
        ESP_LOGE(TAG, "Creation des taches impossible (net=%d ctl=%d)",
                 (int)net_ok, (int)ctl_ok);
    }
    vTaskDelete(nullptr);
}
