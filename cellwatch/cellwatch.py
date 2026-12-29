#!/usr/bin/env python3
"""cellwatch: listen for a fake cell tower (IMSI catcher / "Stingray") on GSM.

THE THREAT
A cell-site simulator pretends to be a tower. The common trick against modern
phones is a downgrade: jam or refuse LTE/5G so the phone falls back to 2G GSM,
then offer a GSM cell the attacker controls. GSM authenticates the phone but not
the network, and can run with weak or no encryption (A5/2, A5/0), so the box
can log IMSIs, track the phone and, on some kit, read traffic. EFF describes the
downgrade, and why Android added an "allow 2G" switch and iOS Lockdown Mode
refuses 2G:
  https://www.eff.org/deeplinks/2022/01/victory-google-releases-disable-2g-feature-new-android-smartphones
  https://www.eff.org/deeplinks/2023/09/apple-and-google-are-introducing-new-ways-defeat-cell-site-simulators-it-enough

THE US SITUATION (checked 2026-12-20)
No major US carrier runs GSM anymore:
  * AT&T shut its 2G GSM network on 2017-01-01 (planned since 2012).
    https://www.rcrwireless.com/20160324/carriers/att-shutdown-2g-gsm-network-jan-1-2017-tag17
    https://www.gsmarena.com/at_t_has_officially_shut_down_its_2g_network-blog-22811.php
  * Verizon never ran GSM (CDMA), and has retired that too.
  * T-Mobile, the last holdout, retired its GSM network on 2026-08-03, after
    pushing the date back from 2024 and 2025.
    https://www.fierce-network.com/wireless/t-mobile-shut-down-2g-gsm-network-summer
    https://macrumors.com/2026/08/06/t-mobile-2g-network-disabled/
So on the US mainland a GSM cell on the air is itself unusual. With
CELLWATCH_REGION=us (the default) any GSM cell you haven't put in a baseline is
SUSPECT, and a strong one is ALERT. Not confirmed: small regional or territory
networks (Puerto Rico, USVI, Alaska). If you are near one, or abroad where GSM is
normal, set CELLWATCH_REGION=other: then only the baseline rules apply.

THE METHOD
kalibrate-rtl (`kal -s BAND -v`) sweeps a GSM band with the RTL-SDR, finds the
channels with energy, and keeps those that carry a frequency-correction burst
(FCCH, the beacon every GSM cell sends). For each cell it reports the channel
(ARFCN), the carrier's frequency offset and a power number. -v also prints the
band's noise threshold, which gives a gain-independent strength (dB over floor).
A cell's identity here is its ARFCN (unique across 850/900).

Rules, per cell:
  GSM    region us, a GSM cell not in your baseline            -> SUSPECT
  NEW    a baseline exists for this place and the cell isn't in it -> SUSPECT
  BLINK  the cell wasn't there on the last scan here (<2 h ago) -> SUSPECT
  LOUD   not in baseline, >= LOUD_DB louder than the median of the other cells
         in the same band                                       -> SUSPECT
  BOOST  in baseline, but >= BOOST_DB stronger than when baselined -> SUSPECT
  CLOCK  carrier offset >= CLOCK_KHZ away from the other cells' median (or
         >= CLOCK_ABS_KHZ from 0 when fewer than 3 cells)       -> SUSPECT
  ALERT  (GSM or NEW or BLINK or BOOST) and the cell is STRONG (>= STRONG_DB
         over the floor) or LOUD. ALERT beeps.
Why CLOCK: a real BTS holds its carrier to 0.05 ppm (~45 Hz at 900 MHz), and the
V4's TCXO is ~1 ppm, so real cells agree with each other to well under 1 kHz
(kal itself warns past 1 kHz). An SDR-built fake cell without a GPS/OCXO clock can
sit several ppm off. 3 kHz is ~3.5 ppm: conservative, so a decent fake isn't
caught, and CLOCK alone never ALERTs.

ITS LIMITS
  * GSM only, 850 and 900. LTE/5G catchers, and GSM on PCS-1900 / DCS-1800 (the
    downlinks are above the dongle's ~1.77 GHz), are invisible to it.
  * kal sees a cell; it doesn't decode the cell ID, LAC or neighbour list, so a
    catcher copying a real cell's channel looks like that cell.
  * Power depends on where you stand. Walk around and BOOST/LOUD will move.
  * The 900 MHz range in the US holds pagers (929-932 MHz) and private LTE
    (935-940 MHz) that can look like GSM to kal; us scans 850 by default.
  * A hit is a reason to look, not proof.

Receive only. Nothing here transmits. Nothing here draws; main.py and cli.py
import it. Headless without CP0_REAL, a sample scan stands in and no tool runs.
"""
import atexit
import json
import math
import os
import re
import select
import shutil
import statistics
import subprocess
import threading
import time

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

