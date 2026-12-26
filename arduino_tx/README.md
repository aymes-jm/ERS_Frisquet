# Émetteur Arduino Frisquet ERS (test)

Code Arduino Uno pour émettre un groupe de **3 trames ERS** sur la pin logique **D2**, connectée à l'entrée DATA d'un module émetteur OOK 433 MHz.

> Pour les tests, le module émetteur comporte un quartz **433,92 MHz** (et non 433,42 MHz) : la chaudière et le satellite propriétaire ne sont pas sollicités. La validation se fait avec le HackRF One accordé sur **433,92 MHz** (`ers_monitor.py --freq 433.92e6`).

## Fichier

- `ers_tx/ers_tx.ino` — sketch Arduino Uno (compile avec `arduino-builder`, FQBN `arduino:avr:uno`).

## Câblage

| Arduino Uno | Module émetteur |
|---|---|
| Pin D2 | DATA (entrée modulation OOK) |
| GND | GND |
| USB PC | Port série 9600 bauds |

L'identifiant de chaudière est fixé à la compilation dans le sketch : `BOILER_ID_HIGH = 0x75`, `BOILER_ID_LOW = 0x9F` (ID `759F` relevé sur la chaudière cible). Il est modifiable via `#define` ou `-D` à la compilation.

## Interface de commande RS232

- **Paramètres port** : **9600 bauds, 8 bits de données, pas de parité, 1 bit de stop (8N1)**, pas de contrôle de flux.
- **Format des commandes** : lignes ASCII terminées par `\n` (`\r` ignoré), taille max 63 caractères utiles.

```text
ERS <mode> <consigne> <batterie>\n
```

| Paramètre | Valeurs | Description |
|---|---|---|
| `mode` | `0`, `3`, `4` | `0` = éco/réduit, `3` = confort, `4` = hors gel |
| `consigne` | entier `0` à `100` | Consigne de chauffe en % |
| `batterie` | `0` ou `1` | `0` = OK, `1` = faible |

Exemples :

```text
ERS 3 55 0
ERS 0 0 0
ERS 4 20 1
```

- **Réponses de l'Arduino** (ASCII, terminées par `\r\n`) :

| Réponse | Signification |
|---|---|
| `ERS_TX READY` | Message émis au démarrage / reset |
| `ACK <mode> <consigne> <batterie>` | Commande valide acceptée, émission imminente |
| `DONE <mode> <consigne> <batterie>` | Groupe de 3 trames émis |
| `ERR format` | Syntaxe invalide ou paramètre non numérique |
| `ERR mode` | Mode hors `{0, 3, 4}` |
| `ERR consigne` | Consigne hors `0..100` |
| `ERR batterie` | Batterie hors `{0, 1}` |
| `ERR too_long` | Ligne > 63 caractères, ignorée |

L'émission d'un groupe dure environ **0,75 s** (3 trames d'environ 215 ms, débuts espacés de 250 ms). Attendre la réponse `DONE` avant d'envoyer une nouvelle commande.

## Trame émise

Chaque commande produit 3 trames de 16 octets :

- trame 0 : `num=0`, octet mode = `0x80 | mode`, épilogue `0x80` ;
- trame 1 : `num=1`, octet mode = `0x80 | mode`, épilogue `0x80` ;
- trame 2 : `num=2`, octet mode = `mode`, épilogue `0x00` (comme le satellite réel).

Le checksum est `(- somme des octets 4 à 12) & 0xFFFF`, sur les octets 13 (poids fort) et 14 (poids faible). Le bit-stuffing (insertion d'un `0` après cinq `1`) s'applique aux octets 4 à 14.

## Test avec le HackRF

Exemple de session Python (port série) :

```python
import serial, time
ser = serial.Serial("/dev/ttyACM0", 9600, timeout=2)
time.sleep(2)          # reset Arduino
print(ser.readline().decode().strip())   # ERS_TX READY
ser.write(b"ERS 3 55 0\n")
print(ser.readline().decode().strip())   # ACK 3 55 0
print(ser.readline().decode().strip())   # DONE 3 55 0
ser.close()
```

En parallèle, lancer l'écoute HackRF sur la fréquence du quartz de test :

```bash
.venv/bin/python ers_monitor.py --freq 433.92e6 --log /tmp/ers_tx_test.log
```
