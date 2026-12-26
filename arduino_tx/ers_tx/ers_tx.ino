/*
 * Émetteur Frisquet Eco Radio System (ERS) — Arduino Uno
 * ------------------------------------------------------
 *
 * Génère sur la pin 2 le signal logique OOK à envoyer au module émetteur
 * 433 MHz (quartz 433,92 MHz pour les tests avec le HackRF, sans solliciter
 * la chaudière ni brouiller le boîtier satellite d'origine).
 *
 * Sur réception d'une commande RS232 (9600 bauds, 8N1), émet un groupe de
 * 3 trames ERS espacées de 250 ms (début à début), conformément au protocole
 * du satellite Frisquet :
 *   - trame 0 : numéro 0, octet mode = 0x80 | mode, épilogue 0x80
 *   - trame 1 : numéro 1, octet mode = 0x80 | mode, épilogue 0x80
 *   - trame 2 : numéro 2, octet mode = mode,        épilogue 0x00
 *
 * Interface RS232 :
 *   - 9600 bauds, 8 bits de données, pas de parité, 1 bit de stop (8N1)
 *   - commande ASCII terminée par LF (CR ignoré) :
 *       ERS <mode> <consigne> <batterie>\n
 *     mode     : 0 = éco/réduit, 3 = confort, 4 = hors gel
 *     consigne : entier 0..100 (%)
 *     batterie : 0 = OK, 1 = faible
 *   - réponses :
 *       ERS_TX READY                         (au démarrage)
 *       ACK <mode> <consigne> <batterie>     (commande acceptée, avant émission)
 *       DONE <mode> <consigne> <batterie>    (3 trames émises)
 *       ERR format | ERR mode | ERR consigne | ERR batterie | ERR too_long
 *
 * Identifiant de chaudière : compile-time, 0x759F par défaut (relevé sur la
 * chaudière cible). Modifiable via #define ci-dessous ou -D à la compilation.
 *
 * Câblage :
 *   - Pin 2 -> entrée DATA du module émetteur 433 MHz
 *   - GND Arduino commun avec GND module
 *   - USB vers le PC (port série 9600 bauds)
 */

#include <Arduino.h>
#include <stdlib.h>
#include <string.h>

#ifndef BOILER_ID_HIGH
#define BOILER_ID_HIGH 0x75
#endif
#ifndef BOILER_ID_LOW
#define BOILER_ID_LOW 0x9F
#endif

static const uint8_t TX_PIN = 2;

static const uint32_t HALF_BIT_US = 825UL;       // demi-bit Manchester différentiel
static const uint32_t FRAME_INTERVAL_US = 250000UL; // 250 ms entre débuts de trames
static const uint8_t LINE_BUF_SIZE = 64;

static uint8_t previous_state = LOW;
static uint8_t bitstuff_count = 0;

static char line_buf[LINE_BUF_SIZE];
static uint8_t line_len = 0;
static bool line_overflow = false;

/* -------------------------------------------------------------------------- */
/* Émission du signal ERS (Manchester différentiel + bit-stuffing)            */
/* -------------------------------------------------------------------------- */

static void writeBit(uint8_t bit) {
  // Transition systématique en début de bit (horloge)
  previous_state = previous_state ? 0 : 1;
  digitalWrite(TX_PIN, previous_state ? HIGH : LOW);
  delayMicroseconds(HALF_BIT_US);

  // Bit 1 : transition supplémentaire au milieu du bit
  if (bit) {
    previous_state = previous_state ? 0 : 1;
    digitalWrite(TX_PIN, previous_state ? HIGH : LOW);
  }
  delayMicroseconds(HALF_BIT_US);
}

static void serializeByte(uint8_t value, uint8_t byteIndex) {
  for (uint8_t n = 0; n < 8; n++) {
    uint8_t bit = (value >> n) & 0x01; // LSB first
    writeBit(bit);

    // Bit-stuffing : un 0 est inséré après cinq 1 consécutifs,
    // uniquement sur les octets 4 à 14 (données + checksum).
    if (byteIndex >= 4 && byteIndex <= 14) {
      if (bit) {
        bitstuff_count++;
      } else {
        bitstuff_count = 0;
      }
      if (bitstuff_count >= 5) {
        writeBit(0);
        bitstuff_count = 0;
      }
    }
  }
}

static void buildFrame(uint8_t frameIndex, uint8_t mode, uint8_t setpoint,
                       uint8_t battery, uint8_t frame[16]) {
  frame[0] = 0x00; // préambule
  frame[1] = 0x00; // préambule
  frame[2] = 0x7E; // début de trame
  frame[3] = BOILER_ID_HIGH;
  frame[4] = BOILER_ID_LOW;
  frame[5] = 0x00;
  frame[6] = 0x20;
  frame[7] = 0x00;
  frame[8] = frameIndex; // numéro de trame 0, 1, 2
  frame[9] = (frameIndex == 2) ? mode : (uint8_t)(mode | 0x80);
  frame[10] = setpoint;  // consigne 0..100 %
  frame[11] = battery;   // 0 = OK, 1 = faible

  // Checksum : complément à 2 sur 16 bits de la somme des octets 4 à 12
  uint16_t sum = 0;
  for (uint8_t i = 3; i <= 11; i++) {
    sum += frame[i];
  }
  uint16_t checksum = (uint16_t)(0u - sum);
  frame[12] = (uint8_t)(checksum >> 8);
  frame[13] = (uint8_t)(checksum & 0xFF);

  frame[14] = 0xFF; // fin de données
  // Épilogue réel du satellite : 0x80 pour trames 0/1, 0x00 pour trame 2
  frame[15] = (frameIndex == 2) ? 0x00 : 0x80;
}

