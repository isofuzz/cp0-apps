#!/usr/bin/env python3
"""bugsweep: an RF bug sweep (TSCM-style) with the RTL-SDR. Receive-only.

The threat: a hidden transmitter in a room -- a cheap FM/VHF/UHF "spy" bug, a
433/915 ISM audio bug, a GSM bug that rings out on the cell uplink, or an
analog 1.2 GHz video sender. While it works it radiates a carrier, so it shows
up as a signal that is louder IN the room than anywhere else.

How it works (the method real sweepers use):

  1. baseline   sweep somewhere you trust (the hallway, outside the room). It
                records everything that is everywhere: FM/TV/cell towers, pagers,
                aircraft, and this Zero's own USB/Pi noise.
  2. room       sweep the room with the same preset and gain.
  3. diff       per bin, room minus baseline (both lightly smoothed in linear
                power; the baseline widened by a +-2-bin max-hold so a drifting
                carrier doesn't count). Bins that are >= DIFF dB above the
                baseline AND >= FLOOR dB above the room's local noise floor are
                suspects, merged into frequency clusters, ranked, and labelled
                with a band hint ("433 ISM / bug", "cell-850 up: phone?").
                Bands full of legit towers (FM/TV/cell downlink/airband) need
                BCAST_EXTRA more dB, because walls and windows alone swing them.
  4. locate     pick a suspect: rtl_sdr streams I/Q around it, and the level,
                a warmer/colder trend and a beep that rises in pitch walk you to
                the transmitter.

Without a baseline it falls back to "strong carriers above the local floor"
outside known broadcast bands -- weaker evidence, capped at SUSPECT.

Levels: CLEAR (nothing stood out), SUSPECT (any suspect), ALERT (a carrier
>= ALERT dB over the baseline in a band bugs use; it beeps).

Limits (shown in the UI): the dongle hears ~0.5-1766 MHz and the sweeps stop at
24 MHz (the kit antenna is deaf below 30 MHz, and room bugs sit higher) -- no 2.4/5.8 GHz
Wi-Fi cameras (use findcam), no wired or record-only bugs, nothing that is
switched off or bursts between passes. Your own phone shows up: put it away.

It only listens. rtl_power sweeps (CSV) and rtl_sdr I/Q are receive-only; no
command here transmits. Only one program can hold the dongle at a time.

Nothing here draws; main.py and cli.py import it. Headless without CP0_REAL,
synthetic sweeps (rtl_power-format CSV, parsed by the same code) stand in and
no tool ever runs.
"""
import atexit
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np

_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

LEVELS = ("CLEAR", "SUSPECT", "ALERT")
HONESTY = ("can't hear 2.4/5.8 GHz (use findcam) or wired/recording-only bugs; "
           "your own phone shows up: put it away.")

# ---------------------------------------------------------------- thresholds
DIFF_DB = 10.0       # room must beat the baseline envelope by this much
FLOOR_DB = 8.0       # ...and stand this far above the room's local noise floor
ALERT_DB = 20.0      # this far over baseline, in a band bugs use -> ALERT
BCAST_EXTRA = 6.0    # extra margin in tower/broadcast bands (walls swing them)
NOBASE_DB = 15.0     # no baseline: carrier this far above the local floor
DILATE_BINS = 2      # baseline max-hold half-width (absorbs drift)
MERGE_BINS = 3       # suspect runs closer than this merge into one cluster
FLOOR_SPAN_HZ = 6e6  # local floor = running 20th percentile over this span
MAX_SUSPECTS = 40
# The Zero itself radiates steady carriers on multiples of ~882.40 kHz across
# VHF (measured 118-167 MHz on this unit, see rtlsdr.comb_mhz). Without a
# baseline those read as a row of strong narrow "bugs" in the vhf band. With a
# baseline they cancel (the Zero is in both sweeps), so only no-baseline
# judging labels them, and only where the grid is fine enough to tell.
SELF_COMB_HZ = 0.88240e6
SELF_LO, SELF_HI = 100e6, 200e6
SELF_MAX_BIN = 50e3  # coarser bins would swallow too much of the band
DEFAULT_GAIN = 30    # fixed gain: auto gain clips on local stations (see apps/sdr)

# rtl_power geometry (keenerd/rtl-sdr-blog): hops <= 2.8 MS/s wide, minus crop.
RTL_MAX_RATE = 2.8e6
CROP = 0.2           # -c 20%: drop the filter roll-off at each hop's edges
CHUNK_HZ = 200e6     # one rtl_power -1 run per chunk -> progress + live spectrum
# Rough CM0 cost model (VERIFY on hardware): device open + R828D init per run,
# and per-hop retune + USB read. Sweeper rescales after the first chunk.
START_S = 1.5
HOP_S = 0.05

# ---------------------------------------------------------------- presets
# (f0 Hz, f1 Hz, bin Hz, label). Bins: 25 kHz where narrow NFM bugs live,
# 50 kHz for wideband FM / GSM, 100 kHz for wide video and the full sweep.
# Bin size barely changes sweep time (that's hop count = span); it sets the
# grid size and how far a narrow carrier stands above the per-bin noise.
PRESETS = {
    "bugs": {
        "desc": "bands cheap bugs use",
        "bands": [
            (88e6, 108e6, 50e3, "fm bugs + broadcast"),     # FM kit bugs hide among stations
            (130e6, 180e6, 25e3, "vhf bugs"),               # cheap VHF bugs, 2m, MURS
            (300e6, 500e6, 25e3, "uhf bugs + 315/433"),     # classic UHF bug band, ISM
            (800e6, 960e6, 50e3, "gsm/ism 850-915"),        # GSM bugs (uplink), 868/915 ISM
            (1200e6, 1300e6, 100e3, "1.2 GHz video"),       # analog video senders
            (1700e6, 1766e6, 100e3, "aws/1800 uplink"),     # cell bugs; dongle tops out at 1766
        ],
    },
    "ism": {
        "desc": "315/433/868/915 only, fast",
        "bands": [
            (314e6, 316e6, 10e3, "315 ism"),
            (432e6, 436e6, 10e3, "433 ism"),
            (862e6, 871e6, 10e3, "868 ism"),
            (902e6, 928e6, 25e3, "915 ism"),
        ],
    },
    "full": {
        "desc": "everything the dongle hears, slow",
        "bands": [(24e6, 1766e6, 100e3, "24-1766 MHz")],
    },
}
PRESET_ORDER = ("bugs", "ism", "full")

