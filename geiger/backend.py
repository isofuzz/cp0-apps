"""backend.py: the Geiger-counter reader, hardware behind one small class.

The hardware is the MTools "CardputerZero Geiger Counter Module": a glass GM tube
(M4011 or J305) on the Zero's 14-pin EXT (Cap) bus. Each ionising event is one
digital pulse on a GPIO line; counting pulses over a 60 s window gives CPM, and
CPM x a tube factor gives an estimated dose in uSv/h.

Two readers behind the same tiny API (start / tick / sample / close + cpm/usv_h):

  * _GpioSource  real falling-edge counter on /dev/gpiochip* via libgpiod. Marked
                 BEST-EFFORT / UNVERIFIED: the pin and the module's pulse shape
                 are not published by MTools; the defaults below follow the only
                 public source (the Kasiin companion app) and are overridable with
                 cp0.setting(...) so they can be corrected on-device.
  * _GmcSource   a GQ GMC-300/320/500/600 Geiger counter on USB serial (CH340,
                 1a86:7523). Polls <GETCPM>> once a second. UNTESTED ON HARDWARE.
  * _RadiaCodeSource  a RadiaCode 101/102/103 scintillator on USB (0483:f123),
                 or BLE, through the optional `radiacode` pip package. Uses the
                 device's own count rate and dose rate. UNTESTED ON HARDWARE.
  * _FakeSource  Poisson background (~15-30 CPM) with occasional spikes. Selected
                 automatically when headless (cp0-app test / cp0-preview) or when
                 the chosen source can't be opened, so the app previews with no
                 hardware.

Which source: GEIGER_SOURCE = gpio | gmc | radiacode forces one. Unset (auto):
a RadiaCode on USB, else a CH340 that answers <GETVER>> with "GMC", else the
GPIO cap. The serial and USB counters report a rate, not pulses, so the clicks
for them are synthesized (Poisson at the reported rate), and the shown CPM /
dose are the device's own figures (GMC dose = its CPM x the tube factor).

GQ GMC protocol (sources: GQ-RFC1201 for the GMC-300/320 and GQ-RFC1801 for
the GMC-500/600/800, both on gqelectronicsllc.com/download/):
  * <GETVER>>     ASCII model + firmware, e.g. "GMC-300Re 4.20" (14 bytes on
                  the 300/320; the 500+/600+ send a byte or so more)
  * <GETCPM>>     CPM, big-endian: 2 bytes (16 bit) on the GMC-300/320, 4 bytes
                  (32 bit) on the GMC-500/600/800
  * <HEARTBEAT0>> stops the once-a-second push if something left it on
  * baud         115200 factory default (GMC-320, 300 Plus v4+, 500, 600);
                  the GMC-300 v3 and older are fixed at 57600
RadiaCode: RealTimeData.count_rate is counts per second; dose_rate is in the
device's protocol units, x 10000 = uSv/h (the radiacode package's own
examples/webserver.py does exactly that).

HARDWARE FACTS (verify when the cap arrives) -- sources in the app's README-less
module docstring and the report:
  * count pulse  EXT pin 5 = G22 / BCM GPIO22 (Kasiin app; MTools don't publish it)
  * edge/bias    falling edge, pull-up bias  (active-low pulse)
  * power        the EXT 5V rail (ext_5v_out) is OFF at boot; enable best-effort
  * tube factor  M4011 ~ 0.0065, J305 ~ 0.0081  uSv/h per CPM  (Kasiin/nmrr)
  * HV enable    none found in the public app; the module makes its own HV from 5V
"""
import collections
import math
import os
import random
import sys
import threading
import time

# Let `import cp0` work both on-device (installed in site-packages) and from a
# repo checkout on a computer (apps/sdk/python), exactly like apps/sensors.
_SDK = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import cp0

# cp0.HEADLESS is set by cp0-app test and cp0-preview; there is no hardware there,
# so serve FAKE data. On the device the real GPIO reader runs; if the line can't
# be opened the reader reports "no counter" (no numbers) rather than inventing counts.
FAKE = cp0.HEADLESS

