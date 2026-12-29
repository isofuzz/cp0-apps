"""la: UI-free logic-analyzer driver (sigrok-cli) for the cp0 `logic` app.

Sources, best first:
    fx2lafw   Bitmagic Basic (1BitSquared, FX2LP, 8 ch, 24 MS/s), or any
              fx2lafw clone. Ships with the sigrok VID/PID 1d50:608c; a board
              with no EEPROM shows up as Cypress 04b4:8613. Needs the
              sigrok-firmware-fx2lafw package (uploaded on every plug-in).
              The common ~$10 8-channel "Saleae Logic" clone (0925:3881) is
              the same chip and runs fx2lafw too (untested on hardware).
    ftdi-la   a Tigard (FT2232H) used as a slow analyzer on its own pins. A
              fallback when there's no Bitmagic. A bare FT232H breakout
              (0403:6014) works the same way (untested on hardware).

Tigard + Bitmagic stacked: Tigard's 2x7 "LA" header is made for the Bitmagic.
It puts Tigard's port B on D0-D5 and its UART on D6/D7, so the Bitmagic
records exactly what Tigard sends to a target. PROFILES below names the
channels for each Tigard mode, and DECODERS wires sigrok decoders to them.

Captures are sigrok session files (.sr) under data/, so they open in PulseView
on the Mac unchanged. Everything works on FAKE data under cp0.HEADLESS.

NO cp0 UI here; `tigard` imports this module to record its own operations.

CLI (over ssh):  python3 la.py detect | capture [rate] [samples] | selftest
"""
import glob
import os
import re
import subprocess
import threading
import time

try:
    import cp0
    FAKE = cp0.HEADLESS
    _setting = cp0.setting
except ImportError:                                     # CLI without the SDK
    FAKE = os.environ.get("CP0_HEADLESS") == "1"

    def _setting(name, default=None):
        return os.environ.get("CP0_" + name, default)

try:
    import numpy as np
except ImportError:                                     # Mac preview w/o numpy
    np = None

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CP0_LOGIC_DATA", os.path.join(HERE, "data"))

# USB IDs -> the name the screen shows. Add a board here and detect() picks it.
FX2 = {("1d50", "608c"): "Bitmagic", ("1d50", "608d"): "fx2lafw 16ch",
       ("04b4", "8613"): "FX2 (no eeprom)",
       ("0925", "3881"): "Saleae clone"}             # the $10 8ch "Saleae Logic" clone
FTDI = {("0403", "6010"): "Tigard",                  # FT2232H (the Tigard's chip)
        ("0403", "6014"): "FT232H"}                  # single-channel FT232H breakout
TIGARD = {("0403", "6010")}                         # which FTDI IDs mean a Tigard is here

# Sample rates fx2lafw supports (ftdi-la tops out far lower; sigrok says so).
RATES = [250_000, 500_000, 1_000_000, 2_000_000, 4_000_000, 8_000_000,
         12_000_000, 16_000_000, 24_000_000]
LENGTHS = [100_000, 250_000, 1_000_000, 2_000_000, 4_000_000]
MAX_SAMPLES = 4_000_000            # 4 MB in RAM; the Zero has ~350 MB to share
STD_BAUDS = [300, 1200, 2400, 4800, 9600, 19200, 38400, 57600, 74880, 115200,
             230400, 250000, 460800, 500000, 921600, 1000000, 1500000, 2000000]

# Channel names per pin profile. "tigard-*" = Bitmagic on Tigard's LA header.
PROFILES = {
    "plain":        ["d0", "d1", "d2", "d3", "d4", "d5", "d6", "d7"],
    "tigard-spi":   ["sck", "copi", "cipo", "cs", "trst", "srst", "tx", "rx"],
    "tigard-jtag":  ["tck", "tdi", "tdo", "tms", "trst", "srst", "tx", "rx"],
    "tigard-i2c":   ["scl", "sda", "sda", "d3", "d4", "srst", "tx", "rx"],
    "tigard-swd":   ["swclk", "swdio", "swdio", "d3", "d4", "srst", "tx", "rx"],
    "tigard-uart":  ["d0", "d1", "d2", "d3", "d4", "d5", "tx", "rx"],
}
PROFILE_KEYS = list(PROFILES)

