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
- WiFi station : **`DOMOTIC`** / **`Hello!?123`** (2,4 GHz), NTP, reconnexion
  WiFi automatique. La LED clignote à chaque lecture.
- Page web `http://<nom>.local/` (port 80) avec :
  - section **Capteur** : température (°C), humidité (%),
    compteur de lectures valides, heure UTC de dernière lecture et erreur ;
  - section **Paramètres réseau** : nom publié sur le réseau, modifiable et
    persisté dans `/config.json`.
- Nom par défaut : **`sensor`** → **`http://sensor.local/`**.
  Le nom est validé (1 à 32 caractères : lettres minuscules, chiffres, tirets)
  et s'applique au nom d'hôte réseau (si supporté par le port) et au répondeur
  mDNS intégré, sans redémarrage.
- Sortie série 115200 bauds :
  - `SENSOR READY addr=0x44 (SHT35)`
  - `TEMP=17.28,HUM=45.67`
  - `ERR SENSOR_NOT_FOUND` / `ERR READ ...` en cas de problème.

## Routes HTTP

- `/` : page `SHT35-Sensor`.
- `/data` : mesures et état au format JSON (`utc`, `name`, `mdns_url`, `temp`,
  `hum`, `valid_count`, `last_read_utc`, `err`, `config_msg`).
- `/config?name=<nom>` : enregistre le nom réseau puis redirige vers `/`.
- `/style.css`, `/app.js` : ressources statiques.

### API REST JSON des mesures datées

- `GET /api/measures` (alias `GET /api/measurements`) : dernière mesure avec sa
  date UTC :

```json
{
  "device": "sensor",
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
  "device": "sensor",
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

## Installation sur le module

Brancher le module D1 mini en USB (ou via un adaptateur USB-série ; pour un
module nu, GPIO0 à GND au reset pour entrer en mode flash), puis :

```bash
./ESP8266_SHT35_sensor/flash_micropython.sh /dev/ttyUSB0
```

Le script détecte la taille de flash, choisit le firmware 1 Mo ou générique,
efface et écrit MicroPython v1.29.0, compile `app.py` en `app.mpy`, copie
`main.py` et `static/`, puis redémarre le module.

## Test PC / sans matériel

Le module peut être testé sur PC en simulant `machine`, `network`, `ntptime`,
`time`, `socket` et l'I2C : validation du nom réseau, persistance
`/config.json`, réponses `/`, `/data`, `/config`, réponses mDNS dynamiques et
calcul des mesures (trames SHT35 avec CRC8).

## Notes de conception

- Les fichiers statiques sont lus et envoyés par blocs de 512 octets pour
  limiter l'usage de la RAM sur ESP8266.
- Le répondeur mDNS maison utilise dynamiquement `device_name` ; un changement
  de nom est immédiatement pris en compte pour les requêtes suivantes.
- Le capteur SHT35 est détecté aux adresses I2C `0x44` ou `0x45`. Le SHT35 ne
  fournit pas de pression : la page et l'API exposent uniquement la
  température et l'humidité relative.
- Conversion SHT3x : `T = -45 + 175 * raw_T / 65535` (°C) et
  `RH = 100 * raw_RH / 65535` (%).