# --- per-person settings (overridable; no hardware value is hardcoded as final)
# All are read through cp0.setting so the pin/edge/tube can be corrected on-device
# via ~/.config/cp0/settings or CP0_* env vars, without touching the code.
def _choice(name, default, allowed):
    """A setting restricted to `allowed`; anything else -> default (never raises)."""
    v = str(cp0.setting(name, default) or default).strip().lower()
    return v if v in allowed else default


def _pin(name, default):
    """A BCM GPIO number 0..53; a malformed value -> default (never raises at import)."""
    try:
        v = int(str(cp0.setting(name, str(default))).strip())
    except (TypeError, ValueError):
        return default
    return v if 0 <= v <= 53 else default


def _bauds(name, default):
    """Comma list of baud rates; junk entries (or a trailing comma) are skipped."""
    out = []
    for b in str(cp0.setting(name, "") or default).split(","):
        try:
            out.append(int(b.strip()))
        except ValueError:
            pass
    return out or [int(b) for b in default.split(",")]


PIN = _pin("GEIGER_PIN", 22)                                  # BCM GPIO22 = EXT pin 5 (unverified)
EDGE = _choice("GEIGER_EDGE", "falling", ("falling", "rising"))
BIAS = _choice("GEIGER_BIAS", "pull-up", ("pull-up", "disabled"))
TUBE = str(cp0.setting("GEIGER_TUBE", "M4011") or "M4011").strip().upper()  # M4011 | J305
SOURCE = _choice("GEIGER_SOURCE", "auto", ("auto", "gpio", "gmc", "radiacode"))
GMC_PORT = cp0.setting("GEIGER_PORT")               # e.g. /dev/ttyUSB0; else found by USB ID
GMC_BAUDS = _bauds("GEIGER_BAUD", "115200,57600")
RADIACODE_BLE = cp0.setting("GEIGER_RADIACODE_BLE")  # BLE MAC; unset = USB

# USB IDs (lower-case hex) of the counters the app can find by itself.
GMC_IDS = {("1a86", "7523")}                        # CH340, used by every GQ GMC
RADIACODE_IDS = {("0483", "f123")}                  # RadiaCode 101/102/103
# GMC model prefix -> bytes <GETCPM>> returns (RFC1201 vs RFC1801). Unknown: 4.
GMC_CPM_BYTES = {"GMC-300": 2, "GMC-320": 2, "GMC-500": 4, "GMC-600": 4, "GMC-800": 4}
GMC_POLL = 1.0                                      # s between <GETCPM>> polls
RADIACODE_POLL = 1.0                                # s between data_buf() reads
RADIACODE_USV = 10000.0                             # dose_rate x this = uSv/h
RATE_STALE = 5.0        # s without a good reading from a USB counter before it counts as failing

# uSv/h per CPM. Per-tube defaults; GEIGER_USV_PER_CPM overrides for a calibrated
# tube. These are estimates, NOT a calibrated spec for this module.
TUBE_FACTORS = {"M4011": 0.0065, "J305": 0.0081}
TUBES = ("M4011", "J305")

WINDOW = 60.0          # seconds of pulses that make one CPM figure
FAIL_STREAK = 3        # consecutive GPIO wait errors (~0.6 s) before the read counts as failed
HIST = 72              # CPM samples kept for the sparkline (~72 s)

# Dose status levels in uSv/h (typical outdoor background is ~0.05-0.20 uSv/h).
# Each: (upper_bound, word, cp0 colour, fill_the_banner). The last is open-ended.
# The colour + a filled banner on the hot levels make high-vs-low obvious at a
# glance; LOW/NORMAL stay calm (word only) so the screen isn't always shouting.
# The words only rank the reading (an ascending scale), they make no safety claim.
LEVELS = [
    (0.10, "low",      cp0.GOOD,  False),
    (0.30, "normal",   cp0.WHITE, False),
    (1.00, "elevated", cp0.WARN,  True),
    (5.00, "high",     cp0.BAD,   True),
    (1e9,  "very high", cp0.BAD,  True),
]


