# Monitoring Frisquet ERS (HackRF One)

## Contenu

- [`docs/analyse-protocole-ers.md`](docs/analyse-protocole-ers.md) — synthèse technique du protocole Eco Radio System (433,42 MHz).
- [`ers_monitor.py`](ers_monitor.py) — script de monitoring continu avec HackRF One (SoapySDR).
- [`arduino_tx/`](arduino_tx/) — émetteur Arduino Uno de test (module 433,92 MHz) et son interface RS232.
- [`arduino_bme280/`](arduino_bme280/) — lecture température/humidité GY-BM 280 (BME280) sur Arduino Uno, sortie RS232 9600 bauds (CSB sur D7, SDO sur D8 pilotés par le sketch).
- [`ESP8286/`](ESP8286/) — test BMP280 (I2C GPIO4=SDA, GPIO5=SCL) sous MicroPython avec script d'installation du firmware ESP8266.
- [`ESP8266_BME280_sensor/`](ESP8266_BME280_sensor/) — capteur BME280 sur D1 mini (ESP8266) : page web `BME280-Sensor`, mesures température/humidité/pression actualisées toutes les 2 s, WiFi STA/AP avec secours AP, admin par mot de passe et nom réseau réservé à l'admin.
- [`ESP8266_SHT35_sensor/`](ESP8266_SHT35_sensor/) — capteur SHT35 sur D1 mini (ESP8266) : page web `SHT35-Sensor`, température et humidité (sans pression), mesures actualisées toutes les 2 s, WiFi STA/AP avec secours AP, admin par mot de passe et nom réseau réservé à l'admin.
- [`ESP32/`](ESP32/) — portage MicroPython complet sur ESP32 (capteur d'environnement via MQTT, web, mDNS, NTP, émetteur ERS GPIO5).
- [`ESP32_ERS_control/`](ESP32_ERS_control/) — firmware ESP32 « Frisquet-ERS-control » avec régulation MPC embarquée, repli capteurs et monitoring 3 h.
- [`control_simulation/`](control_simulation/) — simulation Python de la loi de commande MPC (modèle thermique, scénarios, GUI Tkinter).
- [`pc_monitor/`](pc_monitor/) — moniteur PC (SDR HackRF + MQTT, base SQLite) et identification des constantes de temps chauffage/extérieur.

## Protocole ERS — synthèse

Détail complet dans [`docs/analyse-protocole-ers.md`](docs/analyse-protocole-ers.md).

### Émissions radio

- **Fréquence** : 433,42 MHz (433,425 MHz), modulation **OOK/ASK**.
- **Codage** : Manchester différentiel (transition = `1`, pas de transition = `0`).
- **Timing** : demi-bit de **825 µs**, débit d'environ **606 bit/s**, bits transmis **LSB first**.
- **Bit-stuffing** : insertion d'un `0` après cinq `1` consécutifs, sur les octets **4 à 14**.
- Chaque trame fait **16 octets** (~215 ms).
- Les trames de commande sont envoyées par **groupes de 3 trames**, séparées d'environ **250 ms** dans un groupe.
- **2 groupes** sont envoyés à **30 s d'intervalle** avec la même consigne.
- Les consignes sont ainsi émises par **2 groupes de 3 trames toutes les 10 minutes**.

### Structure d'une trame (16 octets)

| Octets | Contenu |
|---|---|
| 1–2 | `00 00` — préambule (synchronisation horloge) |
| 3 | `7E` — début de trame |
| 4–5 | **ID de la chaudière** (2 octets) |
| 6–8 | `00 20 00` — constantes |
| 9 | Numéro de trame dans le groupe : `00`, `01` ou `02` |
| 10 | **Mode** : `0x80 \| mode` pour les trames 0–1, `mode` seul pour la trame 2 — `0` = éco/réduit, `3` = confort, `4` = hors gel |
| 11 | **Consigne de chauffe en %** (entier de `0` à `100`) |
| 12 | État batterie (`00` = OK, `01` = faible) |
| 13–14 | **Checksum 16 bits** (poids fort puis poids faible) |
| 15 | `FF` — fin de données |
| 16 | Épilogue : `80` pour les trames 0–1, `00` pour la trame 2 (captures réelles) |

### Checksum et sémantique

- **Checksum** : `octets 13–14 = (− somme des octets 4 à 12) & 0xFFFF`.
- **Consigne** : `0` = chaudière arrêtée ; pour Hydromotrix / Hydroconfort, la température d'eau correspondante est estimée par `temp_eau (°C) = (consigne + 41) / 1,9`.
- Des trames spéciales de **21 octets** (mode test / appairage) existent en plus des trames de commande normales.

Exemple de trame valide :

```text
00 00 7E 75 9F 00 20 00 02 00 00 00 FE CA FF 00
ID=759F | trame=2 | mode=éco/réduit (0) | consigne=0% | checksum=OK
```

## Environnement virtuel Python

Un environnement `.venv` est installé dans le répertoire du projet avec `numpy`, `scipy` et les bindings `SoapySDR`.

```bash
source .venv/bin/activate
# ou utiliser directement .venv/bin/python
```

Les dépendances Python sont listées dans `requirements.txt`. Les bindings Python SoapySDR nécessitent le paquet système `libsoapysdr0.8` et le module HackRF (`libHackRFSupport.so`).

## Prérequis matériels / système

- HackRF One connecté en USB
- SoapySDR avec le module HackRF (`libHackRFSupport.so`)

## Utilisation

Test rapide du décodeur sans radio :

```bash
.venv/bin/python ers_monitor.py --self-test
```

Monitoring continu (journal dans `ers_commands.log`) :

```bash
.venv/bin/python ers_monitor.py
```

Options utiles :

```bash
.venv/bin/python ers_monitor.py --freq 433.42e6 --log ers_commands.log
.venv/bin/python ers_monitor.py --lna 40 --vga 50 --amp 14   # signal faible
.venv/bin/python ers_monitor.py --lna 24 --vga 30 --amp 0    # signal fort / saturation
.venv/bin/python ers_monitor.py --status-interval 10 --debug
```

Régulation automatique de gain (AGC) :

- **Calibration initiale sur le bruit de fond** : mesure du RMS I/Q hors signal sur ~0,4 s et réglage de VGA/LNA pour viser `sigma ≈ 3,0 LSB` (plage acceptée 2,2–4,0 LSB).
- **Ajustement sur trame valide** : à la réception d'une trame dont le checksum est OK, mesure du niveau de signal (p99 de l'enveloppe) et de la saturation ADC ; corrige le gain si le signal est trop faible, trop fort ou saturé. L'ajustement est appliqué en fin de burst pour ne pas perturber les trames 0–2.
- Les actions AGC sont journalisées sur `stderr` avec le détail des changements (`LNA x->y`, `VGA x->y`).

