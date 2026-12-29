"""hackrf.py -- the one shared front door to a HackRF One on the CardputerZero.

The HackRF One (USB 1d50:6089) is a half-duplex software-defined radio that,
unlike the RTL-SDR, can also TRANSMIT: about 1 MHz to 6 GHz, up to 20 Msps,
driven through the hackrf_* command-line tools. It is the companion to
[[rtlsdr]]: same conventions, one extra power -- it can key up.

  * BECAUSE IT TRANSMITS, this module is deliberately split: receive helpers
    (probe / Sweep / Capture) are always available; Transmit is a separate
    class the caller has to reach for on purpose, and the sdr app gates every
    key-up behind an explicit confirm. Transmitting on a band you are not
    licensed for is illegal in most places; this module does not and cannot
    check that for you.

Every app that wants the HackRF should go through this module so they all agree
on the same things rtlsdr.py standardises for the dongle:

  * is it plugged in, and is somebody else using it?     status() / claim()
  * running the hackrf_* tools without leaking them       spawn() / kill() / kill_all()
  * sweeping a wide band for a waterfall                   WIDE_BANDS / Sweep
  * recording I/Q to a file                                Capture
  * replaying a recorded file back on the air              Transmit  (TX!)

    import hackrf
    st = hackrf.status()
    if not st["usable"]:
        show(st["hint"])                      # "no hackrf", "busy: ...", ...
    busy = hackrf.claim("myapp")              # None = it is yours; else who has it
    sw = hackrf.Sweep(hackrf.WIDE_BANDS[0])
    sw.start(); ...; sw.stop()
    hackrf.release()

Same hard-won rules as the dongle (see rtlsdr.py): ONE CLIENT AT A TIME (claim()
before you spawn), close cleanly and leave a settle gap before re-opening, and
treat "busy" as a real state. The HackRF is a different USB device from the
RTL-SDR, so the two never contend -- they can run at once, each behind its own
claim.

Headless / preview: with no HackRF and cp0.HEADLESS set (or CP0_FAKE=1) every
hackrf_* call goes through a FAKE data layer (a synthesised sweep, a dummy
capture, a simulated transmit) so screens render and selftests run on a
computer. Each real hackrf_* path below is marked "untested on device" -- no
HackRF has been on this device yet.

CLI (on the device):
    python3 -m hackrf status            # readiness JSON, does not touch the radio
    python3 -m hackrf probe             # runs hackrf_info (~1 s): board + firmware
    python3 -m hackrf bands
    python3 -m hackrf sweep 2400 2483   # one sweep of a range in MHz -> peak
    python3 -m hackrf selftest          # pure parsing/maths, no hardware
"""
import atexit
import fcntl
import glob
import json
import math
import os
import shutil
import subprocess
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

# HackRF One (6089), plus the earlier Jawbreaker (604b) and rad1o (cc15); all
# driven by the same hackrf_* tools.
HACKRF_IDS = {("1d50", "6089"), ("1d50", "604b"), ("1d50", "cc15")}
HACKRF_TOOLS = ("hackrf_info", "hackrf_sweep", "hackrf_transfer")
# Programs that hold the HackRF open while they run (for "who has it?").
HOLDERS = HACKRF_TOOLS + ("hackrf_clock", "hackrf_debug", "hackrf_spiflash")

# Receive-only (RTL-SDR tops out ~1.75 GHz); the HackRF's real span.
F_MIN = 1_000_000
F_MAX = 6_000_000_000
RATE_DEFAULT = 8_000_000            # 8 Msps: the usable bandwidth, light on the A53
CAP_DIR = os.path.expanduser("~/captures")   # I/Q recordings live here (.cs8 + .json)

_LOCK_PATH = os.path.expanduser("~/.cache/cp0/hackrf.lock")
_lock_fd = None
_claims = 0                         # claim() calls not yet matched by release()


# ================================================================ presence
def present():
    """True if a HackRF is on the USB bus. Reads sysfs only, so it never touches
    the radio and still answers while another process is using it."""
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
        if (vid, pid) in HACKRF_IDS:
            return True
    return False