def tube_factor(tube):
    """uSv/h per CPM: GEIGER_USV_PER_CPM if it's a finite positive number (a
    calibrated tube), else the per-tube default."""
    override = cp0.setting("GEIGER_USV_PER_CPM")
    if override:
        try:
            v = float(override)
            if math.isfinite(v) and v > 0:
                return v
        except (TypeError, ValueError):
            pass
    return TUBE_FACTORS.get(tube.upper(), TUBE_FACTORS["M4011"])


# ---------------------------------------------------------------- 5V rail
def _enable_ext_5v():
    """The EXT 5V output is a software-switched rail, OFF at boot. The module
    needs it. Best-effort LED-class write (user-writable on the device); failures
    are ignored. Device only."""
    for name in ("ext_5v_out", "grove_5v_out"):
        try:
            with open("/sys/class/leds/%s/brightness" % name, "w") as f:
                f.write("1\n")
        except OSError:
            pass


# ---------------------------------------------------------------- real GPIO
class _GpioSource:
    """Counts falling edges on a GPIO line with libgpiod (v2, falling back to v1),
    in a daemon thread. tick()/drain() returns and clears the count since the last
    call. BEST-EFFORT, UNVERIFIED on hardware: see the module docstring."""

    def __init__(self, pin=PIN, edge=EDGE, bias=BIAS):
        self.pin, self.edge, self.bias = pin, edge, bias
        self._count = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._req = None
        self._gpiod = None
        self._chip_path = None
        self.fail_streak = 0                 # consecutive read errors
        self.last_error = None

    @property
    def failing(self):
        """True while reads keep failing: pulses can't be counted, so zero
        counts mean "unknown", not "no radiation"."""
        return self.fail_streak >= FAIL_STREAK

    # -- find the SoC gpiochip (the module calls it pinctrl-bcm2835)
    def _find_chip(self, gpiod):
        for path in sorted(__import__("glob").glob("/dev/gpiochip*")):
            try:
                label = ""
                if hasattr(gpiod, "Chip"):
                    with gpiod.Chip(path) as c:
                        info = c.get_info() if hasattr(c, "get_info") else None
                        label = getattr(info, "label", "") or getattr(c, "label", "")
                if "bcm" in label.lower() or "pinctrl" in label.lower():
                    return path
            except Exception:  # noqa: BLE001
                continue
        return "/dev/gpiochip0"

    def start(self):
        """Open the line (raises if gpiod/line unavailable) and start counting."""
        import gpiod                                   # device only
        self._gpiod = gpiod
        _enable_ext_5v()
        self._chip_path = self._find_chip(gpiod)
        v2 = hasattr(gpiod, "LineSettings") or hasattr(gpiod, "request_lines")
        if v2:
            self._open_v2(gpiod)
        else:
            self._open_v1(gpiod)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _open_v2(self, gpiod):
        from gpiod.line import Edge, Bias, Direction
        s = gpiod.LineSettings()
        s.direction = Direction.INPUT
        s.edge_detection = Edge.FALLING if self.edge == "falling" else Edge.RISING
        s.bias = Bias.PULL_UP if self.bias == "pull-up" else Bias.DISABLED
        self._req = gpiod.request_lines(self._chip_path, consumer="geiger",
                                        config={self.pin: s})
        self._mode = "v2"

    def _open_v1(self, gpiod):
        self._chip = gpiod.Chip(self._chip_path)
        line = self._chip.get_line(self.pin)
        etype = (gpiod.LINE_REQ_EV_FALLING_EDGE if self.edge == "falling"
                 else gpiod.LINE_REQ_EV_RISING_EDGE)
        flags = getattr(gpiod, "LINE_REQ_FLAG_BIAS_PULL_UP", 0) if self.bias == "pull-up" else 0
        line.request(consumer="geiger", type=etype, flags=flags)
        self._req = line
        self._mode = "v1"

    def _run(self):
        while not self._stop.is_set():
            try:
                n = self._wait_events(0.2)
                self.fail_streak = 0
                self.last_error = None
            except Exception as e:  # noqa: BLE001
                self.fail_streak += 1
                self.last_error = "%s: %s" % (type(e).__name__, e)
                time.sleep(0.2)
                n = 0
            if n:
                with self._lock:
                    self._count += n

    def _wait_events(self, timeout):
        if self._mode == "v2":
            if not self._req.wait_edge_events(timeout):
                return 0
            return len(self._req.read_edge_events())
        # v1
        if not self._req.event_wait(sec=timeout):
            return 0
        self._req.event_read()
        return 1

    def drain(self):
        with self._lock:
            n, self._count = self._count, 0
        return n

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=0.5)
        for obj in (self._req, getattr(self, "_chip", None)):
            try:
                if obj is not None:
                    (obj.release if hasattr(obj, "release") else obj.close)()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- fake source
