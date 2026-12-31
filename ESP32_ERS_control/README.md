# Frisquet-ERS-control — régulation MPC embarquée sur ESP32

Nouveau firmware MicroPython pour ESP32 qui pilote la chaudière Frisquet via
l'émetteur ERS 433 MHz et régule automatiquement la température intérieure avec
une commande prédictive (MPC) embarquée, sans dépendance NumPy/SciPy.

## Fichiers

- `app.py` — orchestrateur : WiFi, MQTT, NTP, mDNS, serveur web, historique
  3 h, modes de fonctionnement (Arrêt, Manuel, Régulation, Jour/Nuit), envoi ERS.
- `control.py` — contrôleur MPC autonome (MicroPython) : modèle thermique,
  optimisation bornée par descente par coordonnées, fenêtre de prédiction
  commandable `t+d … t+d+Np-1`, mode complet et repli sur `Tint` seul.
- `ers_tx.py` — émetteur ERS RMT GPIO5 (16 octets, ID `0x759F`, demi-bit
  825 µs), groupes de 3 trames espacées de 250 ms.
- `umqtt/simple.py`, `umqtt/__init__.py` — client MQTT MicroPython.
- `static/index.template.html`, `static/index.html`, `static/etat.template.html`,
  `static/etat.html`, `static/etat.js`, `static/aide.html`, `static/style.css`,
  `static/app.js` et `static/app_0.js` … `static/app_4.js` (+ `.gz`) — page web
  statique `Frisquet-ERS-control` (remplie via `/data`), graphiques 3 h
  températures et commande/Tchauffage, page séparée `/etat` pour l'état, les
  démarrages et la mémoire, et explications des paramètres sur `/aide`.
  `build_static.py` génère la page principale allégée et découpe le JavaScript
  en petits fichiers séquentiels pour que chaque réponse HTTP reste petite (les
  routes `/style.css` et `/app.js` restent disponibles en repli).
- `main.py`, `wifi_boot.py` — initialisation WiFi avant chargement de `app`
  (préserve la mémoire du driver WiFi sur ESP32), puis lancement de `app`.
- `build_strings.py` — prépare la compilation de `app.py` pour l'ESP32 : les
  chaînes de message peu fréquentes sont externalisées dans `/strings.bin`
  (lues à la demande par `_S(index)`) afin de réduire le tas GC occupé par les
  objets chaîne et d'éviter que MicroPython n'étende son tas aux dépens de
  l'IDF/WiFi. Le code source `app.py` reste lisible et modifiable.
- Watchdog : `machine.WDT` est activé dans la boucle principale avec un délai
  de 20 s ; la boucle est réarmée à chaque itération et l'ESP32 redémarre
  automatiquement en cas de blocage (le mode et les paramètres persistés sont
  rechargés au démarrage).
