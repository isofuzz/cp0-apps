"""rtlsdr.py -- the one shared front door to the RTL-SDR dongle on the CardputerZero.

The dongle is an RTL-SDR Blog V4L ("V4 Lite", USB 0bda:2838): RECEIVE ONLY,
about 0.5 to 1766 MHz (below 28.8 MHz through its built-in upconverter, which
the rtl-sdr-blog driver switches in), driven through the rtl_* command-line
tools. Nothing here, or in any rtl_* tool, can transmit. Other RTL2832U
dongles work too; tuner() tells them apart and gates the HF bands (a V3 uses
direct sampling, a plain R820T can't hear HF): see "tuner + HF".

Every app that wants the dongle should go through this module so they all agree
on four things that each used to be re-invented per app:

  * is it plugged in, and is somebody else using it?     status() / claim()
  * running the rtl_* tools without leaking them         spawn() / kill() / kill_all()
  * listening to something (FM, AM, airband, ham...)     BANDS / Player
  * how strong is the signal here?                       level()

    import rtlsdr
    st = rtlsdr.status()
    if not st["usable"]:
        show(st["hint"])                  # "no dongle", "busy: sdr is using it", ...
    busy = rtlsdr.claim("myapp")          # None = it is yours; else who has it
    radio = rtlsdr.Player()
    radio.set_freq(89.5); radio.play()    # audio out of the speaker
    ...
    radio.stop(); rtlsdr.release()

Three things learned the hard way (2026-12-19/20), all handled here:

  * ONE CLIENT AT A TIME. Opening the dongle while another process has it does
    not just fail: it once wedged the V4L on USB until it was physically
    replugged. So claim() before you spawn, and treat "busy" as a real state.
  * "PLL not locked" means the WRONG DRIVER is loaded (Debian's librtlsdr does
    not know the V4L and every frequency is noise). probe() reports it; the fix
    is system/sdr/install-driver.sh in the cardputer repo.
  * AUDIO NEEDS A CUSHION. rtl_fm piped straight into pw-cat leaves nothing
    buffered and the sound chops in and out on underruns. Player holds half a
    second ahead of the sink.

Verified on the device 2026-12-20: every band's demodulator runs, the cushioned
audio plays with no underruns, level() reads. The claim() lock is new and has
only been exercised from one app. Imports fine on a computer (FAKE data there).

CLI (on the device):
    python3 -m rtlsdr status            # readiness JSON, does not touch the dongle
    python3 -m rtlsdr probe             # opens the dongle ~2 s: tuner + driver check
    python3 -m rtlsdr tuner             # which dongle, how it reaches HF (no open)
    python3 -m rtlsdr bands
    python3 -m rtlsdr play fm 89.5 20   # band key, MHz, seconds
    python3 -m rtlsdr level 89.5
    python3 -m rtlsdr selftest          # ADS-B position decode, no hardware
"""
import atexit
import fcntl
import glob
import json
import math
import os
import shutil
import struct
import subprocess
import termios
import threading
import time

try:
    import cp0
    _HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001 - importable without the GUI toolkit
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return _HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()

RTL_IDS = {("0bda", "2838"), ("0bda", "2832")}
RTL_TOOLS = ("rtl_test", "rtl_fm", "rtl_power", "rtl_sdr", "rtl_433", "rtl_adsb")
# Programs that hold the dongle open while they run (for "who has it?").
HOLDERS = RTL_TOOLS + ("kal", "dump1090", "rtl_tcp", "rtl_eeprom", "acarsdec", "rtl_ais", "dumpvdl2")
_LOCK_PATH = os.path.expanduser("~/.cache/cp0/rtlsdr.lock")
_lock_fd = None
_claims = 0                     # claim() calls not yet matched by release()


# ================================================================ presence
def present():
    """True if the dongle is on the USB bus. Reads sysfs only, so it never
    touches the device and still answers while another process is using it."""
    if FAKE:
        return True
    for vpath in glob.glob("/sys/bus/usb/devices/*/idVendor"):
        try:
            with open(vpath) as f:
                vid = f.read().strip().lower()
            with open(os.path.join(os.path.dirname(vpath), "idProduct")) as f:
                pid = f.read().strip().lower()
        except OSError:
            continue
        if (vid, pid) in RTL_IDS:
            return True
    return False


def holders():
    """[(pid, name)] of running programs that have the dongle open. Best effort:
    inside an app sandbox other apps' processes may not be visible, which is why
    claim() exists as well."""
    out = []
    for cpath in glob.glob("/proc/[0-9]*/comm"):
        try:
            with open(cpath) as f:
                name = f.read().strip()
            if name in HOLDERS:
                with open(os.path.join(os.path.dirname(cpath), "stat")) as f:
                    if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                        continue                    # a zombie holds nothing
                out.append((int(cpath.split("/")[2]), name))
        except (OSError, ValueError, IndexError):
            continue
    return [h for h in out if not any(h[0] == p.pid for p in _PROCS)]


