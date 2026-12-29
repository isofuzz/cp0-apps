"""boards: what's plugged in, and how to flash it. UI-free.

detect() walks USB in sysfs and returns a Device for every board that looks
flashable: its serial port (app running) and/or its UF2 drive (bootloader).
Known VID/PIDs give a name and a family. A plain USB-serial bridge (CP210x,
CH340, FTDI) gives family "serial", which could be an ESP32 or an AVR clone;
the project's board (fqbn) decides at flash time.

Families and how they flash (methods.py):
    esp32    esptool over the serial port          artifact .bin (merged, @0x0)
    rp2040   UF2 drive (BOOTSEL) or picotool         artifact .uf2
    nrf52    UF2 drive (double-tap reset)            artifact .uf2
    samd     UF2 drive (double-tap reset)            artifact .uf2
    avr      avrdude over the serial port            artifact .hex

FAKE (cp0.HEADLESS without CP0_REAL): one XIAO RP2040 on /dev/ttyACM0.
"""
import glob
import os
import sys

_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.append(_SDK)                   # serialdev from the repo if the SDK copy is older
import serialdev                            # noqa: E402  the one USB id table

try:
    import cp0
    _HEADLESS = bool(cp0.HEADLESS)
except Exception:                                       # noqa: BLE001
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return _HEADLESS and os.environ.get("CP0_REAL") != "1"


# (vid, pid or "*", name, family, mode)  mode: app | boot | "" (decide by drive)
# The USB id table lives in the SDK (serialdev.USB_IDS), shared with the apps
# that auto-detect GPS pucks and mesh nodes. Add a board there.
KNOWN = serialdev.flash_table()
# Things on the bus that are tools, not targets (plus GPS pucks / Geiger counters).
IGNORE = {("0403", "6010"), ("1d50", "608c"), ("04b4", "8613"), ("0e8d", "7612"),
          ("0fe6", "9900"), ("0bda", "2838"), ("0bda", "2832")} | serialdev.not_flash_targets()
IGNORE_VID = {"1d6b", "05e3"}                           # root hubs, the internal hub

# fqbn prefix -> family (what the build will produce / how to flash it)
FQBN_FAMILY = [("esp32:", "esp32"), ("esp8266:", "esp32"), ("rp2040:", "rp2040"),
               ("Seeeduino:nrf52", "nrf52"), ("adafruit:nrf52", "nrf52"),
               ("Seeeduino:samd", "samd"), ("adafruit:samd", "samd"),
               ("arduino:samd", "samd"), ("arduino:avr", "avr")]


def family_of_fqbn(fqbn):
    for pre, fam in FQBN_FAMILY:
        if (fqbn or "").startswith(pre):
            return fam
    return ""


# ---- the Cardputer's own USB mode (USB-SW slide switch, left side)
# Host: the CM0's USB feeds the internal hub (05e3:0610) -> USB-A, left USB-C,
# Ethernet. Slave: the hub is cut off and the right USB-C becomes a gadget port
# (badusb/adb), so no board can be seen. The switch isn't readable; its effect
# is, but only after a reboot (flipping it live changes nothing).
USB_HUB = ("05e3", "0610")
USB_MODE_HELP = {
    "slave": "USB switch is on Slave. Slide USB-SW (left side) to Host, then reboot.",
    "gadget": "USB switch is on Slave and plugged into a computer. Slide USB-SW to "
              "Host and reboot to flash boards.",
}


def usb_mode():
    """'host' | 'slave' (switch on Slave) | 'gadget' (Slave, cable to a PC)."""
    if fake():
        return os.environ.get("CP0_FAKE_USBMODE", "host")
    base = "/sys/bus/usb/devices"
    try:
        for d in os.listdir(base):
            if (_read(os.path.join(base, d, "idVendor")), _read(os.path.join(base, d, "idProduct"))) == USB_HUB:
                return "host"
    except OSError:
        pass
    try:
        for u in os.listdir("/sys/class/udc"):
            if _read(os.path.join("/sys/class/udc", u, "state")) == "configured":
                return "gadget"
    except OSError:
        pass
    return "slave"


# Plugged-in board -> the fqbn to start a project with. ESP32s all share
# Espressif's USB id, so those return None and the agent asks esptool (cp0-fw info).
GUESS_FQBN = {
    "XIAO RP2040": "rp2040:rp2040:seeed_xiao_rp2040",
    "XIAO nRF52840": "Seeeduino:nrf52:xiaonRF52840",
    "XIAO nRF52840 bootloader": "Seeeduino:nrf52:xiaonRF52840",
    "XIAO SAMD21": "Seeeduino:samd:seeed_XIAO_m0",
    "XIAO SAMD21 bootloader": "Seeeduino:samd:seeed_XIAO_m0",
    "Raspberry Pi Pico": "rp2040:rp2040:rpipico",
    "RP2040 bootloader": "rp2040:rp2040:rpipico",
    "RP2350 bootloader": "rp2040:rp2040:rpipico2",
    "Arduino": "arduino:avr:uno",
}


def guess_fqbn(dev):
    return GUESS_FQBN.get(dev.name) if dev else None


class Device:
    def __init__(self, vid, pid, name, family, mode, port=None, drive=None,
                 product="", serial="", sysfs=""):
        self.vid, self.pid = vid, pid
        self.name = name
        self.family = family
        self.mode = mode
        self.port = port            # /dev/ttyACM0 etc. (app running)
        self.drive = drive          # /dev/sda (UF2 bootloader drive)
        self.product = product
        self.serial = serial
        self.sysfs = sysfs

    @property
    def id(self):
        return "%s:%s" % (self.vid, self.pid)

    def short(self):
        bits = [self.name.lower()]
        if self.mode == "boot":
            bits.append("bootloader")
        return "  ".join(bits)

    def where(self):
        return self.port or self.drive or self.id

    def as_dict(self):
        return {"id": self.id, "name": self.name, "family": self.family,
                "mode": self.mode, "port": self.port, "drive": self.drive,
                "product": self.product, "serial": self.serial}

    def __repr__(self):
        return "Device(%s %s %s)" % (self.name, self.mode, self.where())