- `flash_micropython.sh` — flash MicroPython ESP32, compilation `.mpy` de
  `app.py`, `control.py`, `ers_tx.py` et copie des fichiers (`config.json` par
  défaut est créé à l'exécution).
- `tools/qemu_test/` — simulation QEMU de l'application originale avec
  MicroPython v1.29.0, broker MQTT Tasmota simulé et accès web (voir
  « Test dans QEMU » ci-dessous).

## Matériel et réseau

| Élément | Valeur |
|---|---|
| WiFi station (défaut) | `DOMOTIC` / `Hello!?123` ; bascule AP après 3 échecs |
| WiFi AP (défaut) | SSID `Frisquet-ERS-Control` / mot de passe `frisquet123` |
| MQTT | `192.168.1.7:1883` |
| Capteur intérieur `Tint` | `tele/LAMPESALON/SENSOR`, échantillonnage capteur ~30 s |
| Capteur extérieur `Text` | `tele/WIND/SENSOR` |
| LED | GPIO22 active LOW, allumée 200 ms à chaque mesure valide |
| Émetteur ERS | GPIO5 |
| mDNS / page | `http://frisquet-ers-control.local/` — titre `Frisquet-ERS-control` |

## Modes de fonctionnement

Le mode courant est persisté dans `/config.json` (clé `control_mode`) :

| Mode | `control_mode` | Comportement |
|---|---|---|
| **Arrêt** | `stop` | Au passage dans ce mode (ou au démarrage si le mode était déjà Arrêt), une commande logique **HORS GEL (4) à 0 %** est émise en deux groupes ERS, puis **plus aucune commande** n'est envoyée : ni auto-répétition, ni commande périodique, ni failsafe. |
| **Manuel** | `manual` | Commande ERS immédiate (mode ECO/CONFORT/HORS GEL + consigne 0–100 %), MPC désactivé, auto-répétition toutes les 10 min. |
| **Régulation** | `auto` | Régulation MPC avec une consigne unique de température intérieure. |
| **Jour/Nuit** | `day_night` | Régulation MPC avec consigne jour et consigne nuit ; la montée nuit→jour s'effectue en rampe centrée (paliers à pente constante), le passage jour→nuit est direct sans rampe. |

### Sécurité automatique (onglet Sécurité)

L'onglet **Sécurité** de la page (admin requis) règle deux protections qui
forcent le passage en **mode Arrêt** (commande HORS GEL 0 % en deux groupes
ERS, puis plus aucune commande) :

| Paramètre | Clé `/config.json` | Défaut | Bornes / comportement |
|---|---|---|---|
| Veille web active | `web_watchdog_enabled` | 1 (activé) | 0 pour désactiver |
| Durée sans connexion web (h) | `web_watchdog_hours` | 24,0 h | 1–720 h ; toute requête HTTP reçue de la page (chargement, `/data`, `/history`, action) réarme le compteur |
| Seuil température actif | `temp_stop_enabled` | 1 (activé) | 0 pour désactiver |
| Seuil température intérieure (°C) | `temp_stop_c` | 20,0 °C | 5–40 °C ; arrêt si une mesure intérieure valide (non périmée) est strictement supérieure au seuil |

Le déclenchement est enregistré immédiatement dans `/config.json` (mode
`stop`) et le motif est exposé dans `/data` (`safety_status`) ainsi que dans
les messages de statut. Les réglages se font avec le formulaire
`/security?...` (réponse JSON `{"ok":true|false}` en AJAX) et sont exposés dans
`/data` (`web_watchdog_enabled`, `web_watchdog_hours`, `temp_stop_enabled`,
`temp_stop_c`, `security_msg`, `safety_status`). Le délai de veille est
compté depuis le démarrage si aucune requête web n'a encore été reçue.

### Mode Jour/Nuit

Paramètres persistés dans `/config.json` et modifiables via `/day_night` ou
`/config` :

| Paramètre | Défaut | Bornes / rôle |
|---|---:|---|
| `dn_day_setpoint` | 20,0 °C | 5–30 °C : consigne de jour |
| `dn_night_setpoint` | 17,0 °C | 5–30 °C : consigne de nuit |
| `dn_day_start` | `07:00` | Passage nuit → jour, format `HH:MM` **UTC** |
| `dn_night_start` | `22:00` | Passage jour → nuit, format `HH:MM` **UTC** |
| `dn_transition_h` | 3,0 h | 0,5–12 h : durée de la rampe de montée nuit → jour |
| `dn_steps` | 4 | 1–24 : nombre de paliers dans la rampe de montée |

Seule la **montée nuit → jour** (consigne basse vers consigne haute) s'effectue
en rampe de durée `D` centrée sur l'heure de passage : elle commence à
`heure - D/2` et se termine à `heure + D/2`, avec `dn_steps` paliers égaux de
durée `D / dn_steps` et une consigne évoluant par pas égaux à pente constante
entre la consigne nuit et la consigne jour. Le **passage jour → nuit**
(consigne haute vers consigne basse) est **direct, sans rampe** : à l'heure
`dn_night_start`, la consigne passe immédiatement à la consigne nuit ; le
chauffage est alors coupé et l'inertie thermique du logement impose la
descente progressive de la température. La rampe de montée ne doit pas
déborder sur le passage jour → nuit : sa demi-durée `D/2` doit rester
inférieure ou égale à l'écart minimal entre les deux heures de passage (dans
la limite globale de 12 h ; une configuration invalide est refusée avec un
message d'erreur ; une configuration persistée invalide retombe sur les
défauts). Les heures étant en UTC, tenir compte du décalage saisonnier pour
l'heure locale. Le mode Jour/Nuit utilise le même MPC, la même commande
maximale, le même mode de commande ERS, le même cyclage du circulateur et le
même failsafe que le mode Régulation, avec la consigne courante calculée à
chaque cycle.

## Régulation automatique (MPC)