# ---------------------------------------------------------------- band hints
# First match wins, so specific allocations come before the wide ones.
# (lo MHz, hi MHz, label, bug: bugs use it, bcast: legit towers live here,
#  phone: your own phone transmits here)
HINTS = [
    (26.96, 27.41, "CB / 27 MHz toys", True, False, False),
    (49.82, 49.90, "49 MHz baby monitor", True, False, False),
    (88.0, 108.0, "FM bcast or FM bug", True, True, False),
    (108.0, 137.0, "airband", False, True, False),
    (144.0, 148.0, "2m ham / VHF bug", True, False, False),
    (151.82, 154.60, "MURS / VHF bug", True, False, False),
    (162.40, 162.56, "NOAA weather", False, True, False),
    (138.0, 174.0, "VHF bug band", True, False, False),
    (174.0, 216.0, "VHF TV", False, True, False),
    (314.0, 316.0, "315 ISM / bug", True, False, False),
    (433.05, 434.79, "433 ISM / bug", True, False, False),
    (462.55, 467.73, "FRS/GMRS / bug", True, False, False),
    (420.0, 450.0, "70cm / UHF bug", True, False, False),
    (450.0, 470.0, "UHF business / bug", True, False, False),
    (300.0, 420.0, "UHF bug band", True, False, False),
    (470.0, 608.0, "UHF TV", False, True, False),
    (617.0, 652.0, "LTE-600 tower", False, True, False),
    (663.0, 698.0, "LTE-600 up: phone?", True, False, True),
    (699.0, 716.0, "LTE-700 up: phone?", True, False, True),
    (777.0, 787.0, "LTE-700 up: phone?", True, False, True),
    (716.0, 806.0, "LTE-700 tower", False, True, False),
    (814.0, 849.0, "cell-850 up: phone?", True, False, True),
    (868.0, 868.6, "868 ISM (EU)", True, False, False),
    (851.0, 869.0, "public safety", False, True, False),
    (869.0, 894.0, "cell-850 tower", False, True, False),
    (902.0, 928.0, "915 ISM / bug", True, False, False),
    (929.0, 932.0, "pagers", False, True, False),
    (925.0, 960.0, "900 MHz towers", False, True, False),
    (1089.0, 1091.0, "ADS-B planes", False, True, False),
    (1200.0, 1300.0, "1.2 GHz video bug", True, False, False),
    (960.0, 1215.0, "aviation nav", False, True, False),
    (1525.0, 1559.0, "sat downlink", False, True, False),
    (1559.0, 1610.0, "GPS", False, True, False),
    (1610.0, 1660.5, "sat uplink/tracker", True, False, False),
    (1710.0, 1785.0, "AWS up: phone?", True, False, True),
]
UNKNOWN = ("unknown carrier", False, False, False)


def band_hint(f_hz):
    """{label, bug, bcast, phone} for a frequency in Hz."""
    mhz = f_hz / 1e6
    for lo, hi, label, bug, bcast, phone in HINTS:
        if lo <= mhz < hi:
            return {"label": label, "bug": bug, "bcast": bcast, "phone": phone}
    label, bug, bcast, phone = UNKNOWN
    return {"label": label, "bug": bug, "bcast": bcast, "phone": phone}


def _hint_flags(freqs):
    """Vectorised band_hint: (bug, bcast) bool arrays for an array of Hz."""
    mhz = np.asarray(freqs, dtype=float) / 1e6
    idx = np.full(len(mhz), -1)
    for j in range(len(HINTS) - 1, -1, -1):          # reverse, so first match wins
        lo, hi = HINTS[j][0], HINTS[j][1]
        idx[(mhz >= lo) & (mhz < hi)] = j
    bug = np.array([h[3] for h in HINTS] + [UNKNOWN[1]])[idx]
    bcast = np.array([h[4] for h in HINTS] + [UNKNOWN[2]])[idx]
    return bug, bcast


# ---------------------------------------------------------------- mode / settings
def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def mode():
    return "sample" if _fake() else "real"


def _setting(name, default):
    if cp0 is not None:
        return cp0.setting(name, default)
    return os.environ.get("CP0_" + name, default)


def _num(name, default, lo, hi):
    try:
        return max(lo, min(hi, float(_setting(name, default))))
    except (TypeError, ValueError):
        return default


def setting_gain():
    return int(_num("BUGSWEEP_GAIN", DEFAULT_GAIN, 0, 50))


def setting_diff():
    return _num("BUGSWEEP_DIFF", DIFF_DB, 3, 40)


def setting_alert():
    return _num("BUGSWEEP_ALERT", ALERT_DB, 6, 60)


def setting_notch():
    return str(_setting("BUGSWEEP_NOTCH", "1")).strip() not in ("0", "no", "off", "false")


def data_dir():
    d = os.environ.get("BUGSWEEP_DATA")
    if not d:
        d = (os.path.join(tempfile.gettempdir(), "bugsweep-sample") if _fake()
             else os.path.expanduser("~/.local/share/bugsweep"))
    return d


def tool(name):
    """Path to an rtl-sdr tool (rtl-sdr-blog fork in /usr/local/bin), or None."""
    p = shutil.which(name)
    if p:
        return p
    alt = "/usr/local/bin/" + name
    return alt if os.access(alt, os.X_OK) else None


# ---------------------------------------------------------------- dongle sharing
# One client at a time, strictly: opening the dongle while another process has
# it once wedged the V4L on USB until it was replugged. So every rtl_* launch
# goes through sdr_acquire() (SDK rtlsdr: status() never opens the dongle, then
# claim()), and every end of a sweep/locate -- done, cancel, error, app exit --
# through sdr_release(). On a device without the SDK module it falls back to the
# old unguarded behaviour. FAKE never touches rtlsdr or any process;
# BUGSWEEP_SAMPLE_BUSY=<name> fakes "held by <name>" for previews/tests.
OWNER = "bugsweep"
NO_DONGLE = "no RTL-SDR found: plug it in"
DRIVER_HINT = ("tuner said 'PLL not locked': the wrong librtlsdr is loaded and every "
               "reading is noise. Run system/sdr/install-driver.sh on the device.")
_UNSET = object()
_RTL = _UNSET          # the rtlsdr module, None (old device), or a selftest stub
_HOLD = {"by": None}   # the Sweeper/Locator that currently holds our claim
_OWN = []              # rtl_* children we started


def _rtl():
    global _RTL
    if _RTL is _UNSET:
        try:
            import rtlsdr
            _RTL = rtlsdr
        except Exception:  # noqa: BLE001 - old device: no shared module
            _RTL = None
    return _RTL


def busy_msg(who):
    return "SDR busy: held by %s" % (who or "another app")


def _spawn(argv, **kw):
    m = _rtl()
    p = m.spawn(argv, **kw) if m is not None else subprocess.Popen(argv, **kw)
    _OWN.append(p)
    return p


def _reap(p):
    """Stop one of our children and wait for it, so the dongle is really free."""
    if p is None:
        return
    m = _rtl()
    if m is not None:
        m.kill(p)
    else:
        try:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=1.0)
                except Exception:  # noqa: BLE001
                    p.kill()
                    p.wait(timeout=1.0)
        except Exception:  # noqa: BLE001
            pass
    if p in _OWN:
        _OWN.remove(p)


