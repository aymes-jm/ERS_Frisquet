# pc_monitor — collecte et identification des constantes de temps

Deux scripts PC Python :

- **`monitor.py`** — écoute en continu :
  - les commandes radio ERS de la chaudière sur **433,42 MHz** avec le HackRF
    (réutilise le décodeur et l'AGC de `../ers_monitor.py`) : mode, consigne,
    batterie, ID chaudière, horodatage ;
  - les capteurs d'environnement sur le broker MQTT `192.168.1.7:1883` :
    - `tele/LAMPESALON/SENSOR` : température/humidité/pression intérieure ;
    - `tele/WIND/SENSOR` : température/humidité extérieure et vent.
  Les données sont écrites dans une base **SQLite**.
- **`analyze.py`** — identifie les constantes de temps des fonctions de
  transfert à partir de la base collectée.

## Prérequis

- HackRF One + SoapySDR (voir `requirements.txt` à la racine) ;
- `mosquitto_sub` dans le `PATH` (paquet `mosquitto-clients`) ;
- Python avec `numpy` et `scipy` (utiliser le `.venv` du dépôt) ;
- `matplotlib` uniquement si l'option `--plot` est utilisée.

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
  outdoor_dew, wind_act, wind_avg, wind_max, wind_dir, wind_dir_deg)`
- `ers_frames(id, ts, boiler_id, frame_num, mode_raw, mode_name, setpoint,
  battery, checksum_ok, raw)` — chaque trame ERS valide décodée par le SDR.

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
- gains, offset, coefficient de détermination `R²`, `RMSE`, conditionnement et
  avertissements éventuels (manque de variation de consigne, borne atteinte…).

Options utiles :

```bash
.venv/bin/python pc_monitor/analyze.py --hours 12 --plot pc_monitor/data/analyse.png
.venv/bin/python pc_monitor/analyze.py --boiler-id all --resample 60 --max-gap 600
```

Remarques :

- l'entrée de chauffage utilisée pour l'identification est la **consigne en %
  (0–100)** ; le mode (`ECO`, `CONFORT`, `HORS GEL`) est conservé dans la base
  pour des analyses ultérieures ;
- l'historique commence à la première commande ERS décodée (la consigne
  précédant la collecte est inconnue) ;
- un `R²` faible ou une constante proche d'une borne indique qu'il faut
  allonger la collecte ou provoquer davantage de paliers de consigne.
