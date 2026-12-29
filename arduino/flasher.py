#!/usr/bin/env python3
"""ESP32 / ESP8266 firmware flashing over USB serial, with no UI code.

Detects the chip on a serial port, lists .bin files and writes one. The work is
done by running esptool as a subprocess (`python3 -m esptool ...`); it is never
imported and may not be installed. When it is missing, esptool_available() is
False and every real operation returns an "install esptool" error.

main.py (the GUI) and cli.py (the JSON CLI) both import this module.

FAKE mode: headless without CP0_REAL there is no real serial port, so detect()
returns a sample chip (ESP32-S3, 8MB) and erase/write/verify simulate progress.
The CLI sets CP0_REAL=1 so that on the device it talks to the real chip even
though it runs headless. CP0_FAKE=1 forces the sample anywhere.

Flash offsets: a merged image goes at 0x0; a bare ESP32 application image goes
at 0x10000, above the bootloader and partition table. The UI offers both.
"""
import glob
import os
import re
import subprocess
import sys

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = True

# esptool is invoked as a subprocess of this same interpreter, never imported.
ESPTOOL = [sys.executable, "-m", "esptool"]
BAUD = os.environ.get("CP0_FLASH_BAUD", "460800")
FIRMWARE_DIR = os.path.expanduser(os.environ.get("CP0_FIRMWARE_DIR", "~/firmware"))
PORT_GLOBS = ("/dev/ttyACM*", "/dev/ttyUSB*")

# Offsets offered in the UI: (label, offset-int).
OFFSETS = [("0x10000  app image", 0x10000), ("0x0  full image", 0x0)]

# Operations that destroy flash contents. The CLI requires --yes for these and
# the GUI asks for confirmation.
DESTRUCTIVE = ("erase", "flash")

# Sample chip reported in FAKE mode so every screen can be previewed.
_FAKE_INFO = {
    "chip": "ESP32-S3",
    "revision": "v0.2",
    "features": "WiFi, BLE",
    "mac": "7c:df:a1:00:11:22",
    "flash_size": "8MB",
    "crystal": "40MHz",
}
_FAKE_PORTS = ["/dev/ttyACM0", "/dev/ttyUSB0"]


# ---------------------------------------------------------------- fake gate
def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()


def esptool_available():
    """True if `python3 -m esptool` can run (the module resolves)."""
    if FAKE:
        return True
    try:
        import importlib.util
        return importlib.util.find_spec("esptool") is not None
    except Exception:  # noqa: BLE001
        return False


ESPTOOL_HINT = ("esptool not installed. run: pip install esptool "
                "(or: sudo apt-get install -y esptool)")


# ---------------------------------------------------------------- ports
def is_serial_port(path):
    """True for a USB serial device path (ttyACM* / ttyUSB*)."""
    base = os.path.basename(path)
    return base.startswith("ttyACM") or base.startswith("ttyUSB")


def list_ports():
    """Serial ports an ESP might be on, sorted. FAKE returns a sample pair."""
    if FAKE:
        return list(_FAKE_PORTS)
    found = []
    for pat in PORT_GLOBS:
        found.extend(glob.glob(pat))
    return sorted(p for p in set(found) if is_serial_port(p))


# ---------------------------------------------------------------- esptool runner
def _run(args, timeout=60):
    """Run esptool once, capture text. Returns (rc, stdout, stderr). rc 127 means
    esptool is missing; never raises."""
    try:
        r = subprocess.run(ESPTOOL + args, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except FileNotFoundError:
        return 127, "", "python/esptool not found"
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)[:120]


