# Test capteur BMP280 sur module ESP8266 / ESP8285 sous MicroPython
# ----------------------------------------------------------------
# I2C : SDA = GPIO4, SCL = GPIO5
# Sortie série (REPL MicroPython, 115200 bauds par défaut) :
#   TEMP=23.45,PRESS=1013.25
# Le BMP280 ne mesure pas l'humidité (uniquement température + pression).

from machine import Pin, I2C
import time

SDA_PIN = 4
SCL_PIN = 5
I2C_FREQ = 100000

BMP280_REG_ID = 0xD0
BMP280_REG_RESET = 0xE0
BMP280_REG_CALIB = 0x88  # 0x88..0x9F : 24 octets de calibration
BMP280_REG_STATUS = 0xF3
BMP280_REG_CTRL_MEAS = 0xF4
BMP280_REG_CONFIG = 0xF5
BMP280_REG_DATA = 0xF7  # 6 octets : pression [3] + température [3]

CHIP_NAMES = {
    0x58: "BMP280",
    0x60: "BME280",
}


def _u16(data, i):
    return data[i] | (data[i + 1] << 8)


def _s16(data, i):
    v = data[i] | (data[i + 1] << 8)
    return v - 65536 if v >= 32768 else v


class BMP280:
    def __init__(self, i2c, addr):
        self.i2c = i2c
        self.addr = addr
        self._load_calibration()
        # Configuration : filtre désactivé
        self.i2c.writeto_mem(self.addr, BMP280_REG_CONFIG, b"\x00")

    def _read_regs(self, reg, n):
        return self.i2c.readfrom_mem(self.addr, reg, n)

    def _load_calibration(self):
        c = self._read_regs(BMP280_REG_CALIB, 24)
        self.dig_T1 = _u16(c, 0)
        self.dig_T2 = _s16(c, 2)
        self.dig_T3 = _s16(c, 4)
        self.dig_P1 = _u16(c, 6)
        self.dig_P2 = _s16(c, 8)
        self.dig_P3 = _s16(c, 10)
        self.dig_P4 = _s16(c, 12)
        self.dig_P5 = _s16(c, 14)
        self.dig_P6 = _s16(c, 16)
        self.dig_P7 = _s16(c, 18)
        self.dig_P8 = _s16(c, 20)
        self.dig_P9 = _s16(c, 22)
        self.t_fine = 0

    def _compensate_temperature(self, adc_T):
        var1 = (adc_T / 16384.0 - self.dig_T1 / 1024.0) * self.dig_T2
        var2 = ((adc_T / 131072.0 - self.dig_T1 / 8192.0) ** 2) * self.dig_T3
        self.t_fine = int(var1 + var2)
        return (var1 + var2) / 5120.0

    def _compensate_pressure(self, adc_P):
        var1 = self.t_fine / 2.0 - 64000.0
        var2 = var1 * var1 * self.dig_P6 / 32768.0
        var2 = var2 + var1 * self.dig_P5 * 2.0
        var2 = var2 / 4.0 + self.dig_P4 * 65536.0
        var1 = (self.dig_P3 * var1 * var1 / 524288.0 + self.dig_P2 * var1) / 524288.0
        var1 = (1.0 + var1 / 32768.0) * self.dig_P1
        if var1 == 0:
            return None
        p = 1048576.0 - adc_P
        p = (p - var2 / 4096.0) * 6250.0 / var1
        var1 = self.dig_P9 * p * p / 2147483648.0
        var2 = p * self.dig_P8 / 32768.0
        p = p + (var1 + var2 + self.dig_P7) / 16.0
        return p / 100.0  # hPa

    def read(self):
        # Mode forcé : température x1, pression x1, conversion unique
        self.i2c.writeto_mem(self.addr, BMP280_REG_CTRL_MEAS, b"\x25")
        time.sleep_ms(20)

        data = self._read_regs(BMP280_REG_DATA, 6)
        adc_P = (data[0] << 12) | (data[1] << 4) | (data[2] >> 4)
        adc_T = (data[3] << 12) | (data[4] << 4) | (data[5] >> 4)

        temp_c = self._compensate_temperature(adc_T)
        press_hpa = self._compensate_pressure(adc_P)
        return temp_c, press_hpa


def detect_sensor(i2c):
    for addr in (0x76, 0x77):
        try:
            chip_id = i2c.readfrom_mem(addr, BMP280_REG_ID, 1)[0]
            if chip_id in CHIP_NAMES:
                return addr, chip_id
        except OSError:
            pass
    return None, None


def main():
    i2c = I2C(scl=Pin(SCL_PIN), sda=Pin(SDA_PIN), freq=I2C_FREQ)

    addr = None
    chip_id = None
    while addr is None:
        addr, chip_id = detect_sensor(i2c)
        if addr is None:
            print("ERR SENSOR_NOT_FOUND scan=%s" % (i2c.scan(),))
            time.sleep(1)

    print("SENSOR READY addr=0x%02X chip=0x%02X (%s)" % (addr, chip_id, CHIP_NAMES[chip_id]))
    sensor = BMP280(i2c, addr)

    while True:
        try:
            temp_c, press_hpa = sensor.read()
            if press_hpa is None:
                print("ERR PRESS")
            else:
                print("TEMP=%.2f,PRESS=%.2f" % (temp_c, press_hpa))
        except Exception as e:
            print("ERR READ", e)
        time.sleep(1)


main()