# Decoder wiring for each profile (channel numbers). "uart" decodes both
# directions when two pins are given. On the Tigard LA header the UART pins
# are Tigard's: d6 = Tigard TX (to target), d7 = Tigard RX (from target).
DECODERS = {
    "plain":       {"uart": {"rx": 0}, "i2c": {"scl": 0, "sda": 1},
                    "spi": {"clk": 0, "mosi": 1, "miso": 2, "cs": 3}},
    "tigard-spi":  {"spi": {"clk": 0, "mosi": 1, "miso": 2, "cs": 3},
                    "uart": {"rx": 7, "tx": 6}},
    "tigard-jtag": {"jtag": {"tck": 0, "tdi": 1, "tdo": 2, "tms": 3},
                    "uart": {"rx": 7, "tx": 6}},
    "tigard-i2c":  {"i2c": {"scl": 0, "sda": 1}, "uart": {"rx": 7, "tx": 6}},
    "tigard-swd":  {"uart": {"rx": 7, "tx": 6}},
    "tigard-uart": {"uart": {"rx": 7, "tx": 6}},
}


def fmt_rate(hz):
    for div, unit in ((1_000_000, "MHz"), (1000, "kHz")):
        if hz >= div:
            v = hz / div
            return ("%d %s" if v == int(v) else "%.1f %s") % (v, unit)
    return "%d Hz" % hz


def fmt_time(s):
    for div, unit in ((1, "s"), (1e-3, "ms"), (1e-6, "us")):
        if s >= div:
            v = s / div
            return ("%.0f%s" if v >= 100 else "%.3g%s") % (v, unit)
    return "%.0fns" % (s * 1e9)


def fmt_count(n):
    if n >= 1_000_000:
        return ("%gM" % (n / 1e6))
    if n >= 1000:
        return ("%gk" % (n / 1e3))
    return str(n)


# ------------------------------------------------------------------ detect
def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def usb_scan():
    """[(sysfs dir, vid, pid, product)] for every USB device on the bus."""
    out = []
    for d in glob.glob("/sys/bus/usb/devices/*"):
        vid, pid = _read(d + "/idVendor"), _read(d + "/idProduct")
        if vid and pid:
            out.append((d, vid, pid, _read(d + "/product")))
    return out


class Status:
    def __init__(self, analyzer=None, driver=None, tigard=False, product=""):
        self.analyzer = analyzer      # "Bitmagic" / "Tigard" / None
        self.driver = driver          # "fx2lafw" / "ftdi-la" / None
        self.tigard = tigard          # a Tigard is on the bus (LA profile hint)
        self.product = product

    @property
    def present(self):
        return self.driver is not None

    def summary(self):
        if not self.present:
            return "no analyzer"
        return self.analyzer.lower()


def classify(devs, ftdi_la=True):
    """Status for a usb_scan() list: an fx2lafw board first, then (if allowed)
    an FTDI chip as ftdi-la, else nothing. Pure, so the selftest can feed it."""
    tig = any((v, p) in TIGARD for _, v, p, _ in devs)
    for _, v, p, prod in devs:
        if (v, p) in FX2:
            return Status(FX2[(v, p)], "fx2lafw", tig, prod)
    if ftdi_la:
        for _, v, p, prod in devs:
            if (v, p) in FTDI:
                return Status(FTDI[(v, p)], "ftdi-la", (v, p) in TIGARD, prod)
    return Status(tigard=tig)


def detect():
    if FAKE:
        return Status("Bitmagic", "fx2lafw", tigard=True, product="fx2lafw")
    return classify(usb_scan(), _setting("LOGIC_TIGARD_LA", "1") != "0")


def firmware_ok():
    """fx2lafw needs the host-side firmware blob; True if it's installed."""
    if FAKE:
        return True
    return bool(glob.glob("/usr/share/sigrok-firmware/fx2lafw-*.fw"))


