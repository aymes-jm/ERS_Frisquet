# Frisquet ERS Control — portage ESP-IDF (C++17)

Portage natif C++17 de l'application MicroPython `ESP32_ERS_control/` vers
ESP-IDF 5.3 pour ESP32 classique.

Le comportement fonctionnel est conservé : régulation MPC (modèles complet et
réduit), mode manuel, mode Jour/Nuit, sécurité (veille web, seuil de
température), estimation en ligne des paramètres thermiques, historique 3 h,
journal de démarrage, MQTT Tasmota (température intérieure, extérieure et
vent), serveur web/API, WiFi STA avec repli AP, mDNS, NTP et émission ERS sur
GPIO 5.

## Arborescence

```
CMakeLists.txt              projet ESP-IDF
partitions.csv              table de partitions (app 1,5 Mo, NVS 20 Ko)
sdkconfig.defaults          configuration par défaut (ESP32, 4 Mo)
main/
  main.cpp                  point d'entrée app_main
  app.hpp / app.cpp         état, logique, persistance NVS, MQTT, WiFi,
                            estimateur, historique, boucle de régulation
  mpc.hpp / mpc.cpp         régulateur MPC (portage de control.py)
  ers_tx.hpp / ers_tx.cpp   trame ERS + RMT TX (portage de ers_tx.py)
  web.hpp / web.cpp         serveur HTTP et routes (portage des handlers)
  static/                   ressources web embarquées dans le firmware
  idf_component.yml         dépendance espidf/mdns
```

## Construction

Prérequis :

- ESP-IDF **v5.3.x** installé et exporté (`source $IDF_PATH/export.sh`)
- Python de l'environnement ESP-IDF
- accès réseau au premier build pour récupérer le composant géré
  `espressif/mdns` (version résolue : 1.16.1)

Commandes :

```bash
source $IDF_PATH/export.sh
cd ESP32_ERS_control_ESP-IDF
idf.py set-target esp32
idf.py build
```

Le binaire est généré dans `build/frisquet_ers_control.bin`. Taille observée
lors de la vérification : environ 1,11 Mo pour une partition application de
1,5 Mo (29 % libres).

## Répartition des cœurs (dual-core)

Le firmware ESP-IDF utilise les deux cœurs de l'ESP32 :

- **Core 0** : pile réseau (WiFi ou Ethernet `open_eth`, lwIP, MQTT, SNTP,
  mDNS dans la mesure du possible) et tâche du serveur HTTP `esp_http_server`
  (`config.core_id = 0`).
- **Core 1** : tâche `control_task` épinglée, qui exécute le séquencement de la
  régulation (MPC, sécurités, historique, estimateur, journal de démarrage) et
  l'émission ERS RMT GPIO 5 (groupes 1 et 2, temporisation 30 s).

Les tâches sont créées dans `main.cpp` avec `xTaskCreatePinnedToCore` et
s'enregistrent séparément auprès du TWDT. L'état partagé `g_app` est protégé
par un mutex récursif (`AppLock`) : les handlers web ne le conservent pas
pendant l'envoi HTTP, et la boucle de régulation le libère pendant l'émission
ERS afin que le serveur web reste réactif pendant les trames 433 MHz. Les
tâches WiFi et lwIP sont fixées sur le core 0 (`sdkconfig.defaults`).

Au démarrage, les journaux série confirment l'affectation :

```text
web: HTTP server started on port 80 (core 0)
main: NETWORK task core=0
main: CONTROL task core=1
```

## Test dans QEMU

Le firmware peut être testé dans le fork QEMU Espressif avec un broker MQTT
simulé sur l'hôte. Le mode test est activé par l'option Kconfig
`CONFIG_ERS_QEMU_TEST` (`sdkconfig.qemu.defaults`) : il utilise le contrôleur
Ethernet émulé `open_eth` à la place du WiFi (non émulé par QEMU) et le broker
MQTT par défaut `mqtt://10.0.2.2:1883` (hôte vu depuis le réseau slirp). Le
chemin WiFi normal n'est pas modifié lorsque l'option est désactivée.

```bash
source $IDF_PATH/export.sh
python $IDF_PATH/tools/idf_tools.py install qemu-xtensa
cd ESP32_ERS_control_ESP-IDF
idf.py -B build_qemu -DSDKCONFIG=build_qemu/sdkconfig \
    -DSDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.qemu.defaults" \
    set-target esp32 build
python tools/qemu_test/run_qemu_test.py
```

Le script démarre un broker MQTT 3.1.1 minimal avec publication périodique des
payloads Tasmota `tele/LAMPESALON/SENSOR` et `tele/WIND/SENSOR`, lance QEMU
avec redirection du port HTTP 80 vers `127.0.0.1:8080`, puis vérifie :

