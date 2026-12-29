"""groveunits.py: the Grove / Qwiic / STEMMA I2C Units this device knows, as data,
plus their small drivers.

Adding a Unit is one UNITS entry: its addresses, a key, the name people use,
what it measures, the command that reads it and (optionally) a reader. When
two parts share an address, an IDENTIFY entry says how to tell them apart.
cp0caps (detection, the gear app), the sensors app and `cp0-tool sensors read`
all take names and reads from here, so they never disagree.

    import groveunits as gu
    gu.identify(bus, 0x76)          -> "bmp280" (ENV IV) or "co" (MiCS-4514) ...
    gu.identify_all(bus, {0x44, 0x76}) -> {0x44: "sht4x", 0x76: "bmp280"}
    gu.read_once(bus, "sht4x", 0x44) -> {"temp_c": .., "humidity_pct": ..}

IDENTIFY BEFORE WRITE. Many addresses are shared (0x76 is a BMP280 on the
ENV IV and a MiCS-4514 gas sensor; 0x29 is three different chips). Nothing
here writes a configuration byte to a device before identify() named it:
identification only reads ID registers, in an order where the cheap pure
register reads come first. The one exception is the PaHub check (a channel
mask written and read back, then restored), and it runs only after the
QMP6988 at the same address was ruled out.

Readers are plain functions on an open smbus2.SMBus. Stateful Units (the BME688
heater, the SCD41's periodic mode, the MiCS warm-up, the SGP30 baseline) expose
the pieces the sensors app drives over time; read_once() gives a one-shot value
for the rest. A Unit with no reader yet ("scaffold") is still named when
detected.

Hardware status: the BH1750, BME688, SCD41, SHT30 and MiCS readers ran on the
device. Every reader marked "untested on hardware" below was written from the
datasheet / vendor library and has only run against the fake bus in
groveunits_selftest.py. Chip-ID values in IDENTIFY are datasheet values,
unverified on hardware unless noted.
"""
import time

# ---------------------------------------------------------------- params
USE = "cp0-tool sensors read"
INA_SHUNT_OHMS = 0.1            # shunt on common INA219/INA226 breakouts ("R100"); set yours
ADS1115_FSR_V = 2.048           # ADS1115 PGA range read_ads1115 asks for (PGA=010)
VEML7700_LUX_PER_COUNT = 0.0672  # gain x1, 100 ms (Vishay app note 84323, 2022 revision)
MLX_PLAUSIBLE_RAW = (11000, 21000)   # MLX90614 0x07 word: -53..147 C, i.e. "a temperature"
AMG_PLAUSIBLE_C = (-20.0, 80.0)      # AMG8833 thermistor range that means "it's an AMG8833"
# Addresses that only make sense on the separate Grove bus (i2c-gpio): on i2c-1
# they are taken by on-board chips, which cp0caps.ONBOARD_I2C keeps out of scans.
GROVE_BUS_ONLY = {0x10: "VEML7700 shares 0x10 with the on-board audio codec: use the separate Grove bus"}

# addr(s), key, unit, what it measures, how to read it, reader (in READERS) or ""
# The first Unit listed for an address is its default name when nothing in
# IDENTIFY applies.
UNITS = [
    ((0x77,), "env", "ENV Pro", "BME688 temperature, humidity, pressure, gas", USE, "bme688"),
    ((0x62,), "co2", "CO2L", "SCD41 CO2 ppm, temperature, humidity", USE, "scd41"),
    ((0x62,), "scd40", "CO2 Unit", "SCD40 CO2 ppm, temperature, humidity", USE, "scd41"),
    ((0x23,), "light", "DLight", "BH1750 light in lux", USE, "bh1750"),
    ((0x75, 0x78, 0x76), "co", "MiCS-4514 gas", "carbon monoxide (relative)", USE, "mics4514"),
    ((0x44, 0x45), "env3", "SHT30", "SHT3x temperature, humidity (ENV II/III)", USE, "sht3x"),
    ((0x44, 0x45), "sht4x", "SHT40", "SHT4x temperature, humidity (ENV IV)", USE, "sht4x"),
    ((0x76, 0x77), "bmp280", "BMP280", "pressure, temperature (ENV II/IV)", USE, "bmp280"),
    ((0x76, 0x77), "bme280", "BME280", "temperature, humidity, pressure", USE, "bmp280"),
    ((0x70, 0x56), "qmp6988", "QMP6988", "pressure, temperature (ENV III, Mini BPS)", USE, "qmp6988"),
    ((0x70,), "pahub", "PaHub", "PCA9548A I2C hub", "", ""),
    ((0x45,), "extio2", "EXT.IO2", "8-pin IO expander", "", ""),
    ((0x58,), "sgp30", "TVOC/eCO2", "SGP30 eCO2 ppm, TVOC ppb", USE, "sgp30"),
    ((0x59,), "sgp4x", "SGP40/41", "raw VOC (and NOx) ticks", USE, "sgp4x"),
    ((0x10,), "veml7700", "VEML7700", "ambient light in lux", USE, "veml7700"),
    ((0x29,), "tof", "ToF", "VL53L0X distance", USE, "vl53l0x"),
    ((0x29,), "tof4m", "ToF4M", "VL53L1X distance", USE, "vl53l1x"),
    ((0x29,), "color", "Color", "TCS3472 red, green, blue, clear", USE, "tcs3472"),
    ((0x5A,), "ncir2", "NCIR2", "MLX90614 non-contact temperature (MCU front end)", USE, "ncir2"),
    ((0x5A,), "mlx90614", "NCIR", "MLX90614 non-contact temperature", USE, "mlx90614"),
    ((0x5A,), "tmos", "TMOS PIR", "STHS34PF80 presence + motion", USE, "sths34pf80"),
    ((0x57,), "ultrasonic", "Ultrasonic I2C", "RCWL-9620 distance", USE, "rcwl9620"),
    ((0x57,), "heart", "Heart", "MAX30100 pulse oximeter", "", ""),
    ((0x03,), "lightning", "Lightning", "AS3935 strike distance + energy", USE, "as3935"),
    ((0x40,), "ina219", "INA219", "bus voltage, current", USE, "ina219"),
    ((0x41, 0x40), "8encoder", "8Encoder", "8 rotary encoders", "", ""),
    ((0x40, 0x41), "ina226", "INA226", "bus voltage, current", USE, "ina226"),
    ((0x48, 0x49, 0x4A, 0x4B), "ads1115", "ADS1115", "16-bit ADC input volts", USE, "ads1115"),
    ((0x69, 0x14), "dof10", "DoF10", "BMI270 + BMM350 + SPA06 motion, compass, pressure", "", ""),
    ((0x69,), "amg8833", "AMG8833", "8x8 thermal array", USE, "amg8833"),
    ((0x11,), "mq", "MQ Unit", "MQ gas sensor voltage (heated)", USE, "mq"),
    ((0x43,), "8angle", "8Angle", "8 potentiometers", "", ""),
    ((0x50,), "nfc_unit", "NFC Unit", "ST25R3916 13.56 MHz reader", "cp0-tool tags read", ""),
    ((0x33,), "thermal", "Thermal camera", "MLX90640 32x24 IR array", "", ""),
    ((0x3C, 0x3D), "oled", "OLED", "SSD1306 mini display", "", ""),
    ((0x51,), "rtc", "RTC Unit", "HYM8563 clock", "", ""),
    ((0x51, 0x53), "meter_eeprom", "meter calibration EEPROM", "AMeter/VMeter factory calibration, read-only", "", ""),
    ((0x53,), "adxl345", "ADXL345", "accelerometer", "", ""),
]
ENV_ADDR, CO2_ADDR, LIGHT_ADDR = 0x77, 0x62, 0x23
CO_ADDRS = (0x75, 0x76, 0x78)                         # DFRobot MiCS-4514; 0x75 default