# ---------------------------------------------------------------- parsing
def parse_info(text):
    """Parse `esptool flash_id` output into a chip-info dict. Missing fields
    are None."""
    info = {"chip": None, "revision": None, "features": None,
            "mac": None, "flash_size": None, "crystal": None}
    for raw in text.splitlines():
        ln = raw.strip()
        if ln.startswith("Chip is ") or ln.startswith("Chip type:"):
            rest = ln.split(":", 1)[1].strip() if ln.startswith("Chip type:") else ln[len("Chip is "):]
            m = re.search(r"\(revision\s+([^)]+)\)", rest)
            if m:
                info["revision"] = m.group(1).strip()
            # chip type is the leading token(s) before the first "(" / "revision"
            info["chip"] = re.split(r"\s*\(", rest, 1)[0].strip()
        elif ln.startswith("Features:"):
            info["features"] = ln.split(":", 1)[1].strip()
        elif ln.startswith("MAC:"):
            info["mac"] = ln.split(":", 1)[1].strip()
        elif "Detected flash size:" in ln or ln.startswith("Flash size:"):
            info["flash_size"] = ln.split(":", 1)[1].strip()
        elif ln.startswith("Crystal is"):
            info["crystal"] = ln[len("Crystal is"):].strip()
    return info


def info_summary(info):
    """One-line readout like 'ESP32-S3, 8MB' (chip + flash). '' if unknown."""
    parts = [p for p in (info.get("chip"), info.get("flash_size")) if p]
    return ", ".join(parts)


def _progress_pct(line):
    """Pull a percentage out of an esptool 'Writing at ... (NN %)' line, or None."""
    m = re.search(r"(\d+)(?:\.\d+)?\s*%", line)     # v4 "(12 %)", v5 "12.5%"
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- detect
def detect(port):
    """Identify the chip on `port`. Returns a dict:
    {ok, port, chip, revision, features, mac, flash_size, crystal, summary, error}."""
    if FAKE:
        d = dict(_FAKE_INFO)
        d.update(ok=True, port=port, error=None)
        d["summary"] = info_summary(d)
        return d
    if not esptool_available():
        return {"ok": False, "port": port, "error": ESPTOOL_HINT}
    rc, out, err = _run(["--port", port, "flash_id"], timeout=30)
    if rc == 127:
        return {"ok": False, "port": port, "error": ESPTOOL_HINT}
    info = parse_info(out)
    info["port"] = port
    info["summary"] = info_summary(info)
    if rc != 0 or not info.get("chip"):
        info["ok"] = False
        info["error"] = (err.strip().splitlines()[-1] if err.strip()
                         else "no chip detected on %s" % port)
    else:
        info["ok"] = True
        info["error"] = None
    return info


# ---------------------------------------------------------------- destructive ops
def needs_confirm(op):
    """True if `op` destroys flash and so must be confirmed (--yes / GUI step)."""
    return op in DESTRUCTIVE


def _simulate(progress, label):
    """Simulated progress for erase/write in FAKE mode."""
    import time
    for pct in range(0, 101, 10):
        if progress:
            progress(pct, "%s %d%%" % (label, pct))
        time.sleep(0.02)


def erase_flash(port, progress=None):
    """Erase the whole flash. Returns {ok, error}."""
    if FAKE:
        _simulate(progress, "erasing")
        return {"ok": True, "error": None}
    if not esptool_available():
        return {"ok": False, "error": ESPTOOL_HINT}
    if progress:
        progress(0, "erasing...")
    rc, out, err = _run(["--port", port, "--baud", BAUD, "erase_flash"], timeout=120)
    if progress:
        progress(100, "erased" if rc == 0 else "failed")
    if rc == 127:
        return {"ok": False, "error": ESPTOOL_HINT}
    return {"ok": rc == 0, "error": None if rc == 0 else _last_err(err, out)}


def write_flash(port, bin_path, offset=0x0, progress=None):
    """Write `bin_path` at `offset`. `progress(pct, msg)` is called as it goes.
    Returns {ok, bytes, offset, error}."""
    try:
        size = os.path.getsize(bin_path)
    except OSError:
        size = None
    if FAKE:
        _simulate(progress, "writing")
        return {"ok": True, "bytes": size, "offset": offset, "error": None}
    if not esptool_available():
        return {"ok": False, "bytes": size, "offset": offset, "error": ESPTOOL_HINT}
    if not os.path.isfile(bin_path):
        return {"ok": False, "bytes": None, "offset": offset,
                "error": "no such firmware: %s" % bin_path}
    args = ["--port", port, "--baud", BAUD, "write_flash", hex(offset), bin_path]
    rc, tail = _stream(args, progress, timeout=300)
    if rc == 127:
        return {"ok": False, "bytes": size, "offset": offset, "error": ESPTOOL_HINT}
    return {"ok": rc == 0, "bytes": size, "offset": offset,
            "error": None if rc == 0 else tail}


