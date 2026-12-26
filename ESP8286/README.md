# Module ESP8266 / ESP8285 — BMP280 sous MicroPython

## Fichiers

- `main.py` — code de test MicroPython du BMP280.
- `flash_micropython.sh` — installation de MicroPython et copie de `main.py` sur le module.
- `firmware/` — firmwares MicroPython ESP8266 téléchargés (non versionnés).

## Câblage BMP280

| BMP280 | ESP8266 / ESP8285 |
|---|---|
| SDA | GPIO4 |
| SCL | GPIO5 |
| VCC | 3,3 V |
| GND | GND |

(Sur une carte type Wemos D1 mini : GPIO4 = D2 et GPIO5 = D1.)

Le code détecte automatiquement le chip ID :

- **BMP280** (`0x58`) : température + pression → `TEMP=...,PRESS=...` ;
- **BME280** (`0x60`) : température + humidité + pression → `TEMP=...,HUM=...,PRESS=...`.

## Installation de MicroPython

Brancher le module ESP en USB (ou via un adaptateur USB-série ; pour un module nu ESP-12/ESP8285, relier GPIO0 à GND au moment du reset pour entrer en mode flash), puis :

```bash
./flash_micropython.sh /dev/ttyUSB0
```

Le script :

1. détecte la taille de flash avec `esptool` ;
2. choisit le firmware adapté (variante 1 Mo pour les modules ESP8285/1 Mo, firmware générique pour ≥ 2 Mo) ;
3. efface la flash et écrit MicroPython v1.29.0 ;
4. copie `main.py` sur le module ;
5. redémarre le module.

Le code produit alors sur la liaison série (115200 bauds) :

```text
SENSOR READY addr=0x76 chip=0x60 (BME280)
TEMP=17.28,HUM=45.67,PRESS=1011.36
...
```

En cas d'absence du capteur : `ERR SENSOR_NOT_FOUND scan=[...]` toutes les secondes.

## Test manuel avec `mpremote`

```bash
mpremote connect /dev/ttyUSB0
# dans le REPL MicroPython :
#   import main   (ou reset pour lancer main.py automatiquement)
```

Ou directement :

```bash
mpremote connect /dev/ttyUSB0 run main.py
```