# How to tell parts at one address apart: addr -> (candidates, fallback).
# Candidates are tried in order; a candidate matches when ALL its tests pass.
# No match -> fallback (a key, or None = "unidentified"). Tests (see _TESTS):
#   ("reg", r, vals)        read_byte_data(r) in vals
#   ("reg16", r, vals)      16-bit big-endian register r in vals
#   ("ptr16", r, vals)      16-bit register POINTER r, one byte back, in vals
#   ("word", r, lo, hi)     SMBus read_word_data(r) within lo..hi
#   ("sensirion", cmd, mask, vals)  16-bit command, one CRC-checked word; word&mask in vals
#   ("sht4x",)              SHT4x serial-number read (0x89) with valid CRCs
#   ("sht3x",)              SHT3x status read (0xF32D) with a valid CRC
#   ("pca9548",)            channel mask written, read back, restored
#   ("amg",)                AMG8833 thermistor reads a room-ish temperature
#   ("present", a) / ("present_any", (a, ..))   another address answered too
# Order matters: pure 8-bit register reads first, multi-byte pointer writes
# (VL53L1X) and the PaHub mask last, so a write can't land on another chip.
# Chip-ID values: datasheet values, unverified on hardware.
_BOSCH = 0xD0                                          # Bosch chip-ID register
IDENTIFY = {
    0x76: ([("bmp280", [("reg", _BOSCH, (0x56, 0x57, 0x58))]),     # BMP280 (0x56/0x57 = samples)
            ("bme280", [("reg", _BOSCH, (0x60,))]),
            ("env", [("reg", _BOSCH, (0x61,))]),                   # BME680/BME688
            ("dof10", [("present", 0x69), ("reg", 0x0D, (0x10, 0x11))]),  # SPA06-003 (SPL06 family)
            ("co", [("reg", 0x0A, (0x00, 0x01))])],               # MiCS power-mode reg: sleep/wake
           None),
    0x77: ([("env", [("reg", _BOSCH, (0x61,))]),
            ("bme280", [("reg", _BOSCH, (0x60,))]),
            ("bmp280", [("reg", _BOSCH, (0x56, 0x57, 0x58))])],
           None),
    0x44: ([("sht4x", [("sht4x",)]), ("env3", [("sht3x",)])], "env3"),
    0x45: ([("extio2", [("reg", 0xFF, (0x45,))]),                  # M5 MCU units echo their address at 0xFF
            ("sht4x", [("sht4x",)]), ("env3", [("sht3x",)])], "env3"),
    0x70: ([("qmp6988", [("reg", 0xD1, (0x5C,))]), ("pahub", [("pca9548",)])], None),
    0x56: ([("qmp6988", [("reg", 0xD1, (0x5C,))])], None),
    0x29: ([("tof", [("reg", 0xC0, (0xEE,))]),                     # VL53L0X IDENTIFICATION_MODEL_ID
            ("color", [("reg", 0x92, (0x44, 0x4D))]),              # TCS3472 ID via command 0x80|0x12
            ("tof4m", [("ptr16", 0x010F, (0xEA,))])],              # VL53L1X model ID (16-bit index)
           "tof"),
    0x5A: ([("tmos", [("reg", 0x0F, (0xD3,))]),                    # STHS34PF80 WHO_AM_I
            ("mlx90614", [("word", 0x07, MLX_PLAUSIBLE_RAW[0], MLX_PLAUSIBLE_RAW[1])])],
           "ncir2"),
    0x57: ([("heart", [("reg", 0xFF, (0x11, 0x15))])], "ultrasonic"),   # MAX30100 / MAX30102 part ID
    0x62: ([("scd40", [("sensirion", 0x202F, 0xF000, (0x0000,))]),      # get_sensor_variant
            ("co2", [("sensirion", 0x202F, 0xF000, (0x1000,))])],
           "co2"),
    0x41: ([("ina226", [("reg16", 0xFE, (0x5449,)), ("reg16", 0xFF, (0x2260,))]),
            ("8encoder", [("reg", 0xFF, (0x41,))]),
            ("ina219", [("reg16", 0x00, (0x399F,))])],              # INA219 power-on config
           "8encoder"),
    0x40: ([("ina226", [("reg16", 0xFE, (0x5449,)), ("reg16", 0xFF, (0x2260,))]),
            ("ina219", [("reg16", 0x00, (0x399F,))])],
           None),
    0x51: ([("meter_eeprom", [("present_any", (0x48, 0x49))])], "rtc"),
    0x53: ([("meter_eeprom", [("present_any", (0x48, 0x49))]),
            ("adxl345", [("reg", 0x00, (0xE5,))])],
           None),
    0x69: ([("dof10", [("reg", 0x00, (0x24,))]),                   # BMI270 CHIP_ID
            ("amg8833", [("amg",)])],
           None),
    0x11: ([("mq", [("reg", 0xFF, (0x11,))])], "mq"),
    0x43: ([("8angle", [("reg", 0xFF, (0x43,))])], None),
}

# Units sold as one board with two chips: the gear list names both lines after it.
COMBOS = [
    ("ENV IV", {0x44: "sht4x", 0x76: "bmp280"}),
    ("ENV III", {0x44: "env3", 0x70: "qmp6988"}),
    ("ENV II", {0x44: "env3", 0x76: "bmp280"}),
    ("AMeter", {0x48: "ads1115", 0x51: "meter_eeprom"}),
    ("VMeter", {0x49: "ads1115", 0x53: "meter_eeprom"}),
]

