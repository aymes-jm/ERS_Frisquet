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
`T_s = 10 min` (entrées maintenues sur chaque pas).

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

À chaque pas de 10 min, le contrôleur résout un problème d'optimisation
quadratique sur les `N_u = 6` prochaines commandes (horizon de commande 1 h),
avec une prédiction sur `N_p = 12` pas (horizon de prédiction 2 h). La dernière
commande de l'horizon de commande est maintenue jusqu'à la fin de l'horizon de
prédiction. Seule la première commande optimisée est appliquée (stratégie à
horizon glissant).

Le critère minimisé est :

```text
J = Σ_{i=1..N_p} w_i (T_int_pred(i) - T_int_ref)²
    + Σ_{j=1..N_u} λ_j [ R_m (Δu_j)² + R_u (u_j)² ]
```

- **Pondération de la prédiction** : nulle au premier pas (`t+1`, pour tenir
  compte du délai d'application), puis croissance exponentielle :
  `w_1 = 0`, `w_i = β_p^(i-2)` pour `i ≥ 2`, avec `β_p = 1,35`.
- **Pondération de la commande** : décroissance exponentielle sur l'horizon de
  commande : `λ_j = β_c^(j-1)` avec `β_c = 0,80`.
- **Lissage / énergie** : `R_m = 0,02` pénalise les variations `Δu_j` (avec
  `u_0 - u_{-1}` où `u_{-1}` est la commande précédemment appliquée), et
  `R_u = 0,0001` pénalise le niveau de commande. Le tout avec les poids
  décroissants `λ_j`.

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
- Commande maximale **20,8 %** (eau ≈ 32,5 °C), commande moyenne **14,9 %**.
- La commande monte progressivement, redescend après l'atteinte de la
  consigne, puis remonte lentement : l'ambiance extérieure filtrée (`τ = 18 h`)
  continue de se refroidir et il faut davantage d'eau pour maintenir 18 °C.
- Aucune saturation des bornes 0/100 %.

### Simulation 2 — chute de l'extérieur de 2 °C/h

État initial : `T_int = 18 °C`, `T_ext = 10 °C`, `T_chauffage = 18 °C`.
Consigne : maintien à `T_int = 18 °C`, avec `T_ext(t) = 10 − 2 t` (t en
heures), durée 12 h (l'extérieur atteint −14 °C).

- `T_int` reste entre **17,85 et 18,00 °C**, sans dépassement, avec une erreur
  finale de **−0,07 °C**. La quantification à 0,1 °C et le tout-ou-rien à
  0 % (l'eau reste à `T_int`) conduisent à de brèves impulsions de commande
  de faible amplitude (~0,1–0,5 %) autour de 0,5–1,2 h, visibles comme un
  petit créneau de `Tchauffage` dans le graphe.
- Commande maximale **37,2 %** (eau ≈ 41,1 °C), moyenne **14,8 %**.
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
- échantillonnage et horizons (`dt_s`, `n_pred`, `n_ctrl`) ;
- actionneur et bornes (`water_offset_c`, `water_gain`, `u_min`, `u_max`) ;
- pondérations MPC (`pred_weight_base`, `cmd_weight_base`, `move_weight`,
  `level_weight`) ;
- paramètres initiaux, pentes extérieures, consignes et durées des deux
  simulations.

Les champs ne déclenchent aucun recalcul automatique : les courbes sont
mises à jour uniquement à l'appui du bouton **« Recalculer les réponses »**.
Les erreurs de saisie sont signalées dans la zone de statut sous le bouton
sans écraser les courbes précédentes.

```bash
.venv/bin/python control_simulation/gui.py
```
