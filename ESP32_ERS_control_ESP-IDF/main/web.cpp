#include "web.hpp"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstring>

#include "app.hpp"
#include "esp_log.h"
#include "esp_http_server.h"
#include "freertos/task.h"

static const char *TAG = "web";

// ------------------------------------------------------------ embedded assets
extern const uint8_t index_html_start[] asm("_binary_index_html_start");
extern const uint8_t index_html_end[] asm("_binary_index_html_end");
extern const uint8_t index_html_gz_start[] asm("_binary_index_html_gz_start");
extern const uint8_t index_html_gz_end[] asm("_binary_index_html_gz_end");
extern const uint8_t aide_html_start[] asm("_binary_aide_html_start");
extern const uint8_t aide_html_end[] asm("_binary_aide_html_end");
extern const uint8_t aide_html_gz_start[] asm("_binary_aide_html_gz_start");
extern const uint8_t aide_html_gz_end[] asm("_binary_aide_html_gz_end");
extern const uint8_t etat_html_start[] asm("_binary_etat_html_start");
extern const uint8_t etat_html_end[] asm("_binary_etat_html_end");
extern const uint8_t etat_html_gz_start[] asm("_binary_etat_html_gz_start");
extern const uint8_t etat_html_gz_end[] asm("_binary_etat_html_gz_end");
extern const uint8_t etat_js_start[] asm("_binary_etat_js_start");
extern const uint8_t etat_js_end[] asm("_binary_etat_js_end");
extern const uint8_t etat_js_gz_start[] asm("_binary_etat_js_gz_start");
extern const uint8_t etat_js_gz_end[] asm("_binary_etat_js_gz_end");
extern const uint8_t style_css_start[] asm("_binary_style_css_start");
extern const uint8_t style_css_end[] asm("_binary_style_css_end");
extern const uint8_t style_css_gz_start[] asm("_binary_style_css_gz_start");
extern const uint8_t style_css_gz_end[] asm("_binary_style_css_gz_end");
extern const uint8_t app_js_start[] asm("_binary_app_js_start");
extern const uint8_t app_js_end[] asm("_binary_app_js_end");
extern const uint8_t app_js_gz_start[] asm("_binary_app_js_gz_start");
extern const uint8_t app_js_gz_end[] asm("_binary_app_js_gz_end");
extern const uint8_t app_0_js_start[] asm("_binary_app_0_js_start");
extern const uint8_t app_0_js_end[] asm("_binary_app_0_js_end");
extern const uint8_t app_0_js_gz_start[] asm("_binary_app_0_js_gz_start");
extern const uint8_t app_0_js_gz_end[] asm("_binary_app_0_js_gz_end");
extern const uint8_t app_1_js_start[] asm("_binary_app_1_js_start");
extern const uint8_t app_1_js_end[] asm("_binary_app_1_js_end");
extern const uint8_t app_1_js_gz_start[] asm("_binary_app_1_js_gz_start");
extern const uint8_t app_1_js_gz_end[] asm("_binary_app_1_js_gz_end");
extern const uint8_t app_2_js_start[] asm("_binary_app_2_js_start");
extern const uint8_t app_2_js_end[] asm("_binary_app_2_js_end");
extern const uint8_t app_2_js_gz_start[] asm("_binary_app_2_js_gz_start");
extern const uint8_t app_2_js_gz_end[] asm("_binary_app_2_js_gz_end");
extern const uint8_t app_3_js_start[] asm("_binary_app_3_js_start");
extern const uint8_t app_3_js_end[] asm("_binary_app_3_js_end");
extern const uint8_t app_3_js_gz_start[] asm("_binary_app_3_js_gz_start");
extern const uint8_t app_3_js_gz_end[] asm("_binary_app_3_js_gz_end");
extern const uint8_t app_4_js_start[] asm("_binary_app_4_js_start");
extern const uint8_t app_4_js_end[] asm("_binary_app_4_js_end");
extern const uint8_t app_4_js_gz_start[] asm("_binary_app_4_js_gz_start");
extern const uint8_t app_4_js_gz_end[] asm("_binary_app_4_js_gz_end");