# Value keys readers return -> (label, unit, format). The sensors app and the
# CLI summary format readings through this, so every unit reads the same way.
FIELDS = [
    ("temp_c", "temp", "C", "%.1f"), ("humidity_pct", "humidity", "%", "%.0f"),
    ("pressure_hpa", "pressure", "hPa", "%.1f"), ("co2_ppm", "CO2", "ppm", "%d"),
    ("eco2_ppm", "eCO2", "ppm", "%d"), ("tvoc_ppb", "TVOC", "ppb", "%d"),
    ("voc_raw", "VOC", "raw", "%d"), ("nox_raw", "NOx", "raw", "%d"),
    ("lux", "light", "lux", "%.0f"), ("distance_mm", "distance", "mm", "%d"),
    ("object_c", "object", "C", "%.1f"), ("ambient_c", "ambient", "C", "%.1f"),
    ("presence", "presence", "", "%s"), ("motion", "motion", "", "%s"),
    ("red", "R", "", "%d"), ("green", "G", "", "%d"), ("blue", "B", "", "%d"),
    ("clear", "clear", "", "%d"),
    ("bus_v", "bus", "V", "%.3f"), ("current_ma", "current", "mA", "%.1f"),
    ("shunt_mv", "shunt", "mV", "%.3f"), ("adc_v", "input", "V", "%.4f"),
    ("min_c", "min", "C", "%.1f"), ("max_c", "max", "C", "%.1f"), ("mean_c", "mean", "C", "%.1f"),
    ("event", "last", "", "%s"), ("strike_km", "strike", "km", "%s"), ("energy", "energy", "", "%d"),
    ("mq_mv", "sensor", "mV", "%d"), ("heater", "heater", "", "%s"),
    ("note", "", "", "%s"),
]


def by_addr():
    """{addr: (key, unit, what, use)}; the first Unit listed for an address wins."""
    out = {}
    for addrs, key, unit, what, use, _r in UNITS:
        for a in addrs:
            out.setdefault(a, (key, unit, what, use))
    return out


def entry(key):
    for addrs, k, unit, what, use, reader in UNITS:
        if k == key:
            return {"addrs": addrs, "key": k, "unit": unit, "what": what, "use": use, "reader": reader}
    return None


def known_addrs():
    return sorted(by_addr())


def candidates(addr):
    """Names of every Unit that can sit at `addr` (for 'unidentified' lines)."""
    return [unit for addrs, _k, unit, *_ in UNITS if addr in addrs]


def format_values(vals):
    """[(label, "value unit")] for a reader's dict, in FIELDS order."""
    out = []
    for k, lab, unit, fmt in FIELDS:
        v = vals.get(k)
        if v is None:
            continue
        try:
            s = fmt % v
        except (TypeError, ValueError):
            s = str(v)
        out.append((lab, (s + " " + unit).strip()))
    return out


def combo_names(ids):
    """{addr: board name} for chips that together make one known board."""
    out = {}
    for name, parts in COMBOS:
        if all(ids.get(a) == k for a, k in parts.items()):
            for a in parts:
                out.setdefault(a, name)
    return out


# ---------------------------------------------------------------- bus helpers
def _wr(bus, addr, data):
    from smbus2 import i2c_msg
    bus.i2c_rdwr(i2c_msg.write(addr, list(data)))


def _rd(bus, addr, n):
    from smbus2 import i2c_msg
    msg = i2c_msg.read(addr, n)
    bus.i2c_rdwr(msg)
    return list(msg)


def _wr_rd(bus, addr, data, n):
    """Write (a register pointer), repeated start, read n bytes."""
    from smbus2 import i2c_msg
    w, r = i2c_msg.write(addr, list(data)), i2c_msg.read(addr, n)
    bus.i2c_rdwr(w, r)
    return list(r)


def _be16(bus, addr, reg):
    d = bus.read_i2c_block_data(addr, reg, 2)
    return (d[0] << 8) | d[1]


def _le16(bus, addr, reg):
    d = bus.read_i2c_block_data(addr, reg, 2)
    return d[0] | (d[1] << 8)


def _s16(v):
    return v - 0x10000 if v & 0x8000 else v


def crc8(data):
    """Sensirion CRC-8: poly 0x31, init 0xFF."""
    crc = 0xFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x31) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def _words(raw, check=True):
    """3-byte Sensirion words -> [int]; ValueError on a bad CRC."""
    out = []
    for i in range(0, len(raw) - 2, 3):
        if check and crc8(raw[i:i + 2]) != raw[i + 2]:
            raise ValueError("CRC mismatch")
        out.append((raw[i] << 8) | raw[i + 1])
    return out


def _sensirion(bus, addr, cmd, nwords, delay=0.002, args=(), check=True):
    """Send a 16-bit command (+ CRC'd argument words), read nwords back."""
    data = [(cmd >> 8) & 0xFF, cmd & 0xFF]
    for a in args:
        hi, lo = (a >> 8) & 0xFF, a & 0xFF
        data += [hi, lo, crc8([hi, lo])]
    _wr(bus, addr, data)
    if not nwords:
        return []
    time.sleep(delay)
    return _words(_rd(bus, addr, nwords * 3), check)


# ---------------------------------------------------------------- identification
def _t_reg(bus, addr, found, reg, vals):
    return bus.read_byte_data(addr, reg) in vals


def _t_reg16(bus, addr, found, reg, vals):
    return _be16(bus, addr, reg) in vals


def _t_ptr16(bus, addr, found, reg, vals):
    return _wr_rd(bus, addr, [(reg >> 8) & 0xFF, reg & 0xFF], 1)[0] in vals


def _t_word(bus, addr, found, reg, lo, hi):
    return lo <= bus.read_word_data(addr, reg) <= hi


def _t_sensirion(bus, addr, found, cmd, mask, vals):
    return (_sensirion(bus, addr, cmd, 1, delay=0.002)[0] & mask) in vals


def _t_sht4x(bus, addr, found):
    _wr(bus, addr, [0x89])                                # read serial number
    time.sleep(0.002)
    return len(_words(_rd(bus, addr, 6))) == 2


def _t_sht3x(bus, addr, found):
    return len(_sensirion(bus, addr, 0xF32D, 1)) == 1    # read status register


def _t_pca9548(bus, addr, found):
    """The PCA9548A's only register is its channel mask: write one, read it
    back, put the old mask back (normally 0x00 = every channel off)."""
    orig = bus.read_byte(addr)
    probe = 0x05 if orig != 0x05 else 0x0A
    bus.write_byte(addr, probe)
    try:
        return bus.read_byte(addr) == probe
    finally:
        bus.write_byte(addr, orig)


def _t_amg(bus, addr, found):
    return AMG_PLAUSIBLE_C[0] <= _amg_thermistor(bus, addr) <= AMG_PLAUSIBLE_C[1]


