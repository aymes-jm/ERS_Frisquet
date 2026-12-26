# Module ESP32 — capteur MQTT, web, mDNS, NTP et émetteur ERS

Portage du code MicroPython de l'ESP8266 vers un module **ESP32** (MicroPython v1.29.0).

## Fichiers

- `app.py` — code principal (capteur d'environnement via MQTT, LED, WiFi, serveur web, mDNS, NTP, compteur 16 bits).
- `ers_tx.py` — émetteur ERS sur GPIO5 (3 trames espacées de 250 ms, génération RMT).
- `umqtt/simple.py` — client MQTT MicroPython.
- `static/style.css`, `static/app.js` (+ versions `.gz`) — feuille de style et JavaScript de la page web.
- `main.py` — lanceur `import app`.
- `flash_micropython.sh` — efface/flashe MicroPython ESP32 et copie les fichiers.
- `firmware/` — firmware MicroPython ESP32 générique (non versionné).

## Câblage

| Élément | ESP32 |
|---|---|
| LED intégrée | GPIO22 (active LOW ; adapter `LED_ACTIVE_LOW` dans `app.py`) |
| Émetteur OOK DATA | GPIO5 |
| Émetteur OOK GND | GND réelle (jamais une GPIO) |

Le capteur d'environnement intérieur n'est plus relié en I2C à l'ESP32 : ses mesures sont lues sur le serveur MQTT `192.168.1.7:1883`, topic `tele/LAMPESALON/SENSOR` (JSON Tasmota BME280/BMP280). L'environnement extérieur (température/humidité SHT3X et anémomètre TX20 : vitesse et direction du vent) est lu sur le même broker, topic `tele/WIND/SENSOR`.

## Installation

Brancher l'ESP32 en USB puis :

```bash
./ESP32/flash_micropython.sh /dev/ttyUSB0
```

Le script télécharge si besoin `ESP32_GENERIC-20260824-v1.29.0.bin` (MicroPython v1.29.0), efface la flash, écrit le firmware à l'adresse `0x1000`, copie `app.py`, `ers_tx.py`, `main.py` et le module `umqtt`, puis redémarre.

> Pour une carte ESP32-S3/C3/S2, adapter le firmware et l'offset de flash dans le script.

## Fonctionnalités

- Capteur d'environnement intérieur via MQTT `192.168.1.7:1883`, topic `tele/LAMPESALON/SENSOR` (JSON Tasmota BME280/BMP280) : mise à jour à chaque mesure valide reçue, LED allumée 200 ms.
- Capteur d'environnement extérieur via MQTT, topic `tele/WIND/SENSOR` (SHT3X température/humidité + TX20 vent vitesse/direction) : température, humidité, vent actuel/moyen/rafale et direction affichés sur la page web, avec heure UTC de dernière lecture extérieure.
- WiFi station `DOMOTIC` / `Hello!?123`, serveur HTTP port 80, page `ERS-SENSOR` avec heure UTC courante sous le titre, compteur 16 bits, heure UTC NTP de dernière lecture, température/humidité/pression, rafraîchissement 1 s.
- Page web : formulaire de commande chaudière (mode ECO/CONFORT/HORS GEL et consigne 0..100 %, valeurs initiales 0 %, dernier mode et dernière consigne envoyés réaffichés sans écraser une saisie en cours, batterie toujours OK). L'envoi déclenche 2 groupes ERS espacés de 30 s sans bloquer le serveur web pendant l'attente. Le temps écoulé depuis le début du 1er groupe de la dernière commande est affiché en minutes/secondes.
- Historique graphique : échantillonnage des capteurs toutes les 30 s en RAM sur 3 h (360 points), avec courbes température intérieure, température extérieure et consignes de commande (0..100 %) superposées. Le graphique (canvas HTML) et les données `/history` (découpées en paquets de 30 points) sont réactualisés toutes les 30 s ; les valeurs courantes sont mises à jour toutes les 2 s via `/data` en requêtes séquentielles sans recharger la page (fallback sans JS : 5 s).
- Auto-répétition : la dernière commande manuelle est renvoyée automatiquement toutes les 10 min (à +10 min, +20 min, ... après le dernier envoi manuel) pour éviter l'arrêt de la chaudière après 15 min sans commande. Une nouvelle commande manuelle réinitialise l'ancrage.
- Robustesse : timeout MQTT borné conservé après chaque lecture (évite les `EAGAIN` au ping et les reconnexions bloquantes), économie d'énergie WiFi désactivée (`pm=0`), collecte mémoire `gc.collect()` toutes les 5 s, JSON `/data` construit sans `json.dumps`, envoi HTTP fragmenté non bloquant, CSS/JS externalisés et compressés (gzip), rejet immédiat des connexions de préconnexion sans requête, et redémarrage automatique en cas d'erreur non gérée avec trace écrite dans `/error.log` et sur la série.
- mDNS natif MicroPython ESP32 configuré via `network.hostname("ers-sensor")` : `http://ers-sensor.local/`.
- Émetteur ERS : `mpremote connect /dev/ttyUSB0 exec "import ers_tx; ers_tx.test(0, 20, 0)"`. Par défaut le WiFi reste actif pendant l'émission (RMT insensible aux interruptions WiFi). La coupure pendant chaque groupe, hors intervalle de 30 s, reste disponible via `pause_wifi_during_tx=True` ou `ERS_CUT_WIFI_DURING_TX = True`.
- Timings de l'émetteur : généré par le périphérique **RMT** de l'ESP32 à la résolution 1 µs (demi-bit 825 µs, impulsion longue 1650 µs, gigue ~0,3 µs). Un repli logiciel calibré (`SOFT_HALF_BIT_US = 812`) reste disponible si RMT est indisponible.
