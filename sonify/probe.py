"""probe.py: near-field probe hunting for sonify.

A near-field probe (a small H-field loop or an E-field tip on the SDR's SMA
socket) is a deaf antenna on purpose: it only hears what is a few millimetres
away. Hold it over a circuit board and you hear that board's clocks, its
switching supply, its data lines; lift it into the air and it goes quiet. That
makes it the tool for "what on this thing is leaking RF, and where exactly?".

How the engine works, in the order you use it:

  zero   With the probe in the air, it sweeps the range twice and keeps the
         loudest it heard per 25 kHz cell. That is the room: FM stations, the
         Zero's own noise, the dongle's spurs. Everything after is measured
         as *excess* over it, so only what the probe is near shows up.
  scan   Sweeps the range over and over. Each cell's excess is the live
         picture; a max-hold keeps the worst seen since the zero. Hotspots
         (peaks of the max-hold, up to 9, numbered low to high) are what you
         pick from, each with a guess at what it is (a clock harmonic, a
         transmitter band, broadband switching noise).
  lock   Stays on one hotspot and measures it ~30 times a second, so you can
         move the probe and hear the level change at once.

What you hear (`a` cycles): by default the emissions themselves, shifted down
by whole octaves (frequency / 2^n, 17 for 24-500 MHz), so 48 MHz plays at
366 Hz and a 24 MHz clock's harmonics land as one harmonic note. Scanning,
every cell over the room is a partial and the sweep plays through them;
locked, the target's own AM (data, mains ripple, keying) rides on its pitch.
"signal" is the plain AM demodulation, "tone" a level detector (an octave
per 10 dB).

One process owns the dongle the whole time through librtlsdr (ctypes): sweep
hops and the lock retune without closing the device, which is what wedged the
V4L before (see rtlsdr.py). Under FAKE (headless, no CP0_REAL) a simulated
circuit board stands in, so the whole thing previews and self-tests off-device.

This module never draws and never opens the audio device. Tunables are at the
top.
"""
import collections
import ctypes
import ctypes.util
import math
import os
import random
import threading
import time

import numpy as np

import engine as _eng                    # the shared octave synth (this app)

try:
    from scipy import fft as _fft        # ~1.5x numpy's FFT on the Zero
except Exception:  # noqa: BLE001
    _fft = np.fft

try:
    import rtlsdr                       # the shared front door to the dongle (SDK)
except Exception:  # noqa: BLE001
    rtlsdr = None

try:
    import cp0
    _HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return _HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()

# ------------------------------------------------------------------ tunables
# Ranges `b` cycles through (label, lo MHz, hi MHz). The V4L's tuner starts at
# 24 MHz; a switching supply's fundamental (0.3-3 MHz) sits below that, but its
# harmonics reach well into the first range. Wider = a slower pass.
RANGES = [("24-500 MHz", 24.0, 500.0),
          ("24-200 MHz", 24.0, 200.0),
          ("24-1000 MHz", 24.0, 1000.0),
          ("400-1750 MHz", 400.0, 1750.0)]

FS = 2_048_000          # I/Q sample rate (Hz), the same in every state
USE_HZ = 1_600_000      # the clean middle of each hop (the edges roll off)
N_FFT = 2048            # 1 kHz bins
AVG = 4                 # FFTs averaged per measurement (8192 samples, 4 ms)
CELL_HZ = 25_000        # resolution of the baseline / excess grid
GAINS_DB = (0, 10, 20, 30, 40)   # `g` cycles these; the tuner picks its nearest
GAIN_DEFAULT = 20       # near-field signals are strong; 40 clips next to a board

ZERO_PASSES = 1         # sweeps that make the baseline (max per cell); 2 = steadier, twice as long
HOT_DB = 6.0            # excess that counts as "something is here"
HOTSPOTS = 9            # most hotspots listed
HOT_SEP_HZ = 300_000    # two hotspots closer than this are one
SETTLE_S = 0.005        # after a retune, before the samples count
DUMP_BYTES = 8192       # stale samples thrown away after a retune

IF_HZ = FS // 8         # lock: the target sits this far above the tuned centre
DECIM = FS // 16000     # lock: boxcar decimation to 16 kHz audio (128)
LOCK_BLOCK = 16384      # lock: samples per block (8 ms)
LEVEL_EVERY = 4         # lock: measure the level on every Nth block (~30 Hz)
FOLLOW_CELLS = 4        # lock: how far (cells) the peak may drift and still be followed
CLIP_FRAC = 0.01        # this share of raw samples at the rails = "too strong"

PING_GAP_S = 0.025      # scan: at most ~40 pings a second
HIST_N = 300            # lock: level history kept for the sparkline (~10 s)

# The octave sound (the default): every emission is played at its own frequency
# divided by 2^n, so 48 MHz / 2^17 = 366 Hz. Dividing by a power of two keeps
# every ratio, so a clock's harmonics land as one harmonic note (a buzz with a
# pitch), two clocks a little apart beat, and switching hash becomes a cluster.
SOUNDS = ("octave", "signal", "tone")   # `a` cycles: octave-shifted / AM-demodulated / level tone
AUDIO_RATE = 16000
OCT_CENTER_HZ = 700.0   # the auto shift puts the middle of the range near this pitch
OCT_OFFSETS = (0, 1, -1)  # `o` cycles: auto, an octave lower, an octave higher
OCT_LO_HZ, OCT_HI_HZ = 60.0, 7000.0   # partials outside this are not played
OCT_FLOOR_DB = 4.0      # excess a cell needs to sound
OCT_PARTIALS = 16       # scan: most partials at once (the strongest)
OCT_SEP = 0.012         # scan: partials closer than this share of their pitch merge (~1/5 tone)
OCT_FRESH_S = 0.3       # scan: a cell the sweep just measured rings louder for this long
OCT_ACCENT = 1.2        # scan: how much louder (x1+this) a fresh cell rings
OCT_LOCK_PARTIALS = 6   # lock: partials from the +-800 kHz around the target
OCT_DEPTH = 1.0         # lock: how much of the emission's own AM rides on the pitch

# What a clock at this frequency usually is (MHz, name). Used for guesses only.
KNOWN_CLOCKS = [(8.0, "microcontroller"), (12.0, "USB"), (16.0, "microcontroller"),
                (19.2, "Pi / SoC"), (24.0, "USB / SoC"), (25.0, "ethernet"),
                (26.0, "phone / Wi-Fi"), (27.0, "video"), (32.0, "Bluetooth / MCU"),
                (33.333, "PC bus"), (38.4, "phone / SoC"), (40.0, "Wi-Fi"),
                (48.0, "USB"), (50.0, "ethernet"), (54.0, "Pi 4/5"),
                (74.25, "HDMI 720p"), (100.0, "PCIe"), (125.0, "gigabit ethernet"),
                (148.5, "HDMI 1080p")]