def _t_present(bus, addr, found, other):
    return other in found


def _t_present_any(bus, addr, found, others):
    return any(o in found for o in others)


_TESTS = {"reg": _t_reg, "reg16": _t_reg16, "ptr16": _t_ptr16, "word": _t_word,
          "sensirion": _t_sensirion, "sht4x": _t_sht4x, "sht3x": _t_sht3x,
          "pca9548": _t_pca9548, "amg": _t_amg, "present": _t_present,
          "present_any": _t_present_any}


def _passes(bus, addr, found, test):
    try:
        return bool(_TESTS[test[0]](bus, addr, found, *test[1:]))
    except (OSError, ValueError, IndexError, TypeError):
        return False


def identify(bus, addr, found=()):
    """The Unit key at `addr`, by its ID registers. Addresses with one known
    part return their default key; shared ones run IDENTIFY. None = something
    answered that doesn't match any part listed for that address."""
    spec = IDENTIFY.get(addr)
    if spec is None:
        return by_addr().get(addr, (None,))[0]
    cands, fallback = spec
    found = set(found) | {addr}
    for key, tests in cands:
        if all(_passes(bus, addr, found, t) for t in tests):
            return key
    return fallback


def identify_all(bus, found):
    """{addr: key or None} for every answering address."""
    return {a: identify(bus, a, found) for a in sorted(found)}


# ---------------------------------------------------------------- BH1750 (DLight)
def read_lux(bus, addr=LIGHT_ADDR):
    """Continuous H-resolution mode: write 0x10, wait one 120-180 ms
    measurement, read 2 bytes, lux = raw/1.2."""
    bus.write_byte(addr, 0x10)
    time.sleep(0.18)
    hi, lo = _rd(bus, addr, 2)
    return ((hi << 8) | lo) / 1.2


# ---------------------------------------------------------------- BME688 (ENV Pro)
def open_env(bus=None, addr=ENV_ADDR):
    """A persistent BME688 handle via the bme680 lib (0x77 secondary, 0x76
    primary). `bus` is an open SMBus (cp0caps.grove_bus()); None = i2c-1."""
    import bme680
    s = bme680.BME680(bme680.I2C_ADDR_PRIMARY if addr == 0x76 else bme680.I2C_ADDR_SECONDARY,
                      i2c_device=bus)
    s.set_humidity_oversample(bme680.OS_2X)
    s.set_temperature_oversample(bme680.OS_4X)
    s.set_pressure_oversample(bme680.OS_4X)
    s.set_filter(bme680.FILTER_SIZE_3)
    s.set_gas_status(bme680.ENABLE_GAS_MEAS)          # -1: picks the BME688 setting
    s.set_gas_heater_temperature(320)
    s.set_gas_heater_duration(150)
    s.select_gas_heater_profile(0)
    return s


def read_env(sensor):
    """(temp C, humidity %, pressure hPa, gas ohms or None) or None. Gas is None
    until the heater reached its temperature on that reading."""
    if not sensor.get_sensor_data():
        return None
    d = sensor.data
    gas = d.gas_resistance if getattr(d, "heat_stable", False) else None
    return d.temperature, d.humidity, d.pressure, gas


# ---------------------------------------------------------------- SCD4x (CO2L / CO2 Unit)
# Commands are 16-bit, sent MSB first; reads come back in 3-byte words (2 data
# + 1 CRC, CRC not checked here). Periodic measurement lands a sample every
# ~5 s; poll the data-ready word.
def _scd4x_tx(bus, cmd, addr=CO2_ADDR):
    _wr(bus, addr, [(cmd >> 8) & 0xFF, cmd & 0xFF])


def _scd4x_words(bus, cmd, n, delay=0.002, addr=CO2_ADDR):
    _scd4x_tx(bus, cmd, addr)
    time.sleep(delay)                                # SCD4x wants >1 ms before the read
    return _words(_rd(bus, addr, n * 3), check=False)


def scd4x_start(bus):
    """Begin periodic measurement. Stop first in case a previous run left it
    measuring, since start NAKs (and most commands do) while it is running."""
    try:
        _scd4x_tx(bus, 0x3F86)                        # stop_periodic_measurement
        time.sleep(0.5)                               # datasheet: completes in 500 ms
    except Exception:  # noqa: BLE001
        pass
    _scd4x_tx(bus, 0x21B1)                            # start_periodic_measurement


def read_scd4x(bus):
    """(CO2 ppm, temp C, humidity %) if a fresh sample is ready, else None.
    temp = -45 + 175*raw/65535, RH = 100*raw/65535 (SCD4x datasheet)."""
    if (_scd4x_words(bus, 0xE4B8, 1)[0] & 0x07FF) == 0:   # get_data_ready_status
        return None
    co2, t_raw, h_raw = _scd4x_words(bus, 0xEC05, 3)      # read_measurement
    return co2, -45.0 + 175.0 * t_raw / 65535.0, 100.0 * h_raw / 65535.0


# ---------------------------------------------------------------- MiCS-4514 (DFRobot SEN0377)
# A heated metal-oxide element: we read the RED channel, ratio it against a
# clean-air baseline captured during warm-up, and map to CO ppm with DFRobot's
# curve. APPROXIMATE, drifts, cross-sensitive: "CO present / rising", never a
# calibrated or life-safety meter. Protocol from DFRobot_MICS.
# Registers 0x04.. = OX hi/lo, RED hi/lo, POWER hi/lo; 0x0A = power mode.
# Only call mics_wake on an address identify() named "co": at 0x76 the same
# write would land in a BMP280 (ENV IV).
def mics_wake(bus, addr):
    bus.write_i2c_block_data(addr, 0x0A, [0x01])          # POWER_REGISTER_MODE <- WAKEUP


def mics_red(bus, addr):
    """RED-channel value (POWER - RED adc); higher = cleaner air, 0 if asleep."""
    d = bus.read_i2c_block_data(addr, 0x04, 6)
    red = d[2] * 256 + d[3]
    power = d[4] * 256 + d[5]
    return max(0, power - red)


def mics_co_ppm(ratio):
    """DFRobot's CO curve on the RED-channel ratio (red / clean-air baseline).
    Clean air gives ratio ~1 (>0.425 -> 0 ppm); CO drops the ratio."""
    if ratio > 0.425:
        return 0.0
    co = (0.425 - ratio) / 0.000405
    return 1000.0 if co > 1000.0 else (0.0 if co < 1.0 else co)