def default_profile(st=None):
    """Pin profile to start in: the setting, else tigard-uart when both boards
    are on the bus (the LA header is the likely wiring), else plain."""
    p = _setting("LOGIC_PROFILE")
    if p in PROFILES:
        return p
    st = st or detect()
    if st.driver == "fx2lafw" and st.tigard:
        return "tigard-uart"
    return "plain"


# ------------------------------------------------------------------ capture
def new_path(tag="cap"):
    os.makedirs(DATA, exist_ok=True)
    return os.path.join(DATA, "%s-%s.sr" % (tag, time.strftime("%Y%m%d-%H%M%S")))


def captures():
    """Saved captures, newest first: [(path, size, mtime)]."""
    out = []
    for p in glob.glob(os.path.join(DATA, "*.sr")):
        try:
            s = os.stat(p)
            out.append((p, s.st_size, s.st_mtime))
        except OSError:
            pass
    return sorted(out, key=lambda t: -t[2])


class Capture:
    """One sigrok-cli acquisition, run in the background.

        cap = Capture(st.driver, rate, samples, trigger=(ch, "f"))
        cap.start()  ...  cap.done / cap.ok / cap.error / cap.path
        cap.stop()   # kill it (also how a "wait for trigger" is cancelled)
    """

    def __init__(self, driver, rate, samples, trigger=None, path=None, tag="cap"):
        self.driver = driver
        self.rate = int(rate)
        self.samples = min(int(samples), MAX_SAMPLES)
        self.trigger = trigger          # None or (channel, "r"|"f"|"0"|"1")
        self.path = path or new_path(tag)
        self.done = False
        self.ok = False
        self.error = None
        self.waiting = False            # armed, trigger not seen yet
        self.started = None
        self._proc = None
        self._thread = None
        self._cancel = threading.Event()   # stop() before/while the worker starts sigrok

    def args(self):
        a = ["sigrok-cli", "-d", self.driver,
             "--config", "samplerate=%d" % self.rate,
             "--samples", str(self.samples), "-o", self.path]
        if self.trigger:
            ch, cond = self.trigger
            a += ["--triggers", "D%d=%s" % (ch, cond), "--wait-trigger"]
        return a

    def start(self):
        self.started = time.time()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _run(self):
        try:
            if FAKE:
                self.waiting = bool(self.trigger)
                time.sleep(0.6 if self.trigger else 0.3)
                self.waiting = False
                _fake_write(self.path, self.rate, self.samples)
                self.ok = True
                return
            self.waiting = bool(self.trigger)
            if self._cancel.is_set():                   # stopped before we got going
                self.error = "stopped"
                return
            self._proc = subprocess.Popen(self.args(), stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, text=True)
            if self._cancel.is_set():                   # stop() raced the Popen
                self._terminate(self._proc)
            _, err = self._proc.communicate()
            self.waiting = False
            if self._proc.returncode == 0 and os.path.exists(self.path):
                self.ok = True
            elif self._proc.returncode < 0:
                self.error = "stopped"
            else:
                self.error = explain(err)
        except FileNotFoundError:
            self.error = "sigrok-cli is not installed"
        except Exception as e:                          # noqa: BLE001
            self.error = "%s: %s" % (type(e).__name__, e)
        finally:
            self.done = True

    def stop(self):
        self._cancel.set()          # seen by the worker even if sigrok isn't running yet
        self._terminate(self._proc)

    @staticmethod
    def _terminate(p):
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()

    def join(self, timeout=None):
        if self._thread:
            self._thread.join(timeout)


def explain(err):
    """Turn sigrok-cli's stderr into one line someone can act on."""
    err = (err or "").strip()
    low = err.lower()
    if "firmware" in low and ("fail" in low or "not found" in low or "open" in low):
        return "fx2lafw firmware missing: apt install sigrok-firmware-fx2lafw"
    if "no devices found" in low:
        return "analyzer not found (replug it, check lsusb)"
    if "permission" in low or "access denied" in low or "libusb_error_access" in low:
        return "no USB permission: check the libsigrok udev rules / plugdev"
    if "busy" in low:
        return "analyzer busy: another program has it open"
    if "samplerate" in low:
        return "sample rate not supported by this analyzer"
    last = [ln for ln in err.splitlines() if ln.strip()]
    return last[-1][:120] if last else "capture failed"