def _stop_own():
    for p in list(_OWN):
        _reap(p)


def sdr_acquire(holder, fake=None):
    """Call before launching any rtl_* tool. Returns ("", None) when `holder`
    may open the dongle, else (message, busy_by) and nothing may be launched."""
    fake = _fake() if fake is None else fake
    if fake:
        who = os.environ.get("BUGSWEEP_SAMPLE_BUSY", "").strip()
        return (busy_msg(who), who) if who else ("", None)
    _stop_own()                   # our previous run's tool must be gone first
    if _HOLD["by"] is not None:   # already ours: hand the one claim over (claims
        _HOLD["by"] = holder      # nest in rtlsdr; a second claim would leak)
        return "", None
    m = _rtl()
    if m is not None:
        try:
            st = m.status()
        except Exception:  # noqa: BLE001
            st = {}
        if st.get("busy"):
            who = st.get("busy_by") or "another app"
            return busy_msg(who), who
        if st.get("present") is False:
            return NO_DONGLE, None
        try:
            who = m.claim(OWNER)
        except Exception:  # noqa: BLE001
            who = None
        if who:                   # somebody (the sdr app...) got there first: back off
            return busy_msg(who), who
    _HOLD["by"] = holder
    return "", None


def sdr_release(holder):
    """Kill our tools and give the dongle back, if `holder` still holds it (an
    old cancelled sweep must not drop the claim of the one that replaced it)."""
    if holder is None or _HOLD["by"] is not holder:
        return
    _HOLD["by"] = None
    _stop_own()
    m = _rtl()
    if m is not None:
        try:
            m.release()
        except Exception:  # noqa: BLE001
            pass


def sdr_release_all():
    """App exit: whatever is running, stop it and release."""
    if _HOLD["by"] is None and not _OWN:
        return
    _HOLD["by"] = None
    _stop_own()
    m = _rtl()
    if m is not None:
        try:
            m.release()
        except Exception:  # noqa: BLE001
            pass


atexit.register(sdr_release_all)


def sdr_state():
    """rtlsdr.status() for the CLI (never opens the dongle); None in sample mode
    or on a device without the SDK module."""
    if _fake():
        return None
    m = _rtl()
    if m is None:
        return None
    try:
        return m.status()
    except Exception:  # noqa: BLE001
        return None


def _err_kind(text):
    """busy | absent | permission | driver | None, worded by the SDK."""
    m = _rtl()
    if m is not None:
        try:
            return m.classify_error(text)
        except Exception:  # noqa: BLE001
            pass
    return "driver" if "pll not locked" in (text or "").lower() else None


# ---------------------------------------------------------------- rtl_power CSV
def parse_csv(text, notch=True):
    """Parse rtl_power CSV into sorted (freq_hz, dB) float arrays.

    Each row: date, time, hz_low, hz_high, hz_step, samples, dB, dB, ...
    (date and time are separate fields). rtl_power appends a duplicate of the
    last bin to every row; that is dropped. Bin i sits at hz_low + step*(i+.5).
    notch: replace each row's centre bin (the hop's tuned frequency, where the
    RTL's DC/LO spur sits) with its neighbours' mean, so a no-baseline sweep
    doesn't see a fake carrier every hop. Junk lines, nan/-inf and stray text
    are skipped, never raised."""
    if isinstance(text, (list, tuple)):
        lines = text
    else:
        lines = str(text).splitlines()
    fs, ds = [], []
    for line in lines:
        p = [x.strip() for x in line.split(",")]
        if len(p) < 7:
            continue
        try:
            lo, hi, step = float(p[2]), float(p[3]), float(p[4])
        except ValueError:
            continue
        if not (step > 0 and hi > lo):
            continue
        vals = []
        for x in p[6:]:
            if not x:
                continue
            try:
                vals.append(float(x))
            except ValueError:
                vals.append(float("nan"))
        if not vals:
            continue
        n_exp = int(round((hi - lo) / step))
        if len(vals) == n_exp + 1 or (len(vals) > 2 and vals[-1] == vals[-2]
                                      and abs(len(vals) - 1 - n_exp) <= 1):
            vals = vals[:-1]
        v = np.array(vals, dtype=float)
        v[~np.isfinite(v)] = np.nan
        if notch and len(v) >= 5:
            c = len(v) // 2
            nb = np.array([v[c - 2], v[c - 1], v[c + 1], v[c + 2]])
            nb = nb[np.isfinite(nb)]
            if len(nb):
                v[c] = float(np.mean(nb))
        fs.append(lo + step * (np.arange(len(v)) + 0.5))
        ds.append(v)
    if not fs:
        return np.zeros(0), np.zeros(0)
    f = np.concatenate(fs)
    d = np.concatenate(ds)
    ok = np.isfinite(d)
    f, d = f[ok], d[ok]
    order = np.argsort(f, kind="stable")
    return f[order], d[order]


def grid_size(f0, f1, binhz):
    return max(1, int(round((f1 - f0) / binhz)))


def grid_freqs(f0, f1, binhz):
    return f0 + binhz * (np.arange(grid_size(f0, f1, binhz)) + 0.5)


def to_grid(freqs, db, f0, f1, binhz):
    """Max-pool parsed points onto the fixed grid [f0, f1) in steps of binhz
    (max keeps narrow carriers whole). Empty cells are interpolated from their
    neighbours; with no points at all, returns all-NaN."""
    n = grid_size(f0, f1, binhz)
    out = np.full(n, -np.inf)
    freqs = np.asarray(freqs, dtype=float)
    db = np.asarray(db, dtype=float)
    if len(freqs):
        idx = np.floor((freqs - f0) / binhz).astype(int)
        m = (idx >= 0) & (idx < n) & np.isfinite(db)
        np.maximum.at(out, idx[m], db[m])
    good = np.isfinite(out)
    if not good.any():
        return np.full(n, np.nan)
    if not good.all():
        i = np.arange(n)
        out = np.interp(i, i[good], out[good])
    return out


# ---------------------------------------------------------------- plan / commands
def est_hops(f0, f1):
    """Hops rtl_power will use for [f0, f1] (its frequency_range() logic)."""
    return max(1, int(math.ceil((f1 - f0) / (RTL_MAX_RATE * (1 - CROP)))))