class _FakeSource:
    """Poisson-distributed background (~15-30 CPM) with the odd spike, so the app
    previews and tests with no hardware. drain() returns counts since the last
    call, derived from the elapsed time and the current rate."""

    def __init__(self, seed=None):
        self._rnd = random.Random(seed)
        self._base = self._rnd.uniform(18.0, 26.0)      # CPM baseline
        self._last = time.time()
        self._spike_until = 0.0

    def _rate_cpm(self, now):
        if now >= self._spike_until and self._rnd.random() < 0.015:
            self._spike_until = now + self._rnd.uniform(1.5, 4.0)
        base = max(5.0, self._base + self._rnd.uniform(-5, 5))
        if now < self._spike_until:
            return base * self._rnd.uniform(6.0, 16.0)   # a source nearby
        return base

    def drain(self):
        now = time.time()
        dt = now - self._last
        self._last = now
        lam = max(0.0, self._rate_cpm(now) / 60.0 * dt)
        return _poisson(self._rnd, lam)

    def start(self):
        pass

    def close(self):
        pass


def _poisson(rnd, lam):
    """Knuth's Poisson sampler (no numpy needed in the backend)."""
    if lam <= 0:
        return 0
    if lam > 60:                                        # normal approx for big lam
        return max(0, int(rnd.gauss(lam, lam ** 0.5) + 0.5))
    el, k, p = pow(2.718281828459045, -lam), 0, 1.0
    while True:
        k += 1
        p *= rnd.random()
        if p <= el:
            return k - 1


# ---------------------------------------------------------------- rate sources
class _RateSource:
    """Base for counters that report a rate (CPM/CPS), not pulses: a poll
    thread keeps the latest reading, drain() synthesizes Poisson counts at that
    rate (for the click and the session total), reading() hands the device's
    own figures to Geiger."""

    label = "counter"

    def __init__(self):
        self._rnd = random.Random()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._cpm = None              # latest CPM from the device
        self._usv = None              # latest uSv/h from the device, if it gives one
        self._last = time.time()
        self._ok_at = time.time()     # last good reading (start counts: give it RATE_STALE)
        self.error = None

    def _set(self, cpm, usv=None):
        with self._lock:
            self._cpm, self._usv = cpm, usv
            self._ok_at = time.time()

    @property
    def failing(self):
        """No good reading for RATE_STALE s (unplugged, stuck): the last one is stale."""
        return time.time() - self._ok_at > RATE_STALE

    @property
    def last_error(self):
        return self.error or "no reading for %ds" % RATE_STALE

    def reading(self):
        with self._lock:
            if self._cpm is None or self.failing:
                return None
            return {"cpm": self._cpm, "usv_h": self._usv}

    def drain(self):
        now = time.time()
        dt, self._last = now - self._last, now
        with self._lock:
            cpm = 0.0 if self.failing else (self._cpm or 0.0)
        return _poisson(self._rnd, max(0.0, cpm / 60.0 * dt))

    def _loop(self, poll, every):
        while not self._stop.wait(every):
            try:
                poll()
                self.error = None
            except Exception as e:  # noqa: BLE001 - unplugged, timeout: keep trying
                self.error = "%s: %s" % (type(e).__name__, e)

    def _run(self, poll, every):
        self._thread = threading.Thread(target=self._loop, args=(poll, every), daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.5)


