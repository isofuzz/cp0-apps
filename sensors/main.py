#!/usr/bin/env python3
"""sensors: a sensor dashboard for the CardputerZero that adapts to what's plugged in.

  * Built-in BMI270 IMU and BMM150 compass (always present): a compass dial with
    heading, and a pitch / roll / yaw readout.
  * ENV Pro Unit (BME688, Grove I2C-1 at 0x77), if detected: a large temperature
    reading with a sparkline, plus humidity, pressure and the gas sensor's
    resistance (heater 320 C / 150 ms; higher kOhm = cleaner air, relative only).
  * CO2L Unit (SCD41, Grove I2C-1 at 0x62), if detected: a true CO2 reading in
    ppm (photoacoustic, 400-5000 ppm). It also measures temperature and humidity;
    those are used for the climate panel when no ENV Pro is present. Both units
    can share the Grove bus at once (different I2C addresses) via the splitter.
  * Gravity MiCS-4514 gas sensor (DFRobot SEN0377, Grove I2C-1 at 0x75), if
    detected: an approximate carbon-monoxide (CO) reading in ppm. Solid-state (no
    consumable cell), but a MOX element: the value is relative, drifts, and is
    cross-sensitive -- a "CO present / rising" monitor, not a calibrated or
    life-safety meter. Wiring/addresses: system/peripherals/gas-mics.
  * DLight Unit (BH1750, Grove I2C-1 at 0x23), if detected: a lux bar, with or
    without the ENV Pro.
  * Any other Grove / Qwiic / STEMMA I2C part groveunits knows (ENV II/III/IV,
    BME280, QMP6988, SGP30/40/41, VEML7700, ToF / ToF4M, Color, NCIR / NCIR2,
    TMOS PIR, ultrasonic, AS3935 lightning, INA219/226, ADS1115, AMG8833, MQ):
    a "more" chip and page listing each with its readings and units. With no
    ENV Pro, an SHT40/SHT30/BME280 (+ BMP280/QMP6988 pressure) fills the climate
    panel. Parts that share an address are told apart by their ID registers
    (groveunits.identify) BEFORE anything is written to them: an ENV IV's
    BMP280 at 0x76 is never taken for a MiCS gas sensor. Readers for parts not
    run on hardware yet are labelled so in groveunits.py.
  * RTL-SDR dongle, if plugged in: a "433" page listing the wireless sensors
    heard nearby on 433.92 MHz (weather stations, thermometers, door contacts)
    with model, id, latest reading and how long ago each was heard. And a
    "meters" page listing the utility meters (electric, gas, water) heard
    around 912 MHz: id, kind, latest raw reading, times heard, last heard.
    Meter readings are other people's: they stay on screen and in memory only.
A row of chips shows what was detected (ENV, CO2, DLight, IMU, Compass, 433,
meters always; CO only when a MiCS gas sensor is plugged in): filled when present,
dim outline when not. Without a climate unit the compass and motion readout fill
the screen, with a note suggesting the ENV Pro and DLight Units.

The 433 page is reached with tab like the other units. Landing on it claims the
dongle and starts rtl_433 (through the shared rtlsdr module); tabbing on, or
quitting, stops it and releases the dongle. With no dongle the chip stays dim
and tab skips it, so the app is unchanged. Sensors not heard for 5 minutes are
marked stale, not removed. The meters page works the same way and shares the
dongle: tabbing from 433 to meters stops one listener and starts the other.

Headless preview (no i2c or iio needed):
    CP0_FAKE=min  tools/cp0-preview apps/sensors ...   # built-ins only
    CP0_FAKE=env  tools/cp0-preview apps/sensors ...   # + ENV Pro
    CP0_FAKE=co2  tools/cp0-preview apps/sensors ...   # + CO2L only
    CP0_FAKE=co   tools/cp0-preview apps/sensors ...   # + MiCS CO sensor only
    CP0_FAKE=full tools/cp0-preview apps/sensors ...   # + ENV Pro + CO2L + CO + DLight
    CP0_FAKE=light tools/cp0-preview apps/sensors ...  # + DLight only
    CP0_FAKE=env4 tools/cp0-preview apps/sensors ...   # + ENV IV (SHT40 + BMP280) only
    CP0_FAKE=units tools/cp0-preview apps/sensors ...  # + ENV IV and five other Units
Headless, the i2c/iio reads are skipped and fake data is drawn. On the device
the real detection and reads run.

At startup the app makes the Grove port live through cp0caps.grove_live() (the
safe sequence: never by writing grove_fun itself, see cp0caps' Grove notes),
probes every address groveunits knows on the Grove bus (cp0caps.grove_bus(): the
separate Grove bus if loaded, else i2c-1, minus the on-board chips), and names
each answer with groveunits.identify_all.

Keys:  tab = cycle the focused unit   r = re-zero the compass   esc = quit
       on the 433 and meters pages: up/down = pick one   enter = details   esc = back/quit
       on the more page: up/down = scroll
"""
import math
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# imu_read (BMI270 accel/gyro + BMM150 magnetometer) handles IIO discovery and
# the pitch/roll/heading math for this app and the compass app. On the device it
# is installed with the cp0 SDK; the repo SDK path is added for local previews.
_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import cp0
import cp0widgets as w
import imu_read

try:                                        # optional: the RTL-SDR front door
    import rtlsdr
    import meters                           # utility-meter listener (same dongle)
except Exception:  # noqa: BLE001 - no module, no radio pages; everything else works
    rtlsdr = meters = None

# cp0.HEADLESS is set by the preview harness and by `cp0-app test`, so fake data
# is used there. CP0_FAKE=min|env|full|light picks which units appear (default min).
FAKE_MODE = os.environ.get("CP0_FAKE")
USE_FAKE = cp0.HEADLESS or bool(FAKE_MODE)