# ================================================================ ownership
def claim(owner):
    """Take the dongle for `owner` (your app's name). Returns None when it is
    yours, otherwise the name of whoever has it. Held until release() or until
    this process exits, so a crashed app never leaves it locked. Advisory: it
    only protects against other users of this module, so status() also looks
    for stray rtl_* processes.

    Claims nest: each claim() needs its own release(), and the dongle is given
    back on the last one. If the lock file cannot be created the claim
    succeeds (fails open) rather than locking every app out. Gh0st freezes an
    app you switch away from instead of closing it, so a frozen app keeps its
    claim until it is really closed."""
    global _lock_fd, _claims
    if FAKE:
        return None
    if _lock_fd is not None:
        _claims += 1
        return None
    try:
        os.makedirs(os.path.dirname(_LOCK_PATH), exist_ok=True)
        fd = os.open(_LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None                                 # no lock file: don't block the app
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            who = os.read(fd, 64).decode(errors="replace").strip() or "another app"
        finally:
            os.close(fd)
        return who
    name = str(owner).encode()[:64]
    os.pwrite(fd, name, 0)                      # write first, then trim: a reader
    os.ftruncate(fd, len(name))                 # never sees an empty name
    _lock_fd = fd
    _claims = 1
    return None


def release():
    """Undo one claim(); the dongle is given back when the last one is undone.
    Stop your rtl_* processes first (kill_all())."""
    global _lock_fd, _claims
    _claims = max(0, _claims - 1)
    if _lock_fd is not None and _claims == 0:
        try:
            os.ftruncate(_lock_fd, 0)
            os.close(_lock_fd)
        except OSError:
            pass
        _lock_fd = None


def owner():
    """Name of the app holding the claim, or None. Never blocks."""
    if FAKE or _lock_fd is not None:
        return None
    try:
        fd = os.open(_LOCK_PATH, os.O_RDWR)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    except OSError:
        return os.read(fd, 64).decode(errors="replace").strip() or "another app"
    finally:
        os.close(fd)


# ================================================================ readiness
def status(tools=("rtl_fm", "rtl_power", "rtl_sdr")):
    """What an app gates on before it starts. Never opens the dongle.

    {present, busy, busy_by, usable, missing_tools, hint}
    usable = plugged in, nobody else has it, and the tools you named are
    installed. Pass the ones your app runs, e.g. status(tools=["kal"])."""
    if FAKE:
        return {"present": True, "busy": False, "busy_by": None, "usable": True,
                "missing_tools": [], "hint": ""}
    missing = [t for t in tools if not (shutil.which(t) or os.path.exists("/usr/local/bin/" + t))]
    here = present()
    by = owner()
    if by is None:
        h = holders()
        by = h[0][1] if h else None
    hint = ""
    if not here:
        hint = "no RTL-SDR dongle. plug it in."
    elif by:
        hint = "dongle busy: %s is using it. close that first." % by
    elif missing:
        hint = "missing tools: " + ", ".join(missing)
    return {"present": here, "busy": bool(by), "busy_by": by,
            "usable": bool(here and not by and not missing),
            "missing_tools": missing, "hint": hint}


def classify_error(text):
    """Turn an rtl_* tool's stderr into 'busy' | 'absent' | 'permission' |
    'driver' | None, so every app words these failures the same way."""
    t = (text or "").lower()
    if "usb_claim_interface" in t or "resource busy" in t or "device or resource busy" in t:
        return "busy"
    if "no supported devices" in t or "usb_open error -4" in t:     # -4 = no device
        return "absent"
    if "usb_open error" in t or "rtlsdr_open" in t:                 # -3 = access denied
        return "permission"
    if "pll not locked" in t:
        return "driver"
    return None


def probe():
    """(ok, label, hint) from `rtl_test -t`. Opens the dongle for a second or
    two, so only call it when status() says it is free. `-t` exits on its own;
    bare rtl_test runs forever and can hang holding the dongle."""
    if FAKE:
        return (True, "rtl-sdr v4l", "")
    if not shutil.which("rtl_test"):
        return (False, "no tools", "rtl-sdr tools are not installed")
    try:
        r = subprocess.run(["rtl_test", "-t"], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, timeout=4)
        out = r.stdout or ""
    except subprocess.TimeoutExpired as e:
        out = e.output if isinstance(e.output, str) else ""
    except Exception:  # noqa: BLE001
        return (False, "no dongle", "rtl_test could not run")
    kind = classify_error(out)
    if kind == "busy":
        return (False, "busy", "dongle busy: another program has it open")
    if kind == "permission":
        return (False, "locked", "can't open the dongle: udev rule missing "
                                 "(system/sdr/99-zzz-rtlsdr-plugdev.rules)")
    if "Found" not in out or kind == "absent":
        return (False, "no dongle", "no RTL-SDR dongle. plug it in.")
    if kind == "driver":
        return (False, "wrong driver", "wrong librtlsdr loaded (PLL not locked): "
                                       "run system/sdr/install-driver.sh")
    tuner = None
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Found") and s.endswith("tuner"):    # "Found Rafael Micro R820T tuner"
            tuner = s[len("Found"):-len("tuner")].strip()
    label = (tuner or "rtl-sdr").replace("Rafael Micro ", "").lower()
    if "V4 Lite" in out:
        label = "v4l " + label
    _remember_probe(out)
    return (True, label, "")


# ================================================================ tuner + HF
# Which dongle is this, and how (if at all) does it reach HF, below ~24 MHz,
# where AM broadcast, shortwave and the 40m/20m ham bands live?
#
#   RTL-SDR Blog V4 / V4L   R828D + built-in upconverter: tunes HF natively.
#   RTL-SDR Blog V3         R820T2, HF only through direct sampling on the
#                           Q branch (rtl_fm -E direct2, rtl_sdr/rtl_tcp -D 2).
#   anything else           R820T/R820T2/E4000/FC001x with no HF path: the HF
#                           bands are hidden, with a note saying why.
#
# Detection never opens the dongle: the USB manufacturer/product strings in
# sysfs first ("RTLSDRBlog Blog V4"), then what the last probe() saw from
# rtl_test ("Found Rafael Micro R828D tuner", "RTL-SDR Blog V4 Detected").
# The setting RTLSDR_HF=native|direct|direct2|off overrides it all (a modded
# dongle, an upconverter, a V3 whose EEPROM was never programmed).
# V4 and the generic path were verified on the device; V3 direct sampling and
# the hide-HF path are untested on hardware.
HF_EDGE = 24.0                  # MHz: the R820T family's tuner starts about here
TUNERS = {
    "v4":      {"label": "rtl-sdr blog v4", "hf": "native"},
    "v3":      {"label": "rtl-sdr blog v3", "hf": "direct2"},
    "r820t":   {"label": "r820t dongle", "hf": None},
    "e4000":   {"label": "e4000 dongle", "hf": None},
    "fc":      {"label": "fc001x dongle", "hf": None},
    "unknown": {"label": "rtl-sdr", "hf": None},
}
# Lower-case substrings of "manufacturer product" or rtl_test output -> TUNERS
# key. First hit wins, so the specific ones come first.
TUNER_MATCH = [
    ("blog v4", "v4"), ("v4 lite", "v4"),
    ("blog v3", "v3"),
    ("e4000", "e4000"),
    ("fc0012", "fc"), ("fc0013", "fc"), ("fc2580", "fc"),
    ("r828d", "r820t"), ("r820t", "r820t"), ("nesdr", "r820t"), ("rtl2838", "r820t"),
]
HF_MODES = ("native", "direct", "direct2")       # rtl_fm -E direct = I, direct2 = Q branch
_TUNER_CACHE = os.path.expanduser("~/.cache/cp0/rtlsdr-tuner")
_tuner = None


def classify_tuner(text):
    """TUNERS key for a blob of USB strings and/or rtl_test output."""
    t = (text or "").lower()
    for needle, key in TUNER_MATCH:
        if needle in t:
            return key
    return "unknown"


def tuner_profile(key, override=None):
    """{key, label, hf} for a TUNERS key, with an RTLSDR_HF override applied."""
    t = dict(TUNERS.get(key, TUNERS["unknown"]), key=key, forced=False)
    o = (override or "").strip().lower()
    if o in HF_MODES:
        t["hf"], t["forced"] = o, True
    elif o in ("off", "none", "no"):
        t["hf"], t["forced"] = None, True
    return t


def _usb_strings():
    """'manufacturer product' of the first RTL dongle on the bus, from sysfs."""
    for vpath in glob.glob("/sys/bus/usb/devices/*/idVendor"):
        d = os.path.dirname(vpath)
        try:
            with open(vpath) as f:
                vid = f.read().strip().lower()
            with open(os.path.join(d, "idProduct")) as f:
                pid = f.read().strip().lower()
        except OSError:
            continue
        if (vid, pid) not in RTL_IDS:
            continue
        parts = []
        for name in ("manufacturer", "product"):
            try:
                with open(os.path.join(d, name)) as f:
                    parts.append(f.read().strip())
            except OSError:
                pass
        return " ".join(parts)
    return ""


def _remember_probe(out):
    """Keep the lines of rtl_test output that name the dongle, for tuner()."""
    keep = [s.strip() for s in out.splitlines()
            if s.strip().startswith("Found") or "Detected" in s or "SN:" in s]
    try:
        os.makedirs(os.path.dirname(_TUNER_CACHE), exist_ok=True)
        with open(_TUNER_CACHE, "w") as f:
            f.write("\n".join(keep))
    except OSError:
        pass
    global _tuner
    _tuner = None                                    # re-detect with what we just learned


def _hf_override():
    try:
        return cp0.setting("RTLSDR_HF")
    except Exception:  # noqa: BLE001 - no cp0, or an old one
        return os.environ.get("CP0_RTLSDR_HF")


def tuner(refresh=False):
    """{key, label, hf} for the plugged-in dongle; hf is 'native', 'direct',
    'direct2' or None. Never opens the dongle; cached until refresh=True or
    the next probe(). FAKE data is a V4 (the kit's dongle)."""
    global _tuner
    if _tuner is not None and not refresh:
        return _tuner
    if FAKE:
        key = "v4"
    else:
        key = classify_tuner(_usb_strings())
        if key in ("unknown", "r820t"):              # generic strings: ask rtl_test's notes
            try:
                with open(_TUNER_CACHE) as f:
                    seen = classify_tuner(f.read())
                if seen != "unknown":
                    key = seen
            except OSError:
                pass
    _tuner = tuner_profile(key, _hf_override())
    return _tuner


def hf_args(mhz, t=None):
    """Extra rtl_fm arguments to hear `mhz` on this dongle: ['-E', 'direct2']
    for direct sampling below HF_EDGE, else []."""
    t = t or tuner()
    if mhz < HF_EDGE and t["hf"] in ("direct", "direct2"):
        return ["-E", t["hf"]]
    return []


def hf_direct(mhz, t=None):
    """True when `mhz` is reached by direct sampling (rtl_power cannot follow)."""
    return bool(hf_args(mhz, t))


def hf_note(t=None):
    """Why HF bands are hidden on this dongle, or '' when it can hear HF."""
    t = t or tuner()
    if t["hf"]:
        return ""
    hidden = ("am broadcast and the 40m/20m ham bands are hidden, and shortwave "
              "starts at %g MHz." % HF_EDGE)
    if t.get("forced"):
        return "hf is switched off (RTLSDR_HF in ~/.config/cp0/settings), so " + hidden
    return ("this dongle (%s) can't hear below %g MHz, so %s an rtl-sdr blog v4 "
            "hears hf as is, a v3 through direct sampling. a modded dongle or an "
            "upconverter: set RTLSDR_HF=direct2 (or native) in "
            "~/.config/cp0/settings." % (t["label"], HF_EDGE, hidden))


def gate(b, t=None):
    """The band as this dongle can use it: the band itself, a copy with `lo`
    raised to HF_EDGE (it reaches into HF but the dongle can't), or None (it
    is all HF and the dongle can't hear HF)."""
    t = t or tuner()
    if b["lo"] >= HF_EDGE or t["hf"]:
        return b
    if b["hi"] <= HF_EDGE:
        return None
    g = dict(b, lo=HF_EDGE)
    g["start"] = max(HF_EDGE, g["start"])
    return g


def bands_for(t=None):
    """[gated band or None] in BANDS order, so BANDS indices still line up."""
    t = t or tuner()
    return [gate(b, t) for b in BANDS]


def choose_band(app, selected=0, title="listen to"):
    """A band menu that lists only the bands this dongle can play, plus a row
    explaining the hidden ones. Returns a BANDS index, or None on Esc."""
    t = tuner()
    rows = [(i, b["label"]) for i, b in enumerate(BANDS) if gate(b, t) is not None]
    note = hf_note(t) if len(rows) < len(BANDS) else ""
    labels = [lbl for _i, lbl in rows] + (["(hf bands hidden: why)"] if note else [])
    sel = next((n for n, (i, _l) in enumerate(rows) if i == selected), 0)
    while True:
        c = app.menu(labels, title=title, selected=sel)
        if c is None:
            return None
        if c < len(rows):
            return rows[c][0]
        app.message(note, title="hf bands")
        sel = c


# ================================================================ processes
# Every rtl_* child is tracked and killed on exit and on mode change, so an app
# never leaves one behind holding the dongle.
_PROCS = []


# The dongle must be closed cleanly and left alone for a moment before it is
# opened again. Twice on 2026-12-20/21 it stopped answering on USB (kernel:
# "reset high-speed USB device ... device not accepting address", then gone until
# replugged), both times in the middle of quick stop/start cycles: first two
# programs opening it at once, then station-hopping, which restarted rtl_fm on
# every key press with a 0.6 s grace before SIGKILL. A tool killed mid-stream
# leaves the dongle streaming; the next open finds it unresponsive and resets
# it, and that reset is what this USB controller does not survive. So: give
# tools time to exit by themselves, never SIGKILL early, and pause between a
# close and the next open. (Inferred from the two incidents, not proven.)
CLOSE_GRACE = 4.0               # s a tool gets to exit after SIGTERM before SIGKILL
SETTLE = 0.5                    # s between a tool closing the dongle and the next open
_last_close = 0.0
_open_lock = threading.Lock()


def _holds_dongle(args):
    return os.path.basename(str(args[0])) in HOLDERS


def spawn(args, **kw):
    """Popen, tracked so kill_all() stops it. For a tool that opens the dongle
    it first waits out the settle gap after the previous one closed it."""
    with _open_lock:
        if _holds_dongle(args) and not FAKE:
            wait = _last_close + SETTLE - time.time()
            if wait > 0:
                time.sleep(wait)
        p = subprocess.Popen(args, **kw)
        p._holds_dongle = _holds_dongle(args)
        _PROCS.append(p)
        return p


def kill(p):
    """Stop one child and reap it (no zombies). SIGTERM first and a real wait:
    the rtl_* tools catch it and close the dongle properly. SIGKILL only if
    that fails."""
    global _last_close
    try:
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=CLOSE_GRACE)
            except Exception:  # noqa: BLE001
                p.kill()
                p.wait(timeout=2.0)
    except Exception:  # noqa: BLE001
        pass
    if p is not None and getattr(p, "_holds_dongle", False):
        _last_close = time.time()
    if p in _PROCS:
        _PROCS.remove(p)


def kill_all():
    for p in list(_PROCS):
        kill(p)


atexit.register(kill_all)


