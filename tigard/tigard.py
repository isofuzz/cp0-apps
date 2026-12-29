"""tigard: UI-free driver for the Tigard (FT2232H multi-protocol tool).

Port A (interface 0) is the UART header -> /dev/ttyUSB*, via ftdi_sio.
Port B (interface 1) is MPSSE, shared by the SPI, I2C, JTAG and CORTEX headers.
flashrom / openocd / pyftdi detach the kernel driver from port B themselves,
so nothing here needs root; the libsigrok/openocd udev rules give plugdev
access to 0403:6010 and dialout covers the tty.

    uart     Console (pyserial) + autobaud()
    spi      flash_probe() / flash_dump()          flashrom ft2232_spi, port B
    i2c      i2c_scan() / eeprom_dump()            pyftdi, port B
    jtag     jtag_scan()                           openocd interface/ftdi/tigard.cfg
    swd      swd_scan()                            openocd, SWD layout from the Tigard README

Mode switch: SPI and JTAG need JTAG/SPI, I2C and SWD need SWD/I2C. The voltage
switch sets the logic level (or VTGT = take it from the target).

Every call works on FAKE data under cp0.HEADLESS. Read-only by design: nothing
here writes a chip yet (see README "later").

CLI (over ssh):  python3 tigard.py detect | probe | dump | i2c | jtag | swd | autobaud | selftest
"""
import glob
import hashlib
import os
import re
import subprocess
import threading
import time

try:
    import cp0
    FAKE = cp0.HEADLESS
    _setting = cp0.setting
except ImportError:
    FAKE = os.environ.get("CP0_HEADLESS") == "1"

    def _setting(name, default=None):
        return os.environ.get("CP0_" + name, default)

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("CP0_TIGARD_DATA", os.path.join(HERE, "data"))
DUMPS = os.path.join(DATA, "dumps")
VIDPID = ("0403", "6010")

BAUDS = [115200, 57600, 38400, 19200, 9600, 230400, 460800, 921600,
         1500000, 74880, 4800, 2400]


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _stamp():
    return time.strftime("%Y%m%d-%H%M%S")


# ================================================================ detect
class Status:
    def __init__(self, present=False, product="", serial="", uart=None, sysfs=""):
        self.present = present
        self.product = product          # "Tigard V1.1" (or a plain FT2232H)
        self.serial = serial
        self.uart = uart                # /dev/ttyUSBn on port A, or None
        self.sysfs = sysfs

    @property
    def is_tigard(self):
        return "tigard" in self.product.lower()

    def summary(self):
        if not self.present:
            return "not plugged in"
        return self.product.lower() if self.product else "ft2232h"


def detect():
    if FAKE:
        return Status(True, "Tigard V1.1", "TG1A2B3C", "/dev/ttyUSB0")
    for d in glob.glob("/sys/bus/usb/devices/*"):
        if (_read(d + "/idVendor"), _read(d + "/idProduct")) != VIDPID:
            continue
        ttys = sorted(glob.glob(d + ":1.0/ttyUSB*"))
        uart = "/dev/" + os.path.basename(ttys[0]) if ttys else None
        return Status(True, _read(d + "/product"), _read(d + "/serial"), uart, d)
    return Status()


def bitmagic():
    """A Bitmagic (fx2lafw) on the bus? Used for the 'watch' toggle."""
    if FAKE:
        return True
    for d in glob.glob("/sys/bus/usb/devices/*"):
        if (_read(d + "/idVendor"), _read(d + "/idProduct")) in (
                ("1d50", "608c"), ("04b4", "8613")):
            return True
    return False


# ================================================================ uart
def printable_score(data):
    """0..1: how much a chunk looks like text. Wrong baud = garbage bytes."""
    if not data:
        return 0.0
    good = sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13))
    return good / float(len(data))


AUTOBAUD_ENOUGH = 48       # bytes that settle one baud
AUTOBAUD_SURE = 0.9        # printable share that ends the scan early