LEVELS = ("CLEAR", "SUSPECT", "ALERT")
REGIONS = ("us", "other")

# thresholds (dB, kHz); the strength ones can be tuned with settings
STRONG_DB = 20.0        # dB over the band's floor = a strong, close carrier
STRONG_ABS_DB = 120.0   # fallback when kal printed no floor: 20*log10(power)
LOUD_DB = 12.0          # dB above the median of the other cells in the band
BOOST_DB = 15.0         # dB above the strength when baselined
CLOCK_KHZ = 3.0         # offset spread vs the other cells' median
CLOCK_ABS_KHZ = 8.0     # offset from 0 when there are too few cells to compare
BLINK_WINDOW = 2 * 3600 # a previous scan older than this doesn't count
BAND_TIMEOUT = 900      # seconds before a stuck kal is killed

# kal band argument -> (kal's own name, ARFCN order kal walks, family)
BANDS = {
    "GSM850": ("GSM-850", list(range(128, 252)), "850"),
    "GSM-R": ("GSM-R-900", list(range(955, 975)), "900"),
    "GSM900": ("GSM-900", list(range(1, 125)), "900"),
    "EGSM": ("E-GSM-900", list(range(0, 125)) + list(range(975, 1024)), "900"),
}
_NAME_CHANS = {v[0]: set(v[1]) for v in BANDS.values()}
DEFAULT_BANDS = {"us": "GSM850", "other": "GSM850,EGSM"}
# first-run guesses for one band on the CM0 (seconds); replaced by real timings
EST_SECS = {"GSM850": 120, "GSM-R": 25, "GSM900": 120, "EGSM": 170}
US_PAGING_MHZ = (929.0, 932.0)

HONEST = ("sees GSM only (850/900). Can't see LTE/5G catchers or PCS-1900. "
          "A hit is a reason to look, not proof.")


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def mode():
    return "sample" if _fake() else "real"


# ---------------------------------------------------------------- settings
def setting(name, default=None):
    """CELLWATCH_* from the env (bare or CP0_-prefixed) or ~/.config/cp0/settings."""
    v = os.environ.get(name)
    if v:
        return v
    if cp0 is not None:
        return cp0.setting(name, default)
    return os.environ.get("CP0_" + name) or default


def _num(name, default):
    try:
        return float(setting(name, default))
    except (TypeError, ValueError):
        return default


def setting_region():
    r = str(setting("CELLWATCH_REGION", "us")).strip().lower()
    return r if r in REGIONS else "us"


def setting_bands(region):
    raw = setting("CELLWATCH_BANDS") or DEFAULT_BANDS.get(region, "GSM850")
    out = []
    for b in re.split(r"[,\s]+", raw.upper()):
        b = {"GSM-850": "GSM850", "850": "GSM850", "GSM-900": "GSM900", "900": "GSM900",
             "E-GSM": "EGSM", "EGSM900": "EGSM", "GSMR": "GSM-R"}.get(b, b)
        if b in BANDS and b not in out:
            out.append(b)
    return out or ["GSM850"]


def setting_gain():
    """CELLWATCH_GAIN in dB for kal -g; empty/auto = kal's default (tuner AGC)."""
    g = str(setting("CELLWATCH_GAIN", "") or "").strip().lower()
    if not g or g == "auto":
        return None
    try:
        return float(g)
    except ValueError:
        return None


def thresholds():
    return {"strong_db": _num("CELLWATCH_STRONG_DB", STRONG_DB),
            "strong_abs_db": _num("CELLWATCH_STRONG_ABS_DB", STRONG_ABS_DB),
            "loud_db": LOUD_DB, "boost_db": BOOST_DB,
            "clock_khz": _num("CELLWATCH_CLOCK_KHZ", CLOCK_KHZ),
            "clock_abs_khz": CLOCK_ABS_KHZ}


# ---------------------------------------------------------------- channels
def family(chan):
    if 128 <= chan <= 251:
        return "850"
    if 0 <= chan <= 124 or 955 <= chan <= 1023:
        return "900"
    return "?"


