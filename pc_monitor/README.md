# pc_monitor — collecte et identification des constantes de temps

Trois scripts PC Python :

- **`monitor.py`** — écoute en continu :
  - les commandes radio ERS de la chaudière sur **433,42 MHz** avec le HackRF
    (réutilise le décodeur et l'AGC de `../ers_monitor.py`) : mode, consigne,
    batterie, ID chaudière, horodatage ;
  - les capteurs d'environnement sur le broker MQTT `192.168.1.7:1883` :
    - `tele/LAMPESALON/SENSOR` : température/humidité/pression intérieure ;
    - `tele/WIND/SENSOR` : température/humidité extérieure et vent.
  Les données sont écrites dans une base **SQLite**.
- **`analyze.py`** — identifie les constantes de temps des fonctions de
  transfert à partir de la base collectée, avec marges d'erreur.
- **`gui.py`** — interface graphique Tkinter : démarre/arrête la collecte,
  trace en temps réel l'évolution des trois paramètres (température intérieure,
  température extérieure, consigne 0–100 % colorée selon le mode) et affiche
  l'estimation courante des constantes de temps avec leur marge d'erreur.

## Interface graphique

```bash
.venv/bin/python pc_monitor/gui.py
```

La fenêtre permet de :

- **démarrer / arrêter la collecte** (`monitor.py` lancé en sous-processus ;
  case `HackRF (SDR)` décochable pour une collecte MQTT seule) ;
- choisir la base SQLite, l'ID chaudière, la période d'échantillonnage et la
  fenêtre temporelle du graphique (3 h, 6 h, 12 h, 24 h, 48 h, tout) ;
- visualiser les **3 paramètres** : températures intérieure et extérieure sur
  l'axe gauche (°C), consigne sur l'axe droit (0–100 %) avec **couleur selon
  le mode** : orange = ECO/réduit, rouge = CONFORT, bleu = HORS GEL ;
- afficher l'estimation courante `τ_chauffage ± marge` et/ou
  `τ_extérieur ± marge` (IC 95 %, bootstrap par blocs), les gains, `R²`,
  `RMSE` et la méthode d'estimation.

L'estimation est relancée automatiquement toutes les 30 s (ou via le bouton
« Réestimer maintenant »). Elle est évaluée **paramètre par paramètre** dès
que les conditions sont réunies pour l'un et/ou l'autre :

- conditions communes : au moins **120 points valides** et **6 h** de données
  exploitables après la première commande ;
- pour `τ_chauffage` : au moins **2 changements de consigne** avec une plage
  ≥ **10 %** (et au moins une commande ERS décodée) ;
- pour `τ_extérieur` : une variation de température extérieure ≥ **1,0 °C**.

La GUI peut donc afficher une estimation sur un seul paramètre (l'autre
indique les critères manquants, par ex. « variation de consigne
insuffisante ») ou sur les deux. Ces seuils sont configurables dans
`analyze.py` (`--min-points`, `--min-hours`, `--min-setpoint-changes`,
`--min-setpoint-range`, `--min-outdoor-range`).

## Prérequis

- HackRF One + SoapySDR (voir `requirements.txt` à la racine) ;
- `mosquitto_sub` dans le `PATH` (paquet `mosquitto-clients`) ;
- Python avec `numpy`, `scipy` et `tkinter` (utiliser le `.venv` du dépôt) ;
- `matplotlib` uniquement si l'option `--plot` d'`analyze.py` est utilisée (pas nécessaire pour la GUI).

## Collecte

Lancer depuis la racine du dépôt :

```bash
.venv/bin/python pc_monitor/monitor.py
```

Par défaut :

- base : `pc_monitor/data/ers_monitor.sqlite` ;
- échantillonnage MQTT : toutes les **30 s** ;
- écoute SDR : 433,42 MHz, LO décalé de +200 kHz, gains AGC automatiques ;
- filtre ID chaudière **`759F`** par défaut (`--boiler-id all` pour tout journaliser) ;
- arrêt propre par **Ctrl+C** (ou `--duration` en secondes pour un test).

Options utiles :

