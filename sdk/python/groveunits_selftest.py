"""groveunits_selftest.py: Grove identification and drivers against a fake I2C bus.

    python3 groveunits_selftest.py        (or: python3 groveunits.py selftest)

FakeBus answers chip-ID registers like the real parts do (datasheet values),
logs every data write, and needs no smbus2 (a stub is installed if it's
missing). Covers every IDENTIFY branch, the ENV IV regression (BMP280 at 0x76
must never be taken for a MiCS-4514 or written before it's identified), the
SHT4x/SHT3x fallback, the LoRa-cap expander vs the 8Angle at 0x43, and the
compensation maths against the Bosch datasheet example. Exit code 0 = pass.
"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------- smbus2 stub
def _install_smbus2_stub():
    try:
        import smbus2  # noqa: F401
        return
    except ImportError:
        pass

    class _Msg:
        def __init__(self, addr, flags, buf):
            self.addr, self.flags, self.buf = addr, flags, list(buf)

        def __iter__(self):
            return iter(self.buf)

        def __len__(self):
            return len(self.buf)

    class i2c_msg:  # noqa: N801 - smbus2's name
        @staticmethod
        def write(addr, buf):
            return _Msg(addr, 0, buf)

        @staticmethod
        def read(addr, n):
            return _Msg(addr, 1, [0] * n)

    m = types.ModuleType("smbus2")
    m.i2c_msg = i2c_msg
    m.SMBus = None
    sys.modules["smbus2"] = m


_install_smbus2_stub()
import groveunits as gu  # noqa: E402


# ---------------------------------------------------------------- fake parts
class Dev:
    """One fake I2C part. kind:
      reg8       8-bit register map (regs), sequential multi-byte reads
      reg16      16-bit registers (INA219/INA226), read MSB first
      ptr16      16-bit register pointer (VL53L1X), map in regs
      sensirion  command -> response (cmds: {(b0,b1): [words]}); unknown cmd NAKs
      pca        PCA9548A: read_byte returns the last mask written
    words: SMBus word reads (MLX90614). nak: registers that NAK."""

    def __init__(self, kind="reg8", regs=None, cmds=None, words=None, nak=(), bad_crc=False):
        self.kind, self.regs, self.cmds = kind, dict(regs or {}), dict(cmds or {})
        self.words, self.nak, self.bad_crc = dict(words or {}), set(nak), bad_crc
        self.ptr, self.pending, self.mask = 0, [], 0

    def get(self, reg):
        if reg in self.nak:
            raise OSError(121, "NAK")
        return self.regs.get(reg, 0x00)


def sensirion_bytes(words):
    out = []
    for w in words:
        hi, lo = (w >> 8) & 0xFF, w & 0xFF
        out += [hi, lo, gu.crc8([hi, lo])]
    return out


class FakeBus:
    def __init__(self, devs):
        self.devs = devs
        self.writes = []                     # (addr, what): data writes, not register pointers

    def _dev(self, addr):
        d = self.devs.get(addr)
        if d is None:
            raise OSError(6, "no device at 0x%02x" % addr)
        return d

    # smbus2.SMBus API used by groveunits / cp0caps
    def read_byte(self, addr):
        d = self._dev(addr)
        return d.mask if d.kind == "pca" else d.get(d.ptr)

    def write_byte(self, addr, val):
        d = self._dev(addr)
        if d.kind == "pca":
            d.mask = val
        self.writes.append((addr, ("byte", val)))

    def read_byte_data(self, addr, reg):
        d = self._dev(addr)
        if d.kind == "sensirion":
            raise OSError(121, "NAK")
        return d.get(reg) >> 8 if d.kind == "reg16" else d.get(reg)

    def read_word_data(self, addr, reg):
        d = self._dev(addr)
        if reg in d.words:
            return d.words[reg]
        return d.get(reg) | (d.get(reg + 1) << 8)

    def read_i2c_block_data(self, addr, reg, n):
        d = self._dev(addr)
        if d.kind == "sensirion":
            raise OSError(121, "NAK")
        if d.kind == "reg16":                              # 16-bit registers, MSB first
            v = d.get(reg)
            return ([v >> 8, v & 0xFF] * n)[:n]
        return [d.get(reg + i) for i in range(n)]

    def write_byte_data(self, addr, reg, val):
        d = self._dev(addr)
        d.regs[reg] = val
        self.writes.append((addr, ("reg", reg, [val])))

    def write_i2c_block_data(self, addr, reg, data):
        d = self._dev(addr)
        for i, v in enumerate(data):
            d.regs[reg + i] = v
        self.writes.append((addr, ("reg", reg, list(data))))

    @staticmethod
    def _fill(m, data):
        """Put read bytes into a stub msg (list buf) or a real smbus2.i2c_msg (ctypes buf)."""
        if isinstance(m.buf, list):
            m.buf[:] = data
        else:
            for i, v in enumerate(data):
                m.buf[i] = bytes([v])

    def i2c_rdwr(self, *msgs):
        for m in msgs:
            d = self._dev(m.addr)
            n = len(m)
            if m.flags & 0x0001:                           # I2C_M_RD
                if d.kind == "sensirion":
                    if len(d.pending) < n:
                        raise OSError(121, "NAK")
                    self._fill(m, d.pending[:n])
                    d.pending = []
                else:
                    self._fill(m, [d.get(d.ptr + i) for i in range(n)])
                continue
            b = list(m)
            if d.kind == "sensirion":
                key = tuple(b[:2]) if tuple(b[:2]) in d.cmds else tuple(b[:1])
                if key not in d.cmds:
                    raise OSError(121, "NAK")
                d.pending = sensirion_bytes(d.cmds[key])
                if d.bad_crc:
                    d.pending = [b ^ 0x01 if i % 3 == 2 else b for i, b in enumerate(d.pending)]
                self.writes.append((m.addr, ("cmd", b)))
            elif d.kind == "ptr16":
                d.ptr = (b[0] << 8) | b[1] if len(b) >= 2 else b[0]
                if len(b) > 2:
                    self.writes.append((m.addr, ("reg", d.ptr, b[2:])))
            else:
                d.ptr = b[0]
                if len(b) > 1:
                    self.writes.append((m.addr, ("reg", b[0], b[1:])))

    def data_writes(self, addr):
        return [w for a, w in self.writes if a == addr and w[0] in ("reg", "byte")]


# ---------------------------------------------------------------- fake chips
# Bosch BMP280 datasheet example calibration (section 8.2).
BMP_CAL = [27504, 26435, -1000, 36477, -10685, 3024, 2855, 140, -7, 15500, -14600, 6000]


def bmp280(chip=0x58):
    regs = {0xD0: chip}
    for i, v in enumerate(BMP_CAL):
        v &= 0xFFFF
        regs[0x88 + 2 * i], regs[0x89 + 2 * i] = v & 0xFF, v >> 8
    # raw adc_P = 415148, adc_T = 519888 (datasheet example), 20-bit left-aligned
    for base, raw in ((0xF7, 415148), (0xFA, 519888)):
        regs[base], regs[base + 1], regs[base + 2] = raw >> 12, (raw >> 4) & 0xFF, (raw & 0xF) << 4
    return Dev(regs=regs)


SHT4X = {(0x89,): [0x1234, 0x5678], (0xFD,): [0x6666, 0x8000]}   # serial; ~25 C / ~56.5 %
SHT3X = {(0xF3, 0x2D): [0x8010], (0x24, 0x00): [0x6666, 0x8000]}


def sht4x():
    return Dev("sensirion", cmds=SHT4X)


def sht3x():
    return Dev("sensirion", cmds=SHT3X)


def mics():
    return Dev(regs={0x0A: 0x00, 0xD0: 0x00, 0x04: 0, 0x05: 0, 0x06: 0x01, 0x07: 0x00, 0x08: 0x03, 0x09: 0x00})


# ---------------------------------------------------------------- tests
FAILS = []


def check(cond, what):
    if not cond:
        FAILS.append(what)
        print("FAIL", what)


def ident(devs, addr):
    bus = FakeBus(devs)
    return gu.identify(bus, addr, set(devs)), bus


def t_env4_regression():
    """ENV IV = SHT40 0x44 + BMP280 0x76: no CO, and no write to the BMP280."""
    devs = {0x44: sht4x(), 0x76: bmp280()}
    bus = FakeBus(devs)
    ids = gu.identify_all(bus, set(devs))
    check(ids == {0x44: "sht4x", 0x76: "bmp280"}, "ENV IV identified as %r" % ids)
    check(not bus.data_writes(0x76), "identification wrote to the BMP280: %r" % bus.data_writes(0x76))
    check(gu.combo_names(ids) == {0x44: "ENV IV", 0x76: "ENV IV"}, "ENV IV combo name")


def t_bosch_ids():
    for chip, key in ((0x58, "bmp280"), (0x56, "bmp280"), (0x60, "bme280"), (0x61, "env")):
        for addr in (0x76, 0x77):
            k, bus = ident({addr: Dev(regs={_BOSCH: chip})}, addr)
            check(k == key, "0x%02x chip 0x%02x -> %r, want %r" % (addr, chip, k, key))
            check(not bus.data_writes(addr), "write during Bosch identify at 0x%02x" % addr)
    k, _ = ident({0x77: Dev(regs={_BOSCH: 0x00})}, 0x77)
    check(k is None, "0x77 non-Bosch -> %r, want None (unidentified)" % k)


_BOSCH = gu._BOSCH


def t_0x76_others():
    k, bus = ident({0x76: mics()}, 0x76)
    check(k == "co", "0x76 MiCS -> %r" % k)
    check(not bus.data_writes(0x76), "write during MiCS identify")
    k, _ = ident({0x76: Dev(regs={0x0D: 0x11}), 0x69: Dev(regs={0x00: 0x24})}, 0x76)
    check(k == "dof10", "0x76 SPA06 with DoF10 BMI270 -> %r" % k)
    k, _ = ident({0x76: Dev(regs={0x0A: 0x55})}, 0x76)
    check(k is None, "0x76 unknown -> %r" % k)


def t_sht():
    check(ident({0x44: sht4x()}, 0x44)[0] == "sht4x", "0x44 SHT4x")
    check(ident({0x44: sht3x()}, 0x44)[0] == "env3", "0x44 SHT3x")
    check(ident({0x45: sht3x()}, 0x45)[0] == "env3", "0x45 SHT3x alt (ENV III)")
    check(ident({0x45: sht4x()}, 0x45)[0] == "sht4x", "0x45 SHT4x alt")
    k, bus = ident({0x45: Dev(regs={0xFF: 0x45})}, 0x45)
    check(k == "extio2", "0x45 EXT.IO2 -> %r" % k)
    check(not bus.data_writes(0x45), "write during EXT.IO2 identify")
    # readers: SHT4x answers 0xFD; SHT3x rejects 0xFD -> 0x2400 fallback
    r4 = gu.read_sht3x(FakeBus({0x44: sht4x()}), 0x44)
    r3 = gu.read_sht3x(FakeBus({0x44: sht3x()}), 0x44)
    check(r4 == {"temp_c": 25.0, "humidity_pct": 56.5}, "SHT4x read %r" % r4)
    check(r3 == {"temp_c": 25.0, "humidity_pct": 50.0}, "SHT3x fallback read %r" % r3)
    bus = FakeBus({0x44: Dev("sensirion", cmds={(0xFD,): [0x6666, 0x8000]}, bad_crc=True)})
    try:
        gu.read_sht4x(bus, 0x44)
        check(False, "SHT4x CRC error not raised")
    except ValueError:
        pass
    check(ident({0x44: Dev("sensirion", cmds=SHT4X, bad_crc=True)}, 0x44)[0] == "env3",
          "bad-CRC serial must not identify as SHT4x")


def t_0x70():
    k, bus = ident({0x70: Dev(regs={0xD1: 0x5C})}, 0x70)
    check(k == "qmp6988", "0x70 QMP6988 -> %r" % k)
    check(not bus.data_writes(0x70), "wrote to the QMP6988 during identify")
    hub = Dev("pca")
    k, bus = ident({0x70: hub}, 0x70)
    check(k == "pahub", "0x70 PaHub -> %r" % k)
    check(hub.mask == 0x00, "PaHub mask not restored (0x%02x)" % hub.mask)
    check(ident({0x56: Dev(regs={0xD1: 0x5C})}, 0x56)[0] == "qmp6988", "0x56 Mini BPS")


def t_0x29():
    check(ident({0x29: Dev(regs={0xC0: 0xEE})}, 0x29)[0] == "tof", "0x29 VL53L0X")
    for v in (0x44, 0x4D):
        check(ident({0x29: Dev(regs={0x92: v})}, 0x29)[0] == "color", "0x29 TCS3472 0x%02x" % v)
    k, bus = ident({0x29: Dev("ptr16", regs={0x010F: 0xEA})}, 0x29)
    check(k == "tof4m", "0x29 VL53L1X -> %r" % k)
    check(not bus.data_writes(0x29), "wrote during VL53L1X identify")


def t_0x5a():
    check(ident({0x5A: Dev(regs={0x0F: 0xD3})}, 0x5A)[0] == "tmos", "0x5A STHS34PF80")
    check(ident({0x5A: Dev(words={0x07: 14900})}, 0x5A)[0] == "mlx90614", "0x5A MLX90614")
    check(ident({0x5A: Dev(words={0x07: 0x0000})}, 0x5A)[0] == "ncir2", "0x5A else NCIR2")
    r = gu.read_mlx90614(FakeBus({0x5A: Dev(words={0x07: 15000, 0x06: 14800})}), 0x5A)
    check(r == {"object_c": 26.85, "ambient_c": 22.85}, "MLX90614 read %r" % r)


def t_0x57():
    check(ident({0x57: Dev(regs={0xFF: 0x11})}, 0x57)[0] == "heart", "0x57 MAX30100")
    check(ident({0x57: Dev(regs={0xFF: 0x00})}, 0x57)[0] == "ultrasonic", "0x57 RCWL-9620")


def t_0x62():
    check(ident({0x62: Dev("sensirion", cmds={(0x20, 0x2F): [0x0440]})}, 0x62)[0] == "scd40", "0x62 SCD40")
    check(ident({0x62: Dev("sensirion", cmds={(0x20, 0x2F): [0x1440]})}, 0x62)[0] == "co2", "0x62 SCD41")
    check(ident({0x62: Dev("sensirion")}, 0x62)[0] == "co2", "0x62 measuring (NAK) -> SCD41 default")


def t_0x41():
    ina226 = Dev("reg16", regs={0xFE: 0x5449, 0xFF: 0x2260, 0x01: 0x0FA0, 0x02: 0x2580})
    ina219 = Dev("reg16", regs={0x00: 0x399F, 0x01: 0x03E8, 0x02: 0x5DC0 | 0x2})
    check(ident({0x41: ina226}, 0x41)[0] == "ina226", "0x41 INA226")
    check(ident({0x40: ina226}, 0x40)[0] == "ina226", "0x40 INA226")
    check(ident({0x41: Dev(regs={0xFF: 0x41})}, 0x41)[0] == "8encoder", "0x41 8Encoder")
    check(ident({0x41: ina219}, 0x41)[0] == "ina219", "0x41 INA219")
    check(ident({0x41: Dev(regs={0xFF: 0x00})}, 0x41)[0] == "8encoder", "0x41 default 8Encoder")
    check(ident({0x40: ina219}, 0x40)[0] == "ina219", "0x40 INA219")
    check(ident({0x40: Dev()}, 0x40)[0] is None, "0x40 unknown")
    r = gu.read_ina226(FakeBus({0x40: ina226}), 0x40)
    check(r == {"bus_v": 12.0, "shunt_mv": 10.0, "current_ma": 100.0}, "INA226 read %r" % r)
    r = gu.read_ina219(FakeBus({0x40: ina219}), 0x40)
    check(r == {"bus_v": 12.0, "shunt_mv": 10.0, "current_ma": 100.0}, "INA219 read %r" % r)


def t_meters():
    """AMeter/VMeter EEPROMs: named as calibration memory, never written."""
    devs = {0x48: Dev(), 0x51: Dev(), 0x49: Dev(), 0x53: Dev()}
    bus = FakeBus(devs)
    ids = gu.identify_all(bus, set(devs))
    check(ids[0x51] == "meter_eeprom" and ids[0x53] == "meter_eeprom", "meter EEPROMs %r" % ids)
    check(not bus.data_writes(0x51) and not bus.data_writes(0x53), "wrote to a meter EEPROM")
    names = gu.combo_names(ids)
    check(names.get(0x48) == "AMeter" and names.get(0x49) == "VMeter", "meter combos %r" % names)
    check(ident({0x51: Dev()}, 0x51)[0] == "rtc", "0x51 alone -> RTC")
    check(ident({0x53: Dev(regs={0x00: 0xE5})}, 0x53)[0] == "adxl345", "0x53 ADXL345")


def t_0x69_0x11_0x43():
    check(ident({0x69: Dev(regs={0x00: 0x24})}, 0x69)[0] == "dof10", "0x69 BMI270 (DoF10)")
    check(ident({0x69: Dev(regs={0x0E: 0x90, 0x0F: 0x01})}, 0x69)[0] == "amg8833", "0x69 AMG8833 (25 C)")
    check(ident({0x69: Dev(regs={0x0E: 0xFF, 0x0F: 0x07})}, 0x69)[0] is None, "0x69 unknown")
    check(ident({0x11: Dev(regs={0xFF: 0x11})}, 0x11)[0] == "mq", "0x11 MQ")
    check(ident({0x43: Dev(regs={0xFF: 0x43})}, 0x43)[0] == "8angle", "0x43 8Angle")


def t_lora_cap():
    import cp0caps
    check(cp0caps.lora_cap_present(FakeBus({0x43: Dev(regs={0x01: 0xA2})})), "PI4IO expander -> cap")
    check(not cp0caps.lora_cap_present(FakeBus({0x43: Dev(regs={0x01: 0x03, 0xFF: 0x43})})),
          "8Angle at 0x43 taken for the LoRa cap")
    check(not cp0caps.lora_cap_present(FakeBus({0x43: Dev(regs={0x01: 0xA0, 0xFF: 0x43})})),
          "8Angle with an expander-like 0x01 taken for the cap")
    check(not cp0caps.lora_cap_present(FakeBus({})), "empty bus -> cap")


def t_units_for():
    import cp0caps
    ids = {0x44: "sht4x", 0x76: "bmp280"}
    u = cp0caps.units_for({0x44, 0x76}, ids)
    check([x["unit"] for x in u] == ["ENV IV: SHT40", "ENV IV: BMP280"], "units_for ENV IV %r" % u)
    check("co" not in [x["key"] for x in u], "units_for named a CO sensor on an ENV IV")
    u = cp0caps.units_for({0x77}, {0x77: None})
    check(u[0]["unit"].startswith("unidentified") and "ENV Pro" in u[0]["what"], "unidentified line %r" % u)
    u = cp0caps.units_for({0x48, 0x51}, {0x48: "ads1115", 0x51: "meter_eeprom"})
    check([x["unit"] for x in u] == ["AMeter: ADS1115"], "AMeter line %r" % u)
    u = cp0caps.units_for({0x23}, {})
    check(u[0]["key"] == "light", "address default without ids")


def t_compensation():
    c = {"chip": 0x58, "T": tuple(BMP_CAL[:3]), "P": tuple(BMP_CAL[3:])}
    t, p, h = gu.bosch_compensate(c, 519888, 415148)
    check(abs(t - 25.08) < 0.01 and abs(p * 100 - 100653.27) < 1.0, "Bosch example %.2f C %.2f Pa" % (t, p * 100))
    bus = FakeBus({0x76: bmp280()})
    r = gu.read_bmp280(bus, 0x76)
    check(r == {"temp_c": 25.1, "pressure_hpa": 1006.5}, "BMP280 forced read %r" % r)
    check(gu.crc8([0xBE, 0xEF]) == 0x92, "Sensirion CRC example")


def t_readers_smoke():
    """Every DRIVERS reader returns a dict (or raises cleanly through read())."""
    for addrs, key, unit, what, use, reader in gu.UNITS:
        if reader not in gu.DRIVERS:
            continue
        a = addrs[0]
        r = gu.read(FakeBus({a: Dev(regs={0x13: 0x07, 0x31: 0x01})}), key, a)
        check(isinstance(r, dict), "%s reader returned %r" % (key, r))
    check(gu.format_values({"temp_c": 21.04, "distance_mm": 312}) == [("temp", "21.0 C"), ("distance", "312 mm")],
          "format_values")


def t_table():
    """Every key IDENTIFY can return exists in UNITS."""
    keys = {u[1] for u in gu.UNITS}
    for addr, (cands, fb) in gu.IDENTIFY.items():
        for k, tests in cands:
            check(k in keys, "IDENTIFY 0x%02x -> unknown key %r" % (addr, k))
            for t in tests:
                check(t[0] in gu._TESTS, "IDENTIFY 0x%02x unknown test %r" % (addr, t[0]))
        check(fb is None or fb in keys, "IDENTIFY 0x%02x fallback %r" % (addr, fb))
    for _a, (_k, _u, _w, _use, r) in ((u[0], u[1:]) for u in gu.UNITS):
        check(not r or r in gu.READERS or r == "mics4514", "reader %r has no function" % r)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("t_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:  # noqa: BLE001
            FAILS.append("%s: %s: %s" % (t.__name__, type(e).__name__, e))
            print("FAIL", t.__name__, type(e).__name__, e)
    print("groveunits selftest: %d tests, %s" % (len(tests), "ok" if not FAILS else "%d FAILED" % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