# ------------------------------------------------------------------ load
class Trace:
    """Samples in RAM: one uint8 per sample, bit n = channel n."""

    def __init__(self, data, rate, path=""):
        self.data = data
        self.rate = int(rate)
        self.path = path

    @property
    def n(self):
        return len(self.data)

    @property
    def seconds(self):
        return self.n / float(self.rate) if self.rate else 0.0

    def bits(self, ch):
        return (self.data >> ch) & 1


def _sr_rate(path):
    """Read the samplerate out of a .sr (zip) metadata file."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            meta = z.read("metadata").decode("utf-8", "replace")
        m = re.search(r"samplerate\s*=\s*([\d.]+)\s*([kMG]?)Hz", meta)
        if m:
            mult = {"": 1, "k": 1e3, "M": 1e6, "G": 1e9}[m.group(2)]
            return int(float(m.group(1)) * mult)
    except Exception:                                   # noqa: BLE001
        pass
    return 0


def load(path):
    """Read a capture into a Trace. Raises RuntimeError with a readable
    message if it can't."""
    if np is None:
        raise RuntimeError("numpy is not installed")
    if FAKE or path.endswith(".fake.sr") or _is_fake(path):
        return _fake_load(path)
    rate = _sr_rate(path)
    try:
        r = subprocess.run(["sigrok-cli", "-i", path, "-O", "binary"],
                           capture_output=True, timeout=60)
    except FileNotFoundError:
        raise RuntimeError("sigrok-cli is not installed")
    except subprocess.TimeoutExpired:
        raise RuntimeError("reading the capture timed out")
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError(explain(r.stderr.decode("utf-8", "replace")))
    data = np.frombuffer(r.stdout, dtype=np.uint8)
    return Trace(data, rate or 1_000_000, path)


# ------------------------------------------------------------------ analyse
def channel_stats(trace, ch):
    """Edges, frequency, duty and the shortest pulse for one channel."""
    b = trace.bits(ch)
    if trace.n < 2:
        return {"edges": 0, "level": int(b[0]) if trace.n else 0}
    idx = np.flatnonzero(np.diff(b)) + 1                # first sample of each new level
    out = {"edges": int(len(idx)), "level": int(b[-1]),
           "high": float(b.mean())}
    if len(idx) >= 2:
        widths = np.diff(idx)
        out["min_pulse"] = int(widths.min())            # samples
        rising = idx[b[idx] == 1]
        if len(rising) >= 2:
            per = float(np.diff(rising).mean())
            out["freq"] = trace.rate / per
    return out


def guess_baud(min_pulse, rate):
    """Shortest pulse = one bit, snapped to the nearest standard baud (12%)."""
    if not min_pulse:
        return None
    raw = rate / float(min_pulse)
    best = min(STD_BAUDS, key=lambda b: abs(b - raw) / b)
    return best if abs(best - raw) / best < 0.12 else int(raw)


def describe(trace, ch):
    s = channel_stats(trace, ch)
    if not s["edges"]:
        return "steady %s" % ("high" if s["level"] else "low")
    bits = ["%s edges" % fmt_count(s["edges"])]
    if "freq" in s:
        f = s["freq"]
        for div, unit in ((1e6, "MHz"), (1e3, "kHz"), (1, "Hz")):
            if f >= div:
                bits.append("%.3g %s" % (f / div, unit))
                break
        if 0.02 < s["high"] < 0.98:                     # duty means little on bursts
            bits.append("%d%% hi" % round(100 * s["high"]))
    if "min_pulse" in s:
        bits.append("min %s" % fmt_time(s["min_pulse"] / trace.rate))
    return "  ".join(bits)


