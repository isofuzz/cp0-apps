"""usbdev.py -- classify the USB CDC-ACM serial devices attached to the Zero.

The nfc app has to tell three very different things apart on the *same* /dev/ttyACM*
node: a PN532Killer (QinHeng CH340, VID 1a86:55d3), a Proxmark3 (Easy / RDV4), and
a Proxmark5. If a Proxmark is fed the PN532 UART frames the killer path speaks, it
answers garbage and the app falls back to "no reader" -- so detection MUST classify
the node BEFORE a backend opens it.

Source of truth = the Proxmark firmware's own USB string descriptor
(common_arm/usb/usb_cdc_desc.c in RfidResearchGroup/proxmark3):

    StrManufacturer = "proxmark.org"      # same for EVERY Proxmark; comment says
                                          # "Don't change this" (ModemManager keys on it)
    StrProduct      = "proxmark3"         # or "proxmark5" when built -DPM5
                                          # comment: "pm3 --list reads this to tell a PM3 from a PM5"

This is exactly how the stock `pm3` launcher detects a Proxmark on Linux: it reads
the USB manufacturer string ("ID_VENDOR=proxmark.org" / sysfs `manufacturer`), NOT
the VID/PID. We mirror that, and keep the registered VID/PID pairs as a fallback.

    import usbdev
    for d in usbdev.acm_devices():
        d["dev"]    # /dev/ttyACM0
        d["kind"]   # "proxmark" | "killer" | "serial"
        d["model"]  # "pm3" | "pm5" | None
"""
import glob
import os

# proxmark.org-registered USB VID:PID pairs (lowercase hex, no 0x). The firmware
# descriptor in the Iceman fork hard-codes 9ac4:4b8f; real ProxGrind/Lab401 units
# ship 2d2d:504d, and 502d:502d is the older pair. The stock udev blacklist
# (driver/77-pm3-usb-device-blacklist-*.rules) and the pm3 launcher match all three.
PROXMARK_IDS = {("9ac4", "4b8f"), ("2d2d", "504d"), ("502d", "502d")}
CH340_IDS = {("1a86", "55d3"), ("1a86", "7523"), ("1a86", "5523")}  # QinHeng CH34x (the killer)


def _read_attr(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def usb_attrs(ttyname, tty_root="/sys/class/tty"):
    """USB descriptor attrs for a tty (by name, e.g. 'ttyACM0'), or {} if not a USB
    device. Climbs /sys/class/tty/<name>/device/.. until the node carrying idVendor
    (the usb_device), reading idVendor/idProduct/manufacturer/product/serial. This is
    the same sysfs walk the stock pm3 launcher does for `manufacturer`."""
    base = os.path.join(tty_root, ttyname, "device")
    if not os.path.exists(base):
        return {}
    d = os.path.realpath(base)
    for _ in range(8):
        if os.path.exists(os.path.join(d, "idVendor")) and os.path.exists(os.path.join(d, "idProduct")):
            return {
                "idVendor": _read_attr(os.path.join(d, "idVendor")).lower(),
                "idProduct": _read_attr(os.path.join(d, "idProduct")).lower(),
                "manufacturer": _read_attr(os.path.join(d, "manufacturer")),
                "product": _read_attr(os.path.join(d, "product")),
                "serial": _read_attr(os.path.join(d, "serial")),
            }
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return {}


def classify(attrs):
    """(kind, model) from USB descriptor attrs. kind: 'proxmark' | 'killer' | 'serial';
    model: 'pm3' | 'pm5' | None. A Proxmark is identified primarily by its manufacturer
    string 'proxmark.org' (what the stock client uses), with the VID/PID pairs as a
    fallback; the pm3-vs-pm5 split is the product string ('proxmark5' -> pm5)."""
    man = (attrs.get("manufacturer") or "").strip().lower()
    prod = (attrs.get("product") or "").strip().lower()
    vid = (attrs.get("idVendor") or "").lower()
    pid = (attrs.get("idProduct") or "").lower()

    is_pm = (man == "proxmark.org") or ((vid, pid) in PROXMARK_IDS)
    if is_pm:
        model = "pm5" if "proxmark5" in prod or prod.endswith("5") else "pm3"
        return "proxmark", model

    if (vid, pid) in CH340_IDS or vid == "1a86" or "qinheng" in man or man == "wch.cn":
        return "killer", None

    return "serial", None


def acm_devices(dev_glob="/dev/ttyACM*", tty_root="/sys/class/tty"):
    """Every /dev/ttyACM* right now, classified. [{dev, kind, model, attrs}, ...],
    sorted by device name. Pure read-only sysfs; never opens the port, never raises."""
    out = []
    try:
        devs = sorted(glob.glob(dev_glob))
    except Exception:  # noqa: BLE001
        devs = []
    for dev in devs:
        name = os.path.basename(dev)
        try:
            attrs = usb_attrs(name, tty_root=tty_root)
            kind, model = classify(attrs)
        except Exception:  # noqa: BLE001 - detection must never crash the app
            attrs, kind, model = {}, "serial", None
        out.append({"dev": dev, "kind": kind, "model": model, "attrs": attrs})
    return out


def proxmark_ports(dev_glob="/dev/ttyACM*", tty_root="/sys/class/tty"):
    """[(dev, model)] for every attached Proxmark (model 'pm3'/'pm5'), in port order."""
    return [(d["dev"], d["model"]) for d in acm_devices(dev_glob, tty_root) if d["kind"] == "proxmark"]


if __name__ == "__main__":
    import json
    print(json.dumps(acm_devices(), indent=2))
