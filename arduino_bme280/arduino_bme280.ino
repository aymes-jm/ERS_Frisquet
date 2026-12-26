/*
 * Lecture capteur GY-BM 280 (BME280) — Arduino Uno
 * ------------------------------------------------
 *
 * - Capteur sur bus I2C : SDA = A4, SCL = A5
 * - Configuration capteur : CSB (D7) forcé à HIGH = mode I2C,
 *   SDO (D8) forcé à LOW = adresse I2C 0x76
 * - Lecture toutes les 1 seconde (température + humidité relative)
 * - LED intégrée (D13) allumée pendant 200 ms à chaque lecture
 * - Sortie série : 9600 bauds, 8N1, lignes ASCII :
 *       TEMP=23.45,HUM=45.67
 *   ou en cas d'erreur :
 *       ERR BME280_NOT_FOUND
 *
 * Aucune bibliothèque externe : driver BME280 minimal (registres + compensation
 * Bosch) intégré au sketch.
 */

#include <Arduino.h>
#include <Wire.h>
#include <math.h>

static const uint8_t CSB_PIN = 7; // CSB : HIGH = mode I2C
static const uint8_t SDO_PIN = 8; // SDO : LOW = adresse I2C 0x76

static const uint8_t BME280_REG_CHIPID = 0xD0;
static const uint8_t BME280_CHIPID = 0x60;
static const uint8_t BME280_REG_RESET = 0xE0;
static const uint8_t BME280_REG_CALIB_T_P = 0x88; // 0x88..0xA1 (26 octets)
static const uint8_t BME280_REG_CALIB_H1 = 0xA1;
static const uint8_t BME280_REG_CALIB_H2 = 0xE1; // 0xE1..0xE7 (7 octets)
static const uint8_t BME280_REG_CTRL_HUM = 0xF2;
static const uint8_t BME280_REG_STATUS = 0xF3;
static const uint8_t BME280_REG_CTRL_MEAS = 0xF4;
static const uint8_t BME280_REG_CONFIG = 0xF5;
static const uint8_t BME280_REG_DATA = 0xF7; // 8 octets : P[3], T[3], H[2]

static const uint32_t READ_PERIOD_MS = 1000UL;
static const uint32_t LED_ON_US = 200000UL;

static uint8_t bme_addr = 0;
static bool sensor_ready = false;

/* Coefficients de calibration Bosch */
static uint16_t dig_T1;
static int16_t dig_T2;
static int16_t dig_T3;
static uint8_t dig_H1;
static int16_t dig_H2;
static uint8_t dig_H3;
static int16_t dig_H4;
static int16_t dig_H5;
static int8_t dig_H6;

static int32_t t_fine = 0;
static uint32_t next_read_ms = 0;

/* -------------------------------------------------------------------------- */
/* Accès I2C                                                                  */
/* -------------------------------------------------------------------------- */

static bool readRegs(uint8_t addr, uint8_t reg, uint8_t *buf, uint8_t len) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) {
    return false;
  }

  uint8_t got = Wire.requestFrom(addr, len);
  if (got != len) {
    return false;
  }

  for (uint8_t i = 0; i < len; i++) {
    buf[i] = Wire.read();
  }
  return true;
}

static bool writeReg(uint8_t addr, uint8_t reg, uint8_t value) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  Wire.write(value);
  return Wire.endTransmission() == 0;
}

/* -------------------------------------------------------------------------- */
/* Initialisation BME280                                                      */
/* -------------------------------------------------------------------------- */