# Bands where a narrow carrier is probably a transmitter (lo, hi MHz, guess).
TX_BANDS = [(26.96, 27.41, "transmitter? 27 MHz CB / RC"),
            (40.66, 40.70, "transmitter? 40 MHz ISM"),
            (144.0, 148.0, "transmitter? 2 m ham"),
            (151.8, 154.6, "transmitter? MURS / business"),
            (314.0, 316.0, "transmitter? 315 remote / TPMS"),
            (418.0, 418.2, "transmitter? 418 MHz remote"),
            (420.0, 433.0, "transmitter? 70 cm ham"),
            (433.05, 434.79, "transmitter? 433 ISM: remote, sensor, bug"),
            (446.0, 446.2, "transmitter? PMR446 walkie-talkie"),
            (462.55, 467.72, "transmitter? FRS / GMRS radio"),
            (663.0, 698.0, "a phone? 600 MHz uplink"),
            (699.0, 716.0, "a phone? 700 MHz uplink"),
            (777.0, 787.0, "a phone? 700 MHz uplink"),
            (824.0, 849.0, "a phone? 850 MHz uplink"),
            (863.0, 870.0, "transmitter? 868 ISM: LoRa, alarm"),
            (880.0, 915.0, "a phone? GSM 900 uplink"),
            (902.0, 928.0, "transmitter? 915 ISM: LoRa, meter"),
            (1710.0, 1785.0, "a phone? 1800 MHz uplink")]


# ------------------------------------------------------------------ sound maps
# Pure functions, so sonify's sound and the tests agree.
def tone_hz(excess_db):
    """Lock tone: an octave per 10 dB of excess, from 180 Hz at nothing."""
    e = max(0.0, min(42.0, float(excess_db)))
    return 180.0 * 2.0 ** (e / 10.0)


def tone_amp(excess_db):
    """Lock loudness 0..1: silent in the air, full from about 6 dB up."""
    t = (float(excess_db) - 1.0) / 5.0
    t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
    return t * t * (3.0 - 2.0 * t)


def ping_hz(pos):
    """Scan ping: where the hit sits in the range (0..1), low to high."""
    p = max(0.0, min(1.0, float(pos)))
    return 220.0 * (2400.0 / 220.0) ** p


def ping_amp(excess_db):
    """Scan ping loudness: 0.25 at the threshold, 1.0 from 30 dB."""
    t = (float(excess_db) - HOT_DB) / (30.0 - HOT_DB)
    return 0.25 + 0.75 * (0.0 if t < 0.0 else 1.0 if t > 1.0 else t)


def octave_auto(lo_mhz, hi_mhz):
    """How many octaves down puts the range's (geometric) middle near
    OCT_CENTER_HZ. 24-500 MHz -> 17: 183 Hz to 3.8 kHz."""
    mid = math.sqrt(lo_mhz * hi_mhz) * 1e6
    return int(round(math.log2(mid / OCT_CENTER_HZ)))


def octave_hz(mhz, n):
    """An RF frequency n octaves down."""
    return float(mhz) * 1e6 / (2.0 ** n)


def octave_amp(excess_db):
    """Octave partial loudness 0..1, straight in dB: silent at the floor,
    full from 30 dB, so closer is louder the way it sounds."""
    t = (float(excess_db) - OCT_FLOOR_DB + 2.0) / 28.0
    return 0.0 if t < 0.0 else 1.0 if t > 1.0 else t


# ------------------------------------------------------------------ guesses
def _tol_mhz(f):
    return max(0.03, 2.5e-4 * f)


def find_comb(freqs):
    """The clock whose harmonics explain the most hotspots: (f0, teeth) or
    (None, 0). Candidates: the known clocks, and the spacing between hotspots."""
    fs = sorted(freqs)
    if len(fs) < 3:
        return None, 0
    cands = {c for c, _ in KNOWN_CLOCKS}
    for a, b in zip(fs, fs[1:]):
        if b - a >= 4.0:
            cands.add(round(b - a, 3))
    best, best_n = None, 0
    for f0 in sorted(cands, reverse=True):          # ties go to the higher clock
        n = sum(1 for f in fs
                if f / f0 >= 0.98 and abs(f - round(f / f0) * f0) <= _tol_mhz(f))
        known = any(abs(f0 - c) < 0.01 for c, _ in KNOWN_CLOCKS)
        if n > best_n or (n == best_n and n and known and best is not None
                          and not any(abs(best - c) < 0.01 for c, _ in KNOWN_CLOCKS)):
            best, best_n = f0, n
    return (best, best_n) if best_n >= 3 else (None, 0)


def clock_name(f0):
    for c, name in KNOWN_CLOCKS:
        if abs(f0 - c) < 0.01:
            return name
    return ""


def explain(f, width_hz, comb, broad=False):
    """A short guess at what one hotspot is. `comb` is find_comb()'s result;
    `broad` marks a raised stretch rather than a peak. Every answer is a guess
    and reads like one."""
    if broad:
        return "broadband: switching supply, motor or LED driver?"
    f0, _n = comb
    if f0 and f / f0 >= 0.98 and abs(f - round(f / f0) * f0) <= _tol_mhz(f):
        k = int(round(f / f0))
        name = clock_name(f0)
        head = ("%s MHz clock" % _mhz(f0)) if k == 1 else ("x%d of %s MHz" % (k, _mhz(f0)))
        return head + (" · %s?" % name if name else " · a clock?")
    if width_hz <= 100_000:
        for lo, hi, guess in TX_BANDS:
            if lo <= f <= hi:
                return guess
    if width_hz >= 1_000_000:
        return "broadband: switching supply, motor or LED driver?"
    return "narrow emission" if width_hz <= 100_000 else "wide emission"


def _mhz(f):
    s = "%.3f" % f
    return s.rstrip("0").rstrip(".")


# ------------------------------------------------------------------ the radio
_LIB_PATHS = ("/usr/local/lib/rtlsdr-blog/librtlsdr.so.0",   # the V4L needs the blog fork
              "/usr/local/lib/rtlsdr-blog/librtlsdr.so",
              "librtlsdr.so.0", "librtlsdr.so")

_CB = ctypes.CFUNCTYPE(None, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_uint32, ctypes.c_void_p)