def band_of(chan):
    if 128 <= chan <= 251:
        return "GSM-850"
    if 955 <= chan <= 974:
        return "GSM-R-900"
    if 975 <= chan <= 1023 or chan == 0:
        return "E-GSM-900"
    if 1 <= chan <= 124:
        return "GSM-900"
    return "?"


def chan_freq(chan):
    """Downlink MHz for an ARFCN (850/900 families)."""
    if 128 <= chan <= 251:
        return round(869.2 + 0.2 * (chan - 128), 1)
    if 0 <= chan <= 124:
        return round(935.0 + 0.2 * chan, 1)
    if 955 <= chan <= 1023:
        return round(935.0 + 0.2 * (chan - 1024), 1)
    return 0.0


def _band_from_freq(mhz):
    if 869 <= mhz <= 894:
        return "GSM-850"
    if 921 <= mhz <= 925.1:
        return "GSM-R-900"
    if 925 <= mhz <= 960:
        return "E-GSM-900" if mhz < 935.2 else "GSM-900"
    return "?"


# ---------------------------------------------------------------- parser
_UNIT = {"ghz": 1e6, "mhz": 1e3, "khz": 1.0, "hz": 1e-3}   # -> kHz
_CHAN_RE = re.compile(
    r"chan(?:nel)?\s*[:=]?\s*(\d+)\s*"
    r"\(\s*([\d.]+)\s*(GHz|MHz|kHz|Hz)"
    r"(?:\s*([+-])\s*([\d.]+)\s*(GHz|MHz|kHz|Hz))?\s*\)"
    r"(?:[^\n\d]*?power\s*[:=]?\s*([\d.]+(?:[eE][+-]?\d+)?))?", re.I)
_HEAD_RE = re.compile(r"^\s*((?:E-|GSM-R-)?(?:GSM|DCS|PCS)-\d{3,4})\s*:\s*$", re.I)
_SCANNING_RE = re.compile(r"Scanning for\s+(\S+)\s+base stations", re.I)
_FLOOR_RE = re.compile(r"channel detect threshold:\s*([\d.]+(?:[eE][+-]?\d+)?)", re.I)


def _db(x):
    return round(20.0 * math.log10(max(float(x), 1e-9)), 1)


def parse_kal(text):
    """Parse `kal -s BAND [-v]` output (stdout and stderr mixed is fine) into
    (cells, floors). cells: [{chan, band, freq (MHz), offset_khz, power, db,
    floor_db, snr}]; floors: {band: floor_db}. Tolerant: any unit (GHz/MHz/kHz/
    Hz), '+ '/'- ' or no offset, no power, no band header (band from the ARFCN),
    CR progress lines ("...chan 131\\r"), and noise lines are all fine."""
    cells, floors, band, pending_floor = [], {}, None, None
    for line in re.split(r"[\r\n]+", text or ""):
        m = _SCANNING_RE.search(line)
        if m:
            band = m.group(1).upper()
            if pending_floor is not None:
                floors[band] = pending_floor
            continue
        m = _HEAD_RE.match(line)
        if m:
            band = m.group(1).upper()
            if pending_floor is not None:
                floors.setdefault(band, pending_floor)
            continue
        m = _FLOOR_RE.search(line)
        if m:
            pending_floor = _db(m.group(1))
            if band:
                floors[band] = pending_floor
            continue
        m = _CHAN_RE.search(line)
        if not m or line.lstrip().startswith("..."):
            continue
        chan = int(m.group(1))
        mhz = float(m.group(2)) * _UNIT[m.group(3).lower()] / 1e3
        off = 0.0
        if m.group(4):
            off = float(m.group(5)) * _UNIT[m.group(6).lower()]
            if m.group(4) == "-":
                off = -off
        power = float(m.group(7)) if m.group(7) else None
        b = band if band and chan in _NAME_CHANS.get(band, ()) else band_of(chan)
        if b == "?":
            b = band or _band_from_freq(mhz)
        cells.append({"chan": chan, "band": b, "freq": round(mhz, 1),
                      "offset_khz": round(off, 3), "power": power,
                      "db": _db(power) if power is not None else None,
                      "floor_db": None, "snr": None, "fam": family(chan)})
    # attach the floor of the band each cell was scanned in
    for c in cells:
        fl = floors.get(c["band"])
        if fl is None and len(floors) == 1:
            fl = next(iter(floors.values()))
        if fl is not None and c["db"] is not None:
            c["floor_db"] = fl
            c["snr"] = round(c["db"] - fl, 1)
    return cells, floors


