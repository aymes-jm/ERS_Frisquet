# Lecture GY-BM 280 (BME280) — Arduino Uno

Sketch : `arduino_bme280/arduino_bme280.ino`

## Câblage

| Capteur GY-BM 280 | Arduino Uno |
|---|---|
| VCC | 3,3 V (ou 5 V selon module GY-BM 280) |
| GND | GND |
| SDA | A4 |
| SCL | A5 |
| CSB | D7 (piloté HIGH par le sketch = mode I2C) |
| SDO | D8 (piloté LOW par le sketch = adresse `0x76`) |

Le sketch force `D7 = HIGH` (CSB) et `D8 = LOW` (SDO) dans `setup()` avant `Wire.begin()`. Adresse I2C utilisée : `0x76` (le code vérifie le chip ID BME280 `0x60`).

### Dépannage si `ERR BME280_NOT_FOUND`

Un scan I2C de l'Arduino doit voir le module à `0x76` ou `0x77`. Si aucun périphérique n'apparaît :

- vérifier l'alimentation du module (VCC/GND) et la masse commune avec l'Arduino ;
- vérifier **SDA = A4** et **SCL = A5** (ne pas inverser) ;
- sur les modules GY-BM 280 à **6 broches** (`VCC, GND, SCL, SDA, CSB, SDO`) :
  - relier **CSB à VCC/3,3 V** pour sélectionner le mode I2C (sinon le BME280 reste en mode SPI et ne répond pas sur I2C) ;
  - relier **SDO à GND** pour l'adresse `0x76` (ou à VCC pour `0x77`) ;
- certains modules 3,3 V ne supportent pas 5 V sur VCC : alimenter en 3,3 V en cas de doute.

## Fonctionnement

- Lecture **température + humidité** toutes les **1 seconde**.
- La **LED intégrée (D13)** est allumée pendant **200 ms** à chaque lecture.
- Sortie série : **9600 bauds, 8N1**, ligne ASCII :

```text
TEMP=23.45,HUM=45.67
```

- Au démarrage : `BME280 READY` si le capteur est détecté, sinon `ERR BME280_NOT_FOUND`.
- Erreur de lecture : `ERR BME280_READ`.

## Compilation / téléversement

```bash
arduino-builder -compile \
  -hardware /usr/share/arduino/hardware \
  -tools /usr/share/arduino/hardware/tools \
  -built-in-libraries /usr/share/arduino/hardware/arduino/avr/libraries \
  -libraries /tmp/arduino_libs \
  -fqbn arduino:avr:uno \
  -build-path /tmp/arduino_build_bme280 \
  arduino_bme280/arduino_bme280.ino

avrdude -c arduino -p atmega328p -P /dev/ttyACM0 -b 115200 -D \
  -U flash:w:/tmp/arduino_build_bme280/arduino_bme280.ino.hex:i
```

Test série (9600 bauds) :

```bash
python3 -c 'import serial,time; s=serial.Serial("/dev/ttyACM0",9600,timeout=2); time.sleep(2); [print(s.readline().decode().strip()) for _ in range(5)]'
```