# ---------------------------------------------------------------- SHT4x / SHT3x (ENV IV / ENV III)
def read_sht4x(bus, addr=0x44):
    """SHT4x high-precision measurement (0xFD, ~8.3 ms, 6 bytes with CRCs).
    RH = -6 + 125*raw/65535, clamped. Untested on hardware (ENV IV)."""
    _wr(bus, addr, [0xFD])
    time.sleep(0.01)
    t, h = _words(_rd(bus, addr, 6))
    rh = max(0.0, min(100.0, -6.0 + 125.0 * h / 65535.0))
    return {"temp_c": round(-45.0 + 175.0 * t / 65535.0, 1), "humidity_pct": round(rh, 1)}


def _read_sht3x_only(bus, addr):
    _wr(bus, addr, [0x24, 0x00])                       # single shot, high repeatability
    time.sleep(0.02)
    t, h = _words(_rd(bus, addr, 6))
    return {"temp_c": round(-45.0 + 175.0 * t / 65535.0, 1), "humidity_pct": round(100.0 * h / 65535.0, 1)}


def read_sht3x(bus, addr=0x44):
    """{temp_c, humidity_pct} from an SHT4x (ENV IV) or SHT3x (ENV II/III):
    the SHT4x command first (an SHT4x rejects the SHT3x 0x2400), then SHT3x."""
    try:
        return read_sht4x(bus, addr)
    except (OSError, ValueError):
        return _read_sht3x_only(bus, addr)


# ---------------------------------------------------------------- BMP280 / BME280 (ENV II/IV)
# Bosch float compensation (BMP280/BME280 datasheets, section 8.1/4.2.3).
# Untested on hardware. Calibration is read once per (bus, addr).
_CAL = {}


def _bosch_cal(bus, addr):
    k = (id(bus), addr, "bosch")
    if k in _CAL:
        return _CAL[k]
    chip = bus.read_byte_data(addr, _BOSCH)
    d = bus.read_i2c_block_data(addr, 0x88, 24)

    def u(i):
        return d[i] | (d[i + 1] << 8)

    def s(i):
        return _s16(u(i))
    c = {"chip": chip, "T": (u(0), s(2), s(4)), "P": (u(6),) + tuple(s(i) for i in range(8, 24, 2))}
    if chip == 0x60:                                   # BME280 humidity calibration
        h1 = bus.read_byte_data(addr, 0xA1)
        e = bus.read_i2c_block_data(addr, 0xE1, 7)
        h4 = (e[3] << 4) | (e[4] & 0x0F)
        h5 = (e[5] << 4) | (e[4] >> 4)
        c["H"] = (h1, _s16(e[0] | (e[1] << 8)), e[2],
                  h4 - 0x1000 if h4 & 0x800 else h4, h5 - 0x1000 if h5 & 0x800 else h5,
                  e[6] - 0x100 if e[6] & 0x80 else e[6])
    _CAL[k] = c
    return c


def bosch_compensate(c, adc_t, adc_p, adc_h=None):
    """(temp C, pressure hPa, humidity % or None) from raw ADC values."""
    t1, t2, t3 = c["T"]
    v1 = (adc_t / 16384.0 - t1 / 1024.0) * t2
    v2 = ((adc_t / 131072.0 - t1 / 8192.0) ** 2) * t3
    t_fine = v1 + v2
    temp = t_fine / 5120.0
    p1, p2, p3, p4, p5, p6, p7, p8, p9 = c["P"]
    v1 = t_fine / 2.0 - 64000.0
    v2 = v1 * v1 * p6 / 32768.0 + v1 * p5 * 2.0
    v2 = v2 / 4.0 + p4 * 65536.0
    v1 = (p3 * v1 * v1 / 524288.0 + p2 * v1) / 524288.0
    v1 = (1.0 + v1 / 32768.0) * p1
    pres = None
    if v1:
        p = 1048576.0 - adc_p
        p = (p - v2 / 4096.0) * 6250.0 / v1
        p += (p9 * p * p / 2147483648.0 + p * p8 / 32768.0 + p7) / 16.0
        pres = p / 100.0
    hum = None
    if adc_h is not None and "H" in c:
        h1, h2, h3, h4, h5, h6 = c["H"]
        h = t_fine - 76800.0
        h = (adc_h - (h4 * 64.0 + h5 / 16384.0 * h)) * (
            h2 / 65536.0 * (1.0 + h6 / 67108864.0 * h * (1.0 + h3 / 67108864.0 * h)))
        h *= 1.0 - h1 * h / 524288.0
        hum = max(0.0, min(100.0, h))
    return temp, pres, hum


def read_bmp280(bus, addr=0x76):
    """One forced-mode BMP280/BME280 measurement (x1 oversampling, ~10 ms).
    Untested on hardware (ENV II/IV, BME280 breakouts)."""
    c = _bosch_cal(bus, addr)
    bme = c["chip"] == 0x60
    if bme:
        bus.write_byte_data(addr, 0xF2, 0x01)          # ctrl_hum: osrs_h x1 (before ctrl_meas)
    bus.write_byte_data(addr, 0xF4, 0x25)              # osrs_t x1, osrs_p x1, forced
    end = time.time() + 0.1
    time.sleep(0.008)
    while bus.read_byte_data(addr, 0xF3) & 0x08 and time.time() < end:
        time.sleep(0.002)
    d = bus.read_i2c_block_data(addr, 0xF7, 8 if bme else 6)
    adc_p = (d[0] << 12) | (d[1] << 4) | (d[2] >> 4)
    adc_t = (d[3] << 12) | (d[4] << 4) | (d[5] >> 4)
    t, p, h = bosch_compensate(c, adc_t, adc_p, ((d[6] << 8) | d[7]) if bme else None)
    out = {"temp_c": round(t, 1)}
    if p is not None:
        out["pressure_hpa"] = round(p, 1)
    if h is not None:
        out["humidity_pct"] = round(h, 1)
    return out


# ---------------------------------------------------------------- QMP6988 (ENV III, Mini BPS)
# QMP6988 datasheet: OTP 0xA0..0xB8 holds 25 bytes of coefficients, each
# K = A + S * OTP / 32767 (a0/b00 are 20-bit, /16). Untested on hardware.
_QMP_AS = {"a1": (-6.30e-03, 4.30e-04), "a2": (-1.90e-11, 1.20e-10),
           "bt1": (1.00e-01, 9.10e-02), "bt2": (1.20e-08, 1.20e-06),
           "bp1": (3.30e-02, 1.90e-02), "b11": (2.10e-07, 1.40e-07),
           "bp2": (-6.30e-10, 3.50e-10), "b12": (2.90e-13, 7.60e-13),
           "b21": (2.10e-15, 1.20e-14), "bp3": (1.30e-16, 7.90e-17)}