def merge_cells(cells):
    """One entry per ARFCN (GSM900 and EGSM overlap): keep the stronger."""
    best = {}
    for c in cells:
        k = c["chan"]
        if k not in best or (c["db"] or 0) > (best[k]["db"] or 0):
            best[k] = c
    return sorted(best.values(), key=lambda c: c["chan"])


# ---------------------------------------------------------------- dongle sharing
# One client at a time, strictly: opening the dongle while another process has
# it once wedged the V4L on USB until it was replugged. So every kal launch goes
# through sdr_acquire() (SDK rtlsdr: status() never opens the dongle, then
# claim()), and every end of a scan -- done, cancel, error, app exit -- through
# sdr_release(). On a device without the SDK module it falls back to the old
# unguarded behaviour. FAKE never touches rtlsdr or any process;
# CELLWATCH_SAMPLE_BUSY=<name> fakes "held by <name>" for previews/tests.
OWNER = "cellwatch"
_UNSET = object()
_RTL = _UNSET          # the rtlsdr module, None (old device), or a selftest stub
_HOLD = {"by": None}   # the Scan that currently holds our claim
_OWN = []              # kal processes we started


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
    """Stop one of our kal runs and wait for it, so the dongle is really free."""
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
                    p.wait(2)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(2)
        except Exception:  # noqa: BLE001
            pass
    if p in _OWN:
        _OWN.remove(p)


def _stop_own():
    for p in list(_OWN):
        _reap(p)


def sdr_acquire(holder, fake=None):
    """Call before launching kal. Returns ("", None) when `holder` may open the
    dongle, else (message, busy_by) and nothing may be launched."""
    fake = _fake() if fake is None else fake
    if fake:
        who = os.environ.get("CELLWATCH_SAMPLE_BUSY", "").strip()
        return (busy_msg(who), who) if who else ("", None)
    _stop_own()                   # our previous scan's kal must be gone first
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
            return MSG["absent"], None
        try:
            who = m.claim(OWNER)
        except Exception:  # noqa: BLE001
            who = None
        if who:                   # somebody (the sdr app...) got there first: back off
            return busy_msg(who), who
    _HOLD["by"] = holder
    return "", None


def sdr_release(holder):
    """Kill our kal and give the dongle back, if `holder` still holds it."""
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


MSG = {
    "busy": "SDR busy: another app (sdr, rtl_433, kismet...) has the dongle. "
            "Close it and scan again.",
    "absent": "no RTL-SDR found. Plug in the dongle (a powered hub helps).",
    "permission": "couldn't open the RTL-SDR (unplugged, or no permission).",
}


def _err_kind(text):
    """busy | absent | permission | driver | None. The SDK's
    rtlsdr.classify_error first; kal's own wordings (and old devices without
    the module) fall back to the checks cellwatch always had."""
    kind = None
    m = _rtl()
    if m is not None:
        try:
            kind = m.classify_error(text)
        except Exception:  # noqa: BLE001
            kind = None
    if kind:
        return kind
    t = (text or "").lower()
    if "usb_claim_interface" in t or "resource busy" in t:
        return "busy"
    if "no supported devices" in t or "no devices found" in t:
        return "absent"
    if "usrp_source::open" in t or "failed to open rtlsdr" in t or "rtlsdr_open" in t:
        return "permission"
    if "pll not locked" in t:
        return "driver"
    return None


def classify_error(text, rc):
    """A clear message for the ways kal fails, or '' if it looks fine."""
    t = (text or "").lower()
    if "kal not installed" in t:
        return "kal not installed: run system/sdr/install-kal.sh on the device."
    kind = _err_kind(text)
    if kind in MSG:
        return MSG[kind]
    if "bad band" in t:
        return "kal doesn't know that band (check CELLWATCH_BANDS)."
    if rc not in (0, None):
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        return "kal failed (exit %s): %s" % (rc, lines[-1][:80] if lines else "no output")
    return ""


def warn_of(text):
    if "pll not locked" in (text or "").lower():
        return ("tuner said 'PLL not locked': the V4 needs the rtl-sdr-blog "
                "driver (system/sdr/install-driver.sh) or results are noise.")
    return ""


# ---------------------------------------------------------------- analysis
def _strength(c):
    """Comparable strength: dB over floor when known, else raw dB."""
    return c["snr"] if c.get("snr") is not None else c.get("db")