def verify_flash(port, bin_path, offset=0x0):
    """Read-back check: does flash at `offset` match `bin_path`? {ok, error}."""
    if FAKE:
        return {"ok": True, "error": None}
    if not esptool_available():
        return {"ok": False, "error": ESPTOOL_HINT}
    rc, out, err = _run(["--port", port, "--baud", BAUD, "verify_flash",
                         hex(offset), bin_path], timeout=180)
    if rc == 127:
        return {"ok": False, "error": ESPTOOL_HINT}
    return {"ok": rc == 0, "error": None if rc == 0 else _last_err(err, out)}


def _stream(args, progress, timeout=300):
    """Run esptool, streaming stdout; call progress(pct,msg) on each % line.
    Returns (rc, last_nonempty_line). The deadline holds even when esptool goes
    silent: output is polled with select, and the child is always reaped."""
    import select
    import time
    try:
        p = subprocess.Popen(ESPTOOL + args, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT)
    except FileNotFoundError:
        return 127, "python/esptool not found"
    deadline = time.time() + timeout
    fd = p.stdout.fileno()
    buf, last = b"", ""

    def line_out(raw):
        nonlocal last
        line = raw.decode("utf-8", "replace").rstrip()
        if line:
            last = line
        pct = _progress_pct(line)
        if pct is not None and progress:
            progress(pct, line)

    def kill():
        p.kill()
        p.wait()
        p.stdout.close()
        return 124, "timeout"

    while True:
        left = deadline - time.time()
        if left <= 0:
            return kill()
        ready, _, _ = select.select([fd], [], [], min(left, 1.0))
        if not ready:
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            break                                       # EOF: esptool closed its output
        buf += chunk
        parts = re.split(rb"[\r\n]", buf)               # esptool redraws progress with \r
        buf = parts.pop()
        for raw in parts:
            line_out(raw)
    if buf:
        line_out(buf)
    try:
        p.wait(timeout=max(1.0, deadline - time.time()))
    except subprocess.TimeoutExpired:
        return kill()
    p.stdout.close()
    if progress and p.returncode == 0:
        progress(100, "done")
    return p.returncode, last


def _last_err(err, out=""):
    for blob in (err, out):
        lines = [ln for ln in (blob or "").splitlines() if ln.strip()]
        if lines:
            return lines[-1].strip()
    return "failed"


# ---------------------------------------------------------------- firmware files
def list_firmware():
    """.bin files in FIRMWARE_DIR as [{name, path, size}], sorted by name.
    In FAKE mode a sample entry is added when the folder is empty."""
    out = []
    try:
        for name in sorted(os.listdir(FIRMWARE_DIR)):
            if name.endswith(".bin"):
                path = os.path.join(FIRMWARE_DIR, name)
                try:
                    out.append({"name": name, "path": path, "size": os.path.getsize(path)})
                except OSError:
                    pass
    except OSError:
        pass
    if not out and FAKE:
        out = [{"name": "firmware.bin", "path": os.path.join(FIRMWARE_DIR, "firmware.bin"),
                "size": 983040}]
    return out


def human_size(n):
    if n is None:
        return "--"
    n = float(n)
    for u in ("B", "K", "M"):
        if n < 1024 or u == "M":
            return ("%d%s" % (int(n), u)) if u == "B" else ("%.1f%s" % (n, u))
        n /= 1024.0


