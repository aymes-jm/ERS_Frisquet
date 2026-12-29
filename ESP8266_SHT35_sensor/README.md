# SHT35-Sensor — capteur SHT35 sur ESP8266 D1 mini

Firmware MicroPython pour **Wemos D1 mini (ESP8266)** avec un capteur **SHT35**
(Sensirion, famille SHT3x-DIS) sur I2C. La page web reprend la charte
esthétique du régulateur `Frisquet-ERS-control` et porte le titre
**SHT35-Sensor**.

## Fichiers

- `app.py` — code principal (driver SHT35, I2C, WiFi, NTP, mDNS, serveur web).
- `main.py` — lanceur `import app`.
- `static/index.html`, `static/style.css`, `static/app.js` — page web.
- `flash_micropython.sh` — flash du firmware ESP8266, compilation de `app.py`
  en `app.mpy` et copie de `main.py` + `static/`.
- `firmware/` — firmwares MicroPython ESP8266 téléchargés (non versionnés).

## Câblage

Module **Wemos D1 mini (ESP8266)** :

| Capteur SHT35 | D1 mini | GPIO |
|---|---|---|
| SDA | D2 | GPIO4 |
| SCL | D1 | GPIO5 |
| VCC | 3V3 | — |
| GND | GND | — |

La LED intégrée du D1 mini (GPIO2 / D4, active à l'état bas) s'allume 200 ms à
chaque lecture.

## Fonctionnalités

- Mesures **température** et **humidité** lues toutes les **2 secondes** et
  réactualisées sur la page toutes les **2 secondes** (`/data` + JS `fetch`).
- Capteur SHT35 adressé en I2C sur `0x44` ou `0x45` (détection automatique),
  mesure en répétabilité haute (`0x2400`, sans clock stretching) et contrôle
  CRC8 des deux grandeurs.
- WiFi selon la même stratégie que `Frisquet-ERS-control` :
  - mode **STA** par défaut : **`DOMOTIC`** / **`Hello!?123`** (2,4 GHz),
    3 tentatives de 12 s max, puis bascule automatique en mode AP de secours ;
  - mode **AP** : SSID **`SHT35-Sensor`** / mot de passe **`sht35123`**,
    adresse par défaut `192.168.4.1` ;
  - configuration persistée dans `/wifi.json`, NTP et reconnexion WiFi
    automatique en mode STA. La LED clignote à chaque lecture.
- Page web `http://<nom>.local/` (port 80) avec deux profils :
  - **standard** (sans session) : visualisation uniquement (capteur, erreur) ;
  - **admin** (mot de passe par défaut **`pwd`**) : accès à la section
    **WiFi** (nom réseau, paramètres STA/AP) et changement du mot de passe.
- Nom par défaut : **`sensor`** → **`http://sensor.local/`**.
  Le nom est validé (1 à 32 caractères : lettres minuscules, chiffres, tirets),
  réservé au mode admin, et s'applique au nom d'hôte réseau (si supporté par le
  port) et au répondeur mDNS intégré, sans redémarrage.
- Sortie série 115200 bauds :
  - `SENSOR READY addr=0x44 (SHT35)`
  - `TEMP=17.28,HUM=45.67`
  - `WIFI OK <ip>` / `WIFI STA FAIL -> AP` / `WIFI AP OK <ssid> <ip>`
  - `ERR SENSOR_NOT_FOUND` / `ERR READ ...` en cas de problème.

## Routes HTTP

- `/` : page `SHT35-Sensor`.
- `/data` : mesures et état au format JSON (`utc`, `temp`, `hum`,
  `valid_count`, `last_read_utc`, `err`, `is_admin`, `config_msg`). En mode
  admin avec `?full=1`, ajoute `name`, `mdns_url`, `wifi_mode`, `wifi_ssid`
  et `wifi_ap_ssid` ; ces champs et `name`/`mdns_url` sont `null` sinon.
- `/style.css`, `/app.js` : ressources statiques.

### Accès administrateur et WiFi

Le mot de passe initial est `pwd` ; il est persisté dans `/config.json` (clé
`web_password`) avec le nom réseau (`name`). En mode admin, un champ sécurisé
et son bouton permettent de le modifier ; un bouton « Repasser en mode
Standard » ferme la session. Les sessions sont en RAM (cookie
`HttpOnly`/`SameSite=Strict`, valable 12 h, perdues au redémarrage) et le mot
de passe n'est jamais renvoyé par `/data`.

- `POST /login` avec `password=...` : crée une session admin ;
- `POST /logout` : détruit la session et efface le cookie ;
- `POST /password` avec `new_password=...` : change le mot de passe (admin
  requis, 1 à 64 caractères) et invalide les autres sessions ;
- `/config` (`name=<nom>`, POST ou GET) : enregistre le nom réseau (admin
  requis). Sans en-tête `X-Requested-With: fetch`, redirige vers `/` ;
- `POST /wifi` avec
  `mode=sta|ap&ssid=...&password=...&ap_ssid=...&ap_password=...` : enregistre
  les paramètres dans `/wifi.json` et redémarre le module après 1,5 s (admin
  requis). Un mot de passe vide conserve l'existant ; les mots de passe ne sont
  jamais réaffichés. Validations : SSID 1–32 octets, mot de passe STA 0–64
  octets, mot de passe AP vide ou 8–63 octets. Le mode AP est choisi au
  démarrage ou sert de secours automatique après 3 échecs STA.

### API REST JSON des mesures datées

- `GET /api/measures` (alias `GET /api/measurements`) : dernière mesure avec sa
  date UTC :

```json
{
  "device": null,
  "date": "2026-12-28T00:04:39Z",
  "epoch": 1798416279,
  "temperature_c": 18.07,
  "humidity_pct": 56.1,
  "valid_count": 8,
  "error": null
}
```

- `GET /api/measures?limit=N` : les `N` dernières mesures datées (ordre
  chronologique croissant, défaut 20, maximum 32), issues d'un historique en
  RAM des 60 dernières mesures (2 min à 2 s) :

```json
{
  "device": null,
  "count": 2,
  "measurements": [
    {"date": "2026-12-28T00:04:37Z", "epoch": 1798416277,
     "temperature_c": 18.06, "humidity_pct": 56.1},
    {"date": "2026-12-28T00:04:39Z", "epoch": 1798416279,
     "temperature_c": 18.07, "humidity_pct": 56.1}
  ]
}
```

Les réponses API contiennent `Content-Type: application/json` et
`Access-Control-Allow-Origin: *`. La date est au format ISO 8601 UTC
(`AAAA-MM-JJTHH:MM:SSZ`) ; `epoch` est l'horodatage Unix en secondes.
`device` vaut `null` en mode standard et n'est renseigné que pour une session
administrateur (nom réseau réservé à l'admin).

## Installation sur le module

Brancher le module D1 mini en USB (ou via un adaptateur USB-série ; pour un
module nu, GPIO0 à GND au reset pour entrer en mode flash), puis :

```bash
./ESP8266_SHT35_sensor/flash_micropython.sh /dev/ttyUSB0
```

Le script détecte la taille de flash, choisit le firmware 1 Mo ou générique,
efface et écrit MicroPython v1.29.0 en mode `dout` (taille déclarée plafonnée à
4 Mo pour les modules 16 Mo), compile `app.py` en `app.mpy`, copie `main.py` et
`static/`, puis redémarre le module.

## Test PC / sans matériel

Le module peut être testé sur PC en simulant `machine`, `network`, `ntptime`,
`time`, `socket` et l'I2C : validation du nom réseau, persistance
`/config.json` et `/wifi.json`, authentification admin/sessions, réponses
`/`, `/data`, `/data?full=1`, `/config`, `/wifi`, réponses mDNS dynamiques et
calcul des mesures (trames SHT35 avec CRC8).

## Notes de conception

- Les fichiers statiques sont lus et envoyés par blocs de 512 octets pour
  limiter l'usage de la RAM sur ESP8266.
- Le répondeur mDNS maison utilise dynamiquement `device_name` ; un changement
  de nom est immédiatement pris en compte pour les requêtes suivantes.
- Le mode WiFi est chargé depuis `/wifi.json` avant la connexion ; en STA, un
  échec après 3 tentatives démarre le point d'accès de secours sans redémarrer.
  Le changement de configuration WiFi déclenche un redémarrage différé de
  1,5 s pour appliquer les nouveaux paramètres.
- Le capteur SHT35 est détecté aux adresses I2C `0x44` ou `0x45`. Le SHT35 ne
  fournit pas de pression : la page et l'API exposent uniquement la
  température et l'humidité relative.
- Conversion SHT3x : `T = -45 + 175 * raw_T / 65535` (°C) et
  `RH = 100 * raw_RH / 65535` (%).