La consigne automatique est une **température intérieure demandée (°C)**
(paramétrable sur la page, bornes 5–30 °C). Toutes les 10 minutes, le MPC
calcule une commande en % bornée entre `0` et la **commande maximale** (`max_cmd`)
et l'envoie dans le **mode de commande automatique** choisi : ECO (0, défaut),
CONFORT (3) ou HORS GEL (4). Chaque mode de commande dispose de ses propres
paramètres thermiques `tau_heating_h`, `gain_heating` (`K_h`) et `gain_outdoor`
(`K_o`) ; les autres réglages MPC sont communs. Commande logique = 2 groupes
ERS espacés de 30 s, chaque groupe = 3 trames ERS espacées de 250 ms. Seule
cette commande logique est comptée comme une décision ; l'auto-répétition
manuelle suit la même période de 10 min. En cas de perte de `Tint`, la sécurité
force HORS GEL (4) à 0 % quel que soit le mode automatique sélectionné.

Le modèle embarqué reprend celui de `control_simulation/` :

```text
dx_h/dt = (T_eau - x_h) / tau_chauffage       (2 h par défaut)
dx_o/dt = (Text  - x_o) / tau_extérieur       (18 h par défaut)
Tint    = K_h * x_h + K_o * x_o               (0,35 / 0,65 par défaut)
T_eau   = (u + 41) / 1,9 si u > 0, avec plancher T_eau >= Tint
T_eau   = Tint             si u = 0 (chauffage coupé, sans état supplémentaire)
```

Les mesures `Tint`/`Text` sont quantifiées à 0,1 °C. Sur l'horizon de
prédiction, l'évolution de `Text` est extrapolée linéairement à partir de la
pente estimée par régression sur les mesures passées de l'historique, sur une
fenêtre configurable `text_trend_window_h` (2 h par défaut, bornes 0,5–6 h) ;
la valeur prédite est bornée à [-40, 80] °C. Si l'historique est insuffisant,
la pente est nulle (`Text` maintenue constante). L'optimisation minimise les
poids normalisés de prédiction (`pred_weight_base`, `pred_weight_gain`), de
commande (`cmd_weight_base`, `cmd_weight_gain`) et de niveau (`level_weight`),
avec `N_p`, `N_u`, retard `d = delay_samples` et contrainte `1 <= N_u <= N_p`.

### Cyclage du circulateur (hystérésis)

En mode automatique, la stratégie de cyclage du circulateur est activée par
défaut (`hyst_enabled = 1`) :

- état **ON** : le MPC vise la consigne modifiée `consigne + ΔT` ; la commande
  positive est portée au minimum à `hyst_min_cmd_pct` ;
- passage **ON → OFF** lorsque `Tint >= consigne + ΔT` (et durée minimale de
  marche respectée) ; la commande est alors forcée à `0 %` ;