static bool loadCalibration(void) {
  uint8_t calib[26];
  uint8_t hcal[7];

  if (!readRegs(bme_addr, BME280_REG_CALIB_T_P, calib, sizeof(calib))) {
    return false;
  }
  if (!readRegs(bme_addr, BME280_REG_CALIB_H2, hcal, sizeof(hcal))) {
    return false;
  }

  dig_T1 = (uint16_t)calib[0] | ((uint16_t)calib[1] << 8);
  dig_T2 = (int16_t)((uint16_t)calib[2] | ((uint16_t)calib[3] << 8));
  dig_T3 = (int16_t)((uint16_t)calib[4] | ((uint16_t)calib[5] << 8));

  dig_H1 = calib[BME280_REG_CALIB_H1 - BME280_REG_CALIB_T_P]; // index 25

  dig_H2 = (int16_t)((uint16_t)hcal[0] | ((uint16_t)hcal[1] << 8));
  dig_H3 = hcal[2];

  // dig_H4 : 12 bits signés = hcal[3] << 4 | (hcal[4] & 0x0F)
  int16_t h4 = (int16_t)(((int16_t)hcal[3] << 4) | (hcal[4] & 0x0F));
  if (h4 & 0x0800) {
    h4 -= 0x1000;
  }
  dig_H4 = h4;

  // dig_H5 : 12 bits signés = hcal[5] << 4 | (hcal[4] >> 4)
  int16_t h5 = (int16_t)(((int16_t)hcal[5] << 4) | (hcal[4] >> 4));
  if (h5 & 0x0800) {
    h5 -= 0x1000;
  }
  dig_H5 = h5;

  dig_H6 = (int8_t)hcal[6];

  return true;
}

static bool initBME280(void) {
  Wire.begin();

  // Détection de l'adresse I2C (0x76 ou 0x77) et vérification du chip ID
  const uint8_t candidates[2] = {0x76, 0x77};
  bme_addr = 0;
  for (uint8_t i = 0; i < 2; i++) {
    uint8_t addr = candidates[i];
    uint8_t id = 0;
    if (readRegs(addr, BME280_REG_CHIPID, &id, 1) && id == BME280_CHIPID) {
      bme_addr = addr;
      break;
    }
  }
  if (bme_addr == 0) {
    return false;
  }

  // Réinitialisation logicielle
  if (!writeReg(bme_addr, BME280_REG_RESET, 0xB6)) {
    return false;
  }
  delay(10);

  if (!loadCalibration()) {
    return false;
  }

  // Configuration : filtre désactivé, standby sans importance en mode forcé
  if (!writeReg(bme_addr, BME280_REG_CONFIG, 0x00)) {
    return false;
  }
  // oversampling humidité x1
  if (!writeReg(bme_addr, BME280_REG_CTRL_HUM, 0x01)) {
    return false;
  }

  return true;
}

/* -------------------------------------------------------------------------- */
/* Compensation Bosch BME280                                                  */
/* -------------------------------------------------------------------------- */

static double compensateTemperature(int32_t adc_T) {
  double var1 = (((double)adc_T) / 16384.0 - ((double)dig_T1) / 1024.0) * ((double)dig_T2);
  double var2 = ((((double)adc_T) / 131072.0 - ((double)dig_T1) / 8192.0) *
                 (((double)adc_T) / 131072.0 - ((double)dig_T1) / 8192.0)) * ((double)dig_T3);
  t_fine = (int32_t)(var1 + var2);
  return (var1 + var2) / 5120.0;
}

static double compensateHumidity(int32_t adc_H) {
  double var_H = ((double)t_fine) - 76800.0;
  if (var_H == 0.0) {
    return 0.0;
  }
  var_H = ((double)adc_H - (((double)dig_H4) * 64.0 + ((double)dig_H5) / 16384.0 * var_H)) *
          (((double)dig_H2) / 65536.0 *
           (1.0 + ((double)dig_H6) / 67108864.0 * var_H *
                      (1.0 + ((double)dig_H3) / 67108864.0 * var_H)));
  var_H = var_H * (1.0 - ((double)dig_H1) * var_H / 524288.0);
  if (var_H < 0.0) {
    var_H = 0.0;
  } else if (var_H > 100.0) {
    var_H = 100.0;
  }
  return var_H;
}

