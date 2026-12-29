"""RTL-SDR as a second, RECEIVE-ONLY source for the subghz app.

The CC1101 cap stays the app's radio for capture and replay. The dongle adds
two things the CC1101 cannot do: decode (rtl_433 names the device that is
transmitting) and a wideband scope (rtl_power spectrum around a preset). The
dongle cannot transmit, so nothing here is ever used for replay.

All dongle access goes through the shared sdk module `rtlsdr`; this file only
adds what that module lacks: a small streaming rtl_power sweep reader (Scope).

    why = enter()            # None = the dongle is ours, else a one-line reason
    sc = Scope(433920, 2.0); sc.start()
    for db in sc.poll(): ... # one list of COLS dB values per finished sweep
    sc.stop(); leave()       # kills every rtl_* child and frees the dongle

UNTESTED ON DEVICE: everything that spawns a tool. The rtl_power CSV layout
(date, time, hz_low, hz_high, hz_step, samples, dB...) is taken from the
tool's documentation and from apps/sdr's parser, not from output seen on this
dongle; the dB window the scope maps onto the screen is a guess.
"""
import collections
import math
import random
import subprocess
import threading
import time

try:
    import rtlsdr
except Exception:  # noqa: BLE001 - optional: the app runs without the sdk module
    rtlsdr = None

OWNER = "subghz"
COLS = 304                      # one column per pixel of the scope
SPANS = (1.0, 2.0, 6.0)         # total width in MHz (above ~2.4 rtl_power hops)
ERRORS = {"busy": "dongle busy: another program has it open",
          "absent": "no rtl-sdr dongle. plug it in.",
          "permission": "can't open the dongle (udev rule missing)",
          "driver": "wrong rtl-sdr driver loaded (pll not locked)",
          "stopped": "the rtl tool exited"}


def state():
    """(usable, short, hint) for the menu. Never opens the dongle."""
    if rtlsdr is None:
        return (False, "no sdr", "rtl-sdr support is not installed")
    try:
        st = rtlsdr.status()
    except Exception as e:  # noqa: BLE001
        return (False, "sdr error", ("%s" % e).lower())
    if st["usable"]:
        return (True, "", "")
    short = "no dongle" if not st["present"] else "busy" if st["busy"] else "no tools"
    return (False, short, st["hint"].lower())


def enter():
    """Claim the dongle for this app. None when it is ours, else why not."""
    ok, _short, hint = state()
    if not ok:
        return hint
    who = rtlsdr.claim(OWNER)
    if who:
        return "dongle busy: %s is using it. close that first." % who
    return None


def leave():
    """Kill every rtl_* child of this app and give the dongle back."""
    if rtlsdr is None:
        return
    try:
        rtlsdr.kill_all()
    finally:
        rtlsdr.release()


def freq_arg(khz):
    """A preset in kHz as an rtl_433 -f argument: 433920 -> '433.92M'."""
    return "%gM" % (khz / 1000.0)


class Scope:
    """A live spectrum, `span_mhz` wide, centred on a preset, from rtl_power.

    A reader thread turns the CSV rows into one list of COLS dB values per
    sweep; poll() hands the finished sweeps to the UI thread. rtl_power cannot
    retune while running, so a new centre or span is a new Scope."""

    def __init__(self, khz, span_mhz):
        self.f0 = khz * 1e3 - span_mhz * 5e5
        self.f1 = khz * 1e3 + span_mhz * 5e5
        self.error = None               # a key of ERRORS once the tool has died
        self._sweeps = collections.deque(maxlen=8)
        self._proc = None
        self._stop = False
        self._tail = ""                 # last of the tool's stderr
        self._acc = [0.0] * COLS
        self._cnt = [0] * COLS
        self._prev = None
        self._rng = random.Random(0x5B6)
        self._next = 0.0

    def start(self):
        if rtlsdr.FAKE:
            return
        binhz = max(1000, int((self.f1 - self.f0) / COLS))
        # -i 1: rtl_power's default integration is 10 s per row.
        cmd = ["rtl_power", "-f", "%d:%d:%d" % (self.f0, self.f1, binhz),
               "-i", "1", "-g", "30", "-"]
        try:
            self._proc = rtlsdr.spawn(cmd, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True)
        except Exception:  # noqa: BLE001
            self.error = "stopped"
            return
        drain = threading.Thread(target=self._drain, daemon=True)
        drain.start()
        threading.Thread(target=self._read, args=(drain,), daemon=True).start()

    def stop(self):
        self._stop = True
        rtlsdr.kill(self._proc)
        self._proc = None

    def _drain(self):
        # keep stderr flowing (a full pipe would stall the tool); keep its tail
        try:
            for line in self._proc.stderr:
                self._tail = (self._tail + line)[-2000:]
        except Exception:  # noqa: BLE001
            pass

    def _read(self, drain):
        try:
            for line in self._proc.stdout:
                if self._stop:
                    return
                self.feed(line)
        except Exception:  # noqa: BLE001
            pass
        if not self._stop:
            drain.join(0.5)
            self.error = rtlsdr.classify_error(self._tail) or "stopped"

    def feed(self, line):
        """Ingest one rtl_power CSV row. A sweep is one row when the span fits
        in a single tuning, several (rising hz_low) when rtl_power hops."""
        p = line.split(",")
        if len(p) <= 6:
            return
        try:
            low, high, step = float(p[2]), float(p[3]), float(p[4])
            vals = [float(x) for x in p[6:] if x.strip()]
        except ValueError:
            return
        if self._prev is not None and low <= self._prev:
            self._finish()                      # frequency wrapped: new sweep
        self._prev = low
        span = self.f1 - self.f0
        for i, v in enumerate(vals):
            if not math.isfinite(v):            # rtl_power prints nan for empty bins
                continue
            col = int((low + step * (i + 0.5) - self.f0) / span * COLS)
            if 0 <= col < COLS:
                self._acc[col] += v
                self._cnt[col] += 1
        if high >= self.f1 - step:
            self._finish()                      # that row reached the top edge

    def _finish(self):
        if not any(self._cnt):
            return
        out, last = [], None
        for s, c in zip(self._acc, self._cnt):
            if c:
                last = s / c
            out.append(last)                    # bins wider than a column: hold
        first = next(v for v in out if v is not None)
        self._sweeps.append([first if v is None else v for v in out])
        self._acc = [0.0] * COLS
        self._cnt = [0] * COLS

    def poll(self):
        """Sweeps finished since the last call, oldest first (UI thread)."""
        if rtlsdr.FAKE:
            now = time.time()
            if now < self._next:
                return []
            self._next = now + 0.25
            return [self._fake_sweep(now)]
        out = []
        while self._sweeps:
            out.append(self._sweeps.popleft())
        return out

    def _fake_sweep(self, t):
        # sample data: a noise floor, a remote keying on and off at the centre
        # and a steady narrow carrier 300 kHz up.
        span = self.f1 - self.f0
        keyed = math.sin(t * 1.3) > -0.2
        out = []
        for c in range(COLS):
            off = (c + 0.5) / COLS * span - span / 2
            v = -34.0 + self._rng.uniform(-1.5, 1.5)
            if keyed:
                v += 30.0 * math.exp(-(off / 25e3) ** 2)
            v += 14.0 * math.exp(-((off - 3e5) / 12e3) ** 2)
            out.append(v)
        return out