// ------------------------------------------------------------ query helpers
static int hex_val(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

std::string url_decode(const std::string &value) {
    std::string out;
    size_t i = 0, n = value.size();
    while (i < n) {
        char c = value[i];
        if (c == '+') {
            out.push_back(' ');
            i++;
            continue;
        }
        if (c == '%' && i + 2 < n) {
            int hi = hex_val(value[i + 1]);
            int lo = hex_val(value[i + 2]);
            if (hi >= 0 && lo >= 0) {
                out.push_back((char)((hi << 4) | lo));
                i += 3;
                continue;
            }
        }
        out.push_back(c);
        i++;
    }
    return out;
}

std::map<std::string, std::string> parse_query(const std::string &query) {
    std::map<std::string, std::string> params;
    size_t pos = 0;
    while (pos <= query.size()) {
        size_t amp = query.find('&', pos);
        std::string item = amp == std::string::npos ? query.substr(pos)
                                                    : query.substr(pos, amp - pos);
        if (!item.empty()) {
            size_t eq = item.find('=');
            std::string k, v;
            if (eq == std::string::npos) {
                k = url_decode(item);
            } else {
                k = url_decode(item.substr(0, eq));
                v = url_decode(item.substr(eq + 1));
            }
            params[k] = v;
        }
        if (amp == std::string::npos) break;
        pos = amp + 1;
    }
    return params;
}

static std::string lower_str(std::string s) {
    for (char &c : s) c = (char)tolower((unsigned char)c);
    return s;
}

static bool get_header(httpd_req_t *req, const char *name, std::string *out) {
    size_t len = httpd_req_get_hdr_value_len(req, name);
    if (len == 0) return false;
    std::string buf(len + 1, '\0');
    if (httpd_req_get_hdr_value_str(req, name, &buf[0], len + 1) != ESP_OK) return false;
    buf.resize(len);
    *out = buf;
    return true;
}

static void split_uri(httpd_req_t *req, std::string *route, std::string *query) {
    std::string uri = req->uri;
    size_t q = uri.find('?');
    if (q == std::string::npos) {
        *route = uri;
        query->clear();
    } else {
        *route = uri.substr(0, q);
        *query = uri.substr(q + 1);
    }
}

static bool read_body(httpd_req_t *req, std::string *body) {
    body->clear();
    if (req->content_len <= 0) return true;
    size_t len = (size_t)req->content_len;
    if (len > 8192) len = 8192;
    std::string buf(len, '\0');
    size_t got = 0;
    while (got < len) {
        int n = httpd_req_recv(req, &buf[got], len - got);
        if (n <= 0) {
            if (n == HTTPD_SOCK_ERR_TIMEOUT) continue;
            break;
        }
        got += (size_t)n;
    }
    buf.resize(got);
    *body = buf;
    return true;
}

static std::string extract_cookie(const std::string &cookie_header, const char *name) {
    if (cookie_header.empty()) return "";
    size_t pos = 0;
    std::string target = name;
    while (pos <= cookie_header.size()) {
        size_t semi = cookie_header.find(';', pos);
        std::string part = semi == std::string::npos ? cookie_header.substr(pos)
                                                     : cookie_header.substr(pos, semi - pos);
        size_t a = part.find_first_not_of(" \t");
        size_t b = part.find_last_not_of(" \t");
        if (a != std::string::npos && b != std::string::npos) part = part.substr(a, b - a + 1);
        size_t eq = part.find('=');
        if (eq != std::string::npos) {
            std::string k = part.substr(0, eq);
            std::string v = part.substr(eq + 1);
            size_t ka = k.find_first_not_of(" \t");
            size_t kb = k.find_last_not_of(" \t");
            if (ka != std::string::npos) k = k.substr(ka, kb - ka + 1);
            size_t va = v.find_first_not_of(" \t");
            size_t vb = v.find_last_not_of(" \t");
            if (va != std::string::npos) v = v.substr(va, vb - va + 1);
            if (k == target) return v;
        }
        if (semi == std::string::npos) break;
        pos = semi + 1;
    }
    return "";
}

static std::string auth_cookie_header(const std::string &token, int max_age = 43200) {
    char buf[256];
    snprintf(buf, sizeof(buf),
             "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d",
             SESSION_COOKIE_NAME, token.c_str(), max_age);
    return buf;
}

static void mark_web_seen() {
    AppLock lk(g_app);
    g_app.web_last_seen_ms = App::now_ms();
    g_app.has_web_last_seen = true;
}

static void send_json(httpd_req_t *req, const char *status, const std::string &json,
                      const std::string &set_cookie = "") {
    httpd_resp_set_status(req, status);
    httpd_resp_set_type(req, "application/json; charset=utf-8");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    if (!set_cookie.empty()) httpd_resp_set_hdr(req, "Set-Cookie", set_cookie.c_str());
    httpd_resp_send(req, json.c_str(), (ssize_t)json.size());
}

static void send_redirect(httpd_req_t *req, const std::string &set_cookie) {
    static const char *body = "Commande enregistree";
    httpd_resp_set_status(req, "303 See Other");
    httpd_resp_set_hdr(req, "Location", "/");
    httpd_resp_set_type(req, "text/plain; charset=utf-8");
    if (!set_cookie.empty()) httpd_resp_set_hdr(req, "Set-Cookie", set_cookie.c_str());
    httpd_resp_send(req, body, (ssize_t)strlen(body));
}

static bool is_ajax(httpd_req_t *req) {
    std::string xrw;
    return get_header(req, "X-Requested-With", &xrw) && lower_str(xrw) == "fetch";
}

static void send_action_response(httpd_req_t *req, bool ok,
                                 const std::string &set_cookie = "") {
    if (is_ajax(req)) {
        send_json(req, "200 OK", ok ? "{\"ok\":true}" : "{\"ok\":false}", set_cookie);
    } else {
        send_redirect(req, set_cookie);
    }
}

static void send_403(httpd_req_t *req) {
    send_json(req, "403 Forbidden", "{\"ok\":false,\"error\":\"Administrateur requis\"}");
}

// ------------------------------------------------------------ handlers
static esp_err_t login_handler(httpd_req_t *req) {
    mark_web_seen();
    if (req->method != HTTP_POST) {
        send_json(req, "405 Method Not Allowed", "{\"ok\":false,\"error\":\"POST requis\"}");
        return ESP_OK;
    }
    std::string body;
    read_body(req, &body);
    auto params = parse_query(body);
    auto it = params.find("password");
    if (it != params.end() && g_app.password_ok(it->second)) {
        std::string token = g_app.create_session();
        send_json(req, "200 OK", "{\"ok\":true}", auth_cookie_header(token));
    } else {
        send_json(req, "401 Unauthorized",
                  "{\"ok\":false,\"error\":\"Mot de passe incorrect\"}");
    }
    return ESP_OK;
}

static esp_err_t logout_handler(httpd_req_t *req) {
    mark_web_seen();
    std::string cookie;
    get_header(req, "Cookie", &cookie);
    std::string token = extract_cookie(cookie, SESSION_COOKIE_NAME);
    g_app.destroy_session(token);
    std::string sc = auth_cookie_header("", 0);
    if (is_ajax(req)) {
        send_json(req, "200 OK", "{\"ok\":true}", sc);
    } else {
        send_redirect(req, sc);
    }
    return ESP_OK;
}

static esp_err_t password_handler(httpd_req_t *req) {
    mark_web_seen();
    std::string cookie;
    get_header(req, "Cookie", &cookie);
    std::string token = extract_cookie(cookie, SESSION_COOKIE_NAME);
    if (!g_app.session_valid(token)) {
        send_403(req);
        return ESP_OK;
    }
    if (req->method != HTTP_POST) {
        send_json(req, "405 Method Not Allowed", "{\"ok\":false,\"error\":\"POST requis\"}");
        return ESP_OK;
    }
    std::string body;
    read_body(req, &body);
    auto params = parse_query(body);
    auto it = params.find("new_password");
    if (it == params.end() || it->second.empty() ||
        it->second.size() > PASSWORD_MAX_LEN) {
        send_json(req, "400 Bad Request",
                  "{\"ok\":false,\"error\":\"Mot de passe invalide (1..64 caracteres)\"}");
        return ESP_OK;
    }
    {
        AppLock lk(g_app);
        g_app.web_password = it->second;
        g_app.save_config();
        g_app.invalidate_sessions_except(token);
    }
    send_json(req, "200 OK", "{\"ok\":true}");
    return ESP_OK;
}

static esp_err_t wifi_handler(httpd_req_t *req) {
    mark_web_seen();
    std::string cookie;
    get_header(req, "Cookie", &cookie);
    std::string token = extract_cookie(cookie, SESSION_COOKIE_NAME);
    if (!g_app.session_valid(token)) {
        send_403(req);
        return ESP_OK;
    }
    if (req->method != HTTP_POST) {
        send_json(req, "405 Method Not Allowed", "{\"ok\":false,\"error\":\"POST requis\"}");
        return ESP_OK;
    }
    std::string body;
    read_body(req, &body);
    auto params = parse_query(body);
    std::string error_status;
    std::string error_json;
    bool ok = true;
    {
        AppLock lk(g_app);
        std::string mode = params.count("mode") ? params["mode"] : "sta";
        if (mode != "sta" && mode != "ap") {
            error_status = "400 Bad Request";
            error_json = "{\"ok\":false,\"error\":\"Mode WiFi invalide (sta/ap)\"}";
            ok = false;
        }
        std::string ssid;
        std::string ap_ssid;
        std::string password;
        std::string ap_password;
        if (ok) {
            ssid = params.count("ssid") ? params["ssid"] : g_app.wifi_ssid;
            ap_ssid = params.count("ap_ssid") ? params["ap_ssid"] : g_app.wifi_ap_ssid;
            if (ssid.empty() || ssid.size() > 32) {
                error_status = "400 Bad Request";
                error_json = "{\"ok\":false,\"error\":\"SSID STA invalide (1..32 octets)\"}";
                ok = false;
            } else if (ap_ssid.empty() || ap_ssid.size() > 32) {
                error_status = "400 Bad Request";
                error_json = "{\"ok\":false,\"error\":\"SSID AP invalide (1..32 octets)\"}";
                ok = false;
            }
        }
        if (ok) {
            if (params.count("password") && !params["password"].empty()) {
                password = params["password"];
                if (password.size() > 64) {
                    error_status = "400 Bad Request";
                    error_json =
                        "{\"ok\":false,\"error\":\"Mot de passe STA trop long (max 64 octets)\"}";
                    ok = false;
                }
            } else {
                password = g_app.wifi_password;
            }
        }
        if (ok) {
            if (params.count("ap_password") && !params["ap_password"].empty()) {
                ap_password = params["ap_password"];
                if (ap_password.size() < 8 || ap_password.size() > 63) {
                    error_status = "400 Bad Request";
                    error_json =
                        "{\"ok\":false,\"error\":\"Mot de passe AP invalide (8..63 octets)\"}";
                    ok = false;
                }
            } else {
                ap_password = g_app.wifi_ap_password;
            }
        }
        if (ok) {
            g_app.wifi_mode = mode;
            g_app.wifi_ssid = ssid;
            g_app.wifi_password = password;
            g_app.wifi_ap_ssid = ap_ssid;
            g_app.wifi_ap_password = ap_password;
            if (!g_app.save_wifi_config()) {
                error_status = "500 Internal Server Error";
                error_json = "{\"ok\":false,\"error\":\"Erreur sauvegarde WiFi\"}";
                ok = false;
            } else {
                g_app.wifi_reboot_ms = App::now_ms() + 1500;
            }
        }
    }
    if (!ok) {
        send_json(req, error_status.c_str(), error_json);
        return ESP_OK;
    }
    send_json(req, "200 OK", "{\"ok\":true}");
    return ESP_OK;
}

static bool check_admin_and_seen(httpd_req_t *req, std::string *token_out) {
    mark_web_seen();
    std::string cookie;
    get_header(req, "Cookie", &cookie);
    std::string token = extract_cookie(cookie, SESSION_COOKIE_NAME);
    if (!g_app.session_valid(token)) {
        send_403(req);
        return false;
    }
    if (token_out) *token_out = token;
    return true;
}

static esp_err_t cmd_handler(httpd_req_t *req) {
    if (!check_admin_and_seen(req, nullptr)) return ESP_OK;
    std::string route, query;
    split_uri(req, &route, &query);
    auto params = parse_query(query);
    bool ok = g_app.schedule_command(params);
    send_action_response(req, ok);
    return ESP_OK;
}

static esp_err_t auto_handler(httpd_req_t *req) {
    if (!check_admin_and_seen(req, nullptr)) return ESP_OK;
    std::string route, query;
    split_uri(req, &route, &query);
    bool ok = g_app.apply_auto_config(parse_query(query));
    send_action_response(req, ok);
    return ESP_OK;
}

static esp_err_t day_night_handler(httpd_req_t *req) {
    if (!check_admin_and_seen(req, nullptr)) return ESP_OK;
    std::string route, query;
    split_uri(req, &route, &query);
    bool ok = g_app.apply_day_night_config(parse_query(query));
    send_action_response(req, ok);
    return ESP_OK;
}

static esp_err_t stop_handler(httpd_req_t *req) {
    if (!check_admin_and_seen(req, nullptr)) return ESP_OK;
    g_app.enter_stop_mode();
    send_action_response(req, true);
    return ESP_OK;
}

static esp_err_t config_handler(httpd_req_t *req) {
    if (!check_admin_and_seen(req, nullptr)) return ESP_OK;
    std::string route, query;
    split_uri(req, &route, &query);
    bool ok = g_app.apply_mpc_config(parse_query(query));
    send_action_response(req, ok);
    return ESP_OK;
}

static esp_err_t security_handler(httpd_req_t *req) {
    if (!check_admin_and_seen(req, nullptr)) return ESP_OK;
    std::string route, query;
    split_uri(req, &route, &query);
    bool ok = g_app.apply_security_config(parse_query(query));
    send_action_response(req, ok);
    return ESP_OK;
}

static esp_err_t data_handler(httpd_req_t *req) {
    mark_web_seen();
    std::string cookie;
    get_header(req, "Cookie", &cookie);
    std::string token = extract_cookie(cookie, SESSION_COOKIE_NAME);
    std::string route, query;
    split_uri(req, &route, &query);
    bool full = false;
    for (const auto &kv : parse_query(query)) {
        if (kv.first == "full" && kv.second == "1") full = true;
    }
    bool is_admin;
    std::string json;
    {
        AppLock lk(g_app);
        is_admin = g_app.session_valid(token);
        json = g_app.stream_data_json(is_admin, full);
    }
    send_json(req, "200 OK", json);
    return ESP_OK;
}

static esp_err_t history_handler(httpd_req_t *req) {
    mark_web_seen();
    std::string route, query;
    split_uri(req, &route, &query);
    int part = 0;
    auto params = parse_query(query);
    if (params.count("p")) App::parse_intval(params["p"], &part);
    std::string json = g_app.stream_history_json(part);
    send_json(req, "200 OK", json);
    return ESP_OK;
}

static esp_err_t favicon_handler(httpd_req_t *req) {
    mark_web_seen();
    httpd_resp_set_status(req, "204 No Content");
    httpd_resp_set_type(req, "text/plain");
    httpd_resp_send(req, nullptr, 0);
    return ESP_OK;
}

struct AssetRef {
    const uint8_t *start;
    const uint8_t *end;
};

static bool get_static_asset(const std::string &route, bool use_gzip,
                            AssetRef *out, std::string *content_type,
                            std::string *cache_control, bool *is_asset) {
    auto ref = [&](const uint8_t *s, const uint8_t *e, const uint8_t *gs,
                   const uint8_t *ge) {
        out->start = use_gzip ? gs : s;
        out->end = use_gzip ? ge : e;
    };
    *is_asset = false;
    if (route == "/style.css") {
        ref(style_css_start, style_css_end, style_css_gz_start, style_css_gz_end);
        *content_type = "text/css; charset=utf-8";
        *cache_control = "public, max-age=31536000, immutable";
        *is_asset = true;
    } else if (route == "/app.js") {
        ref(app_js_start, app_js_end, app_js_gz_start, app_js_gz_end);
        *content_type = "application/javascript; charset=utf-8";
        *cache_control = "public, max-age=31536000, immutable";
        *is_asset = true;
    } else if (route == "/app_0.js") {
        ref(app_0_js_start, app_0_js_end, app_0_js_gz_start, app_0_js_gz_end);
        *content_type = "application/javascript; charset=utf-8";
        *cache_control = "public, max-age=31536000, immutable";
        *is_asset = true;
    } else if (route == "/app_1.js") {
        ref(app_1_js_start, app_1_js_end, app_1_js_gz_start, app_1_js_gz_end);
        *content_type = "application/javascript; charset=utf-8";
        *cache_control = "public, max-age=31536000, immutable";
        *is_asset = true;
    } else if (route == "/app_2.js") {
        ref(app_2_js_start, app_2_js_end, app_2_js_gz_start, app_2_js_gz_end);
        *content_type = "application/javascript; charset=utf-8";
        *cache_control = "public, max-age=31536000, immutable";
        *is_asset = true;
    } else if (route == "/app_3.js") {
        ref(app_3_js_start, app_3_js_end, app_3_js_gz_start, app_3_js_gz_end);
        *content_type = "application/javascript; charset=utf-8";
        *cache_control = "public, max-age=31536000, immutable";
        *is_asset = true;
    } else if (route == "/app_4.js") {
        ref(app_4_js_start, app_4_js_end, app_4_js_gz_start, app_4_js_gz_end);
        *content_type = "application/javascript; charset=utf-8";
        *cache_control = "public, max-age=31536000, immutable";
        *is_asset = true;
    } else if (route == "/etat.js") {
        ref(etat_js_start, etat_js_end, etat_js_gz_start, etat_js_gz_end);
        *content_type = "application/javascript; charset=utf-8";
        *cache_control = "public, max-age=31536000, immutable";
        *is_asset = true;
    } else if (route == "/etat" || route == "/etat.html") {
        ref(etat_html_start, etat_html_end, etat_html_gz_start, etat_html_gz_end);
        *content_type = "text/html; charset=utf-8";
        *cache_control = "public, max-age=3600";
    } else if (route == "/aide" || route == "/aide.html") {
        ref(aide_html_start, aide_html_end, aide_html_gz_start, aide_html_gz_end);
        *content_type = "text/html; charset=utf-8";
        *cache_control = "public, max-age=3600";
    } else {
        ref(index_html_start, index_html_end, index_html_gz_start, index_html_gz_end);
        *content_type = "text/html; charset=utf-8";
        *cache_control = "no-store";
    }
    return out->end > out->start;
}

static esp_err_t static_handler(httpd_req_t *req) {
    mark_web_seen();
    std::string route, query;
    split_uri(req, &route, &query);
    std::string ae;
    get_header(req, "Accept-Encoding", &ae);
    bool use_gzip = lower_str(ae).find("gzip") != std::string::npos;
    AssetRef ar;
    std::string ct, cc;
    bool is_asset = false;
    get_static_asset(route, use_gzip, &ar, &ct, &cc, &is_asset);
    size_t size = (size_t)(ar.end - ar.start);
    httpd_resp_set_status(req, "200 OK");
    httpd_resp_set_type(req, ct.c_str());
    httpd_resp_set_hdr(req, "Cache-Control", cc.c_str());
    httpd_resp_set_hdr(req, "Vary", "Accept-Encoding");
    if (use_gzip) httpd_resp_set_hdr(req, "Content-Encoding", "gzip");
    return httpd_resp_send(req, (const char *)ar.start, (ssize_t)size);
}

static void register_uri(httpd_handle_t server, const char *uri, httpd_method_t method,
                         esp_err_t (*handler)(httpd_req_t *)) {
    httpd_uri_t u = {};
    u.uri = uri;
    u.method = method;
    u.handler = handler;
    u.user_ctx = nullptr;
    httpd_register_uri_handler(server, &u);
}

bool start_web_server() {
    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    config.server_port = HTTP_PORT;
    config.lru_purge_enable = true;
    config.max_open_sockets = 4;
    // 24 routes are registered below (default is only 8).
    config.max_uri_handlers = 32;
    config.stack_size = 8192;
    config.core_id = 0;
    config.uri_match_fn = httpd_uri_match_wildcard;
    httpd_handle_t server = nullptr;
    esp_err_t err = httpd_start(&server, &config);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "HTTP start failed: %s", esp_err_to_name(err));
        return false;
    }
    register_uri(server, "/login", HTTP_POST, login_handler);
    register_uri(server, "/login", HTTP_GET, login_handler);
    register_uri(server, "/logout", HTTP_POST, logout_handler);
    register_uri(server, "/logout", HTTP_GET, logout_handler);
    register_uri(server, "/password", HTTP_POST, password_handler);
    register_uri(server, "/wifi", HTTP_POST, wifi_handler);
    register_uri(server, "/cmd", HTTP_GET, cmd_handler);
    register_uri(server, "/cmd", HTTP_POST, cmd_handler);
    register_uri(server, "/manual", HTTP_GET, cmd_handler);
    register_uri(server, "/manual", HTTP_POST, cmd_handler);
    register_uri(server, "/auto", HTTP_GET, auto_handler);
    register_uri(server, "/auto", HTTP_POST, auto_handler);
    register_uri(server, "/day_night", HTTP_GET, day_night_handler);
    register_uri(server, "/day_night", HTTP_POST, day_night_handler);
    register_uri(server, "/stop", HTTP_GET, stop_handler);
    register_uri(server, "/stop", HTTP_POST, stop_handler);
    register_uri(server, "/config", HTTP_GET, config_handler);
    register_uri(server, "/config", HTTP_POST, config_handler);
    register_uri(server, "/security", HTTP_GET, security_handler);
    register_uri(server, "/security", HTTP_POST, security_handler);
    register_uri(server, "/data", HTTP_GET, data_handler);
    register_uri(server, "/history", HTTP_GET, history_handler);
    register_uri(server, "/favicon.ico", HTTP_GET, favicon_handler);
    register_uri(server, "/*", HTTP_GET, static_handler);
    ESP_LOGI(TAG, "HTTP server started on port %d (core %d)", HTTP_PORT,
             (int)xPortGetCoreID());
    return true;
}

void stop_web_server() {}