- obtention du bail Ethernet et démarrage du serveur web ;
- connexion MQTT et réception des capteurs intérieur/extérieur/vent via `/data` ;
- authentification web, `/data?full=1`, ressources statiques gzip et `/history` ;
- émission ERS automatique puis commande manuelle (`/cmd?mode=3&consigne=55`)
  avec les deux groupes de trames ;
- journal de démarrage et persistance NVS.

Pour tester interactivement dans Chrome (sans lancer la suite de tests
automatique), utiliser :

```bash
python tools/qemu_test/run_qemu_interactive.py
```

Le script démarre le broker simulé et QEMU, attend que l'application soit prête,
puis ouvre Chrome sur `http://127.0.0.1:8080/` (mot de passe web par défaut :
`pwd`). `Ctrl-C` dans le terminal arrête QEMU et le broker. L'option
`--no-browser` permet d'ouvrir l'URL manuellement.

Les journaux sont conservés dans `build_qemu/qemu_test/`. Limites de
l'émulation : le WiFi n'est pas émulé (d'où le chemin Ethernet de test), le
périphérique RMT n'est pas émulé (le mode test force le repli logiciel GPIO 5),
et les broches GPIO ne sont pas observées physiquement. Ce test valide le
fonctionnement logiciel dans QEMU mais ne remplace pas une validation sur ESP32
réel.

## Flashage (non effectué lors de la vérification)

Aucun ESP32 n'étant connecté lors de la vérification, le portage a été validé
par la compilation et par les tests logiciels dans QEMU (voir ci-dessus), mais
pas sur matériel réel. Pour flasher sur un ESP32 :

```bash
idf.py -p /dev/ttyUSB0 flash monitor
```

## Différences par rapport à la version MicroPython

- **Persistance** : les fichiers JSON de la MicroPython (`config.json`,
  `wifi.json`, `boot_log.json`, `estim.json`) sont remplacés par des chaînes
  JSON stockées dans la partition NVS (namespace `frisquet`, clés `config`,
  `wifi`, `boots`, `estim`). Les formats de données et les valeurs par défaut
  sont identiques.
- **Ressources statiques** : les 22 fichiers de `main/static/` (versions
  brutes et `.gz`) sont embarqués dans le firmware via `EMBED_FILES` et servis
  par `esp_http_server`, avec sélection gzip selon `Accept-Encoding` et mêmes
  en-têtes de cache que la version Python.
- **HTTP** : `esp_http_server` remplace le serveur asynchrone MicroPython. Les
  routes, méthodes, cookies de session, réponses JSON/303 et contrôles
  administrateur sont reproduits. La limite de handlers URI est portée à 32
  (24 routes enregistrées, la valeur par défaut de 8 tronquait les routes
  `/manual`, `/auto`, `/config`, `/data`, `/history` et les fichiers statiques)
  et la taille maximale des en-têtes de requête est portée à 4096 octets
  (`CONFIG_HTTPD_MAX_REQ_HDR_LEN`) pour accepter les requêtes de Chrome, qui
  dépassent la valeur par défaut de 512 octets (réponse 431 « Header fields are
  too long »).
- **ERS** : émission via le nouveau pilote RMT (`driver/rmt_tx.h`), avec repli
  logiciel si RMT indisponible. Deux groupes de 3 trames espacés de 250 ms,
  groupes espacés de 30 s.
- **WiFi / mDNS / NTP** : pile ESP-IDF native (`esp_wifi`, `esp_netif`,
  `espressif/mdns`, `esp_netif_sntp`).
- **Watchdog** : `esp_task_wdt` avec timeout 20 s, réarmé dans la boucle
  principale.
- **API mémoire** : le bloc `mem` de `/data` expose les métriques du tas
  ESP-IDF (`gc_free`/`gc_alloc` mappés sur le tas libre/alloué, plus
  `idf_total`, `idf_free`, `idf_largest`, `idf_min`).

## Configuration par défaut

Identique au projet MicroPython :

- WiFi STA : `DOMOTIC` / `Hello!?123`, 3 tentatives de 5 s puis repli AP
  `Frisquet-ERS-Control` / `frisquet123`
- MQTT : `192.168.1.7:1883`, topics `tele/LAMPESALON/SENSOR` et
  `tele/WIND/SENSOR`
- mDNS : `frisquet-ers-control.local`
- Mot de passe web : `pwd`
- LED : GPIO 22, active à l'état bas, 200 ms par mesure MQTT
- ERS : GPIO 5, batterie 0