class RtlRadio:
    """librtlsdr through ctypes: one open handle for the whole session."""

    def __init__(self):
        self.lib = None
        self.dev = ctypes.c_void_p()
        self._cb = None
        self.gain_db = None

    def open(self, gain_db):
        """Returns "" on success, else a short reason for the screen."""
        lib = None
        for p in _LIB_PATHS + ((ctypes.util.find_library("rtlsdr") or ""),):
            if not p:
                continue
            try:
                lib = ctypes.CDLL(p)
                break
            except OSError:
                continue
        if lib is None:
            return "no librtlsdr"
        V, U32, I = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int
        lib.rtlsdr_get_device_count.restype = U32
        lib.rtlsdr_open.argtypes = [ctypes.POINTER(V), U32]
        for name, args in (("rtlsdr_close", [V]), ("rtlsdr_set_center_freq", [V, U32]),
                           ("rtlsdr_set_sample_rate", [V, U32]),
                           ("rtlsdr_set_tuner_gain_mode", [V, I]),
                           ("rtlsdr_set_tuner_gain", [V, I]),
                           ("rtlsdr_set_agc_mode", [V, I]), ("rtlsdr_reset_buffer", [V]),
                           ("rtlsdr_cancel_async", [V]),
                           ("rtlsdr_get_tuner_gains", [V, ctypes.POINTER(I)]),
                           ("rtlsdr_read_sync", [V, V, I, ctypes.POINTER(I)]),
                           ("rtlsdr_read_async", [V, _CB, V, U32, U32])):
            getattr(lib, name).argtypes = args
            getattr(lib, name).restype = I
        self.lib = lib
        if lib.rtlsdr_get_device_count() < 1:
            return "no dongle"
        if lib.rtlsdr_open(ctypes.byref(self.dev), 0) != 0 or not self.dev:
            self.dev = ctypes.c_void_p()
            return "can't open the dongle"
        lib.rtlsdr_set_sample_rate(self.dev, FS)
        lib.rtlsdr_set_agc_mode(self.dev, 0)
        self.set_gain(gain_db)
        lib.rtlsdr_reset_buffer(self.dev)
        return ""

    def set_gain(self, gain_db):
        lib = self.lib
        lib.rtlsdr_set_tuner_gain_mode(self.dev, 1)                 # manual
        n = lib.rtlsdr_get_tuner_gains(self.dev, None)
        tenths = int(gain_db * 10)
        if n > 0:
            arr = (ctypes.c_int * n)()
            lib.rtlsdr_get_tuner_gains(self.dev, arr)
            tenths = min(list(arr), key=lambda g: abs(g - tenths))
        lib.rtlsdr_set_tuner_gain(self.dev, tenths)
        self.gain_db = tenths / 10.0

    def tune(self, hz):
        self.lib.rtlsdr_set_center_freq(self.dev, int(hz))
        time.sleep(SETTLE_S)
        self.read_bytes(DUMP_BYTES)

    def read_bytes(self, n):
        n = (int(n) + 511) // 512 * 512                    # USB transfers come in 512 B
        buf = ctypes.create_string_buffer(n)
        got = ctypes.c_int(0)
        if self.lib.rtlsdr_read_sync(self.dev, buf, n, ctypes.byref(got)) != 0:
            return b""
        return buf.raw[:got.value]

    def stream(self, on_bytes):
        """Blocks, calling on_bytes(bytes) per block, until cancel()."""
        def cb(ptr, n, _ctx):
            try:
                on_bytes(ctypes.string_at(ptr, n))
            except Exception:  # noqa: BLE001 - never raise into C
                pass
        self._cb = _CB(cb)                                  # keep it alive while C holds it
        self.lib.rtlsdr_reset_buffer(self.dev)
        self.lib.rtlsdr_read_async(self.dev, self._cb, None, 8, LOCK_BLOCK * 2)
        self._cb = None
        self.lib.rtlsdr_reset_buffer(self.dev)             # sweeps read sync again

    def cancel(self):
        if self.lib is not None and self.dev:
            self.lib.rtlsdr_cancel_async(self.dev)

    def close(self):
        if self.lib is not None and self.dev:
            self.lib.rtlsdr_close(self.dev)
        self.dev = ctypes.c_void_p()