def chunks(preset):
    """Split a preset into rtl_power runs: (band_idx, offset, f0, f1, bin, label).
    Chunks align to the band's grid, so each fills an exact slice of it."""
    out = []
    for bi, (f0, f1, binhz, label) in enumerate(PRESETS[preset]["bands"]):
        n = grid_size(f0, f1, binhz)
        per = max(1, int(CHUNK_HZ // binhz))
        a = 0
        while a < n:
            b = min(n, a + per)
            out.append({"band": bi, "off": a, "f0": f0 + a * binhz,
                        "f1": f0 + b * binhz, "bin": binhz, "label": label})
            a = b
    return out


def est_chunk_s(ch):
    return START_S + est_hops(ch["f0"], ch["f1"]) * HOP_S


def est_seconds(preset):
    return sum(est_chunk_s(c) for c in chunks(preset))


def preset_summary(preset):
    bands = PRESETS[preset]["bands"]
    lo = min(b[0] for b in bands) / 1e6
    hi = max(b[1] for b in bands) / 1e6
    return "%d-%d MHz · %d band%s · ~%ds" % (lo, hi, len(bands),
                                             "" if len(bands) == 1 else "s",
                                             int(round(est_seconds(preset))))


def rtl_power_cmd(f0, f1, binhz, gain, exe="rtl_power"):
    """One single-shot pass over [f0, f1]: -1 exits after one report, -i 1 is
    the shortest integration, -c 20% crops the hop edges, fixed -g gain."""
    return [exe, "-f", "%d:%d:%d" % (int(f0), int(f1), int(binhz)),
            "-g", str(int(gain)), "-i", "1", "-c", "%d%%" % int(CROP * 100), "-1", "-"]


def rtl_sdr_cmd(center, rate, gain, exe="rtl_sdr"):
    return [exe, "-f", str(int(center)), "-s", str(int(rate)), "-g", str(int(gain)), "-"]


BUSY_MARKS = ("usb_claim_interface", "No supported devices", "Failed to open",
              "usb_open error", "LIBUSB_ERROR", "Device or resource busy")


def classify_error(stderr, rc=None, tool_name="rtl_power"):
    """Turn a failed rtl_* run into one clear line for the screen. The SDK's
    rtlsdr.classify_error decides busy/absent/permission/driver; BUSY_MARKS is
    the fallback for what it doesn't know (and for old devices without it)."""
    s = stderr or ""
    kind = _err_kind(s)
    if kind == "busy":
        return "SDR busy: another program has the dongle"
    if kind == "absent":
        return NO_DONGLE
    if kind == "permission":
        return "can't open the RTL-SDR: no permission (udev rule) or unplugged"
    if kind == "driver":
        return DRIVER_HINT
    if any(m in s for m in BUSY_MARKS):
        return "SDR busy or unplugged"
    last = [ln.strip() for ln in s.splitlines() if ln.strip()]
    tail = last[-1][:60] if last else ("exit %s" % rc if rc is not None else "no output")
    return "%s failed: %s" % (tool_name, tail)


# ---------------------------------------------------------------- synthetic data
# (MHz, width kHz, dB over floor, where: both|room|base, room_delta dB)
FAKE_CARRIERS = [
    (88.5, 150, 30, "both", 0), (91.1, 150, 26, "both", 0), (94.7, 150, 33, "both", 0),
    (98.1, 150, 28, "both", 13),     # louder by the window: under the bcast margin
    (101.5, 150, 31, "both", 0), (104.3, 150, 24, "both", 0), (106.7, 150, 29, "both", 0),
    (119.1, 25, 12, "both", 0),
    (139.95, 15, 18, "room", 0),     # VHF bug -> SUSPECT
    (162.0, 15, 16, "base", 0),      # only in the hallway -> ignored
    (162.55, 15, 20, "both", 0),
    (433.92, 20, 30, "room", 0),     # 433 bug -> ALERT
    (480.0, 30, 12, "both", 0),      # the Zero's own USB spur, cancels
    (521.0, 5600, 22, "both", 0),
    (836.5, 200, 17, "room", 0),     # your phone on the cell-850 uplink
    (881.5, 1400, 26, "both", 0), (886.0, 1400, 24, "both", 0),
    (915.0, 125, 14, "both", 0),
    (1090.0, 1000, 15, "both", 0),
    (1258.0, 6000, 24, "room", 0),   # 1.2 GHz analog video bug -> ALERT
]


# only on the air now and then: what one sweep misses and watching catches
FAKE_BURSTS = [(315.0, 20, 26, "room", 0)]


def fake_db(f, kind, rng, extra=()):
    """Synthetic rtl_power-like dB for an array of Hz (floor + carriers)."""
    f = np.asarray(f, dtype=float)
    floor = -45.0 - 3.0 * f / 1e9 + 2.0 * np.sin(f / 37e6) + rng.normal(0, 0.6, len(f))
    p = 10 ** (floor / 10)
    step = (f[1] - f[0]) if len(f) > 1 else 25e3
    for mhz, wk, a, where, delta in FAKE_CARRIERS + list(extra):
        if where != "both" and where != kind:
            continue
        lvl = a + (delta if kind == "room" else 0) + rng.normal(0, 1.0)
        sig = max(wk * 1e3 / 2.355, step * 0.6)
        if wk >= 1000:                               # wide: flat-topped
            x = np.maximum(0, np.abs(f - mhz * 1e6) - wk * 1e3 / 2)
            shape = np.exp(-0.5 * (x / (step * 1.5)) ** 2)
        else:
            shape = np.exp(-0.5 * ((f - mhz * 1e6) / sig) ** 2)
        p = p + 10 ** ((-45.0 + lvl) / 10) * shape
    return 10 * np.log10(p)


def fake_csv(f0, f1, binhz, kind="room", seed=1, extra=()):
    """rtl_power-format CSV for [f0, f1] (hops, rows, duplicate last bin, a
    centre spur per hop) so the sample path runs the real parser."""
    rng = np.random.RandomState((seed * 7919 + int(f0 / 1e5) + (11 if kind == "room" else 0))
                                % (2 ** 31))
    nh = est_hops(f0, f1)
    bw = (f1 - f0) / nh
    nb = max(8, int(2 ** math.ceil(math.log2(RTL_MAX_RATE / binhz))))
    step = RTL_MAX_RATE / nb
    rows = []
    for h in range(nh):
        lo, hi = f0 + h * bw, f0 + (h + 1) * bw
        n = max(1, int(round((hi - lo) / step)))
        hi = lo + n * step
        fc = lo + step * (np.arange(n) + 0.5)
        db = fake_db(fc, kind, rng, extra)
        if n >= 5:
            db[n // 2] += 7.0                        # the hop-centre spur
        vals = list(db) + [db[-1]]
        rows.append("2026-12-20, 12:00:00, %d, %d, %.2f, %d, %s" % (
            int(lo), int(hi), step, 4096, ", ".join("%.2f" % v for v in vals)))
    return "\n".join(rows) + "\n"


# ---------------------------------------------------------------- analysis
def smooth_db(x):
    """3-tap [1,2,1]/4 smoothing in LINEAR power (a 1-bin carrier loses <=3 dB,
    noise variance drops)."""
    x = np.asarray(x, dtype=float)
    if len(x) < 3:
        return x.copy()
    p = 10 ** (x / 10)
    pp = np.pad(p, 1, mode="edge")
    s = 0.25 * pp[:-2] + 0.5 * pp[1:-1] + 0.25 * pp[2:]
    return 10 * np.log10(s)


def dilate(x, k):
    """Running max over +-k bins (the baseline envelope)."""
    x = np.asarray(x, dtype=float)
    if k <= 0 or len(x) < 2:
        return x.copy()
    xp = np.pad(x, k, mode="edge")
    return np.lib.stride_tricks.sliding_window_view(xp, 2 * k + 1).max(axis=1)


def running_pct(x, w, q):
    """Running q-th percentile over a w-bin window, evaluated on a decimated
    grid and interpolated (cheap on the CM0)."""
    x = np.asarray(x, dtype=float)
    n = len(x)
    if n == 0:
        return x.copy()
    w = int(min(w, n))
    if w < 5:
        return np.full(n, float(np.percentile(x, q)))
    w |= 1
    half = w // 2
    xp = np.pad(x, half, mode="edge")
    win = np.lib.stride_tricks.sliding_window_view(xp, w)
    step = max(1, w // 8)
    centres = np.arange(0, n, step)
    vals = np.percentile(win[centres], q, axis=1)
    if centres[-1] != n - 1:
        centres = np.append(centres, n - 1)
        vals = np.append(vals, np.percentile(win[n - 1], q))
    return np.interp(np.arange(n), centres, vals)


def floor_of(x, binhz):
    """The room's noise floor: running 20th percentile over ~6 MHz, capped at
    the band's own 20th percentile + 6 dB so a wide signal (8 MHz video)
    can't lift the floor to its own level."""
    x = np.asarray(x, dtype=float)
    if not len(x):
        return x.copy()
    w = max(15, int(FLOOR_SPAN_HZ / binhz))
    local = running_pct(x, w, 20)
    return np.minimum(local, float(np.percentile(x, 20)) + 6.0)


def find_runs(mask, gap=MERGE_BINS):
    """Contiguous True runs as inclusive (lo, hi), merging runs separated by
    fewer than `gap` False bins."""
    idx = np.flatnonzero(np.asarray(mask, dtype=bool))
    if not len(idx):
        return []
    runs = []
    lo = prev = int(idx[0])
    for i in idx[1:]:
        i = int(i)
        if i - prev > gap:
            runs.append((lo, prev))
            lo = i
        prev = i
    runs.append((lo, prev))
    return runs


def _bands_match(room, base):
    if not base or base.get("preset") != room.get("preset"):
        return False
    rb, bb = room.get("bands", []), base.get("bands", [])
    if len(rb) != len(bb):
        return False
    return all(len(a["db"]) == len(b["db"]) and a["f0"] == b["f0"] and a["bin"] == b["bin"]
               for a, b in zip(rb, bb))


def self_comb_hz():
    """This Zero's own interference spacing: the shared rtlsdr fit if there is
    one, else the measured default. Sample mode never asks rtlsdr."""
    if not _fake():
        m = _rtl()
        try:
            if m is not None and hasattr(m, "comb_mhz"):
                return float(m.comb_mhz()) * 1e6
        except Exception:  # noqa: BLE001
            pass
    return SELF_COMB_HZ


def on_self_comb(f, width, bin_hz, comb_hz):
    """A narrow carrier sitting on a tooth of the Zero's own comb."""
    if not comb_hz or not SELF_LO <= f <= SELF_HI or bin_hz > SELF_MAX_BIN:
        return False
    if width > 3 * bin_hz:
        return False
    return abs(f - round(f / comb_hz) * comb_hz) <= 1.5 * bin_hz


def analyze(room, base=None, diff_db=None, alert_db=None, floor_db=FLOOR_DB,
            nobase_db=NOBASE_DB, comb_hz=None):
    """Judge a room sweep, against a baseline sweep if given. Pure.

    room/base: {"preset", "bands": [{"f0", "f1", "bin", "db": [...]}, ...]}.
    Returns (level, suspects, info). suspects (worst first): dicts
      f, f_lo, f_hi, width (Hz), db (room peak), base_db, excess (dB over the
      baseline envelope, None without baseline), snr (over local floor),
      label, bug, bcast, phone, known (a tower band or the Zero's own noise,
      no-baseline only), level.
    comb_hz: the Zero's own interference spacing (default self_comb_hz()).
    info: {"baseline": bool, "note": str}."""
    diff_db = setting_diff() if diff_db is None else diff_db
    alert_db = setting_alert() if alert_db is None else alert_db
    have_base = base is not None and _bands_match(room, base)
    if comb_hz is None and not have_base:
        comb_hz = self_comb_hz()
    note = ""
    if base is not None and not have_base:
        note = "baseline is from a different preset/grid: ignored"
    elif not have_base:
        note = "no baseline: weaker evidence"
    sus = []
    for bi, b in enumerate(room["bands"]):
        r = np.asarray(b["db"], dtype=float)
        if not len(r) or not np.isfinite(r).any():
            continue
        r = np.where(np.isfinite(r), r, np.nanmin(r))
        f = grid_freqs(b["f0"], b["f1"], b["bin"])[:len(r)]
        rs = smooth_db(r)
        fl = floor_of(rs, b["bin"])
        snr = rs - fl
        bugm, bcastm = _hint_flags(f)
        if have_base:
            bb = np.asarray(base["bands"][bi]["db"], dtype=float)
            bb = np.where(np.isfinite(bb), bb, np.nanmin(bb) if np.isfinite(bb).any() else -99.0)
            env = dilate(smooth_db(bb), DILATE_BINS)
            exc = rs - env
            need = np.where(bcastm, diff_db + BCAST_EXTRA, diff_db)
            mask = (exc >= need) & (snr >= floor_db)
        else:
            env = exc = None
            mask = snr >= nobase_db
        for lo, hi in find_runs(mask, MERGE_BINS):
            seg = slice(lo, hi + 1)
            k = lo + int(np.argmax(rs[seg]))
            h = band_hint(f[k])
            s = {"f": float(f[k]), "f_lo": float(f[lo] - b["bin"] / 2),
                 "f_hi": float(f[hi] + b["bin"] / 2),
                 "width": float((hi - lo + 1) * b["bin"]),
                 "db": round(float(r[k]), 1), "snr": round(float(snr[k]), 1),
                 "base_db": None, "excess": None, "band": bi, "known": False,
                 "label": h["label"], "bug": h["bug"], "bcast": h["bcast"],
                 "phone": h["phone"]}
            if have_base:
                ex = float(np.max(exc[seg]))
                s["excess"] = round(ex, 1)
                s["base_db"] = round(float(env[k]), 1)
                need_alert = alert_db + (BCAST_EXTRA if h["bcast"] else 0.0)
                s["level"] = "ALERT" if (h["bug"] and ex >= need_alert) else "SUSPECT"
            elif h["bcast"]:
                s["known"] = True                    # a tower band: listed, not flagged
                s["level"] = "CLEAR"
            elif on_self_comb(s["f"], s["width"], b["bin"], comb_hz):
                s["known"] = True                    # the Zero's own noise
                s["label"] = "this Zero's own noise"
                s["bug"] = False
                s["level"] = "CLEAR"
            else:
                s["level"] = "SUSPECT"               # weaker evidence: never ALERT
            sus.append(s)
    sus.sort(key=lambda s: (-LEVELS.index(s["level"]), s["known"],
                            -(s["excess"] if s["excess"] is not None else s["snr"])))
    sus = sus[:MAX_SUSPECTS]
    worst = max([LEVELS.index(s["level"]) for s in sus] + [0])
    return LEVELS[worst], sus, {"baseline": have_base, "note": note}


def mark_seen(suspects, prior, tol_hz=150e3):
    """Persistence across room sweeps: for each suspect, how many sweeps
    (this one + prior lists of suspect freqs) had a suspect within tol (or its
    own width). A real bug is continuous; sensors and phones come and go."""
    for s in suspects:
        tol = max(tol_hz, s["width"] / 2)
        s["seen"] = 1 + sum(1 for fl in prior if any(abs(f - s["f"]) <= tol for f in fl))
        s["sweeps"] = 1 + len(prior)
    return suspects


# ---------------------------------------------------------------- baselines on disk
def baseline_path(preset):
    return os.path.join(data_dir(), "baseline-%s.json" % preset)


def save_baseline(sweep):
    d = data_dir()
    os.makedirs(d, exist_ok=True)
    out = {"preset": sweep["preset"], "t": sweep["t"], "gain": sweep["gain"],
           "bands": [{"f0": b["f0"], "f1": b["f1"], "bin": b["bin"], "label": b["label"],
                      "db": [round(float(v), 1) for v in b["db"]]} for b in sweep["bands"]]}
    path = baseline_path(sweep["preset"])
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(out, fh, separators=(",", ":"))
    os.replace(tmp, path)
    return path


def load_baseline(preset):
    try:
        with open(baseline_path(preset)) as fh:
            d = json.load(fh)
        if not isinstance(d, dict) or d.get("preset") != preset or not d.get("bands"):
            return None
        return d
    except (OSError, ValueError):
        return None


def fmt_age(sec):
    if sec is None:
        return "never"
    sec = max(0, int(sec))
    if sec < 90:
        return "just now"
    if sec < 3600:
        return "%d min ago" % (sec // 60)
    if sec < 86400 * 2:
        return "%d h ago" % (sec // 3600)
    return "%d d ago" % (sec // 86400)


def fmt_mhz(hz):
    return "%.3f" % (hz / 1e6)


# ---------------------------------------------------------------- sweeper
class Sweeper:
    """Runs one preset pass (baseline or room) chunk by chunk on a thread.
    Real: one `rtl_power ... -1 -` per chunk, its stdout parsed into the grid.
    Fake: the same parser fed fake_csv(); never spawns anything."""

    def __init__(self, preset, kind="room", gain=None, fake=None, delay=0.25, n=0):
        self.preset, self.kind = preset, kind
        self.n = n           # which pass of a watch (the sample data varies by it)
        self.fake = _fake() if fake is None else fake
        self.gain = setting_gain() if gain is None else gain
        self.notch = setting_notch()
        self.delay = delay
        self.chunks = chunks(preset)
        self.bands = [{"f0": f0, "f1": f1, "bin": b, "label": lab,
                       "db": np.full(grid_size(f0, f1, b), np.nan)}
                      for f0, f1, b, lab in PRESETS[preset]["bands"]]
        self.state, self.err, self.done, self.cur = "idle", "", 0, ""
        self.busy = None     # who holds the dongle, when we couldn't get it
        self.warn = ""       # finished, but the data is suspect (wrong driver)
        self.result = None
        self.cmds = []
        self._scale = 1.0
        self._chunk_t0 = self.t0 = time.time()
        self._proc = None
        self._cancel = False
        self._lock = threading.Lock()
        self._plock = threading.Lock()

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()
        return self

    def cancel(self):
        with self._plock:
            self._cancel = True
        # sdr_release reaps rtl_power gently (SIGTERM, then a grace period) and
        # only then drops the claim. A bare SIGKILL here can wedge the V4, and
        # releasing first would let another app open the dongle too early.
        sdr_release(self)

    def run(self):
        self.state, self.t0 = "running", time.time()
        exe = None if self.fake else tool("rtl_power")
        if not self.fake and not exe:
            self.state, self.err = "error", "rtl_power not found (rtl-sdr-blog tools)"
            return self
        err, self.busy = sdr_acquire(self, self.fake)
        if err:
            self.state, self.err = "error", err
            return self
        try:
            return self._sweep(exe)
        finally:
            sdr_release(self)

    def _sweep(self, exe):
        for ci, ch in enumerate(self.chunks):
            if self._cancel:
                self.state = "cancelled"
                return self
            self.cur = ch["label"]
            self._chunk_t0 = time.time()
            if self.fake:
                text = fake_csv(ch["f0"], ch["f1"], ch["bin"], self.kind, 1 + self.n,
                                FAKE_BURSTS if self.n % 3 == 1 else ())
                if self.delay:
                    time.sleep(self.delay)
                err = ""
            else:
                text, err = self._rtl_power(exe, ch)
            if self._cancel:
                self.state = "cancelled"
                return self
            f, d = parse_csv(text or "", notch=self.notch)
            if err or not len(f):
                self.state, self.err = "error", err or "rtl_power returned no data"
                return self
            g = to_grid(f, d, ch["f0"], ch["f1"], ch["bin"])
            with self._lock:
                arr = self.bands[ch["band"]]["db"]
                arr[ch["off"]:ch["off"] + len(g)] = g
                self.done = ci + 1
            if ci == 0 and not self.fake:            # learn this device's real pace
                took = time.time() - self._chunk_t0
                self._scale = max(0.3, min(5.0, took / max(0.1, est_chunk_s(ch))))
        bands = []
        for b in self.bands:
            a = b["db"]
            good = np.isfinite(a)
            if good.any() and not good.all():
                i = np.arange(len(a))
                a = np.interp(i, i[good], a[good])
            bands.append(dict(b, db=a))
        self.result = {"preset": self.preset, "kind": self.kind, "t": time.time(),
                       "gain": self.gain, "bands": bands}
        self.state = "done"
        return self

    def _rtl_power(self, exe, ch):
        argv = rtl_power_cmd(ch["f0"], ch["f1"], ch["bin"], self.gain, exe)
        self.cmds.append(" ".join(argv))
        with self._plock:                 # cancel() sees the proc, or we see the cancel
            if self._cancel:
                return "", ""
            try:
                p = _spawn(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            except OSError as e:
                return "", "rtl_power: %s" % e
            self._proc = p
        try:
            out, errt = p.communicate(timeout=est_chunk_s(ch) * 4 + 20)
        except subprocess.TimeoutExpired:
            _reap(p)                             # SIGTERM + grace, SIGKILL last
            try:
                p.communicate(timeout=2)
            except Exception:  # noqa: BLE001
                pass
            return "", "rtl_power hung: SDR busy or unplugged?"
        finally:
            self._proc = None
            _reap(p)
        if self._cancel:
            return "", ""
        if not parse_csv(out, notch=False)[0].size:
            return "", classify_error(errt, p.returncode)
        if _err_kind(errt) == "driver":
            self.warn = DRIVER_HINT
        return out, ""

    def status(self):
        """Snapshot for the UI: state, progress 0..1, eta s, partial bands."""
        total = len(self.chunks)
        with self._lock:
            done = self.done
            bands = [dict(b, db=b["db"].copy()) for b in self.bands]
        frac = done / float(total)
        eta = 0.0
        if self.state == "running" and done < total:
            cur = est_chunk_s(self.chunks[done]) * self._scale
            inside = min(0.95, (time.time() - self._chunk_t0) / max(0.1, cur))
            frac = (done + inside) / float(total)
            eta = cur * (1 - inside) + sum(est_chunk_s(c) for c in self.chunks[done + 1:]) \
                * self._scale
            if self.fake:
                eta = (total - done) * self.delay
        return {"state": self.state, "kind": self.kind, "preset": self.preset, "owner": self,
                "done": done, "total": total, "frac": frac, "eta": eta,
                "band": self.cur, "err": self.err, "busy": self.busy, "warn": self.warn,
                "bands": bands}


def display_strip(bands, w):
    """0..1 column heights for a live spectrum row: each band gets an equal
    share of w px (max-pooled), normalised to its own floor. Unswept = 0.
    Returns (cols, boundaries_px)."""
    cols = [0.0] * w
    nb = len(bands)
    if not nb or w <= 0:
        return cols, []
    edges = [int(round(i * w / nb)) for i in range(nb + 1)]
    for i, b in enumerate(bands):
        a = np.asarray(b["db"], dtype=float)
        x0, x1 = edges[i], edges[i + 1]
        if x1 <= x0 or not len(a):
            continue
        fin = a[np.isfinite(a)]
        if not len(fin):
            continue
        lo = float(np.percentile(fin, 10))
        for px in range(x0, x1):
            s = (px - x0) * len(a) // (x1 - x0)
            e = max(s + 1, (px + 1 - x0) * len(a) // (x1 - x0))
            seg = a[s:e]
            seg = seg[np.isfinite(seg)]
            if len(seg):
                cols[px] = max(0.0, min(1.0, (float(seg.max()) - lo) / 35.0))
    return cols, edges[1:-1]


# ---------------------------------------------------------------- locate
LOC_RATE = 1_024_000
LOC_OFFSET = 250_000     # tune off the signal so the RTL's DC spur isn't on it
LOC_NFFT = 1024          # 1 kHz bins
LOC_FRAMES = 16          # FFT frames averaged per reading (16384 I/Q = 16 ms)
LOC_GAINS = (40, 30, 20, 10, 1)


def measure_iq(raw, width_hz=25e3, offset=LOC_OFFSET, rate=LOC_RATE, nfft=LOC_NFFT,
               frames=LOC_FRAMES):
    """One reading from raw rtl_sdr u8 I/Q bytes: the peak power (dBFS-ish)
    within +-width/2 of the target (which sits at +offset from centre), the
    median floor elsewhere, and the fraction of clipped ADC samples. Pure."""
    u = np.frombuffer(raw, dtype=np.uint8)
    need = 2 * nfft * frames
    if len(u) < 2 * nfft:
        return None
    u = u[:need] if len(u) >= need else u[:(len(u) // (2 * nfft)) * 2 * nfft]
    clip = float(np.mean((u == 0) | (u == 255)))
    x = ((u[0::2].astype(np.float32) - 127.5) + 1j * (u[1::2].astype(np.float32) - 127.5)) / 127.5
    fr = len(x) // nfft
    X = x[:fr * nfft].reshape(fr, nfft) * np.hanning(nfft).astype(np.float32)
    P = np.fft.fftshift(np.mean(np.abs(np.fft.fft(X, axis=1)) ** 2, axis=0)) / nfft
    binw = rate / float(nfft)
    tgt = nfft // 2 + int(round(offset / binw))
    half = int(max(3, min(100, width_hz / 2 / binw)))
    a, b = max(0, tgt - half), min(nfft, tgt + half + 1)
    lvl = 10 * math.log10(float(P[a:b].max()) + 1e-12)
    m = np.ones(nfft, dtype=bool)
    m[a:b] = False
    m[nfft // 2 - 6:nfft // 2 + 7] = False
    m[:nfft // 16] = False                            # skip the filter skirts
    m[-nfft // 16:] = False
    floor = 10 * math.log10(float(np.median(P[m])) + 1e-12)
    return {"level": lvl, "floor": floor, "snr": lvl - floor, "clip": clip}


class Trend:
    """Warmer/colder from a fast and a slow EMA of the level."""

    def __init__(self, fast=0.5, slow=0.08, band=1.5):
        self.a_f, self.a_s, self.band = fast, slow, band
        self.fast = self.slow = None
        self.best = None
        self.hist = []

    def reset(self):
        self.fast = self.slow = self.best = None
        self.hist = []

    def push(self, v):
        self.fast = v if self.fast is None else self.fast + self.a_f * (v - self.fast)
        self.slow = v if self.slow is None else self.slow + self.a_s * (v - self.slow)
        self.best = self.fast if self.best is None else max(self.best, self.fast)
        self.hist.append(self.fast)
        del self.hist[:-60]
        return self.word()

    def word(self):
        if self.fast is None:
            return "..."
        d = self.fast - self.slow
        return "warmer" if d > self.band else "colder" if d < -self.band else "steady"


class Locator:
    """Streams rtl_sdr I/Q around one suspect and measures it ~8x a second.
    Tuned LOC_OFFSET below the target so the DC spur sits elsewhere. Fake:
    a level that rises and falls as if you walked past it."""

    def __init__(self, f_hz, width_hz=25e3, gain=None, fake=None):
        self.f, self.width = float(f_hz), float(width_hz)
        self.fake = _fake() if fake is None else fake
        self.gain = setting_gain() if gain is None else gain
        self.err = ""
        self.busy = None
        self.last = None
        self.seq = 0
        self.last_t = 0.0
        self.cmd = ""
        self._proc = None
        self._stop = False
        self._gen = 0            # bumps per stream, so a dead reader can't act late
        self._t0 = time.time()
        self._lock = threading.Lock()
        self._errlines = []

    def start(self):
        self._stop, self.err, self.busy, self.last = False, "", None, None
        self._t0, self.last_t = time.time(), 0.0
        exe = None if self.fake else tool("rtl_sdr")
        if not self.fake and not exe:
            self.err = "rtl_sdr not found (rtl-sdr-blog tools)"
            return self
        self.err, self.busy = sdr_acquire(self, self.fake)
        if self.err or self.fake:
            return self
        argv = rtl_sdr_cmd(self.f - LOC_OFFSET, LOC_RATE, self.gain, exe)
        self.cmd = " ".join(argv)
        self._gen += 1
        try:
            self._proc = _spawn(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        except OSError as e:
            self.err = "rtl_sdr: %s" % e
            sdr_release(self)
            return self
        threading.Thread(target=self._errs, args=(self._proc,), daemon=True).start()
        threading.Thread(target=self._reader, args=(self._proc, self._gen), daemon=True).start()
        return self

    def _errs(self, p):
        for line in iter(p.stderr.readline, b""):
            self._errlines.append(line.decode("utf-8", "replace"))
            del self._errlines[:-20]

    def _reader(self, p, gen=0):
        blk = 2 * LOC_NFFT * LOC_FRAMES
        n, got = 0, False
        while not self._stop and gen == self._gen and p.poll() is None:
            raw = p.stdout.read(blk)
            if not raw:
                break
            n += 1
            if len(raw) < blk:
                continue
            got = True
            if n % 8:                                 # ~62 blocks/s -> ~8 readings/s
                continue
            m = measure_iq(raw, self.width)
            if m:
                with self._lock:
                    self.seq += 1
                    m["seq"] = self.seq
                    self.last, self.last_t = m, time.time()
        if self._stop or gen != self._gen:
            return                                    # stopped or restarted on purpose
        if not got:
            time.sleep(0.2)
            if self._stop or gen != self._gen:
                return
            self.err = classify_error("".join(self._errlines), p.poll(), "rtl_sdr")
        sdr_release(self)                             # stream died: give the dongle back

    def read(self):
        if self.err:
            return None
        if self.fake:
            t = time.time() - self._t0
            lvl = -62 + 22 + 16 * math.sin(t / 2.5) + np.random.normal(0, 0.8) \
                - (40 - self.gain) * 0.3
            self.seq += 1
            self.last_t = time.time()
            return {"level": lvl, "floor": -62.0, "snr": lvl + 62, "clip": 0.0, "seq": self.seq}
        with self._lock:
            return self.last

    def stale(self, after=3.0):
        """True when a started stream has gone quiet (dongle pulled, hung)."""
        if self.fake or self.err:
            return False
        ref = self.last_t or self._t0
        return time.time() - ref > after

    def set_gain(self, g):
        self._halt()                 # keep the claim across the restart
        self.gain = g
        self.start()

    def _halt(self):
        self._stop = True
        self._gen += 1
        p, self._proc = self._proc, None
        _reap(p)

    def stop(self):
        self._halt()
        sdr_release(self)


class Watcher:
    """Sweeps the room over and over and adds the passes up, for transmitters
    that are silent most of the time: a bug that stores audio and sends it in
    bursts, a voice-activated one, a GPS tracker reporting now and then. Each
    pass that catches one counts; nothing is forgotten when it goes quiet."""

    def __init__(self, preset, base=None, fake=None, delay=0.25):
        self.preset, self.base = preset, base
        self.fake, self.delay = fake, delay
        self.passes, self.found = 0, []
        self.info = {"baseline": False, "note": ""}
        self.t0, self.gain = time.time(), setting_gain()
        self.sweeper = None

    def start(self):
        """Begin the next pass."""
        self.sweeper = Sweeper(self.preset, "room", fake=self.fake, delay=self.delay,
                               n=self.passes).start()
        return self

    def stop(self):
        if self.sweeper:
            self.sweeper.cancel()
            self.sweeper = None

    def add(self, room):
        """Fold one finished pass in. -> suspects never seen before this pass."""
        lvl, sus, self.info = analyze(room, self.base)
        self.passes += 1
        self.gain = room.get("gain", self.gain)
        fresh = []
        for s in sus:
            # one wide signal can come back in pieces: anything it touches is it
            near = [o for o in self.found if abs(o["f"] - s["f"]) <= 150e3
                    or (s["f_lo"] < o["f_hi"] and o["f_lo"] < s["f_hi"])]
            if near:
                parts = near + [s]
                o = dict(max(parts, key=_strength))    # keep the best look at it
                o["level"] = max((p["level"] for p in parts), key=LEVELS.index)
                o["f_lo"] = min(p["f_lo"] for p in parts)
                o["f_hi"] = max(p["f_hi"] for p in parts)
                o["width"] = o["f_hi"] - o["f_lo"]
                o["hits"] = sorted({self.passes}.union(*(p["hits"] for p in near)))
                self.found = [x for x in self.found if not any(x is n for n in near)]
                if any(x is n for x in fresh for n in near):
                    fresh = [x for x in fresh if not any(x is n for n in near)]
                    if min(o["hits"]) == self.passes:
                        fresh.append(o)
            else:
                o = dict(s, hits=[self.passes])
                fresh.append(o)
            self.found.append(o)
        for o in self.found:
            o["seen"], o["sweeps"] = len(o["hits"]), self.passes
        self.found.sort(key=lambda o: (-LEVELS.index(o["level"]), o["known"], -o["seen"],
                                       -_strength(o)))
        return [o for o in fresh if not o["known"]]

    def result(self):
        """The same shape a single sweep's results screen uses."""
        worst = max([LEVELS.index(o["level"]) for o in self.found] + [0])
        return {"level": LEVELS[worst], "suspects": self.found, "info": self.info,
                "preset": self.preset, "gain": self.gain,
                "base_t": self.base["t"] if self.base else None}


def _strength(s):
    return s["excess"] if s["excess"] is not None else s["snr"]


def pattern(s):
    """How a suspect behaved over several passes, in one word."""
    if s.get("sweeps", 1) < 3:
        return ""
    return "steady" if s["seen"] >= 0.8 * s["sweeps"] else "once" if s["seen"] == 1 else "bursts"


def sweep_sync(preset, kind="room", gain=None, fake=None):
    """Blocking sweep (CLI). Returns the Sweeper (state, err, result)."""
    return Sweeper(preset, kind, gain=gain, fake=fake, delay=0).run()


if __name__ == "__main__":
    b = sweep_sync("bugs", "baseline").result
    r = sweep_sync("bugs", "room").result
    lvl, sus, info = analyze(r, b)
    print(lvl, info)
    for s in sus:
        print(fmt_mhz(s["f"]), s["level"], s["excess"], s["label"])