# ---------------------------------------------------------------- selftest
def _selftest():
    """Headless assertions: port parsing, chip-info shaping, the confirm gate."""
    # --- port parsing / filtering
    assert is_serial_port("/dev/ttyACM0")
    assert is_serial_port("/dev/ttyUSB1")
    assert not is_serial_port("/dev/tty")
    assert not is_serial_port("/dev/ttyS0")
    assert not is_serial_port("/dev/random")

    # --- chip-info shaping from real esptool flash_id output
    sample = (
        "esptool.py v4.7.0\n"
        "Serial port /dev/ttyACM0\n"
        "Connecting....\n"
        "Chip is ESP32-S3 (QFN56) (revision v0.2)\n"
        "Features: WiFi, BLE\n"
        "Crystal is 40MHz\n"
        "MAC: 7c:df:a1:00:11:22\n"
        "Manufacturer: 20\n"
        "Device: 4016\n"
        "Detected flash size: 8MB\n"
        "Hard resetting via RTS pin...\n"
    )
    info = parse_info(sample)
    assert info["chip"] == "ESP32-S3", info["chip"]
    assert info["revision"] == "v0.2", info["revision"]
    assert info["mac"] == "7c:df:a1:00:11:22", info["mac"]
    assert info["flash_size"] == "8MB", info["flash_size"]
    assert info["features"] == "WiFi, BLE", info["features"]
    assert info_summary(info) == "ESP32-S3, 8MB", info_summary(info)
    # a plain ESP32 (no parenthetical) still parses the chip name cleanly
    info2 = parse_info("Chip is ESP32-D0WD-V3 (revision v3.1)\nDetected flash size: 4MB\n")
    assert info2["chip"] == "ESP32-D0WD-V3", info2["chip"]
    # empty / unknown output degrades to None, not a crash
    assert parse_info("")["chip"] is None
    assert info_summary({"chip": None, "flash_size": None}) == ""

    # --- progress line parsing
    assert _progress_pct("Writing at 0x00010000... (12 %)") == 12
    assert _progress_pct("Writing at 0x0001c000... (100 %)") == 100
    assert _progress_pct("Compressed 983040 bytes") is None

    # --- the confirm gate: destructive ops require confirmation
    assert needs_confirm("erase")
    assert needs_confirm("flash")
    assert not needs_confirm("info")
    assert not needs_confirm("ports")

    # --- offsets are sane (app above bootloader, full image at zero)
    labels = dict((lbl, off) for lbl, off in OFFSETS)
    assert 0x10000 in labels.values() and 0x0 in labels.values()

    # --- the esptool runner: progress parsed across \r redraws, and a silent
    # child is killed at the deadline instead of hanging on readline()
    global ESPTOOL
    import time
    saved = ESPTOOL
    try:
        ESPTOOL = [sys.executable, "-c", "import sys; sys.stdout.write("
                   "'Writing (10 %)\\rWriting (100 %)\\ndone\\n')"]
        seen = []
        rc, last = _stream([], lambda pct, msg: seen.append(pct), timeout=20)
        assert rc == 0 and 10 in seen and last == "done", (rc, seen, last)
        ESPTOOL = [sys.executable, "-c", "import time; print('Writing (5 %)', flush=True); time.sleep(30)"]
        t0 = time.time()
        rc, last = _stream([], None, timeout=1.5)
        assert rc == 124 and time.time() - t0 < 6, (rc, last)
    finally:
        ESPTOOL = saved

    # --- FAKE detect shapes a plausible chip end-to-end
    os.environ["CP0_FAKE"] = "1"
    import importlib
    import flasher as self_mod  # noqa
    importlib.reload(self_mod)
    d = self_mod.detect("/dev/ttyACM0")
    assert d["ok"] and d["summary"] == "ESP32-S3, 8MB", d
    assert self_mod.list_ports(), "fake ports empty"
    assert self_mod.needs_confirm("flash")

    print("flasher selftest: OK")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    _sdk = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                         "..", "sdk", "python"))
    if os.path.isdir(_sdk):
        sys.path.insert(0, _sdk)
    sys.exit(_selftest())