def holders():
    """[(pid, name)] of running hackrf_* programs holding the radio. Best effort:
    inside an app sandbox other apps' processes may be invisible, which is why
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
    """Take the HackRF for `owner` (your app's name). Returns None when it is
    yours, otherwise the name of whoever has it. Held until release() or until
    this process exits, so a crashed app never leaves it locked. Advisory: it
    only protects against other users of this module, so status() also looks
    for stray hackrf_* processes.

    Claims nest: each claim() needs its own release(). If the lock file cannot
    be created the claim succeeds (fails open) rather than locking every app
    out. Gh0st freezes an app you switch away from, so a frozen app keeps its
    claim until it is really closed. Mirrors rtlsdr.claim()."""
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
    os.pwrite(fd, name, 0)                          # write first, then trim
    os.ftruncate(fd, len(name))
    _lock_fd = fd
    _claims = 1
    return None


def release():
    """Undo one claim(); the radio is given back on the last one. Stop your
    hackrf_* processes first (kill_all())."""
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
def classify_error(text):
    """Turn a hackrf_* tool's stderr into 'busy' | 'absent' | 'permission' |
    None, so every app words these failures the same way."""
    t = (text or "").lower()
    if "resource busy" in t or "libusb_error_busy" in t or "hackrf_open() failed: resource busy" in t:
        return "busy"
    if "no hackrf boards found" in t or "libusb_error_not_found" in t:
        return "absent"
    if "libusb_error_access" in t or "permission" in t or "insufficient permissions" in t:
        return "permission"
    return None


def probe():
    """(ok, label, hint) from `hackrf_info`. Briefly opens the radio, so only
    call it when status() says it is free. Untested on device."""
    if FAKE:
        return (True, "hackrf one", "")
    if not shutil.which("hackrf_info"):
        return (False, "no tools", "hackrf tools are not installed (apt install hackrf)")
    try:
        r = subprocess.run(["hackrf_info"], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, timeout=5)
        out = r.stdout or ""
    except Exception:  # noqa: BLE001
        return (False, "no hackrf", "hackrf_info could not run")
    kind = classify_error(out)
    if kind == "busy":
        return (False, "busy", "hackrf busy: another program has it open")
    if kind == "permission":
        return (False, "locked", "can't open the hackrf: udev/plugdev rule missing")
    if kind == "absent" or "Found HackRF" not in out:
        return (False, "no hackrf", "no HackRF found. plug it in.")
    board, fw = None, None
    for line in out.splitlines():
        s = line.strip()
        if s.lower().startswith("board id"):           # "Board ID Number: 2 (HackRF One)"
            if "(" in s:
                board = s[s.find("(") + 1:s.find(")")].strip()
        elif s.lower().startswith("firmware version"):  # "Firmware Version: 2021.03.1 (api:1.04)"
            fw = s.split(":", 1)[1].strip().split()[0]
    label = (board or "hackrf").lower()
    if fw:
        label += " fw " + fw
    return (True, label, "")


def status(tools=HACKRF_TOOLS):
    """What an app gates on before it starts. Never opens the radio.

    {present, busy, busy_by, usable, missing_tools, hint}. Mirrors
    rtlsdr.status()."""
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
        hint = "no HackRF. plug it in."
    elif by:
        hint = "hackrf busy: %s is using it. close that first." % by
    elif missing:
        hint = "missing tools: " + ", ".join(missing)
    return {"present": here, "busy": bool(by), "busy_by": by,
            "usable": bool(here and not by and not missing),
            "missing_tools": missing, "hint": hint}


# ================================================================ processes
# Every hackrf_* child is tracked and killed on exit and on mode change, so an
# app never leaves one behind holding the radio -- and never leaves a transmit
# running. Same close-grace / settle discipline the dongle needs (see rtlsdr.py).
_PROCS = []
CLOSE_GRACE = 3.0
SETTLE = 0.4
_last_close = 0.0
_open_lock = threading.Lock()


def _holds_radio(args):
    return os.path.basename(str(args[0])) in HOLDERS


def spawn(args, **kw):
    """Popen, tracked so kill_all() stops it. Waits out the settle gap after the
    previous tool closed the radio before opening it again."""
    with _open_lock:
        if _holds_radio(args) and not FAKE:
            wait = _last_close + SETTLE - time.time()
            if wait > 0:
                time.sleep(wait)
        p = subprocess.Popen(args, **kw)
        p._holds_radio = _holds_radio(args)
        _PROCS.append(p)
        return p


def kill(p):
    """Stop one child and reap it. SIGTERM first with a real wait (the hackrf_*
    tools catch it and close the radio -- and stop transmitting); SIGKILL only
    if that fails."""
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
    if p is not None and getattr(p, "_holds_radio", False):
        _last_close = time.time()
    if p in _PROCS:
        _PROCS.remove(p)


def kill_all():
    for p in list(_PROCS):
        kill(p)


atexit.register(kill_all)


# ================================================================ bands
# Presets for the wide sweep (f0, f1 in Hz). Chosen to cover what the RTL-SDR
# cannot reach as well as the classic ISM/2.4 GHz bands. hackrf_sweep steps the
# whole range repeatedly; a wider range means a slower refresh.
WIDE_BANDS = [
    {"key": "ism433",  "label": "433 ism",        "f0": 430e6,  "f1": 436e6},
    {"key": "ism868",  "label": "868 ism (eu)",   "f0": 863e6,  "f1": 870e6},
    {"key": "ism915",  "label": "915 ism (us)",   "f0": 902e6,  "f1": 928e6},
    {"key": "gsm900",  "label": "gsm 900",        "f0": 925e6,  "f1": 960e6},
    {"key": "gsm1800", "label": "gsm/lte 1800",   "f0": 1805e6, "f1": 1880e6},
    {"key": "gps",     "label": "gps l1 1575",    "f0": 1565e6, "f1": 1585e6},
    {"key": "wifi24",  "label": "2.4 wifi/bt",    "f0": 2400e6, "f1": 2483e6},
    {"key": "wifi5",   "label": "5 ghz wifi",     "f0": 5150e6, "f1": 5850e6},
    {"key": "subghz",  "label": "sub-ghz survey", "f0": 300e6,  "f1": 928e6},
    {"key": "survey",  "label": "wide survey",    "f0": 50e6,   "f1": 6000e6},
]


def band(key):
    for b in WIDE_BANDS:
        if b["key"] == key:
            return b
    return WIDE_BANDS[0]


def clamp_freq(hz):
    return int(max(F_MIN, min(F_MAX, hz)))


# ================================================================ sweep
class Sweep:
    """Sweeps one range with hackrf_sweep and keeps a normalised spectrum line
    (`cols`, 0..1 over `width` columns) plus the running peak. Data only -- the
    sdr app owns the Waterfall widget and feeds it `cols`, exactly as its
    RTL-SDR SpectrumReader does, so one draw path serves both radios.

    Real path (device, untested): `hackrf_sweep -f lo:hi -w binhz -l 32 -g 20`
    streams CSV to stdout, one row per FFT segment:
        date, time, hz_low, hz_high, hz_bin_width, num_samples, dB, dB, ...
    A background thread parses it; a sweep is finished when hz_low wraps back
    down to the bottom of the range."""

    def __init__(self, band, width=304):
        self.band = band
        self.f0, self.f1 = float(band["f0"]), float(band["f1"])
        self.width = int(width)
        self.cols = None                 # list[float] 0..1, len width, or None
        self.peak = None                 # (freq_hz, dB)
        self.lo = self.hi = None         # running dB window
        self._fresh = []                 # normalised frames not yet taken (frames())
        import queue
        self._q = queue.Queue()
        self._proc = None
        self._stop = False
        self._fake_at = 0.0
        self._acc_sum = [0.0] * self.width
        self._acc_cnt = [0] * self.width
        self._prev_low = None
        self._rng = __import__("random").Random(0x11ACC)

    # lifecycle
    def start(self):
        if FAKE:
            for _ in range(30):
                self._q.put(self._fake_sweep())
            return
        span = self.f1 - self.f0
        binhz = int(max(5000, span / max(1, self.width)))
        lo_mhz, hi_mhz = int(self.f0 / 1e6), int(math.ceil(self.f1 / 1e6))
        cmd = ["hackrf_sweep", "-f", "%d:%d" % (lo_mhz, hi_mhz),
               "-w", str(binhz), "-l", "32", "-g", "20"]
        try:
            self._proc = spawn(cmd, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True)
            threading.Thread(target=self._read, daemon=True).start()
        except Exception:  # noqa: BLE001
            self._proc = None

    def stop(self):
        self._stop = True
        kill(self._proc)
        self._proc = None

    # real parsing (background thread)
    def _read(self):
        for line in self._proc.stdout:
            if self._stop:
                break
            self._parse_row(line)
        if any(self._acc_cnt):
            self._finish_sweep()

    def _parse_row(self, line):
        p = line.split(",")
        if len(p) <= 6:
            return
        try:
            low, width = float(p[2]), float(p[4])
            vals = [float(x) for x in p[6:] if x.strip()]
        except ValueError:
            return
        if self._prev_low is not None and low < self._prev_low - width:
            self._finish_sweep()                 # frequency wrapped -> new sweep
        self._prev_low = low
        span = self.f1 - self.f0
        for i, v in enumerate(vals):
            c = low + width * (i + 0.5)
            col = int((c - self.f0) / span * self.width)
            if 0 <= col < self.width:
                self._acc_sum[col] += v
                self._acc_cnt[col] += 1

    def _finish_sweep(self):
        arr = [self._acc_sum[i] / self._acc_cnt[i] if self._acc_cnt[i] else None
               for i in range(self.width)]
        self._acc_sum = [0.0] * self.width
        self._acc_cnt = [0] * self.width
        self._prev_low = None
        self._q.put(arr)

    # called each frame from the UI thread; returns True if a new sweep arrived
    def poll(self):
        if FAKE:
            now = time.time()
            if now >= self._fake_at:
                self._fake_at = now + 0.2
                self._q.put(self._fake_sweep())
        got = False
        try:
            while True:
                self._push(self._q.get_nowait())
                got = True
        except Exception:  # noqa: BLE001 - queue.Empty
            pass
        return got

    def frames(self):
        """Every normalised sweep since the last call, oldest first (feed each to
        a waterfall so none of its history is skipped)."""
        out, self._fresh = self._fresh, []
        return out

    def _fake_sweep(self):
        n = self.width
        arr = [-50.0 + 4.0 * math.sin(i / 23.0) + self._rng.gauss(0, 1.4) for i in range(n)]
        for pos, amp, wdt in ((0.12, 30, 4), (0.37, 22, 6), (0.55, 34, 3),
                              (0.71, 18, 5), (0.88, 26, 4)):
            c = pos * n
            a = amp + self._rng.gauss(0, 2.0)
            for i in range(n):
                arr[i] += a * math.exp(-((i - c) ** 2) / (2.0 * (wdt * 2.0) ** 2))
        return arr

    def _push(self, arr):
        good = [v for v in arr if v is not None]
        if not good:
            return
        # fill gaps (None) by carrying the nearest known value
        last = good[0]
        filled = []
        for v in arr:
            if v is None:
                filled.append(last)
            else:
                filled.append(v)
                last = v
        srt = sorted(filled)
        lo = srt[int(0.05 * (len(srt) - 1))]
        hi = srt[int(0.95 * (len(srt) - 1))]
        if hi - lo < 6:
            hi = lo + 6
        self.lo = lo if self.lo is None else self.lo * 0.7 + lo * 0.3
        self.hi = hi if self.hi is None else self.hi * 0.7 + hi * 0.3
        rng = self.hi - self.lo
        self.cols = [min(1.0, max(0.0, (v - self.lo) / rng)) for v in filled]
        self._fresh.append(self.cols)
        del self._fresh[:-200]               # nobody taking them: don't grow forever
        pk = max(range(len(filled)), key=lambda i: filled[i])
        self.peak = (self.f0 + (pk + 0.5) / self.width * (self.f1 - self.f0), filled[pk])


# ================================================================ capture (RX to file)
def _ensure_cap_dir():
    try:
        os.makedirs(CAP_DIR, exist_ok=True)
    except OSError:
        pass


def captures():
    """[{name, path, center_hz, rate_hz, bytes, created, note}] newest first.
    Each recording is a <name>.cs8 (8-bit signed I/Q) with a <name>.json
    sidecar. A .cs8 with no sidecar still lists, with unknown tuning."""
    _ensure_cap_dir()
    out = []
    try:
        names = [f for f in os.listdir(CAP_DIR) if f.endswith(".cs8")]
    except OSError:
        return out
    for f in names:
        path = os.path.join(CAP_DIR, f)
        meta = {}
        try:
            with open(path[:-4] + ".json") as j:
                meta = json.load(j)
        except (OSError, ValueError):
            pass
        try:
            sz = os.path.getsize(path)
            created = os.path.getmtime(path)
        except OSError:
            sz, created = 0, 0
        out.append({"name": f[:-4], "path": path,
                    "center_hz": meta.get("center_hz"), "rate_hz": meta.get("rate_hz"),
                    "bytes": sz, "created": meta.get("created", created),
                    "note": meta.get("note", "")})
    out.sort(key=lambda d: d["created"] or 0, reverse=True)
    return out


class Capture:
    """Record I/Q from the air to a .cs8 file with hackrf_transfer -r. Receive
    only. poll() returns a status dict; the app shows bytes/elapsed and stops it.
    Untested on device."""

    def __init__(self, center_hz, rate_hz=RATE_DEFAULT, seconds=5, name=None, lna=32, vga=20):
        self.center_hz = clamp_freq(center_hz)
        self.rate_hz = int(rate_hz)
        self.seconds = float(seconds)
        self.lna, self.vga = int(lna), int(vga)
        self.name = name or time.strftime("cap-%Y%m%d-%H%M%S")
        self.path = os.path.join(CAP_DIR, self.name + ".cs8")
        self.samples = int(self.rate_hz * self.seconds)
        self._proc = None
        self._t0 = 0.0
        self.done = False
        self.error = None

    def start(self):
        _ensure_cap_dir()
        self._t0 = time.time()
        meta = {"center_hz": self.center_hz, "rate_hz": self.rate_hz,
                "created": self._t0, "seconds": self.seconds, "note": ""}
        try:
            with open(self.path[:-4] + ".json", "w") as j:
                json.dump(meta, j)
        except OSError:
            pass
        if FAKE:
            try:                                 # a small dummy so the file exists to replay
                with open(self.path, "wb") as f:
                    f.write(bytes(2048))
            except OSError:
                pass
            return
        cmd = ["hackrf_transfer", "-r", self.path, "-f", str(self.center_hz),
               "-s", str(self.rate_hz), "-n", str(self.samples),
               "-l", str(self.lna), "-g", str(self.vga)]
        try:
            self._proc = spawn(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            self.done = True

    def poll(self):
        if self.done:
            pass
        elif FAKE:
            if time.time() - self._t0 >= self.seconds:
                self.done = True
                try:                             # sparse: real length, no disk used
                    with open(self.path, "r+b") as f:
                        f.truncate(self.samples * 2)
                except OSError:
                    pass
        elif self._proc is not None and self._proc.poll() is not None:
            self.done = True
        try:
            sz = os.path.getsize(self.path)
        except OSError:
            sz = 0
        elapsed = time.time() - self._t0
        return {"done": self.done, "bytes": sz, "elapsed": elapsed,
                "seconds": self.seconds, "error": self.error, "path": self.path}

    def stop(self):
        kill(self._proc)
        self._proc = None
        self.done = True


# ================================================================ transmit (TX!)
class Transmit:
    """Replay a recorded .cs8 file back on the air with hackrf_transfer -t.

    THIS KEYS UP THE RADIO. The caller is responsible for being allowed to
    transmit on `center_hz` at this place and time; nothing here checks that.
    The sdr app puts an explicit confirm in front of every start(). Untested on
    device -- no HackRF has transmitted from this device.

    tx_gain is the TX VGA gain in dB (0..47). amp enables the extra +11 dB RF
    amplifier; leave it off unless a bench test needs the range."""

    def __init__(self, path, center_hz, rate_hz=RATE_DEFAULT, tx_gain=20, amp=False, repeat=False):
        self.path = path
        self.center_hz = clamp_freq(center_hz)
        self.rate_hz = int(rate_hz)
        self.tx_gain = max(0, min(47, int(tx_gain)))
        self.amp = bool(amp)
        self.repeat = bool(repeat)
        self._proc = None
        self._t0 = 0.0
        self.done = False
        self.error = None

    def start(self):
        if not os.path.exists(self.path):
            self.error = "capture file is gone"
            self.done = True
            return
        self._t0 = time.time()
        if FAKE:
            return
        cmd = ["hackrf_transfer", "-t", self.path, "-f", str(self.center_hz),
               "-s", str(self.rate_hz), "-x", str(self.tx_gain)]
        if self.amp:
            cmd += ["-a", "1"]
        if self.repeat:
            cmd += ["-R"]
        try:
            self._proc = spawn(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            self.done = True

    def duration(self):
        """Seconds this file takes to transmit once, from its size and rate
        (2 bytes per I/Q sample), or None if unknown."""
        try:
            return os.path.getsize(self.path) / 2.0 / self.rate_hz
        except OSError:
            return None

    def poll(self):
        if not self.done and not FAKE and self._proc is not None and self._proc.poll() is not None:
            self.done = True
        if FAKE:
            d = self.duration()
            if not self.repeat and d is not None and time.time() - self._t0 >= d:
                self.done = True
        return {"done": self.done, "elapsed": time.time() - self._t0, "error": self.error}

    def stop(self):
        kill(self._proc)
        self._proc = None
        self.done = True


# ================================================================ cli / selftest
def _selftest():
    global FAKE
    os.environ["CP0_FAKE"] = "1"
    FAKE = True                     # evaluated at import; force it for this run
    checks = []

    def ck(name, cond):
        checks.append((name, bool(cond)))
        return bool(cond)

    ck("fake mode is on", FAKE)
    ok, label, _h = probe()
    ck("fake probe detects a board", ok and "hackrf" in label)
    st = status()
    ck("fake status usable", st["usable"])
    ck("band() falls back", band("nope") is WIDE_BANDS[0])
    ck("freq clamps to range", clamp_freq(99e9) == F_MAX and clamp_freq(0) == F_MIN)

    # --- a real hackrf_sweep CSV row parses and maps into columns
    sw = Sweep(WIDE_BANDS[6], width=120)             # 2.4 GHz
    sw._parse_row("2024-01-01, 12:00:00.0, 2400000000, 2405000000, 5000.00, 20, "
                  + ", ".join(["-40.0"] * 1000))
    ck("sweep accumulates bins", any(sw._acc_cnt))

    # --- a full fake sweep normalises to 0..1 with a peak in range
    sw2 = Sweep(WIDE_BANDS[0], width=120)
    sw2.start()
    sw2.poll()
    ck("sweep cols 0..1", sw2.cols is not None
       and min(sw2.cols) >= 0.0 and max(sw2.cols) <= 1.0 and len(sw2.cols) == 120)
    ck("sweep peak in band", sw2.peak is not None
       and sw2.f0 <= sw2.peak[0] <= sw2.f1)

    # --- capture writes a file + sidecar and finishes; replay reads its duration
    cap = Capture(433_920_000, rate_hz=8_000_000, seconds=0.0, name="selftest-cap")
    cap.start()
    time.sleep(0.01)
    stp = cap.poll()
    ck("capture finishes", stp["done"])
    ck("capture file exists", os.path.exists(cap.path))
    ck("capture lists back", any(c["name"] == "selftest-cap" for c in captures()))
    tx = Transmit(cap.path, 433_920_000, rate_hz=8_000_000)
    ck("transmit knows its duration", tx.duration() is not None)
    tx.start()
    ck("transmit started", not tx.error)
    tx.stop()
    try:                                             # clean up the selftest artefacts
        os.remove(cap.path)
        os.remove(cap.path[:-4] + ".json")
    except OSError:
        pass

    passed = sum(1 for _n, okc in checks if okc)
    for name, okc in checks:
        print(("ok  " if okc else "FAIL") + " " + name)
    print("%d/%d" % (passed, len(checks)))
    return 0 if passed == len(checks) else 1


def _main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "selftest":
        return _selftest()
    if cmd == "status":
        st = status()
        print(json.dumps(st, indent=2))
        return 0 if st["usable"] else 1
    if cmd == "probe":
        ok, label, hint = probe()
        print("ok=%s label=%s %s" % (ok, label, hint))
        return 0 if ok else 1
    if cmd == "bands":
        for b in WIDE_BANDS:
            print("%-8s %-16s %g-%g MHz" % (b["key"], b["label"], b["f0"] / 1e6, b["f1"] / 1e6))
        return 0
    if cmd == "sweep" and len(argv) > 3:
        b = {"key": "cli", "label": "cli", "f0": float(argv[2]) * 1e6, "f1": float(argv[3]) * 1e6}
        st = status()
        if not st["usable"]:
            print(st["hint"])
            return 1
        who = claim("hackrf-cli")
        if who:
            print("hackrf busy: %s is using it" % who)
            return 1
        sw = Sweep(b)
        sw.start()
        try:
            time.sleep(2.0)
            sw.poll()
        finally:
            sw.stop()
            release()
        if sw.peak:
            print("peak %.3f MHz  %.1f dB" % (sw.peak[0] / 1e6, sw.peak[1]))
        else:
            print("no sweep data")
        return 0
    print("usage: hackrf.py {status|probe|bands|sweep LO_MHZ HI_MHZ|selftest}")
    return 2


if __name__ == "__main__":
    import sys
    raise SystemExit(_main(sys.argv))