/* -------------------------------------------------------------------------- */
/* Lecture d'une mesure                                                       */
/* -------------------------------------------------------------------------- */

static bool readMeasurement(double *temperature_c, double *humidity_pct) {
  // Déclenche une conversion en mode forcé : T x1, P x1, H x1
  if (!writeReg(bme_addr, BME280_REG_CTRL_HUM, 0x01)) {
    return false;
  }
  if (!writeReg(bme_addr, BME280_REG_CTRL_MEAS, 0x25)) {
    return false;
  }

  // Attendre la fin de la conversion (bit measuring du registre status)
  uint32_t start = millis();
  while (true) {
    uint8_t status = 0;
    if (!readRegs(bme_addr, BME280_REG_STATUS, &status, 1)) {
      return false;
    }
    if ((status & 0x08) == 0) {
      break;
    }
    if ((millis() - start) > 100UL) {
      return false;
    }
  }

  uint8_t data[8];
  if (!readRegs(bme_addr, BME280_REG_DATA, data, sizeof(data))) {
    return false;
  }

  int32_t adc_T = ((int32_t)data[3] << 12) | ((int32_t)data[4] << 4) | ((int32_t)data[5] >> 4);
  int32_t adc_H = ((int32_t)data[6] << 8) | (int32_t)data[7];

  *temperature_c = compensateTemperature(adc_T);
  *humidity_pct = compensateHumidity(adc_H);
  return true;
}

static void waitMicroseconds(uint32_t duration_us) {
  while (duration_us > 15000UL) {
    delayMicroseconds(15000);
    duration_us -= 15000UL;
  }
  if (duration_us > 0) {
    delayMicroseconds((unsigned int)duration_us);
  }
}

/* -------------------------------------------------------------------------- */
/* Setup / loop                                                               */
/* -------------------------------------------------------------------------- */

void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
  digitalWrite(LED_BUILTIN, LOW);

  // Forcer la configuration I2C du BME280 :
  // CSB à HIGH (mode I2C), SDO à LOW (adresse 0x76)
  pinMode(CSB_PIN, OUTPUT);
  digitalWrite(CSB_PIN, HIGH);
  pinMode(SDO_PIN, OUTPUT);
  digitalWrite(SDO_PIN, LOW);

  Serial.begin(9600);
  delay(200);

  sensor_ready = initBME280();
  if (sensor_ready) {
    Serial.println(F("BME280 READY"));
  } else {
    Serial.println(F("ERR BME280_NOT_FOUND"));
  }

  next_read_ms = millis();
}

void loop() {
  uint32_t now = millis();
  if ((int32_t)(now - next_read_ms) < 0) {
    return;
  }
  next_read_ms += READ_PERIOD_MS;
  if ((int32_t)(now - next_read_ms) >= 0) {
    next_read_ms = now + READ_PERIOD_MS;
  }

  uint32_t cycle_start_us = micros();
  digitalWrite(LED_BUILTIN, HIGH);

  if (!sensor_ready) {
    sensor_ready = initBME280();
  }

  if (sensor_ready) {
    double temp_c = 0.0;
    double hum_pct = 0.0;
    if (readMeasurement(&temp_c, &hum_pct)) {
      Serial.print(F("TEMP="));
      Serial.print(temp_c, 2);
      Serial.print(F(",HUM="));
      Serial.println(hum_pct, 2);
    } else {
      Serial.println(F("ERR BME280_READ"));
    }
  } else {
    Serial.println(F("ERR BME280_NOT_FOUND"));
  }

  // Maintenir la LED allumée pendant 200 ms au total
  uint32_t elapsed_us = micros() - cycle_start_us;
  if (elapsed_us < LED_ON_US) {
    waitMicroseconds(LED_ON_US - elapsed_us);
  }
  digitalWrite(LED_BUILTIN, LOW);
}