_QMP_OTP = (("bt1", 2), ("bt2", 4), ("bp1", 6), ("b11", 8), ("bp2", 10), ("b12", 12),
            ("b21", 14), ("bp3", 16), ("a1", 20), ("a2", 22))


def _qmp_cal(bus, addr):
    k = (id(bus), addr, "qmp")
    if k in _CAL:
        return _CAL[k]
    d = bus.read_i2c_block_data(addr, 0xA0, 25)

    def s20(v):
        return v - (1 << 20) if v & (1 << 19) else v
    c = {"b00": s20((d[0] << 12) | (d[1] << 4) | (d[24] >> 4)) / 16.0,
         "a0": s20((d[18] << 12) | (d[19] << 4) | (d[24] & 0x0F)) / 16.0}
    for name, i in _QMP_OTP:
        a, s = _QMP_AS[name]
        c[name] = a + s * _s16((d[i] << 8) | d[i + 1]) / 32767.0
    _CAL[k] = c
    return c


def qmp6988_compensate(c, raw_t, raw_p):
    """(temp C, pressure hPa) from 24-bit raw values."""
    dt, dp = raw_t - (1 << 23), raw_p - (1 << 23)
    tr = c["a0"] + c["a1"] * dt + c["a2"] * dt * dt             # 1/256 C
    pr = (c["b00"] + c["bt1"] * tr + c["bp1"] * dp + c["b11"] * dp * tr + c["bt2"] * tr * tr
          + c["bp2"] * dp * dp + c["b12"] * dp * tr * tr + c["b21"] * dp * dp * tr
          + c["bp3"] * dp * dp * dp)                           # Pa
    return tr / 256.0, pr / 100.0


def read_qmp6988(bus, addr=0x70):
    """One forced measurement (temp avg x1, pressure avg x8). Untested on hardware."""
    c = _qmp_cal(bus, addr)
    bus.write_byte_data(addr, 0xF4, 0x31)
    end = time.time() + 0.1
    time.sleep(0.03)
    while bus.read_byte_data(addr, 0xF3) & 0x08 and time.time() < end:
        time.sleep(0.005)
    d = bus.read_i2c_block_data(addr, 0xF7, 6)
    t, p = qmp6988_compensate(c, (d[3] << 16) | (d[4] << 8) | d[5], (d[0] << 16) | (d[1] << 8) | d[2])
    return {"temp_c": round(t, 1), "pressure_hpa": round(p, 1)}


# ---------------------------------------------------------------- SGP30 / SGP40 / SGP41
def sgp30_start(bus, addr=0x58):
    """iaq_init: the SGP30 then needs measure_iaq about once a second; it
    reports 400 ppm / 0 ppb for its first ~15 s. Untested on hardware."""
    _sensirion(bus, addr, 0x2003, 0)


def read_sgp30(bus, addr=0x58):
    eco2, tvoc = _sensirion(bus, addr, 0x2008, 2, delay=0.012)
    out = {"eco2_ppm": eco2, "tvoc_ppb": tvoc}
    if eco2 == 400 and tvoc == 0:
        out["note"] = "warming up"
    return out


_SGP4X_DEFAULT = (0x8000, 0x6666)                       # 50 %RH, 25 C compensation words


def read_sgp4x(bus, addr=0x59):
    """Raw VOC ticks (SGP40) or VOC + NOx ticks (SGP41); no gas-index
    algorithm. SGP41 first (0x2619), SGP40 (0x260F) if that NAKs. NOx needs
    ~10 s of SGP41 conditioning to mean anything. Untested on hardware."""
    try:
        voc, nox = _sensirion(bus, addr, 0x2619, 2, delay=0.05, args=_SGP4X_DEFAULT)
        return {"voc_raw": voc, "nox_raw": nox}
    except (OSError, ValueError):
        (voc,) = _sensirion(bus, addr, 0x260F, 1, delay=0.03, args=_SGP4X_DEFAULT)
        return {"voc_raw": voc}


# ---------------------------------------------------------------- VEML7700
def veml7700_start(bus, addr=0x10):
    """ALS_CONF = 0x0000: gain x1, 100 ms, power on. Only ever on the separate
    Grove bus: on i2c-1, 0x10 is the audio codec (GROVE_BUS_ONLY). Untested on hardware."""
    bus.write_i2c_block_data(addr, 0x00, [0x00, 0x00])


def read_veml7700(bus, addr=0x10):
    return {"lux": round(_le16(bus, addr, 0x04) * VEML7700_LUX_PER_COUNT, 1)}


# ---------------------------------------------------------------- VL53L0X / VL53L1X (ToF / ToF4M)
def _iio_distance(names):
    """mm from a kernel IIO proximity driver (vl53l0x-i2c) if one is bound, else None."""
    import glob
    for d in glob.glob("/sys/bus/iio/devices/iio:device*"):
        try:
            if open(d + "/name").read().strip() not in names:
                continue
            raw = float(open(d + "/in_distance_raw").read())
            try:
                scale = float(open(d + "/in_distance_scale").read())
            except OSError:
                scale = 0.001
            return int(round(raw * scale * 1000.0))
        except (OSError, ValueError):
            continue
    return None


def read_vl53l0x(bus, addr=0x29):
    """Kernel IIO if bound, else M5's minimal single shot: SYSRANGE_START=1,
    wait for the interrupt status, range = bytes 10-11 of the 12 at 0x14.
    Without ST's tuning blob the range is rough. Untested on hardware."""
    mm = _iio_distance(("vl53l0x",))
    if mm is None:
        bus.write_byte_data(addr, 0x00, 0x01)
        end = time.time() + 0.1
        while not (bus.read_byte_data(addr, 0x13) & 0x07) and time.time() < end:
            time.sleep(0.005)
        d = bus.read_i2c_block_data(addr, 0x14, 12)
        bus.write_byte_data(addr, 0x0B, 0x01)          # clear the interrupt
        mm = (d[10] << 8) | d[11]
    return {"distance_mm": mm} if 0 < mm < 8190 else {"note": "out of range"}


def _w16(bus, addr, reg, data):
    _wr(bus, addr, [(reg >> 8) & 0xFF, reg & 0xFF] + list(data))


def _r16(bus, addr, reg, n):
    return _wr_rd(bus, addr, [(reg >> 8) & 0xFF, reg & 0xFF], n)


def vl53l1x_start(bus, addr=0x29):
    """Wait for boot, start continuous ranging. TODO: ST's ULD loads its
    91-byte VL51L1X_DEFAULT_CONFIGURATION (0x2D..0x87) first; vendor it from
    the ULD before trusting the numbers. Untested on hardware."""
    end = time.time() + 0.2
    while not (_r16(bus, addr, 0x00E5, 1)[0] & 0x01) and time.time() < end:   # FIRMWARE__SYSTEM_STATUS
        time.sleep(0.01)
    _w16(bus, addr, 0x0087, [0x40])                    # SYSTEM__MODE_START: ranging