- état **OFF** : commande `0 %` ; passage **OFF → ON** lorsque
  `Tint <= consigne - ΔT` (et durée minimale d'arrêt respectée), avec
  réinitialisation de l'observateur MPC.

L'état du circulateur (`circulator_on`) et les paramètres sont exposés dans
`/data` et configurables dans `/config` :

| Paramètre | Défaut | Bornes | Rôle |
|---|---:|---|---|
| `hyst_enabled` | 1 | 0–1 | Active/désactive le cyclage |
| `hyst_delta_c` | 0,2 | 0,1–2,0 | Demi-bande ΔT (°C), bande totale 2ΔT |
| `hyst_min_on_min` | 10 | 0–120 (pas 10) | Durée minimale de marche (min) |
| `hyst_min_off_min` | 10 | 0–120 (pas 10) | Durée minimale d'arrêt (min) |
| `hyst_min_cmd_pct` | 10 | 0–50 | Commande minimale active (%) ; 0 désactive le seuil |

Recommandations : ΔT entre 0,2 et 0,5 °C (le pas de quantification de Tint est
0,1 °C), durées minimales de 10 à 30 min pour éviter le court-cyclage, commande
minimale active de 10 à 15 %.

### Estimation indicative des paramètres (information)

La page affiche une estimation des paramètres thermiques à titre purement
informatif ; **ces valeurs ne sont jamais utilisées par la régulation**. Les
statistiques sont accumulées toutes les 5 min par moindres carrés (modèle ARX
du premier ordre) puis sauvegardées périodiquement dans `/estim.json`.

- **Chauffage** : seuls les échantillons où la commande appliquée est `> 10 %`
  sont utilisés. Estimation de `tau_chauffage` et `K_h` à partir de
  `Tint[k+1] = a·Tint[k] + b·T_eau[k] + c·Text[k] + d`, avec
  `tau = -dt/ln(a)` et `K_h = b/(1-a)`.
- **Extérieur** : seuls les échantillons avec variation significative de
  `Text` (`|ΔText|/Δt >= 0,5 °C/h`) sont utilisés. Estimation de
  `tau_extérieur` et `K_o` avec le même type de régression.
- **Incertitude** : `±1 écart-type` calculé depuis la matrice de covariance des
  moindres carrés et propagé sur `tau` et sur le gain. Un minimum de
  12 échantillons est requis par estimation ; les compteurs sont affichés.

### Pertes de capteurs

- **Perte `Text`** (aucune mesure extérieure valide depuis `OUTDOOR_STALE_MS`
  = 5 min) : le MPC bascule en modèle réduit utilisant uniquement `Tint`
  (`x_h` observé par le modèle chauffage, perturbation `d = Tint - K_h*x_h`
  maintenue sur l'horizon). Aucune valeur `Text` n'est utilisée.
- **Perte `Tint`** (aucune mesure intérieure valide depuis `INDOOR_STALE_MS`
  = 3 min ; grâce de 3 min au démarrage) : arrêt du MPC et envoi immédiat puis
  périodique (toutes les 10 min) de **HORS GEL (4), consigne 0 %**.
  Au retour de `Tint`, le MPC reprend immédiatement.

### Débrayage manuel, Arrêt et redémarrage

- Le formulaire manuel (`/cmd` ou `/manual`) envoie le mode choisi (`0` ECO,
  `3` CONFORT, `4` HORS GEL) et la consigne 0–100 %, désactive le MPC et
  active l'auto-répétition de cette commande toutes les 10 min.
- Les formulaires `/auto` (Régulation) et `/day_night` (Jour/Nuit) réactivent
  explicitement la régulation MPC après un passage manuel ou un Arrêt.
- La commande Arrêt (`/stop`) annule toute commande en attente et émet une
  commande logique HORS GEL (4) à 0 % (deux groupes), puis le firmware
  n'émet plus rien tant que le mode Arrêt reste actif.
- La configuration est persistée dans `/config.json` (mode, consignes,
  paramètres Jour/Nuit, paramètres MPC). Au redémarrage : en mode Régulation ou
  Jour/Nuit la régulation reprend dès que `Tint` est disponible (ou HORS GEL
  0 % si le capteur reste absent) ; en mode manuel la dernière commande
  manuelle est réémise puis répétée toutes les 10 min ; en mode Arrêt une
  unique commande HORS GEL 0 % est émise puis plus aucune commande.

## Paramètres MPC réglables

Modifiables depuis la page (`/config`) et persistés dans `/config.json`, avec
bornes de validation :

| Paramètre | Défaut | Bornes |
|---|---:|---|
| `n_pred` (`Np`) | 12 | 1–48 |
| `n_ctrl` (`Nu`) | 6 | 1–24 et `Nu <= Np` |
| `delay_samples` (`d`) | 0 | 0–24 |
| `tau_outdoor_h` | 18,0 | 4–72 |
| `text_trend_window_h` | 2,0 | 0,5–6,0 (pas 0,5) |
| `tau_heating_h_<mode>` | 2,0 | 0,5–12 |
| `gain_heating_<mode>` (`K_h`) | 0,35 | 0,05–0,95 |
| `gain_outdoor_<mode>` (`K_o`) | 0,65 | 0,05–0,95 |
| `pred_weight_base` | 1,35 | 1,0–3,0 |
| `pred_weight_gain` | 75,0 | 1–500 |
| `cmd_weight_base` | 0,80 | 0,3–1,0 |
| `cmd_weight_gain` | 0,075 | 0,001–5 |
| `level_weight` | 0,005 | 0–0,5 |

`<mode>` vaut `eco`, `confort` ou `hors_gel` : les trois paramètres thermiques
`tau_heating_h`, `gain_heating` et `gain_outdoor` sont stockés séparément pour
chaque mode de commande automatique. Les clés sans suffixe restent acceptées
par `/config` pour modifier les trois modes à la fois.

Les constantes matérielles, le protocole ERS, les temporisations de sécurité,
le pas de temps (10 min), la quantification (0,1 °C), la calibration
actionneur et les tailles maximales des buffers (48 pas de prédiction, 24 pas
de commande, 24 pas de retard) sont figés dans le code.

## Démarrages et watchdog

- `machine.reset_cause()` est lu au démarrage avant la connexion WiFi ; la
  cause est enregistrée dans `/boots.json` (8 derniers démarrages : watchdog,
  mise sous tension/brownout, reset matériel/logiciel/panique, soft reset,
  deepsleep ou inconnue).
- L'heure UTC du redémarrage est calculée rétroactivement à partir de
  l'uptime dès que le NTP est synchronisé, puis persistée dans `/boots.json`.
- L'historique est exposé dans `/data` (`boot_log`) et affiché sur la page
  **État** (`/etat`), avec l'état mémoire courant.
- `machine.WDT` (20 s) réarme la boucle principale et redémarre l'ESP32 en cas
  de blocage. Le ping MQTT est envoyé en mode non bloquant pour ne jamais
  geler la boucle même quand le tampon lwIP est saturé par un client web lent
  (smartphone/WAN).
- La mémoire interne de l'ESP32 est très serrée : le tas MicroPython peut
  s'étendre automatiquement en prenant sur le tas IDF utilisé par WiFi/lwIP.
  Pour éviter cette saturation sous charge web, les réponses `/data` et
  `/history` sont générées et envoyées en petits fragments (`Transfer-Encoding:
  chunked`, sans grosse chaîne JSON temporaire), `save_config()` écrit le JSON
  par fragments, les chaînes de message peu fréquentes sont externalisées dans
  `/strings.bin` (via `build_strings.py`), les requêtes web sont entourées de
  `gc.collect()`, et l'émetteur ERS réutilise des entiers de durée en cache
  ainsi qu'une seule liste de pulses à la fois au lieu de précalculer les trois
  trames.

## Page web et API

### Accès et sécurité

La page fonctionne selon deux profils :

- **standard** (sans session) : visualisation uniquement (état, capteurs,
  historique, graphiques et explications) ;
- **admin** (après connexion) : possibilité de modifier les paramètres MPC,
  d'activer la régulation, d'envoyer une commande manuelle et de changer le
  mot de passe.

Le mot de passe initial est `pwd`. En mode admin, un champ sécurisé et son
bouton permettent de le modifier (persisté dans `/config.json`, clé
`web_password`) ; un bouton « Repasser en mode Standard » ferme la session
admin. Les routes
`/auto`, `/day_night`, `/stop`, `/cmd`, `/manual`, `/config` et `/password`
exigent une session administrateur (cookie de session `HttpOnly`, valable
12 h, sessions en RAM perdues au redémarrage). Le mot de passe n'est jamais renvoyé dans `/data`.

Routes d'authentification :
- `POST /login` avec `password=...` : crée une session admin ;
- `POST /logout` : détruit la session et efface le cookie ;
- `POST /password` avec `new_password=...` (admin requis) : change le mot de
  passe et invalide les autres sessions.

L'onglet admin **Wifi** commence par le choix du mode **STA** ou **AP** :

Les champs des deux configurations sont toujours affichés, quel que soit le
mode sélectionné :

- **STA** : réseau (`ssid`, 1–32 octets) et mot de passe (0–64 octets) du
  réseau existant. Au démarrage, le module fait 3 tentatives de connexion
  (5 s max chacune) ; après 3 échecs, il bascule automatiquement en mode AP.
- **AP** : nom du réseau AP (`ap_ssid`, 1–32 octets) et mot de passe AP
  (`ap_password`, vide ou 8–63 octets). En mode AP, le point d'accès est
  démarré directement au boot (adresse par défaut `192.168.4.1`) avec
  chiffrement WPA/WPA2 lorsque le mot de passe est renseigné.

La validation envoie `POST /wifi` (`application/x-www-form-urlencoded`, admin
requis), mémorise tous les paramètres dans `/wifi.json` et redémarre
automatiquement l'ESP32 après 1,5 s. Un mot de passe laissé vide conserve le
mot de passe existant ; les mots de passe ne sont jamais réaffichés. Les
valeurs exposées dans `/data?full=1` (admin uniquement) sont `wifi_mode`,
`wifi_ssid` et `wifi_ap_ssid`. En l'absence de `/wifi.json`, les valeurs par
défaut restent `DOMOTIC` / `Hello!?123` en STA et
`Frisquet-ERS-Control` / `frisquet123` en AP. La carte **Configuration MPC**
n'est affichée qu'en mode administrateur.

- `/` : page `Frisquet-ERS-control` — squelette HTML statique
  `static/index.html` ; bandeau en haut avec mode de fonctionnement en cours,
  température intérieure, consigne courante (°C, `manuel` ou `arrêt`) et
  commande courante (% + Tchauffage), état capteurs/MPC, phase et consigne
  Jour/Nuit, carte « Mode de fonctionnement » avec sélection par boutons
  radios (Arrêt, Manuel, Régulation, Jour/Nuit) n'affichant que le formulaire
  du mode choisi et des boutons d'application alignés avec leur état
  `standby` / `en cours` / `appliqué`, configuration MPC et deux graphiques
  3 h. Les liens en haut de page mènent à `/etat` (état, démarrages et
  mémoire) et `/aide` (explications des modes, paramètres et modèle MPC). Les
  soumissions AJAX des formulaires de mode
  envoient l'en-tête `X-Requested-With: fetch` et reçoivent une réponse JSON
  courte `{"ok":true}` ou `{"ok":false}` (sans redirection ni rechargement de
  page) avec un délai maximal côté navigateur (corps de réponse compris) pour
  ne jamais rester bloqué en `en cours`. Dès que le serveur accepte l'action,
  l'état passe immédiatement à `appliqué` (même si le rafraîchissement `/data`
  qui suit échoue), puis revient à `standby` après 5 s. Les fichiers `app_0.js` … `app_4.js`, `style.css` et `etat.js`, référencés
  avec un numéro de version (`?v=N`), sont servis avec
  `Cache-Control: public, max-age=31536000, immutable` : un rafraîchissement
  du navigateur ne les retélécharge plus. Les pages statiques `/aide` et
  `/etat` sont cachées 1 h (`public, max-age=3600`) ; seules la page racine
  `/` et les réponses dynamiques (`/data`, `/history`, actions) restent en
  `no-store`. Le navigateur charge ainsi immédiatement l'interface
  correspondant au firmware tout en évitant les rafales de requêtes ; la page
  `/` reste un squelette HTML léger et les explications sont sur `/aide`. La
  connexion et la déconnexion admin mettent à jour l'interface sans
  rechargement complet de la page (un seul chargement des assets), et le
  polling standard n'inclut plus `mpc_params` (chargé uniquement en mode admin)
  pour alléger les réponses `/data`.
  Côté ESP32, le serveur HTTP est un **automate non bloquant** à 1 connexion
  cliente maximum (`listen(1)`) et une seule émission de réponse à la fois :
  lecture, écriture non bloquante par fragments (fichiers statiques par blocs
  de 512 octets, JSON en `chunked` par blocs de ~300 octets) et attente du FIN
  client se font par petits pas dans la boucle principale, sans jamais la
  bloquer. Une seule écriture réseau est faite toutes les 10 ms
  (`HTTP_SEND_PACE_MS`) pour éviter de remplir la file TX de lwIP avec des
  pbufs qui affameraient le tas IDF et bloqueraient la pile WiFi. Les délais
  sont bornés (`HTTP_READ_TIMEOUT_MS` 0,8 s,
  `HTTP_RESPONSE_MAX_MS` 10 s, `HTTP_WRITE_STALL_MS` 2 s, `HTTP_LINGER_MS`
  4 s) ; après une réponse `Connection: close`, l'ESP32 attend le FIN du client
  (fermeture passive) pour éviter les `TIME_WAIT` lwIP et laisser un client WAN
  lent terminer sa lecture. Un `gc.collect()` est fait avant et après la
  préparation de chaque requête et `gc.threshold(8000)` déclenche les
  collections avant que le tas MicroPython ne s'étende dans le tas IDF ;
  la boucle principale rend la main 1 ms pendant une requête HTTP (5 ms au
  repos), évite les exceptions `EAGAIN` répétées à chaque tour et interroge
  la socket d'écoute via `select.poll` plutôt qu'un `accept()` en boucle.
  `/data` et `/history` sont construits en flux, sans grosse allocation
  temporaire, et `save_config()` écrit le JSON par fragments pour ne pas
  déclencher d'extension du tas MicroPython vers le tas IDF. Le JavaScript
  sérialise les requêtes `/data` (une seule en cours), ignore les réponses
  périmées lancées avant une commande et n'envoie qu'une requête de
  confirmation après celle-ci. Le rafraîchissement périodique de `/data` est
  à 3 s pour limiter la pression mémoire, tout en conservant la confirmation
  immédiate après une commande. L'émission ERS (~0,8 s) reste synchrone dans
  la boucle principale pour garder la précision des trames RMT ; le polling
  espacé et la sérialisation des requêtes évitent qu'elle ne bloque le
  rafraîchissement.
- `/auto?consigne=18.0&max_cmd=100&mode=0|3|4` : active le mode Régulation
  (MPC consigne unique) et choisit le mode de commande ERS (ECO par défaut) —
  admin requis.
- `/day_night?dn_day_setpoint=20&dn_night_setpoint=17&dn_day_start=07:00&dn_night_start=22:00&dn_transition_h=3&dn_steps=4&max_cmd=100&mode=0|3|4`
  : active le mode Jour/Nuit et enregistre ses paramètres (`max_cmd` et
  `mode` facultatifs) — admin requis. Les paramètres Jour/Nuit sont aussi
  acceptés par `/config`.
- `/stop` : active le mode Arrêt (commande HORS GEL 0 % puis plus aucun
  envoi) — admin requis.
- `/cmd?mode=0|3|4&consigne=0..100` (ou `/manual`) : commande manuelle
  (débraye le MPC) — admin requis.
- `/config?<paramètres MPC>` : met à jour la configuration MPC, y compris les
  paramètres Jour/Nuit (`dn_*`), les paramètres thermiques par mode
  (`tau_heating_h_eco`, etc.) et ceux du cyclage du circulateur
  (`hyst_enabled`, `hyst_delta_c`, etc.) — admin requis.
- `/security?web_watchdog_enabled=1|0&web_watchdog_hours=1..720&temp_stop_enabled=1|0&temp_stop_c=5..40`
  : règle la veille web et le seuil de température intérieure provoquant
  l'arrêt automatique — admin requis.
- `POST /wifi` avec `mode=sta|ap&ssid=...&password=...&ap_ssid=...&ap_password=...`
  : enregistre tous les paramètres WiFi dans `/wifi.json` et redémarre le
  module pour les appliquer — admin requis.
- Les boutons d'application des modes (Régulation, Jour/Nuit, Arrêt, Manuel)
  et « Appliquer la configuration MPC » affichent à leur droite l'état de la
  demande : `standby`, `en cours` ou `appliqué` (retour automatique à
  `standby` après 5 s ; retour à `standby` en cas d'erreur ou de délai
  réseau dépassé). Les réglages de sécurité se trouvent dans l'onglet
  **Sécurité** de la carte des paramètres administrateur.
- `/etat` : page statique dédiée à l'état (`err`, batterie, historique des
  démarrages) et à la mémoire (`gc_free`, `gc_alloc`, `idf_total`, `idf_free`,
  `idf_largest`, `idf_min`), rafraîchie toutes les 3 s via `/data`.