def gmc_count(data):
    """Count from a <GETCPM>> reply: 2 bytes (GMC-300/320) or 4 bytes
    (GMC-500/600/800), big-endian unsigned. None for anything else."""
    if len(data) not in (2, 4):
        return None
    return int.from_bytes(bytes(data), "big")


def gmc_model(version):
    """'GMC-500+' from a <GETVER>> reply like b'GMC-500+Re 2.42', or None."""
    s = bytes(version).decode("ascii", "replace").strip()
    if not s.startswith("GMC-"):
        return None
    m = s.split("Re", 1)[0].split(" ", 1)[0]
    return m or None


def gmc_cpm_bytes(model):
    """How many bytes <GETCPM>> returns for a model (GMC_CPM_BYTES, default 4)."""
    for prefix, n in GMC_CPM_BYTES.items():
        if (model or "").startswith(prefix):
            return n
    return 4


class _GmcSource(_RateSource):
    """A GQ GMC Geiger counter over USB serial. UNTESTED ON HARDWARE: written
    from GQ-RFC1201/RFC1801 (see the module docstring)."""

    label = "gmc"

    def __init__(self, port=None, bauds=None):
        super().__init__()
        self.port, self.bauds = port, bauds or GMC_BAUDS
        self.model = None
        self._ser = None
        self._nbytes = 4

    def _ports(self):
        if self.port or GMC_PORT:
            return [self.port or GMC_PORT]
        import serialfind
        return serialfind.tty_ports(GMC_IDS)

    def _open(self, port, baud):
        import serial                                  # pyserial, device only
        s = serial.Serial()
        s.port, s.baudrate, s.timeout = port, baud, 0.5
        s.dtr = s.rts = False                          # don't reset an Arduino on a CH340
        s.open()
        return s

    def _cmd(self, cmd, n):
        s = self._ser
        s.reset_input_buffer()
        s.write(cmd)
        data = s.read(n)
        time.sleep(0.05)
        if s.in_waiting:                               # a longer reply than the table said
            data += s.read(s.in_waiting)
        return data

    def start(self):
        """Find the port and baud where <GETVER>> answers 'GMC-...'; raises if none."""
        ports = self._ports()
        if not ports:
            raise OSError("no CH340 serial port (GQ GMC) found")
        for port in ports:
            for baud in self.bauds:
                try:
                    self._ser = self._open(port, baud)
                    self._ser.write(b"<HEARTBEAT0>>")
                    time.sleep(0.2)
                    self._ser.reset_input_buffer()
                    model = gmc_model(self._cmd(b"<GETVER>>", 14))
                except Exception:  # noqa: BLE001 - wrong baud, busy, not ours
                    model = None
                if model:
                    self.model, self.port = model, port
                    self.label = model.lower()
                    self._nbytes = gmc_cpm_bytes(model)
                    self._poll()
                    self._run(self._poll, GMC_POLL)
                    return
                self._close_ser()
        raise OSError("no GQ GMC answered on %s" % ", ".join(ports))

    def _poll(self):
        data = self._cmd(b"<GETCPM>>", self._nbytes)
        if len(data) in (2, 4):
            self._nbytes = len(data)                   # learn it if the table was wrong
        cpm = gmc_count(data)
        if cpm is None:
            raise IOError("bad <GETCPM>> reply: %r" % bytes(data))
        self._set(float(cpm))

    def _close_ser(self):
        try:
            if self._ser is not None:
                self._ser.close()
        except Exception:  # noqa: BLE001
            pass
        self._ser = None

    def close(self):
        super().close()
        self._close_ser()


