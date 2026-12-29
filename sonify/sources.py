"""sources.py: the things sonify can listen to.

A source adapts one peripheral to something the engine can make audible. There are
three kinds, and the UI treats them uniformly:

  * "scalar"  read() -> a Reading (value within lo..hi); the voice maps it to a
              tone. The knob (left/right, up/down) is pitch band + octave span.
  * "pcm"     the source brings its own audio (an SDR demodulating a station);
              pull() hands over signed-16 mono at engine.RATE and the voice just
              plays/records it, normalised and limited. The knob tunes the radio.
  * "event"   discrete hits (an NFC read, an IR burst); events() returns the
              pitches to click. read() still returns a Reading for the display
              (recent rate, last value) so the screen and recorder stay alive.

A source never draws and never opens the audio device, so it's testable headless.
Add a peripheral by writing a class and listing it in SOURCES; the menu, voice
and recorder pick it up. Each source has a FAKE path (headless with no CP0_REAL,
or CP0_FAKE=1) so the whole app previews without any hardware attached.

Live today: magnetometer / motion / tilt (built-in IMU), light (BH1750 Grove
unit), sdr (RTL demod), sub-ghz (M5 CC1101 cap RSSI), wifi (USB Wi-Fi adapter band
scan, any chipset mt7612u.find_iface accepts), bluetooth (onboard BLE via BlueZ, or the nRF dongle when flashed to BLE),
nrf52 (the nRF52840 dongle's flashed capture -- BLE / Zigbee / ESB), nfc (PN532
reads), ir (built-in receiver). The SDR also covers the ISM bands by demod;
sub-ghz is the dedicated-cap RSSI view that doesn't tie up the dongle.

The radio sources share one idea (rf_note): the carrier frequency a signal lives
at sets its pitch, so across wifi/bluetooth/zigbee you hear the 300 MHz..6 GHz
band folded into your hearing. Where a channel isn't expressive (BLE's three
adverts, ESB), the device address sets the pitch instead, so each device stays a
recognisable voice. RSSI always sets loudness: closer is louder.
"""
import glob
import math
import os
import random
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import imu_read
except Exception:  # noqa: BLE001
    imu_read = None

try:
    import cc1101                       # shared M5 CC1101 sub-GHz driver (device)
except Exception:  # noqa: BLE001
    cc1101 = None

try:
    import sdr as sdrmod                # shared RTL-SDR spectrum/DSP engine (SDK)
except Exception:  # noqa: BLE001
    sdrmod = None

try:
    import mt7612u                      # shared USB Wi-Fi adapter driver (SDK)
except Exception:  # noqa: BLE001
    mt7612u = None

try:
    import nrf52840 as nrf              # shared nRF52840 USB-dongle driver (SDK)
except Exception:  # noqa: BLE001
    nrf = None

try:
    # Onboard Bluetooth/BLE lives in btradar's btscan (a standalone BlueZ
    # scanner that already upgrades itself to the nRF dongle when it's flashed
    # to BLE). All the apps ship together, so borrow it the way btscan borrows
    # the SDK; guard it so a stripped-down copy still imports.
    _BT_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            "..", "nearby"))
    if os.path.isdir(_BT_DIR) and _BT_DIR not in sys.path:
        sys.path.insert(0, _BT_DIR)
    import btscan
except Exception:  # noqa: BLE001
    btscan = None

try:
    import cp0
    _HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

RATE = 16000          # must match engine.RATE for pcm sources


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return _HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()