def read_vl53l1x(bus, addr=0x29):
    mm = _iio_distance(("vl53l1x",))
    if mm is None:
        pol = 0 if (_r16(bus, addr, 0x0030, 1)[0] & 0x10) else 1   # GPIO_HV_MUX__CTRL
        end = time.time() + 0.15
        while (_r16(bus, addr, 0x0031, 1)[0] & 0x01) != pol:        # GPIO__TIO_HV_STATUS
            if time.time() > end:
                return {}
            time.sleep(0.005)
        d = _r16(bus, addr, 0x0096, 2)                 # RESULT__FINAL_..._RANGE_MM_SD0
        _w16(bus, addr, 0x0086, [0x01])                # SYSTEM__INTERRUPT_CLEAR
        mm = (d[0] << 8) | d[1]
    return {"distance_mm": mm} if 0 < mm < 8190 else {"note": "out of range"}


# ---------------------------------------------------------------- TCS3472 (Color)
def tcs3472_start(bus, addr=0x29):
    """ATIME 0xD5 (~103 ms), gain x4, PON then AEN. Untested on hardware."""
    bus.write_byte_data(addr, 0x81, 0xD5)
    bus.write_byte_data(addr, 0x8F, 0x01)
    bus.write_byte_data(addr, 0x80, 0x01)
    time.sleep(0.003)
    bus.write_byte_data(addr, 0x80, 0x03)


def read_tcs3472(bus, addr=0x29):
    d = bus.read_i2c_block_data(addr, 0xB4, 8)          # auto-increment from CDATAL
    c, r, g, b = (d[i] | (d[i + 1] << 8) for i in range(0, 8, 2))
    return {"clear": c, "red": r, "green": g, "blue": b}


# ---------------------------------------------------------------- MLX90614 / NCIR2 / STHS34PF80
def read_mlx90614(bus, addr=0x5A):
    """Object (RAM 0x07) and ambient (0x06), 0.02 K per count. Never read
    0xFF: on the MLX90614 that opcode is 'enter sleep'. Untested on hardware."""
    obj, amb = bus.read_word_data(addr, 0x07), bus.read_word_data(addr, 0x06)
    out = {"ambient_c": round(amb * 0.02 - 273.15, 2)}
    if not obj & 0x8000:                               # bit 15 = error flag
        out["object_c"] = round(obj * 0.02 - 273.15, 2)
    return out


def read_ncir2(bus, addr=0x5A):
    """M5 NCIR2 (MCU in front of an MLX90614): reg 0x00 object temp, reg
    0x90 MCU temp, int16 little-endian in 0.01 C (M5Unit-NCIR2). Untested on hardware."""
    return {"object_c": _s16(_le16(bus, addr, 0x00)) / 100.0,
            "ambient_c": _s16(_le16(bus, addr, 0x90)) / 100.0}


def tmos_start(bus, addr=0x5A):
    """CTRL1 = BDU | ODR 2 Hz if the part is powered down. Untested on hardware."""
    if bus.read_byte_data(addr, 0x20) & 0x0F == 0:
        bus.write_byte_data(addr, 0x20, 0x14)


def read_sths34pf80(bus, addr=0x5A):
    """FUNC_STATUS flags (presence, motion) + ambient (100 LSB/C). Untested on hardware."""
    f = bus.read_byte_data(addr, 0x25)
    amb = _s16(_le16(bus, addr, 0x28)) / 100.0
    return {"presence": "yes" if f & 0x04 else "no", "motion": "yes" if f & 0x02 else "no",
            "ambient_c": round(amb, 1)}


# ---------------------------------------------------------------- RCWL-9620 (Ultrasonic I2C)
def read_rcwl9620(bus, addr=0x57):
    """Write 0x01 to start, wait ~120 ms, 3 bytes = distance in um. Untested on hardware."""
    bus.write_byte(addr, 0x01)
    time.sleep(0.12)
    d = _rd(bus, addr, 3)
    mm = ((d[0] << 16) | (d[1] << 8) | d[2]) / 1000.0
    return {"distance_mm": int(mm)} if 20 <= mm <= 4500 else {"note": "out of range"}


# ---------------------------------------------------------------- AS3935 (lightning)
_AS3935_EVENTS = {0x08: "lightning", 0x04: "disturber", 0x01: "noise high"}


def read_as3935(bus, addr=0x03):
    """Last interrupt reason (reading it clears it), storm distance, energy.
    Read-only: AFE gain / tuning cap stay as the board set them. Untested on hardware."""
    ev = bus.read_byte_data(addr, 0x03) & 0x0F
    d = bus.read_i2c_block_data(addr, 0x04, 4)
    km = d[3] & 0x3F
    out = {"event": _AS3935_EVENTS.get(ev, "none"),
           "energy": ((d[2] & 0x1F) << 16) | (d[1] << 8) | d[0]}
    out["strike_km"] = "out of range" if km == 0x3F else ("overhead" if km == 0x01 else str(km))
    return out


# ---------------------------------------------------------------- INA219 / INA226
def read_ina219(bus, addr=0x40):
    """Bus volts (4 mV/bit after >>3) and current from the shunt drop
    (10 uV/bit over INA_SHUNT_OHMS). Read-only. Untested on hardware."""
    shunt = _s16(_be16(bus, addr, 0x01)) * 10e-6
    bus_v = (_be16(bus, addr, 0x02) >> 3) * 0.004
    return {"bus_v": round(bus_v, 3), "shunt_mv": round(shunt * 1000, 3),
            "current_ma": round(shunt / INA_SHUNT_OHMS * 1000, 1)}


def read_ina226(bus, addr=0x40):
    """Bus volts (1.25 mV/bit), shunt (2.5 uV/bit) over INA_SHUNT_OHMS. Untested on hardware."""
    shunt = _s16(_be16(bus, addr, 0x01)) * 2.5e-6
    bus_v = _be16(bus, addr, 0x02) * 1.25e-3
    return {"bus_v": round(bus_v, 3), "shunt_mv": round(shunt * 1000, 3),
            "current_ma": round(shunt / INA_SHUNT_OHMS * 1000, 1)}


# ---------------------------------------------------------------- ADS1115 (AMeter / VMeter ADC)
def read_ads1115(bus, addr=0x48):
    """One single-shot AIN0-AIN1 conversion at +-2.048 V, 128 SPS. That's the
    chip's input; the AMeter/VMeter scale it with factory calibration in their
    EEPROM (0x51/0x53), which is never written and not applied here yet.
    Untested on hardware."""
    bus.write_i2c_block_data(addr, 0x01, [0x85, 0x83])  # OS | AIN0-1 | PGA 2.048 | single | 128 SPS
    end = time.time() + 0.05
    time.sleep(0.009)
    while not (_be16(bus, addr, 0x01) & 0x8000) and time.time() < end:
        time.sleep(0.002)
    return {"adc_v": round(_s16(_be16(bus, addr, 0x00)) * ADS1115_FSR_V / 32768.0, 5)}