- `/data` : état JSON temps réel (capteurs, `control_mode`, statut MPC,
  commande active, `Tchauffage` estimé et `active_tw_theory` théorique lié à
  la commande en %, indicateur `is_admin`, estimations
  `estim.heat` / `estim.text` avec incertitudes, et pour les nouveaux modes :
  `dn_day_setpoint`, `dn_night_setpoint`, `dn_day_start`, `dn_night_start`,
  `dn_transition_h`, `dn_steps`, `dn_current_setpoint`, `dn_phase`,
  `effective_setpoint` — consigne effectivement appliquée par le MPC, `null`
  en Manuel/Arrêt ; `mem` — état mémoire courant : `gc_free`, `gc_alloc`,
  `idf_total`, `idf_free`, `idf_largest`, `idf_min` ; `wifi_mode`,
  `wifi_ssid`, `wifi_ap_ssid` — configuration WiFi courante, uniquement dans
  `/data?full=1` en mode admin).
- `/history?p=N` : historique 3 h par paquets ; chaque échantillon (30 s,
  ~362 points) contient `[age_s, Tint, Text, commande_%, Tchauffage]`.
  `Tchauffage` est le Tchauffage théorique lié à la commande en % :
  `(u+41)/1,9` sans plancher `Tint`, identique à `active_tw_theory` du
  bandeau, y compris à 0 %.