def column_view(trace, start, span, cols):
    """For drawing: per channel, two bool arrays (any-high, any-low) per pixel
    column over samples [start, start+span). Vectorised; cheap at 4M samples."""
    start = max(0, min(int(start), max(0, trace.n - 1)))
    span = max(1, min(int(span), trace.n - start))
    seg = trace.data[start:start + span]
    if span >= cols:
        per = span // cols
        seg = seg[:per * cols].reshape(cols, per)
        ors = np.bitwise_or.reduce(seg, axis=1)
        ands = np.bitwise_and.reduce(seg, axis=1)
    else:                                               # zoomed past 1 sample/px
        pos = (np.arange(cols) * span // cols)
        ors = ands = seg[pos]
    return ors, ands


# ------------------------------------------------------------------ decode
def decode(path, proto, pins, baud=None, trace=None):
    """Run a sigrok protocol decoder over a capture. Returns a list of
    readable lines (oldest first). pins = {"rx": 0, ...} channel numbers."""
    if FAKE or _is_fake(path):
        return _fake_decode(proto, pins, baud)
    if proto == "uart":
        out = []
        for role in ("rx", "tx"):
            if role not in pins:
                continue
            b = baud
            if not b and trace is not None:
                b = guess_baud(channel_stats(trace, pins[role]).get("min_pulse"), trace.rate)
            b = b or 115200
            lines = _pd(path, "uart:%s=D%d:baudrate=%d" % (role, pins[role], b),
                        "uart=%s-data" % role)
            data = bytes(int(ln.split()[-1], 16) for ln in lines
                         if re.fullmatch(r"[0-9A-Fa-f]{2}", ln.split()[-1] if ln.split() else ""))
            label = {"rx": "from target", "tx": "to target"}[role] \
                if "tx" in pins else "D%d" % pins[role]
            out.append(("%s  %d baud  %d bytes" % (label, b, len(data)), True))
            out += [(t, False) for t in _text_lines(data)]
        return out
    if proto == "i2c":
        lines = _pd(path, "i2c:scl=D%d:sda=D%d" % (pins["scl"], pins["sda"]), "i2c")
        return [(t, False) for t in _i2c_group(lines)]
    if proto == "spi":
        opt = "spi:clk=D%d:mosi=D%d:miso=D%d" % (pins["clk"], pins["mosi"], pins["miso"])
        if "cs" in pins:
            opt += ":cs=D%d" % pins["cs"]
        mosi = _pd(path, opt, "spi=mosi-data")
        miso = _pd(path, opt, "spi=miso-data")
        return [(t, False) for t in _spi_group(mosi, miso)]
    if proto == "jtag":
        opt = "jtag:tck=D%d:tdi=D%d:tdo=D%d:tms=D%d" % (
            pins["tck"], pins["tdi"], pins["tdo"], pins["tms"])
        lines = _pd(path, opt, "jtag")
        return [(ln.split(":", 1)[-1].strip(), False) for ln in lines[-400:]]
    raise ValueError("unknown decoder %s" % proto)


def _pd(path, pd, ann):
    try:
        r = subprocess.run(["sigrok-cli", "-i", path, "-P", pd, "-A", ann],
                           capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        raise RuntimeError("sigrok-cli is not installed")
    except subprocess.TimeoutExpired:
        raise RuntimeError("decoder timed out (capture too long?)")
    if r.returncode != 0:
        raise RuntimeError(explain(r.stderr))
    # lines look like "uart-1: 48" / "i2c-1: Address write: 50"
    return [ln.split(":", 1)[1].strip() for ln in r.stdout.splitlines() if ":" in ln]


def _text_lines(data, width=200):
    """Bytes -> printable lines; non-printables shown as <xx>."""
    out, cur = [], ""
    for b in data:
        if b == 10:
            out.append(cur)
            cur = ""
        elif b == 13:
            continue
        elif 32 <= b < 127:
            cur += chr(b)
        else:
            cur += "<%02x>" % b
        if len(cur) >= width:
            out.append(cur)
            cur = ""
    if cur:
        out.append(cur)
    return out


def _i2c_group(lines):
    """Start ... Stop -> 'W 50: 00 12  R 50: ab'."""
    out, cur, addr, mode = [], [], None, None
    for ln in lines:
        low = ln.lower()
        if low.startswith("start") or low.startswith("repeat start"):
            if addr is not None and cur:
                out.append("%s %s: %s" % (mode, addr, " ".join(cur)))
            elif addr is not None:
                out.append("%s %s" % (mode, addr))
            cur, addr = [], None
        elif low.startswith("address read"):
            addr, mode = ln.split(":")[-1].strip(), "R"
        elif low.startswith("address write"):
            addr, mode = ln.split(":")[-1].strip(), "W"
        elif low.startswith("data read") or low.startswith("data write"):
            cur.append(ln.split(":")[-1].strip())
        elif low.startswith("nack") and addr is not None and not cur:
            mode += " nack"
        elif low.startswith("stop"):
            if addr is not None:
                out.append("%s %s%s" % (mode, addr, (": " + " ".join(cur)) if cur else ""))
            cur, addr = [], None
    return out[-500:]


def _spi_group(mosi, miso):
    """Pair MOSI/MISO bytes, 8 per line: '9f 00 00 00 > ff ef 40 17'."""
    out = []
    n = max(len(mosi), len(miso))
    for i in range(0, n, 8):
        a = " ".join(x.lower() for x in mosi[i:i + 8])
        b = " ".join(x.lower() for x in miso[i:i + 8])
        out.append("%s > %s" % (a, b))
    return out[-500:]


# ------------------------------------------------------------------ FAKE
_FAKE_MAGIC = b"CP0FAKE"


def _is_fake(path):
    try:
        with open(path, "rb") as f:
            return f.read(len(_FAKE_MAGIC)) == _FAKE_MAGIC
    except OSError:
        return False


def _fake_write(path, rate, samples):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(_FAKE_MAGIC + b" %d %d\n" % (rate, samples))


def _fake_load(path):
    rate, n = 4_000_000, 200_000
    try:
        with open(path, "rb") as f:
            head = f.readline().split()
            rate, n = int(head[1]), min(int(head[2]), 400_000)
    except (OSError, IndexError, ValueError):
        pass
    return Trace(_fake_samples(rate, n), rate, path)


def _fake_samples(rate, n):
    """D0-D3 an SPI JEDEC-ID exchange, D6/D7 UART both ways, D4 a square
    wave, D5 steady high."""
    d = np.zeros(n, dtype=np.uint8)
    d |= 1 << 5
    d |= 1 << 3                                         # CS idle high
    d |= (1 << 6) | (1 << 7)                            # UART idle high
    t = np.arange(n)
    period = max(2, rate // 10_000)                     # 10 kHz square on D4
    d |= (((t // (period // 2)) & 1).astype(np.uint8) << 4)

    def uart(ch, text, at, baud=115200):
        bit = max(1, rate // baud)
        i = at
        for c in text.encode():
            frame = [0] + [(c >> k) & 1 for k in range(8)] + [1]
            for v in frame:
                if i + bit >= n:
                    return
                if v:
                    d[i:i + bit] |= (1 << ch)
                else:
                    d[i:i + bit] &= ~np.uint8(1 << ch)
                i += bit
            i += bit
    uart(6, "help\r\n", n // 20)
    uart(7, "U-Boot 2019.07 (Jan 01 2022)\r\nDRAM: 64 MiB\r\n", n // 6)

    # SPI mode 0: CS low, 4 bytes out (9f 00 00 00), id back (ef 40 17)
    clk = max(2, rate // 1_000_000)
    i = n // 2
    d[i:i + 80 * clk] &= ~np.uint8(1 << 3)
    i += 4 * clk
    for out_b, in_b in ((0x9F, 0xFF), (0, 0xEF), (0, 0x40), (0, 0x17)):
        for k in range(7, -1, -1):
            if i + clk >= n:
                break
            mo, mi = (out_b >> k) & 1, (in_b >> k) & 1
            seg = slice(i, i + clk)
            d[seg] = (d[seg] & ~np.uint8(0b111)) | (mo << 1) | (mi << 2)
            d[i + clk // 2:i + clk] |= 1
            i += clk
    return d


def _fake_decode(proto, pins, baud):
    if proto == "uart":
        out = []
        if "tx" in pins:
            out += [("to target  115200 baud  6 bytes", True), ("help", False)]
        out += [("from target  115200 baud  44 bytes" if "tx" in pins
                 else "D%d  115200 baud  44 bytes" % pins.get("rx", 0), True),
                ("U-Boot 2019.07 (Jan 01 2022)", False), ("DRAM: 64 MiB", False)]
        return out
    if proto == "i2c":
        return [("W 50: 00 00", False), ("R 50: 4d 35 53 54 41 43 4b 21", False),
                ("W 3c nack", False)]
    if proto == "spi":
        return [("9f 00 00 00 > ff ef 40 17", False)]
    if proto == "jtag":
        return [("IDCODE: 0x4ba00477", False), ("TDO: 0x4ba00477", False)]
    return []


def _id_selftest():
    """The USB ID table -> (analyzer, driver, tigard) that detect() reports."""
    def dev(vp, prod=""):
        return ("/sys/x", vp[0], vp[1], prod)
    cases = [
        ([("1d50", "608c")], True, ("Bitmagic", "fx2lafw", False)),
        ([("0925", "3881")], True, ("Saleae clone", "fx2lafw", False)),
        ([("04b4", "8613")], True, ("FX2 (no eeprom)", "fx2lafw", False)),
        ([("0403", "6010")], True, ("Tigard", "ftdi-la", True)),
        ([("0403", "6014")], True, ("FT232H", "ftdi-la", False)),
        ([("0403", "6014")], False, (None, None, False)),
        ([("0403", "6010"), ("0925", "3881")], True, ("Saleae clone", "fx2lafw", True)),
        ([("0403", "6014"), ("1d50", "608c")], True, ("Bitmagic", "fx2lafw", False)),
        ([("1d6b", "0002")], True, (None, None, False)),
        ([], True, (None, None, False)),
    ]
    for ids, ftdi_la, want in cases:
        st = classify([dev(i) for i in ids], ftdi_la)
        got = (st.analyzer, st.driver, st.tigard)
        assert got == want, (ids, ftdi_la, got)
    for table in (FX2, FTDI):
        for (v, p), name in table.items():
            assert len(v) == len(p) == 4 and v == v.lower() and p == p.lower() and name, (v, p)
    print("id table ok")


# ------------------------------------------------------------------ CLI
def _cli(argv):
    cmd = argv[0] if argv else "detect"
    if cmd == "detect":
        st = detect()
        print("analyzer:", st.analyzer, "driver:", st.driver, "tigard on bus:", st.tigard,
              "fx2lafw firmware:", firmware_ok(), "profile:", default_profile(st))
        return 0 if st.present else 1
    if cmd == "capture":
        st = detect()
        if not st.present:
            print("no analyzer")
            return 1
        rate = int(float(argv[1])) if len(argv) > 1 else 4_000_000
        n = int(float(argv[2])) if len(argv) > 2 else 200_000
        cap = Capture(st.driver, rate, n).start()
        cap.join()
        print("ok" if cap.ok else "error: %s" % cap.error, cap.path)
        if cap.ok and np is not None:
            tr = load(cap.path)
            for ch in range(8):
                print("D%d" % ch, describe(tr, ch))
        return 0 if cap.ok else 1
    if cmd == "selftest":
        global FAKE
        FAKE = True
        _id_selftest()
        cap = Capture("fx2lafw", 4_000_000, 200_000, path=os.path.join(DATA, "selftest.sr")).start()
        cap.join()
        tr = load(cap.path)
        for ch in range(8):
            print("D%d" % ch, describe(tr, ch))
        b = guess_baud(channel_stats(tr, 7)["min_pulse"], tr.rate)
        print("baud guess on D7:", b)
        assert b == 115200, b
        os.remove(cap.path)
        # stop() before the worker starts sigrok is not lost
        early = Capture("fx2lafw", 4_000_000, 1000, path=os.path.join(DATA, "early.sr"))
        early.stop()
        FAKE = False
        early.start().join(5)
        assert early.done and early.error == "stopped" and early._proc is None, early.error
        FAKE = True
        print("ok")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv[1:]))