def radiacode_reading(record):
    """(cpm, uSv/h) from a radiacode RealTimeData record, or None."""
    cps = getattr(record, "count_rate", None)
    dose = getattr(record, "dose_rate", None)
    if cps is None:
        return None
    return float(cps) * 60.0, (float(dose) * RADIACODE_USV if dose is not None else None)


class _RadiaCodeSource(_RateSource):
    """A RadiaCode 101/102/103 via the optional `radiacode` package (pip
    install radiacode; USB needs a udev rule for 0483:f123, BLE needs bluepy).
    UNTESTED ON HARDWARE."""

    label = "radiacode"

    def __init__(self, ble=None):
        super().__init__()
        self.ble = ble or RADIACODE_BLE
        self._dev = None
        self._rt = None

    def start(self):
        try:
            from radiacode import RadiaCode, RealTimeData
        except ImportError:
            raise OSError("radiacode package not installed (pip install --user radiacode)")
        self._rt = RealTimeData
        self._dev = RadiaCode(bluetooth_mac=self.ble) if self.ble else RadiaCode()
        self._poll()
        self._run(self._poll, RADIACODE_POLL)

    def _poll(self):
        latest = None
        for rec in self._dev.data_buf():
            if isinstance(rec, self._rt):
                latest = rec
        r = radiacode_reading(latest) if latest is not None else None
        if r:
            self._set(*r)

    def close(self):
        super().close()
        for name in ("close", "disconnect"):
            fn = getattr(self._dev, name, None)
            if fn:
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass
                break


SOURCES = {"gpio": _GpioSource, "gmc": _GmcSource, "radiacode": _RadiaCodeSource}


def source_order(setting, radiacode_usb=False, gmc_ports=False):
    """Sources to try, in order. A forced GEIGER_SOURCE is the only one tried;
    auto tries a RadiaCode on USB, then a CH340 that may be a GMC, then GPIO."""
    if setting in SOURCES:
        return [setting]
    order = []
    if radiacode_usb or RADIACODE_BLE:
        order.append("radiacode")
    if gmc_ports or GMC_PORT:
        order.append("gmc")
    return order + ["gpio"]