# ================================================================ bands
# What the dongle can listen to. mode = rtl_fm demodulator; lo/hi/start and the
# two steps are MHz (fine = left/right, coarse = up/down); rate = audio rate and
# channel width in Hz (wbfm is special-cased to 170k -> 32k); span = half-width
# level() looks at. Below 28.8 MHz the V4L's built-in upconverter takes over on
# its own. AM broadcast and the 40m/20m bands want a long wire antenna; the kit
# dipole only hears strong ones. Optional: scan = True marks a channelised
# two-way band the sdr radio can scan-and-stop (sdr/scanner.py), raster = its
# channel grid in MHz (default fine), bw = the scanner's channel filter in Hz.
BANDS = [
    {"key": "fm", "label": "fm broadcast", "mode": "wbfm", "lo": 87.5, "hi": 108.0,
     "start": 100.3, "fine": 0.1, "coarse": 1.0, "rate": 32000, "gain": 30,
     "span": 1e5, "fmt": "%.1f", "unit": "MHz", "scale": 1},
    {"key": "am", "label": "am broadcast", "mode": "am", "lo": 0.53, "hi": 1.71,
     "start": 1.07, "fine": 0.01, "coarse": 0.1, "rate": 12000, "gain": 40,
     "span": 5e3, "fmt": "%.0f", "unit": "kHz", "scale": 1000},
    {"key": "air", "label": "airband (am)", "mode": "am", "lo": 118.0, "hi": 137.0,
     "start": 121.5, "fine": 0.025, "coarse": 1.0, "rate": 12000, "gain": 40,
     "span": 1e4, "fmt": "%.3f", "unit": "MHz", "scale": 1, "scan": True, "raster": 0.0025,
     "bw": 9500},
    {"key": "wx", "label": "noaa weather", "mode": "fm", "lo": 162.4, "hi": 162.55,
     "start": 162.55, "fine": 0.025, "coarse": 0.025, "rate": 16000, "gain": 40,
     "span": 1e4, "fmt": "%.3f", "unit": "MHz", "scale": 1},
    {"key": "2m", "label": "ham 2m (fm)", "mode": "fm", "lo": 144.0, "hi": 148.0,
     "start": 146.52, "fine": 0.005, "coarse": 0.1, "rate": 16000, "gain": 40,
     "span": 1e4, "fmt": "%.3f", "unit": "MHz", "scale": 1, "scan": True},
    {"key": "70cm", "label": "ham 70cm (fm)", "mode": "fm", "lo": 420.0, "hi": 450.0,
     "start": 446.0, "fine": 0.0125, "coarse": 1.0, "rate": 16000, "gain": 40,
     "span": 1e4, "fmt": "%.4f", "unit": "MHz", "scale": 1, "scan": True, "raster": 0.00625},
    {"key": "40m", "label": "ham 40m (lsb)", "mode": "lsb", "lo": 7.0, "hi": 7.3,
     "start": 7.2, "fine": 0.001, "coarse": 0.01, "rate": 12000, "gain": 40,
     "span": 5e3, "fmt": "%.3f", "unit": "MHz", "scale": 1},
    {"key": "20m", "label": "ham 20m (usb)", "mode": "usb", "lo": 14.0, "hi": 14.35,
     "start": 14.2, "fine": 0.001, "coarse": 0.01, "rate": 12000, "gain": 40,
     "span": 5e3, "fmt": "%.3f", "unit": "MHz", "scale": 1},
    {"key": "sw", "label": "shortwave (am)", "mode": "am", "lo": 2.3, "hi": 26.1,
     "start": 9.7, "fine": 0.005, "coarse": 0.1, "rate": 12000, "gain": 40,
     "span": 5e3, "fmt": "%.3f", "unit": "MHz", "scale": 1},
    # Two-way radio for police, fire, EMS, highway patrol, public works. Same
    # narrow fm as the ham bands; the sdr radio's scanner (sdr/scanner.py)
    # finds the busy channels itself, so no frequency list is needed. raster
    # = the channel grid found channels snap to; bw = the scanner's channel
    # filter (Hz, one side). Low band wants a long antenna (~1.7 m per leg).
    {"key": "psvhf", "label": "public safety vhf", "mode": "fm", "lo": 150.8, "hi": 174.0,
     "start": 155.475, "fine": 0.0025, "coarse": 0.1, "rate": 16000, "gain": 40,
     "span": 1e4, "fmt": "%.4f", "unit": "MHz", "scale": 1, "scan": True, "raster": 0.0025},
    {"key": "psuhf", "label": "public safety uhf", "mode": "fm", "lo": 450.0, "hi": 470.0,
     "start": 460.0, "fine": 0.00625, "coarse": 0.1, "rate": 16000, "gain": 40,
     "span": 1e4, "fmt": "%.4f", "unit": "MHz", "scale": 1, "scan": True, "raster": 0.00625},
    {"key": "ps800", "label": "public safety 800", "mode": "fm", "lo": 851.0, "hi": 869.0,
     "start": 851.0125, "fine": 0.00625, "coarse": 0.1, "rate": 16000, "gain": 40,
     "span": 1e4, "fmt": "%.4f", "unit": "MHz", "scale": 1, "scan": True, "raster": 0.00625},
    {"key": "pslow", "label": "public safety low", "mode": "fm", "lo": 37.0, "hi": 46.0,
     "start": 42.56, "fine": 0.02, "coarse": 0.1, "rate": 16000, "gain": 40,
     "span": 1e4, "fmt": "%.3f", "unit": "MHz", "scale": 1, "scan": True, "raster": 0.01,
     "bw": 9500},
    # Anything the dongle can reach. Mode and step are the listener's choice
    # (Player.cycle_mode / cycle_step); every Player gets its own copy of this.
    {"key": "free", "label": "free tune", "mode": "fm", "lo": 0.5, "hi": 1766.0,
     "start": 162.55, "fine": 0.025, "coarse": 1.0, "rate": 16000, "gain": 40,
     "span": 1e4, "fmt": "%.4f", "unit": "MHz", "scale": 1},
]
# Broadcast FM in the Americas sits only on odd tenths (88.1, 88.3 ...); most of
# the rest of the world uses even tenths as well. A real sweep on the device
# found 27 "stations", 9 of them on even tenths: splatter beside strong
# neighbours, not stations. So a scan can keep odd tenths only. The default
# follows the device's timezone (America/* = odd only); Player.fm_odd overrides.
def fm_odd_default():
    try:
        return "/America/" in os.path.realpath("/etc/localtime")
    except OSError:
        return True


FREE_MODES = ("fm", "wbfm", "am", "usb", "lsb")        # fm = narrow (two-way radio)
FREE_STEPS = (0.001, 0.005, 0.0125, 0.025, 0.1, 1.0)   # MHz; up/down moves 10x this

# dB windows level() readings map onto 0..1, calibrated on the device 2026-12-20.
# FM at gain 30: local stations read -5..+2 dB, empty channels -15..-27. The
# narrow bands at gain 40 idle around -13..-20; no strong signal was on air to
# set their top end, so that end is a guess.
SIG_WBFM = (-25.0, 0.0)
SIG_NARROW = (-20.0, 5.0)


def band(key):
    """The band dict for a key ('fm', 'am', 'air', 'wx', '2m', ...)."""
    for b in BANDS:
        if b["key"] == key:
            return b
    raise KeyError(key)


def fm_cmd(b, mhz, mpx=False):
    """(rtl_fm command line, sample rate of its output) for one band dict +
    frequency. mpx=True (broadcast FM only) gives the raw FM multiplex at
    MPX_RATE instead of finished audio: see the RDS section."""
    cmd = ["rtl_fm", "-M", b["mode"], "-f", str(int(round(mhz * 1e6))), "-g", str(b["gain"])]
    cmd += hf_args(mhz)                           # V3: direct sampling below HF_EDGE
    if b["mode"] == "wbfm" and mpx:
        # redsea's documented rtl_fm line: plain fm demod, no squelch, no
        # resampling, so the 57 kHz RDS subcarrier survives. Same fixed gain.
        return (["rtl_fm", "-M", "fm", "-l", "0", "-A", "std", "-s", str(MPX_RATE),
                 "-g", str(b["gain"]), "-F", "9", "-f", str(int(round(mhz * 1e6))), "-"], MPX_RATE)
    if b["mode"] == "wbfm":
        # Fixed gain, NOT auto: auto gain clips 12-52% of ADC samples on local
        # stations; -g 30 clips 0%. -E deemp gives correct FM audio tone.
        return cmd + ["-s", "170000", "-r", "32000", "-E", "deemp", "-"], 32000
    if b["mode"] == "am":
        cmd += ["-E", "dc"]                       # strip the carrier's DC offset
    return cmd + ["-s", str(b["rate"]), "-"], b["rate"]


# ---------------------------------------------------------------- RDS
# Station name (PS) and radio text (RT) of a broadcast FM station ride on a
# 57 kHz subcarrier of the demodulated signal (the "multiplex"). The normal
# wbfm line above resamples to 32 kHz audio and so throws it away, and the
# dongle serves one process, so a second receiver cannot fetch it. Instead one
# rtl_fm produces the multiplex at 171 kHz and it is split two ways:
#
#   rtl_fm (171 kHz multiplex) -+-> redsea -u      one JSON object per RDS group
#                               +-> ffmpeg         de-emphasis + 32 kHz audio
#                                     -> relay (cushion) -> sink, as before
#
# Used only for broadcast FM and only when redsea and ffmpeg are installed
# (redsea: system/sdr/install-redsea.sh in the cardputer repo); anything else
# plays exactly as before. RDS = False switches it off in one line.
RDS = True
MPX_RATE = 171000               # Hz; redsea's recommended rate (3 x 57 kHz)
RDS_AUDIO_RATE = 32000          # Hz out of ffmpeg: same as the plain wbfm path
# Bytes relay() holds ahead of the sink on this path: 0.75 s, not the usual
# 0.5 s. ffmpeg hands audio over in ~95 ms lumps where rtl_fm alone gives finer
# ones, and with 0.5 s the sink's queue once dipped to 0.16 s (never empty, but
# the plain path's low was 0.33 s, measured the same way on the same station).
RDS_CUSHION = RDS_AUDIO_RATE * 2 * 3 // 4


def _tool(name):
    """Full path of a program, or None. App sandboxes may leave /usr/local/bin
    off PATH."""
    return shutil.which(name) or next(
        (p for p in ("/usr/local/bin/" + name, "/usr/bin/" + name) if os.path.exists(p)), None)


def rds_why(b):
    """'' if RDS can be decoded on band dict `b`, else a short reason ("no
    redsea"). A reason is only given where the listener would expect station
    names (broadcast FM with RDS switched on)."""
    if not RDS or b["mode"] != "wbfm" or b["key"] != "fm":
        return ""
    if FAKE:
        return ""
    if not _tool("redsea"):
        return "no redsea"
    if not _tool("ffmpeg"):
        return "no ffmpeg"
    return ""


def rds_ready(b):
    """True if play() on band dict `b` will take the RDS path."""
    return bool(RDS and b["mode"] == "wbfm" and b["key"] == "fm" and not rds_why(b))


def redsea_cmd(rbds=None):
    """redsea reading the multiplex (s16 mono at MPX_RATE) on stdin. -u = the
    North American flavour (RBDS: their programme type names);
    chosen like the FM channel raster, by the device's timezone.

    --no-fec: blocks that fail their checksum are thrown away instead of
    "corrected". On a recording of 102.3 MHz made here, correction turned the
    name "Y102" into "Z 02" twice and cut the radio text to "HIT"; without it
    there were fewer groups (336 against 397 in 39 s) and no wrong ones."""
    if rbds is None:
        rbds = fm_odd_default()
    return [_tool("redsea") or "redsea", "-r", str(MPX_RATE), "--no-fec"] + (["-u"] if rbds else [])


def mpx_audio_cmd():
    """ffmpeg turning the multiplex into what `rtl_fm -M wbfm -E deemp -r 32000`
    gave: mono s16 at RDS_AUDIO_RATE. The one-pole low-pass at 2122 Hz IS 75 us
    de-emphasis (1 / (2 pi 75e-6)); the resampler's own filter removes
    everything above 16 kHz (19 kHz pilot, stereo and RDS subcarriers). The
    flags keep ffmpeg from buffering: without them it probes seconds of input
    before the first sample comes out."""
    return [_tool("ffmpeg") or "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-fflags", "nobuffer", "-probesize", "32", "-analyzeduration", "0",
            "-f", "s16le", "-ar", str(MPX_RATE), "-ac", "1", "-i", "pipe:0",
            "-af", "lowpass=f=2122:poles=1,aresample=%d" % RDS_AUDIO_RATE,
            "-f", "s16le", "-ac", "1", "-flush_packets", "1", "pipe:1"]


def _big_pipe(f):
    """Give a pipe ~3 s of room (default is 64 kB = 0.19 s of multiplex), so a
    busy moment in this process never makes rtl_fm drop samples."""
    try:
        fcntl.fcntl(f.fileno(), 1031, 1 << 20)       # F_SETPIPE_SZ
    except (OSError, ValueError, AttributeError):
        pass


def split_mpx(src, audio, side):
    """Copy the multiplex from rtl_fm to ffmpeg (`audio`: every byte, waits if
    it must) and to redsea (`side`: never waits). The audio must not depend on
    the decoder, so if redsea falls behind or dies its copy is dropped (whole
    samples) and the sound carries on."""
    fin, fa = src.fileno(), audio.fileno()
    fs = side.fileno() if side is not None else None
    if fs is not None:
        os.set_blocking(fs, False)
    odd = False                                      # redsea is owed half a sample
    try:
        while True:
            b = os.read(fin, 16384)
            if not b:
                break
            if fs is not None:
                try:
                    part = b[1:] if odd else b
                    n = os.write(fs, part)
                    odd = (len(part) - n) % 2 == 1 if n < len(part) else False
                except BlockingIOError:
                    odd = (len(b) - (1 if odd else 0)) % 2 == 1
                except OSError:
                    fs = None                        # redsea went away
            mv = memoryview(b)
            while mv:
                mv = mv[os.write(fa, mv):]
    except (OSError, ValueError):
        pass
    finally:
        for f in (src, audio, side):
            try:
                if f is not None:
                    f.close()
            except Exception:  # noqa: BLE001
                pass