```bash
.venv/bin/python pc_monitor/monitor.py \
  --db pc_monitor/data/ers_monitor.sqlite \
  --sample-interval 30 \
  --mqtt-host 192.168.1.7 \
  --boiler-id 759F \
  --lna 32 --vga 40 --amp 0
```

Test rapide sans SDR (MQTT uniquement) :

```bash
.venv/bin/python pc_monitor/monitor.py --no-sdr --duration 35 --sample-interval 5
```

Pour une identification correcte, laisser tourner **plusieurs heures** (idéalement
au moins 12–24 h) avec :

- plusieurs changements de consigne (paliers de chauffage) pour exciter la
  dynamique rapide (chauffage → intérieur) ;
- une variation naturelle de la température extérieure pour exciter la
  dynamique lente (extérieur → intérieur).

Les renvois automatiques de la même consigne toutes les 10 min sont
journalisés mais ne créent pas de changement d'échelon supplémentaire lors de
l'analyse.

### Tables SQLite

- `samples(ts, indoor_temp, indoor_hum, indoor_press, outdoor_temp, outdoor_hum,
  outdoor_dew, wind_act, wind_avg, wind_max, wind_dir, wind_dir_deg,
  mode_raw, mode_name)` — le mode actif de la dernière consigne ERS est
  également stocké à chaque échantillon ;
- `ers_frames(id, ts, boiler_id, frame_num, mode_raw, mode_name, setpoint,
  battery, checksum_ok, raw)` — chaque trame ERS valide décodée par le SDR
  (mode et consigne inclus).

## Analyse des constantes de temps

```bash
.venv/bin/python pc_monitor/analyze.py \
  --db pc_monitor/data/ers_monitor.sqlite \
  --json pc_monitor/data/analyse.json \
  --csv pc_monitor/data/serie_reechantillonnee.csv
```

Le modèle identifié est la superposition de deux fonctions du premier ordre :

```text
Tin(t) = c + Kh * F(consigne(t), tau_chauffage)
           + Ko * F(Text(t),    tau_extérieur)
```

où `F(u, tau)` est un filtre passe-bas du premier ordre de gain continu unitaire
et de constante de temps `tau`. `analyze.py` estime simultanément
`tau_chauffage` et `tau_extérieur` par moindres carrés (variable projection :
pour chaque couple de constantes de temps, les gains `Kh`, `Ko` et l'offset `c`
sont résolus linéairement). Il affiche :

- `tau_chauffage` attendu de l'ordre de **1 h voire moins** ;
- `tau_extérieur` attendu de l'ordre de **5 à 6 h** ;
- **marge d'erreur et IC 95 %** de chaque constante de temps, estimées par
  bootstrap par blocs des résidus (`--bootstrap 30`, blocs de 30 min par
  défaut ; repli sur une approximation locale par jacobien en cas d'échec) ;
- gains, offset, coefficient de détermination `R²`, `RMSE`, conditionnement et
  avertissements éventuels (borne atteinte…).

L'analyse évalue automatiquement chaque paramètre séparément : si les
variations de consigne manquent mais que la température extérieure varie
suffisamment, seul `τ_extérieur` est estimé (et inversement). Si aucun des
deux n'est estimable, le script liste les conditions manquantes. L'option
`--force` permet de passer outre pour une analyse exploratoire.

Options utiles :

```bash
.venv/bin/python pc_monitor/analyze.py --hours 12 --plot pc_monitor/data/analyse.png
.venv/bin/python pc_monitor/analyze.py --boiler-id all --resample 60 --max-gap 600
.venv/bin/python pc_monitor/analyze.py --bootstrap 50 --force
```

Remarques :

- l'entrée de chauffage utilisée pour l'identification est la **consigne en %
  (0–100)** ; le mode (`ECO`, `CONFORT`, `HORS GEL`) est conservé dans la base
  pour des analyses ultérieures ;
- l'historique commence à la première commande ERS décodée (la consigne
  précédant la collecte est inconnue) ;
- un `R²` faible ou une constante proche d'une borne indique qu'il faut
  allonger la collecte ou provoquer davantage de paliers de consigne.