static void sendFrame(const uint8_t frame[16]) {
  previous_state = LOW; // premier writeBit -> niveau HIGH (comme le satellite réel)
  bitstuff_count = 0;

  for (uint8_t byteIndex = 1; byteIndex <= 16; byteIndex++) {
    serializeByte(frame[byteIndex - 1], byteIndex);
  }

  // Porteuse coupée en fin de trame
  digitalWrite(TX_PIN, LOW);
  previous_state = LOW;
  bitstuff_count = 0;
}

static void waitMicroseconds(uint32_t duration_us) {
  // delayMicroseconds() est limité à 16383 us sur AVR
  while (duration_us > 15000UL) {
    delayMicroseconds(15000);
    duration_us -= 15000UL;
  }
  if (duration_us > 0) {
    delayMicroseconds((unsigned int)duration_us);
  }
}

static void sendGroup(uint8_t mode, uint8_t setpoint, uint8_t battery) {
  uint8_t frame[16];

  for (uint8_t idx = 0; idx < 3; idx++) {
    buildFrame(idx, mode, setpoint, battery, frame);

    uint32_t frame_start = micros();
    sendFrame(frame);

    if (idx < 2) {
      // Respecter 250 ms entre le début de la trame courante et le début
      // de la suivante (pause d'environ 34 ms après les ~215 ms de trame).
      uint32_t elapsed = micros() - frame_start;
      if (elapsed < FRAME_INTERVAL_US) {
        waitMicroseconds(FRAME_INTERVAL_US - elapsed);
      }
    }
  }

  digitalWrite(TX_PIN, LOW);
}

/* -------------------------------------------------------------------------- */
/* Interface série RS232 9600 8N1                                             */
/* -------------------------------------------------------------------------- */

static void printEcho(const __FlashStringHelper *prefix, uint8_t mode,
                      uint8_t setpoint, uint8_t battery) {
  Serial.print(prefix);
  Serial.print(' ');
  Serial.print(mode);
  Serial.print(' ');
  Serial.print(setpoint);
  Serial.print(' ');
  Serial.println(battery);
}

static bool parseLongStrict(const char *s, long *out) {
  if (s == NULL || *s == '\0') {
    return false;
  }
  char *end = NULL;
  long value = strtol(s, &end, 10);
  if (end == s || *end != '\0') {
    return false;
  }
  *out = value;
  return true;
}

static void handleCommand(char *line) {
  // Découpage en jetons : ERS <mode> <consigne> <batterie>
  char *save = NULL;
  char *tok_cmd = strtok_r(line, " \t", &save);
  char *tok_mode = strtok_r(NULL, " \t", &save);
  char *tok_set = strtok_r(NULL, " \t", &save);
  char *tok_bat = strtok_r(NULL, " \t", &save);
  char *tok_extra = strtok_r(NULL, " \t", &save);

  if (tok_cmd == NULL) {
    return; // ligne vide
  }

  if (strcmp(tok_cmd, "ERS") != 0 ||
      tok_mode == NULL || tok_set == NULL || tok_bat == NULL ||
      tok_extra != NULL) {
    Serial.println(F("ERR format"));
    return;
  }

  long mode_l = 0, setpoint_l = 0, battery_l = 0;
  if (!parseLongStrict(tok_mode, &mode_l) ||
      !parseLongStrict(tok_set, &setpoint_l) ||
      !parseLongStrict(tok_bat, &battery_l)) {
    Serial.println(F("ERR format"));
    return;
  }

  if (!(mode_l == 0 || mode_l == 3 || mode_l == 4)) {
    Serial.println(F("ERR mode"));
    return;
  }
  if (setpoint_l < 0 || setpoint_l > 100) {
    Serial.println(F("ERR consigne"));
    return;
  }
  if (!(battery_l == 0 || battery_l == 1)) {
    Serial.println(F("ERR batterie"));
    return;
  }

  uint8_t mode = (uint8_t)mode_l;
  uint8_t setpoint = (uint8_t)setpoint_l;
  uint8_t battery = (uint8_t)battery_l;

  printEcho(F("ACK"), mode, setpoint, battery);
  Serial.flush(); // laisser l'UART finir avant l'émission RF

  sendGroup(mode, setpoint, battery);

  printEcho(F("DONE"), mode, setpoint, battery);
}

static void pollSerial() {
  while (Serial.available() > 0) {
    int c = Serial.read();
    if (c < 0) {
      break;
    }
    if (c == '\r') {
      continue;
    }
    if (c == '\n') {
      if (line_overflow) {
        line_overflow = false;
        line_len = 0;
        Serial.println(F("ERR too_long"));
      } else if (line_len > 0) {
        line_buf[line_len] = '\0';
        handleCommand(line_buf);
        line_len = 0;
      }
      continue;
    }
    if (line_len < (LINE_BUF_SIZE - 1)) {
      line_buf[line_len++] = (char)c;
    } else {
      line_overflow = true;
    }
  }
}

/* -------------------------------------------------------------------------- */
/* Setup / loop                                                               */
/* -------------------------------------------------------------------------- */

void setup() {
  pinMode(TX_PIN, OUTPUT);
  digitalWrite(TX_PIN, LOW);

  Serial.begin(9600);
  while (!Serial) {
    ; // uniquement utile sur les cartes à USB natif ; sans effet sur Uno
  }
  delay(200);
  Serial.println(F("ERS_TX READY"));
}

void loop() {
  pollSerial();
}
