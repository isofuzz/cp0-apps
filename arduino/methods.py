"""methods: put a built artifact onto a plugged-in board. UI-free.

    flash(device, path, fmt, fqbn=None, offset=0, progress=None)
        fmt "bin" -> esptool write-flash on device.port (flasher.py)
        fmt "uf2" -> get the board into its UF2 bootloader (1200-baud touch on
                     its serial port, or picotool for an RP2040), wait for the
                     drive, copy the file with mtools. No mounting, no root:
                     udev gives plugdev the bootloader drive
                     (system/peripherals/flasher/61-cp0-uf2.rules).
        fmt "hex" -> avrdude on device.port, MCU/protocol from the fqbn.

Every call returns {"ok": bool, "error": str|None, "log": str} and reports
progress(pct|None, text). FAKE simulates.
"""
import os
import re
import shutil
import subprocess
import time

import boards
import flasher as esp

try:
    import cp0
    _setting = cp0.setting
except Exception:                                       # noqa: BLE001
    def _setting(name, default=None):
        return os.environ.get("CP0_" + name) or default

# fqbn -> (avrdude part, programmer, baud, needs 1200 touch)
AVR = {
    "arduino:avr:uno": ("atmega328p", "arduino", 115200, False),
    "arduino:avr:nano": ("atmega328p", "arduino", 115200, False),
    "arduino:avr:nano:cpu=atmega328old": ("atmega328p", "arduino", 57600, False),
    "arduino:avr:mega": ("atmega2560", "wiring", 115200, False),
    "arduino:avr:leonardo": ("atmega32u4", "avr109", 57600, True),
    "arduino:avr:micro": ("atmega32u4", "avr109", 57600, True),
}


def _p(progress, pct, text):
    if progress:
        progress(pct, text)


def _sim(progress, label):
    for pct in range(0, 101, 20):
        _p(progress, pct, "%s %d%%" % (label, pct))
        time.sleep(0.05)
    return {"ok": True, "error": None, "log": "simulated"}


def flash(device, path, fmt, fqbn=None, offset=0, progress=None):
    if not os.path.isfile(path) and not boards.fake():
        return {"ok": False, "error": "no such file: %s" % path, "log": ""}
    if fmt == "bin":
        if boards.fake():
            return _sim(progress, "esptool")
        if not device or not device.port:
            return {"ok": False, "error": "no serial port for this board", "log": ""}
        r = esp.write_flash(device.port, path, offset, progress)
        return {"ok": r["ok"], "error": r.get("error"), "log": r.get("error") or ""}
    if fmt == "uf2":
        return flash_uf2(device, path, fqbn, progress)
    if fmt == "hex":
        return flash_avr(device, path, fqbn, progress)
    return {"ok": False, "error": "don't know how to flash .%s" % fmt, "log": ""}


# ------------------------------------------------------------------ UF2
def touch_1200(port):
    """Open at 1200 baud and drop DTR: Arduino-style boards reboot into their
    bootloader. Harmless on boards that don't listen."""
    try:
        import serial
        s = serial.Serial(port, 1200)
        s.dtr = False
        time.sleep(0.1)
        s.close()
        return True
    except Exception:                                   # noqa: BLE001
        return False


def wait_drive(device, seconds=12, progress=None, before=()):
    """Wait for this board to come back as its UF2 drive. Returns
    (Device, None) or (None, why). Identity is the board's USB serial number or
    the USB port it sits on (boards.refind); a vendor or family match is not
    enough. A board we can't identify (a bare --port) is accepted only if
    exactly one new drive appears. Several candidates = stop, never guess."""
    end = time.time() + seconds
    ident = bool(device and (device.serial or device.sysfs))
    seen_many = []
    while time.time() < end:
        drives = [d for d in boards.detect() if d.drive]
        if ident:
            d = boards.refind(device, drives)
            if d:
                return d, None
            if device.serial and len([x for x in drives if x.serial == device.serial]) > 1:
                seen_many = [x for x in drives if x.serial == device.serial]
        else:
            new = [d for d in drives if d.drive not in before
                   and (not device or boards.compatible(d, device.family))]
            if len(new) == 1:
                return new[0], None
            if len(new) > 1:
                seen_many = new
        _p(progress, None, "waiting for the bootloader drive %ds" % (end - time.time()))
        time.sleep(0.5)
    if seen_many:
        return None, ("several bootloader drives (%s) and none is surely this board: unplug the "
                      "others and try again" % ", ".join(x.drive for x in seen_many))
    return None, None


def _fat_offset(dev):
    """Byte offset of the FAT volume: 0 for a bare FAT drive (most UF2
    bootloaders), else the first MBR partition."""
    with open(dev, "rb") as f:
        sec = f.read(512)
    if len(sec) < 512 or sec[510:512] != b"\x55\xaa":
        return 0
    if sec[0x36:0x39] == b"FAT" or sec[0x52:0x57] == b"FAT32":
        return 0
    lba = int.from_bytes(sec[0x1C6:0x1CA], "little")
    return lba * 512


