# Module ESP32 — capteur BMP280/BME280, web, mDNS, NTP et émetteur ERS

Portage du code MicroPython de l'ESP8266 vers un module **ESP32** (MicroPython v1.29.0).

## Fichiers

- `app.py` — code principal (capteur I2C, LED, WiFi, serveur web, mDNS, NTP, compteur 16 bits).
- `ers_tx.py` — émetteur ERS sur GPIO5 (3 trames espacées de 250 ms, génération RMT).
- `main.py` — lanceur `import app`.
- `flash_micropython.sh` — efface/flashe MicroPython ESP32 et copie les 3 fichiers.
- `firmware/` — firmware MicroPython ESP32 générique (non versionné).

## Câblage

| Élément | ESP32 |
|---|---|
| BMP280/BME280 SDA | GPIO21 |
| BMP280/BME280 SCL | GPIO19 |
| BMP280/BME280 VCC | 3,3 V |
| BMP280/BME280 GND | GND |
| LED intégrée | GPIO22 (active LOW ; adapter `LED_ACTIVE_LOW` dans `app.py`) |
| Émetteur OOK DATA | GPIO5 |
| Émetteur OOK GND | GND réelle (jamais une GPIO) |

## Installation

Brancher l'ESP32 en USB puis :

```bash
./ESP32/flash_micropython.sh /dev/ttyUSB0
```

Le script télécharge si besoin `ESP32_GENERIC-20260824-v1.29.0.bin` (MicroPython v1.29.0), efface la flash, écrit le firmware à l'adresse `0x1000`, copie `app.py`, `ers_tx.py`, `main.py` et redémarre.

> Pour une carte ESP32-S3/C3/S2, adapter le firmware et l'offset de flash dans le script.

## Fonctionnalités

- Lecture BME280/BMP280 toutes les 1 s (adresse `0x76`/`0x77`, chip ID `0x60`/`0x58`), LED allumée 200 ms.
- WiFi station `DOMOTIC` / `Hello!?123`, serveur HTTP port 80, page `ERS-SENSOR` avec heure UTC courante sous le titre, compteur 16 bits, heure UTC NTP de dernière lecture, température/humidité/pression, rafraîchissement 1 s.
- Page web : formulaire de commande chaudière (mode ECO/CONFORT/HORS GEL et consigne 0..100 %, valeur initiale 0 %, dernière consigne envoyée réaffichée sans écraser une saisie en cours, batterie toujours OK). L'envoi déclenche 2 groupes ERS espacés de 30 s sans bloquer le serveur web pendant l'attente. Le temps écoulé depuis le début du 1er groupe de la dernière commande est affiché en minutes/secondes.
- Auto-répétition : la dernière commande manuelle est renvoyée automatiquement toutes les 10 min (à +10 min, +20 min, ... après le dernier envoi manuel) pour éviter l'arrêt de la chaudière après 15 min sans commande. Une nouvelle commande manuelle réinitialise l'ancrage.
- mDNS natif MicroPython ESP32 configuré via `network.hostname("ers-sensor")` : `http://ers-sensor.local/`.
- Émetteur ERS : `mpremote connect /dev/ttyUSB0 exec "import ers_tx; ers_tx.test(0, 20, 0)"`. Par défaut le WiFi reste actif pendant l'émission (RMT insensible aux interruptions WiFi). La coupure pendant chaque groupe, hors intervalle de 30 s, reste disponible via `pause_wifi_during_tx=True` ou `ERS_CUT_WIFI_DURING_TX = True`.
- Timings de l'émetteur : généré par le périphérique **RMT** de l'ESP32 à la résolution 1 µs (demi-bit 825 µs, impulsion longue 1650 µs, gigue ~0,3 µs). Un repli logiciel calibré (`SOFT_HALF_BIT_US = 812`) reste disponible si RMT est indisponible.
