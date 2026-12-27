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
de consigne à environ **21,6 – 74,2 °C**. Ce sont ces bornes qui sont imposées
au contrôleur prédictif.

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

L'optimisation sous contraintes `0 ≤ u_j ≤ 100` est résolue à chaque pas par
`scipy.optimize.lsq_linear` (problème des moindres carrés linéaire borné). En
simulation, la prévision de température extérieure est supposée parfaite.

## Scénarios et résultats

### Simulation 1 — montée de 16 à 18 °C

État initial : `T_int = 16 °C`, `T_ext = 5 °C`, `T_chauffage = 16 °C`.
Consigne : `T_int = 18 °C`, extérieur constant à 5 °C, durée 12 h.

- `T_int` atteint 18 °C en environ 1,5 h (17,9 °C dès 1,3 h), avec un dépassement maximal de
  **0,07 °C** et une erreur finale de **−0,03 °C**.
- Commande maximale **21,1 %** (eau ≈ 32,7 °C), commande moyenne **15,0 %**.
- La commande monte progressivement, redescend après l'atteinte de la
  consigne, puis remonte lentement : l'ambiance extérieure filtrée (`τ = 18 h`)
  continue de se refroidir et il faut davantage d'eau pour maintenir 18 °C.
- Aucune saturation des bornes 0/100 %.

### Simulation 2 — chute de l'extérieur de 2 °C/h

État initial : `T_int = 18 °C`, `T_ext = 10 °C`, `T_chauffage = 18 °C`.
Consigne : maintien à `T_int = 18 °C`, avec `T_ext(t) = 10 − 2 t` (t en
heures), durée 12 h (l'extérieur atteint −14 °C).

- `T_int` reste entre **17,91 et 18,19 °C** (dépassement initial de 0,19 °C dû
  à la commande minimale 0 % qui correspond à 21,6 °C d'eau), erreur finale
  **−0,09 °C**.
- Commande maximale **37,0 %** (eau ≈ 41,1 °C), moyenne **14,5 %**.
- La commande reste d'abord à 0 % pendant environ 2 h (l'inertie de 18 h
  retarde l'effet de la chute extérieure), puis augmente régulièrement et
  sans à-coup (moins de 1 % par pas de 10 min) pour suivre la demande.
- La borne basse 0 % est atteinte en début de simulation ; la borne haute
  100 % n'est pas atteinte sur ces 12 h.

Les graphiques correspondants (`results/simulation1.png` et
`results/simulation2.png`) tracent `Tint`, `Text`, `Tchauffage` (température
d'eau commandée, axe gauche en °C) et la commande en % (axe droit), avec la
consigne `Tint = 18 °C`.

## Exécution

```bash
python3 control_simulation/mpc_simulation.py
# ou pour afficher les fenêtres matplotlib :
python3 control_simulation/mpc_simulation.py --show
```

Le script nécessite `numpy`, `scipy` et `matplotlib` (disponibles dans
l'environnement Python système). Il écrit les CSV et PNG dans
`control_simulation/results/`. Options utiles :

```bash
python3 control_simulation/mpc_simulation.py --duration1 12 --duration2 12
python3 control_simulation/mpc_simulation.py --outdir /tmp/mpc_results
```

Les paramètres du modèle et de la commande (constantes de temps, gains,
horizons, poids) sont regroupés dans la dataclass `Params` en tête de
`mpc_simulation.py`.
