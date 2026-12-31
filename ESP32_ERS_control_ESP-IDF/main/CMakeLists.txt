idf_component_register(
    SRCS "main.cpp" "app.cpp" "mpc.cpp" "ers_tx.cpp" "web.cpp"
    INCLUDE_DIRS "."
    REQUIRES esp_wifi esp_event esp_netif nvs_flash esp_http_server
             mqtt esp_timer json esp_common driver esp_system heap esp_eth
    PRIV_REQUIRES mdns
    EMBED_FILES
        "static/index.html"
        "static/index.html.gz"
        "static/aide.html"
        "static/aide.html.gz"
        "static/etat.html"
        "static/etat.html.gz"
        "static/etat.js"
        "static/etat.js.gz"
        "static/style.css"
        "static/style.css.gz"
        "static/app.js"
        "static/app.js.gz"
        "static/app_0.js"
        "static/app_0.js.gz"
        "static/app_1.js"
        "static/app_1.js.gz"
        "static/app_2.js"
        "static/app_2.js.gz"
        "static/app_3.js"
        "static/app_3.js.gz"
        "static/app_4.js"
        "static/app_4.js.gz"
)