def _read(p):
    try:
        with open(p) as f:
            return f.read().strip()
    except OSError:
        return ""


def _lookup(vid, pid):
    for v, p, name, fam, mode in KNOWN:
        if v == vid and (p == pid or p == "*"):
            return name, fam, mode
    return None


def _drives():
    """{realpath of the USB device dir: /dev/sdX} for every USB disk."""
    out = {}
    for b in glob.glob("/sys/block/sd*"):
        real = os.path.realpath(b + "/device")
        out[real] = "/dev/" + os.path.basename(b)
    return out


def detect():
    """Every flashable-looking board on USB, best first (bootloader drives and
    known boards before bare serial bridges)."""
    if fake():
        return [Device("2886", "0042", "XIAO RP2040", "rp2040", "app",
                       port="/dev/ttyACM0", product="XIAO RP2040")]
    drives = _drives()
    out = []
    for d in glob.glob("/sys/bus/usb/devices/*"):
        base = os.path.basename(d)
        if ":" in base:
            continue
        vid, pid = _read(d + "/idVendor"), _read(d + "/idProduct")
        if not vid or vid in IGNORE_VID or (vid, pid) in IGNORE:
            continue
        hit = _lookup(vid, pid)
        ttys = sorted(glob.glob(d + ":*/tty/tty*") + glob.glob(d + ":*/ttyUSB*"))
        port = "/dev/" + os.path.basename(ttys[0]) if ttys else None
        real = os.path.realpath(d)
        drive = next((dev for path, dev in drives.items() if path.startswith(real + "/")), None)
        if not hit and not port:
            continue                                    # not a board we know, no serial
        name, fam, mode = hit or ("USB serial device", "serial", "app")
        if not mode:
            mode = "boot" if drive and not port else "app"
        if drive and not port:
            mode = "boot"
        product = _read(d + "/product")
        if hit and name in ("Seeed board", "Adafruit board", "nRF52840 board") and product:
            name = product
        out.append(Device(vid, pid, name, fam, mode, port, drive, product,
                          _read(d + "/serial"), d))
    rank = {"boot": 0, "app": 1}
    out.sort(key=lambda x: (x.family in ("serial", ""), rank.get(x.mode, 2), x.name))
    return out


def find(sysfs_or_serial=None):
    """The one board matching a sysfs path or USB serial number, or None.
    With no identity it returns the board only when exactly one is plugged in:
    a missing or ambiguous match is None, never some other board."""
    devs = detect()
    if not sysfs_or_serial:
        return devs[0] if len(devs) == 1 else None
    hits = [x for x in devs if sysfs_or_serial in (x.sysfs, x.serial)]
    return hits[0] if len(hits) == 1 else None


def refind(dev, devs=None):
    """The same physical board after it re-enumerated (bootloader <-> app).
    Identity, strongest first: its USB serial number, then the USB port it
    sits on (the sysfs path survives re-enumeration), then the serial port
    path for a board given only as --port. Ambiguous or missing -> None."""
    devs = detect() if devs is None else devs
    if dev is None:
        return devs[0] if len(devs) == 1 else None
    if dev.serial:
        hits = [x for x in devs if x.serial == dev.serial]
        if len(hits) > 1 and dev.sysfs:
            hits = [x for x in hits if x.sysfs == dev.sysfs]
        if len(hits) == 1:
            return hits[0]
        if hits:
            return None
    if dev.sysfs:
        hits = [x for x in devs if x.sysfs == dev.sysfs]
        if len(hits) == 1:
            return hits[0]
    if dev.port and not dev.serial and not dev.sysfs:
        hits = [x for x in devs if x.port == dev.port]
        if len(hits) == 1:
            return hits[0]
    return None


# A plain USB-serial bridge ("serial") can carry an ESP32 or an AVR clone; a
# board we only know by vendor ("") could be any native-USB family.
LOOSE_OK = {"serial": ("esp32", "avr"), "": ("esp32", "rp2040", "nrf52", "samd")}


def compatible(dev, family):
    """Could `dev` be a board of `family`? (no family = anything goes)"""
    if not family:
        return True
    return dev.family == family or family in LOOSE_OK.get(dev.family, ())


def by_port(port, family="", devs=None):
    """The detected Device on a serial port or UF2 drive path, else a bare
    Device for that port (so an explicit --port still works)."""
    devs = detect() if devs is None else devs
    for d in devs:
        if port in (d.port, d.drive):
            return d
    return Device("?", "?", port, family or "", "app", port=port)


def choose(family="", devs=None):
    """Pick the board to flash for a build of `family`. Returns (Device, None)
    or (None, error). Never guesses: an incompatible board is refused and
    several possible boards need an explicit --port."""
    devs = detect() if devs is None else devs
    if not devs:
        return None, None
    ok = [d for d in devs if compatible(d, family)]
    if not ok:
        return None, "the plugged-in board%s (%s) can't take a %s build" % (
            "s" if len(devs) > 1 else "", ", ".join("%s on %s" % (d.name, d.where()) for d in devs), family)
    if len(ok) > 1:
        return None, "several boards could take this build (%s): pick one with --port" % (
            ", ".join("%s on %s" % (d.name, d.where()) for d in ok))
    return ok[0], None