# ---------------------------------------------------------------- AMG8833
def _amg_thermistor(bus, addr):
    v = _le16(bus, addr, 0x0E) & 0x0FFF                 # 12-bit sign-magnitude, 0.0625 C
    return -(v & 0x7FF) * 0.0625 if v & 0x800 else v * 0.0625


def read_amg8833_grid(bus, addr=0x69):
    """The 8x8 pixels in C (12-bit two's complement, 0.25 C), row-major."""
    raw = []
    for off in range(0, 128, 32):
        raw += bus.read_i2c_block_data(addr, 0x80 + off, 32)
    px = []
    for i in range(0, 128, 2):
        v = (raw[i] | (raw[i + 1] << 8)) & 0x0FFF
        px.append((v - 0x1000 if v & 0x800 else v) * 0.25)
    return px


def read_amg8833(bus, addr=0x69):
    """min / max / mean of the 8x8 frame. Untested on hardware."""
    px = read_amg8833_grid(bus, addr)
    return {"min_c": min(px), "max_c": max(px), "mean_c": round(sum(px) / len(px), 1)}


# ---------------------------------------------------------------- MQ Unit (M5, MCU at 0x11)
# Registers from M5Unit-MQ: 0x00 heat mode (0 off, 1 continuous, 2 pin), 0x40
# valid tag, 0x82 MQ channel mV (little-endian). Untested on hardware.
def mq_heat(bus, addr=0x11, on=True):
    bus.write_byte_data(addr, 0x00, 0x01 if on else 0x00)


def read_mq(bus, addr=0x11):
    heat = bus.read_byte_data(addr, 0x00)
    out = {"heater": {0: "off", 1: "on", 2: "pin"}.get(heat, str(heat)),
           "mq_mv": _le16(bus, addr, 0x82)}
    if heat == 0:
        out["note"] = "heater off: value means nothing"
    elif not bus.read_byte_data(addr, 0x40):
        out["note"] = "warming up"
    return out


# ---------------------------------------------------------------- one-shot reads
def _once_bh1750(bus, addr):
    return {"lux": round(read_lux(bus, addr), 1)}


def _once_bme688(bus, addr):
    s = open_env(bus, addr)
    r = None
    for _ in range(3):
        r = read_env(s)
        if r:
            break
        time.sleep(0.2)
    if not r:
        return {}
    return {"temp_c": round(r[0], 1), "humidity_pct": round(r[1], 1), "pressure_hpa": round(r[2], 1)}


def _once_scd41(bus, addr):
    scd4x_start(bus)
    end = time.time() + 6
    while time.time() < end:
        time.sleep(0.5)
        r = read_scd4x(bus)
        if r:
            return {"co2_ppm": int(r[0]), "temp_c": round(r[1], 1), "humidity_pct": round(r[2], 1)}
    return {}


def _once_sht3x(bus, addr):
    return read_sht3x(bus, addr if addr in (0x44, 0x45) else 0x44)


def _once_sgp30(bus, addr):
    sgp30_start(bus, addr)
    time.sleep(1.0)
    return read_sgp30(bus, addr)


def _bound(fn):
    return lambda bus, addr: fn(bus, addr)


# reader name -> (start or None, read, settle seconds). The sensors app calls
# start once when the Unit is detected, then read every poll; read_once runs
# all three. Readers with a start write config: only after identify().
DRIVERS = {
    "sht4x": (None, read_sht4x, 0), "sht3x": (None, read_sht3x, 0),
    "bmp280": (None, read_bmp280, 0), "qmp6988": (None, read_qmp6988, 0),
    "sgp30": (sgp30_start, read_sgp30, 1.0), "sgp4x": (None, read_sgp4x, 0),
    "veml7700": (veml7700_start, read_veml7700, 0.12),
    "vl53l0x": (None, read_vl53l0x, 0), "vl53l1x": (vl53l1x_start, read_vl53l1x, 0.05),
    "tcs3472": (tcs3472_start, read_tcs3472, 0.11),
    "mlx90614": (None, read_mlx90614, 0), "ncir2": (None, read_ncir2, 0),
    "sths34pf80": (tmos_start, read_sths34pf80, 0.5), "rcwl9620": (None, read_rcwl9620, 0),
    "as3935": (None, read_as3935, 0), "ina219": (None, read_ina219, 0),
    "ina226": (None, read_ina226, 0), "ads1115": (None, read_ads1115, 0),
    "amg8833": (None, read_amg8833, 0), "mq": (None, read_mq, 0),
}
READERS = {"bh1750": _once_bh1750, "bme688": _once_bme688, "scd41": _once_scd41,
           "sht3x": _once_sht3x, "sgp30": _once_sgp30}
for _n, (_s, _r, _w) in DRIVERS.items():
    READERS.setdefault(_n, _bound(_r))


def start(bus, key, addr):
    """Run the Unit's start step (config writes) once. Call only for a key
    identify() returned. Returns the reader name, or "" if it has no driver."""
    e = entry(key) or {}
    name = e.get("reader") or ""
    drv = DRIVERS.get(name)
    if drv and drv[0]:
        drv[0](bus, addr)
    return name if drv else ""


def read(bus, key, addr):
    """A poll-loop read after start(): a dict, {} if no driver, {"error"} on failure."""
    drv = DRIVERS.get((entry(key) or {}).get("reader") or "")
    if drv is None:
        return {}
    try:
        return drv[1](bus, addr)
    except Exception as ex:  # noqa: BLE001
        return {"error": "%s: %s" % (type(ex).__name__, ex)}


def read_once(bus, key, addr):
    """A one-shot reading of Unit `key` at `addr`: a dict of values, {} if it
    has no reader yet, or {"error": ...}. `key` should come from identify()."""
    name = (entry(key) or {}).get("reader") or ""
    drv = DRIVERS.get(name)
    try:
        if drv and drv[0]:
            drv[0](bus, addr)
            time.sleep(drv[2])
            return drv[1](bus, addr)
        fn = READERS.get(name)
        return fn(bus, addr) if fn else {}
    except Exception as ex:  # noqa: BLE001
        return {"error": "%s: %s" % (type(ex).__name__, ex)}


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] == ["selftest"]:
        import groveunits_selftest
        sys.exit(groveunits_selftest.main())
    print(__doc__)