def rds_update(state, o):
    """Fold one redsea JSON object into `state`: {"ps": station name, "rt":
    radio text, "pi", "pty"}; a key is absent until decoded. redsea
    prints "ps" / "radiotext" only once the whole string has arrived, and a
    name is taken only when two groups in a row agree on it, so nothing
    half-received is shown.

    Field names are from redsea 1.3.1 on the device (102.3 MHz, 2026-12-21):
      {"pi":"0x4F5E","callsign":"KXZY","group":"0A","tp":false,
       "prog_type":"Top 40","di":{"stereo":true},"ta":false,"is_music":true,
       "ps":"  Y102  "}
      {"pi":"0x4F5E","callsign":"KXZY","group":"2A","tp":false,
       "prog_type":"Top 40","radiotext":"99.1 KGGI - Ciara / Missy Elliot - 1, 2 Step"}
    "callsign" is left out on purpose: redsea works it out from the PI code
    and that is wrong for some stations (it called KGGI 99.1 "WIAQ"). Many US
    stations scroll a song title through the 8-character name; that is shown
    as sent, like a car radio does."""
    if not isinstance(o, dict):
        return
    for src, dst in (("ps", "ps"), ("radiotext", "rt"), ("pi", "pi"), ("prog_type", "pty")):
        v = o.get(src)
        if not isinstance(v, str):
            continue
        v = " ".join(v.split())                      # padded with spaces on air
        if dst == "ps":
            seen, state["_ps"] = state.get("_ps"), v
            if v != seen:
                continue
        state[dst] = v


def read_rds(src, state):
    """Reader thread: redsea's stdout (one JSON object per line) -> state."""
    try:
        for line in src:
            try:
                rds_update(state, json.loads(line))
            except ValueError:
                continue
    except (OSError, ValueError):
        pass
    finally:
        try:
            src.close()
        except Exception:  # noqa: BLE001
            pass


FAKE_RDS = {"ps": "KFAK-FM", "rt": "Sample Artist - A Sample Song Title On The Radio",
            "pi": "0x1234", "pty": "Rock"}


# ALSA cards the aplay fallback prefers, by the id/name in /proc/asound/cards
# (lower-case substrings, first hit wins): the Zero's onboard codec first. Card
# NUMBERS move when a USB audio interface enumerates first, so never use them.
ALSA_OUT_PREFER = ("es8389", "es83")
ALSA_OUT_SKIP = ("hdmi",)       # never pick an HDMI output nobody is listening to


def pick_alsa_card(cards_text, prefer=ALSA_OUT_PREFER, skip=ALSA_OUT_SKIP):
    """ALSA device string for a /proc/asound/cards listing: 'plughw:CARD=<id>'
    for the preferred card, else the first non-HDMI one, else 'default'."""
    cards = []                                      # [(id, whole line lower-case)]
    for line in (cards_text or "").splitlines():
        s = line.strip()
        if "[" in s and "]" in s and s.split("[", 1)[0].strip().isdigit():
            cid = s.split("[", 1)[1].split("]", 1)[0].strip()
            cards.append((cid, s.lower()))
    for want in prefer:
        for cid, low in cards:
            if want in low:
                return "plughw:CARD=%s" % cid
    for cid, low in cards:
        if not any(x in low for x in skip):
            return "plughw:CARD=%s" % cid
    return "default"


def alsa_out():
    """The ALSA playback device for aplay: PipeWire/Pulse's 'default' when its
    ALSA plugin is installed (it follows the chosen output), else a card by
    name from /proc/asound/cards."""
    if glob.glob("/usr/share/alsa/alsa.conf.d/*pipewire*") or \
            glob.glob("/usr/share/alsa/alsa.conf.d/*pulse*") or \
            glob.glob("/etc/alsa/conf.d/*pipewire*"):
        return "default"
    try:
        with open("/proc/asound/cards") as f:
            return pick_alsa_card(f.read())
    except OSError:
        return "default"


def sink_cmd(rate):
    """Command that plays raw s16 mono at `rate` from stdin on the speaker.
    pw-cat needs --raw or it hands stdin to libsndfile and exits. The aplay
    fallback finds its card by name (alsa_out()), not by number."""
    if shutil.which("pw-cat"):
        return ["pw-cat", "--playback", "--raw", "--format", "s16",
                "--rate", str(rate), "--channels", "1", "-"]
    return ["aplay", "-q", "-r", str(rate), "-f", "S16_LE", "-c", "1", "-D", alsa_out(), "-"]


def relay(src, dst, cushion, tap=None):
    """Copy demodulated audio to the sink with `cushion` bytes (0.5 s) waiting
    in the pipe.

    Piped straight through, the sink kept finding the pipe empty and padding
    with silence (measured: empty on 233 of 400 checks, 142 underruns), which
    is audio that chops in and out. Here the first half second is held back
    and written in one go, so the sink always has data waiting (measured after:
    never empty, no new underruns). If the two clocks drift until the pipe runs
    dry we re-cushion: one clean pause instead of endless chopping.

    tap(bytes), if given, is called with every chunk as it arrives (recording,
    decoding). It runs on this thread: keep it quick, and it must not raise."""
    fin, fout = src.fileno(), dst.fileno()
    held, filling = bytearray(), True
    try:
        while True:
            b = os.read(fin, 8192)
            if not b:
                break
            if tap is not None:
                try:
                    tap(b)
                except Exception:  # noqa: BLE001 - a bad tap must not stop the radio
                    tap = None
            if not filling:
                queued = struct.unpack("i", fcntl.ioctl(fout, termios.FIONREAD, b"\0" * 4))[0]
                filling = queued == 0
            if filling:
                held += b
                if len(held) < cushion:
                    continue
                b, held, filling = bytes(held), bytearray(), False
            dst.write(b)
            dst.flush()
    except (OSError, ValueError):
        pass
    finally:
        for f in (src, dst):
            try:
                f.close()
            except Exception:  # noqa: BLE001
                pass


def level(mhz, span=1e5, gain=30, timeout=6):
    """Average power in dB within +-span Hz of a frequency, or None. Takes ~2 s
    and needs the dongle to itself. Returns the Popen through `level.proc` while
    it runs so a caller can kill it to free the dongle."""
    if FAKE:
        return -25.0 + 25.0 * (0.5 + 0.5 * math.sin(mhz * 3.1))
    if hf_direct(mhz):              # rtl_power's -D is I-branch only: no honest reading
        return None
    hz = mhz * 1e6
    # -i 1: rtl_power's default integration is 10 s, longer than the timeout.
    cmd = ["rtl_power", "-f", "%d:%d:%d" % (int(max(1e5, hz - span)), int(hz + span), int(span / 5)),
           "-g", str(gain), "-i", "1", "-1", "-"]
    p = None
    try:
        p = spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        level.proc = p                              # tracked: kill_all() covers it too
        out, _ = p.communicate(timeout=timeout)
    except Exception:  # noqa: BLE001
        return None
    finally:
        level.proc = None
        kill(p)                                     # never leave it holding the dongle
    vals = []
    for line in out.splitlines():
        cols = line.split(",")
        if len(cols) > 6:
            vals += [float(x) for x in cols[6:] if x.strip()]
    return sum(vals) / len(vals) if vals else None


level.proc = None