# ---------------------------------------------------------------- reader
class Geiger:
    """The app's single handle on the tube. Pick the source, count pulses, keep a
    60 s window for CPM, a short history for the sparkline, and derive the dose."""

    def __init__(self):
        self.tube = TUBE if TUBE in TUBE_FACTORS else "M4011"
        self.factor = tube_factor(self.tube)
        self.total = 0                       # counts this session
        self.hist = []                       # recent CPM values (sparkline)
        self.source = "fake" if FAKE else "gpio"   # gpio | gmc | radiacode | fake | none
        self.label = self.source             # what the title shows: "gmc-320+", "radiacode"
        self.error = None
        self.present = False
        self._win = collections.deque()      # (t, count) within WINDOW
        self._t0 = time.time()
        self._src = None
        self._open()
        if FAKE:
            self._prime()

    def _open(self):
        if FAKE:
            self._src = _FakeSource(seed=3)  # seeded: deterministic preview frames
            self.present = True
            return
        import serialfind
        order = source_order(SOURCE, serialfind.usb_present(RADIACODE_IDS),
                             bool(serialfind.tty_ports(GMC_IDS)))
        errors = []
        for name in order:
            src = SOURCES[name]()
            try:
                src.start()
            except Exception as e:           # noqa: BLE001  (absent / busy / no lib)
                errors.append("%s: %s" % (name, e))
                try:
                    src.close()
                except Exception:            # noqa: BLE001
                    pass
                continue
            self._src, self.source, self.present = src, name, True
            self.label = getattr(src, "label", name)
            return
        # No made-up counts on the device: show "no counter" and no numbers.
        self.error = "; ".join(errors) or "no counter found"
        self._src = None
        self.source = self.label = "none"
        self.present = False

    def _device(self):
        """The counter's own {cpm, usv_h} (GMC, RadiaCode), or None."""
        fn = getattr(self._src, "reading", None)
        return fn() if fn else None

    def _prime(self):
        """Fill the window + sparkline with ~WINDOW seconds of fake background so
        the first preview frame already reads a believable rate."""
        now = time.time()
        self._t0 = now - WINDOW
        for i in range(int(WINDOW)):
            t = self._t0 + i
            n = _poisson(self._src._rnd, self._src._base / 60.0)
            if n:
                self._win.append((t, n))
                self.total += n
            if i % 1 == 0:
                self.hist.append(self._cpm_at(t))
        del self.hist[:-HIST]
        self._src._last = now

    @property
    def live(self):
        """True when the numbers are a real (or explicitly fake) measurement: a
        source is open and its reads aren't failing."""
        if self._src is None:
            return False
        return not getattr(self._src, "failing", False)

    @property
    def acq_error(self):
        """Why there's no live reading (None when live)."""
        if self._src is None:
            return self.error or "no counter"
        if getattr(self._src, "failing", False):
            return getattr(self._src, "last_error", None) or "read failing"
        return None

    # -- call often (≈5 Hz): fold in new pulses, return how many (for the click)
    def tick(self):
        n = self._src.drain() if self._src else 0
        now = time.time()
        if not self.live:
            # Counts while reads fail are unknown, not zero: drop the window and
            # restart the averaging from when reads recover.
            self._win.clear()
            self._t0 = now
            return 0
        if n:
            self.total += n
            self._win.append((now, n))
        cutoff = now - WINDOW
        while self._win and self._win[0][0] < cutoff:
            self._win.popleft()
        return n

    # -- call ≈1 Hz: push the current CPM onto the sparkline history
    def sample(self):
        if not self.live:
            return
        self.hist.append(self.cpm)
        del self.hist[:-HIST]

    def _cpm_at(self, now):
        counts = sum(c for t, c in self._win if t >= now - WINDOW)
        elapsed = min(max(now - self._t0, 1.0), WINDOW)
        return counts * 60.0 / elapsed

    @property
    def cpm(self):
        d = self._device()
        if d is not None:
            return d["cpm"]
        return self._cpm_at(time.time())

    @property
    def usv_h(self):
        d = self._device()
        if d is not None and d.get("usv_h") is not None:
            return d["usv_h"]                # RadiaCode: its own calibrated dose
        return self.cpm * self.factor

    def status(self):
        """(word, cp0 colour, fill) for the current dose: one of low / normal /
        elevated / high / very high. `fill` asks the UI for a full-width colour bar.
        With no live reading it's ("no counter" | "read error", DIM, False), never a
        dose word."""
        if not self.live:
            return ("no counter" if self._src is None else "read error"), cp0.DIM, False
        d = self.usv_h
        for upper, word, color, fill in LEVELS:
            if d < upper:
                return word, color, fill
        return LEVELS[-1][1:]

    def dose_frac(self):
        """Dose as a 0..1 fraction for a meter (full scale = 1.5 uSv/h)."""
        return max(0.0, min(1.0, self.usv_h / 1.5))

    def set_tube(self, tube):
        self.tube = tube.upper()
        self.factor = tube_factor(self.tube)

    def cycle_tube(self):
        self.set_tube(TUBES[(TUBES.index(self.tube) + 1) % len(TUBES)] if self.tube in TUBES else "M4011")

    def reset(self):
        self.total = 0
        self.hist = []
        self._win.clear()
        self._t0 = time.time()

    def close(self):
        if self._src:
            self._src.close()


# ---------------------------------------------------------------- selftest
class _FakeSerial:
    """Just enough of pyserial for _GmcSource._cmd: canned replies per command."""

    def __init__(self, replies):
        self.replies, self._buf = replies, b""

    def reset_input_buffer(self):
        self._buf = b""

    def write(self, cmd):
        self._buf += self.replies.get(bytes(cmd), b"")

    def read(self, n):
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    @property
    def in_waiting(self):
        return len(self._buf)

    def close(self):
        pass