def _meshctl(action):
    """Pause/resume meshtasticd -- the LoRa/CC1101 caps share /dev/spidev0.1 with
    it, so a sub-GHz read needs the service out of the way (directchat does the
    same on launch). Needs the app unsandboxed for sudo to work."""
    if FAKE or _HEADLESS:
        return False
    try:
        r = subprocess.run(["sudo", "-n", "systemctl", action, "meshtasticd"],
                           timeout=8, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------- shared bits
class AutoRange:
    """A lo/hi that grows to include what it sees and relaxes back slowly, so one
    spike doesn't flatten the mapping forever. Seeded with a plausible range."""

    def __init__(self, lo, hi, relax=0.001):
        self.seed_lo, self.seed_hi = float(lo), float(hi)
        self.lo, self.hi = float(lo), float(hi)
        self.relax = relax

    def update(self, v):
        v = float(v)
        if v < self.lo:
            self.lo = v
        if v > self.hi:
            self.hi = v
        self.lo += (min(self.seed_lo, v) - self.lo) * self.relax
        self.hi += (max(self.seed_hi, v) - self.hi) * self.relax
        if self.hi - self.lo < 1e-9:
            self.hi = self.lo + 1e-9
        return self.lo, self.hi


class Reading:
    """One sample for display + (scalar) sonification. value within [lo, hi];
    unit; rows = extra (label, text) lines; amp 0..1 ducks a scalar's volume."""

    def __init__(self, value, lo, hi, unit="", rows=None, amp=1.0):
        self.value = value
        self.lo = lo
        self.hi = hi
        self.unit = unit
        self.rows = rows or []
        self.amp = amp


class Source:
    key = ""
    title = ""
    blurb = ""
    ready = False
    kind = "scalar"
    controls = "<>pitch  ^v span"      # the knob hint shown on the listen screen

    def present(self):
        return False

    def start(self):
        return True

    def stop(self):
        pass

    def read(self):
        return None

    def on_key(self, name):
        """pcm/event sources use the knob (tune/gain); return True if handled."""
        return False

    def pull(self, nframes=512):
        """pcm/spectrum sources: signed-16 mono at RATE, ~nframes samples."""
        return b""

    def events(self):
        """event sources: pitches (Hz) to click for hits since the last call."""
        return []

    def status(self):
        return ""

    def busy(self):
        """Name of whatever else is using this source's hardware, or ""."""
        return ""


class _ProcReader:
    """Runs a subprocess and pumps its stdout to a callback on a daemon thread,
    the gps.py pattern. Used for the SDR audio stream and the IR/NFC pollers.
    binary=True reads fixed byte chunks (audio); else it reads text lines."""

    def __init__(self, argv, on_data, binary=False, chunk=4096):
        self.argv = argv
        self.on_data = on_data
        self.binary = binary
        self.chunk = chunk
        self._p = None
        self._t = None
        self._stop = False

    def start(self):
        self._stop = False
        try:
            self._p = subprocess.Popen(self.argv, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, bufsize=0)
        except Exception:  # noqa: BLE001
            self._p = None
            return False
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()
        return True

    def _loop(self):
        p = self._p
        try:
            while not self._stop and p and p.poll() is None:
                data = p.stdout.read(self.chunk) if self.binary else p.stdout.readline()
                if not data:
                    break
                try:
                    self.on_data(data)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass

    def alive(self):
        return self._p is not None and self._p.poll() is None

    def stop(self):
        self._stop = True
        if self._p is not None:
            try:
                self._p.terminate()
            except Exception:  # noqa: BLE001
                pass
            self._p = None


def _uid_to_notes(uid_bytes):
    """Map ID bytes to a little arpeggio of pentatonic pitches, so different cards
    sound different but always musical."""
    scale = [0, 2, 4, 7, 9]           # major pentatonic degrees
    notes = []
    for i, b in enumerate(uid_bytes[:4] or [0]):
        semis = scale[b % len(scale)] + 12 * (b % 3)
        notes.append(440.0 * 2 ** (semis / 12.0))
    return notes


# ------------------------------------------------- RF band -> audible pitch
# The unifying idea of the radio sources: *where a signal sits in the RF
# spectrum becomes where it sits in your hearing*. The device's radios span
# ~300 MHz (sub-GHz ISM) up to ~6 GHz (5 GHz Wi-Fi); that whole range is folded
# log-wise into a comfortable audible window, so a 433 MHz hit sounds low,
# 2.4 GHz mid, 5.8 GHz high -- the same scale across wifi / bluetooth / zigbee.
# This is the literal "translate the frequency down into what you can hear" that
# the scalar sensors do for a field or an angle, applied to carrier frequency.
RF_LO_MHZ, RF_HI_MHZ = 300.0, 6000.0


def rf_note(mhz, fmin=180.0, fmax=3000.0):
    """An RF centre frequency in MHz -> an audible pitch in Hz (log-spaced)."""
    mhz = max(RF_LO_MHZ, min(RF_HI_MHZ, float(mhz)))
    t = math.log(mhz / RF_LO_MHZ) / math.log(RF_HI_MHZ / RF_LO_MHZ)
    return fmin * (fmax / fmin) ** t


def rssi_amp(dbm, floor=-100.0, ceil=-30.0):
    """A received level in dBm -> a 0.2..1.0 click amplitude (closer = louder)."""
    if dbm is None:
        return 0.5
    t = (float(dbm) - floor) / (ceil - floor)
    t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
    return 0.2 + 0.8 * t


def wifi_mhz(channel):
    """A 2.4/5 GHz Wi-Fi channel number -> its centre frequency in MHz."""
    ch = int(channel or 0)
    if ch <= 0:
        return 2412
    if ch <= 14:
        return 2484 if ch == 14 else 2407 + 5 * ch
    return 5000 + 5 * ch               # 5 GHz (ch 36..165)


def addr_note(addr, fmin=220.0):
    """Hash a device address to one pentatonic pitch, so each device is a
    recognisable voice (the BLE/ESB analogue of _uid_to_notes for NFC cards)."""
    h = 2166136261
    for c in str(addr):
        h = ((h ^ ord(c)) * 16777619) & 0xFFFFFFFF
    scale = [0, 2, 4, 7, 9, 12, 14, 16]
    semis = scale[h % len(scale)] + 12 * ((h >> 4) % 3)
    return fmin * 2.0 ** (semis / 12.0)


# --------------------------------------------------------------- IMU-backed
_imu = None


def _shared_imu():
    global _imu
    if _imu is None and imu_read is not None:
        _imu = imu_read.Imu()
        _imu.start()
    return _imu


class _ImuSource(Source):
    ready = True
    kind = "scalar"

    def present(self):
        imu = _shared_imu()
        return bool(imu and imu.present)

    def start(self):
        imu = _shared_imu()
        return bool(imu and (imu.present or imu.start()))

    def _sample(self):
        imu = _shared_imu()
        return imu.read() if imu else None


class MagSource(_ImuSource):
    key = "mag"
    title = "magnetometer"
    blurb = "field strength -> pitch; wave a magnet near it"

    def __init__(self):
        self.range = AutoRange(0.2, 0.7)

    def present(self):
        imu = _shared_imu()
        if not (imu and imu.present):
            return False
        s = imu.read()
        return bool(s and s.get("mag", {}).get("x") is not None)

    def read(self):
        s = self._sample()
        if not s:
            return None
        m = s.get("mag") or {}
        x, y, z = m.get("x"), m.get("y"), m.get("z")
        if x is None:
            return None
        mag = math.sqrt(x * x + y * y + z * z)
        lo, hi = self.range.update(mag)
        rows = [("field", "%.3f G" % mag),
                ("x y z", "%+.2f %+.2f %+.2f" % (x, y, z)),
                ("heading", "%d deg" % int(s.get("heading") or 0))]
        return Reading(mag, lo, hi, unit="G", rows=rows)


class MotionSource(_ImuSource):
    key = "motion"
    title = "motion"
    blurb = "turn rate -> pitch; twist it like a wand"

    def __init__(self):
        self.range = AutoRange(0.0, 6.0)

    def read(self):
        s = self._sample()
        if not s:
            return None
        g = s.get("gyro") or {}
        gx, gy, gz = g.get("x", 0.0), g.get("y", 0.0), g.get("z", 0.0)
        spin = math.sqrt(gx * gx + gy * gy + gz * gz)
        lo, hi = self.range.update(spin)
        amp = min(1.0, spin / 0.3)
        rows = [("spin", "%.2f rad/s" % spin),
                ("pitch/roll", "%+d / %+d" % (int(s.get("pitch") or 0), int(s.get("roll") or 0)))]
        return Reading(spin, lo, hi, unit="rad/s", rows=rows, amp=amp)


class TiltSource(_ImuSource):
    key = "tilt"
    title = "tilt"
    blurb = "pitch angle -> tone; a slow, steady control"

    def read(self):
        s = self._sample()
        if not s:
            return None
        pitch = s.get("pitch")
        if pitch is None:
            return None
        rows = [("pitch", "%+d deg" % int(pitch)),
                ("roll", "%+d deg" % int(s.get("roll") or 0))]
        return Reading(pitch, -90.0, 90.0, unit="deg", rows=rows)


# --------------------------------------------------------------- light (scalar)
class LightSource(Source):
    key = "light"
    title = "light"
    blurb = "lux -> pitch; wave a hand or shadow over it"
    ready = True
    kind = "scalar"
    ADDR = 0x23                        # BH1750 (DLight unit) on Grove I2C-1

    def __init__(self):
        self.range = AutoRange(1.0, 400.0, relax=0.003)
        self._bus = None
        self._fake_t = 0.0

    def _mux_on(self):
        """The Grove port is live (cp0caps decides the bus and the safe order)."""
        try:
            import cp0caps
            return cp0caps.grove_mode() == "i2c"
        except Exception:  # noqa: BLE001
            return False

    def _busnum(self):
        try:
            import cp0caps
            return cp0caps.grove_bus()
        except Exception:  # noqa: BLE001
            return 1

    def present(self):
        # Non-intrusive: only report present if the Grove mux is already on (so we
        # don't steal the Grove UART just to probe). Selecting it enables the mux.
        if FAKE:
            return True
        if not self._mux_on():
            return False
        try:
            import smbus2
            b = smbus2.SMBus(self._busnum())
            b.read_byte(self.ADDR)
            b.close()
            return True
        except Exception:  # noqa: BLE001
            return False

    def start(self):
        if FAKE:
            return True
        try:
            import cp0caps
            cp0caps.grove_live()              # the safe sequence; never grove_fun by hand
        except Exception:  # noqa: BLE001
            pass
        try:
            import smbus2
            self._bus = smbus2.SMBus(self._busnum())
            # 0x10 = continuous H-resolution mode (1 lx steps, lux = raw / 1.2): no
            # per-read wait. Not 0x11 (H-res mode 2, 0.5 lx: raw / 2.4), which this
            # read() would report twice too bright.
            self._bus.write_byte(self.ADDR, 0x10)
        except Exception:  # noqa: BLE001
            self._bus = None
        return True

    def read(self):
        if FAKE:
            self._fake_t += 0.12
            lux = max(0.0, 220 + 170 * math.sin(self._fake_t) +
                      (160 if int(self._fake_t) % 5 == 0 else 0))
            lo, hi = self.range.update(lux)
            return Reading(lux, lo, hi, unit="lux", rows=[("lux", "%.0f" % lux)])
        if self._bus is None:
            return None
        try:
            from smbus2 import i2c_msg
            m = i2c_msg.read(self.ADDR, 2)
            self._bus.i2c_rdwr(m)
            hi_b, lo_b = list(m)
            lux = ((hi_b << 8) | lo_b) / 1.2
        except Exception:  # noqa: BLE001
            return None
        lo, hi = self.range.update(lux)
        return Reading(lux, lo, hi, unit="lux",
                       rows=[("lux", "%.0f" % lux), ("range", "%.0f-%.0f" % (lo, hi))])

    def stop(self):
        if self._bus is not None:
            try:
                self._bus.close()
            except Exception:  # noqa: BLE001
                pass
            self._bus = None


# --------------------------------------------------------------- SDR (spectrum)
class SdrSource(Source):
    key = "sdr"
    title = "sdr  (rtl)"
    blurb = "tune a slice or whole band; see spectrum"
    ready = True
    kind = "spectrum"                 # audio like pcm, plus a live spectrum view
    controls = "<>tune  ^v slice  m mode  b band  a am/fm"

    def __init__(self):
        self._sdr = sdrmod.Sdr() if sdrmod else None

    @property
    def spectrum(self):
        return self._sdr.spectrum if self._sdr else None

    def cursor(self):
        """0..1 position of the demod slice across the band, or None in whole mode."""
        if not self._sdr or self._sdr.mode != "slice":
            return None
        return 0.5 + self._sdr.offset / sdrmod.RATE

    def present(self):
        return bool(self._sdr) and self._sdr.present()

    def busy(self):
        return self._sdr.busy_by() if self._sdr else ""

    def status(self):
        """Why there is no radio right now ("busy: sdr", "unplugged", ...) or ""."""
        return (self._sdr.error or "") if self._sdr else ""

    def start(self):
        if self._sdr:
            self._sdr.start()
        return True

    def on_key(self, name):
        return self._sdr.on_key(name) if self._sdr else False

    def pull(self, nframes=512):
        if not self._sdr:
            return b""
        pcm, _ok = self._sdr.process(nframes)
        return pcm

    def read(self):
        if not self._sdr:
            return None
        s = self._sdr
        rows = [("center", s.label()),
                ("mode", s.mode if s.mode != "slice" else "slice " + s.demod),
                ("peak", s.peak_label())]
        return Reading(0.0, 0.0, 1.0, unit="", rows=rows)

    def snapshot(self):
        """Save a waterfall PNG of this band to ~/Pictures/rf (override CP0_RF_DIR),
        a local file; any photo sync you run can pick it up. Returns the path."""
        if not self._sdr:
            return None
        d = os.path.expanduser(os.environ.get("CP0_RF_DIR", "~/Pictures/rf"))
        path = os.path.join(d, "sonify-rf-%.3fMHz-%s.png"
                            % (self._sdr.center / 1e6, time.strftime("%Y%m%d-%H%M%S")))
        try:
            return self._sdr.snapshot(path)
        except Exception:  # noqa: BLE001
            return None

    def stop(self):
        if self._sdr:
            self._sdr.close()


# --------------------------------------------------------------- sub-GHz (scalar)
class SubghzSource(Source):
    key = "subghz"
    title = "sub-ghz  (cc1101)"
    blurb = "ISM band activity (RSSI) -> pitch; M5 CC1101 cap"
    ready = True
    kind = "scalar"

    def __init__(self):
        self._radio = None
        self._paused = False
        self._hot = "-"
        self._cap = ""               # which cap we recognised
        self._fake_t = 0.0
        self._fake_v = -95.0

    def present(self):
        return FAKE or os.path.exists("/dev/spidev0.1")

    def _i2c_0x43(self):
        """The LoRa cap carries a PI4IO expander at I2C-1 0x43 (cp0-ext-cap); the
        CC1101 caps don't. Lets us tell a LoRa cap apart from a sub-GHz cap."""
        try:                      # identify the expander by its ID; an M5 8Angle also sits at 0x43
            import cp0caps
            return bool(cp0caps.lora_cap_present())
        except Exception:  # noqa: BLE001
            return False

    def start(self):
        if FAKE or cc1101 is None:
            return True
        self._paused = _meshctl("stop")          # free the shared SPI
        try:
            self._radio = cc1101.Cc1101Raw()
            self._radio.open()
            if self._radio.ok:
                self._cap = "M5 CC1101"          # answered on the hardware CS
            else:
                self._radio.close()
                self._radio = None
                # recognise what else it might be, for an honest message
                self._cap = ("LoRa cap (not sub-GHz)" if self._i2c_0x43()
                             else "no M5 cap (Hydra needs its own driver)")
        except Exception:  # noqa: BLE001
            self._radio = None
            self._cap = "cc1101 open failed"
        return True

    def read(self):
        lo, hi = -110.0, -30.0                   # cc1101.RSSI_FLOOR / CEIL (dBm)
        if FAKE:
            self._fake_t = (self._fake_t + 0.08)
            # a drifting floor with the 433 band occasionally lighting up
            spike = 40.0 if (int(self._fake_t) % 7 == 0) else 0.0
            self._fake_v = -95.0 + 10.0 * math.sin(self._fake_t) + spike
            self._hot = "433 MHz" if spike else "-"
            v = max(lo, min(hi, self._fake_v))
            rows = [("hot band", self._hot), ("rssi", "%d dBm" % int(v))]
            return Reading(v, lo, hi, unit="dBm", rows=rows)
        if self._radio is None:
            return None
        bands = self._radio.scan(cc1101.ISM_PRESETS)
        if not bands:
            return None
        hot_khz = max(bands, key=bands.get)
        v = bands[hot_khz]
        self._hot = "%.2f MHz" % (hot_khz / 1000.0)
        rows = [("hot band", self._hot), ("rssi", "%d dBm" % int(v))]
        return Reading(v, lo, hi, unit="dBm", rows=rows)

    def status(self):
        return self._cap

    def stop(self):
        if self._radio is not None:
            try:
                self._radio.close()
            except Exception:  # noqa: BLE001
                pass
            self._radio = None
        if self._paused:
            _meshctl("start")
            self._paused = False


# --------------------------------------------------------------- event base
class _EventSource(Source):
    kind = "event"

    def __init__(self):
        self._sched = []          # (fire_at, freq) queued notes
        self._count = 0
        self._last = ""
        self._rate = AutoRange(0.0, 4.0)
        self._hits = []           # recent hit timestamps for the rate display

    def _fire(self, notes, spread=0.08):
        """Queue a burst of notes, each either a bare freq (amp 1.0) or a
        (freq, amp) pair, spread out so a burst arpeggiates rather than stacks."""
        now = time.monotonic()
        for i, item in enumerate(notes):
            if isinstance(item, (tuple, list)):
                f, a = item[0], (item[1] if len(item) > 1 else 1.0)
            else:
                f, a = item, 1.0
            self._sched.append((now + i * spread, float(f), float(a)))
        self._count += 1
        self._hits.append(now)

    def events(self):
        now = time.monotonic()
        due = [(f, a) for (t, f, a) in self._sched if t <= now]
        self._sched = [(t, f, a) for (t, f, a) in self._sched if t > now]
        return due

    def _rate_now(self):
        now = time.monotonic()
        self._hits = [t for t in self._hits if now - t < 3.0]
        return len(self._hits) / 3.0


# --------------------------------------------------------------- NFC (event)
class NfcSource(_EventSource):
    key = "nfc"
    title = "nfc"
    blurb = "card reads -> a chime from the UID"
    ready = True
    controls = "tap a card"

    def __init__(self):
        super().__init__()
        self._reader = None
        self._last_uid = None
        self._last_seen = 0.0
        self._fake_next = 0.0

    def present(self):
        return FAKE or bool(glob.glob("/dev/ttyACM*"))

    def start(self):
        if FAKE:
            return True
        # poll loop: nfc-list prints the UID of any tag in field, then exits
        self._reader = _ProcReader(["sh", "-c",
                                    "while true; do nfc-list 2>/dev/null; sleep 0.4; done"],
                                   self._on_line, binary=False)
        self._reader.start()
        return True

    def _on_line(self, line):
        line = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
        if "NFCID" in line or "UID" in line:
            hexpart = line.split(":", 1)[1] if ":" in line else line
            uid = [int(h, 16) for h in hexpart.split() if len(h) == 2
                   and all(c in "0123456789abcdefABCDEF" for c in h)]
            if uid:
                self._detect(uid)

    def _detect(self, uid):
        now = time.monotonic()
        key = bytes(uid)
        if key == self._last_uid and now - self._last_seen < 1.5:
            self._last_seen = now
            return
        self._last_uid, self._last_seen = key, now
        self._last = " ".join("%02X" % b for b in uid)
        self._fire(_uid_to_notes(uid))

    def _tick_fake(self):
        now = time.monotonic()
        if now >= self._fake_next:
            self._fake_next = now + 3.0
            uid = [random.randint(0, 255) for _ in range(4)]
            self._detect(uid)

    def read(self):
        if FAKE:
            self._tick_fake()
        rate = self._rate_now()
        lo, hi = self._rate.update(rate)
        rows = [("last uid", self._last or "-"),
                ("reads", str(self._count))]
        return Reading(rate, lo, hi, unit="reads/s", rows=rows, amp=0.0)

    def stop(self):
        if self._reader:
            self._reader.stop()
            self._reader = None


# --------------------------------------------------------------- IR (event)
class IrSource(_EventSource):
    key = "ir"
    title = "ir"
    blurb = "received remote pulses -> clicks"
    ready = True
    controls = "point a remote"

    def __init__(self):
        super().__init__()
        self._reader = None
        self._edges = 0
        self._burst_at = 0.0
        self._fake_next = 0.0

    def present(self):
        return FAKE or os.path.exists("/dev/lirc1")

    def start(self):
        if FAKE:
            return True
        self._reader = _ProcReader(["ir-ctl", "-r", "-d", "/dev/lirc1"],
                                   self._on_line, binary=False)
        self._reader.start()
        return True

    def _on_line(self, line):
        line = (line.decode("utf-8", "replace") if isinstance(line, bytes) else line).strip()
        if line.startswith("pulse") or line.startswith("space"):
            self._edges += 1
            now = time.monotonic()
            # a fresh burst after a quiet gap -> one click, pitched by activity
            if now - self._burst_at > 0.12:
                self._edges = 1
                f = 500.0 + 60.0 * (len(line) % 10)
                self._fire([f], spread=0.0)
            self._burst_at = now

    def _tick_fake(self):
        now = time.monotonic()
        if now >= self._fake_next:
            self._fake_next = now + 1.5
            self._fire([700.0 + random.randint(0, 400)], spread=0.0)
            self._edges += random.randint(10, 40)

    def read(self):
        if FAKE:
            self._tick_fake()
        rate = self._rate_now()
        lo, hi = self._rate.update(rate)
        rows = [("bursts", str(self._count)),
                ("edges", str(self._edges))]
        return Reading(rate, lo, hi, unit="bursts/s", rows=rows, amp=0.0)

    def stop(self):
        if self._reader:
            self._reader.stop()
            self._reader = None


# --------------------------------------------------------------- Wi-Fi (event)
class WifiSource(_EventSource):
    """The 2.4/5 GHz Wi-Fi band, on the external USB Wi-Fi adapter. A background
    thread runs a managed-mode scan every couple of seconds; each round fires one
    note per network, pitched by the network's channel (so you hear the band laid
    out low-to-high, 2.4 then 5 GHz) and loud by its RSSI. A busy coffee shop is a
    thick rising arpeggio; an empty field is near silence.

    Uses only the USB adapter (wlan1-ish), never the onboard radio that carries the link
    and SSH. Managed-mode `iw scan` is non-intrusive, so it doesn't knock the
    network over the way monitor mode would. Needs the app unsandboxed for sudo
    (like sub-ghz)."""
    key = "wifi"
    title = "wifi  (usb)"
    blurb = "2.4/5 GHz networks -> a sweep across the band; USB Wi-Fi adapter"
    ready = True
    controls = "listening to the air"

    def __init__(self):
        super().__init__()
        self._iface = None
        self._thread = None
        self._stop = threading.Event()
        self._nets = []
        self._lock = threading.Lock()
        self._fake_next = 0.0

    def present(self):
        if FAKE:
            return True
        return bool(mt7612u and mt7612u.find_iface())

    def start(self):
        if FAKE or mt7612u is None:
            return True
        self._iface = mt7612u.find_iface()
        if not self._iface:
            return True
        self._stop.clear()
        self._thread = threading.Thread(target=self._scan_loop, daemon=True)
        self._thread.start()
        return True

    def _scan_loop(self):
        prep = True                      # reset the adapter to managed on the first pass
        while not self._stop.is_set():
            try:
                nets = mt7612u.scan(self._iface, prep=prep)
            except Exception:  # noqa: BLE001
                nets = []
            prep = False
            with self._lock:
                self._nets = nets
            self._emit(nets)
            self._stop.wait(2.5)

    def _emit(self, nets):
        # low pitch (2.4 GHz) to high (5 GHz): a sorted sweep, so the shape of the
        # arpeggio is the shape of the local spectrum.
        notes = [(rf_note(wifi_mhz(n.get("channel", 0))), rssi_amp(n.get("rssi")))
                 for n in sorted(nets, key=lambda x: wifi_mhz(x.get("channel", 0)))]
        if notes:
            self._fire(notes, spread=0.05)

    def _tick_fake(self):
        now = time.monotonic()
        if now < self._fake_next:
            return
        self._fake_next = now + 2.5
        nets = [{"ssid": "net-%d" % i, "channel": ch,
                 "rssi": random.randint(-90, -40)}
                for i, ch in enumerate((1, 6, 6, 11, 36, 44, 149, 157))
                if random.random() < 0.8]
        with self._lock:
            self._nets = nets
        self._emit(nets)

    def read(self):
        if FAKE:
            self._tick_fake()
        with self._lock:
            nets = list(self._nets)
        lo, hi = self._rate.update(float(len(nets)))
        strongest = max(nets, key=lambda x: x.get("rssi", -200)) if nets else None
        rows = [("networks", str(len(nets))),
                ("strongest", ((strongest.get("ssid") or "(hidden)")[:16]
                               if strongest else "-"))]
        return Reading(float(len(nets)), lo, hi, unit="nets", rows=rows, amp=0.0)

    def stop(self):
        self._stop.set()
        t, self._thread = self._thread, None
        if t:
            t.join(timeout=1.0)
        if not FAKE and mt7612u and self._iface:
            try:
                mt7612u.restore(self._iface)     # leave the adapter sane for the next app
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------- Bluetooth (event)
class BluetoothSource(_EventSource):
    """Nearby Bluetooth/BLE devices, on the onboard radio (BlueZ). Each device is
    a note, pitched by its address (so a given phone or beacon is always the same
    voice) and loud by its RSSI -- walk toward a device and its note swells. A new
    device chimes the moment it's first heard; every few seconds the whole room
    re-sweeps so you keep a sense of what's around.

    Borrows btradar's btscan, which listens over BlueZ and transparently uses the
    nRF52840 dongle instead when it's plugged in and flashed to BLE. No pairing,
    no connecting -- it only reads the adverts BlueZ already collects."""
    key = "ble"
    title = "bluetooth"
    blurb = "nearby BLE/Bluetooth devices -> a chime each; onboard radio"
    ready = True
    controls = "listening for devices"
    SWEEP = 3.0                          # seconds between full re-sweeps of the room

    def __init__(self):
        super().__init__()
        self._sc = None
        self._next_sweep = 0.0

    def present(self):
        if FAKE:
            return True
        if btscan is None:
            return False
        # onboard BlueZ adapter, or the nRF dongle when it's flashed to BLE
        if bool(glob.glob("/sys/class/bluetooth/*")):
            return True
        try:
            return bool(btscan.dongle_ble_available())
        except Exception:  # noqa: BLE001
            return False

    def start(self):
        if btscan is None:
            return True                  # FAKE preview handled in read()
        try:
            self._sc = btscan.make_scanner()
            self._sc.start()
        except Exception:  # noqa: BLE001
            self._sc = None
        return True

    def _emit(self, devs, spread=0.06):
        notes = [(addr_note(d.get("address") or ""), rssi_amp(d.get("rssi")))
                 for d in devs if d.get("address")]
        if notes:
            self._fire(notes, spread=spread)

    def read(self):
        now = time.monotonic()
        if self._sc is None:             # no btscan at all: a tiny internal fake
            if FAKE and now >= self._next_sweep:
                self._next_sweep = now + self.SWEEP
                self._emit([{"address": "AA:BB:%02X:%02X:00:01" % (random.randint(0, 255),
                             random.randint(0, 255)), "rssi": random.randint(-90, -45)}
                            for _ in range(random.randint(1, 4))])
            lo, hi = self._rate.update(self._rate_now())
            return Reading(self._rate_now(), lo, hi, unit="dev/s",
                           rows=[("source", "none")], amp=0.0)

        devs = self._sc.snapshot()
        new = set(self._sc.take_new())
        if new:                          # a just-arrived device chimes immediately
            self._emit([d for d in devs if d.get("address") in new])
        if now >= self._next_sweep:      # and a periodic sweep of everyone present
            self._next_sweep = now + self.SWEEP
            self._emit(sorted(devs, key=lambda d: d.get("rssi") or -200), spread=0.05)

        closest = max(devs, key=lambda d: d.get("rssi") or -200) if devs else None
        name = (closest.get("name") or closest.get("address") or "-") if closest else "-"
        lo, hi = self._rate.update(float(len(devs)))
        rows = [("devices", str(len(devs))), ("closest", str(name)[:16])]
        return Reading(float(len(devs)), lo, hi, unit="devices", rows=rows, amp=0.0)

    def status(self):
        return getattr(self._sc, "source_label", "") if self._sc else ""

    def stop(self):
        if self._sc is not None:
            try:
                self._sc.stop()
            except Exception:  # noqa: BLE001
                pass
            self._sc = None


# --------------------------------------------------------------- nRF52840 (event)
class Nrf52Source(_EventSource):
    """The nRF52840 USB dongle, sonifying whatever firmware is flashed -- the
    dongle is one radio with one firmware at a time (see nrf52840.py). A thread
    runs the capture for the current mode and clicks each hit:

      ble     BLE adverts  -> pitched by device address, loud by RSSI
      zigbee  802.15.4     -> pitched by the capture channel in the band, by RSSI
      esb     wireless kbd/mouse dongles (MouseJack) -> pitched by address

    Capture only -- it never injects. To hear a different radio, flash the dongle
    (the nrf52840 app) to that mode; this picks up the new mode next time it's
    opened."""
    key = "nrf52"
    title = "nrf52  (dongle)"
    blurb = "the dongle's flashed capture (BLE / Zigbee / ESB) -> clicks"
    ready = True
    controls = "listening (flashed mode)"

    _CAP_MODES = ("ble", "zigbee", "esb")

    def __init__(self):
        super().__init__()
        self._thread = None
        self._stop = threading.Event()
        self._mode = None
        self._last = "-"
        self._lock = threading.Lock()

    def present(self):
        if FAKE:
            return True
        return bool(nrf and nrf.present())

    def _mode_label(self):
        if nrf is not None:
            info = nrf.mode_info(self._mode)
            if info:
                return info["label"]
        return self._mode or "unflashed"

    def start(self):
        if nrf is None and not FAKE:
            return True
        # nrf.mode() is the firmware we recorded at flash time ("ble" under FAKE,
        # None on real hardware never flashed). Don't guess a mode we aren't in.
        self._mode = nrf.mode() if nrf else ("ble" if FAKE else None)
        if self._mode not in self._CAP_MODES:
            return True                  # nothing to capture until it's flashed
        self._stop.clear()
        self._thread = threading.Thread(target=self._cap_loop, daemon=True)
        self._thread.start()
        return True

    def _cap_loop(self):
        while not self._stop.is_set():
            try:
                if self._mode == "zigbee":
                    for p in nrf.capture_dot15(cancel=self._stop, duration=1e9):
                        self._on_dot15(p)
                        if self._stop.is_set():
                            return
                elif self._mode == "esb":
                    for d in nrf.capture_esb(cancel=self._stop, duration=1e9):
                        self._on_esb(d)
                        if self._stop.is_set():
                            return
                else:                    # ble (Sniffle)
                    for a in nrf.capture_ble(cancel=self._stop, duration=1e9):
                        self._on_ble(a)
                        if self._stop.is_set():
                            return
            except Exception:  # noqa: BLE001
                pass
            self._stop.wait(0.5)         # re-arm (and pace the FAKE generators)

    def _on_ble(self, a):
        with self._lock:
            self._last = (a.name or a.addr or "?")[:16]
        self._fire([(addr_note(a.addr or ""), rssi_amp(a.rssi))], spread=0.0)

    def _on_dot15(self, p):
        mhz = nrf.dot15_mhz(p.channel) if (nrf and p.channel) else 2440
        with self._lock:
            self._last = "%s ch%s" % (p.frame_type, p.channel or "?")
        self._fire([(rf_note(mhz), rssi_amp(p.rssi))], spread=0.0)

    def _on_esb(self, d):
        # ESB devices carry no RSSI; a vulnerable (injectable) one clicks louder
        # so the dangerous ones stand out in the texture.
        with self._lock:
            self._last = (d.address or "?")[:16]
        amp = 1.0 if getattr(d, "vulnerable", False) else 0.6
        self._fire([(addr_note(d.address or ""), amp)], spread=0.03)

    def read(self):
        rate = self._rate_now()
        lo, hi = self._rate.update(rate)
        with self._lock:
            last = self._last
        rows = [("mode", self._mode_label()), ("last", last)]
        return Reading(rate, lo, hi, unit="hits/s", rows=rows, amp=0.0)

    def status(self):
        if self._mode and self._mode not in self._CAP_MODES:
            return "flash the dongle to a capture mode (ble/zigbee/esb)"
        return "nrf52 %s" % self._mode_label()

    def stop(self):
        self._stop.set()
        t, self._thread = self._thread, None
        if t:
            t.join(timeout=1.0)


# Menu order. Radios grouped together after the SDR.
SOURCES = [MagSource(), MotionSource(), TiltSource(), LightSource(),
           SdrSource(), SubghzSource(), WifiSource(), BluetoothSource(),
           Nrf52Source(), NfcSource(), IrSource()]
