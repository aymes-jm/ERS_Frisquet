# Simulation de la commande prédictive du chauffage

Ce répertoire contient une simulation Python de la régulation prédictive (MPC)
d'un chauffage Frisquet Hydromotrix. Le script `mpc_simulation.py` implémente
le modèle thermique, la loi de commande prédictive avec contraintes 0–100 %,
et génère les graphiques des deux scénarios demandés.

## Modèle simulé

Le local est représenté par deux réponses du premier ordre :

```text
dx_h/dt = (T_eau - x_h) / 2 h
dx_o/dt = (T_ext - x_o) / 18 h
T_int   = K_h * x_h + K_o * x_o
```

avec `K_h = 0,35` et `K_o = 0,65` (`K_h + K_o = 1`). Les deux voies
représentent la contribution du circuit d'eau de chauffage (constante de temps
**2 h**) et de l'ambiance extérieure (constante de temps **18 h**). Les gains
sont réglables dans `Params` ; le couple 0,35/0,65 donne des températures d'eau
réalistes pour une Hydromotrix (environ 42 °C à 39 % pour maintenir 18 °C avec
5 °C extérieurs). Les états internes sont initialisés à `x_h(0) = x_o(0) =
T_int(0)` afin de respecter exactement la température intérieure initiale.

Le modèle est discrétisé exactement à la période d'échantillonnage
`T_s = 10 min` (entrées maintenues sur chaque pas). Un **retard de réponse du
système** `d = delay_samples` (en nombre d'échantillons) est appliqué à l'entrée
chauffage : la température d'eau effective issue de la commande au pas `k`
n'agit sur `x_h` qu'au pas `k + d` (la ligne de retard est initialisée à
`T_chauffage(0)`).

### Commande en pourcentage et température d'eau

La relation entre la commande chauffage `u` (%) et la température d'eau de
consigne est celle documentée dans `docs/analyse-protocole-ers.md` :

```text
T_eau (°C) = (u + 41) / 1,9
u (%)     = T_eau * 1,9 - 41
```

La commande est bornée à `0 ≤ u ≤ 100 %`, ce qui limite la température d'eau
de consigne à environ **21,6 – 74,2 °C** pour une commande active. Deux
précisions physiques sont prises en compte :

- **plancher thermique** : la température d'eau ne descend jamais en dessous
  de `T_int` (l'eau est réchauffée par l'air intérieur) ;
- **arrêt à 0 %** : la chaudière est arrêtée et l'eau se met à la température
  intérieure (`T_eau = T_int`), sans descendre plus bas ; pour `u > 0 %`,
  `T_eau = max((u + 41)/1,9, T_int)`.

Les bornes 0–100 % sont imposées au contrôleur prédictif, qui tient compte de
cette non-linéarité dans sa prédiction.

### Quantification des mesures

Les capteurs de température intérieure `Tint` et extérieure `Text` sont
quantifiés à **0,1 °C** : la mesure est arrondie au dixième de degré. Le
contrôleur utilise ces mesures quantifiées (et une prévision `Text` quantifiée
à 0,1 °C) et estime ses états à partir de ces seules mesures : l'état
extérieur filtré est suivi avec `Text` mesuré, puis l'état chauffage est
déduit de `Tint` mesuré via `Tint = K_h x_h + K_o x_o`.

## Commande prédictive

À chaque pas de 10 min, le contrôleur résout un problème d'optimisation sur
`N_u = n_ctrl = 6` commandes libres (horizon de commande 1 h). La dernière
commande de l'horizon de commande est maintenue jusqu'à la fin de l'horizon de
prédiction. Seule la première commande optimisée est appliquée (stratégie à
horizon glissant).

### Paramétrage proposé des horizons

- **Retard système** : `d = delay_samples` (nombre de pas d'échantillonnage,
  par défaut 0). La commande `u_k` n'agit sur `x_h` qu'au pas `k + d`.
- **Horizon de prédiction** : `N_p = n_pred = 12`, soit **2 h de sorties
  réellement commandables**. Les prédictions couvrent la fenêtre totale de
  `d + N_p` pas, mais seules les `N_p` sorties allant de `t+d` à
  `t+d+N_p-1` (où `t` est le premier instant prédit) sont prises en compte et
  pondérées. Les `d` premières sorties, déjà fixées par les commandes passées,
  sont ignorées dans le critère.
- **Horizon de commande** : `N_u = n_ctrl = 6`, soit **1 h de commandes
  libres**, avec la contrainte `1 ≤ N_u ≤ N_p`. Au-delà, la dernière commande
  est maintenue.
- **Fenêtre totale simulée** : `d + N_p` pas. Garder `N_p = 12` conserve donc
  2 h de prédiction utile même si le retard augmente ; la fenêtre totale
  s'allonge simplement de `d` pas.

Des valeurs usuelles sont donc `N_p = 12`, `N_u = 6`, `d = 0` (ou `d`
identifié sur la réponse réelle). Un horizon de commande plus court que
l'horizon de prédiction laisse le contrôleur anticiper au-delà des dernières
actions libres tout en limitant le nombre de variables d'optimisation.

Le critère minimisé est :

```text
J = Σ_{i=0..N_p-1} w_i (T_int_pred(t+d+i) - T_int_ref)²
    + Σ_{j=0..N_u-1} λ_j [ (Δu_j)² + R_u (u_j)² ]
```

Les deux profils exponentiels sont **normalisés (somme = 1)** et multipliés
par des gains globaux qui règlent leur poids respectif :

- **Sorties prédites commandables** : profil croissant
  `p_i = β_p^i` pour `i = 0..N_p-1` (donc de `t+d` à `t+d+N_p-1`), normalisé
  par `Σ p_i`, et gain `w_i = K_p · p_i / Σ p_i` avec `β_p = 1,35` et
  `K_p = 75,0` (`pred_weight_gain`). Aucune pondération nulle artificielle :
  les `d` sorties non commandables sont hors critère.
- **Commande** : profil décroissant `q_j = β_c^j` pour `j = 0..N_u-1`,
  normalisé par `Σ q_j`, et gain `λ_j = K_u · q_j / Σ q_j` avec
  `β_c = 0,80` et `K_u = 0,075` (`cmd_weight_gain`).
- **Lissage / énergie** : `R_u = level_weight = 0,005` est le poids relatif du
  niveau de commande `u_j²` par rapport aux variations `Δu_j²` (avec
  `Δu_0 = u_0 - u_{-1}`, `u_{-1}` étant la commande précédemment appliquée).

Ainsi, modifier `pred_weight_base` ou `cmd_weight_base` ne change que la forme
de la pondération à somme constante ; les gains `K_p` et `K_u` règlent
séparément l'importance relative de la poursuite et de la commande.

L'optimisation sous contraintes `0 ≤ u_j ≤ 100` est initialisée par le
problème linéaire borné (`scipy.optimize.lsq_linear`) puis raffinée par
`scipy.optimize.minimize` (SLSQP) avec le modèle réel de l'actionneur
(arrêt/plancher thermique). En simulation, la prévision de température
extérieure est supposée parfaite, puis quantifiée à 0,1 °C comme une mesure.

## Scénarios et résultats

### Simulation 1 — montée de 16 à 18 °C

État initial : `T_int = 16 °C`, `T_ext = 5 °C`, `T_chauffage = 16 °C`.
Consigne : `T_int = 18 °C`, extérieur constant à 5 °C, durée 12 h.

- `T_int` atteint 18 °C en environ 1,5 h, avec un dépassement maximal de
  **0,07 °C** et une erreur finale de **−0,05 °C**.
- Commande maximale **20,8 %** (eau ≈ 32,5 °C), commande moyenne **15,0 %**.
- La commande monte progressivement, redescend après l'atteinte de la
  consigne, puis remonte lentement : l'ambiance extérieure filtrée (`τ = 18 h`)
  continue de se refroidir et il faut davantage d'eau pour maintenir 18 °C.
- Aucune saturation des bornes 0/100 %.

### Simulation 2 — chute de l'extérieur de 2 °C/h

État initial : `T_int = 18 °C`, `T_ext = 10 °C`, `T_chauffage = 18 °C`.
Consigne : maintien à `T_int = 18 °C`, avec `T_ext(t) = 10 − 2 t` (t en
heures), durée 12 h (l'extérieur atteint −14 °C).

- `T_int` reste entre **17,85 et 18,00 °C**, sans dépassement, avec une
  erreur finale de **−0,05 °C**. La quantification à 0,1 °C et le tout-ou-rien à
  0 % (l'eau reste à `T_int`) conduisent à de brèves impulsions de commande
  de faible amplitude (~0,1–0,5 %) autour de 0,5–1,2 h, visibles comme un
  petit créneau de `Tchauffage` dans le graphe.
- Commande maximale **37,3 %** (eau ≈ 41,2 °C), moyenne **14,8 %**.
- La commande reste globalement à 0 % au début (l'inertie de 18 h retarde
  l'effet de la chute extérieure), puis augmente régulièrement pour suivre la
  demande.
- La borne basse 0 % est atteinte en début de simulation ; la borne haute
  100 % n'est pas atteinte sur ces 12 h.

Les graphiques correspondants (`results/simulation1.png` et
`results/simulation2.png`) tracent `Tint` et `Text` mesurés (escaliers dus à
la quantification 0,1 °C), `Tchauffage` (température d'eau effective, axe
gauche en °C) et la commande en % (axe droit), avec la consigne
`Tint = 18 °C`. Les CSV contiennent aussi les valeurs vraies de `Tint` et
`Text`.

## Exécution

Les dépendances Python sont installées dans l'environnement virtuel `.venv`
du projet (`numpy`, `scipy`, `matplotlib` — voir `requirements.txt`). Pour
recréer l'environnement :

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Puis lancer la simulation :

```bash
.venv/bin/python control_simulation/mpc_simulation.py
# ou pour afficher les fenêtres matplotlib :
.venv/bin/python control_simulation/mpc_simulation.py --show
```

Le script écrit les CSV et PNG dans `control_simulation/results/`. Options
utiles :

```bash
.venv/bin/python control_simulation/mpc_simulation.py --duration1 12 --duration2 12
.venv/bin/python control_simulation/mpc_simulation.py --outdir /tmp/mpc_results
```

Les paramètres du modèle et de la commande (constantes de temps, gains,
horizons, poids) sont regroupés dans la dataclass `Params` en tête de
`mpc_simulation.py`.


## Interface graphique Tkinter

`control_simulation/gui.py` présente les deux simulations **empilées** à
gauche (courbes `Tint`, `Text`, `Tchauffage` et commande en %) et, à droite,
tous les paramètres de simulation modifiables :

- modèle thermique (`tau_heating_h`, `tau_outdoor_h`, gains, quantification) ;
- échantillonnage, horizons et retard (`dt_s`, `n_pred` = horizon de
  prédiction commandable compté à partir de `t+d`, `n_ctrl` = horizon de
  commande, `delay_samples` = retard `d`) ;
- actionneur et bornes (`water_offset_c`, `water_gain`, `u_min`, `u_max`) ;
- pondérations MPC normalisées (`pred_weight_base`, `pred_weight_gain`,
  `cmd_weight_base`, `cmd_weight_gain`, `level_weight`) ;
- paramètres initiaux, pentes extérieures, consignes et durées des deux
  simulations.

Les champs ne déclenchent aucun recalcul automatique : les courbes sont
mises à jour uniquement à l'appui du bouton **« Recalculer les réponses »**.
Les erreurs de saisie sont signalées dans la zone de statut sous le bouton
sans écraser les courbes précédentes.

```bash
.venv/bin/python control_simulation/gui.py
```