- `/style.css`, `/app.js`, `/app_0.js` … `/app_4.js`, `/etat.js`, `/aide`,
  `/etat` (et `.gz`) : ressources statiques compressées.

## Flash

```bash
./ESP32_ERS_control/flash_micropython.sh /dev/ttyUSB0
```

Le script efface la flash, flashe MicroPython v1.29.0, génère les assets
statiques et `/strings.bin` (`build_static.py`, `build_strings.py`), compile
`app.py` (préparé par `build_strings.py`), `control.py` et `ers_tx.py` en
`.mpy` avec `mpy-cross` (`-O3 -X no-source-lines`, requis pour la RAM de
l'ESP32), puis copie les `.mpy`, `strings.bin`, `main.py`, `wifi_boot.py`,
`umqtt/` et tous les assets générés dans `static/`. Le fichier `/wifi.json`
n'est pas requis au flash : il est créé par l'onglet Wifi (sinon les
identifiants par défaut sont utilisés).

## Test dans QEMU

L'application MicroPython originale (`app.py`, `main.py`, `control.py`,
`ers_tx.py`, `umqtt/`, `static/`) peut être exécutée dans le fork QEMU
Espressif avec MicroPython v1.29.0 et un broker MQTT Tasmota simulé. Le script
`tools/qemu_test/build_qemu_image.py` :