def analyze(cells, region="us", baseline=None, prev=None, th=None, now=None,
            bands=None):
    """Judge one scan. baseline: {"cells": {chan: {...}}} or None. prev: the
    last scan here {"time", "bands", "cells": [...]}, or None. Returns
    (level, rows, gone, notes). rows are the cells worst first, each with
    flags [..], strong, level, why [..], base_db, rel_db, dev_khz. gone: baseline
    cells in the scanned bands that weren't heard. Pure: no I/O."""
    th = th or thresholds()
    now = now or time.time()
    cells = merge_cells(cells)
    base_cells = (baseline or {}).get("cells") or {}
    has_base = baseline is not None
    fams = {BANDS[b][2] for b in (bands or []) if b in BANDS} or {c["fam"] for c in cells}
    prev_ok = bool(prev) and now - prev.get("time", 0) <= BLINK_WINDOW
    prev_chans = {c["chan"] for c in (prev or {}).get("cells", [])} if prev_ok else set()
    prev_fams = {BANDS[b][2] for b in (prev or {}).get("bands", []) if b in BANDS} if prev_ok else set()

    offs = [c["offset_khz"] for c in cells]
    ref_off = statistics.median(offs) if len(offs) >= 3 else None

    rows, worst = [], 0
    for c in cells:
        r = dict(c, flags=[], why=[], strong=False, level="CLEAR",
                 base_db=None, rel_db=None, dev_khz=None)
        key = str(c["chan"])
        in_base = key in base_cells
        s = _strength(c)
        # strong: over the floor, or raw dB when kal gave no floor
        if c.get("snr") is not None:
            r["strong"] = c["snr"] >= th["strong_db"]
        elif c.get("db") is not None:
            r["strong"] = c["db"] >= th["strong_abs_db"]
        others = [o["db"] for o in cells
                  if o is not c and o["band"] == c["band"] and o["db"] is not None]
        if len(others) >= 2 and c["db"] is not None:
            r["rel_db"] = round(c["db"] - statistics.median(others), 1)

        if region == "us" and not in_base:
            r["flags"].append("GSM")
            r["why"].append("GSM in the US: no carrier runs it since Aug 2026")
        if has_base and not in_base:
            r["flags"].append("NEW")
            r["why"].append("new: not in this place's baseline")
        if prev_ok and c["fam"] in prev_fams and c["chan"] not in prev_chans:
            r["flags"].append("BLINK")
            r["why"].append("blinked in: not there on the last scan")
        if not in_base and r["rel_db"] is not None and r["rel_db"] >= th["loud_db"]:
            r["flags"].append("LOUD")
            r["why"].append("loud: %.0f dB over the band's other cells" % r["rel_db"])
        if in_base:
            b = base_cells[key]
            bs = b.get("snr") if c.get("snr") is not None and b.get("snr") is not None else b.get("db")
            if bs is not None and s is not None:
                r["base_db"] = bs
                if s - bs >= th["boost_db"]:
                    r["flags"].append("BOOST")
                    r["why"].append("boost: %.0f dB stronger than when baselined" % (s - bs))
        if ref_off is not None:
            r["dev_khz"] = round(c["offset_khz"] - ref_off, 2)
            if abs(r["dev_khz"]) >= th["clock_khz"]:
                r["flags"].append("CLOCK")
                r["why"].append("clock: %+.1f kHz off the other cells "
                                "(SDR-built cells drift)" % r["dev_khz"])
        elif abs(c["offset_khz"]) >= th["clock_abs_khz"]:
            r["dev_khz"] = c["offset_khz"]
            r["flags"].append("CLOCK")
            r["why"].append("clock: %+.1f kHz off its channel" % c["offset_khz"])

        hot = r["strong"] or "LOUD" in r["flags"]
        risky = any(f in r["flags"] for f in ("GSM", "NEW", "BLINK", "BOOST"))
        pager = (region == "us" and c["fam"] == "900"
                 and US_PAGING_MHZ[0] <= c["freq"] <= US_PAGING_MHZ[1])
        if risky and hot and not pager:
            r["level"] = "ALERT"
        elif r["flags"]:
            r["level"] = "SUSPECT"
        if pager:
            r["why"].append("929-932 MHz is US paging: likely a pager")
        if r["strong"]:
            r["why"].append("strong: %s" % ("close by" if r["level"] == "ALERT" else "a near tower"))
        worst = max(worst, LEVELS.index(r["level"]))
        rows.append(r)
    rows.sort(key=lambda r: (-LEVELS.index(r["level"]), -(_strength(r) or 0)))

    heard = {c["chan"] for c in cells}
    gone = [dict(b, chan=int(k)) for k, b in sorted(base_cells.items(), key=lambda kv: int(kv[0]))
            if int(k) not in heard and family(int(k)) in fams]
    notes = []
    if region == "us" and not cells:
        notes.append("no GSM heard: expected in the US")
    if region == "other" and not has_base:
        notes.append("no baseline here yet: press b to learn this place")
    return LEVELS[worst], rows, gone, notes


