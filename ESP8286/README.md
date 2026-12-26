# Module ESP8266 / ESP8285 — BMP280 sous MicroPython

## Fichiers

- `app.py` — code principal MicroPython (capteur, LED, WiFi, serveur web, mDNS).
- `ers_tx.py` — émetteur ERS sur GPIO13 (D7) pour module OOK 433,92 MHz (3 trames espacées de 250 ms ; GPIO15/D8 à GND).
- `main.py` — lanceur minimal (`import app`).
- `app.mpy` — version précompilée de `app.py` uploadée sur le module (évite un `MemoryError` de compilation sur ESP8266 ; généré par le script).
- `flash_micropython.sh` — installation de MicroPython, compilation de `app.py`, copie de `app.mpy` et `main.py`.
- `firmware/` — firmwares MicroPython ESP8266 téléchargés (non versionnés).

## Câblage BMP280/BME280

Module **Wemos D1 mini (ESP8266)** :

| Capteur | D1 mini |
|---|---|
| SDA | D2 (GPIO4) |
| SCL | D1 (GPIO5) |
| VCC | 3,3 V |
| GND | GND |

La **LED intégrée du D1 mini** (GPIO2 / D4, active à l'état bas) est allumée pendant **200 ms** à chaque lecture, avec une période de **1 seconde** entre les lectures.

## WiFi et serveur web

- WiFi station : **`DOMOTIC`** / mot de passe **`Hello!?123`** (2,4 GHz).
- Le module affiche son IP sur la sortie série : `WIFI OK 192.168.x.x`.
- Mise à l'heure par **NTP** (`pool.ntp.org`) après la connexion WiFi, resynchronisation périodique.
- Serveur HTTP sur le **port 80** : titre de page **`ERS-SENSOR`** ; page simple avec le **compteur 16 bits des lectures valides** (rebouclé de 65535 à 0) et l'**heure UTC de la dernière lecture** au même format que les infos capteur (paragraphes `<p>`), puis température, humidité (BME280) et pression. La page se rafraîchit toutes les 5 s.
- Découverte automatique par **mDNS** : le module répond au nom **`ers-sensor.local`** → page accessible via `http://ers-sensor.local/` (selon le système client : Avahi/Bonjour, ou résolveur mDNS).
- Le compteur n'est incrémenté que si la lecture capteur est réussie et dans les plages plausibles (`-40..85 °C`, `300..1100 hPa`, `0..100 %`).

Le code détecte automatiquement le chip ID :

- **BMP280** (`0x58`) : température + pression → `TEMP=...,PRESS=...` ;
- **BME280** (`0x60`) : température + humidité + pression → `TEMP=...,HUM=...,PRESS=...`.

## Installation de MicroPython

Brancher le module ESP en USB (ou via un adaptateur USB-série ; pour un module nu ESP-12/ESP8285, relier GPIO0 à GND au moment du reset pour entrer en mode flash), puis :

```bash
./flash_micropython.sh /dev/ttyUSB0
```

Le script :

1. détecte la taille de flash avec `esptool` ;
2. choisit le firmware adapté (variante 1 Mo pour les modules ESP8285/1 Mo, firmware générique pour ≥ 2 Mo) ;
3. efface la flash et écrit MicroPython v1.29.0 ;
4. compile `app.py` en `app.mpy` avec `mpy-cross` ;
5. copie `app.mpy` et `main.py` sur le module ;
6. redémarre le module.

La découverte mDNS est assurée par le module : `http://ers-sensor.local/` (réponse mDNS A vers l'IP du module).

## Émetteur ERS (module OOK 433 MHz sur GPIO13)

- `ers_tx.py` : émission d'un groupe de 3 trames ERS sur **GPIO13 (D7)** (module OOK, masse sur une vraie GND, pas GPIO15).
- Commande : `time.sleep_us()` est calibré (`HALF_BIT_US = 675`) pour compenser l'overhead ESP8266 et obtenir des demi-bits réels proches de 825 µs.
- `ers_tx.test(mode, setpoint, battery)` coupe le WiFi/AP pendant l'émission (les interruptions WiFi allongent les impulsions et corrompent les trames).
- Exemple : `mpremote connect /dev/ttyUSB0 exec "import ers_tx; ers_tx.test(0, 20, 0)"`.
- Fréquence réelle mesurée du module émetteur de test : environ **433,775 MHz** (quartz annoncé 433,92 MHz) ; accorder le HackRF sur cette fréquence pour l'écoute. Le décodeur `ers_monitor.py` accepte les impulsions asymétriques dues au délai de démarrage de ce type de module OOK.

Le code produit alors sur la liaison série (115200 bauds) :

```text
SENSOR READY addr=0x76 chip=0x60 (BME280)
TEMP=17.28,HUM=45.67,PRESS=1011.36
...
```

En cas d'absence du capteur : `ERR SENSOR_NOT_FOUND scan=[...]` toutes les secondes.

## Test manuel avec `mpremote`

```bash
mpremote connect /dev/ttyUSB0
# dans le REPL MicroPython :
#   import main   (ou reset pour lancer main.py automatiquement)
```

Ou directement :

```bash
mpremote connect /dev/ttyUSB0 run main.py
```