- télécharge si besoin les sources MicroPython v1.29.0 et construit une
  variante `ESP32_GENERIC` / `QEMU` avec le contrôleur Ethernet émulé
  `open_eth` (`CONFIG_ETH_USE_OPENETH=y`) à la place du WiFi ;
- applique trois adaptations idempotentes au firmware QEMU uniquement :
  `PHY_OPENETH` sans EMAC interne (`network_lan.c`), RMT déclaré indisponible
  (`esp32_rmt.c`, le repli logiciel original de `ers_tx.py` est utilisé) et
  backlog d'écoute lwIP relevé (`modsocket.c`) pour les connexions parallèles
  de Chrome ;
- compile `app.py` via `build_strings.py` + `mpy-cross` (`-O3 -X
  no-source-lines`, comme `flash_micropython.sh`) et crée une partition VFS FAT
  de 2 Mio (secteurs de 4096 octets) contenant les `.mpy`, `strings.bin`,
  `main.py`, `umqtt/` et `static/` ;
- n'ajoute que deux shims isolés dans `tools/qemu_test/overlay/` :
  `wifi_boot.py` (expose l'Ethernet openeth derrière l'API station WiFi et met
  `/strings.bin` en cache RAM pour compenser la lenteur des lectures flash
  émulées) et `ntptime.py` (module standard MicroPython).