# ---------------------------------------------------------------- storage
def data_dir():
    return os.environ.get("CELLWATCH_DIR") or os.path.expanduser("~/.local/share/cellwatch")


def slug(place):
    s = re.sub(r"[^a-z0-9]+", "-", (place or "").strip().lower()).strip("-")
    return s[:32] or "default"


def baseline_entry(c):
    return {"band": c["band"], "freq": c["freq"], "db": c.get("db"), "snr": c.get("snr"),
            "offset_khz": c.get("offset_khz")}


class Store:
    """Small JSON files in data_dir(): baseline-<place>.json, last-<place>.json,
    state.json (current place), timing.json (seconds per band). Fake mode keeps
    everything in memory, seeded with a sample baseline, and writes nothing."""

    def __init__(self, fake=None):
        self.fake = _fake() if fake is None else fake
        self._mem = {}
        if self.fake:
            self._mem["baseline-default.json"] = json.loads(json.dumps(SAMPLE_BASE))

    def _read(self, name):
        if self.fake:
            v = self._mem.get(name)
            return json.loads(json.dumps(v)) if v is not None else None
        try:
            with open(os.path.join(data_dir(), name)) as f:
                d = json.load(f)
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    def _write(self, name, d):
        if self.fake:
            self._mem[name] = json.loads(json.dumps(d))
            return True
        try:
            os.makedirs(data_dir(), exist_ok=True)
            path = os.path.join(data_dir(), name)
            with open(path + ".tmp", "w") as f:
                json.dump(d, f, indent=1, sort_keys=True)
            os.replace(path + ".tmp", path)
            return True
        except OSError:
            return False

    def place(self):
        return (self._read("state.json") or {}).get("place") or \
            setting("CELLWATCH_PLACE", "default")

    def set_place(self, place):
        st = self._read("state.json") or {}
        st["place"] = place
        self._write("state.json", st)

    def places(self):
        if self.fake:
            names = [k for k in self._mem if k.startswith("baseline-")]
        else:
            try:
                names = [n for n in os.listdir(data_dir())
                         if n.startswith("baseline-") and n.endswith(".json")]
            except OSError:
                names = []
        out = []
        for n in sorted(names):
            d = self._read(n) or {}
            out.append(d.get("place") or n[len("baseline-"):-len(".json")])
        return out

    def baseline(self, place):
        return self._read("baseline-%s.json" % slug(place))

    def save_baseline(self, place, cells, region, merge=False, now=None):
        """Write the baseline. Returns the saved dict, or None if the write
        failed (nothing on disk changed; callers must say so)."""
        old = self.baseline(place) if merge else None
        d = old or {"place": place, "cells": {}}
        for c in merge_cells(cells):
            d["cells"][str(c["chan"])] = baseline_entry(c)
        d.update(place=place, region=region, saved=int(now or time.time()))
        if not self._write("baseline-%s.json" % slug(place), d):
            return None
        return d

    def trust(self, place, cell, region, now=None):
        return self.save_baseline(place, [cell], region, merge=True, now=now)

    def last(self, place):
        return self._read("last-%s.json" % slug(place))

    def save_last(self, place, cells, bands, now=None):
        self._write("last-%s.json" % slug(place),
                    {"time": int(now or time.time()), "bands": list(bands),
                     "cells": [baseline_entry(c) | {"chan": c["chan"]} for c in cells]})

    def est(self, band):
        return float((self._read("timing.json") or {}).get(band) or EST_SECS.get(band, 120))

    def save_est(self, band, secs):
        t = self._read("timing.json") or {}
        t[band] = round(secs, 1)
        self._write("timing.json", t)