Le script affiche chaque commande décodée sur la sortie standard et l'ajoute au fichier de log :

```text
2026-12-23T21:57:51.679580+01:00 | ID=03B9 | trame=0 | mode=confort (3) | consigne=100% | batterie=OK | checksum=OK | brute=00 00 7E ...
```

## Émetteur Arduino Uno (test)

Le dossier [`arduino_tx/`](arduino_tx/) contient un sketch Arduino Uno (`arduino_tx/ers_tx/ers_tx.ino`) qui émet un groupe de **3 trames ERS** sur la pin logique **D2**, reliée à un module émetteur OOK 433 MHz.

- **Quartz de test : 433,92 MHz** (et non 433,42 MHz) pour ne pas solliciter la chaudière ni brouiller le satellite propriétaire ; validation avec `ers_monitor.py --freq 433.92e6`.
- **Interface RS232** : **9600 bauds, 8N1** (8 bits de données, pas de parité, 1 stop), lignes ASCII terminées par `\n` (`\r` ignoré) :

```text
ERS <mode> <consigne> <batterie>\n
```

| Paramètre | Valeurs |
|---|---|
| `mode` | `0` = éco/réduit, `3` = confort, `4` = hors gel |
| `consigne` | entier `0` à `100` (%) |
| `batterie` | `0` = OK, `1` = faible |

Exemple : `ERS 3 55 0`.

Réponses : `ERS_TX READY` au démarrage, `ACK <mode> <consigne> <batterie>` à la réception valide, `DONE ...` après émission, ou `ERR format|mode|consigne|batterie|too_long`.

Détails du câblage et du test : [`arduino_tx/README.md`](arduino_tx/README.md).

Si aucune trame n'est reçue, vérifier :
1. que le HackRF est bien détecté (`SoapySDR` / `hackrf_info`) ;
2. que le gain n'est pas trop faible ni en saturation (voir le statut `[status]`) ;
3. que le satellite émet bien (changer la consigne sur le thermostat) ;
4. que la fréquence est bien **433,42 MHz** (et non 433,92 MHz).
# ERS_Frisquet
