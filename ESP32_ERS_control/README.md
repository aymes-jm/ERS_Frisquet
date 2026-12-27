# Frisquet-ERS-control — régulation MPC embarquée sur ESP32

Nouveau firmware MicroPython pour ESP32 qui pilote la chaudière Frisquet via
l'émetteur ERS 433 MHz et régule automatiquement la température intérieure avec
une commande prédictive (MPC) embarquée, sans dépendance NumPy/SciPy.

## Fichiers

- `app.py` — orchestrateur : WiFi, MQTT, NTP, mDNS, serveur web, historique
  6 h, régulation automatique et commande manuelle, envoi ERS.
- `control.py` — contrôleur MPC autonome (MicroPython) : modèle thermique,
  optimisation bornée par descente par coordonnées, fenêtre de prédiction
  commandable `t+d … t+d+Np-1`, mode complet et repli sur `Tint` seul.
- `ers_tx.py` — émetteur ERS RMT GPIO5 (16 octets, ID `0x759F`, demi-bit
  825 µs), groupes de 3 trames espacées de 250 ms.
- `umqtt/simple.py`, `umqtt/__init__.py` — client MQTT MicroPython.
- `static/index.html`, `static/style.css`, `static/app.js` (+ `.gz`) — page
  web statique `Frisquet-ERS-control` (remplie via `/data`), graphiques 6 h
  températures et commande/Tchauffage, et section d'explications des paramètres.
- `main.py`, `wifi_boot.py` — initialisation WiFi avant chargement de `app`
  (préserve la mémoire du driver WiFi sur ESP32), puis lancement de `app`.
- `flash_micropython.sh` — flash MicroPython ESP32, compilation `.mpy` de
  `app.py`, `control.py`, `ers_tx.py` et copie des fichiers
  (`config.json` par défaut est créé à l'exécution).

## Matériel et réseau

| Élément | Valeur |
|---|---|
| WiFi station | `DOMOTIC` / `Hello!?123` |
| MQTT | `192.168.1.7:1883` |
| Capteur intérieur `Tint` | `tele/LAMPESALON/SENSOR`, échantillonnage capteur ~30 s |
| Capteur extérieur `Text` | `tele/WIND/SENSOR` |
| LED | GPIO22 active LOW, allumée 200 ms à chaque mesure valide |
| Émetteur ERS | GPIO5 |
| mDNS / page | `http://frisquet-ers-control.local/` — titre `Frisquet-ERS-control` |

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

### Débrayage manuel et redémarrage

- Le formulaire manuel (`/cmd`) envoie le mode choisi (`0` ECO, `3` CONFORT,
  `4` HORS GEL) et la consigne 0–100 %, désactive le MPC et active
  l'auto-répétition de cette commande toutes les 10 min.
- Le formulaire automatique (`/auto`) réactive explicitement la régulation MPC
  après un passage manuel (consigne °C + commande max %).
- La configuration est persistée dans `/config.json` (mode, consignes,
  paramètres MPC). Au redémarrage : en mode automatique la régulation reprend
  dès que `Tint` est disponible (ou HORS GEL 0 % si le capteur reste absent) ;
  en mode manuel la dernière commande manuelle est réémise puis répétée toutes
  les 10 min.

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
`/auto`, `/cmd`, `/manual`, `/config` et `/password` exigent une session
administrateur (cookie de session `HttpOnly`, valable 12 h, sessions en RAM
perdues au redémarrage). Le mot de passe n'est jamais renvoyé dans `/data`.

Routes d'authentification :
- `POST /login` avec `password=...` : crée une session admin ;
- `POST /logout` : détruit la session et efface le cookie ;
- `POST /password` avec `new_password=...` (admin requis) : change le mot de
  passe et invalide les autres sessions.

- `/` : page `Frisquet-ERS-control` — squelette HTML statique
  `static/index.html` ; bandeau en haut avec consigne courante (°C ou
  `manuel`) et commande courante (% + Tchauffage), état capteurs/MPC,
  formulaires auto, manuel et configuration MPC, deux graphiques 6 h et
  description complète des paramètres, du modèle comportemental et de la loi
  de commande MPC.
- `/auto?consigne=18.0&max_cmd=100&mode=0|3|4` : active la régulation
  automatique et choisit le mode de commande (ECO par défaut) — admin requis.
- `/cmd?mode=0|3|4&consigne=0..100` : commande manuelle (débraye le MPC) —
  admin requis.
- `/config?<paramètres MPC>` : met à jour la configuration MPC, y compris les
  paramètres thermiques par mode (`tau_heating_h_eco`, etc.) et ceux du
  cyclage du circulateur (`hyst_enabled`, `hyst_delta_c`, etc.) — admin requis.
- Les boutons « Activer la régulation » et « Appliquer la configuration MPC »
  affichent à leur droite l'état de la demande : `standby`, `en cours` ou
  `appliqué` (retour automatique à `standby` après 5 s).
- `/data` : état JSON temps réel (capteurs, mode, statut MPC, commande active,
  `Tchauffage` estimé, indicateur `is_admin`, estimations `estim.heat` /
  `estim.text` avec incertitudes).
- `/history?p=N` : historique 6 h par paquets ; chaque échantillon (30 s,
  ~722 points) contient `[age_s, Tint, Text, commande_%, Tchauffage]`.
  `Tchauffage` est la conversion `(u+41)/1,9` (plancher `Tint`) et vaut `Tint`
  à 0 %.
- `/style.css`, `/app.js` (et `.gz`) : ressources statiques compressées.

## Flash

```bash
./ESP32_ERS_control/flash_micropython.sh /dev/ttyUSB0
```

Le script efface la flash, flashe MicroPython v1.29.0, compile `app.py`,
`control.py` et `ers_tx.py` en `.mpy` avec `mpy-cross` (`-O3
-X no-source-lines`, requis pour la RAM de l'ESP32), puis copie les `.mpy`,
`main.py`, `wifi_boot.py`, `umqtt/` et `static/`.

## Tests hors matériel

La logique Python peut être testée sur PC avec des modules `machine`,
`network`, `ntptime` et `ers_tx` simulés : calcul MPC (modes complet/réduit,
bornes, retard), construction des JSON/page, persistance `/config.json`,
péremption capteurs, envoi HORS GEL 0 % à la perte de `Tint`, reprise MPC,
periodicité 10 min et auto-répétition manuelle.
