"""sdr · tx check: is my own transmitter on the air, and on the right frequency?

    rtl_power -f <target-0.8M>:<target+0.8M>:5000 -i 1 -g 20 -

One long-running rtl_power watches 1.6 MHz around a target frequency and prints
a row of dB values about once a second (the same CSV the spectrum mode reads:
date, time, hz_low, hz_high, hz_step, samples, dB...). Each sweep is compared
with the band's quiet level:

  * the first few sweeps measure the floor, and any carrier that is already
    there and steady (the Zero's own interference, a neighbour's beacon) is
    remembered and left out, so it cannot count as "your" transmission;
  * below 500 MHz the Zero's interference comb (rtlsdr.comb_mhz, a carrier
    every ~882.4 kHz) is left out by frequency as well. Higher up a tooth's
    position can no longer be predicted to within a bin, so only the measured
    "steady carrier" rule applies there;
  * after that, anything 10 dB over the floor is a transmission: the screen
    shows its level, its peak frequency and how far that is from the target,
    keeps a peak-hold trace, and counts bursts.

Checked on the device 2026-12-21 with nothing transmitting: rtl_power gives a
sweep a second (513 bins of 3.125 kHz), and 906.875, 433.92 and 315 MHz all
read quiet (strongest bin 1.4 to 4.3 dB over the floor, one passing +7 dB blip
at 906.875, zero bursts counted; 2 comb teeth left out at 433.92, 1 at 315).
A real transmission has NOT been observed yet: the burst and frequency logic
is covered by _selftest() on synthetic sweeps only.

This mode only receives. It cannot key a transmitter; start the transmission
from the radio you are checking. The presets are the frequencies this device's
own radios use: the CC1101 and LoRa band tables in the SDK (chatradio.py) and
Meshtastic's default US channel, 906.875 MHz (LongFast: 250 kHz slots from
902 MHz, slot = djb2("LongFast") % 104 = 19, centre 902.125 + 19 * 0.25).
"""
import collections
import math
import subprocess
import threading
import time

import numpy as np

import cp0
import rtlsdr

NAME = "tx check"
DESC = "is my transmitter working"

W = cp0.W

HALF_MHZ = 0.8                  # watch target +- this
BIN_HZ = 5000
GAIN = 20                       # low: the transmitter under test is usually close by
CAL_SWEEPS = 4                  # sweeps used to learn the floor and the steady carriers
ON_DB, OFF_DB = 10.0, 6.0       # over the floor: a transmission starts / has ended
STEADY_DB = 6.0                 # a carrier this far over the floor while learning is ignored
COMB_MAX_MHZ = 500.0            # the comb's teeth are predictable only below this
TUNE_LO, TUNE_HI = 24.0, 1766.0
SPAN_DB = 40.0                  # height of the strip, in dB over the floor

PRESETS = [
    ("meshtastic longfast", 906.875),
    ("915 lora · cc1101", 915.0),
    ("868 lora · cc1101", 868.0),
    ("433.92 cc1101", 433.92),
    ("433 lora", 433.0),
    ("315 cc1101", 315.0),
]
OUT_OF_RANGE = (
    "Wi-Fi, Bluetooth, nRF24 and Zigbee transmit at 2.4 GHz. The dongle stops "
    "at 1.766 GHz, so this check cannot see them. It covers the sub-GHz "
    "radios: the CC1101, LoRa and Meshtastic.")

HELP = (
    "Checks that one of your own transmitters really puts out a signal, and "
    "on the frequency you meant. Pick the radio from the list, or type a "
    "frequency in MHz.\n\n"
    "The dongle then watches 1.6 MHz around that frequency, about once a "
    "second. The first seconds measure the quiet band, so start transmitting "
    "after the screen says quiet. When something comes up it says "
    "transmitting, how many dB it is over the floor, where its peak is and "
    "how many kHz that is from the target. A LoRa or Meshtastic signal is "
    "wide (125 to 250 kHz), so a few kHz off the centre is normal.\n\n"
    "The strip is the spectrum: bright bars are now, the dim line above them "
    "is the strongest level seen so far (peak hold), and the pointer is your "
    "target. bursts counts separate transmissions.\n\n"
    "Carriers that are already there when the check starts are treated as "
    "background and ignored, and so is the Zero's own interference.\n\n"
    "This mode only listens; it cannot make a radio transmit. Send from the "
    "radio you are testing (a Meshtastic node also beacons by itself every "
    "so often). 2.4 GHz radios (Wi-Fi, Bluetooth, nRF24) are out of the "
    "dongle's range.")