# Grove I2C-1 addresses (BME688 / BH1750 / SCD41 / DFRobot MiCS-4514, default 0x75)
# live in the shared Unit table, so the gear app names the same Units.
import groveunits as gu  # noqa: E402
from groveunits import ENV_ADDR, LIGHT_ADDR, CO2_ADDR, CO_ADDRS  # noqa: E402,F401
CO_WARMUP = 30.0                            # s of heater warm-up before CO ppm is shown
POLL = 0.7                                  # ~1.4 Hz, gentle on the A53
EXTRA_POLL = 1.0                            # s between reads of the "more" Units (SGP30 wants ~1 Hz)
HOTPLUG = 3.0                               # s between cheap looks for Grove Units coming or going
HIST = 48                                   # temperature sparkline samples
UNIT_ROWS = 6                               # rows on the "more" page
READ_STALE = 20.0                           # s without a good read -> a Grove value shows "--"

CHIPS = (("env", "ENV"), ("co2", "CO2"), ("co", "CO"), ("light", "DLight"), ("units", "more"),
         ("imu", "IMU"), ("compass", "Compass"), ("air", "433"), ("meters", "meters"))
PRESENT_ONLY = ("co", "units")              # chips shown only when detected (keeps the row short)
GROVE_CHIPS = ("env", "co2", "co", "light", "units")
# identified Unit key -> the dashboard chip that draws it; anything else with a
# key goes on the "more" page
DASH = {"env": "env", "co2": "co2", "scd40": "co2", "co": "co", "light": "light"}
QUIET = ("meter_eeprom",)                   # identified, but part of another Unit's line
# Extra steps the dashboard (not one-shot CLI reads) takes for a Unit: the MQ
# heater runs while the app is open and goes off when it quits.
APP_START = {"mq": lambda bus, a: gu.mq_heat(bus, a, True)}
APP_STOP = {"mq": lambda bus, a: gu.mq_heat(bus, a, False)}
# Climate panel sources when there is no ENV Pro: (attr, value key, Unit keys by priority)
CLIMATE = (("temp", "temp_c", ("sht4x", "env3", "bme280", "bmp280", "qmp6988")),
           ("hum", "humidity_pct", ("sht4x", "env3", "bme280")),
           ("pres", "pressure_hpa", ("bme280", "bmp280", "qmp6988")))
# Fake "more" Units per CP0_FAKE mode: {addr: (key, values)}
_ENV4 = {0x44: ("sht4x", {"temp_c": 22.4, "humidity_pct": 41.0}),
         0x76: ("bmp280", {"temp_c": 22.9, "pressure_hpa": 1012.3})}
FAKE_UNITS = {
    "env4": _ENV4,
    "units": {**_ENV4,
              0x29: ("tof4m", {"distance_mm": 412}),
              0x5A: ("ncir2", {"object_c": 31.5, "ambient_c": 23.0}),
              0x40: ("ina226", {"bus_v": 5.012, "current_ma": 182.4, "shunt_mv": 18.24}),
              0x69: ("amg8833", {"min_c": 21.0, "max_c": 33.5, "mean_c": 24.1}),
              0x58: ("sgp30", {"eco2_ppm": 450, "tvoc_ppb": 12})},
}
RADIO = ("air", "meters")                   # pages that need the RTL-SDR dongle
STALE = 300                                 # s without a packet -> shown as stale
AIR_RETRY = 3.0                             # s between checks while the dongle is busy