def selftest():
    """GMC reply parsing (2- and 4-byte), model table, RadiaCode units, source
    order, the sysfs port finder and the device-reading path. No hardware."""
    import tempfile
    import types
    import serialfind

    assert gmc_count(b"\x00\x1c") == 28                  # RFC1201's own example
    assert gmc_count(b"\xff\xff") == 65535
    assert gmc_count(b"\x00\x00\x01\x2c") == 300
    assert gmc_count(b"\x00\x01\x00\x00") == 65536
    assert gmc_count(b"") is None and gmc_count(b"\x01") is None and gmc_count(b"\x00\x00\x01") is None
    assert gmc_model(b"GMC-300Re 4.20") == "GMC-300"
    assert gmc_model(b"GMC-320Re 5.21") == "GMC-320"
    assert gmc_model(b"GMC-500+Re 2.42") == "GMC-500+"
    assert gmc_model(b"\x00\x1cjunk") is None and gmc_model(b"") is None
    assert [gmc_cpm_bytes(m) for m in ("GMC-300", "GMC-320", "GMC-500+", "GMC-600+", "GMC-999", None)] \
        == [2, 2, 4, 4, 4, 4]

    for nbytes, reply, want in ((2, b"\x00\x1c", 28.0), (4, b"\x00\x00\x01\x2c", 300.0),
                                (2, b"\x00\x00\x01\x2c", 300.0)):   # table said 2, got 4: learn it
        src = _GmcSource(port="/dev/null")
        src._ser, src._nbytes = _FakeSerial({b"<GETCPM>>": reply}), nbytes
        src._poll()
        assert src.reading() == {"cpm": want, "usv_h": None}, (nbytes, reply, src.reading())
        assert src._nbytes == len(reply)
    src = _GmcSource(port="/dev/null")
    src._ser = _FakeSerial({b"<GETCPM>>": b"\x07"})
    try:
        src._poll()
        raise AssertionError("a 1-byte reply must not parse")
    except IOError:
        pass

    cpm, usv = radiacode_reading(types.SimpleNamespace(count_rate=5.0, dose_rate=1.2e-5))
    assert cpm == 300.0 and abs(usv - 0.12) < 1e-9, (cpm, usv)
    assert radiacode_reading(types.SimpleNamespace()) is None

    assert source_order("gmc") == ["gmc"] and source_order("gpio", True, True) == ["gpio"]
    if not (RADIACODE_BLE or GMC_PORT):
        assert source_order("auto", True, True) == ["radiacode", "gmc", "gpio"]
        assert source_order("auto", False, True) == ["gmc", "gpio"]
        assert source_order("auto") == ["gpio"]

    with tempfile.TemporaryDirectory() as root:     # a tiny fake sysfs
        usb, tty = os.path.join(root, "usb"), os.path.join(root, "tty")
        for dev, vid, pid, name in (("1-1", "1a86", "7523", "ttyUSB0"),
                                    ("1-2", "0403", "6001", "ttyUSB1")):
            iface = os.path.join(usb, dev, dev + ":1.0", name)
            os.makedirs(iface)
            for f, v in (("idVendor", vid), ("idProduct", pid)):
                with open(os.path.join(usb, dev, f), "w") as fh:
                    fh.write(v + "\n")
            os.makedirs(os.path.join(tty, name))
            os.symlink(iface, os.path.join(tty, name, "device"))
        assert serialfind.tty_ports(GMC_IDS, root=tty) == ["/dev/ttyUSB0"]
        assert serialfind.usb_present(GMC_IDS, root=usb)
        assert not serialfind.usb_present(RADIACODE_IDS, root=usb)

    g = Geiger()
    rs = _RateSource()
    g._src.close()
    g._src = rs
    rs._set(120.0)
    assert g.cpm == 120.0 and abs(g.usv_h - 120.0 * g.factor) < 1e-9
    rs._set(300.0, 0.5)
    assert g.cpm == 300.0 and g.usv_h == 0.5
    g.close()
    print("geiger backend selftest OK")