Prérequis : QEMU Espressif (`python $IDF_PATH/tools/idf_tools.py install
qemu-xtensa`), ESP-IDF v5.3.x pour compiler MicroPython la première fois (ou
réutiliser `tools/qemu_test/build` déjà construit), `mkfs.fat` et `mcopy`
(`dosfstools`, `mtools`).

```bash
cd ESP32_ERS_control
python tools/qemu_test/build_qemu_image.py
python tools/qemu_test/run_qemu_test.py
```

Le réseau slirp de QEMU utilise `192.168.1.0/24` avec l'hôte virtuel
`192.168.1.7` : l'application continue de se connecter au broker MQTT
original `192.168.1.7:1883` et le port HTTP 80 est redirigé vers
`127.0.0.1:8080`. Le test automatique vérifie : DHCP/Ethernet, NTP, MQTT,
`/data`, login web (`pwd`), `/data?full=1` admin, ressource statique gzip,
`/history`, ERS automatique puis manuel avec les deux groupes de trames en
repli logiciel, et persistance FAT après redémarrage QEMU (mode manuel
3 / 55 % et journal de démarrage).

Pour tester interactivement dans Chrome (sans lancer la suite automatique) :

```bash
python tools/qemu_test/run_qemu_interactive.py
```

Le script construit l'image si nécessaire, démarre le broker simulé et QEMU,
attend que l'application soit prête, puis ouvre Chrome sur
`http://127.0.0.1:8080/` (mot de passe web par défaut : `pwd`). `Ctrl-C`
arrête QEMU et le broker ; `--no-browser` affiche seulement l'URL. Les journaux
sont conservés dans `tools/qemu_test/build/qemu_test/`. Le build accepte
`--micropython-src DIR` (source déjà extraite) et `--force-firmware`.

Limites de l'émulation : QEMU n'émule pas le WiFi (remplacé par openeth ;
`/wifi.json` ignoré, mode station uniquement), ni le périphérique RMT (repli
logiciel GPIO5, aucune validation radio 433 MHz), ni les GPIO physiques ; le
nom mDNS `.local` n'est pas résolu depuis l'hôte (utiliser
`127.0.0.1:8080`) ; les lectures/écritures flash émulées sont lentes. Cette
simulation valide le fonctionnement logiciel mais ne remplace pas une
validation sur ESP32 réel.

## Tests hors matériel

La logique Python peut être testée sur PC avec des modules `machine`,
`network`, `ntptime` et `ers_tx` simulés : calcul MPC (modes complet/réduit,
bornes, retard), construction des JSON/page, persistance `/config.json`,
péremption capteurs, envoi HORS GEL 0 % à la perte de `Tint`, reprise MPC,
periodicité 10 min, auto-répétition manuelle, planning Jour/Nuit (rampe de
montée en paliers, descente directe, bornes de durée), mode Arrêt (exactement
deux groupes HORS GEL 0 % puis silence) et routes admin.