def autobaud(port, seconds=0.7, bauds=BAUDS, progress=None, cancel=None, longest=2.0):
    """Listen at each baud and score the bytes. The target must be talking
    (power-cycle it so it prints its boot log). Returns (best, [(baud, score, n)]).

    Timing: a boot log lasts a few seconds, so the scan must not spend it on
    wrong bauds. Each baud gets `seconds`, stretched up to `longest` while bytes
    are still arriving but fewer than AUTOBAUD_ENOUGH (a slow trickle at the
    right speed would otherwise score on a handful of bytes), and the scan stops
    at the first baud that reads as text (AUTOBAUD_SURE, ENOUGH bytes) instead
    of going through the rest while the log runs out."""
    if FAKE:
        res = []
        for b in bauds:
            if cancel and cancel.is_set():
                break
            if progress:
                progress(b)
            time.sleep(0.08)
            res.append((b, 0.97 if b == 115200 else 0.3, 180))
        return 115200, res
    import serial
    res = []
    for b in bauds:
        if cancel and cancel.is_set():
            break
        if progress:
            progress(b)
        try:
            with serial.Serial(port, b, timeout=0.05) as s:
                s.reset_input_buffer()
                buf = b""
                t0 = time.time()
                while True:
                    buf += s.read(512)
                    took = time.time() - t0
                    if took >= longest or (cancel and cancel.is_set()):
                        break
                    if took >= seconds and (not buf or len(buf) >= AUTOBAUD_ENOUGH):
                        break
        except (OSError, serial.SerialException):
            res.append((b, 0.0, 0))
            continue
        score = printable_score(buf)
        res.append((b, score, len(buf)))
        if score >= AUTOBAUD_SURE and len(buf) >= AUTOBAUD_ENOUGH:
            break
    talking = [r for r in res if r[2] >= 8]
    if not talking:
        return None, res
    best = max(talking, key=lambda r: (r[1], r[2]))
    return best[0], res


PARTIAL_MAX = 240          # chars: a stream with no line breaks is cut into lines this long


class Console:
    """Serial console on port A. poll() returns (new complete lines, partial).
    Everything received is also written raw to a log under data/. If the log
    can't be created or written (full card), logging stops and .log_error says
    why; the console keeps running."""

    def __init__(self, port, baud):
        self.port, self.baud = port, int(baud)
        self.error = None
        self.log_path = None
        self.rx = self.tx = 0
        self._ser = None
        self._log = None
        self.log_error = None
        self._partial = ""
        self._fake_t = 0.0
        self._fake_i = 0

    def open(self):
        self.log_path = os.path.join(DATA, "uart-%s-%d.log" % (_stamp(), self.baud))
        try:
            os.makedirs(DATA, exist_ok=True)
            self._log = open(self.log_path, "ab")
        except OSError as e:
            self._log = None
            self.log_error = "no log: %s" % (e.strerror or e)
            self.log_path = None
        if FAKE:
            self._fake_t = time.time()
            return True
        try:
            import serial
            self._ser = serial.Serial(self.port, self.baud, timeout=0)
            return True
        except Exception as e:                          # noqa: BLE001
            self.error = "%s: %s" % (type(e).__name__, e)
            return False

    def _read(self):
        if FAKE:
            out = b""
            while self._fake_i < len(_FAKE_BOOT) and \
                    time.time() - self._fake_t > 0.15 * self._fake_i:
                out += _FAKE_BOOT[self._fake_i] + b"\r\n"
                self._fake_i += 1
            return out
        try:
            return self._ser.read(4096) if self._ser else b""
        except OSError as e:
            self.error = str(e)
            return b""

    def poll(self):
        data = self._read()
        if not data:
            return [], self._partial
        self.rx += len(data)
        if self._log:
            try:
                self._log.write(data)
                self._log.flush()
            except OSError as e:                         # full card: stop logging, keep going
                self.log_error = "log stopped: %s" % (e.strerror or e)
                try:
                    self._log.close()
                except OSError:
                    pass
                self._log = None
        text = self._partial + data.decode("utf-8", "replace").replace("\r\n", "\n")
        text = text.replace("\r", "\n")
        parts = text.split("\n")
        self._partial = parts.pop()
        while len(self._partial) > PARTIAL_MAX:          # no line breaks: chunk it
            parts.append(self._partial[:PARTIAL_MAX])
            self._partial = self._partial[PARTIAL_MAX:]
        return [_clean(p) for p in parts], self._partial

    def send(self, s, eol="\r"):
        data = (s + eol).encode("utf-8", "replace")
        self.tx += len(data)
        if FAKE:
            return True
        try:
            self._ser.write(data)
            return True
        except Exception as e:                          # noqa: BLE001
            self.error = str(e)
            return False

    def send_raw(self, b):
        if FAKE or not self._ser:
            return
        try:
            self._ser.write(b)
        except Exception:                               # noqa: BLE001
            pass

    def close(self):
        for h in (self._ser, self._log):
            try:
                if h:
                    h.close()
            except Exception:                           # noqa: BLE001
                pass
        self._ser = self._log = None