KEYS = [
    ("up/down", "choose a radio (list)"),
    ("enter", "watch it (list)"),
    ("t", "type a frequency in MHz"),
    ("r", "clear bursts and peak, measure the floor again"),
    ("p", "back to the list"),
]

RAW = (
    "rtl_power -f <lo>:<hi>:5000 -i 1 -g 20 -\n\n"
    "lo/hi = target -+ 0.8 MHz. one CSV row about every second:\n\n"
    "2026-01-01, 12:00:00, 906075000, 907675000,\n"
    "  5000.00, 16, -38.1, -37.6, -38.4, ...\n\n"
    "the app takes the median as the floor, calls anything 10 dB over it a "
    "transmission, and reports the peak's frequency against the target.\n\n"
    "run it yourself: gh0st kali")


def draw_off(app, why):
    """The screen while the dongle is not ours (absent, busy, being checked)."""
    app.title("spectrum · tx check")
    app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
    app.text(0, 98, "plug in the dongle to check a transmitter", size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("? help · esc back")


class Watch:
    """The numbers behind the screen. Feed it sweeps with add(); no I/O here,
    so it is tested without a dongle (see _selftest)."""

    def __init__(self, target_mhz):
        self.target = target_mhz
        self.reset()

    def reset(self):
        self.lo = self.step = None      # MHz: bin i is centred on lo + i*step
        self.now = None                 # np array, the latest sweep (dB)
        self.hold = None                # np array, strongest seen per bin
        self.mask = None                # np bool, True = bin ignored
        self.floor = None               # dB
        self.steady = 0                 # carriers found while learning, ignored
        self.comb = 0                   # comb teeth in the window, ignored
        self.level = 0.0                # strongest bin now, dB over the floor
        self.active = False
        self.peak = None                # (mhz, dB over floor) while active
        self.last = None                # (mhz, dB over floor, unix time) of the last burst
        self.bursts = 0
        self.best = 0.0                 # strongest burst, dB over the floor
        self.sweeps = 0
        self._cal = []

    @property
    def ready(self):
        return self.mask is not None

    def _comb_mask(self, n):
        m = np.zeros(n, bool)
        hi = self.lo + n * self.step
        if hi > COMB_MAX_MHZ:
            return m
        f0 = rtlsdr.comb_mhz()
        k = math.ceil((self.lo - 2 * self.step) / f0)
        while k * f0 <= hi + 2 * self.step:
            i = int(round((k * f0 - self.lo) / self.step))
            a, z = max(0, i - 2), min(n, i + 3)
            if a < z:
                m[a:z] = True
                self.comb += 1
            k += 1
        return m

    def add(self, lo_mhz, step_mhz, dbs, now=None):
        """One finished sweep."""
        v = np.asarray(dbs, float)
        v = np.where(np.isfinite(v), v, -100.0)
        if self.now is not None and len(v) != len(self.now):
            self.reset()                                    # the tool changed its bins
        self.lo, self.step, self.now = lo_mhz, step_mhz, v
        self.sweeps += 1
        if self.mask is None:
            self._cal.append(v)
            if len(self._cal) < CAL_SWEEPS:
                return
            bg = np.median(np.array(self._cal), axis=0)
            self._cal = []
            floor = float(np.median(bg))
            carriers = bg > floor + STEADY_DB
            self.comb = 0
            comb = self._comb_mask(len(v))
            # count runs of steady bins that the comb rule does not already cover
            extra = carriers & ~comb
            self.steady = int(np.count_nonzero(extra & ~np.r_[False, extra[:-1]]))
            wide = carriers | np.r_[carriers[1:], False] | np.r_[False, carriers[:-1]]
            self.mask = wide | comb
            self.floor = floor
            self.hold = np.where(self.mask, -200.0, v)
            return
        ok = ~self.mask
        if not ok.any():
            return
        self.hold = np.where(ok, np.maximum(self.hold, v), self.hold)
        vv = np.where(ok, v, -200.0)
        i = int(np.argmax(vv))
        self.level = float(vv[i] - self.floor)
        was = self.active
        self.active = self.level >= (OFF_DB if was else ON_DB)
        if not self.active:
            self.peak = None
            # follow slow drift of the quiet band, never a transmission
            self.floor += 0.1 * (float(np.median(v[ok])) - self.floor)
            return
        a = z = i                                           # the hump around the top bin
        while a > 0 and ok[a - 1] and vv[a - 1] >= vv[i] - 6.0:
            a -= 1
        while z + 1 < len(vv) and ok[z + 1] and vv[z + 1] >= vv[i] - 6.0:
            z += 1
        pw = 10.0 ** ((vv[a:z + 1] - vv[i]) / 10.0)
        mhz = self.lo + float(np.sum(np.arange(a, z + 1) * pw) / np.sum(pw)) * self.step
        self.peak = (mhz, self.level)
        if not was:
            self.bursts += 1
            self.last = None
        if self.last is None or self.level >= self.last[1]:
            self.last = (mhz, self.level, time.time() if now is None else now)
        else:
            self.last = (self.last[0], self.last[1], time.time() if now is None else now)
        self.best = max(self.best, self.level)

    def offset_khz(self, mhz):
        return (mhz - self.target) * 1000.0


def _fake_sweep(target, t):
    """A believable quiet band with a 120 kHz wide burst for 2 s in every 8."""
    n = int(2 * HALF_MHZ * 1e6 / BIN_HZ)
    rng = np.random.RandomState(int(t) & 0xFFFF)
    v = -38.0 + rng.normal(0, 0.7, n)
    if int(t) % 8 in (5, 6):
        c = n // 2 + 1
        v[c - 12:c + 13] = -11.0 + rng.normal(0, 1.0, 25)
    return target - HALF_MHZ, BIN_HZ / 1e6, v


class Mode:
    """States: pick (presets) -> watch."""

    def __init__(self, app):
        self.app = app
        self.state = "pick"
        self.sel = 0
        self.w = None                   # Watch
        self.error = None
        self._proc = None
        self._lock = threading.Lock()
        self._errtail = collections.deque(maxlen=20)
        self._fake_at = 0.0
        self._fake_t = 0

    # ---- lifecycle
    def start(self):
        self.state = "pick"

    def stop(self):
        p, self._proc = self._proc, None
        rtlsdr.kill(p)

    def poll(self):
        if self.state != "watch":
            return
        if rtlsdr.FAKE:
            if time.time() >= self._fake_at:
                self._fake_at = time.time() + 1.0
                self._fake_t += 1
                self.w.add(*_fake_sweep(self.w.target, self._fake_t))
            return
        p = self._proc
        if p is not None and self.error is None and p.poll() is not None:
            self.error = rtlsdr.classify_error("".join(self._errtail)) or "stopped"

    def _watch(self, mhz):
        self.stop()
        self.w = Watch(round(mhz, 4))
        self.state, self.error = "watch", None
        self._errtail.clear()
        if rtlsdr.FAKE:
            for i in range(CAL_SWEEPS):                    # start past the floor measurement
                self.w.add(*_fake_sweep(self.w.target, i))
            self._fake_at, self._fake_t = time.time() + 1.0, CAL_SWEEPS
            return
        lo, hi = (mhz - HALF_MHZ) * 1e6, (mhz + HALF_MHZ) * 1e6
        cmd = ["rtl_power", "-f", "%d:%d:%d" % (lo, hi, BIN_HZ), "-i", "1", "-g", str(GAIN), "-"]
        try:
            p = rtlsdr.spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self._proc = p
            threading.Thread(target=self._read, args=(p, self.w, hi), daemon=True).start()
            threading.Thread(target=self._read_err, args=(p,), daemon=True).start()
        except Exception:  # noqa: BLE001
            self._proc = None
            self.error = "stopped"

    def _read(self, p, watch, hi_hz):
        """rtl_power rows -> whole sweeps. A window this narrow is normally one
        row per sweep; several tuner hops are stitched just in case."""
        rows = []
        try:
            for line in p.stdout:
                if p is not self._proc:
                    return
                c = line.split(",")
                try:
                    low, high, step = float(c[2]), float(c[3]), float(c[4])
                    vals = [float(x) for x in c[6:] if x.strip()]
                except (IndexError, ValueError):
                    continue
                if not vals or step <= 0:
                    continue
                if rows and low <= rows[-1][0]:             # wrapped without reaching the top
                    rows = []
                rows.append((low, step, vals))
                if high >= hi_hz - 2 * step:
                    lo0, st = rows[0][0], rows[0][1]
                    dbs = []
                    for rl, _s, rv in rows:
                        want = int(round((rl - lo0) / st))
                        dbs = dbs[:want] + [rv[0]] * max(0, want - len(dbs)) + rv
                    rows = []
                    with self._lock:
                        watch.add(lo0 / 1e6, st / 1e6, dbs)
        except (OSError, ValueError):
            pass

    def _read_err(self, p):
        try:
            for line in p.stderr:
                self._errtail.append(line)
        except (OSError, ValueError):
            pass

    # ---- keys
    def _type(self):
        cur = self.w.target if self.w else PRESETS[0][1]
        txt = self.app.input("your transmitter's frequency in MHz", default="%g" % cur)
        if not txt:
            return
        try:
            want = float(txt)
        except ValueError:
            return
        if want > TUNE_HI:
            self.app.message("%g MHz is above the dongle's range.\n\n%s" % (want, OUT_OF_RANGE),
                             title="tx check")
            return
        if want < TUNE_LO:
            self.app.message("%g MHz is below what this check covers (%g MHz and up)."
                             % (want, TUNE_LO), title="tx check")
            return
        self._watch(want)

    def key(self, k):
        """Handle one key. True = leave the mode (back to the sdr menu)."""
        back = k.name in ("esc", "del")
        if self.state == "pick":
            n = len(PRESETS) + 2
            if back:
                return True
            if k.name in ("down", "j"):
                self.sel = (self.sel + 1) % n
            elif k.name in ("up", "k"):
                self.sel = (self.sel - 1) % n
            elif k.name == "t":
                self._type()
            elif k.name == "enter":
                if self.sel < len(PRESETS):
                    self._watch(PRESETS[self.sel][1])
                elif self.sel == len(PRESETS):
                    self._type()
                else:
                    self.app.message(OUT_OF_RANGE, title="2.4 GHz radios")
            return False
        if back or k.name == "p":
            self.stop()
            self.state = "pick"
        elif k.name == "t":
            self._type()
        elif k.name == "r" and self.w is not None:
            with self._lock:
                self.w.reset()
        return False

    # ---- drawing
    def draw(self):
        app = self.app
        if self.state == "pick":
            app.title("spectrum · tx check", right="which radio?")
            rows = [(name, "%.3f" % f) for name, f in PRESETS]
            rows += [("type a frequency", "MHz"), ("2.4 GHz radios", "out of range")]
            app.list(rows, self.sel)
            app.hint("enter watch · t type · ? help · esc back")
            return
        with self._lock:
            self._draw_watch(self.w)

    def _draw_watch(self, w):
        app = self.app
        app.title("spectrum · tx check", right="%.3f MHz" % w.target)
        hint = "p preset · t type · r reset · esc back"
        if self.error:
            why = {"busy": "the dongle is busy", "absent": "the dongle is gone",
                   "permission": "can't open the dongle",
                   "driver": "wrong dongle driver loaded"}.get(self.error, "the receiver stopped")
            app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
            app.text(0, 98, "p picks the radio again", size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint(hint)
            return
        if not w.ready:
            app.text(10, 30, "measuring the floor...", size=18, color=cp0.MID)
            app.text(10, 56, "keep the transmitter off for a few seconds", size=12, color=cp0.DIM)
            if w.now is not None:
                self._strip(w, float(np.median(w.now)))
            app.hint(hint)
            return
        if w.active:
            app.text(10, 29, "transmitting", size=20, bold=True, color=cp0.GOOD)
            app.text(10, 34, "+%.0f dB over floor" % w.level, size=12, color=cp0.WHITE,
                     align="right", width=W - 20)
            f = w.peak[0]
            app.text(10, 56, "peak %.4f MHz · %+.0f kHz from target" % (f, w.offset_khz(f)), size=12)
        else:
            app.text(10, 29, "quiet", size=20, bold=True, color=cp0.MID)
            app.text(10, 34, "%+.0f dB over floor" % w.level, size=12, color=cp0.MID,
                     align="right", width=W - 20)
            if w.last:
                f, db, at = w.last
                app.text(10, 56, "last %.4f MHz · %+.0f kHz · +%.0f dB · %ds ago" % (
                    f, w.offset_khz(f), db, max(0, int(time.time() - at))), size=12, color=cp0.MID)
            else:
                app.text(10, 56, "nothing over the floor yet", size=12, color=cp0.DIM)
        line = "bursts %d" % w.bursts
        if w.bursts:
            line += " · strongest +%.0f dB" % w.best
        line += " · floor %.0f dB" % w.floor
        ign = w.steady + w.comb
        if ign:
            line += " · %d ignored" % ign
        app.text(10, 74, line, size=11, color=cp0.MID)
        self._strip(w, w.floor)
        app.hint(hint)

    def _strip(self, w, floor, x=10, y=92, wd=W - 20, h=38):
        """Spectrum strip: bright bars = this sweep, dim marks = peak hold,
        pointer = the target. Ignored bins are left empty."""
        app = self.app
        n = len(w.now)
        base = y + h
        ok = ~w.mask if w.mask is not None else np.ones(n, bool)
        for col in range(wd):
            a = int(col * n / wd)
            z = max(a + 1, int((col + 1) * n / wd))
            if not ok[a:z].any():
                continue
            v = float(np.max(np.where(ok[a:z], w.now[a:z], -200.0)))
            bar = int(max(0.0, min(1.0, (v - floor) / SPAN_DB)) * h)
            if w.hold is not None:
                hv = float(np.max(w.hold[a:z]))
                hb = int(max(0.0, min(1.0, (hv - floor) / SPAN_DB)) * h)
                if hb > bar + 1:
                    app.line(x + col, base - hb, x + col, base - hb, color=cp0.MID)
            if bar > 0:
                app.line(x + col, base, x + col, base - bar, color=cp0.WHITE)
        app.line(x, base + 1, x + wd - 1, base + 1, color=cp0.DIM)
        span = n * w.step
        cx = x + max(0, min(wd - 1, int(round((w.target - w.lo) / span * wd))))
        for d in range(4):                                  # a small downward pointer
            app.line(cx - d, y - 2 - d, cx + d, y - 2 - d, color=cp0.GOOD)
        app.text(x, base + 4, "%.2f" % w.lo, size=10, color=cp0.DIM)
        app.text(x, base + 4, "%.2f" % (w.lo + span), size=10, color=cp0.DIM,
                 align="right", width=wd)


def _selftest():
    """Watch on synthetic sweeps: quiet stays quiet, a steady carrier present
    from the start is ignored, a burst is seen with the right frequency."""
    n, lo, step = 320, 906.075, 0.005
    rng = np.random.RandomState(1)

    def quiet():
        v = -38.0 + rng.normal(0, 0.7, n)
        v[40] = -20.0                                       # a steady carrier
        return v

    w = Watch(906.875)
    for _ in range(CAL_SWEEPS):
        w.add(lo, step, quiet(), now=0)
    assert w.ready and w.steady == 1 and abs(w.floor + 38.0) < 0.5, (w.steady, w.floor)
    for _ in range(20):
        w.add(lo, step, quiet(), now=1)
    assert not w.active and w.bursts == 0 and w.level < 5.0, w.level
    for burst in range(2):
        for _ in range(2):
            v = quiet()
            v[150:171] = -10.0                              # 100 kHz wide, centred on bin 160
            w.add(lo, step, v, now=2)
        assert w.active and w.bursts == burst + 1, (w.active, w.bursts)
        assert abs(w.peak[0] - 906.875) < 0.004 and abs(w.offset_khz(w.peak[0])) < 4.0, w.peak
        assert 26.0 < w.level < 30.0, w.level
        w.add(lo, step, quiet(), now=3)
        assert not w.active
    assert w.last is not None and w.best > 26.0 and float(w.hold[160]) > -12.0
    w433 = Watch(433.92)                                    # below 500 MHz the comb is masked
    for _ in range(CAL_SWEEPS):
        w433.add(433.12, step, -38.0 + rng.normal(0, 0.7, n), now=0)
    assert w433.comb >= 1, w433.comb
    print("txcheck selftest OK")


if __name__ == "__main__":
    _selftest()