def find_peaks(lo_mhz, step_mhz, dbs, grid=None, min_above=8.0, min_sep=None, width=None):
    """Stations in one sweep: [(mhz, db_above_floor)], strongest first.

    A station is a local maximum at least `min_above` dB over the sweep's
    median (the noise floor), and at least `min_sep` MHz from a stronger one.
    `grid` (MHz) snaps each to the band's channel raster. `width` (MHz) is how
    wide a station is: its frequency is then the power-weighted centre of the
    bins across that width instead of the single strongest bin, which is what
    puts a 200 kHz FM station on the right tenth (bin `i` is centred on
    lo + i*step; both checked against known stations on the device)."""
    if not dbs:
        return []
    floor = sorted(dbs)[len(dbs) // 2]
    sep = min_sep if min_sep is not None else (grid or step_mhz) * 1.5
    cand = []
    for i, v in enumerate(dbs):
        if v - floor < min_above:
            continue
        if (i > 0 and dbs[i - 1] > v) or (i + 1 < len(dbs) and dbs[i + 1] >= v):
            continue                                 # not the top of its hump
        f = lo_mhz + i * step_mhz
        if width:
            r = max(1, int(round(width / 2 / step_mhz)))
            a, z = max(0, i - r), min(len(dbs), i + r + 1)
            pw = [10 ** ((dbs[j] - floor) / 10.0) for j in range(a, z)]
            f = lo_mhz + sum((a + n) * q for n, q in enumerate(pw)) / sum(pw) * step_mhz
        if grid:
            f = round(f / grid) * grid
        cand.append((v - floor, round(f, 4)))
    cand.sort(reverse=True)
    out = []
    for above, f in cand:
        if all(abs(f - g) >= sep for g, _ in out):
            out.append((f, round(above, 1)))
    return out


# The Zero radiates a comb of steady carriers: whole multiples of about
# 882.4 kHz (source unknown, probably a switching regulator), one every 0.88 MHz
# right across VHF. In a sweep they look exactly like stations: on 2026-12-21
# 16 of the 17 repeatable airband peaks and both 2m peaks sat on it (harmonics
# 135..167), and tuned in they are a bare carrier with a drifting tone. They
# stay put when the tuner is shifted, so they are not receiver images; what
# gives them away is that each one is an exact multiple of the same number.
# That number is re-measured from every scan that shows enough teeth, and
# remembered, because one tooth in a narrow band cannot be told apart otherwise.
COMB_MHZ = 0.88240
COMB_FILE = os.path.expanduser("~/.cache/cp0/rtlsdr-comb")
_comb = {}


def comb_mhz():
    if "mhz" not in _comb:
        _comb["mhz"] = COMB_MHZ
        try:
            with open(COMB_FILE) as f:
                v = float(f.read().split()[0])
            if abs(v - COMB_MHZ) <= 0.01 * COMB_MHZ:
                _comb["mhz"] = v
        except (OSError, ValueError, IndexError):
            pass
    return _comb["mhz"]


def _on_comb(f, f0, tol):
    return abs(f - round(f / f0) * f0) <= tol


def split_comb(found, tol_mhz):
    """Split find_peaks() output into (signals, interference): a peak sitting
    on a multiple of the device's interference frequency is interference.
    `tol_mhz` is how far a peak may be from its tooth (about a bin and a half).
    With 5 or more teeth in view the frequency is fitted afresh (within 1 %)
    and saved; otherwise the last fit is used."""
    fs = [f for f, _ in found]
    f0 = comb_mhz()
    if len(fs) >= 5 and not FAKE:
        best, best_n = f0, sum(_on_comb(f, f0, tol_mhz) for f in fs)
        for k in range(-880, 881):                    # +-1 % in 10 Hz steps
            c = COMB_MHZ + k * 1e-5
            n = sum(_on_comb(f, c, tol_mhz) for f in fs)
            if n > best_n:
                best, best_n = c, n
        if best != f0 and best_n >= 5 and best_n >= 0.4 * len(fs):
            hits = [f for f in fs if _on_comb(f, best, tol_mhz)]
            f0 = sum(hits) / sum(round(f / best) for f in hits)   # least-squares-ish refit
            _comb["mhz"] = f0
            try:
                os.makedirs(os.path.dirname(COMB_FILE), exist_ok=True)
                with open(COMB_FILE, "w") as fh:
                    fh.write("%.6f\n" % f0)
            except OSError:
                pass
    bad = {f for f in fs if _on_comb(f, f0, tol_mhz)}
    return [x for x in found if x[0] not in bad], [x for x in found if x[0] in bad]


def sweep(lo_mhz, hi_mhz, bin_hz, gain=30, timeout=25):
    """One pass over lo..hi with rtl_power: (lo_mhz, step_mhz, [dB per bin]) or
    None. Needs the dongle to itself; a 20 MHz FM-band sweep takes a few
    seconds. Killable through `sweep.proc`, like level()."""
    if FAKE:
        n = max(8, int((hi_mhz - lo_mhz) * 1e6 / bin_hz))
        dbs = [-28.0 + 2.0 * math.sin(i * 1.7) for i in range(n)]
        for k, frac in enumerate((0.09, 0.31, 0.44, 0.62, 0.8, 0.93)):
            c = int(frac * n)
            for d in (-1, 0, 1):
                if 0 <= c + d < n:
                    dbs[c + d] = -4.0 - 3.0 * k - 5.0 * abs(d)
        return (lo_mhz, (hi_mhz - lo_mhz) / n, dbs)
    if hf_direct(lo_mhz):           # see level(): no direct-sampling sweep
        return None
    cmd = ["rtl_power", "-f", "%d:%d:%d" % (int(max(1e5, lo_mhz * 1e6)), int(hi_mhz * 1e6), int(bin_hz)),
           "-g", str(gain), "-i", "1", "-1", "-"]
    p = None
    try:
        p = spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        sweep.proc = p
        out, _ = p.communicate(timeout=timeout)
    except Exception:  # noqa: BLE001
        return None
    finally:
        sweep.proc = None
        kill(p)
    rows = []                                        # one CSV row per tuner hop
    for line in out.splitlines():
        c = line.split(",")
        try:
            low, step = float(c[2]), float(c[4])
            vals = [float(x) for x in c[6:] if x.strip()]
        except (IndexError, ValueError):
            continue
        if vals and step > 0:
            rows.append((low, step, vals))
    if not rows:
        return None
    rows.sort()
    lo, step = rows[0][0], rows[0][1]
    dbs = []
    for low, _st, vals in rows:
        want = int(round((low - lo) / step))         # hops can overlap by a bin
        dbs = dbs[:want] + [dbs[-1] if dbs else vals[0]] * max(0, want - len(dbs)) + vals
    dbs = [v if v == v and abs(v) != float("inf") else -100.0 for v in dbs]   # nan/inf bins
    return (lo / 1e6, step / 1e6, dbs)


sweep.proc = None


# ================================================================ player
class Player:
    """A tuner you can listen to: pick a band, tune, play() to the speaker.

    play() runs rtl_fm through the cushioned relay into the sink; stop() kills
    both. measure() takes a ~2 s level snapshot for a signal meter and only
    works while not playing, because the dongle serves one client at a time.
    rtl_fm cannot retune while running, so retune() restarts it."""

    def __init__(self):
        self.band_i = 0
        self._last = {}                # band key -> last frequency tuned there
        self._free = dict(gate(band("free")))   # own free-tune settings, lo kept above HF if need be
        self.note = ""                 # why the last play() did not start ('' = it did)
        self.tap = None                # callable(bytes): gets the audio as it plays
        self.band_map = None           # (lo_mhz, step_mhz, [dB]) from the last scan()
        self.found = []                # [(mhz, dB above floor)] strongest first
        self.spurs = []                # peaks left out of found: the device's own interference
        self.scanning = False
        self.fm_odd = fm_odd_default()   # FM scan keeps odd tenths only (Americas)
        self.freq = self.band["start"]  # MHz
        self.playing = False
        self.signal = None             # 0..1, or None = not measured
        self._fm = None
        self._play = None
        self._aux = []                 # redsea + ffmpeg while the RDS path plays
        self._rds = {}                 # what the station on air has sent so far
        self._rds_for = None           # (band key, MHz) self._rds belongs to

    @property
    def rds(self):
        """RDS of the station on air: {} or some of {"ps": station name (8
        chars), "rt": radio text, "pi", "pty"}. Only ever what was
        decoded; empty the moment the dial moves, and when not playing."""
        if self.playing and self._rds_for == (self.band["key"], self.freq):
            return self._rds
        return {}

    def rds_note(self):
        """A few quiet words for the screen when station names cannot be had
        on this band because a decoder is not installed ("no redsea"), else ''."""
        return rds_why(self.band)

    @property
    def band(self):
        b = BANDS[self.band_i]
        if b["key"] == "free":
            return self._free
        return gate(b) or b             # a hidden HF band: play() refuses it, with a note

    def can_play(self):
        """'' if this dongle can play the current band, else why not."""
        return "" if gate(BANDS[self.band_i]) is not None else hf_note()

    def cycle_mode(self):
        """Free tune only: next demodulator. Returns the new mode."""
        f = self._free
        f["mode"] = FREE_MODES[(FREE_MODES.index(f["mode"]) + 1) % len(FREE_MODES)]
        wide = f["mode"] == "wbfm"
        f["rate"] = 32000 if wide else 16000 if f["mode"] == "fm" else 12000
        f["gain"], f["span"] = (30, 1e5) if wide else (40, 1e4)
        self.signal = None
        return f["mode"]

    def cycle_step(self):
        """Free tune only: next tuning step (left/right = step, up/down = 10x)."""
        f = self._free
        f["fine"] = FREE_STEPS[(FREE_STEPS.index(f["fine"]) + 1) % len(FREE_STEPS)]
        f["coarse"] = f["fine"] * 10
        return f["fine"]

    def set_band(self, i):
        self._last[self.band["key"]] = self.freq
        self.band_i = i
        self.band_map, self.found = None, []
        self.freq = self._last.get(self.band["key"], self.band["start"])
        self.signal = None

    def set_freq(self, mhz):
        """Jump to a frequency. Stays in the current band if it fits, else
        switches to the first band that contains it (free tune takes anything
        the dongle can reach). False if nothing does."""
        order = [self.band_i] + [i for i in range(len(BANDS)) if i != self.band_i]
        for i in order:
            b = self._free if BANDS[i]["key"] == "free" else gate(BANDS[i])
            if b is not None and b["lo"] <= mhz <= b["hi"]:
                if i != self.band_i:
                    self.set_band(i)
                self.freq = round(mhz, 4)
                self.signal = None
                return True
        return False

    def label(self):
        b = self.band
        return b["fmt"] % (self.freq * b["scale"])

    @property
    def rate(self):
        """Sample rate (Hz) of the audio tap() receives for the current band:
        s16 little-endian mono. Valid before play() and on FAKE data too."""
        return fm_cmd(self.band, self.freq)[1]

    def alive(self):
        """True while audio is actually being produced: playing and rtl_fm has
        not died (unplugged, busy...). Always True when playing on FAKE data."""
        if not self.playing:
            return False
        return FAKE or (self._fm is not None and self._fm.poll() is None)

    def tune(self, which, sign):
        """Step by the band's 'fine' or 'coarse' step, snapped to the fine grid
        and kept inside the band. Call retune() afterwards if on air."""
        b = self.band
        f = round((self.freq + sign * b[which]) / b["fine"]) * b["fine"]
        self.freq = round(max(b["lo"], min(b["hi"], f)), 4)
        self.signal = None

    def scan_range(self):
        """(lo, hi, bin_hz) scan() covers. Bins are the band's channel step so a
        found station lands on a real channel; a sweep is capped at 600 bins, so
        a band wider than that (and free tune) is scanned as a window around
        the dial instead of all at once."""
        b = self.band
        bin_mhz = 0.025 if b["mode"] == "wbfm" else b["fine"]
        cap = 900 if b["mode"] == "wbfm" else 600
        lo, hi = b["lo"], b["hi"]
        if (hi - lo) / bin_mhz > cap:
            half = cap * bin_mhz / 2
            c = max(lo + half, min(hi - half, self.freq))
            lo, hi = max(b["lo"], c - half), min(b["hi"], c + half)
        if b["mode"] == "fm":
            bin_mhz = min(bin_mhz, 0.005)     # a narrow-FM signal is lost in a wider bin
        if hi - lo < 0.4:                     # a handful of bins has no noise floor to
            pad = (0.4 - (hi - lo)) / 2       # stand out from: sweep some empty band too
            lo, hi = lo - pad, hi + pad
        return lo, hi, bin_mhz * 1e6

    def scan(self):
        """Sweep the band and fill band_map + found (stations, strongest
        first). Stops the audio while it runs (one client at a time) and
        resumes it. Blocks for a few seconds: run it on a worker thread."""
        if self.scanning:
            return
        self.scanning = True
        was = self.playing
        try:
            self.stop()
            lo, hi, bin_hz = self.scan_range()
            key = self.band["key"]
            res = sweep(lo, hi, bin_hz, self.band["gain"])
            if res is not None and self.band["key"] == key:
                b = self.band
                wide = b["mode"] == "wbfm"
                self.band_map = res
                self.found = find_peaks(res[0], res[1], res[2], grid=b["fine"],
                                        min_above=12.0,
                                        min_sep=0.2 if wide else None,
                                        width=0.2 if wide else None)
                self.found = [x for x in self.found       # the sweep may be padded
                              if b["lo"] - 1e-6 <= x[0] <= b["hi"] + 1e-6]
                self.spurs = []
                if b["key"] == "fm" and self.fm_odd:
                    self.found = [(f, d) for f, d in self.found
                                  if int(round(f * 10)) % 2 == 1]
                if not wide:                # the device's own carriers are not stations
                    self.found, self.spurs = split_comb(self.found, 1.5 * max(res[1], b["fine"]))
        finally:
            self.scanning = False
            if was:
                self.play()

    def jump(self, sign):
        """Tune to the next found station above (+1) or below (-1) the dial,
        wrapping round. False if the last scan found none."""
        fs = sorted(f for f, _ in self.found)
        if not fs:
            return False
        if sign > 0:
            nxt = [f for f in fs if f > self.freq + 1e-6]
            self.freq = nxt[0] if nxt else fs[0]
        else:
            prv = [f for f in fs if f < self.freq - 1e-6]
            self.freq = prv[-1] if prv else fs[-1]
        self.signal = None
        return True

    def _stop_measure(self):
        for fn in (level, sweep):
            q = fn.proc
            if q is not None:
                try:
                    q.kill()
                except Exception:  # noqa: BLE001
                    pass

    def play(self):
        if self.playing:
            return
        self.note = self.can_play()
        if self.note:                  # an HF band on a dongle that can't hear HF
            return
        self.playing = True
        self._stop_measure()           # free the dongle from any measure first
        rds = rds_ready(self.band)
        # A fresh dict per station: a reader thread left over from the last one
        # keeps writing into its own, never into this.
        self._rds, self._rds_for = {}, (self.band["key"], self.freq)
        if FAKE:
            if rds:
                self._rds = dict(FAKE_RDS)
            return
        try:
            if rds:
                self._play_mpx()
                return
            cmd, rate = fm_cmd(self.band, self.freq)
            self._fm = spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self._play = spawn(sink_cmd(rate), stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            threading.Thread(target=relay, args=(self._fm.stdout, self._play.stdin, rate),
                             kwargs={"tap": self.tap}, daemon=True).start()
        except Exception:  # noqa: BLE001
            self.stop()

    def _play_mpx(self):
        """Broadcast FM with RDS: see the RDS section above. Still exactly one
        rtl_fm (one dongle open) per station."""
        rate = RDS_AUDIO_RATE
        cmd, _mpx = fm_cmd(self.band, self.freq, mpx=True)
        quiet = subprocess.DEVNULL
        # The helpers first, the dongle last: rtl_fm's output has somewhere to go.
        redsea = spawn(redsea_cmd(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                       stderr=quiet, text=False)
        ffmpeg = spawn(mpx_audio_cmd(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=quiet)
        self._aux = [redsea, ffmpeg]
        self._play = spawn(sink_cmd(rate), stdin=subprocess.PIPE,
                           stdout=quiet, stderr=quiet)
        self._fm = spawn(cmd, stdout=subprocess.PIPE, stderr=quiet)
        for f in (self._fm.stdout, redsea.stdin, ffmpeg.stdin):
            _big_pipe(f)
        threading.Thread(target=read_rds, args=(redsea.stdout, self._rds), daemon=True).start()
        threading.Thread(target=split_mpx, args=(self._fm.stdout, ffmpeg.stdin, redsea.stdin),
                         daemon=True).start()
        threading.Thread(target=relay, args=(ffmpeg.stdout, self._play.stdin, RDS_CUSHION),
                         kwargs={"tap": self.tap}, daemon=True).start()

    def stop(self):
        self.playing = False
        self._stop_measure()
        kill(self._fm)                 # the dongle first, and cleanly; then the rest
        for p in self._aux:
            kill(p)
        kill(self._play)
        self._play = self._fm = None
        self._aux = []
        self._rds, self._rds_for = {}, None

    def retune(self):
        if self.playing:
            self.stop()
            self.play()

    def measure(self):
        """Refresh self.signal (0..1) for the current frequency. No-op on air.
        Blocks ~2 s, so run it on a worker thread."""
        if self.playing:
            return
        b = self.band
        db = level(self.freq, b["span"], b["gain"])
        if db is not None and not self.playing:
            lo, hi = SIG_WBFM if b["mode"] == "wbfm" else SIG_NARROW
            self.signal = max(0.0, min(1.0, (db - lo) / (hi - lo)))


# ================================================================ decoders
def summarize_433(o):
    """A short human reading from one rtl_433 JSON object: '21.3C  48%'."""
    bits = []
    if "temperature_C" in o:
        bits.append("%.1fC" % o["temperature_C"])
    if "humidity" in o:
        bits.append("%d%%" % int(o["humidity"]))
    if "wind_avg_km_h" in o:
        bits.append("%.0fkm/h" % o["wind_avg_km_h"])
    if "pressure_kPa" in o:
        bits.append("%.0fkPa" % o["pressure_kPa"])
    if "pressure_PSI" in o:
        bits.append("%.0fpsi" % o["pressure_PSI"])
    if not bits:
        if o.get("event"):
            bits.append(str(o["event"]))
        elif "battery_ok" in o:
            bits.append("batt %s" % ("ok" if o["battery_ok"] else "low"))
    return "  ".join(bits)[:16]


class Sensors:
    """Devices heard on 433.92 MHz via `rtl_433 -F json`: weather stations, tyre
    pressure sensors (TPMS), door contacts, remotes. Keeps the newest packet
    per (model, id). start() takes the dongle; stop() frees it.

        s = rtlsdr.Sensors(); s.start()
        for d in s.devices(): d["name"], d["id"], d["reading"], d["count"],
                              d["last"] (unix time), d["raw"] (the full JSON dict)

    on_packet(dict), if set, is called for every decoded packet (reader
    thread). extra = more rtl_433 arguments, e.g. ["-f", "315M"] for US TPMS.
    Verified on device 2026-12-20 (a LaCrosse-TX141THBv2 weather sensor)."""

    def __init__(self, extra=(), on_packet=None):
        self.lock = threading.Lock()
        self.devs = {}
        self.extra = list(extra)
        self.on_packet = on_packet
        self.error = None              # classify_error() result if the tool died
        self._proc = None
        self._stop = False
        if FAKE:
            now = time.time()
            for name, sid, o in (
                    ("Acurite-Tower", "0x2f12", {"temperature_C": 21.3, "humidity": 48}),
                    ("LaCrosse-TX141", "55", {"temperature_C": 19.8}),
                    ("Oregon-THGR810", "122", {"temperature_C": 22.6, "humidity": 41}),
                    ("Schrader-TPMS", "0x4a1c33", {"pressure_PSI": 32.0, "temperature_C": 24.0}),
                    ("Honeywell-Door", "0x8d2", {"event": "open"})):
                o = dict(o, model=name, id=sid)
                self.devs[(name, sid)] = {"name": name, "id": sid, "count": 3, "last": now,
                                          "reading": summarize_433(o), "raw": o}

    def start(self):
        if FAKE or not shutil.which("rtl_433"):
            return
        try:
            self._proc = spawn(["rtl_433", "-F", "json"] + self.extra, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
            threading.Thread(target=self._read, daemon=True).start()
        except Exception:  # noqa: BLE001
            self._proc = None

    def alive(self):
        """True while rtl_433 is running (always True on FAKE data). After it
        dies, `error` says why: busy / absent / permission / driver / stopped."""
        return FAKE or (self._proc is not None and self._proc.poll() is None)

    def stop(self):
        self._stop = True
        kill(self._proc)
        self._proc = None

    def _read(self):
        p = self._proc
        for line in p.stdout:
            if self._stop:
                return
            try:
                o = json.loads(line)
            except (ValueError, TypeError):
                continue
            if isinstance(o, dict):
                self._ingest(o)
        if not self._stop:
            try:
                self.error = classify_error(p.stderr.read()) or "stopped"
            except Exception:  # noqa: BLE001
                self.error = "stopped"

    def _ingest(self, o):
        name = str(o.get("model", "unknown"))
        sid = str(o.get("id", o.get("channel", "")))
        with self.lock:
            d = self.devs.setdefault((name, sid), {"name": name, "id": sid, "count": 0})
            d["count"] += 1
            d["last"] = time.time()
            d["reading"] = summarize_433(o)
            d["raw"] = o
        if self.on_packet:
            try:
                self.on_packet(o)
            except Exception:  # noqa: BLE001
                pass

    def devices(self):
        with self.lock:
            items = [dict(d) for d in self.devs.values()]
        items.sort(key=lambda d: d["name"])
        return items


_CS = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ#####_###############0123456789######"


def _callsign(msg):
    field = int.from_bytes(msg[5:11], "big")     # 48 bits -> 8 chars of 6 bits
    cs = "".join(_CS[(field >> (42 - 6 * i)) & 0x3F] for i in range(8))
    return cs.replace("#", "").replace("_", " ").strip()


# ---- ADS-B position (CPR) helpers. Pure functions: `python3 -m rtlsdr selftest`.
CPR_PAIR_S = 10.0        # an even/odd pair must be heard within this many seconds
CPR_LOCAL_S = 120.0      # a known position stays a valid local reference this long
_CPR_MAX = 131072.0      # 2^17


def _modes_crc_ok(msg):
    """True if a 112-bit extended squitter passes the Mode S CRC-24 (remainder
    0). rtl_adsb prints frames without checking it."""
    rem = 0
    for byte in msg:
        rem ^= byte << 16
        for _ in range(8):
            rem <<= 1
            if rem & 0x1000000:
                rem ^= 0x1FFF409
    return rem == 0


def _cpr_fields(msg):
    """(odd, lat_cpr, lon_cpr) from an airborne-position frame; lat/lon are the
    17-bit CPR values as fractions 0..1."""
    me = int.from_bytes(msg[4:11], "big")
    return (me >> 34) & 1, ((me >> 17) & 0x1FFFF) / _CPR_MAX, (me & 0x1FFFF) / _CPR_MAX


def _cpr_nl(lat):
    """Number of longitude zones at this latitude (NZ = 15)."""
    lat = abs(lat)
    if lat < 1e-9:
        return 59
    if lat >= 87.0:
        return 2 if lat == 87.0 else 1
    a = 1.0 - math.cos(math.pi / 30.0)
    return int(math.floor(2.0 * math.pi /
                          math.acos(1.0 - a / math.cos(math.radians(lat)) ** 2)))


def cpr_global(even, odd, newest_odd):
    """Globally unambiguous position from one even and one odd frame, each a
    (lat_cpr, lon_cpr) pair of fractions. newest_odd says which was heard last
    (the position is the aircraft's at that frame). Returns (lat, lon) or None
    when the two frames straddle a latitude zone boundary."""
    j = math.floor(59.0 * even[0] - 60.0 * odd[0] + 0.5)
    lat_e = 6.0 * (j % 60 + even[0])
    lat_o = 360.0 / 59.0 * (j % 59 + odd[0])
    if lat_e >= 270.0:
        lat_e -= 360.0
    if lat_o >= 270.0:
        lat_o -= 360.0
    if not (-90.0 <= lat_e <= 90.0 and -90.0 <= lat_o <= 90.0):
        return None
    if _cpr_nl(lat_e) != _cpr_nl(lat_o):
        return None
    lat = lat_o if newest_odd else lat_e
    nl = _cpr_nl(lat)
    ni = max(nl - (1 if newest_odd else 0), 1)
    m = math.floor(even[1] * (nl - 1) - odd[1] * nl + 0.5)
    lon = 360.0 / ni * (m % ni + (odd[1] if newest_odd else even[1]))
    if lon >= 180.0:
        lon -= 360.0
    return lat, lon


def cpr_local(lat_cpr, lon_cpr, odd, ref_lat, ref_lon):
    """Locally unambiguous position from ONE frame and a reference position
    known to be within about 180 NM of the aircraft (its own last position)."""
    dlat = 360.0 / (59.0 if odd else 60.0)
    j = math.floor(ref_lat / dlat) + math.floor(0.5 + (ref_lat % dlat) / dlat - lat_cpr)
    lat = dlat * (j + lat_cpr)
    if not -90.0 <= lat <= 90.0:
        return None
    dlon = 360.0 / max(_cpr_nl(lat) - (1 if odd else 0), 1)
    m = math.floor(ref_lon / dlon) + math.floor(0.5 + (ref_lon % dlon) / dlon - lon_cpr)
    lon = dlon * (m + lon_cpr)
    if lon >= 180.0:
        lon -= 360.0
    elif lon < -180.0:
        lon += 360.0
    return lat, lon


_FAKE_NEAR = (40.74128, -73.98902)       # same point as the SDK's FAKE GPS fix

# 978 MHz UAT (Planes band 978): rtl_sdr feeds dump978 (demodulator, Reed-Solomon
# checked frames), uat2text prints them. None of the three is in HOLDERS except
# rtl_sdr, which is the only one that opens the dongle.
UAT_TOOLS = ("rtl_sdr", "dump978", "uat2text")
UAT_GAIN = 49.6
# FAKE data for band 978: uat2text's real output for five frames of the sample
# data that ships with dump978 (sample-data.txt.gz, decoded 2026-12-21; blank
# lines inside an uplink are uat2text's own). One aircraft; METARs for three
# airports and a TAF for a fourth (all from that public sample).
SAMPLE_UAT = """\
HDR:
 MDB Type:          1
 Address:           A04568 (ICAO address via ADS-B)
SV:
 NIC:               9
 Latitude:          +37.2986
 Longitude:         -122.0484
 Altitude:          3400 ft (barometric)
 N/S velocity:      -124 kt
 E/W velocity:      33 kt
 Track:             165
 Speed:             128 kt
 Vertical rate:     576 ft/min (from geometric altitude)
 UTC coupling:      yes
 TIS-B site ID:     0
MS:
 Emitter category:  Light <= 7000kg
 Callsign:          N1164G
 Emergency status:  No emergency
 UAT version:       2
 SIL:               3
 Transmit MSO:      31
 NACp:              10
 NACv:              2
 NICbaro:           0
 Capabilities:      CDTI ACAS 
 Active modes:      
 Target track type: true heading
AUXSV:
 Sec. altitude:     3600 ft (geometric)

UPLINK:
 Site Latitude:     +37.3227 (possibly invalid)
 Site Longitude:    -121.7550 (possibly invalid)
 UTC coupled:       yes
 Slot ID:           9
 TIS-B Site ID:     11
INFORMATION FRAME:
 Length:            52 bytes
 Type:              0 (FIS-B APDU)
FIS-B:
 Flags:             
 Product ID:        413 (Generic Textual Data Product APDU Payload Format Type 2) - Text (DLAC)
 Product time:      03:55
 Report type:       METAR
 Report location:   KE16
 Report time:       240355Z
 Text:
AUTO 00000KT 10SM CLR 11/04 A3025 RMK AO2=

INFORMATION FRAME:
 Length:            52 bytes
 Type:              0 (FIS-B APDU)
FIS-B:
 Flags:             
 Product ID:        413 (Generic Textual Data Product APDU Payload Format Type 2) - Text (DLAC)
 Product time:      03:55
 Report type:       METAR
 Report location:   KVCV
 Report time:       240355Z
 Text:
AUTO 20004KT 10SM CLR 07/M08 A3027 RMK AO2=

INFORMATION FRAME:
 Length:            64 bytes
 Type:              0 (FIS-B APDU)
FIS-B:
 Flags:             
 Product ID:        413 (Generic Textual Data Product APDU Payload Format Type 2) - Text (DLAC)
 Product time:      03:56
 Report type:       METAR
 Report location:   KWJF
 Report time:       240356Z
 Text:
30005KT 10SM CLR 04/M03 A3028 RMK AO2 SLP270 
    T00391028=

UPLINK:
 Site Latitude:     +37.3227 (possibly invalid)
 Site Longitude:    -121.7550 (possibly invalid)
 UTC coupled:       yes
 Slot ID:           22
 TIS-B Site ID:     11
INFORMATION FRAME:
 Length:            102 bytes
 Type:              0 (FIS-B APDU)
FIS-B:
 Flags:             
 Product ID:        413 (Generic Textual Data Product APDU Payload Format Type 2) - Text (DLAC)
 Product time:      23:23
 Report type:       TAF
 Report location:   KDAG
 Report time:       232323Z
 Text:
2400/2424 VRB05KT P6SM SKC
     FM240500 26008KT P6SM SKC
     FM241500 32008KT P6SM SKC
     FM241800 05009KT P6SM SKC=
"""


class Planes:
    """Aircraft heard on 1090 MHz via `rtl_adsb`, keyed by ICAO address.

        p = rtlsdr.Planes(); p.start()
        for a in p.aircraft(): a["icao"], a["call"], a["count"], a["last"],
                               a["alt_ft"] (or None),
                               a["lat"], a["lon"] (None until known),
                               a["pos_at"] (unix time of that position, or None)

    Decodes the ICAO from DF11/17/18 frames, the callsign from identification
    messages (typecode 1-4) and barometric altitude and position from
    airborne-position messages (typecode 9-18).

    Position is CPR-encoded: the newest even and odd frame of each aircraft are
    kept with their receive times, and a pair heard within CPR_PAIR_S seconds
    gives a globally unambiguous lat/lon. Once an aircraft has a position, a
    single frame is decoded locally against it (while it is younger than
    CPR_LOCAL_S). rtl_adsb does not check CRCs, so noise decodes into one-off
    addresses; aircraft() only returns those heard 3+ times or that sent a
    callsign, and position frames are used only when their CRC passes.

    near=(lat, lon) only places the FAKE sample aircraft around that point (the
    headless preview); it is not used with a real dongle.

    Verified on device 2026-12-20 (14 aircraft with callsigns in 40 s).
    Altitude and position decoding are checked against published test frames
    (`python3 -m rtlsdr selftest`) but UNTESTED against real traffic.

    band=978 (or set_band(978)) listens to UAT instead, the US-only 978 MHz
    link small aircraft use: `rtl_sdr | dump978 | uat2text` (mutability's
    dump978, system/sdr/install-dump978.sh). Same aircraft dict, plus
    a["src"] = "978" (it is "1090" otherwise); switching bands keeps what was
    heard on the other one. UAT frames are Reed-Solomon checked by dump978 and
    carry plain lat/lon, so one frame is enough. Parser: uat_line(), written
    against uat2text's output (uat_decode.c, dump978 commit c7c4ad2) and its
    sample-data.txt.gz. FAA ground stations also send FIS-B weather on 978
    MHz; set on_uat_line to a function to get every uat2text line (the sdr
    app's fisb.py turns them into METAR/TAF reports); uplinks counts them.
    On the device 2026-12-22 the 978 pipeline ran (samples flow, dump978 ~9%
    of a core) but heard no UAT frame in 5 min, indoors at
    night; the parser is checked against dump978's own sample data only."""

    def __init__(self, near=None, band=1090):
        self.lock = threading.Lock()
        self.planes = {}
        self.error = None
        self.band = band
        self.uplinks = 0               # 978 MHz ground-station frames heard
        self.on_uat_line = None        # fn(line): every uat2text line (FIS-B weather etc.)
        self.missing = None            # tool band 978 needs and could not find
        self._proc = None
        self._procs = []               # the 978 MHz pipeline, dongle holder first
        self._stop = False
        self._uat = {"mode": None}     # uat_line() parser state
        self._cpr = {}                 # icao -> {0: (lat, lon, t), 1: (lat, lon, t)}
        if FAKE:
            now = time.time()
            lat0, lon0 = near if near else _FAKE_NEAR
            kx = 111.32 * max(0.05, math.cos(math.radians(lat0)))     # km per degree of lon
            # (icao, callsign, messages, altitude ft, km north, km east) of `near`
            for icao, call, n, alt, north, east in (
                    ("ae1234", "UAL219", 184, 34000, 21.0, -14.0),
                    ("a1b2c3", "DAL451", 97, 12500, -9.0, 17.5),
                    ("407fed", "BAW112", 61, 38000, -26.0, -31.0),
                    ("4ca8d1", "RYR24G", 33, 5200, None, None),
                    ("abcdef", None, 12, None, None, None)):
                pos = north is not None
                self.planes[icao] = {
                    "icao": icao, "call": call, "count": n, "last": now, "alt_ft": alt, "src": "1090",
                    "lat": lat0 + north / 110.57 if pos else None,
                    "lon": lon0 + east / kx if pos else None,
                    "pos_at": now if pos else None}

    def start(self):
        self._stop = False
        self.error = self.missing = None
        if self.band == 978:
            self._start_uat()
            return
        if FAKE or not shutil.which("rtl_adsb"):
            return
        try:
            self._proc = spawn(["rtl_adsb"], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
            threading.Thread(target=self._read, args=(self._proc,), daemon=True).start()
        except Exception:  # noqa: BLE001
            self._proc = None

    def stop(self):
        self._stop = True
        for p in self._procs:           # rtl_sdr first; the decoders then end on EOF
            kill(p)
        self._procs = []
        kill(self._proc)
        self._proc = None

    def set_band(self, mhz):
        """Listen on 1090 or 978 MHz from now on (one dongle: one at a time).
        Aircraft heard so far stay."""
        self.stop()
        self.band = mhz
        self.start()

    def _read(self, p):
        for line in p.stdout:
            if self._stop or p is not self._proc:
                return
            self.frame(line.strip())
        if not self._stop and p is self._proc:
            try:
                self.error = classify_error(p.stderr.read()) or "stopped"
            except Exception:  # noqa: BLE001
                self.error = "stopped"

    # ---- 978 MHz UAT
    def _start_uat(self):
        if FAKE:
            if not self.uplinks:
                for line in SAMPLE_UAT.splitlines() + [""]:
                    self.uat_line(line)
            return
        self.missing = next((t for t in UAT_TOOLS if not shutil.which(t)), None)
        if self.missing:
            return
        try:
            src = spawn(["rtl_sdr", "-f", "978000000", "-s", "2083334", "-g", str(UAT_GAIN), "-"],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self._procs = [src]
            dem = spawn(["dump978"], stdin=src.stdout, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL)
            self._procs.append(dem)
            src.stdout.close()          # dump978 has it now
            dec = spawn(["uat2text"], stdin=dem.stdout, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, text=True, errors="replace")
            self._procs.append(dec)
            dem.stdout.close()
            self._proc = dec
            threading.Thread(target=self._read_uat, args=(dec, src), daemon=True).start()
        except Exception:  # noqa: BLE001
            self.stop()
            self.error = "stopped"

    def _read_uat(self, dec, src):
        for line in dec.stdout:
            if self._stop or dec is not self._proc:
                return
            self.uat_line(line.rstrip("\n"))
        if not self._stop and dec is self._proc:
            try:
                self.error = classify_error(src.stderr.read().decode("utf-8", "replace")) or "stopped"
            except Exception:  # noqa: BLE001
                self.error = "stopped"

    def uat_line(self, line, now=None):
        """Ingest one line of uat2text output. A downlink frame (an aircraft)
        is a "HDR:" block of " Key:   value" lines (SV:, MS:, AUXSV: sections)
        ended by a blank line. Uplink frames ("UPLINK:") are only counted here
        and passed on, with every other line, to on_uat_line."""
        if self.on_uat_line:
            try:
                self.on_uat_line(line)
            except Exception:  # noqa: BLE001
                pass
        st = self._uat
        now = time.time() if now is None else now
        if st["mode"] == "down" and (not line or line in ("HDR:", "UPLINK:")):
            self._uat_aircraft(st.pop("f"), now)
            st["mode"] = None
        if line == "HDR:":
            st["mode"], st["f"] = "down", {}
        elif line == "UPLINK:":
            st["mode"] = "up"
            with self.lock:
                self.uplinks += 1
        elif st["mode"] == "down":
            key, _, val = line.strip().partition(":")
            if val.strip():                 # SV:, MS:, AUXSV: headers have no value
                st["f"][key] = val.strip()

    def _uat_aircraft(self, f, now):
        addr, _, how = f.get("Address", "").partition(" ")
        try:
            int(addr, 16)
        except ValueError:
            return
        how = how.strip("()")
        # Non-ICAO addresses (TIS-B track files, anonymous) get a ~ like dump1090 does.
        icao = addr.lower() if how.startswith("ICAO") else "~" + addr.lower()
        call = f.get("Callsign", "")
        squawk = call[7:] if call.startswith("squawk ") else None
        call = None if squawk or call in ("", "unavailable") else call
        alt = None
        if f.get("Altitude", "").endswith("(barometric)") or f.get("Altitude", "").endswith("(geometric)"):
            try:
                alt = int(f["Altitude"].split()[0])
            except ValueError:
                alt = None
        try:
            pos = float(f["Latitude"]), float(f["Longitude"])
        except (KeyError, ValueError):
            pos = None
        with self.lock:
            p = self.planes.setdefault(icao, {"icao": icao, "call": None, "count": 0, "alt_ft": None,
                                              "lat": None, "lon": None, "pos_at": None})
            p["count"] += 1
            p["last"] = now
            p["src"] = "978"
            p["via"] = how
            if call:
                p["call"] = call
            if squawk:
                p["squawk"] = squawk
            if alt is not None and -1000 <= alt <= 60000:
                p["alt_ft"] = alt
            if pos:
                p["lat"], p["lon"], p["pos_at"] = pos[0], pos[1], now

    def _position(self, icao, msg, now, last):
        """Airborne-position frame -> (lat, lon) or None. `last` is the
        aircraft's (lat, lon, pos_at) so far. Caller holds the lock."""
        odd, lat_cpr, lon_cpr = _cpr_fields(msg)
        slot = self._cpr.setdefault(icao, {})
        slot[odd] = (lat_cpr, lon_cpr, now)
        other = slot.get(1 - odd)
        pos = None
        if other and abs(now - other[2]) <= CPR_PAIR_S:
            even, od = (other, slot[odd]) if odd else (slot[odd], other)
            pos = cpr_global(even[:2], od[:2], bool(odd))
        if pos is None and last[0] is not None and now - last[2] <= CPR_LOCAL_S:
            pos = cpr_local(lat_cpr, lon_cpr, odd, last[0], last[1])
        return pos

    def frame(self, line, now=None):
        """Ingest one AVR frame ('*8D4840D6202CC371C32CE0576098;'). now = its
        receive time (defaults to the clock; tests pass their own)."""
        if not (line.startswith("*") and line.endswith(";")):
            return
        try:
            msg = bytes.fromhex(line[1:-1])
        except ValueError:
            return
        if len(msg) < 4:
            return
        df = msg[0] >> 3
        if df not in (11, 17, 18):
            return
        if now is None:
            now = time.time()
        icao = msg[1:4].hex()
        call = alt = None
        is_pos = False
        if df in (17, 18) and len(msg) >= 11:
            tc = msg[4] >> 3
            if 1 <= tc <= 4:
                call = _callsign(msg)
            elif 9 <= tc <= 18:
                a = ((msg[5] << 4) | (msg[6] >> 4)) & 0xFFF      # 12-bit altitude field
                if a & 0x10:                                     # Q bit: 25 ft steps
                    n = ((a & 0xFE0) >> 1) | (a & 0x0F)
                    alt = n * 25 - 1000
                is_pos = len(msg) == 14 and _modes_crc_ok(msg)
        with self.lock:
            p = self.planes.setdefault(icao, {"icao": icao, "call": None, "count": 0, "alt_ft": None,
                                              "lat": None, "lon": None, "pos_at": None})
            p["count"] += 1
            p["last"] = now
            p["src"] = "1090"
            if call:
                p["call"] = call
            if alt is not None and -1000 <= alt <= 60000:
                p["alt_ft"] = alt
            if is_pos:
                pos = self._position(icao, msg, now, (p["lat"], p["lon"], p["pos_at"]))
                if pos:
                    p["lat"], p["lon"], p["pos_at"] = pos[0], pos[1], now

    def aircraft(self):
        with self.lock:
            items = [dict(p) for p in self.planes.values()
                     if p["count"] >= 3 or p["call"] or p.get("src") == "978"]
        items.sort(key=lambda p: -p["count"])
        return items


def _planes_selftest():
    """CPR position decode against the published reference pair (no hardware):
    even 8D40621D58C382D690C8AC2863A7 + odd 8D40621D58C386435CC412692AD6
    -> 52.2572 N, 3.9194 E at 38000 ft."""
    even, odd = "*8D40621D58C382D690C8AC2863A7;", "*8D40621D58C386435CC412692AD6;"

    def one(p):
        return p.planes["40621d"]

    def close(a, lat, lon, tol=0.001):
        return a["lat"] is not None and abs(a["lat"] - lat) < tol and abs(a["lon"] - lon) < tol

    p = Planes()
    p.planes.clear()                                   # drop the FAKE samples, if any
    p.frame(even, now=100.0)
    assert one(p)["lat"] is None, "one frame alone must not give a position"
    p.frame(odd, now=101.0)
    a = one(p)
    assert close(a, 52.2658, 3.9389), "global, odd newest: %r" % a   # the odd frame's own fix
    assert a["alt_ft"] == 38000 and a["pos_at"] == 101.0, a
    p.frame(even, now=102.0)
    assert close(one(p), 52.2572, 3.9194), "global, even newest: %r" % one(p)

    p = Planes()
    p.planes.clear()
    p.frame(odd, now=100.0)
    p.frame(even, now=111.0)                           # pair older than CPR_PAIR_S
    assert one(p)["lat"] is None, "a stale pair must not decode"
    p.frame(odd, now=112.0)
    assert close(one(p), 52.2658, 3.9389), one(p)
    p._cpr.clear()                                     # no pair left: local decode only
    p.frame(even, now=150.0)
    assert close(one(p), 52.2572, 3.9194), "local: %r" % one(p)
    assert cpr_local(*_cpr_fields(bytes.fromhex(even[1:-1]))[1:], 0, 52.258, 3.918) is not None

    p = Planes()
    p.planes.clear()
    p.frame(even, now=100.0)
    p.frame(odd[:-2] + "7;", now=101.0)             # one bit flipped: CRC must reject it
    assert one(p)["lat"] is None and one(p)["count"] == 2, one(p)
    print("rtlsdr planes selftest OK")


def _tuner_selftest():
    """Tuner detection -> HF gating table, and the ALSA card picker."""
    global _tuner
    # (USB strings / rtl_test lines, RTLSDR_HF override, tuner key, hf, am, sw lo, free lo, 7.2 MHz args)
    cases = [
        ("RTLSDRBlog Blog V4", None, "v4", "native", True, 2.3, 0.5, []),
        ("RTLSDRBlog Blog V4 Lite", None, "v4", "native", True, 2.3, 0.5, []),
        ("Found Rafael Micro R828D tuner\nRTL-SDR Blog V4 Detected", None, "v4", "native", True, 2.3, 0.5, []),
        ("RTLSDRBlog Blog V3", None, "v3", "direct2", True, 2.3, 0.5, ["-E", "direct2"]),
        ("Realtek RTL2838UHIDIR", None, "r820t", None, False, HF_EDGE, HF_EDGE, []),
        ("Nooelec NESDR SMArt v5", None, "r820t", None, False, HF_EDGE, HF_EDGE, []),
        ("Found Rafael Micro R820T tuner", None, "r820t", None, False, HF_EDGE, HF_EDGE, []),
        ("Found Elonics E4000 tuner", None, "e4000", None, False, HF_EDGE, HF_EDGE, []),
        ("", None, "unknown", None, False, HF_EDGE, HF_EDGE, []),
        ("Realtek RTL2838UHIDIR", "direct2", "r820t", "direct2", True, 2.3, 0.5, ["-E", "direct2"]),
        ("RTLSDRBlog Blog V4", "off", "v4", None, False, HF_EDGE, HF_EDGE, []),
    ]
    for text, over, key, hf, am_ok, sw_lo, free_lo, args in cases:
        t = tuner_profile(classify_tuner(text), over)
        assert t["key"] == key and t["hf"] == hf, (text, over, t)
        assert (gate(band("am"), t) is not None) == am_ok, (text, "am")
        assert all((gate(band(k), t) is not None) == am_ok for k in ("40m", "20m")), (text, "ham hf")
        assert gate(band("sw"), t)["lo"] == sw_lo, (text, "sw", gate(band("sw"), t))
        assert gate(band("free"), t)["lo"] == free_lo, (text, "free")
        assert gate(band("fm"), t) is band("fm"), (text, "fm untouched")
        assert hf_args(7.2, t) == args and hf_args(100.0, t) == [], (text, "args")
        assert bool(hf_note(t)) == (not am_ok), (text, "note")
        assert len(bands_for(t)) == len(BANDS)
    saved = _tuner
    try:
        _tuner = tuner_profile("v3")
        cmd, _r = fm_cmd(band("40m"), 7.2)
        assert cmd[cmd.index("-E") + 1] == "direct2", cmd
        assert "direct2" not in fm_cmd(band("fm"), 100.3)[0]
        _tuner = tuner_profile("r820t")
        p = Player()
        p.set_band(BANDS.index(band("am")))
        p.play()
        assert not p.playing and "hidden" in p.note, p.note
        assert p.set_freq(7.2) is False and p.set_freq(25.0) is True, "gated set_freq"
        p.stop()
    finally:
        _tuner = saved
    cards = (" 0 [vc4hdmi        ]: vc4-hdmi - vc4-hdmi\n                      vc4-hdmi\n"
             " 1 [USB            ]: USB-Audio - Scarlett Solo USB\n"
             " 2 [ES8389         ]: simple-card - es8389\n")
    assert pick_alsa_card(cards) == "plughw:CARD=ES8389", pick_alsa_card(cards)
    assert pick_alsa_card(cards.replace("ES8389", "Other").replace("es8389", "other")) == "plughw:CARD=USB"
    assert pick_alsa_card(" 0 [vc4hdmi ]: vc4-hdmi - vc4-hdmi\n") == "default"
    assert pick_alsa_card("") == "default"
    print("rtlsdr tuner selftest OK")


# ================================================================ CLI
def _main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "selftest":                 # pure math, no hardware
        _planes_selftest()
        _tuner_selftest()
        return 0
    if cmd == "tuner":                    # sysfs + last probe only, never opens the dongle
        print(json.dumps(dict(tuner(refresh=True), usb=_usb_strings())))
        return 0
    if cmd == "status":
        st = status()
        print(json.dumps(st, indent=2))
        return 0 if st["usable"] else 1
    if cmd == "probe":
        ok, label, hint = probe()
        print("ok=%s label=%s %s" % (ok, label, hint))
        return 0 if ok else 1
    if cmd == "bands":
        for b in BANDS:
            print("%-5s %-15s %-5s %g-%g MHz" % (b["key"], b["label"], b["mode"], b["lo"], b["hi"]))
        return 0
    if cmd == "level" and len(argv) > 2:
        print(level(float(argv[2])))
        return 0
    if cmd == "play" and len(argv) > 2:
        st = status()
        if not st["usable"]:
            print(st["hint"])
            return 1
        who = claim("rtlsdr-cli")
        if who:
            print("dongle busy: %s is using it" % who)
            return 1
        pl = Player()
        pl.set_band(BANDS.index(band(argv[2])))
        if len(argv) > 3 and not pl.set_freq(float(argv[3])):
            print("%s MHz is outside every band" % argv[3])
            return 1
        secs = float(argv[4]) if len(argv) > 4 else 15
        print("playing %s %s %s for %gs" % (pl.band["label"], pl.label(), pl.band["unit"], secs))
        pl.play()
        try:
            time.sleep(secs)
        finally:
            pl.stop()
            release()
        return 0
    print("usage: rtlsdr.py {status|probe|tuner|bands|level MHZ|play BAND [MHZ] [SECS]}")
    return 2


if __name__ == "__main__":
    import sys
    raise SystemExit(_main(sys.argv))