def _clean(s):
    s = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", s)        # strip ANSI colours
    return "".join(c if c.isprintable() else "." for c in s)


# ================================================================ spi flash
MPSSE_HZ = 60_000_000      # FT2232H MPSSE base clock: SCK = 60 MHz / divisor
_WATCH_RATE = None         # the Bitmagic's sample rate while watch() records


def spi_divisor(watch_rate=None):
    """flashrom's ft2232_spi divisor (even, 2..). TIGARD_SPI_DIVISOR, default 4
    (15 MHz). While the Bitmagic records it is raised so SCK is at most a
    quarter of the sample rate (8 MS/s -> 30 -> 2 MHz): a clock sampled fewer
    than ~4 times a period cannot be decoded."""
    try:
        div = max(2, int(_setting("TIGARD_SPI_DIVISOR", "4")))
    except ValueError:
        div = 4
    if watch_rate:
        need = -(-MPSSE_HZ * 4 // int(watch_rate))          # ceil(60e6 / (rate / 4))
        div = max(div, need)
    return div + (div % 2)


def _prog():
    return "ft2232_spi:type=2232H,port=B,divisor=%d" % spi_divisor(_WATCH_RATE)


def _run(args, timeout, cancel=None, on_line=None):
    """Run a tool, return (rc, combined output). Kills it on cancel."""
    try:
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except FileNotFoundError:
        return 127, "%s is not installed" % args[0]
    out = []
    buf = b""

    def reader():
        nonlocal buf
        while True:
            ch = p.stdout.read(1)
            if not ch:
                break
            if ch in b"\r\n":
                if buf:
                    line = buf.decode("utf-8", "replace")
                    out.append(line)
                    if on_line:
                        on_line(line)
                buf = b""
            else:
                buf += ch
    t = threading.Thread(target=reader, daemon=True)
    t.start()
    end = time.time() + timeout
    while p.poll() is None:
        if (cancel and cancel.is_set()) or time.time() > end:
            p.terminate()
            try:
                p.wait(3)
            except subprocess.TimeoutExpired:
                p.kill()
            t.join(1)
            return -1, "\n".join(out + ["stopped" if cancel and cancel.is_set() else "timed out"])
        time.sleep(0.05)
    t.join(2)
    if buf:
        out.append(buf.decode("utf-8", "replace"))
    return p.returncode, "\n".join(out)


_CHIP = re.compile(r'Found (.+?) flash chip "(.+?)" \((\d+) kB, (\w+)\)')


def _flash_hint(out):
    low = out.lower()
    if "no eeprom/flash device found" in low:
        return ("no chip answered. Check: mode switch on JTAG/SPI, voltage "
                "switch matches the chip (most are 3.3 V), clip seated, pin 1 "
                "lined up. In-circuit, the board's own CPU may be holding the bus.")
    if "unable to open ftdi device" in low or "ftdi_usb_open" in low:
        return "can't open the Tigard (unplugged, or another tool has port B)"
    if "permission" in low:
        return "no USB permission (plugdev / udev rules)"
    if "multiple flash chip definitions" in low:
        return "several chip definitions match; pick one"
    return None


def flash_probe(cancel=None):
    """Identify the SPI flash. {ok, chips:[{vendor,name,kb,bus}], hint, raw}"""
    if FAKE:
        time.sleep(0.4)
        return {"ok": True, "chips": [{"vendor": "Winbond", "name": "W25Q64JV-.Q",
                                       "kb": 8192, "bus": "SPI"}],
                "hint": None, "raw": "fake"}
    rc, out = _run(["flashrom", "-p", _prog()], 90, cancel)
    chips = []
    for v, n, kb, bus in _CHIP.findall(out):
        if not any(c["name"] == n for c in chips):
            chips.append({"vendor": v, "name": n, "kb": int(kb), "bus": bus})
    return {"ok": bool(chips), "chips": chips, "hint": _flash_hint(out), "raw": out}


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 16), b""):
            h.update(blk)
    return h.hexdigest()