def cardinal(deg):
    """8-point compass letter for a heading in degrees (N, NE, E, SE, ...).
    Used by cli.py's JSON `read`; the dial draws its own."""
    return w.CARDINALS[int((deg + 22.5) % 360 // 45)]


# ---------------------------------------------------------------- device I/O
# Device only (USE_FAKE is False). smbus2 and bme680 are imported lazily so a
# headless preview doesn't need them.
_GROVE_WAS = {}
GROVE_NOTE = []        # why the Grove port couldn't go live (cp0caps.grove_live), if it couldn't


def enable_grove():
    """Make the Grove port live (cp0caps.grove_live: 5 V on, then the Unit on
    the Grove bus by the safe sequence), remembering the mode it was in
    (disable_grove puts that back). -> the Grove bus number."""
    import cp0caps
    if not _GROVE_WAS:
        _GROVE_WAS["mode"] = cp0caps.grove_mode()
    del GROVE_NOTE[:]
    if _GROVE_WAS["mode"] != "i2c":
        r = cp0caps.grove_live()
        if not r["ok"] and "nothing powered" not in r["note"]:
            GROVE_NOTE.append(r["note"])
    return cp0caps.grove_bus()


def disable_grove():
    """Put the port back in the mode enable_grove found it: live stays live
    (the gear app's choice), uart gets 5 V + UART back, anything else goes to
    the rest state (cp0caps.grove_idle: never leaves a Unit on i2c-1)."""
    import cp0caps
    was = _GROVE_WAS.get("mode")
    _GROVE_WAS.clear()
    if was == "i2c":
        return
    if was == "uart":
        cp0caps.grove_uart()
    else:
        cp0caps.grove_idle()


def _probe(bus, addr):
    try:
        bus.read_byte(addr)
        return True
    except Exception:  # noqa: BLE001  (OSError on a missing device)
        return False


# --- Grove Unit drivers: shared with the gear app and the agent's CLI -------
# (sdk/python/groveunits.py: the BH1750, BME688, SCD41 and MiCS-4514 readers,
# and the Unit table; adding a Unit is one entry there).
from groveunits import (read_lux as _read_lux, open_env as _open_env,  # noqa: E402
                        read_env as _read_env, scd4x_start as _scd4x_start,
                        read_scd4x as _read_scd4x, mics_wake as _mics_wake,
                        mics_red as _mics_red, mics_co_ppm as _mics_co_ppm)


# --- built-in IMU (BMI270) + compass (BMM150) over Linux IIO --------------
# The IIO reads and orientation math are in apps/sdk/python/imu_read.py. This
# app only reshapes the result to (pitch, roll, yaw, bearing). bearing is the
# magnetic heading (0 = N, clockwise); yaw copies it because there is no
# gyro-integrated yaw.
def _read_motion(imu):
    """(pitch, roll, yaw, bearing) in degrees from imu_read.Imu, or None if the
    IMU is absent or a read fails (the UI then shows placeholders)."""
    s = imu.read()
    if s is None:
        return None
    bearing = s["heading"] if s["heading"] is not None else 0.0
    return s["pitch"], s["roll"], bearing, bearing


# ---------------------------------------------------------------- readings
class Reader:
    """Detects units once, then polls them. In fake mode it serves fixed sample
    values; on the device it reads the real sensors."""

    def __init__(self):
        self.present = {"imu", "compass"}      # built-ins are always there
        self._bus = None
        self._env = None
        self._imu = None                       # shared imu_read.Imu (real mode)
        self._fake = USE_FAKE
        self._zero = 0.0                       # compass re-zero offset (bearing)
        # readings
        self.temp = self.hum = self.pres = self.lux = self.gas = self.co2 = None
        self.co = None                         # MiCS CO ppm (None while warming up)
        self._co_addr = None                   # MiCS I2C address once detected
        self._co_r0 = None                     # clean-air RED baseline (auto-zeroed)
        self._co_t0 = 0.0                      # when warm-up started
        self._ok = {}                          # unit -> time of its last good read
        self.pitch = self.roll = self.yaw = 0
        self.bearing = 63.0                    # raw bearing before re-zero
        self.hist = []
        self._busnum = None
        self.ids = {}                          # {addr: Unit key or None} from groveunits.identify_all
        self.extra = {}                        # "more" Units: {addr: key}
        self.extra_vals = {}                   # their latest readings: {addr: {value key: value}}
        self._extra_t = 0.0
        self.climate_src = None                # the "more" Unit feeding the climate panel, if any
        self._detect()
        self.poll()

    # -- detection
    def _detect(self):
        if self._fake:
            mode = FAKE_MODE or "min"
            if mode in ("env", "full"):
                self.present.add("env")
            if mode in ("co2", "full"):
                self.present.add("co2")
            if mode in ("co", "full"):
                self.present.add("co")
            if mode in ("full", "light"):
                self.present.add("light")
            for a, (key, vals) in FAKE_UNITS.get(mode, {}).items():
                self.ids[a], self.extra[a], self.extra_vals[a] = key, key, dict(vals)
            if self.extra:
                self.present.add("units")
            # seeded so the sample sparkline is the same every run
            random.seed(3)
            v = 24.6
            for _ in range(HIST):
                v += random.uniform(-0.15, 0.15)
                self.hist.append(v)
            return
        self._imu = imu_read.Imu()             # built-in IMU/compass over IIO
        self._imu.start()
        busnum = enable_grove()
        self._busnum = busnum
        try:
            from smbus2 import SMBus
            self._bus = SMBus(busnum)
        except Exception:  # noqa: BLE001
            self._bus = None
        self._detect_grove()

    def _grove_ids(self):
        """Probe every known Grove address (minus the board's own chips on
        i2c-1) and name what answers by its ID registers. Reads only."""
        skip = set()
        try:
            import cp0caps
            skip = cp0caps.skip_addrs(self._busnum)
        except Exception:  # noqa: BLE001
            pass
        found = {a for a in gu.known_addrs() if a not in skip and _probe(self._bus, a)}
        return gu.identify_all(self._bus, found)

    def _detect_grove(self):
        """(Re)detect the Grove Units; the built-ins stay. Units that left are
        dropped with their last readings. Every Unit is identified first; only
        then does anything get written to it (MiCS wake, SCD41 start, ...)."""
        if self._bus is not None:
            had_co, old_co_addr = "co" in self.present, self._co_addr
            self.close()
            for k in GROVE_CHIPS:
                self.present.discard(k)
            self._env, self._co_addr = None, None
            self.extra, self.extra_vals, self._extra_t = {}, {}, 0.0
            self.ids = self._grove_ids()
            for a, key in self.ids.items():
                dash = DASH.get(key)
                try:
                    if dash == "env" and self._env is None:
                        self._env = _open_env(self._bus, a)
                        self.present.add("env")
                    elif dash == "co2" and "co2" not in self.present:
                        _scd4x_start(self._bus)
                        self.present.add("co2")
                    elif dash == "co" and self._co_addr is None and a in CO_ADDRS:
                        _mics_wake(self._bus, a)          # identify() said MiCS, not a BMP280
                        self._co_addr = a
                        self.present.add("co")
                    elif dash == "light" and a == LIGHT_ADDR:
                        self.present.add("light")
                    elif dash is None and key not in QUIET:
                        self.extra[a] = key               # None = unidentified, listed as such
                        if key:
                            gu.start(self._bus, key, a)
                            if key in APP_START:
                                APP_START[key](self._bus, a)
                except Exception:  # noqa: BLE001
                    pass
            if self.extra:
                self.present.add("units")
            # A CO sensor that left, came back, or sits at another address is (or
            # may be) a different element: never carry the old warm-up/baseline.
            if not ("co" in self.present and had_co and self._co_addr == old_co_addr):
                self._reset_co()
            now = time.time()                  # fresh grace period for each unit's first read
            self._ok = {k: self._ok.get(k, now) if k in self.present else now
                        for k in ("env", "co2", "co", "light")}
        for k, attrs in (("env", ("temp", "hum", "pres", "gas")), ("co2", ("co2",)),
                         ("co", ("co",)), ("light", ("lux",))):
            if k not in self.present:
                for at in attrs:
                    if k != "env" or "co2" not in self.present or at in ("pres", "gas"):
                        setattr(self, at, None)
        self.climate_src = None

    def close(self):
        """Undo the dashboard-only steps (the MQ heater off). Safe to repeat."""
        if self._fake or self._bus is None:
            return
        for a, key in self.extra.items():
            if key in APP_STOP:
                try:
                    APP_STOP[key](self._bus, a)
                except Exception:  # noqa: BLE001
                    pass

    @staticmethod
    def _sig(keys):
        return {DASH.get(k, k) for k in keys if k and k != "unknown" and k not in QUIET}

    def _reset_co(self):
        """Forget the MiCS warm-up timer, clean-air baseline and reading."""
        self.co, self._co_r0, self._co_t0 = None, None, 0.0

    @property
    def co_warming(self):
        if "co" not in self.present:
            return False
        return self._co_r0 is None or time.time() - self._co_t0 < CO_WARMUP

    def co_text(self):
        """'warm' while the heater stabilises, '--' with no current reading."""
        if self.co is not None:
            return "%d ppm" % round(self.co)
        return "warm" if self.co_warming else "--"

    def _expire(self, now):
        """Grove values with no good read for READ_STALE seconds become None
        ("--"), so a unit that stopped answering doesn't show old numbers as
        current."""
        if self._fake:
            return
        for k, attrs in (("env", ("temp", "hum", "pres", "gas")), ("co2", ("co2",)),
                         ("co", ("co",)), ("light", ("lux",))):
            if k in self.present and now - self._ok.get(k, now) > READ_STALE:
                for at in attrs:
                    # temp/hum are shared by ENV and CO2L: only clear them when
                    # the unit supplying them is the stale one
                    if at in ("temp", "hum") and k == "env" and "co2" in self.present \
                            and now - self._ok.get("co2", now) <= READ_STALE:
                        continue
                    setattr(self, at, None)
            if k == "co2" and k in self.present and "env" not in self.present \
                    and now - self._ok.get(k, now) > READ_STALE:
                self.temp = self.hum = None

    def hotplug(self):
        """The cheap Grove look (known addresses only, via cp0caps.grove_poll,
        which identifies shared addresses too): True if a Unit came or went,
        after re-detecting them."""
        if self._fake or self._bus is None:
            return False
        try:
            import cp0caps
            seen = self._sig(u["key"] for u in cp0caps.units_for(cp0caps.grove_poll()))
        except Exception:  # noqa: BLE001
            return False
        if seen == self._sig(self.ids.values()):
            return False
        self._detect_grove()
        return True

    def unit_rows(self):
        """[(name, values text)] for the "more" page, board names included
        (an ENV IV's two chips read "ENV IV: SHT40", "ENV IV: BMP280")."""
        combos = gu.combo_names(self.ids)
        rows = []
        for a in sorted(self.extra):
            key = self.extra[a]
            e = gu.entry(key) if key else None
            name = e["unit"] if e else "unknown 0x%02x" % a
            if a in combos:
                name = "%s: %s" % (combos[a], name)
            vals = self.extra_vals.get(a, {})
            if not e or not e["reader"]:
                text = "detected, no reader yet"
            elif "error" in vals:
                text = "read error"
            else:
                text = "  ".join("%s %s" % lv if lv[0] else lv[1] for lv in gu.format_values(vals)) or "--"
            rows.append((name, text))
        return rows

    def unit_short(self, a):
        """The values of Unit `a` without labels, for a row too narrow for them."""
        return "  ".join(v for _l, v in gu.format_values(self.extra_vals.get(a, {})))

    # -- re-zero the compass to "here is north"
    def rezero(self):
        self._zero = self.bearing

    @property
    def heading(self):
        return (self.bearing - self._zero) % 360.0

    # -- poll all present units
    def poll(self):
        if self._fake:
            self._poll_fake()
        else:
            self._poll_real()
            self._poll_extras()
        self._climate_from_extras()

    def _poll_extras(self):
        now = time.time()
        if self._bus is None or not self.extra or now - self._extra_t < EXTRA_POLL:
            return
        self._extra_t = now
        for a, key in self.extra.items():
            if key:
                v = gu.read(self._bus, key, a)
                if v:
                    self.extra_vals[a] = v

    def _climate_from_extras(self):
        """No ENV Pro: fill temp / humidity / pressure from an SHT4x, SHT3x,
        BME280, BMP280 or QMP6988 on the "more" page (they beat the CO2L's
        self-heated temperature)."""
        if "env" in self.present or not self.extra:
            return
        by_key = {}
        for a, key in self.extra.items():
            by_key.setdefault(key, self.extra_vals.get(a, {}))
        src = None
        for attr, vk, keys in CLIMATE:
            for k in keys:
                v = by_key.get(k, {}).get(vk)
                if v is not None:
                    if attr == "temp":
                        if not self._fake:            # fake mode keeps its seeded sparkline
                            self.hist.append(v)
                            del self.hist[:-HIST]
                        src = gu.entry(k)["unit"]
                    setattr(self, attr, v)
                    break
        if src:
            self.climate_src = src

    def _poll_fake(self):
        # Fixed values so preview screenshots are deterministic.
        if "env" in self.present:
            self.temp, self.hum, self.pres, self.gas = 24.6, 31.0, 1010.0, 84000.0
        if "co2" in self.present:
            self.co2 = 812
            if "env" not in self.present:
                self.temp, self.hum = 23.9, 34.0
        if "co" in self.present:
            self.co = 4.0
        if "light" in self.present:
            self.lux = 312.0
        self.pitch, self.roll, self.yaw = 3, -11, 63
        self.bearing = 63.0

    def _poll_real(self):
        if "env" in self.present and self._env is not None:
            try:
                r = _read_env(self._env)
                if r:
                    self.temp, self.hum, self.pres = r[:3]
                    if r[3] is not None:
                        self.gas = r[3]
                    self.hist.append(self.temp)
                    del self.hist[:-HIST]
                    self._ok["env"] = time.time()
            except Exception:  # noqa: BLE001
                pass
        if "co2" in self.present and self._bus is not None:
            try:
                r = _read_scd4x(self._bus)
                if r is not None:
                    self._ok["co2"] = time.time()
                    self.co2 = int(round(r[0]))
                    if "env" not in self.present and not self.climate_src:   # CO2L supplies temp/humidity too
                        self.temp, self.hum = r[1], r[2]
                        self.hist.append(self.temp)
                        del self.hist[:-HIST]
            except Exception:  # noqa: BLE001
                pass
        if "co" in self.present and self._bus is not None and self._co_addr is not None:
            try:
                red = _mics_red(self._bus, self._co_addr)
                if red > 0:
                    now = time.time()
                    self._ok["co"] = now
                    if self._co_t0 == 0.0:
                        self._co_t0 = now
                    if now - self._co_t0 < CO_WARMUP:     # track the clean-air baseline
                        self._co_r0 = red                 # while the heater stabilises
                    elif self._co_r0:
                        self.co = _mics_co_ppm(red / self._co_r0)
            except Exception:  # noqa: BLE001
                pass
        if "light" in self.present and self._bus is not None:
            try:
                self.lux = _read_lux(self._bus)
                self._ok["light"] = time.time()
            except Exception:  # noqa: BLE001
                pass
        self._expire(time.time())
        m = _read_motion(self._imu) if self._imu is not None else None
        if m:
            self.pitch, self.roll, self.yaw, self.bearing = (
                int(round(m[0])), int(round(m[1])), int(round(m[2])), m[3])


# ---------------------------------------------------------------- 433 MHz
# Wireless sensors heard by the RTL-SDR dongle (rtlsdr.Sensors = rtl_433). The
# dongle serves one program at a time, so it is only held while the 433 page is
# showing: open() claims it and starts listening, close() stops and releases.
# Developed on the module's FAKE data; the real claim/start/stop path here has
# not been run on hardware.
AIR_ERRORS = {"busy": "dongle busy: another program has it",
              "absent": "no rtl-sdr dongle. plug it in.",
              "permission": "can't open the dongle (udev rule missing)",
              "driver": "wrong rtl-sdr driver (pll not locked)",
              "stopped": "rtl_433 stopped"}


def air_present():
    """True if the dongle is plugged in (sysfs only, never opens it)."""
    if rtlsdr is None:
        return False
    try:
        return bool(rtlsdr.status()["present"])
    except Exception:  # noqa: BLE001
        return False


def age_text(secs):
    secs = max(0, int(secs))
    if secs < 60:
        return "%ds" % secs
    if secs < 3600:
        return "%dm" % (secs // 60)
    return "%dh" % (secs // 3600)


class Air:
    """A radio page's state: the running rtlsdr.Sensors (or why there is none),
    which sensor is selected, and whether its detail view is open. `make`
    builds the listener: rtlsdr.Sensors for 433, meters.Meters for meters."""

    def __init__(self, make=None, what="433 sensors", freq="433.92 MHz"):
        self.make = make
        self.what, self.freq = what, freq
        self.sensors = None                    # rtlsdr.Sensors while listening
        self.why = ""                          # why we are not listening
        self.failed = False                    # rtl_433 died: no automatic retry
        self.open_ = False
        self.sel = None                        # (name, id) of the selected sensor
        self.detail = False
        self._next_try = 0.0

    def open(self):
        self.open_, self.failed, self.why = True, False, ""
        self._try()

    def _try(self):
        """Claim the dongle and start listening, or record why not. Never
        spawns while the dongle is absent or somebody else has it."""
        self._next_try = time.time() + AIR_RETRY
        try:
            st = rtlsdr.status(tools=("rtl_433",))
            if not st["present"] or st["busy"]:
                self.why = st["hint"].lower()
                return
            if "rtl_433" in st.get("missing_tools", ()):
                self.why = "rtl_433 is not installed"
                return
            who = rtlsdr.claim("sensors")
            if who:
                self.why = "dongle busy: %s is using it" % who
                return
            self.sensors = (self.make or rtlsdr.Sensors)()
            self.sensors.start()
            self.why = ""
        except Exception:  # noqa: BLE001 - the page must never take the app down
            self.close()
            self.open_, self.failed, self.why = True, True, "rtl-sdr error"

    def close(self):
        """Stop rtl_433 and give the dongle back. Safe to call at any time."""
        if self.sensors is not None:
            try:
                self.sensors.stop()
            except Exception:  # noqa: BLE001
                pass
            self.sensors = None
            try:
                rtlsdr.kill_all()
                rtlsdr.release()
            except Exception:  # noqa: BLE001
                pass
        self.open_ = self.detail = False

    def tick(self, now):
        """Call regularly while the page shows: notices rtl_433 dying, and
        starts listening once a busy dongle becomes free."""
        if not self.open_:
            return
        if self.sensors is not None and self.sensors.error:
            err = self.sensors.error
            self.close()
            self.open_, self.failed = True, True
            self.why = AIR_ERRORS.get(err, AIR_ERRORS["stopped"])
        elif self.sensors is None and not self.failed and now >= self._next_try:
            self._try()

    def devices(self):
        if self.sensors is None:
            return []
        return [d for d in self.sensors.devices() if "last" in d]

    @staticmethod
    def key(d):
        return d.get("key") or (d["name"], d["id"])

    def index(self, devs):
        """Index of the selected sensor in devs (first one if it is not set)."""
        for i, d in enumerate(devs):
            if self.key(d) == self.sel:
                return i
        return 0

    def move(self, step):
        devs = self.devices()
        if devs:
            d = devs[max(0, min(len(devs) - 1, self.index(devs) + step))]
            self.sel = self.key(d)

    def selected(self):
        devs = self.devices()
        return devs[self.index(devs)] if devs else None


# ---------------------------------------------------------------- drawing
# Chips, compass, sparkline and centred text come from cp0widgets. The large
# temperature and the lux bar are drawn here because their layout is specific
# to this screen.
W = cp0.W


def draw(app, r, focus_key, air=None, has_air=False, scroll=0):
    """air = the radio page being shown (433 or meters), if focus is on one.
    scroll = first row of the "more" page."""
    app.clear()
    if focus_key in RADIO and air is not None:
        return _draw_air(app, r, air, focus_key)
    n = len(r.present - {"units"}) + len(r.extra)
    app.title("sensors", right="%d units" % n)
    _draw_chips(app, r, focus_key, has_air)
    if focus_key == "units":
        return _draw_units(app, r, scroll)
    if "env" in r.present or "co2" in r.present or r.climate_src:
        _draw_climate(app, r)
        w.compass(app, 258, 92, 34, r.heading, show_heading=True)
    else:
        _draw_motion_hero(app, r)
    app.hint("tab unit · r rezero · ? · esc quit")


def _draw_units(app, r, scroll):
    """The "more" page: one row per extra Unit, name left, readings right."""
    rows = r.unit_rows()
    addrs = sorted(r.extra)
    for i, (name, text) in enumerate(rows[scroll:scroll + UNIT_ROWS]):
        y = 46 + 17 * i
        name = _fit(app, name, 124, 13)
        app.text(8, y, name, size=13)
        room = W - 24 - app.text_width(name, 13)
        if app.text_width(text, 11) > room:
            text = r.unit_short(addrs[scroll + i]) or text
        app.text(W - 8, y + 2, _fit(app, text, room, 11), size=11, color=cp0.MID, align="right")
    more = len(rows) > UNIT_ROWS
    app.hint(("up/down scroll · " if more else "") + "tab unit · ? · esc quit")


def _draw_chips(app, r, focus_key, has_air):
    items = []
    for key, lab in CHIPS:
        if key in PRESENT_ONLY and key not in r.present:
            continue                                     # don't clutter the row with absent gas units
        present = has_air if key in RADIO else key in r.present
        items.append((lab, present, key == focus_key))
    # Shrink the gap so a full row (up to 8 chips with a CO sensor) still fits 320px.
    x0, n = 5, len(items)
    pills = sum(app.text_width(it[0], 11) + 10 for it in items)
    gap = min(5, max(2, (W - x0 - 4 - pills) // max(1, n - 1))) if n > 1 else 5
    w.chips(app, items, x=x0, gap=gap)


def _fit(app, s, width, size):
    """s cut down to fit `width` pixels at this text size."""
    while s and app.text_width(s, size) > width:
        s = s[:-1]
    return s


def _draw_air(app, r, air, focus_key="air"):
    devs = air.devices()
    now = time.time()
    is_meters = focus_key == "meters"
    if air.detail and devs:
        d = devs[air.index(devs)]
        return _draw_meter_detail(app, d, now) if is_meters else _draw_air_detail(app, d, now)
    app.title("sensors", right="%d heard" % len(devs) if devs else air.freq)
    _draw_chips(app, r, focus_key, True)
    if not devs:
        if air.sensors is None:                # no dongle / busy / rtl_433 died
            w.ctext(app, W // 2, 82, air.what + " unavailable", size=13, color=cp0.MID)
            for i, ln in enumerate(app.wrap(air.why or "rtl-sdr not ready", W - 24, 11)[:2]):
                w.ctext(app, W // 2, 104 + 14 * i, ln, size=11, color=cp0.DIM)
        else:
            w.ctext(app, W // 2, 82, "listening on %s..." % air.freq, size=13, color=cp0.MID)
            w.ctext(app, W // 2, 104, "meters hop channels: give it minutes" if is_meters
                    else "sensors report every 30-60 s", size=11, color=cp0.DIM)
        app.hint("tab unit · ? help · esc quit")
        return
    rows = []
    for d in devs if not is_meters else ():
        ago = now - d["last"]
        stale = ago >= STALE
        right = " ".join(d.get("reading", "").split())
        right = (right + "  " if right else "") + ("stale " if stale else "") + age_text(ago)
        left = d["name"] + (" " + d["id"] if d["id"] else "")
        left = _fit(app, left, W - 36 - app.text_width(right, 11), 13)
        rows.append((left, right, cp0.DIM if stale else cp0.MID))
    for d in devs if is_meters else ():        # id, kind | reading, times heard, last heard
        ago = now - d["last"]
        right = "%d  %dx  %s" % (d["reading"], d["count"], age_text(ago))
        left = _fit(app, "%s %s" % (d["id"], d["kind"]),
                    W - 36 - app.text_width(right, 11), 13)
        rows.append((left, right, cp0.DIM if ago >= STALE else cp0.MID))
    app.list(rows, air.index(devs), y=46, row_h=17, size=13)
    app.hint("enter detail · tab · ? · esc quit")


def _draw_air_detail(app, d, now):
    """Every field of the sensor's latest packet, two columns."""
    ago = now - d["last"]
    app.title(_fit(app, d["name"], 190, 15),
              right=("stale " if ago >= STALE else "") + age_text(ago) + " ago")
    n = d.get("count", 0)
    head = ("id %s · " % d["id"] if d["id"] else "") + "%d packet%s" % (n, "" if n == 1 else "s")
    app.text(8, 28, head, size=11, color=cp0.MID)
    raw = d.get("raw") or {}
    cells = [(str(k), _value(v)) for k, v in raw.items() if k not in ("model", "id")]
    room = 14                                  # 7 rows x 2 columns
    more = len(cells) - room
    if more > 0:
        cells = cells[:room - 1]
    for i, (k, v) in enumerate(cells):
        x, y = 8 + 156 * (i % 2), 46 + 15 * (i // 2)
        k = _fit(app, k, 148 - app.text_width(" " + v, 11), 11)
        app.text(x, y, k, size=11, color=cp0.DIM)
        app.text(x + app.text_width(k + " ", 11), y, _fit(app, v, 140, 11), size=11)
    if more > 0:
        app.text(164, 46 + 15 * 6, "+%d more fields" % (more + 1), size=11, color=cp0.DIM)
    app.hint("esc back · tab unit")


def _signed(n):
    return "no change" if n == 0 else "%+d" % n


def _draw_meter_detail(app, d, now):
    """One meter: each message type's latest reading and its change since the
    first one heard, then the tamper / leak flags of the latest packet. The
    counters have no unit the decoder can vouch for, so none is shown."""
    ago = now - d["last"]
    app.title(_fit(app, "%s %s" % (d["kind"], d["id"]), 210, 15),
              right=("stale " if ago >= STALE else "") + age_text(ago) + " ago")
    n = d.get("count", 0)
    head = "heard %d time%s in %s" % (n, "" if n == 1 else "s", age_text(now - d["first"]))
    if d.get("code") is not None:
        head += " · ert type %d" % d["code"]
    app.text(8, 28, head, size=11, color=cp0.MID)
    y = 46
    for name, (first, latest) in list(d["tracks"].items())[:2]:
        app.text(8, y, name, size=11, color=cp0.DIM)
        app.text(64, y - 2, "%d" % latest, size=13)
        app.text(64 + app.text_width("%d  " % latest, 13), y, "raw count", size=11,
                 color=cp0.DIM)
        app.text(W - 8, y, _signed(latest - first), size=11, color=cp0.MID, align="right")
        y += 17
    app.text(8, y, "change is since first heard. unit depends on the meter.", size=11,
             color=cp0.DIM)
    y += 17
    col = 0                                    # short flags two to a row, long ones alone
    for k, v in ((str(k), _value(v)) for k, v in d.get("flags", ())):
        wide = app.text_width(k + " " + v, 11) > 148
        if wide and col:
            col, y = 0, y + 15
        if y > 136:
            break
        k = _fit(app, k, 150, 11)
        x = 8 + 156 * col
        app.text(x, y, k, size=11, color=cp0.DIM)
        app.text(x + app.text_width(k + " ", 11), y,
                 _fit(app, v, (W - 16 if wide else 148) - app.text_width(k + " ", 11), 11), size=11)
        col = 0 if wide or col else 1
        if not col:
            y += 15
    app.hint("esc back · tab unit")


def _value(v):
    if isinstance(v, float):
        return "%g" % round(v, 3)
    return str(v)


def _draw_climate(app, r):
    # large temperature on the left
    temp = "--.-" if r.temp is None else "%.1f" % r.temp
    w.big_number(app, 8, 44, temp, unit="C",
                 label="temperature" if not r.climate_src or "env" in r.present
                 else _fit(app, "temp " + r.climate_src, 106, 11))
    w.sparkline(app, r.hist, 120, 50, 72, 22, grid=True)   # box top y=50 -> baseline at 72
    # humidity, then pressure (ENV Pro) and CO2 (CO2L) in the remaining columns
    app.text(8, 100, "humidity", size=11, color=cp0.DIM)
    app.text(8, 114, "--" if r.hum is None else "%d %%" % round(r.hum), size=15)
    extras = []
    if "env" in r.present or r.pres is not None:
        extras.append(("pressure", "--" if r.pres is None else "%d hPa" % round(r.pres)))
    if "co2" in r.present:
        extras.append(("CO2", "--" if r.co2 is None else "%d ppm" % r.co2))
    if "co" in r.present:
        extras.append(("CO", r.co_text()))
    if extras:                                   # fit 1-3 columns between x=100 and the edge
        step = min(96, (W - 8 - 100) // len(extras))
        for i, (lab, val) in enumerate(extras):
            x = 100 + step * i
            app.text(x, 100, lab, size=11, color=cp0.DIM)
            app.text(x, 114, val, size=15)
    # gas resistance (ENV Pro only), under the sparkline; "--" while heater warms
    if "env" in r.present:
        gas = "--" if r.gas is None else "%.0f kohm" % (r.gas / 1000.0)
        app.text(120, 82, "gas " + gas, size=11, color=cp0.DIM)
    if "light" in r.present:
        _draw_lux(app, r, 8, 134)


def _draw_lux(app, r, x, y):
    """The light bar: 'light', a log-scale bar (0..1000+ lux), the value."""
    app.text(x, y, "light", size=11, color=cp0.DIM)
    bx, bw = x + 42, 108
    app.rect(bx, y - 1, bw, 9, color=cp0.DIM)
    lux = r.lux or 0.0
    frac = max(0.0, min(1.0, math.log10(lux + 1) / math.log10(1001)))
    if frac > 0:
        app.rect(bx + 1, y, max(1, int((bw - 2) * frac)), 7, fill=cp0.WHITE)
    app.text(bx + bw + 6, y, "--" if r.lux is None else "%d lux" % round(lux),
             size=11, color=cp0.DIM)


def _draw_motion_hero(app, r):
    # built-ins only: compass on the left, motion on the right
    w.compass(app, 92, 93, 32, r.heading, show_heading=False)  # clear of the chip row
    app.text(182, 48, "motion", size=11, color=cp0.DIM)
    app.text(182, 66, "pitch  %+d" % r.pitch, size=15)
    app.text(182, 88, "roll   %+d" % r.roll, size=15)
    app.text(182, 110, "yaw    %d" % r.yaw, size=15)
    if "co" in r.present:                      # CO sensor without a climate unit
        app.text(182, 130, "CO %s" % r.co_text(),
                 size=13, color=cp0.DIM)
    if "light" in r.present:                   # DLight without the ENV Pro
        _draw_lux(app, r, 60, 140)
    else:
        w.ctext(app, W // 2, 149, "plug in ENV Pro / DLight for climate + lux",
                size=11, color=cp0.DIM)


ABOUT = (
    "sensors is a dashboard that adapts to what is plugged in: the built-in "
    "compass and motion readout, the ENV Pro (climate + gas), CO2L (true CO2), "
    "a MiCS CO sensor (approximate, not life-safety) and the DLight Unit on the "
    "Grove port (use the splitter to run several at once), and with an RTL-SDR "
    "dongle a 433 page (wireless sensors heard nearby) and a meters page "
    "(utility meters around 912 MHz).\n\n"
    "Other Grove, Qwiic and STEMMA I2C sensors (ENV II/III/IV, ToF, NCIR, "
    "TVOC, INA219/226 and more) appear on the more page with their readings. "
    "Parts sharing an address are told apart by their chip ID before anything "
    "is written to them.\n\n"
    "The chips on top show what was detected: filled when present, dim when "
    "not. Landing on a radio page claims the dongle; tabbing on frees it. "
    "Sensors not heard for 5 minutes are marked stale. Meter readings are "
    "other people's and are never saved."
)
KEYS_MAIN = [("tab", "next unit or page"), ("r", "re-zero the compass")]
KEYS_AIR = [("tab", "next unit or page"), ("up/down", "pick a device"),
            ("enter", "details (esc closes them)")]
KEYS_UNITS = [("up/down", "scroll"), ("tab", "next unit or page")]


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("sensors", fps=10)
    pages = {"air": Air()}                          # radio pages; one holds the dongle
    if meters is not None:
        pages["meters"] = Air(meters.Meters, "meters", meters.FREQ_LABEL)
    reader = None
    try:
        reader = Reader()
        has_air = air_present()                     # dongle plugged in (never opens it)
        order = [k for k, _ in CHIPS if k in reader.present or (k in pages and has_air)]
        focus_key = None                            # no chip highlighted at first
        scroll = 0                                  # first row of the "more" page
        last_poll = last_plug = time.time()
        need_draw = True
        while app.running:
            for k in app.keys(0.1):
                air = pages.get(focus_key)          # the radio page showing, if any
                on_air = air is not None
                if k.name in ("?", "help"):
                    app.message(ABOUT, title="sensors  help",
                                keys=KEYS_AIR if on_air else (KEYS_UNITS if focus_key == "units"
                                                              else KEYS_MAIN))
                    need_draw = True
                elif focus_key == "units" and k.name in ("up", "down"):
                    top = max(0, len(reader.extra) - UNIT_ROWS)
                    scroll = max(0, min(top, scroll + (-1 if k.name == "up" else 1)))
                    need_draw = True
                elif k.name == "tab":
                    # the dongle can be plugged in or pulled while the app runs
                    has_air = air_present()
                    order = [c for c, _ in CHIPS
                             if c in reader.present or (c in pages and has_air)]
                    if order:
                        i = order.index(focus_key) if focus_key in order else -1
                        focus_key = order[(i + 1) % len(order)]
                    # Leaving a radio page stops its listener and frees the dongle;
                    # landing on one starts its own. Only here, once per tab press
                    # (rtlsdr.spawn waits out the settle gap between the two).
                    if on_air and pages.get(focus_key) is not air:
                        air.close()
                    if focus_key in pages and pages[focus_key] is not air:
                        pages[focus_key].open()
                    need_draw = True
                elif on_air and air.detail and k.name in ("esc", "enter"):
                    air.detail = False
                    need_draw = True
                elif on_air and k.name in ("up", "down"):
                    air.move(-1 if k.name == "up" else 1)
                    need_draw = True
                elif on_air and k.name == "enter":
                    d = air.selected()
                    if d:
                        air.sel, air.detail = air.key(d), True
                        need_draw = True
                elif k.name == "r" and not on_air:
                    reader.rezero()
                    need_draw = True
            # esc closes the detail view first; everywhere else it quits
            air = pages.get(focus_key)
            app.esc_quits = not (air is not None and air.detail)
            now = time.time()
            if now - last_plug >= HOTPLUG:               # a Grove Unit plugged in or out
                last_plug = now
                if reader.hotplug():
                    order = [c for c, _ in CHIPS if c in reader.present or (c in pages and has_air)]
                    if focus_key not in order and focus_key not in pages:
                        focus_key = None
                    need_draw = True
            if now - last_poll >= POLL:
                reader.poll()
                if air is not None:
                    air.tick(now)
                last_poll = now
                need_draw = True
            if need_draw and app.running:
                scroll = min(scroll, max(0, len(reader.extra) - UNIT_ROWS))
                draw(app, reader, focus_key, air, has_air, scroll)
                app.show()
                need_draw = False
    finally:
        for p in pages.values():
            p.close()
        if reader is not None:
            reader.close()                          # MQ heater off
        if not USE_FAKE:
            disable_grove()


if __name__ == "__main__":
    main()