def flash_uf2(device, path, fqbn=None, progress=None):
    if boards.fake():
        _p(progress, 10, "rebooting into bootloader")
        time.sleep(0.2)
        return _sim(progress, "copying uf2")
    if not shutil.which("mcopy"):
        return {"ok": False, "error": "mtools missing: sudo apt install mtools", "log": ""}
    d = device
    if not (d and d.drive):
        before = {x.drive for x in boards.detect() if x.drive}
        if d and d.port:
            _p(progress, 5, "rebooting %s into its bootloader" % d.name)
            touch_1200(d.port)
        elif d and d.family == "rp2040" and shutil.which("picotool"):
            subprocess.run(["picotool", "reboot", "-u", "-f"], capture_output=True, timeout=10)
        d, why = wait_drive(device, progress=progress, before=before)
        if why:
            return {"ok": False, "error": why, "log": ""}
        if not d:
            hint = ("double-tap the reset button" if (device and device.family in ("nrf52", "samd"))
                    else "hold BOOT and tap RESET (or replug holding BOOT)")
            return {"ok": False, "error": "no bootloader drive appeared: %s, then try again" % hint,
                    "log": ""}
    if not os.access(d.drive, os.R_OK | os.W_OK):
        return {"ok": False, "error": "no write access to %s (udev rule 61-cp0-uf2.rules)" % d.drive,
                "log": ""}
    try:
        off = _fat_offset(d.drive)
    except OSError as e:
        return {"ok": False, "error": "can't read %s: %s" % (d.drive, e), "log": ""}
    img = d.drive + ("@@%d" % off if off else "")
    _p(progress, 30, "copying to %s" % d.drive)
    r = subprocess.run(["mcopy", "-o", "-i", img, path, "::" + os.path.basename(path)],
                       capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, MTOOLS_SKIP_CHECK="1"))
    log = (r.stdout + r.stderr).strip()
    # The bootloader flashes and reboots as soon as the last block lands, so
    # mcopy may report an I/O error on the final sync: the drive goes away and
    # it worked. Any other failure is a failure, drive gone or not (an unplug
    # mid-copy also makes the drive disappear).
    for _ in range(20):
        if not os.path.exists(d.drive):
            break
        time.sleep(0.25)
    gone = not os.path.exists(d.drive)
    if r.returncode != 0:
        last = (log.splitlines() or ["mcopy failed"])[-1]
        if not gone or not _SYNC_ERR.search(log):
            return {"ok": False, "error": last + ("" if not gone else " (the drive went away mid-copy: "
                                                  "the board may not be flashed, try again)"), "log": log}
        _p(progress, 100, "copied, board rebooting (check it runs)")
        return {"ok": True, "error": None, "log": log, "uncertain": True,
                "warning": "the copy ended with '%s' as the board rebooted; that is normal for UF2, but "
                           "check the board runs" % last}
    _p(progress, 100, "flashed, board rebooting")
    return {"ok": True, "error": None, "log": log}


# what mcopy says when the bootloader reboots under its final write / sync
_SYNC_ERR = re.compile(r"input/output error|i/o error|no such device|fsync|fflush|short write", re.I)


# ------------------------------------------------------------------ AVR
def avr_params(fqbn):
    """(part, programmer, baud, touch) for an AVR fqbn: an exact entry, then the
    fqbn without its options, then the FLASHER_AVR_PARAMS setting. None if
    unknown (never a silent Uno guess)."""
    fqbn = fqbn or ""
    if fqbn in AVR:
        return AVR[fqbn]
    base = ":".join(fqbn.split(":")[:3])
    if base in AVR and fqbn.startswith(base + ":"):
        return AVR[base]
    raw = _setting("FLASHER_AVR_PARAMS", "") or ""
    bits = [b.strip() for b in raw.split(",")]
    if len(bits) >= 3 and bits[0] and bits[1] and bits[2].isdigit():
        touch = len(bits) > 3 and bits[3].lower() in ("1", "yes", "true", "touch")
        return bits[0], bits[1], int(bits[2]), touch
    return None


def flash_avr(device, path, fqbn=None, progress=None):
    if boards.fake():
        return _sim(progress, "avrdude")
    if not device or not device.port:
        return {"ok": False, "error": "no serial port for this board", "log": ""}
    params = avr_params(fqbn)
    if not params:
        return {"ok": False, "log": "", "error": (
            "unknown AVR board %r: pick a known one (%s) or set FLASHER_AVR_PARAMS=part,programmer,baud[,touch] "
            "(e.g. atmega328p,arduino,115200)" % (fqbn or "", ", ".join(sorted(AVR))))}
    part, prog, baud, touch = params
    port = device.port
    if touch:
        touch_1200(port)
        time.sleep(1.5)
        nd = boards.refind(device)
        port = nd.port if nd and nd.port else port
    args = ["avrdude", "-p", part, "-c", prog, "-P", port, "-b", str(baud), "-D",
            "-U", "flash:w:%s:i" % path]
    _p(progress, 10, "avrdude %s" % part)
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=180)
    except FileNotFoundError:
        return {"ok": False, "error": "avrdude missing", "log": ""}
    log = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        last = [ln for ln in log.splitlines() if ln.strip()]
        err = last[-1] if last else "avrdude failed"
        if "not in sync" in log and fqbn == "arduino:avr:nano":
            err += " (old Nano bootloader? pick board 'Nano (old bootloader)')"
        return {"ok": False, "error": err, "log": log}
    _p(progress, 100, "flashed")
    return {"ok": True, "error": None, "log": log}