class FakeRadio:
    """A simulated circuit board under the probe, so everything runs off-device.

    The room (always there, so the zero cancels it): three FM stations and a
    weak comb like the Zero's own. The board (scaled by `proximity`, which the
    engine drives): a 24 MHz clock with harmonics, a 433.92 MHz transmitter
    that bursts, and broadband switching hash over 30-90 MHz."""

    NOISE = 0.02

    def __init__(self):
        self.center = 100e6
        self.gain_db = GAIN_DEFAULT
        self.proximity = 0.0
        self.hold_air = False         # tests: keep the probe in the air
        self._t0 = time.monotonic()
        self._n = 0
        self._streaming = False
        self._rng = np.random.default_rng(7)

    def open(self, gain_db):
        self.gain_db = gain_db
        return ""

    def set_gain(self, gain_db):
        self.gain_db = gain_db

    def tune(self, hz):
        self.center = float(hz)
        time.sleep(0.006)                                   # roughly a real hop

    def _emitters(self):
        t = time.monotonic() - self._t0
        p = self.proximity
        out = [(94.3e6, 12.0, 0), (101.1e6, 8.0, 0), (103.9e6, 15.0, 0)]
        out += [(k * 882_400.0, 0.0, 0) for k in range(140, 160)]
        if p > 0:
            for k in range(1, 40):                         # 24 MHz clock comb
                f = 24e6 * k
                lvl = 16.0 - 0.4 * k                        # ~+35 dB excess at x2 when touching
                if lvl > 0:
                    out.append((f, lvl + 20 * math.log10(p + 1e-3), 1))
            if (t % 2.0) < 0.4:                            # a bursting transmitter
                out.append((433.92e6, 20.0 + 20 * math.log10(p + 1e-3), 0))
        return [(f, d, am) for f, d, am in out if d > -10]

    def _iq(self, n):
        t = (self._n + np.arange(n)) / FS
        self._n += n
        x = (self._rng.standard_normal(n) + 1j * self._rng.standard_normal(n)) * self.NOISE
        g = 10 ** ((self.gain_db - GAIN_DEFAULT) / 20.0)
        lo, hi = self.center - FS / 2, self.center + FS / 2
        for f, db, am in self._emitters():
            if lo < f < hi:
                a = self.NOISE * 10 ** (db / 20.0)
                env = 1.0
                if am:                                     # a data pattern on the clock
                    env = 0.6 + 0.4 * np.sign(np.sin(2 * np.pi * 900 * t)
                                              * np.sin(2 * np.pi * 7 * t))
                x = x + a * env * np.exp(2j * np.pi * (f - self.center) * t)
        if self.proximity > 0 and lo < 90e6 and hi > 30e6:  # switching hash
            x = x + self._rng.standard_normal(n) * self.NOISE * 3.0 * self.proximity
        x = x * g
        return x

    def read_bytes(self, n):
        x = self._iq(int(n) // 2)
        u = np.clip(np.stack([x.real, x.imag], axis=1).ravel() * 127.5 + 127.5, 0, 255)
        return u.astype(np.uint8).tobytes()

    def stream(self, on_bytes):
        self._streaming = True
        while self._streaming:
            on_bytes(self.read_bytes(LOCK_BLOCK * 2))
            time.sleep(LOCK_BLOCK / FS)

    def cancel(self):
        self._streaming = False

    def close(self):
        self._streaming = False


# ------------------------------------------------------------------ DSP
_WIN = np.hanning(N_FFT).astype(np.float32)


def iq_from_bytes(raw):
    u = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
    return ((u[0::2] - 127.5) + 1j * (u[1::2] - 127.5)) / 127.5


def clip_share(raw):
    u = np.frombuffer(raw, dtype=np.uint8)
    if not len(u):
        return 0.0
    return float(np.count_nonzero((u <= 1) | (u >= 254))) / len(u)


def power_db(iq):
    """AVG Hann-windowed FFTs averaged, fftshifted, as linear power (N_FFT
    bins). Named for what it feeds: _measure takes the log of what it keeps."""
    m = min(AVG, len(iq) // N_FFT)
    if m < 1:
        return None
    X = _fft.fft(iq[:m * N_FFT].reshape(m, N_FFT).astype(np.complex64) * _WIN, axis=1)
    return np.fft.fftshift((X.real * X.real + X.imag * X.imag).mean(axis=0))


# ------------------------------------------------------------------ the engine
class Hotspot:
    __slots__ = ("cell", "mhz", "excess", "width_hz", "guess", "ref_db", "broad")

    def __init__(self, cell, mhz, excess, width_hz, broad=False):
        self.cell, self.mhz, self.excess, self.width_hz = cell, mhz, excess, width_hz
        self.broad = broad
        self.guess = ""
        self.ref_db = None


class Probe:
    """The near-field hunter. start() spawns the worker; the UI reads the
    public fields and calls the verbs (zero, lock, unlock, next_hot, ...)."""

    def __init__(self, fake=None, range_i=0, gain_db=GAIN_DEFAULT):
        self.fake = FAKE if fake is None else fake
        self.radio = FakeRadio() if self.fake else RtlRadio()
        self.range_i = range_i
        self.gain_db = gain_db
        self.error = ""               # short reason there's no radio, or ""
        self.state = "zero"           # zero | scan | lock
        self.sound = SOUNDS[0]        # octave | signal | tone (see SOUNDS)
        self.oct_offset = 0           # added to the auto octave shift (`o`)
        self.clip = False             # the ADC is clipping: less gain
        self.passes = 0               # scan passes since the zero
        self.zero_progress = 0.0      # 0..1 through the zero sweeps
        self.sweep_pos = 0.0          # where the current pass is, 0..1
        self.hotspots = []
        self.sel = 0
        self.comb = (None, 0)
        self.level = 0.0              # lock: excess dB, smoothed
        self.peak = 0.0               # lock: highest since the lock
        self.lock_mhz = 0.0           # lock: the followed peak's exact frequency
        self.lock_ref = None          # lock: the reference trace's excess at that cell
        self.hist = collections.deque(maxlen=HIST_N)
        self._lock = threading.Lock()
        self._pings = []
        self._audio = bytearray()
        self._new_high = False
        self._want = None             # ("zero",) | ("lock", cell) | ("scan",) | ("gain", db) | ("range", i)
        self._quit = False
        self._thr = None
        self._claimed = False
        self._dc = 0.0
        self._clip_seen = False
        self._dirty = False           # hotspots need regrouping
        self._env = np.zeros(0, dtype=np.float32)   # lock: the emission's envelope, 16 kHz
        self._lock_parts = []         # lock: [(cell, excess)] around the target
        self._synth = None            # the octave sound (engine.Synth), made on first render
        self._t_fake = time.monotonic()
        self._setup_grid()

    # ---- grid ------------------------------------------------------------
    def _setup_grid(self):
        _label, lo, hi = RANGES[self.range_i]
        self.lo_hz, self.hi_hz = lo * 1e6, hi * 1e6
        self.ncells = int((self.hi_hz - self.lo_hz) // CELL_HZ)
        self.base = np.full(self.ncells, np.nan, dtype=np.float32)
        self.live = np.zeros(self.ncells, dtype=np.float32)       # excess, latest pass
        self.maxhold = np.zeros(self.ncells, dtype=np.float32)    # excess, worst since zero
        self._live_t = np.zeros(self.ncells, dtype=np.float64)    # when each cell was last measured
        self.ref = None                                           # a marked maxhold, or None
        self._zero_acc = np.full(self.ncells, -np.inf, dtype=np.float32)
        half = USE_HZ / 2
        self.centers = list(np.arange(self.lo_hz + half, self.hi_hz + half, USE_HZ))
        self._hop = 0
        self.hotspots, self.sel, self.comb = [], 0, (None, 0)
        self.passes, self.zero_progress, self.sweep_pos = 0, 0.0, 0.0

    @property
    def range_label(self):
        return RANGES[self.range_i][0]

    def cell_mhz(self, cell):
        return (self.lo_hz + (cell + 0.5) * CELL_HZ) / 1e6

    # ---- lifecycle -------------------------------------------------------
    @staticmethod
    def present():
        if FAKE:
            return True
        return bool(rtlsdr and rtlsdr.present())

    @staticmethod
    def busy():
        if FAKE or rtlsdr is None:
            return ""
        st = rtlsdr.status(tools=())
        return (st["busy_by"] or "another app") if st["busy"] else ""

    def start(self):
        if not self.fake:
            if rtlsdr is not None:
                who = rtlsdr.claim("sonify")
                if who:
                    self.error = "busy: %s" % who
                    return False
                self._claimed = True
                st = rtlsdr.status(tools=())
                if st["busy"]:
                    self.error = "busy: %s" % (st["busy_by"] or "another app")
                    self._release()
                    return False
            err = self.radio.open(self.gain_db)
            if err:
                self.error = err
                self._release()
                return False
        else:
            self.radio.open(self.gain_db)
        self._quit = False
        self._thr = threading.Thread(target=self._run, daemon=True)
        self._thr.start()
        return True

    def stop(self):
        self._quit = True
        self.radio.cancel()
        t, self._thr = self._thr, None
        if t is not None:
            t.join(timeout=3.0)
        try:
            self.radio.close()
        except Exception:  # noqa: BLE001
            pass
        self._release()

    def _release(self):
        if self._claimed and rtlsdr is not None:
            rtlsdr.release()
        self._claimed = False

    # ---- verbs (UI thread) -----------------------------------------------
    def zero(self):
        """Forget the room and learn it again (probe in the air)."""
        self._ask(("zero",))

    def lock(self, i=None):
        if not self.hotspots:
            return False
        if i is not None:
            self.sel = max(0, min(len(self.hotspots) - 1, i))
        self._ask(("lock", self.hotspots[self.sel].cell))
        return True

    def unlock(self):
        self._ask(("scan",))

    def next_hot(self, d):
        if not self.hotspots:
            return
        self.sel = (self.sel + d) % len(self.hotspots)
        if self.state == "lock":
            self._ask(("lock", self.hotspots[self.sel].cell))

    def cycle_gain(self):
        i = GAINS_DB.index(self.gain_db) if self.gain_db in GAINS_DB else 0
        self._ask(("gain", GAINS_DB[(i + 1) % len(GAINS_DB)]))

    def cycle_range(self):
        self._ask(("range", (self.range_i + 1) % len(RANGES)))

    def cycle_sound(self):
        """octave -> signal -> tone -> octave."""
        self.sound = SOUNDS[(SOUNDS.index(self.sound) + 1) % len(SOUNDS)]
        with self._lock:
            self._audio = bytearray()
            self._env = np.zeros(0, dtype=np.float32)

    def cycle_octave(self):
        """auto -> an octave lower -> an octave higher -> auto."""
        i = OCT_OFFSETS.index(self.oct_offset) if self.oct_offset in OCT_OFFSETS else 0
        self.oct_offset = OCT_OFFSETS[(i + 1) % len(OCT_OFFSETS)]

    @property
    def octaves(self):
        """How many octaves down the octave sound plays RF (17 for 24-500)."""
        _l, lo, hi = RANGES[self.range_i]
        return octave_auto(lo, hi) + self.oct_offset

    # ---- the octave sound (UI thread) ------------------------------------
    def _octave_targets(self):
        """{partial key: (Hz, amp)} for what should sound right now."""
        n = self.octaves
        out = {}
        if self.state == "lock":
            for c, ex in self._lock_parts:
                hz = octave_hz(self.cell_mhz(c), n)
                if OCT_LO_HZ <= hz <= OCT_HI_HZ:
                    out[c] = (hz, octave_amp(ex))
            return out
        if self.state != "scan":
            return out
        ex = self.live
        hot = np.flatnonzero(ex >= OCT_FLOOR_DB)
        if not len(hot):
            return out
        order = hot[np.argsort(ex[hot])[::-1][:400]]
        now = time.monotonic()
        taken = []
        for c in order:
            f = self.cell_mhz(int(c))
            if all(abs(f - g) > OCT_SEP * g for g in taken):
                taken.append(f)
                hz = octave_hz(f, n)
                if OCT_LO_HZ <= hz <= OCT_HI_HZ:
                    fresh = max(0.0, 1.0 - (now - self._live_t[c]) / OCT_FRESH_S)
                    out[int(c)] = (hz, octave_amp(ex[c]) * (1.0 + OCT_ACCENT * fresh))
                if len(taken) >= OCT_PARTIALS:
                    break
        return out

    def _take_env(self, n):
        """n samples of the locked emission's envelope (1.0 = its average);
        short reads hold the last value, backlog past 0.3 s is dropped."""
        with self._lock:
            e = self._env
            if len(e) > AUDIO_RATE * 0.3:
                e = e[-int(AUDIO_RATE * 0.15):]
            got, self._env = e[:n], e[n:]
        if len(got) < n:
            last = got[-1] if len(got) else 1.0
            got = np.concatenate([got, np.full(n - len(got), last, dtype=np.float32)])
        return got

    def render(self, n):
        """n samples (float32, 16 kHz, within +-0.9) of the octave sound: each
        emission as a partial at its frequency / 2^octaves, as loud as its
        excess. Scanning, the sweep plays through them; locked, the target's
        own AM (data, mains ripple, keying) rides on its pitch."""
        n = int(n)
        if n <= 0:
            return np.zeros(0, dtype=np.float32)
        if self._synth is None:
            self._synth = _eng.Synth(AUDIO_RATE)
        parts = {k: (hz, a, 0.0) for k, (hz, a) in self._octave_targets().items()}
        env = None
        if self.state == "lock":
            env = 1.0 + OCT_DEPTH * (self._take_env(n) - 1.0)
        return self._synth.render(n, parts, env)

    def mark_ref(self):
        """Before a fix: the worst so far becomes the reference and the hold
        starts fresh, so after the fix each hotspot shows how much it dropped.
        Again clears the reference."""
        if self.ref is not None:
            self.ref = None
        else:
            self.ref = self.maxhold.copy()
            self.maxhold[:] = 0
            self.peak = 0.0
        if self.state == "lock":
            c = self._lock_cell
            self.lock_ref = (float(self.ref[max(0, c - 1):c + 2].max())
                             if self.ref is not None else None)
        self._dirty = True

    def _ask(self, cmd):
        self._want = cmd
        if self.state == "lock":
            self.radio.cancel()                    # the stream returns; the worker reads _want

    # ---- feeds for the sound (UI thread) ---------------------------------
    def take_pings(self):
        with self._lock:
            out, self._pings = self._pings, []
        return [(pos, db) for pos, db, _t in out]

    def take_audio(self, nframes):
        """Up to nframes of raw lock audio (s16 mono, 16 kHz). Drops backlog
        beyond 0.3 s so it never lags behind the probe."""
        with self._lock:
            if len(self._audio) > 16000 * 2 * 0.3:
                del self._audio[:len(self._audio) - int(16000 * 2 * 0.15)]
            n = min(len(self._audio), nframes * 2) // 2 * 2
            out = bytes(self._audio[:n])
            del self._audio[:n]
        return out

    def take_new_high(self):
        h, self._new_high = self._new_high, False
        return h

    # ---- the worker ------------------------------------------------------
    def _run(self):
        try:
            while not self._quit:
                self._apply_want()
                if self.state == "lock":
                    self._lock_session()
                else:
                    self._hop_once()
        except Exception as e:  # noqa: BLE001 - say why instead of going silent
            self.error = "radio stopped: %s" % type(e).__name__

    def _apply_want(self):
        w, self._want = self._want, None
        if w is None:
            return
        if w[0] == "zero":
            self._start_zero()
        elif w[0] == "scan":
            if self.state == "lock":
                self.state = "scan"
                self.clip = False
        elif w[0] == "lock":
            self._lock_cell = w[1]
            self._lock_parts = []
            self.level = self.peak = 0.0
            self.hist.clear()
            self.state = "lock"
        elif w[0] == "gain":
            self.gain_db = w[1]
            self.radio.set_gain(self.gain_db)
            self._start_zero()
        elif w[0] == "range":
            self.range_i = w[1]
            self._setup_grid()
            self._start_zero()

    def _start_zero(self):
        self.state = "zero"
        self.base[:] = np.nan
        self._zero_acc[:] = -np.inf
        self.live[:] = 0
        self.maxhold[:] = 0
        self.ref = None
        self.hotspots, self.sel, self.comb = [], 0, (None, 0)
        self.passes, self.zero_progress, self._hop = 0, 0.0, 0
        self.clip = False

    def _fake_proximity(self):
        """FAKE: the probe in the air while zeroing, then waved over the board."""
        if not self.fake:
            return
        if self.state == "zero" or self.radio.hold_air:
            self.radio.proximity = 0.0
            self._t_fake = time.monotonic()
        else:
            ph = (time.monotonic() - self._t_fake) / 9.0 * 2 * math.pi
            self.radio.proximity = (0.55 - 0.45 * math.cos(ph)) ** 2

    def _measure(self, raw, center):
        """Raw bytes at `center` -> (first cell, cell dB values) over the
        hop's clean middle, max-pooled from 1 kHz bins into 25 kHz cells."""
        if clip_share(raw) > CLIP_FRAC:
            self._clip_seen = True
        p = power_db(iq_from_bytes(raw))
        if p is None:
            return None, None
        binhz = FS / N_FFT
        f = center + (np.arange(N_FFT) - N_FFT // 2) * binhz
        keep = np.abs(f - center) <= USE_HZ / 2
        keep[N_FFT // 2 - 2:N_FFT // 2 + 3] = False              # the DC spike
        f, p = f[keep], 10.0 * np.log10(p[keep] + 1e-12)
        cells = np.floor((f - self.lo_hz) / CELL_HZ).astype(int)
        ok = (cells >= 0) & (cells < self.ncells)
        if not ok.any():
            return None, None
        cells, p = cells[ok], p[ok]
        c0 = int(cells[0])
        starts = np.r_[0, np.flatnonzero(np.diff(cells)) + 1]     # cells rise monotonically
        out = np.full(int(cells[-1]) - c0 + 1, -np.inf, dtype=np.float32)
        out[cells[starts] - c0] = np.maximum.reduceat(p, starts)
        return c0, out

    def _hop_once(self):
        self._fake_proximity()
        center = self.centers[self._hop]
        self.radio.tune(center)
        raw = self.radio.read_bytes(N_FFT * AVG * 2)
        c0, vals = self._measure(raw, center)
        if vals is not None:
            sl = slice(c0, c0 + len(vals))
            if self.state == "zero":
                np.maximum(self._zero_acc[sl], vals, out=self._zero_acc[sl])
            else:
                ex = np.maximum(0.0, vals - self.base[sl])
                ex = np.nan_to_num(ex, nan=0.0, posinf=0.0, neginf=0.0)
                self.live[sl] = ex
                self._live_t[sl] = time.monotonic()
                np.maximum(self.maxhold[sl], ex, out=self.maxhold[sl])
                top = float(ex.max()) if len(ex) else 0.0
                if top >= HOT_DB:
                    pos = (center - self.lo_hz) / (self.hi_hz - self.lo_hz)
                    with self._lock:
                        if not self._pings or time.monotonic() - self._pings[-1][2] > PING_GAP_S:
                            self._pings.append((pos, top, time.monotonic()))
        self._hop += 1
        if self.state == "scan" and (self._dirty or self._hop % 40 == 0):
            self._dirty = False
            self._regroup()                                        # hotspots show up mid-pass
        n = len(self.centers)
        self.sweep_pos = self._hop / n
        if self.state == "zero":
            self.zero_progress = (self.passes * n + self._hop) / (ZERO_PASSES * n)
        if self._hop >= n:                                         # a pass is done
            self._hop = 0
            self.clip, self._clip_seen = self._clip_seen, False
            if self.state == "zero":
                self.passes += 1
                if self.passes >= ZERO_PASSES:
                    acc = self._zero_acc
                    self.base[:] = np.where(np.isfinite(acc), acc, np.nan)
                    self.passes = 0
                    self.state = "scan"
                    with self._lock:
                        self._pings.append((-1.0, 0.0, time.monotonic()))   # "ready"
            else:
                self.passes += 1
                self._regroup()
                with self._lock:
                    self._pings.append((-1.0, 0.0, time.monotonic()))       # pass marker

    def _regroup(self):
        """Hotspots from the max-hold, listed low to high. A stretch above
        HOT_DB is one run; inside a wide run (a raised floor: switching hash)
        only peaks standing 8 dB over its median count, and the run itself is
        listed once as broadband. The strongest HOTSPOTS are kept."""
        mh = self.maxhold
        sep = max(1, int(HOT_SEP_HZ // CELL_HZ))
        hot = np.flatnonzero(mh >= HOT_DB)
        if not len(hot):
            self.hotspots = []
            return
        runs, a, b = [], int(hot[0]), int(hot[0])
        for c in hot[1:]:
            c = int(c)
            if c - b <= sep:
                b = c
            else:
                runs.append((a, b))
                a = b = c
        runs.append((a, b))
        spots = []
        wide = int(1_000_000 // CELL_HZ)
        for a, b in runs:
            seg = mh[a:b + 1]
            floor = float(np.median(seg)) if b - a + 1 >= wide else 0.0
            need = max(HOT_DB, floor + 8.0) if floor else HOT_DB
            picked = []
            for i in np.argsort(seg)[::-1]:
                if seg[i] < need or len(picked) >= HOTSPOTS:
                    break
                if all(abs(int(i) - q) > sep for q in picked):
                    picked.append(int(i))
            for i in picked:
                c, v = a + i, float(seg[i])
                lo = i
                while lo > 0 and seg[lo - 1] >= v - 6.0:
                    lo -= 1
                hi = i
                while hi < len(seg) - 1 and seg[hi + 1] >= v - 6.0:
                    hi += 1
                spots.append(Hotspot(c, self.cell_mhz(c), v, (hi - lo + 1) * CELL_HZ))
            if floor >= HOT_DB:
                mid = a + int(np.argmin(np.abs(seg - floor)))
                spots.append(Hotspot(mid, self.cell_mhz(mid), floor,
                                     (b - a + 1) * CELL_HZ, broad=True))
        spots.sort(key=lambda h: (not h.broad, -h.excess))   # a broad stretch always makes the list
        spots = sorted(spots[:HOTSPOTS], key=lambda h: h.mhz)
        for h in spots:
            if self.ref is not None:
                h.ref_db = float(self.ref[max(0, h.cell - 1):h.cell + 2].max())
        self.comb = find_comb([h.mhz for h in spots if not h.broad])
        for h in spots:
            h.guess = explain(h.mhz, h.width_hz, self.comb, h.broad)
        old = self.hotspots[self.sel].mhz if self.hotspots else None
        self.hotspots = spots
        if old is not None and spots:
            self.sel = min(range(len(spots)), key=lambda i: abs(spots[i].mhz - old))
        else:
            self.sel = max(range(len(spots)), key=lambda i: spots[i].excess) if spots else 0

    # ---- lock ------------------------------------------------------------
    def _lock_session(self):
        cell = self._lock_cell
        target = self.lo_hz + (cell + 0.5) * CELL_HZ
        center = target - IF_HZ
        self.radio.tune(center)
        if self.ref is not None:
            self.lock_ref = float(self.ref[max(0, cell - 1):cell + 2].max())
        else:
            self.lock_ref = None
        nco = np.exp(-2j * np.pi * np.arange(LOCK_BLOCK) * IF_HZ / FS).astype(np.complex64)
        k = [0]

        def on_block(raw):
            if self._quit or self._want is not None:
                self.radio.cancel()
                return
            self._fake_proximity()
            if k[0] % LEVEL_EVERY == 0:
                self._lock_level(raw, center, cell)
            k[0] += 1
            if self.sound in ("signal", "octave"):
                iq = iq_from_bytes(raw)
                n = len(iq) // DECIM * DECIM
                if n <= 0:
                    return
                y = (iq[:n] * nco[:n]).reshape(-1, DECIM).mean(axis=1)
                a = np.abs(y)
                self._dc += (float(a.mean()) - self._dc) * 0.1
                if self.sound == "signal":
                    pcm = np.clip((a - self._dc) * 8.0, -1.0, 1.0)
                    with self._lock:
                        self._audio += (pcm * 32767).astype("<i2").tobytes()
                else:                                              # the envelope, 1.0 = average
                    env = np.clip(a / (self._dc + 1e-9), 0.0, 3.0).astype(np.float32)
                    with self._lock:
                        self._env = np.concatenate([self._env, env])

        self.radio.stream(on_block)

    def _lock_level(self, raw, center, cell):
        self._clip_seen = False
        c0, vals = self._measure(raw, center)
        self.clip = self._clip_seen
        if vals is None:
            return
        lo, hi = max(0, cell - FOLLOW_CELLS), min(self.ncells, cell + FOLLOW_CELLS + 1)
        a, b = max(lo, c0), min(hi, c0 + len(vals))
        if a >= b:
            return
        full = vals - self.base[c0:c0 + len(vals)]
        full = np.nan_to_num(full, nan=0.0, posinf=0.0, neginf=0.0)
        parts = []                                                  # the octave sound's partials
        for i in np.argsort(full)[::-1]:
            if full[i] < OCT_FLOOR_DB or len(parts) >= OCT_LOCK_PARTIALS:
                break
            parts.append((c0 + int(i), float(full[i])))
        self._lock_parts = parts
        seg = full[a - c0:b - c0]
        i = int(np.argmax(seg))
        ex = max(0.0, float(seg[i]))
        self.lock_mhz = self.cell_mhz(a + i)
        k = 0.6 if ex > self.level else 0.25                       # fast up, slower down
        self.level += (ex - self.level) * k
        self.hist.append(self.level)
        if self.level > self.peak + 2.0 and self.level >= HOT_DB:
            self._new_high = True
        self.peak = max(self.peak, self.level)
        np.maximum(self.maxhold[a:b], seg.clip(0), out=self.maxhold[a:b])

    # ---- picture helpers (UI thread) -------------------------------------
    def columns(self, n, which="live"):
        """The excess trace squeezed into n columns (max per column)."""
        arr = {"live": self.live, "max": self.maxhold}.get(which)
        if which == "ref":
            arr = self.ref
        if arr is None:
            return None
        edges = np.linspace(0, self.ncells, n + 1).astype(int)
        edges = np.minimum(edges, self.ncells - 1)
        return np.maximum.reduceat(arr, edges[:-1])

    def col_of_mhz(self, mhz, n):
        return int((mhz * 1e6 - self.lo_hz) / (self.hi_hz - self.lo_hz) * n)

    def snapshot(self, path):
        """A PNG of this hunt: max-hold, live, reference, hotspots with their
        guesses. Returns the path."""
        from PIL import Image, ImageDraw
        W_, H_, top, base = 640, 400, 40, 260
        img = Image.new("RGB", (W_, H_), (10, 10, 12))
        d = ImageDraw.Draw(img)
        d.text((10, 8), "near-field probe  %s  gain %d dB  %s" % (
            self.range_label, self.gain_db, time.strftime("%Y-%m-%d %H:%M:%S")),
            fill=(230, 230, 230))
        gw = W_ - 20
        scale = (base - top) / 40.0
        for db in (10, 20, 30, 40):
            y = base - db * scale
            d.line((10, y, 10 + gw, y), fill=(35, 35, 40))
            d.text((12, y - 11), "+%d dB" % db, fill=(90, 90, 95))
        for which, col in (("max", (85, 85, 95)), ("live", (120, 230, 120))):
            cols = self.columns(gw, which)
            for x, v in enumerate(cols):
                if v > 0.5:
                    d.line((10 + x, base, 10 + x, base - min(40.0, v) * scale), fill=col)
        refc = self.columns(gw, "ref")
        if refc is not None:
            for x in range(0, gw, 2):
                d.point((10 + x, base - min(40.0, refc[x]) * scale), fill=(240, 180, 60))
        _l, lo, hi = RANGES[self.range_i]
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            x = 10 + int(frac * (gw - 1))
            d.text((min(x, W_ - 50), base + 4), "%d" % round(lo + frac * (hi - lo)),
                   fill=(130, 130, 135))
        y = base + 24
        for i, h in enumerate(self.hotspots):
            x = 10 + self.col_of_mhz(h.mhz, gw)
            d.text((x - 3, base - min(40.0, h.excess) * scale - 14), str(i + 1),
                   fill=(240, 240, 240))
            if y < H_ - 12:
                d.text((10, y), "%d   %s MHz   +%d dB   %s" % (i + 1, _mhz(h.mhz), h.excess, h.guess),
                       fill=(200, 200, 200))
                y += 13
        os.makedirs(os.path.dirname(path), exist_ok=True)
        img.save(path)
        return path


# ------------------------------------------------------------------ selftest
def selftest():
    """Headless checks on the simulated board. Returns a list of failures."""
    bad = []

    def check(ok, what):
        if not ok:
            bad.append(what)

    # pure maps
    check(abs(tone_hz(0) - 180) < 1e-6 and abs(tone_hz(10) - 360) < 1e-6, "tone_hz octave/10 dB")
    check(tone_amp(0) == 0.0 and tone_amp(10) == 1.0, "tone_amp silent in air, full near")
    check(ping_hz(0) < ping_hz(1), "pings rise with frequency")
    check(octave_auto(24.0, 500.0) == 17 and abs(octave_hz(48.0, 17) - 366.2) < 0.1,
          "48 MHz / 2^17 = 366 Hz")
    check(octave_amp(OCT_FLOOR_DB - 2.0) == 0.0 and octave_amp(30.0) == 1.0, "octave_amp floor..30 dB")
    # guesses
    comb = find_comb([48.0, 72.0, 96.0, 120.0, 433.92])
    check(comb[0] == 24.0 and comb[1] == 4, "comb finds 24 MHz: %r" % (comb,))
    check("USB" in explain(72.0, 25_000, comb), "72 MHz = x3 of 24 USB")
    check(explain(433.92, 25_000, comb).startswith("transmitter?"), "433.92 = transmitter")
    check(explain(836.0, 25_000, (None, 0)).startswith("a phone?"), "836 = a phone")
    check(explain(60.0, 5_000_000, (None, 0)).startswith("broadband"), "wide = broadband")
    check(find_comb([50.0, 433.92]) == (None, 0), "two hotspots make no comb")

    # the engine on the fake board, small range so it is quick
    old = RANGES[:]
    RANGES[:] = [("24-200 MHz", 24.0, 200.0)]
    p = Probe(fake=True)
    p.radio.hold_air = True
    try:
        check(p.start(), "fake start")
        t_end = time.monotonic() + 20
        while p.state == "zero" and time.monotonic() < t_end:
            time.sleep(0.05)
        check(p.state == "scan", "zero finishes into scan")
        check(np.isfinite(p.base).mean() > 0.95, "baseline covers the range")
        t_end = time.monotonic() + 20
        while p.passes < 1 and time.monotonic() < t_end:
            time.sleep(0.05)
        check(p.live.max() < HOT_DB, "the zero cancels the room (live %.1f)" % p.live.max())
        check(not p.hotspots, "no hotspots in the air")
        p.radio.hold_air = False
        p._t_fake = time.monotonic() - 4.5                          # probe right over the board
        t_end = time.monotonic() + 20
        while len(p.hotspots) < 5 and time.monotonic() < t_end:
            time.sleep(0.05)
        check(bool(p.hotspots), "hotspots found")
        fs = [h.mhz for h in p.hotspots]
        check(any(abs(f - 48.0) < 0.1 for f in fs), "48 MHz harmonic found: %r" % fs)
        check(not any(abs(f - 101.1) < 0.2 for f in fs), "FM station zeroed out: %r" % fs)
        check(p.comb[0] == 24.0, "comb = 24 MHz: %r" % (p.comb,))
        n_oct = p.octaves
        check(n_oct == octave_auto(24.0, 200.0), "octaves follow the range")
        buf = p.render(1600)
        check(len(buf) == 1600 and float(np.abs(buf).max()) > 0.05, "octave scan sounds over the board")
        check(float(np.abs(buf).max()) <= 0.9 + 1e-6, "octave sound stays within its ceiling")
        check(p.lock(), "lock")
        t_end = time.monotonic() + 5
        while p.level < HOT_DB and time.monotonic() < t_end:
            time.sleep(0.05)
        check(p.state == "lock" and p.level >= HOT_DB, "lock level %.1f dB" % p.level)
        time.sleep(0.3)
        hz = octave_hz(p.lock_mhz, n_oct)
        for _ in range(3):
            p.render(1600)                                         # let the partials glide in
        buf = p.render(16000)
        spec = np.abs(np.fft.rfft(buf * np.hanning(len(buf))))
        top = float(np.argmax(spec)) * AUDIO_RATE / len(buf)
        check(abs(top - hz) < max(3.0, hz * 0.02),
              "locked octave pitch %.1f Hz = %.3f MHz / 2^%d (%.1f)" % (top, p.lock_mhz, n_oct, hz))
        p.cycle_sound()
        check(p.sound == "signal", "a: octave -> signal")
        time.sleep(0.3)
        check(len(p.take_audio(4000)) > 1000, "raw audio flows")
        p.cycle_sound()
        p.cycle_sound()
        check(p.sound == "octave", "a cycles back to octave")
        p.unlock()
        time.sleep(0.3)
        check(p.state == "scan", "back to scan")
        p.mark_ref()
        check(p.ref is not None and p.maxhold.max() == 0, "ref keeps the hold, hold starts fresh")
        p.mark_ref()
        check(p.ref is None, "ref clears")
        import tempfile
        out = p.snapshot(os.path.join(tempfile.mkdtemp(), "probe.png"))
        check(out and os.path.getsize(out) > 2000, "snapshot written")
        RANGES.append(("24-100 MHz", 24.0, 100.0))
        p.cycle_range()
        time.sleep(0.3)
        check(p.state == "zero" and p.hi_hz == 100e6, "range change zeros again")
    finally:
        p.stop()
        RANGES[:] = old
    return bad


if __name__ == "__main__":
    fails = selftest()
    print("probe selftest: %s" % ("ok" if not fails else "FAIL\n  " + "\n  ".join(fails)))
    raise SystemExit(1 if fails else 0)
