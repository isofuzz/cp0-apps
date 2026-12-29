#!/usr/bin/env python3
"""What is attached to the CardputerZero right now (no UI code).

`report()` is the one fast answer to "what's plugged in?" (about 1 s, each
probe with its own deadline so one stuck bus can't hang it):

  * usb       every device on the USB hub, named from the kit table (else
              raw vid:pid + product), with its hub port, /dev node or network
              interface, and whether usbguard blocked it
  * grove     the Grove I2C Units that answer (cp0caps.grove_scan: switches
              the mux and 5 V on for the scan and puts them back)
  * caps      the EXT-header caps (cp0caps.detect: LoRa-1262, CC1101, NFC),
              plus the Hydra's nRF24 when GPIO22 is free
  * internal  one line: IMU, compass, IR, camera, battery
  * summary   the answer in one plain line, first in the JSON

Every report is also written (only when it changed) to the gear state file,
~/.cache/cp0/gear.json: what is attached as {kind, name, what, where, use}
plus the kit's USB ids, so other code (the speech-to-text vocabulary) can
know the gear cheaply without probing.

`usb_now()` is the cheap part alone (sysfs reads, a few ms) for watching.
`grove_toggle()` / `grove_mode()`: Grove hot-plug, "live" (5 V + I2C on) or
"safe" (5 V off, plug and unplug freely).

FAKE mode (as in the other apps): headless without CP0_REAL serves a sample
report so every screen can be previewed without hardware.
"""
import glob
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
_SDK = os.path.normpath(os.path.join(HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()
STATE = os.path.expanduser(os.environ.get("CP0_GEAR_STATE") or "~/.cache/cp0/gear.json")
# The plug-in toast preference. Its own file (not STATE, which save_state
# rewrites) and under ~/.config so it persists and is backed up. Default on.
TOAST_CFG = os.path.expanduser(os.environ.get("CP0_GEAR_TOAST") or "~/.config/cp0/gear-toast.json")
USB = "/sys/bus/usb/devices"


def plug_toast():
    """(enabled, on_remove): whether to toast a plug-in, and an unplug too.
    Both default on; a missing or broken file reads as the defaults."""
    try:
        with open(TOAST_CFG) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    return bool(d.get("plug_toast", True)), bool(d.get("plug_toast_remove", True))


def set_plug_toast(enabled):
    """Turn the plug-in toast on or off, keeping the other keys. Returns the
    new state. The gear app's t key calls this; the notifier reads plug_toast()."""
    try:
        with open(TOAST_CFG) as f:
            d = json.load(f)
        if not isinstance(d, dict):
            d = {}
    except (OSError, ValueError):
        d = {}
    d["plug_toast"] = bool(enabled)
    try:
        os.makedirs(os.path.dirname(TOAST_CFG), exist_ok=True)
        with open(TOAST_CFG + ".tmp", "w") as f:
            json.dump(d, f)
        os.replace(TOAST_CFG + ".tmp", TOAST_CFG)
    except OSError:
        pass
    return bool(enabled)

# ----------------------------------------------------------------- the kit
# USB Wi-Fi adapters the Wi-Fi apps can use (sdk/python/mt7612u.py picks one by
# driver; its QUIRKS table says how each behaves). (vid, pid, name, what). IDs
# are from the in-kernel driver tables; a chip-first name means many products
# share that ID. Only the Alfa AWUS036ACM (mt76x2u) is tested on this device;
# the rest are untested on hardware here.
WIFI_USE = "cp0-tool capture adapters (then capture scan; wifi apps: attackwatch, probes, findcam, wardrive)"
WIFI_KIT = [
    ("0e8d", "7612", "Alfa AWUS036ACM", "MT7612U Wi-Fi 2.4/5 GHz, monitor mode + injection"),
    ("0846", "9053", "Netgear A6210", "MT7612U Wi-Fi 2.4/5 GHz (mt76x2u), monitor mode"),
    ("0b05", "1833", "ASUS USB-AC54", "MT7612U Wi-Fi 2.4/5 GHz (mt76x2u), monitor mode"),
    ("0e8d", "7610", "MT7610U (e.g. AWUS036ACHM)", "MT7610U Wi-Fi 2.4/5 GHz (mt76x0u), monitor + injection"),
    ("148f", "761a", "TP-Link Archer T2U", "MT7610U Wi-Fi 2.4/5 GHz (mt76x0u), monitor mode"),
    ("2357", "0105", "TP-Link Archer T1U", "MT7610U Wi-Fi 5 GHz (mt76x0u), monitor mode"),
    ("0e8d", "7925", "MT7925 USB Wi-Fi 7", "MT7925 Wi-Fi 2.4/5/6 GHz (mt7925u), monitor mode"),
    ("0846", "9072", "Netgear A9000", "MT7925 Wi-Fi 2.4/5/6 GHz (mt7925u), monitor mode"),
    ("0bda", "8812", "RTL8812AU (e.g. AWUS036ACH)", "RTL8812AU Wi-Fi 2.4/5 GHz (rtw88_8812au), monitor + injection"),
    ("2357", "0101", "TP-Link Archer T4U", "RTL8812AU Wi-Fi 2.4/5 GHz (rtw88_8812au), monitor + injection"),
    ("0bda", "0811", "RTL8811AU (e.g. AWUS036ACS)", "RTL8811AU Wi-Fi 2.4/5 GHz (rtw88_8821au), monitor + injection"),
    ("0bda", "a811", "RTL8811AU (e.g. AWUS036ACS)", "RTL8811AU Wi-Fi 2.4/5 GHz (rtw88_8821au), monitor + injection"),
    ("2357", "011e", "TP-Link Archer T2U Nano", "RTL8811AU Wi-Fi 2.4/5 GHz (rtw88_8821au), monitor + injection"),
    ("2357", "0120", "TP-Link Archer T2U Plus", "RTL8821AU Wi-Fi 2.4/5 GHz (rtw88_8821au), monitor + injection"),
    ("0bda", "8813", "RTL8814AU (e.g. AWUS1900)", "RTL8814AU Wi-Fi 2.4/5 GHz (rtw88_8814au), monitor + injection"),
    ("0bda", "b812", "RTL8812BU adapter", "RTL8812BU Wi-Fi 2.4/5 GHz (rtw88_8822bu), monitor + injection"),
    ("2357", "012d", "TP-Link Archer T3U", "RTL8812BU Wi-Fi 2.4/5 GHz (rtw88_8822bu), monitor + injection"),
    ("2357", "0138", "TP-Link Archer T3U Plus", "RTL8812BU Wi-Fi 2.4/5 GHz (rtw88_8822bu), monitor + injection"),
    ("0cf3", "9271", "AR9271 (e.g. AWUS036NHA, TL-WN722N v1)", "AR9271 Wi-Fi 2.4 GHz (ath9k_htc), monitor + injection"),
    ("0cf3", "7015", "AR7010 USB Wi-Fi", "AR7010 Wi-Fi 2.4/5 GHz (ath9k_htc), monitor + injection"),
    ("148f", "3070", "RT3070 (e.g. AWUS036NH, PAU05)", "RT3070 Wi-Fi 2.4 GHz (rt2800usb), monitor + injection"),
    ("148f", "3572", "RT3572 (e.g. AWUS051NH)", "RT3572 Wi-Fi 2.4/5 GHz (rt2800usb), monitor + injection"),
    ("148f", "5372", "RT5372 (e.g. Panda PAU06)", "RT5372 Wi-Fi 2.4 GHz (rt2800usb), monitor + injection"),
    ("148f", "5572", "RT5572 (e.g. Panda PAU09)", "RT5572 Wi-Fi 2.4/5 GHz (rt2800usb), monitor + injection"),
    ("0e8d", "7961", "MT7921AU (e.g. AWUS036AXML, PAU0F)", "MT7921AU Wi-Fi 6E (mt7921u); monitor mode unreliable on this kernel"),
    ("0846", "9060", "Netgear A8000", "MT7921AU Wi-Fi 6E (mt7921u); monitor mode unreliable on this kernel"),
    ("35bc", "0107", "TP-Link TXE50UH", "MT7921AU Wi-Fi 6E (mt7921u); monitor mode unreliable on this kernel"),
    ("3574", "6211", "Comfast CF-952AX", "MT7921AU Wi-Fi 6E (mt7921u); monitor mode unreliable on this kernel"),
]
# USB devices we can name: (vid, pid or None = any) -> (name, what it is, how to
# use it). Matched in order, so specific pids go before a whole vendor.
USB_KIT = [(v, p, n, w, WIFI_USE) for v, p, n, w in WIFI_KIT] + [
    ("0bda", "2838", "RTL-SDR", "RTL2832U receiver 0.5-1766 MHz (RX only)", "cp0-tool spectrum state (then spectrum/sensors/planes)"),
    ("0bda", "2832", "RTL-SDR", "RTL2832U receiver (RX only)", "cp0-tool spectrum state (then spectrum/sensors/planes)"),
    ("1d50", "6089", "HackRF One", "SDR 1 MHz-6 GHz, RX + TX", "cp0-tool spectrum state (then wide)"),
    ("1d50", "604b", "HackRF", "SDR 1 MHz-6 GHz, RX + TX", "cp0-tool spectrum state (then wide)"),
    ("1d50", "cc15", "HackRF", "SDR 1 MHz-6 GHz, RX + TX", "cp0-tool spectrum state (then wide)"),
    ("1d50", "608c", "Bitmagic", "fx2lafw logic analyzer, 8 ch 24 MS/s", "cp0-tool logic state (GUI: the logic app)"),
    ("04b4", "8613", "FX2 logic analyzer", "Cypress FX2 (needs sigrok fx2lafw firmware)", "cp0-tool logic state (GUI: the logic app)"),
    ("0403", "6010", "Tigard", "FT2232H UART + SPI/I2C/JTAG/SWD", "cp0-tool tigard state (GUI: the tigard app)"),
    ("1a86", "55d3", "CH343 serial", "USB serial (ESP32 / Arduino boards; also the PN532Killer)", "cp0-tool arduino detect"),  # noqa: E501 -- PN532Killer declares a product string, see USB_PRODUCT_KIT
    ("1915", None, "nRF52840 dongle", "Nordic: BLE / 802.15.4 sniffer, one firmware at a time",
     "cp0-tool nrf52840 state (GUI: the nrf52840 app)"),
    ("9ac4", "4b8f", "Proxmark3", "NFC/RFID research tool", "cp0-tool tags read"),
    ("09e8", None, "Akai MPK Mini", "USB MIDI keyboard", "the piano / grains sound apps (GUI, MIDI in)"),
    ("303a", None, "ESP32 (Cardputer ADV?)", "Espressif native USB serial", "cp0-tool arduino detect"),
    ("1a86", "7523", "CH340 serial", "USB serial (Arduino/ESP clones)", "cp0-tool arduino detect"),
    ("10c4", "ea60", "CP210x serial", "USB serial (ESP boards)", "cp0-tool arduino detect"),
    ("0403", None, "FTDI serial", "USB serial adapter", "cp0-tool arduino detect"),
]
# Some boards share a USB-serial chip (so the same vid:pid as a plain adapter) but
# declare a distinct USB product string. A product-string match wins over the vid:pid
# table above, so e.g. the PN532Killer gets its own name and toast without mislabeling
# every CH343 ESP32 board. Matched case-insensitively as a substring of the product
# string. (name, what, use); add a row to teach a new self-identifying board.
USB_PRODUCT_KIT = [
    ("pn532killer", "PN532Killer", "13.56 MHz + 125 kHz NFC: read / clone / emulate / sniff", "cp0-tool tags read"),
]

# Parts of the board itself that sit on USB.
USB_INTERNAL = {("05e3", "0610"): "USB hub", ("0fe6", "9900"): "Ethernet", ("1d6b", None): "root hub"}
# Interface classes for devices the kit table doesn't know.
CLASS_NAME = {"08": "USB drive", "0e": "USB camera (UVC)", "01": "USB audio", "03": "keyboard/mouse (HID)",
              "02": "USB serial (CDC)", "0a": "USB serial (CDC)", "e0": "wireless adapter",
              "09": "USB hub", "fe": "firmware-update mode device"}

# Hub port -> what it is on this board. 2 and 3 are the USB-A and left USB-C;
# which is which isn't known yet. GEAR_USB_PORTS="2=USB-A,3=USB-C" overrides.
PORT_NAMES = {"1": "internal", "2": "USB-A or USB-C", "3": "USB-A or USB-C", "4": "EXT header USB"}

# The USB-SW slide switch, in the words the user uses for it. Software can't
# read the switch; the internal hub's presence tells (and it changes only at boot).
USB_SWITCH = {"host": "hub mode", "slave": "keyboard mode", "gadget": "keyboard mode (cable to a computer)",
              "unknown": "unknown"}

ONBOARD = {"bmi270": "IMU", "bmm150": "compass"}


def _setting(name, default=None):
    try:
        return cp0.setting(name, default)
    except Exception:  # noqa: BLE001
        return os.environ.get("CP0_" + name, default)


def _port_names():
    names = dict(PORT_NAMES)
    for part in (_setting("GEAR_USB_PORTS") or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            names[k.strip()] = v.strip()
    return names


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _kit(vid, pid):
    for v, p, name, what, use in USB_KIT:
        if v == vid and (p is None or p == pid):
            return name, what, use
    return None


def _kit_by_product(prod):
    """Name a self-identifying board by its USB product string (wins over vid:pid)."""
    low = (prod or "").lower()
    for needle, name, what, use in USB_PRODUCT_KIT:
        if needle in low:
            return name, what, use
    return None


def _internal(vid, pid):
    return USB_INTERNAL.get((vid, pid)) or USB_INTERNAL.get((vid, None))


def _boards_name(vid, pid):
    """The arduino app's board table (ESP32, RP2040, XIAO...) for the rest."""
    try:
        if os.path.join(HERE, "..", "arduino") not in sys.path:
            sys.path.append(os.path.join(HERE, "..", "arduino"))
        import boards
        hit = boards._lookup(vid, pid)
        return hit[0] if hit else None
    except Exception:  # noqa: BLE001
        return None


def _where(base, names):
    """'USB-A or USB-C, hub port 2' from a sysfs name like 1-1.2 or 1-1.2.3."""
    parts = base.split("-", 1)[-1].split(".")
    if len(parts) < 2:
        return "USB"
    port = parts[1]
    s = "%s, hub port %s" % (names.get(port, "USB"), port)
    if len(parts) > 2:
        s += " via an external hub"
    return s


# ----------------------------------------------------------------- USB
def usb_now():
    """Every external USB device, cheap (sysfs only). [{id, name, what, use,
    where, dev, known, blocked}] plus {"mode": host|slave|gadget}."""
    if FAKE:
        return _FAKE_USB, "host"
    names = _port_names()
    out, hub = [], False
    for d in sorted(glob.glob(USB + "/*")):
        base = os.path.basename(d)
        if ":" in base:
            continue
        vid, pid = _read(d + "/idVendor").lower(), _read(d + "/idProduct").lower()
        if not vid:
            continue
        if (vid, pid) == ("05e3", "0610"):
            hub = True
        if _internal(vid, pid):
            continue
        prod = _read(d + "/product")
        maker = _read(d + "/manufacturer")
        hit = _kit_by_product(prod) or _kit(vid, pid)
        classes = sorted({_read(i + "/bInterfaceClass") for i in glob.glob(d + "/%s:*" % base)})
        if hit:
            name, what, use = hit
        else:
            name = _boards_name(vid, pid) or next((CLASS_NAME[c] for c in classes if c in CLASS_NAME), None) \
                or "unknown device"
            what = " ".join(x for x in (maker, prod) if x) or "no name"
            use = "cp0-tool usbcheck list"
        devs = []
        for p in glob.glob(d + "/%s:*/tty*" % base) + glob.glob(d + "/%s:*/tty/tty*" % base):
            n = os.path.basename(p)
            if n.startswith("tty") and n != "tty":
                devs.append("/dev/" + n)
        for p in glob.glob(d + "/%s:*/net/*" % base):
            devs.append(os.path.basename(p))
        for p in glob.glob(d + "/%s:*/host*/target*/*/block/*" % base):
            devs.append("/dev/" + os.path.basename(p))
        for p in glob.glob(d + "/%s:*/video4linux/video*" % base):
            devs.append("/dev/" + os.path.basename(p))
        blocked = _read(d + "/authorized") == "0"
        out.append({"id": "%s:%s" % (vid, pid), "name": name, "what": what, "use": use,
                    "where": _where(base, names), "dev": sorted(set(devs)), "known": bool(hit),
                    "product": prod, "blocked": blocked, "hid": "03" in classes})
    return out, ("host" if hub else _usb_mode_off_hub())


def _usb_mode_off_hub():
    for u in glob.glob("/sys/class/udc/*"):
        if _read(u + "/state") == "configured":
            return "gadget"
    return "slave"


def _active(unit):
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", unit], timeout=2).returncode == 0
    except Exception:  # noqa: BLE001
        return False


# ----------------------------------------------------------------- Grove
# Modes (cp0caps): live = I2C + 5 V (the idle default: plug a Unit and it
# works), safe = 5 V off (plug freely), uart = 5 V + G14/G15 for a Grove GPS or
# Unit IR, missing = no switch nodes (the power expander didn't start).
def grove_mode():
    if FAKE:
        return _FAKE_GROVE["mode"]
    import cp0caps
    m = cp0caps.grove_mode()
    return "live" if m == "i2c" else m


def grove_route():
    """'gpio' (Grove Units on their own bus: plug any time) or 'i2c1' (on the
    board bus: plug only in safe)."""
    if FAKE:
        return "i2c1"
    import cp0caps
    return cp0caps.grove_route()[0]


def grove_toggle(to=None):
    """Hot-plug toggle. to = 'live'|'i2c' (5 V + I2C on) | 'safe' (5 V off) |
    'uart' | 'idle' (the default, if the board and battery are fine) | None
    (flip live <-> safe). Refuses while another app holds the port.
    Returns (mode, note)."""
    if FAKE:
        _FAKE_GROVE["mode"] = {"i2c": "live", "idle": "live"}.get(to, to) or \
            ("live" if _FAKE_GROVE["mode"] == "safe" else "safe")
        return _FAKE_GROVE["mode"], ""
    import cp0caps
    holder = cp0caps.grove_holder()
    if holder:
        return grove_mode(), "in use by " + holder
    if to is None:
        to = "live" if grove_mode() == "safe" else "safe"
    if to == "idle":
        r = cp0caps.grove_idle()
        return grove_mode(), r["why"]
    if to in ("live", "i2c"):
        r = cp0caps.grove_live()                      # the safe sequence (cp0caps Grove notes)
        if not r["ok"]:
            cp0caps.grove_safe()
            if "nothing powered" in r["note"]:
                return grove_mode(), "no Unit answered: plug it in first (the port is safe now), then live"
            return grove_mode(), r["note"]
    elif to == "uart":
        cp0caps.grove_uart()
    else:
        cp0caps.grove_safe()
    return grove_mode(), ""


def _grove():
    if FAKE:
        return {"units": list(_FAKE_GROVE["units"]), "unknown": [], "skipped": "", "note": "",
                "was": {"mux": "uart", "power": False}}
    import cp0caps
    return cp0caps.grove_scan()


def grove_poll():
    """The cheap look (known addresses only, no switching): [unit dicts]."""
    if FAKE:
        return list(_FAKE_GROVE["units"]) if _FAKE_GROVE["mode"] == "live" else []
    import cp0caps
    return cp0caps.units_for(cp0caps.grove_poll())


# ----------------------------------------------------------------- caps
CAPS_CACHE = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/tmp", "cp0-gear-caps.json")


def _boot_id():
    return _read("/proc/sys/kernel/random/boot_id")


def _spi_caps(deep):
    """{"cc1101", "st25r"} from the SPI chip probes. Caps are only swapped with
    the power off, so the probe runs once per boot and is cached (RAM, not the
    SD); deep=True probes again. CP0_GEAR_CAPS=cheap never probes SPI."""
    import cp0caps
    if not deep:
        try:
            c = json.load(open(CAPS_CACHE))
            if c.get("boot") == _boot_id():
                return c["caps"], True
        except (OSError, ValueError, KeyError):
            pass
    if os.environ.get("CP0_GEAR_CAPS") == "cheap":
        return {}, False
    d = cp0caps.detect(probe_radios=True)
    caps = {"cc1101": bool(d.get("cc1101")), "st25r": bool(d.get("st25r")),
            "nrf24": _nrf24() if d.get("cap_mode") == "lora" else None}
    try:
        with open(CAPS_CACHE + ".tmp", "w") as f:
            json.dump({"boot": _boot_id(), "caps": caps}, f)
        os.replace(CAPS_CACHE + ".tmp", CAPS_CACHE)
    except OSError:
        pass
    return caps, True


def _caps(deep=False):
    """[(name, what, use)] of caps found, and notes."""
    if FAKE:
        return [("LoRa-1262 cap", "SX1262 LoRa + GPS", "meshtastic, lora chat")], []
    import cp0caps
    mesh = _active("meshtasticd")
    d = cp0caps.detect(probe_radios=False)              # LoRa (I2C), modes, conflicts
    caps, notes = [], []
    if not mesh:
        spi, probed = _spi_caps(deep)
        d.update(spi)
        if not probed:
            notes.append("CC1101 / NFC cap not probed (CP0_GEAR_CAPS=cheap)")
    if d.get("lora") or mesh:
        gps = "gpsd on" if _active("gpsd") else "gpsd off"
        caps.append(("LoRa-1262 cap", "SX1262 LoRa + GPS on ttyS0 (%s)%s" % (
            gps, ", meshtasticd is using it" if mesh else ""), "meshtastic, meshcore, lora chat, map"))
    # The "Cap CC1101 & NFC" is ONE cap with two chips (CC1101 on spidev0.1,
    # ST25R3916 on spidev0.2). Report it as one item with both functions; a
    # lone CC1101 (standalone cap or the Hydra) stays its own entry.
    if d.get("cc1101") and d.get("st25r"):
        caps.append(("CC1101 & NFC cap", "sub-GHz 300-928 MHz + NFC 13.56 MHz",
                     "cp0-tool signals scan; cp0-tool tags read"))
    elif d.get("cc1101"):
        caps.append(("CC1101 cap", "sub-GHz 300-928 MHz", "cp0-tool signals scan"))
    elif d.get("st25r"):
        caps.append(("NFC cap", "ST25R3916 13.56 MHz", "cp0-tool tags read"))
    if mesh and not d.get("cc1101"):
        notes.append("CC1101 not probed: meshtasticd holds the SPI bus")
    if d.get("nrf24"):
        caps.append(("nRF24 (Hydra cap)", "2.4 GHz nRF24L01+", "cp0-tool nrf24 probe"))
    elif d.get("cap_mode") != "lora":
        notes.append("nRF24 (Hydra) not checked: GPIO22 is in NFC mode (cp0-cap-mode lora)")
    notes.extend(d.get("conflicts") or [])
    return caps, notes


def _nrf24():
    """The Hydra's nRF24 answers? (the nrf24 app's own probe, 3 s cap)."""
    cli = os.path.join(HERE, "..", "nrf24", "cli.py")
    if not os.path.exists(cli):
        return False
    try:
        p = subprocess.run([sys.executable, cli, "probe"], capture_output=True, text=True, timeout=3,
                           env=dict(os.environ, CP0_HEADLESS="0", CP0_REAL="1"))
        d = json.loads(p.stdout.strip().splitlines()[-1])
        return bool(d.get("ok")) and d.get("backend") != "FakeNrf"
    except Exception:  # noqa: BLE001
        return False


# ----------------------------------------------------------------- internal
def internal():
    """One line: the built-in sensors and radios that are working."""
    if FAKE:
        return "IMU, compass, IR tx+rx, camera, Wi-Fi, Bluetooth, battery 81%"
    have = []
    iio = {_read(p) for p in glob.glob("/sys/bus/iio/devices/*/name")}
    for drv, label in ONBOARD.items():
        have.append(label if drv in iio else label + " MISSING")
    tx, rx = os.path.exists("/dev/lirc0"), os.path.exists("/dev/lirc1")
    have.append("IR " + "+".join(w for w, ok in (("tx", tx), ("rx", rx)) if ok) if tx or rx else "IR MISSING")
    cam = any("imx219" in _read(p) for p in glob.glob("/sys/bus/i2c/devices/*/name"))
    have.append("camera" if cam else "camera MISSING")
    if glob.glob("/sys/class/bluetooth/hci*"):
        have.append("Bluetooth")
    cap = _read("/sys/class/power_supply/bq27220-0/capacity")
    if cap:
        st = _read("/sys/class/power_supply/bq27220-0/status").lower()
        have.append("battery %s%%%s" % (cap, " charging" if st == "charging" else ""))
    elif os.path.isdir("/sys/class/power_supply/bq27220-0"):
        have.append("battery gauge NOT ANSWERING")
    try:
        import cp0caps
        chk = cp0caps.i2c_selfcheck()
        if chk["message"]:
            have.append(chk["message"].upper()[:1] + chk["message"][1:])
        stuck = cp0caps.i2c_stuck()
        if stuck:
            have.append(stuck)
    except Exception:  # noqa: BLE001
        pass
    return ", ".join(have)


# ----------------------------------------------------------------- report
def _deadline(fn, secs):
    """fn() in a thread; (result, None) or (None, 'timed out after N s')."""
    return _parallel([(fn, secs)])[0]


def _parallel(jobs):
    """Run [(fn, secs)] at once, each with its own deadline: [(result, error)].
    A probe stuck in a driver is left behind (daemon thread), not waited for."""
    boxes, threads = [], []
    for fn, _secs in jobs:
        box = {}

        def run(fn=fn, box=box):
            try:
                box["r"] = fn()
            except Exception as e:  # noqa: BLE001
                box["e"] = "%s: %s" % (type(e).__name__, e)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        boxes.append(box)
        threads.append(t)
    t0 = time.time()
    out = []
    for (fn, secs), t, box in zip(jobs, threads, boxes):
        t.join(max(0.0, secs - (time.time() - t0)))
        if t.is_alive():
            out.append((None, "timed out after %g s" % secs))
        else:
            out.append((box.get("r"), box.get("e")))
    return out


def _join(xs):
    return ", ".join(xs[:-1]) + " or " + xs[-1] if len(xs) > 1 else (xs[0] if xs else "")


# The kit "is X connected?" is asked about: (what to call it, text that names it
# in the attached list). Anything not attached is listed under not_seen.
# A key may be a tuple: any of them counts as seen.
KIT = [("USB Wi-Fi adapter", tuple(n.lower() for _v, _p, n, _w in WIFI_KIT)),
       ("RTL-SDR", "rtl-sdr"), ("HackRF", "hackrf"),
       ("nRF52840 dongle", "nrf52840"), ("PN532Killer", "pn532killer"), ("Tigard", "tigard"),
       ("Bitmagic", "bitmagic"), ("Akai MPK Mini", "akai"), ("Cardputer ADV / ESP32", "esp32"),
       ("ENV Pro", "env pro"), ("DLight", "dlight"), ("CO2L", "co2l"),
       ("LoRa-1262 cap", "lora-1262"), ("CC1101 & NFC cap", "cc1101 & nfc"),
       ("CC1101 cap", "cc1101")]


# ----------------------------------------------------------------- doctor
# For each attached thing, the quick/dry action that proves its `use` entry point
# works right now -- the app's own cheap command (state/info/probe/detect/read),
# never one that transmits. app -> (command, headless) where headless 0 means the
# real backend (nfc/sensors read the hardware). Apps with no headless CLI
# (GUI-only, MIDI) are reported as "no self-check", not a blocker.
_DOCTOR_CMD = {
    "capture": ("adapters", 1), "spectrum": ("state", 1), "signals": ("info", 1),
    "nrf24": ("probe", 0), "arduino": ("detect", 1), "tags": ("read", 0),
    "sensors": ("read", 0), "usbcheck": ("state", 1), "logic": ("state", 0),
    "tigard": ("state", 0), "nrf52840": ("state", 0), "geiger": ("read", 0),
}
_DOCTOR_GUI = {"piano", "grains", "aircrack", "kismet", "wardrive"}        # no headless self-check


def _use_apps(use):
    """Every distinct `cp0-tool <app>` in a use string, in order."""
    import re
    out = []
    for a in re.findall(r"cp0-tool\s+([a-z0-9]+)", use or ""):
        if a not in out:
            out.append(a)
    return out


def _use_app(use):
    """The first `cp0-tool <app>` in a use string, or None."""
    a = _use_apps(use)
    return a[0] if a else None


def _run_app(app, cmd, headless, timeout=8):
    """Run ~/apps/<app>/cli.py <cmd> like cp0-tool (CP0_REAL=1), parse the last
    JSON line. -> (ok, obj, err)."""
    cli = os.path.join(HERE, "..", app, "cli.py")
    if not os.path.exists(cli):
        return None, None, "no cli.py"
    env = dict(os.environ, CP0_REAL="1", CP0_HEADLESS="1" if headless else "0")
    try:
        p = subprocess.run([sys.executable, cli, cmd], capture_output=True, text=True,
                           timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return False, None, "timed out after %ds" % timeout
    except Exception as e:  # noqa: BLE001
        return False, None, str(e)
    line = next((l for l in reversed((p.stdout or "").splitlines()) if l.strip().startswith("{")), "")
    try:
        obj = json.loads(line)
    except ValueError:
        return bool(p.returncode == 0), None, (p.stderr or p.stdout or "no JSON")[-160:].strip()
    return bool(obj.get("ok", p.returncode == 0)), obj, ""


def _doctor_precheck(att, caps_mode):
    """Gear-level blockers for one attached item, checked before its app runs, so
    the reason is specific. -> "" or why + the unblock step."""
    name, kind, use = att["name"], att["kind"], att.get("use", "")
    app = _use_app(use)
    if kind == "grove":
        m = grove_mode()
        if m == "missing":
            return "the Grove power expander isn't answering (keyboard bus wedged?)"
        ok, why = (True, "")
        try:
            import cp0caps
            ok, why = cp0caps._battery_ok()
        except Exception:  # noqa: BLE001
            pass
        if not ok:
            return "Grove can't power up: %s; charge it" % why
    if app == "tags" and "spidev0.2" not in _spidevs() and not _killer_present():
        if caps_mode == "nfc":
            return ""                                   # cap present, spidev will appear on open
        return ("the NFC cap needs spidev0.2 but the board is in LoRa mode (nog22 overlay). "
                "Switch to NFC mode (system/peripherals/board-overlay-gpio22 revert.sh, reboots) "
                "or plug a PN532Killer on USB")
    if app == "signals" and _active("meshtasticd"):
        return "meshtasticd holds the SPI bus: `sudo systemctl stop meshtasticd` first"
    if app == "nrf24" and caps_mode != "lora":
        return "the nRF24 needs GPIO22 free (LoRa mode): run the board overlay apply (nog22), then reboot"
    if app in ("spectrum",) and _sdr_claimed():
        return "the SDR is claimed by another app; stop it first"
    return ""


def _spidevs():
    return set(os.path.basename(p) for p in glob.glob("/dev/spidev0.*"))


def _killer_present():
    # 1a86:55d3 (CH343) is shared by the PN532Killer and many ESP/Arduino boards, so a
    # CH343 serial is only a *candidate* killer -- the nfc tooling probes to confirm. We
    # don't want to call every ESP32 a PN532Killer (that was the old bug), but we still
    # let the nfc app try a CH343 port rather than wrongly claim no reader is attached.
    if FAKE:
        return False
    return any(u.get("name") in ("PN532Killer", "CH343 serial") for u in usb_now()[0])


def _sdr_claimed():
    for p in ("rtlsdr.lock", "hackrf.lock", "sdr.lock"):
        lp = os.path.expanduser("~/.cache/cp0/" + p)
        if os.path.exists(lp):
            try:
                import fcntl
                fd = os.open(lp, os.O_RDWR)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    return True
                finally:
                    os.close(fd)
            except OSError:
                pass
    return False


def doctor(deep=False):
    """Run the quick/dry `use` action for every attached thing and say which
    would block and why, with the exact unblock step. Nothing transmits.
    -> {ok, attached, checks: [{item, action, ok, detail}], blocked: [str]}."""
    if FAKE:
        return {"ok": True, "attached": 1, "blocked": [], "checks": [
            {"item": "Alfa AWUS036ACM", "action": "cp0-tool capture adapters", "ok": True,
             "detail": "wlan1 supports monitor mode"}]}
    rep = report(deep=deep)
    caps_mode = "nfc" if "spidev0.2" in _spidevs() else "lora"
    checks, blocked = [], []
    for a in rep["attached"]:
        use = a.get("use", "")
        app = _use_app(use)
        item = a["name"]
        gated = _doctor_precheck(a, caps_mode)
        if gated:
            checks.append({"item": item, "action": use, "ok": False, "detail": gated})
            blocked.append("%s: %s" % (item, gated))
            continue
        apps = [a for a in _use_apps(use) if a in _DOCTOR_CMD and a not in _DOCTOR_GUI]
        if not apps:
            checks.append({"item": item, "action": use, "ok": None,
                           "detail": "no headless self-check (GUI app); the entry point is above"})
            continue
        for app in apps:
            cmd, headless = _DOCTOR_CMD[app]
            ok, obj, err = _run_app(app, cmd, headless)
            detail = ""
            if obj is not None:
                detail = obj.get("note") or obj.get("summary") or obj.get("status") or ""
                if not ok and not detail:
                    detail = obj.get("error") or "not ready"
            elif err:
                detail = err
            checks.append({"item": item, "action": "cp0-tool %s %s" % (app, cmd),
                           "ok": bool(ok), "detail": detail[:220]})
            if not ok:
                blocked.append("%s (%s): %s" % (item, app, detail[:150] or "the action failed"))
    hard = [c for c in checks if c["ok"] is False]
    return {"ok": not hard, "attached": len(rep["attached"]),
            "checks": checks, "blocked": blocked}


def report(grove=True, caps=True, deep=False):
    """The whole picture, fast. grove/caps=False skip those probes; deep=True
    re-probes the SPI caps (otherwise once per boot)."""
    t0 = time.time()
    (u, err), (gv, gerr), (cp, cerr) = _parallel(
        [(usb_now, 2), (_grove if grove else (lambda: None), 3), ((lambda: _caps(deep)) if caps else (lambda: None), 4)])
    usb, mode = u if u else ([], "unknown")
    if not grove:
        gerr = "not scanned"
    if not caps:
        cerr = "not probed"
    capl, cnotes = cp if cp else ([], [])
    gunits = (gv or {}).get("units") or []
    att = []
    for u in usb:
        dev = (", " + " ".join(u["dev"])) if u["dev"] else ""
        att.append({"kind": "usb", "name": u["name"], "what": u["what"], "use": u["use"],
                    "where": u["where"] + dev + (" BLOCKED by usbguard" if u["blocked"] else ""),
                    "id": u["id"]})
    for g in gunits:
        att.append({"kind": "grove", "name": g["unit"], "what": g["what"], "use": g["use"],
                    "where": "Grove I2C " + g["addr"]})
    for name, what, use in capl:
        att.append({"kind": "cap", "name": name, "what": what, "use": use, "where": "EXT header"})

    names = [a["name"] for a in att]
    lines = []
    if att:
        lines.append("Attached: " + "; ".join("%s (%s)" % (a["name"], a["where"]) for a in att) + ".")
    else:
        checked = [w for w, ok in (("USB devices", not err), ("Grove Units", not gerr and not (gv or {}).get("skipped")),
                                   ("caps" if not any("not probed" in n for n in cnotes) else "LoRa cap",
                                    not cerr)) if ok]
        lines.append("Nothing extra is attached: no %s." % _join(checked) if checked
                     else "Couldn't check what is attached.")
    if err:
        lines.append("USB not read (%s)." % err)
    if mode in ("slave", "gadget"):
        lines.append("USB switch is in keyboard mode (USB-SW on Slave): no USB devices can be seen; "
                     "slide it to hub mode (Host) and reboot.")
    if gerr or (gv or {}).get("skipped"):
        lines.append("Grove not scanned (%s)." % (gerr or gv["skipped"]))
    if (gv or {}).get("note"):
        lines.append("Grove: %s." % gv["note"])
    if cerr:
        lines.append("Caps not probed (%s)." % cerr)
    lines.append("Built-in: %s." % internal())
    seen = " ".join(names).lower()
    not_seen = [k for k, key in KIT
                if not any(x in seen for x in (key if isinstance(key, tuple) else (key,)))]
    out = {
        "ok": True,
        "summary": " ".join(lines),
        "attached": att,
        "not_seen": ", ".join(not_seen),
        "grove": {"hotplug": grove_mode() if gv is not None or FAKE else "unknown",
                  "route": (gv or {}).get("route") or grove_route(),
                  "unknown_i2c": (gv or {}).get("unknown") or []},
        "usb_switch": USB_SWITCH.get(mode, mode),
        "usbguard": ("on (keyboards/HID blocked)" if (not FAKE and _active("usbguard")) else "off"),
        "notes": cnotes,
        "secs": round(time.time() - t0, 2),
    }
    if not FAKE:
        save_state(out)
    return out


def save_state(rep):
    """Write the gear state file if what's attached changed (easy on the SD)."""
    st = {"attached": [{k: a.get(k, "") for k in ("kind", "name", "what", "where", "use", "id")}
                       for a in rep["attached"]],
          "usb_kit": {"%s:%s" % (v, p or "*"): "%s %s %s" % (n, w, u) for v, p, n, w, u in USB_KIT}}
    try:
        old = json.load(open(STATE))
        if {k: old.get(k) for k in st} == st:
            return
    except (OSError, ValueError):
        pass
    st["time"] = int(time.time())
    try:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        with open(STATE + ".tmp", "w") as f:
            json.dump(st, f)
        os.replace(STATE + ".tmp", STATE)
    except OSError:
        pass


def mode():
    return "sample" if FAKE else "live"


# ----------------------------------------------------------------- GPS
def gps_fix(secs=4.0):
    """A position from the GPS (the LoRa-1262 cap's): gpsd if it runs, else the
    NMEA on ttyS0 for a few seconds. {ok, fix: {lat, lon, sats?, alt?} | None,
    source, note}."""
    if FAKE:
        return {"ok": True, "fix": {"lat": 51.4779, "lon": -0.0015, "sats": 7}, "source": "sample"}
    import socket
    if _active("gpsd"):
        end = time.time() + secs
        try:
            s = socket.create_connection(("127.0.0.1", 2947), timeout=1)
            s.settimeout(0.5)
            s.sendall(b'?WATCH={"enable":true,"json":true};\n')
            buf = b""
            while time.time() < end:
                try:
                    chunk = s.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    ln, buf = buf.split(b"\n", 1)
                    try:
                        e = json.loads(ln)
                    except ValueError:
                        continue
                    if e.get("class") == "TPV" and (e.get("mode") or 0) >= 2 and e.get("lat") is not None:
                        s.close()
                        return {"ok": True, "source": "gpsd", "fix": {
                            "lat": e["lat"], "lon": e["lon"], "alt": e.get("alt"), "acc_m": e.get("eph")}}
            s.close()
        except OSError as ex:
            return {"ok": False, "fix": None, "source": "gpsd", "note": str(ex)}
        return {"ok": True, "fix": None, "source": "gpsd", "note": "gpsd runs but has no fix yet (sky view?)"}
    claimed = False
    try:
        import cp0caps
        if cp0caps.gpio_bus() is not None:            # the Grove bus may hold G14/G15
            holder = cp0caps.grove_claim("gear gps", "uart")
            if holder:
                return {"ok": False, "fix": None, "source": "ttyS0",
                        "note": "G14/G15 are in use by %s; try again when it's done" % holder}
            claimed = True
    except Exception:  # noqa: BLE001
        pass
    try:
        import gps
        g = gps.Gps()
        g.start()
        end = time.time() + secs
        while time.time() < end and not g.fix:
            time.sleep(0.2)
        f, src = g.fix, os.path.basename(g.source or "") or "ttyS0"
        g.stop()
    except Exception as ex:  # noqa: BLE001
        return {"ok": False, "fix": None, "source": "ttyS0", "note": "%s: %s" % (type(ex).__name__, ex)}
    finally:
        if claimed:
            cp0caps.grove_release()
    return {"ok": True, "fix": f, "source": src,     # SDK gps.py: a USB GPS puck or ttyS0
            "note": "" if f else "no NMEA fix: needs a USB GPS or the LoRa-1262 cap, and sky view"}


# ----------------------------------------------------------------- radios
def _wifi_note(drv):
    """How a USB Wi-Fi driver behaves, from the shared mt7612u QUIRKS table."""
    try:
        import mt7612u
        q = mt7612u.quirks_for(drv)
    except Exception:  # noqa: BLE001
        return "monitor-capable"
    if q["monitor_ok"] is False:
        return "monitor mode unreliable, scans only"
    if not q["known"]:
        return "unknown driver, monitor if the phy allows"
    return "monitor-capable" + ("" if q.get("tested") else ", untested here")


def radios():
    """Every radio this device can use right now, for "what radios do you have?".
    {present: [str], absent: [str], notes: [str]}."""
    if FAKE:
        return {"present": ["Wi-Fi wlan0 built-in 2.4 GHz (brcmfmac, no monitor mode)",
                            "Bluetooth hci0 built-in (BLE + classic)",
                            "IR transmit + receive (built-in)",
                            "LoRa-1262 cap: SX1262 LoRa + GPS"],
                "absent": ["USB Wi-Fi adapter (monitor mode)", "RTL-SDR", "HackRF"],
                "notes": ["sample data"]}
    present, absent = [], []
    usb_wifi = False
    for p in sorted(glob.glob("/sys/class/net/*/phy80211")):
        dev = os.path.dirname(p)
        ifname = os.path.basename(dev)
        drv = os.path.basename(os.path.realpath(os.path.join(dev, "device", "driver")))
        if drv == "brcmfmac":
            present.append("Wi-Fi %s built-in 2.4 GHz (%s, no monitor mode)" % (ifname, drv))
        else:
            usb_wifi = True
            present.append("Wi-Fi %s USB adapter (%s, %s)" % (ifname, drv, _wifi_note(drv)))
    if not usb_wifi:
        absent.append("USB Wi-Fi adapter (monitor mode)")
    bt = sorted(os.path.basename(p) for p in glob.glob("/sys/class/bluetooth/hci*"))
    (present if bt else absent).append("Bluetooth %s built-in (BLE + classic)" % ",".join(bt) if bt
                                       else "Bluetooth (no hci adapter)")
    if os.path.exists("/dev/lirc0") or os.path.exists("/dev/lirc1"):
        present.append("IR transmit + receive (built-in)")
    usb, _m = usb_now()
    radio_usb = ("RTL-SDR", "HackRF One", "HackRF", "nRF52840 dongle", "PN532Killer", "Proxmark3")
    for name in dict.fromkeys(radio_usb):
        hit = [u for u in usb if u["name"] == name]
        if hit:
            present.append("%s: %s" % (name, hit[0]["what"]))
        elif name not in ("HackRF", "Proxmark3"):
            absent.append(name)
    cp, err = _deadline(_caps, 4)
    capl, notes = cp if cp else ([], [err] if err else [])
    for name, what, _use in capl:
        present.append("%s: %s" % (name, what))
    attached_cap_names = " ".join(c[0] for c in capl).lower()
    for name in ("LoRa-1262 cap", "CC1101 & NFC cap", "CC1101 cap", "NFC cap"):
        key = name.lower()
        # "cc1101 & nfc cap" already covers the lone CC1101 / NFC names
        if "cc1101 & nfc cap" in attached_cap_names and key in ("cc1101 cap", "nfc cap"):
            continue
        if key not in attached_cap_names:
            absent.append(name)
    return {"present": present, "absent": absent, "notes": notes}


# ----------------------------------------------------------------- fake data
_FAKE_USB = [{"id": "0e8d:7612", "name": "Alfa AWUS036ACM", "what": USB_KIT[0][3], "use": USB_KIT[0][4],
              "where": "USB-A or USB-C, hub port 2", "dev": ["wlan1"], "known": True,
              "product": "802.11ac WLAN", "blocked": False, "hid": False}]
_FAKE_GROVE = {"mode": "safe", "units": [
    {"addr": "0x77", "key": "env", "unit": "ENV Pro", "what": "BME688 temperature, humidity, pressure, gas",
     "use": "cp0-tool sensors read"}]}