def flash_read(path, chip=None, progress=None, cancel=None):
    """One flashrom read to path. progress(pct or None, text)."""
    if FAKE:
        for i in range(0, 101, 10):
            if cancel and cancel.is_set():
                return {"ok": False, "error": "stopped"}
            if progress:
                progress(i, "reading")
            time.sleep(0.05)
        with open(path, "wb") as f:
            f.write(_fake_flash())
        return {"ok": True}
    args = ["flashrom", "-p", _prog(), "-r", path, "--progress"]
    if chip:
        args += ["-c", chip]

    def on_line(line):
        m = re.search(r"(\d{1,3})%", line)
        if progress:
            progress(int(m.group(1)) if m else None, line.strip()[:40])
    rc, out = _run(args, 1800, cancel, on_line)
    if rc != 0 or not os.path.exists(path):
        return {"ok": False, "error": _flash_hint(out) or (out.strip().splitlines() or ["read failed"])[-1]}
    return {"ok": True}


def flash_dump(chip, progress=None, cancel=None, verify=True):
    """Read the chip (twice when verify) into data/dumps/. Returns
    {ok, path, sha256, size, verified, warn, error}."""
    os.makedirs(DUMPS, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", chip["name"] if chip else "flash")
    base = os.path.join(DUMPS, "%s-%s" % (name, _stamp()))
    path = base + ".bin"
    passes = 2 if verify else 1

    def prog_n(n):
        def f(pct, text):
            if progress:
                total = None if pct is None else int((n * 100 + pct) / passes)
                progress(total, "read %d/%d  %s" % (n + 1, passes, text))
        return f
    r = flash_read(path, chip and chip["name"], prog_n(0), cancel)
    if not r["ok"]:
        return {"ok": False, "error": r["error"]}
    sha = _sha(path)
    verified = None
    if verify:
        p2 = base + ".verify"
        r2 = flash_read(p2, chip and chip["name"], prog_n(1), cancel)
        if not r2["ok"]:
            return {"ok": False, "error": r2["error"], "path": path}
        verified = _sha(p2) == sha
        if verified:
            os.remove(p2)
    size = os.path.getsize(path)
    warn = _blank_check(path)
    if verified is False:
        warn = "the two reads differ: reseat the clip, slow the clock (TIGARD_SPI_DIVISOR=8)"
    with open(base + ".txt", "w") as f:
        f.write("chip: %s %s\nsize: %d\nsha256: %s\nverified: %s\nread: %s\nprogrammer: %s\n" % (
            chip and chip["vendor"], chip and chip["name"], size, sha, verified,
            time.strftime("%Y-%m-%d %H:%M:%S"), _prog()))
    return {"ok": True, "path": path, "sha256": sha, "size": size,
            "verified": verified, "warn": warn}


def _blank_check(path):
    with open(path, "rb") as f:
        head = f.read(1 << 16)
    if head and head.count(b"\xff") == len(head):
        return "first 64 kB are all 0xFF: blank chip, or CIPO (MISO) not connected"
    if head and head.count(b"\x00") == len(head):
        return "first 64 kB are all 0x00: no power to the chip, or a stuck line"
    return None


def analyze(path, cancel=None):
    """Quick look inside a dump: binwalk signatures + interesting strings."""
    lines = []
    warn = _blank_check(path)
    if warn:
        lines.append(warn)
    if FAKE:
        return lines + ["0x0  uImage header, U-Boot 2019.07", "0x40000  LZMA compressed data",
                        "0x1A0000  Squashfs filesystem, little endian, v4.0",
                        "strings: root:$1$...:0:0 (shadow-like line)",
                        "strings: bootargs=console=ttyS0,115200"]
    rc, out = _run(["binwalk", path], 300, cancel)
    for ln in out.splitlines():
        m = re.match(r"^\s*(\d+)\s+0x([0-9A-Fa-f]+)\s+(.*)$", ln)
        if m:
            lines.append("0x%s  %s" % (m.group(2), m.group(3)[:120]))
    if len(lines) > 60:
        lines = lines[:60] + ["... (%d more)" % (len(lines) - 60)]
    try:
        r = subprocess.run(["strings", "-n", "8", path], capture_output=True,
                           text=True, timeout=120)
        pat = re.compile(r"(passw|root:|bootargs|console=|ssid|psk|key=|token|"
                         r"U-Boot \d|Linux version|BusyBox v|telnetd|dropbear)", re.I)
        hits = []
        for s in r.stdout.splitlines():
            if pat.search(s) and s not in hits:
                hits.append(s)
            if len(hits) >= 30:
                break
        lines += ["strings: " + h[:120] for h in hits]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return lines or ["nothing recognised"]


def dumps():
    """Saved dumps, newest first: [(path, size, mtime)]."""
    out = []
    for p in glob.glob(os.path.join(DUMPS, "*.bin")):
        try:
            s = os.stat(p)
            out.append((p, s.st_size, s.st_mtime))
        except OSError:
            pass
    return sorted(out, key=lambda t: -t[2])


# ================================================================ i2c
I2C_HINTS = {
    0x1D: "accel", 0x1E: "compass", 0x20: "gpio exp", 0x21: "gpio exp",
    0x23: "BH1750 light", 0x27: "lcd backpack", 0x29: "ToF / color",
    0x36: "fuel gauge", 0x38: "touch / aht", 0x3C: "OLED", 0x3D: "OLED",
    0x40: "INA / HTU", 0x44: "SHT3x", 0x48: "ADC / temp", 0x50: "EEPROM",
    0x51: "EEPROM / RTC", 0x52: "EEPROM", 0x53: "EEPROM", 0x54: "EEPROM",
    0x55: "EEPROM", 0x56: "EEPROM", 0x57: "EEPROM", 0x5A: "touch / IR temp",
    0x68: "RTC / IMU", 0x69: "IMU", 0x6A: "IMU", 0x6B: "IMU", 0x70: "mux",
    0x76: "BME/BMP", 0x77: "BME/BMP",
}

EEPROMS = [  # (name, bytes, address bytes)
    ("24c02", 256, 1), ("24c04", 512, 1), ("24c08", 1024, 1), ("24c16", 2048, 1),
    ("24c32", 4096, 2), ("24c64", 8192, 2), ("24c128", 16384, 2),
    ("24c256", 32768, 2), ("24c512", 65536, 2),
]


def _i2c_url():
    return _setting("TIGARD_FTDI_URL", "ftdi://ftdi:2232h/2")


def _i2c_ctrl():
    from pyftdi.i2c import I2cController
    c = I2cController()
    c.configure(_i2c_url(), frequency=float(_setting("TIGARD_I2C_HZ", "100000")))
    return c


def _i2c_err(e):
    s = "%s: %s" % (type(e).__name__, e)
    if "No module named" in s:
        return "pyftdi missing: pip install --user --break-system-packages pyftdi"
    if "not found" in s.lower() or "no usb device" in s.lower():
        return "can't open the Tigard's port B (unplugged, or busy)"
    return s


def i2c_scan():
    """{ok, found:[(addr, hint)], error}. Needs the mode switch on SWD/I2C and
    pull-ups on the bus (the target usually has them)."""
    if FAKE:
        time.sleep(0.3)
        return {"ok": True, "found": [(0x50, "EEPROM"), (0x68, "RTC / IMU")]}
    try:
        c = _i2c_ctrl()
    except Exception as e:                              # noqa: BLE001
        return {"ok": False, "error": _i2c_err(e)}
    found = []
    try:
        for a in range(0x08, 0x78):
            try:
                if c.poll(a):
                    found.append((a, I2C_HINTS.get(a, "")))
            except Exception:                           # noqa: BLE001
                pass
    finally:
        c.terminate()
    if len(found) > 40:
        return {"ok": False, "error": "every address answered: SDA stuck low? "
                "mode switch must be SWD/I2C"}
    return {"ok": True, "found": found}


def eeprom_dump(addr, kind, progress=None, cancel=None):
    """Read a 24Cxx EEPROM at addr into data/dumps/. kind = name from EEPROMS."""
    name, size, alen = next(e for e in EEPROMS if e[0] == kind)
    os.makedirs(DUMPS, exist_ok=True)
    path = os.path.join(DUMPS, "eeprom-%s-0x%02x-%s.bin" % (name, addr, _stamp()))
    if FAKE:
        data = (b"M5STACK!" + bytes(range(256)) * (size // 256 + 1))[:size]
        for i in range(0, 101, 20):
            if progress:
                progress(i, "reading")
            time.sleep(0.05)
    else:
        try:
            c = _i2c_ctrl()
        except Exception as e:                          # noqa: BLE001
            return {"ok": False, "error": _i2c_err(e)}
        data = bytearray()
        try:
            for off in range(0, size, 32):
                if cancel and cancel.is_set():
                    return {"ok": False, "error": "stopped"}
                if alen == 1:   # 24c04-16 carry the high address bits in the device address
                    port = c.get_port(addr | (off >> 8))
                    data += port.exchange(bytes([off & 0xFF]), 32)
                else:
                    port = c.get_port(addr)
                    data += port.exchange(bytes([off >> 8, off & 0xFF]), 32)
                if progress:
                    progress(int(100 * off / size), "0x%04x" % off)
        except Exception as e:                          # noqa: BLE001
            return {"ok": False, "error": _i2c_err(e)}
        finally:
            c.terminate()
    with open(path, "wb") as f:
        f.write(bytes(data))
    return {"ok": True, "path": path, "size": len(data), "sha256": _sha(path),
            "head": bytes(data[:64])}


# ================================================================ jtag / swd
def _openocd(cmds, st=None, swd=False, timeout=25, cancel=None):
    args = ["openocd", "-f", "interface/ftdi/tigard.cfg"]
    st = st or detect()
    if st.product:                       # stock cfg pins "Tigard V1.1"; match this board
        args += ["-c", 'ftdi device_desc "%s"' % st.product]
    if swd:                              # SWD layout from the Tigard README
        args += ["-c", "ftdi layout_init 0x0028 0x002b",
                 "-c", "ftdi layout_signal SWD_EN -data 0"]
    speed = _setting("TIGARD_JTAG_KHZ", "1000")
    args += ["-c", "transport select %s" % ("swd" if swd else "jtag"),
             "-c", "adapter speed %s" % speed]
    for c in cmds:
        args += ["-c", c]
    return _run(args, timeout, cancel)


_TAP = re.compile(r"tap/device found: (0x[0-9a-fA-F]+) \(mfg: (0x[0-9a-fA-F]+) \(([^)]*)\), "
                  r"part: (0x[0-9a-fA-F]+), ver: (0x[0-9a-fA-F]+)\)")


def _ocd_hint(out):
    low = out.lower()
    if "all zeroes" in low or "all ones" in low:
        return ("scan chain reads all %s: no target answering. Check the mode "
                "switch (JTAG/SPI), voltage/VTGT, GND, and that the target is "
                "powered." % ("zeroes" if "all zeroes" in low else "ones"))
    if "unable to open ftdi device" in low or "no device found" in low:
        return "openocd can't open the Tigard (unplugged, busy, or USB permission)"
    if "error connecting dp" in low or "failed to read" in low:
        return ("no SWD reply. Mode switch on SWD/I2C, SWDIO/SWCLK/GND wired, "
                "target powered; some chips need reset held (srst).")
    return None


def jtag_scan(cancel=None):
    """Autoprobe the JTAG chain. {ok, taps:[{idcode, mfg, part, ver}], hint}"""
    if FAKE:
        time.sleep(0.5)
        return {"ok": True, "taps": [
            {"idcode": "0x4ba00477", "mfg": "ARM Ltd", "part": "0xba00", "ver": "0x4"},
            {"idcode": "0x06413041", "mfg": "STMicroelectronics", "part": "0x6413", "ver": "0x0"}],
            "hint": None, "raw": "fake"}
    rc, out = _openocd(["init", "shutdown"], cancel=cancel)
    taps = [{"idcode": i, "mfg": n or m, "part": p, "ver": v}
            for i, m, n, p, v in _TAP.findall(out)]
    return {"ok": bool(taps), "taps": taps, "hint": None if taps else _ocd_hint(out), "raw": out}


_JEP = {0x23B: "ARM", 0x020: "STMicro", 0x244: "Nordic", 0x015: "NXP",
        0x00E: "Freescale", 0x017: "TI", 0x01F: "Atmel/Microchip", 0x041: "Infineon"}


def swd_scan(cancel=None):
    """Read the SWD DPIDR and the DAP info. {ok, dpidr, designer, info:[...], hint}"""
    if FAKE:
        time.sleep(0.5)
        return {"ok": True, "dpidr": "0x2ba01477", "designer": "ARM",
                "info": ["AP # 0x0  MEM-AP AHB3", "ROM table: Cortex-M4 SCS, DWT, FPB, ITM"],
                "hint": None, "raw": "fake"}
    rc, out = _openocd(["swd newdap tgt cpu -enable",
                        "dap create tgt.dap -chain-position tgt.cpu",
                        "init", "tgt.dap info", "shutdown"], swd=True, cancel=cancel)
    m = re.search(r"SWD DPIDR (0x[0-9a-fA-F]+)", out)
    if not m:
        return {"ok": False, "hint": _ocd_hint(out) or "no SWD DPIDR read", "raw": out}
    dpidr = int(m.group(1), 16)
    designer = _JEP.get((dpidr >> 1) & 0x7FF, "jep106 0x%03x" % ((dpidr >> 1) & 0x7FF))
    info = []
    for ln in out.splitlines():
        ln = re.sub(r"^(Info|Warn|Error)\s*:\s*", "", ln).strip()
        if re.search(r"(Type is|AP ID|ROM table|Cortex|MEM-AP|Component|\[L\d+\])", ln):
            info.append(ln[:120])
    return {"ok": True, "dpidr": m.group(1), "designer": designer, "info": info[:30],
            "hint": None, "raw": out}


# ================================================================ watch (Bitmagic)
WATCH_TRIGGER = {          # LA-header channel + edge that marks the start of traffic
    "spi": (3, "f"),       # CS falls
    "i2c": (0, "f"),       # SCL starts clocking
    "jtag": (0, "r"),      # TCK
    "swd": (0, "r"),       # SWCLK
}


def watch(tag, fn, rate=None, samples=None):
    """Run fn() while the Bitmagic (on Tigard's LA header) records. Armed on
    the first clock/CS edge of that protocol so tool start-up time doesn't
    eat the window. The capture lands in the logic app's data/ so it opens
    there. Returns (fn result, capture path or None, error or None)."""
    import importlib
    import sys
    la_dir = os.path.normpath(os.path.join(HERE, "..", "logic"))
    if la_dir not in sys.path:
        sys.path.insert(0, la_dir)
    try:
        la = importlib.import_module("la")
    except ImportError:
        return fn(), None, "logic app not installed"
    st = la.detect()
    if st.driver != "fx2lafw":
        return fn(), None, "no Bitmagic"
    rate = int(rate or _setting("TIGARD_WATCH_RATE", 8_000_000))
    samples = int(samples or _setting("TIGARD_WATCH_SAMPLES", 4_000_000))
    cap = la.Capture("fx2lafw", rate, samples, trigger=WATCH_TRIGGER.get(tag),
                     tag="tigard-" + tag).start()
    time.sleep(0.8 if not FAKE else 0.05)               # let sigrok arm before we talk
    global _WATCH_RATE
    _WATCH_RATE = rate                                  # flashrom slows SCK to match
    try:
        result = fn()
    finally:
        _WATCH_RATE = None
        cap.join(samples / float(rate) + 3)
        cap.stop()                                      # trigger never seen -> give up
        cap.join(3)
    err = cap.error
    if err == "stopped":
        err = "no %s traffic seen on the LA header" % tag
    return result, (cap.path if cap.ok else None), err


# ================================================================ wiring
WIRING = {
    "uart": ("UART header (1x9): 1 VTGT, 2 GND, 3 TX, 4 RX, 5 RTS, 6 CTS.\n"
             "Wire GND to GND, Tigard TX to target RX, Tigard RX to target TX.\n"
             "Voltage switch: the target's logic level (often 3.3 V). Leave VTGT "
             "unconnected unless Tigard should power the target.\n"
             "Mode switch: doesn't matter for UART."),
    "spi": ("Mode switch: JTAG/SPI.\nSPI header (2x4, laid out like the chip): "
            "1 CS, 2 VTGT, 3 CIPO, 4 EN, 5 WP, 6 SCK, 7 GND, 8 COPI.\n"
            "Header pin = chip pin for a SOIC-8 flash: clip on with pin 1 on the dot.\n"
            "Voltage: 3.3 V for most flash, 1.8 V for 25xx...1.8 parts (check). "
            "In-circuit: if powering from VTGT the whole board may back-power; "
            "holding the board's CPU in reset helps."),
    "i2c": ("Mode switch: SWD/I2C (ties DO+DI into SDA).\nQwiic header (JST SH): "
            "1 GND, 2 VCC, 3 SDA, 4 SCL. Or the SPI header: SCK = SCL, COPI = SDA.\n"
            "Tigard has only weak 100k pull-ups: the bus needs its own (the target "
            "usually has them). Controller only, no clock stretching."),
    "jtag": ("Mode switch: JTAG/SPI.\nJTAG header (1x8): 1 VTGT, 2 GND, 3 TCK, "
             "4 TDI, 5 TDO, 6 TMS, 7 TRST, 8 SRST.\nCORTEX (2x5 1.27 mm) also "
             "works: standard ARM 10-pin.\nVoltage: VTGT if the target supplies "
             "its own reference, else its logic level."),
    "swd": ("Mode switch: SWD/I2C.\nCORTEX header (2x5 1.27 mm): 1 VTGT, 2 SWDIO, "
            "3 GND, 4 SWCLK, 10 nRESET. Or the JTAG header: TCK = SWCLK, "
            "TDI/TDO = SWDIO.\nSome chips only answer with reset held, or after a "
            "power cycle if debug was disabled."),
    "bitmagic": ("Plug the Bitmagic into Tigard's 2x7 LA header (1.27 mm). It "
                 "sees: D0 TCK/SCK/SCL, D1 TDI/COPI/SDA, D2 TDO/CIPO, D3 TMS/CS, "
                 "D4 TRST, D5 SRST, D6 Tigard TX, D7 Tigard RX.\nTurn 'watch' on "
                 "here and every probe/scan is recorded; open it in the logic app."),
}


# ================================================================ FAKE
_FAKE_BOOT = [
    b"", b"U-Boot 2019.07 (Jan 01 2022 - 00:00:00 +0000)", b"",
    b"CPU:   MediaTek MT7628 @ 580 MHz", b"DRAM:  64 MiB",
    b"SF: Detected w25q64 with page size 256 Bytes, erase size 4 KiB, total 8 MiB",
    b"Hit any key to stop autoboot:  1", b"## Booting kernel from Legacy Image at bc050000 ...",
    b"[    0.000000] Linux version 4.14.180 (builder@buildhost) (gcc version 8.4.0)",
    b"[    0.000000] Kernel command line: console=ttyS0,115200 rootfstype=squashfs",
    b"[    2.130000] VFS: Mounted root (squashfs filesystem) readonly on device 31:3.",
    b"BusyBox v1.30.1 () built-in shell (ash)", b"",
    b"Please press Enter to activate this console.",
]


def _fake_flash():
    blob = bytearray(b"\xff" * (1 << 16))
    blob[0:32] = b"'\x05\x19V U-Boot 2019.07 image\x00\x00"
    blob[0x1000:0x1040] = b"bootargs=console=ttyS0,115200 root=/dev/mtdblock3\x00".ljust(64, b"\x00")
    return bytes(blob)


# ================================================================ CLI
def _cli(argv):
    cmd = argv[0] if argv else "detect"
    st = detect()
    if cmd == "detect":
        print("present:", st.present, "product:", st.product, "serial:", st.serial,
              "uart:", st.uart, "bitmagic:", bitmagic())
        return 0 if st.present else 1
    if cmd == "probe":
        r = flash_probe()
        print(r["chips"] or r["hint"] or r["raw"][-400:])
        return 0 if r["ok"] else 1
    if cmd == "dump":
        r = flash_probe()
        if not r["ok"]:
            print(r["hint"])
            return 1
        d = flash_dump(r["chips"][0], progress=lambda p, t: print("\r%s %s" % (p, t), end=""))
        print()
        print(d)
        return 0 if d["ok"] else 1
    if cmd == "i2c":
        print(i2c_scan())
        return 0
    if cmd == "jtag":
        r = jtag_scan()
        print(r["taps"] or r["hint"] or r["raw"][-600:])
        return 0 if r["ok"] else 1
    if cmd == "swd":
        r = swd_scan()
        print(r if r["ok"] else (r["hint"], r["raw"][-600:]))
        return 0 if r["ok"] else 1
    if cmd == "autobaud":
        print(autobaud(argv[1] if len(argv) > 1 else st.uart))
        return 0
    if cmd == "selftest":
        global FAKE
        FAKE = True
        assert detect().present
        assert flash_probe()["chips"][0]["kb"] == 8192
        d = flash_dump(flash_probe()["chips"][0])
        assert d["ok"] and d["verified"], d
        print("dump", d["path"], d["sha256"][:12])
        print("\n".join(analyze(d["path"])))
        assert autobaud("/dev/null")[0] == 115200
        assert spi_divisor() == 4 and spi_divisor(8_000_000) == 30, spi_divisor(8_000_000)
        assert spi_divisor(24_000_000) == 10                 # 6 MHz at 24 MS/s
        assert i2c_scan()["found"]
        assert jtag_scan()["taps"]
        assert swd_scan()["dpidr"]
        e = eeprom_dump(0x50, "24c02")
        assert e["size"] == 256
        for p in (d["path"], d["path"][:-4] + ".txt", e["path"]):
            os.remove(p)
        c = Console("/dev/null", 115200)
        c.open()
        time.sleep(0.5)
        print(c.poll())
        c.close()
        os.remove(c.log_path)
        print("ok")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv[1:]))