def age_str(ts, now=None):
    if not ts:
        return "never"
    s = max(0, int((now or time.time()) - ts))
    if s < 90:
        return "%ds" % s
    if s < 5400:
        return "%dm" % (s // 60)
    if s < 2 * 86400:
        return "%dh" % (s // 3600)
    return "%dd" % (s // 86400)


# ---------------------------------------------------------------- sample data
SAMPLE_KAL = {
    "GSM850": """\
Found 1 device(s):
  0:  Generic RTL2832U OEM

Using device 0: Generic RTL2832U OEM
Found Rafael Micro R828D tuner
RTL-SDR Blog V4 Detected
Exact sample rate is: 270833.002142 Hz
kal: Scanning for GSM-850 base stations.
channel detect threshold: 21650.40
GSM-850:
    chan:  128 (869.2MHz + 612Hz)    power:   54436.85
    chan:  131 (869.8MHz + 540Hz)    power:   61234.12
    chan:  189 (881.4MHz + 4.912kHz)    power: 1987422.70
""",
    "EGSM": """\
kal: Scanning for E-GSM-900 base stations.
channel detect threshold: 18122.03
E-GSM-900:
    chan:   62 (947.4MHz + 401Hz)    power:   48311.57
""",
}
SAMPLE_KAL["GSM900"] = SAMPLE_KAL["EGSM"].replace("E-GSM-900", "GSM-900")
SAMPLE_KAL["GSM-R"] = "kal: Scanning for GSM-R-900 base stations.\nGSM-R-900:\n"

# The sample place "default" had channels 128 and 160 when it was baselined.
SAMPLE_BASE = {"place": "default", "region": "us", "saved": int(time.time()) - 2 * 86400,
               "cells": {"128": {"band": "GSM-850", "freq": 869.2, "db": 94.5,
                                 "snr": 8.0, "offset_khz": 0.6},
                         "160": {"band": "GSM-850", "freq": 875.6, "db": 93.1,
                                 "snr": 6.4, "offset_khz": 0.5}}}


# ---------------------------------------------------------------- scanner
class Scan:
    """One scan of the configured bands on a background thread. progress()
    for the GUI; cancel() kills kal. Fake mode sleeps a little per band and
    parses SAMPLE_KAL: no process is ever started."""

    FAKE_SECS = 1.2

    def __init__(self, bands, gain=None, store=None, fake=None):
        self.fake = _fake() if fake is None else fake
        self.bands = list(bands)
        self.gain = gain
        self.store = store
        self.per_band = [{"band": b, "name": BANDS[b][0], "status": "wait", "cells": 0,
                          "secs": 0.0, "est": store.est(b) if store else EST_SECS.get(b, 120),
                          "frac": 0.0} for b in self.bands]
        self.idx = 0
        self.state = "idle"      # running | done | error | cancelled
        self.err = ""
        self.busy = None         # who holds the dongle, when we couldn't get it
        self.warn = ""
        self.cells = []
        self.raw = []
        self.started = 0.0
        self.finished = 0.0
        self._proc = None
        self._cancel = False
        self._lock = threading.Lock()
        self._plock = threading.Lock()

    def start(self):
        self.state, self.started = "running", time.time()
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def run_sync(self):
        self.state, self.started = "running", time.time()
        self._run()
        return self

    def _fail(self, err):
        with self._lock:
            if self.per_band:
                self.per_band[min(self.idx, len(self.per_band) - 1)]["status"] = "error"
            self.err, self.state, self.finished = err, "error", time.time()

    def _run(self):
        if not self.fake and not shutil.which("kal"):
            return self._fail(classify_error("kal not installed", 127))
        err, self.busy = sdr_acquire(self, self.fake)
        if err:
            return self._fail(err)
        try:
            self._scan()
        finally:
            sdr_release(self)

    def _scan(self):
        for i, b in enumerate(self.bands):
            if self._cancel:
                break
            pb = self.per_band[i]
            with self._lock:
                self.idx = i
                pb["status"], pb["t0"] = "run", time.time()
            text, rc = self._fake_band(b, pb) if self.fake else self._kal_band(b, pb)
            secs = time.time() - pb["t0"]
            if self._cancel:
                pb["status"] = "cancelled"
                break
            err = classify_error(text, rc)
            cells, _ = parse_kal(text)
            w = warn_of(text)
            with self._lock:
                pb["secs"], pb["frac"] = secs, 1.0
                if w:
                    self.warn = w
                if err and not cells:
                    pb["status"], self.err = "error", err
                    self.state = "error"
                    self.finished = time.time()
                    return
                pb["status"], pb["cells"] = "ok", len(cells)
                self.cells.extend(cells)
            if not self.fake and self.store:
                self.store.save_est(b, secs)
        with self._lock:
            self.cells = merge_cells(self.cells)
            self.state = "cancelled" if self._cancel else "done"
            self.finished = time.time()

    def _fake_band(self, b, pb):
        t0 = time.time()
        while time.time() - t0 < self.FAKE_SECS and not self._cancel:
            time.sleep(0.05)
            pb["frac"] = min(0.99, (time.time() - t0) / self.FAKE_SECS)
        text = SAMPLE_KAL.get(b, "")
        self._add_raw(text)
        return text, 0

    def _add_raw(self, text):
        with self._lock:
            for ln in re.split(r"[\r\n]+", text):
                if ln.strip() and not ln.lstrip().startswith("..."):
                    self.raw.append(ln.rstrip())
            del self.raw[:-300]

    def _kal_band(self, b, pb):
        """Run kal on a pty (so it prints its '...chan N' progress) and read it."""
        kal = shutil.which("kal")
        if not kal:
            return ("kal not installed: run system/sdr/install-kal.sh on the device", 127)
        cmd = [kal, "-s", b, "-v"]
        if self.gain is not None:
            cmd += ["-g", "%g" % self.gain]
        self._add_raw("$ " + " ".join(["kal"] + cmd[1:]))
        import pty
        master = slave = None
        try:
            master, slave = pty.openpty()
            with self._plock:             # cancel() sees the proc, or we see the cancel
                if self._cancel:
                    raise OSError("cancelled")
                self._proc = _spawn(cmd, stdin=subprocess.DEVNULL, stdout=slave,
                                    stderr=slave, close_fds=True)
        except OSError as e:
            for fd in (master, slave):
                if fd is not None:
                    os.close(fd)
            return ("kal: %s" % e, 126)
        os.close(slave)
        order = BANDS[b][1]
        pos = {ch: k for k, ch in enumerate(order)}
        buf, chunks, t0 = "", [], time.time()
        try:
            while True:
                if self._cancel or time.time() - t0 > BAND_TIMEOUT:
                    break
                r, _, _ = select.select([master], [], [], 0.25)
                if r:
                    try:
                        data = os.read(master, 4096)
                    except OSError:
                        data = b""
                    if not data:
                        break
                    s = data.decode("utf-8", "replace")
                    chunks.append(s)
                    buf += s
                    parts = re.split(r"[\r\n]", buf)
                    buf = parts.pop()
                    for ln in parts:
                        m = re.match(r"\s*\.\.\.chan\s+(\d+)", ln)
                        if m and int(m.group(1)) in pos:
                            pb["frac"] = 0.25 + 0.75 * pos[int(m.group(1))] / len(order)
                        elif _CHAN_RE.search(ln):
                            pb["cells"] += 1
                    if parts:
                        self._add_raw("\n".join(parts))
                elif self._proc.poll() is not None:
                    break
                # phase 1 (power sweep) prints nothing: estimate it from time
                el = time.time() - t0
                if pb["frac"] < 0.25:
                    pb["frac"] = min(0.25, 0.25 * el / max(5.0, 0.2 * pb["est"]))
        finally:
            self._kill()
            try:
                os.close(master)
            except OSError:
                pass
        rc = self._proc.returncode if self._proc else None
        if time.time() - t0 > BAND_TIMEOUT:
            chunks.append("\nkal timed out after %ds" % BAND_TIMEOUT)
            rc = rc if rc else 124
        return "".join(chunks), rc

    def _kill(self):
        _reap(self._proc)

    def cancel(self):
        with self._plock:
            self._cancel = True
        self._kill()
        sdr_release(self)

    def progress(self):
        with self._lock:
            el = time.time() - self.started if self.started else 0.0
            pbs = [dict(p) for p in self.per_band]
            cur = pbs[self.idx] if pbs else None
            if cur and cur["status"] == "run":
                cur["secs"] = time.time() - cur.get("t0", time.time())
            return {"state": self.state, "idx": self.idx, "bands": pbs, "elapsed": el,
                    "err": self.err, "warn": self.warn,
                    "found": len(self.cells) + (cur["cells"] if cur and cur["status"] == "run" else 0)}


def kal_path():
    return None if _fake() else shutil.which("kal")


if __name__ == "__main__":
    s = Scan(["GSM850", "EGSM"], fake=True).run_sync()
    lvl, rows, gone, notes = analyze(s.cells, "us", SAMPLE_BASE, bands=s.bands)
    print(lvl, notes)
    for r in rows:
        print(r["band"], r["chan"], r["freq"], r["db"], r["snr"], r["flags"], r["level"])
