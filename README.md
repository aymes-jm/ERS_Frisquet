# Monitoring Frisquet ERS (HackRF One)

## Contenu

- [`docs/analyse-protocole-ers.md`](docs/analyse-protocole-ers.md) — synthèse technique du protocole Eco Radio System (433,42 MHz).
- [`ers_monitor.py`](ers_monitor.py) — script de monitoring continu avec HackRF One (SoapySDR).

## Structure des émissions radio

- Les trames de commande sont envoyées par **groupes de 3 trames**.
- Dans un groupe, les trames sont séparées d'environ **250 ms**.
- **2 groupes** sont envoyés à **30 s d'intervalle** avec la même consigne.
- Les consignes sont ainsi émises par **2 groupes de 3 trames toutes les 10 minutes**.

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

Si aucune trame n'est reçue, vérifier :
1. que le HackRF est bien détecté (`SoapySDR` / `hackrf_info`) ;
2. que le gain n'est pas trop faible ni en saturation (voir le statut `[status]`) ;
3. que le satellite émet bien (changer la consigne sur le thermostat) ;
4. que la fréquence est bien **433,42 MHz** (et non 433,92 MHz).
# ERS_Frisquet
