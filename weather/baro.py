"""weather · the local barometer: the ENV Pro Unit's BME688 on the Grove port.

    b = Baro(); b.start()        # turns the Grove mux to I2C, opens 0x77 if there
    b.poll()                     # call often; reads once a minute
    b.line()                     # "1012 hPa, falling slowly" or None (no sensor)
    b.stop()                     # puts the Grove mux and 5 V back as they were

Grove I2C needs the GPIO4 mux high (grove_fun) and the port's 5 V rail on
(grove_5v_out), as in the sensors app. Both are switched on at start and
restored on stop, so a Grove UART unit (GPS, Unit IR) is only cut off while
weather is open. Nothing is found -> present is False and nothing is shown.

Trend: the 3-hour pressure tendency, in the words of the UK Met Office's
shipping forecast (change over 3 h: steady < 0.1 hPa, slowly 0.1-1.5, plain
1.6-3.5, quickly 3.6-6.0, very rapidly > 6.0). Readings are kept every 10 min
in ~/.cache/cp0/weather/baro.json (last 24 h) so the trend survives a restart.
With less than 2.5 h of readings the line says "trend in Nh".

FAKE (headless previews): a fixed sample falling slowly, nothing touched.
"""
import json
import os
import time

import cp0

FAKE = (os.environ.get("CP0_FAKE") == "1"
        or (cp0.HEADLESS and os.environ.get("CP0_REAL") != "1"))

ADDR = 0x77                         # ENV Pro (BME688), secondary address
LEDS = ("/sys/class/leds/grove_fun/brightness", "/sys/class/leds/grove_5v_out/brightness")
HIST = os.path.expanduser("~/.cache/cp0/weather/baro.json")
READ_S = 60                         # read the sensor this often
KEEP_S = 600                        # store a reading this often
SPAN_S = 3 * 3600                   # tendency window
KEEP_H = 24


def _led(path, value=None):
    try:
        if value is None:
            with open(path) as f:
                return f.read().strip()
        with open(path, "w") as f:
            f.write("%s\n" % value)
    except OSError:
        return None
    return None


def tendency(hist, now):
    """(change in hPa over ~3 h, words) from [(t, hPa)], or (None, why)."""
    if not hist:
        return None, ""
    t_new, p_new = hist[-1]
    old = [(t, p) for t, p in hist if t_new - t >= SPAN_S - 1800]
    if not old:
        have = (t_new - hist[0][0]) / 3600.0
        return None, "trend in %dh" % max(1, round(3 - have))
    t_old, p_old = min(old, key=lambda tp: abs((t_new - tp[0]) - SPAN_S))
    d = (p_new - p_old) * SPAN_S / max(1.0, t_new - t_old)
    a = abs(d)
    if a < 0.1:
        return d, "steady"
    way = "rising" if d > 0 else "falling"
    if a <= 1.5:
        return d, way + " slowly"
    if a <= 3.5:
        return d, way
    if a <= 6.0:
        return d, way + " quickly"
    return d, way + " very rapidly"


class Baro:
    def __init__(self):
        self.present = False
        self.hpa = None
        self.hist = []              # [(t, hPa)] kept every KEEP_S
        self._sensor = None
        self._prior = None
        self._last_read = 0.0

    def start(self):
        if FAKE:
            now = time.time()
            self.present, self.hpa = True, 1012.4
            self.hist = [(now - 3 * 3600, 1013.6), (now, 1012.4)]
            return
        self._prior = [_led(p) for p in LEDS]
        for p in LEDS:
            _led(p, 1)
        try:
            import bme680
            s = bme680.BME680(bme680.I2C_ADDR_SECONDARY)
            s.set_pressure_oversample(bme680.OS_4X)
            s.set_temperature_oversample(bme680.OS_2X)
            s.set_filter(bme680.FILTER_SIZE_3)
            s.set_gas_status(bme680.DISABLE_GAS_MEAS)   # no heater: pressure only
            self._sensor = s
            self.present = True
        except Exception:  # noqa: BLE001 - no unit, no smbus, no bme680 lib
            self._sensor = None
            self._restore()
            return
        self._load()
        self.poll(force=True)

    def _restore(self):
        if self._prior is None:
            return
        for p, v in zip(LEDS, self._prior):
            if v is not None:
                _led(p, v)
        self._prior = None

    def stop(self):
        self._sensor = None
        self._restore()

    def _load(self):
        try:
            with open(HIST) as f:
                h = json.load(f)
            cut = time.time() - KEEP_H * 3600
            self.hist = [(float(t), float(p)) for t, p in h if float(t) >= cut]
        except (OSError, ValueError, TypeError):
            self.hist = []

    def _save(self):
        try:
            os.makedirs(os.path.dirname(HIST), exist_ok=True)
            tmp = HIST + ".tmp"
            with open(tmp, "w") as f:
                json.dump([[round(t), round(p, 2)] for t, p in self.hist], f)
            os.replace(tmp, HIST)
        except OSError:
            pass

    def poll(self, force=False):
        """Read once a minute; store a reading every 10 min. Returns True when
        the value changed."""
        if FAKE or self._sensor is None:
            return False
        now = time.time()
        if not force and now - self._last_read < READ_S:
            return False
        self._last_read = now
        try:
            if not self._sensor.get_sensor_data():
                return False
            p = float(self._sensor.data.pressure)
        except Exception:  # noqa: BLE001 - unplugged mid-run
            return False
        changed = self.hpa is None or round(p) != round(self.hpa)
        self.hpa = p
        if not self.hist or now - self.hist[-1][0] >= KEEP_S:
            self.hist.append((now, p))
            cut = now - KEEP_H * 3600
            self.hist = [(t, v) for t, v in self.hist if t >= cut]
            self._save()
            changed = True
        return changed

    def line(self):
        """'1012 hPa, falling slowly' (local pressure + 3 h trend), or None."""
        if not self.present or self.hpa is None:
            return None
        now = time.time()
        series = [tp for tp in self.hist if tp[0] < now - 1] + [(now, self.hpa)]
        _d, words = tendency(series, now)
        return "%d hPa%s" % (round(self.hpa), (", " + words) if words else "")
