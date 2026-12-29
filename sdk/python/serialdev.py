#!/usr/bin/env python3
"""serialdev: what is on each serial port, from its USB ids, without opening it.

Apps used to hardcode ports (/dev/ttyS0 for GPS, /dev/ttyACM0 for a mesh node,
/dev/ttyS1 for UHF). A USB GPS puck, a Heltec on ttyUSB0 or two boards at once
broke that. This module reads /dev/serial/by-id and sysfs (never opens a port,
needs no pyserial) and matches each tty against one table, so an app asks for a
kind of device instead of a path:

    import serialdev
    p = serialdev.find("gps")         # best match or None
    p["dev"], p["baud"], p["name"]    # '/dev/ttyACM0', 9600, 'u-blox 7 GPS (VK-172)'
    serialdev.find_all("meshtastic")  # every candidate, best first
    serialdev.describe("/dev/ttyUSB0")
    serialdev.list_ports()

Kinds (KINDS): gps, meshtastic, meshcore-capable, geiger-gmc, geiger-radiacode,
uhf, dev-board, generic-usb-serial, internal-uart. Each table row has one `kind`
(what the id surely is) and `also` (what it may be). A bare CP210x/CH340 bridge
is generic-usb-serial that "also" may be a mesh node; find() returns the sure
matches first, then the maybes (strict=True drops the maybes).

Bridges that sit on ESP32 boards (CP210x, CH340, CH9102) are never a GPS maybe:
opening one toggles DTR/RTS and resets a mesh node. A GPS on one of those goes
through gpsd or the GPS_PORT setting.

This table is also the flasher app's board list (flash_table()), so there is one
place to add a USB id.

Rows marked "untested on hardware" in NOTES come from vendor docs and the
meshtastic python lib's supported_device.py, not from a device on our desk.
"""
import glob
import os
import sys

# ---------------------------------------------------------------- kinds
GPS = "gps"
MESHTASTIC = "meshtastic"
MESHCORE = "meshcore-capable"
GEIGER_GMC = "geiger-gmc"
GEIGER_RC = "geiger-radiacode"
UHF = "uhf"
DEV_BOARD = "dev-board"
GENERIC = "generic-usb-serial"
INTERNAL = "internal-uart"
KINDS = (GPS, MESHTASTIC, MESHCORE, GEIGER_GMC, GEIGER_RC, UHF, DEV_BOARD, GENERIC, INTERNAL)

MESH = (MESHTASTIC, MESHCORE)

# Baud a kind talks at when the row itself doesn't say (a maybe-match uses this).
KIND_BAUD = {GPS: 9600, MESHTASTIC: 115200, MESHCORE: 115200, GEIGER_GMC: 57600,
             UHF: 115200, DEV_BOARD: 115200, GENERIC: 115200, INTERNAL: 115200}

# ---------------------------------------------------------------- the table
# One row per USB id. Specific pids before a vendor's "*" row (first match wins).
#   vid, pid    lowercase hex; pid "*" = any product of that vendor
#   name        what the UI shows
#   kind        what the id surely is
#   also        what else it may be (find() returns these after the sure ones)
#   baud        default baud (CDC-ACM devices ignore it)
#   family      flasher: esp32 | rp2040 | nrf52 | samd | avr | serial | "" ; None = not a flash target
#   mode        flasher: app | boot | "" (decide by UF2 drive)
USB_IDS = [
    # vid     pid     name                              kind        also              baud    family    mode
    # -- GPS receivers
    ("1546", "01a5", "u-blox 5 GPS",                    GPS,        (),               9600,   None,     ""),
    ("1546", "01a6", "u-blox 6 GPS",                    GPS,        (),               9600,   None,     ""),
    ("1546", "01a7", "u-blox 7 GPS (VK-172)",           GPS,        (),               9600,   None,     ""),
    ("1546", "01a8", "u-blox 8 GPS",                    GPS,        (),               9600,   None,     ""),
    ("1546", "01a9", "u-blox GNSS (M9/F9)",             GPS,        (),               9600,   None,     ""),
    ("1546", "*",    "u-blox GNSS receiver",            GPS,        (),               9600,   None,     ""),
    ("067b", "2303", "PL2303 serial (GPS puck?)",       GENERIC,    (GPS,),           4800,   None,     ""),
    ("067b", "23a3", "PL2303GC serial (GPS puck?)",     GENERIC,    (GPS,),           4800,   None,     ""),
    # -- radiation
    ("0483", "f123", "RadiaCode 10x",                   GEIGER_RC,  (),               None,   None,     ""),
    # -- mesh nodes with native USB (nRF52 / ESP32-S3)
    ("239a", "8029", "RAK4631 (WisBlock)",              MESHTASTIC, (MESHCORE,),      115200, "nrf52",  "app"),
    ("239a", "0029", "RAK4631 / T-Echo",                MESHTASTIC, (MESHCORE,),      115200, "nrf52",  ""),
    ("303a", "1001", "ESP32 (native USB)",              DEV_BOARD,  MESH,             115200, "esp32",  "app"),
    ("303a", "*",    "ESP32 (Espressif USB)",           DEV_BOARD,  MESH,             115200, "esp32",  "app"),
    # -- dev boards (the flasher's list)
    ("2e8a", "0003", "RP2040 bootloader",               DEV_BOARD,  (),               None,   "rp2040", "boot"),
    ("2e8a", "000f", "RP2350 bootloader",               DEV_BOARD,  (),               None,   "rp2040", "boot"),
    ("2e8a", "*",    "Raspberry Pi Pico",               DEV_BOARD,  (MESHTASTIC,),    115200, "rp2040", "app"),
    ("2886", "0042", "XIAO RP2040",                     DEV_BOARD,  (),               115200, "rp2040", "app"),
    ("2886", "8045", "XIAO nRF52840",                   DEV_BOARD,  MESH,             115200, "nrf52",  "app"),
    ("2886", "8044", "XIAO nRF52840",                   DEV_BOARD,  MESH,             115200, "nrf52",  "app"),
    ("2886", "0045", "XIAO nRF52840 bootloader",        DEV_BOARD,  (),               None,   "nrf52",  "boot"),
    ("2886", "0044", "XIAO nRF52840 bootloader",        DEV_BOARD,  (),               None,   "nrf52",  "boot"),
    ("2886", "802f", "XIAO SAMD21",                     DEV_BOARD,  (),               115200, "samd",   "app"),
    ("2886", "002f", "XIAO SAMD21 bootloader",          DEV_BOARD,  (),               None,   "samd",   "boot"),
    ("2886", "0059", "XIAO ESP32-S3",                   DEV_BOARD,  MESH,             115200, "esp32",  "app"),
    ("2886", "*",    "Seeed board",                     DEV_BOARD,  (),               115200, "",       ""),
    ("239a", "*",    "Adafruit board",                  DEV_BOARD,  (),               115200, "",       ""),
    ("1915", "*",    "nRF52840 board",                  DEV_BOARD,  (),               115200, "nrf52",  ""),
    ("2341", "*",    "Arduino",                         DEV_BOARD,  (),               115200, "avr",    "app"),
    ("2a03", "*",    "Arduino",                         DEV_BOARD,  (),               115200, "avr",    "app"),
    # -- bare USB-serial bridges: the chip is known, the board behind it isn't
    ("10c4", "ea60", "CP210x serial board",             GENERIC,    MESH + (UHF,),    115200, "serial", "app"),
    ("1a86", "7523", "CH340 serial board",              GENERIC,    (GEIGER_GMC,) + MESH + (UHF,), 115200, "serial", "app"),
    ("1a86", "55d4", "CH9102 serial board",             GENERIC,    MESH,             115200, "serial", "app"),
    ("0403", "6001", "FTDI serial board",               GENERIC,    (UHF,),           115200, "serial", "app"),
    ("0403", "6015", "FTDI serial board",               GENERIC,    (UHF,),           115200, "serial", "app"),
]

# USB manufacturer/product text -> a sure kind. Checked before the id table,
# because a vendor string names the board while the id often names only the
# bridge chip. Lowercase substrings of "<manufacturer> <product>".
#   needle            kind        also          name                         baud
STRING_RULES = [
    ("u-blox",         GPS,        (),           "u-blox GNSS receiver",      9600),
    ("gnss",           GPS,        (),           "GNSS receiver",             9600),
    ("gps",            GPS,        (),           "GPS receiver",              9600),
    ("wiscore",        MESHTASTIC, (MESHCORE,),  "RAK4631 (WisBlock)",        115200),
    ("rak4631",        MESHTASTIC, (MESHCORE,),  "RAK4631 (WisBlock)",        115200),
    ("t-echo",         MESHTASTIC, (MESHCORE,),  "LilyGO T-Echo",             115200),
    ("ttgo_eink",      MESHTASTIC, (MESHCORE,),  "LilyGO T-Echo",             115200),
    ("wio tracker",    MESHTASTIC, (MESHCORE,),  "Seeed Wio Tracker",         115200),
    ("t1000",          MESHTASTIC, (MESHCORE,),  "Seeed SenseCAP T1000-E",    115200),
    ("heltec",         MESHTASTIC, (MESHCORE,),  "Heltec LoRa board",         115200),
    ("t-beam",         MESHTASTIC, (MESHCORE,),  "LilyGO T-Beam",             115200),
    ("tbeam",          MESHTASTIC, (MESHCORE,),  "LilyGO T-Beam",             115200),
    ("meshtastic",     MESHTASTIC, (MESHCORE,),  "Meshtastic node",           115200),
    ("meshcore",       MESHCORE,   (),           "MeshCore node",             115200),
    ("gq gmc",         GEIGER_GMC, (),           "GQ GMC Geiger counter",     57600),
    ("gmc-",           GEIGER_GMC, (),           "GQ GMC Geiger counter",     57600),
    ("uhf",            UHF,        (),           "UHF RFID reader",           115200),
]

# The Zero's own UARTs (not USB). Listed only with list_ports(internal=True).
INTERNAL_UARTS = {
    "ttyS0": ("cap UART G14/G15 (LoRa-1262 GPS)", 115200),
    "ttyS1": ("Grove/EXT UART", 115200),
}

NOTES = {
    "untested on hardware": [
        "RAK4631, T-Echo, Wio Tracker, T1000-E, Heltec, T-Beam rows and strings "
        "(ids from meshtastic/python supported_device.py)",
        "PL2303 as a GPS maybe (BU-353 class pucks, 4800 baud)",
        "GQ GMC strings and 57600 baud (GMC-300/320; GMC-500/600 talk 115200)",
        "RadiaCode 0483:f123 (USB bulk, not a tty: use the radiacode lib)",
        "UHF string match (no USB UHF reader on the desk)",
    ],
}

TTY_GLOBS = ("ttyACM*", "ttyUSB*")


# ---------------------------------------------------------------- classification
def _row_lookup(vid, pid):
    vid, pid = (vid or "").lower(), (pid or "").lower()
    for row in USB_IDS:
        if row[0] == vid and (row[1] == pid or row[1] == "*"):
            return row
    return None


def classify(vid="", pid="", manufacturer="", product=""):
    """USB descriptor -> {kind, also, name, baud}. Pure; never raises."""
    text = ("%s %s" % (manufacturer or "", product or "")).lower()
    for needle, kind, also, name, baud in STRING_RULES:
        if needle in text:
            return {"kind": kind, "also": tuple(also), "name": name, "baud": baud}
    row = _row_lookup(vid, pid)
    if row:
        name = row[2]
        if row[2] in ("Seeed board", "Adafruit board", "nRF52840 board") and product:
            name = product
        return {"kind": row[3], "also": tuple(row[4]), "name": name,
                "baud": row[5] or KIND_BAUD.get(row[3])}
    return {"kind": GENERIC, "also": (), "name": product or "USB serial device",
            "baud": KIND_BAUD[GENERIC]}


def flash_table():
    """[(vid, pid, name, family, mode)] for the flasher app (boards.KNOWN)."""
    return [(r[0], r[1], r[2], r[6], r[7]) for r in USB_IDS if r[6] is not None]


def not_flash_targets():
    """{(vid, pid)} of known devices that are never flashed (GPS pucks, Geiger
    counters), so the flasher can leave them off its board list."""
    return {(r[0], r[1]) for r in USB_IDS
            if r[6] is None and r[1] != "*" and r[3] in (GPS, GEIGER_GMC, GEIGER_RC)}


# ---------------------------------------------------------------- sysfs
def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def usb_attrs(ttyname, sys_root="/sys/class/tty"):
    """USB descriptor of a tty ('ttyACM0'): climbs from /sys/class/tty/<n>/device
    to the usb_device node. {} for a non-USB tty."""
    base = os.path.join(sys_root, ttyname, "device")
    if not os.path.exists(base):
        return {}
    d = os.path.realpath(base)
    for _ in range(8):
        if os.path.exists(os.path.join(d, "idVendor")):
            return {"vid": _read(os.path.join(d, "idVendor")).lower(),
                    "pid": _read(os.path.join(d, "idProduct")).lower(),
                    "manufacturer": _read(os.path.join(d, "manufacturer")),
                    "product": _read(os.path.join(d, "product")),
                    "serial": _read(os.path.join(d, "serial"))}
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return {}


def _by_id_map(dev_root):
    """{realpath of /dev/ttyX: /dev/serial/by-id/<name>}"""
    out = {}
    d = os.path.join(dev_root, "serial", "by-id")
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for n in names:
        p = os.path.join(d, n)
        out.setdefault(os.path.realpath(p), p)
    return out


def _port(dev, attrs, by_id=None):
    name = os.path.basename(dev)
    if not attrs and name in INTERNAL_UARTS:
        label, baud = INTERNAL_UARTS[name]
        c = {"kind": INTERNAL, "also": (), "name": label, "baud": baud}
    elif not attrs:
        c = {"kind": GENERIC, "also": (), "name": "serial port", "baud": KIND_BAUD[GENERIC]}
    else:
        c = classify(attrs.get("vid"), attrs.get("pid"),
                     attrs.get("manufacturer"), attrs.get("product"))
    p = {"dev": dev, "by_id": by_id, "usb": bool(attrs),
         "vid": attrs.get("vid", ""), "pid": attrs.get("pid", ""),
         "manufacturer": attrs.get("manufacturer", ""), "product": attrs.get("product", ""),
         "serial": attrs.get("serial", "")}
    p.update(c)
    p["label"] = "%s on %s" % (p["name"], name)
    return p


def list_ports(dev_root="/dev", sys_root="/sys/class/tty", internal=False):
    """Every USB serial port now (plus the Zero's own UARTs with internal=True),
    classified, sorted by device name. Read-only; never opens a port or raises."""
    try:
        by_id = _by_id_map(dev_root)
        devs = {}                                # realpath -> the path we report
        for pat in TTY_GLOBS:
            for p in glob.glob(os.path.join(dev_root, pat)):
                devs.setdefault(os.path.realpath(p), p)
        for real in by_id:                       # a by-id link whose tty glob missed
            if os.path.basename(real).startswith(("ttyACM", "ttyUSB")):
                devs.setdefault(real, real)
        if internal:
            for n in INTERNAL_UARTS:
                p = os.path.join(dev_root, n)
                if os.path.exists(p):
                    devs.setdefault(os.path.realpath(p), p)
    except Exception:  # noqa: BLE001 - detection must never crash an app
        return []
    out = []
    for dev in sorted(devs.values(), key=os.path.basename):
        try:
            attrs = usb_attrs(os.path.basename(dev), sys_root)
        except Exception:  # noqa: BLE001
            attrs = {}
        out.append(_port(dev, attrs, by_id.get(os.path.realpath(dev))))
    return out


def describe(port, dev_root="/dev", sys_root="/sys/class/tty"):
    """One port (a /dev/ttyX path, a /dev/serial/by-id link or a bare 'ttyACM0')
    -> the same dict list_ports() gives. Works for ports that are absent too."""
    if "/" not in port:
        port = os.path.join(dev_root, port)
    real = os.path.realpath(port)
    attrs = usb_attrs(os.path.basename(real), sys_root) if os.path.exists(real) else {}
    by_id = port if "/by-id/" in port else _by_id_map(dev_root).get(real)
    p = _port(real if os.path.exists(real) else port, attrs, by_id)
    return p


def find_all(kind, strict=False, ports=None):
    """Ports that are (or with strict=False, may be) `kind`, best first: sure
    matches, then maybes, each in device order. Each dict's "baud" is the baud
    for that kind."""
    if ports is None:
        ports = list_ports()
    sure, maybe = [], []
    for p in ports:
        if p["kind"] == kind:
            sure.append(dict(p))
        elif not strict and kind in p.get("also", ()):
            q = dict(p)
            if not (kind == GPS and q["kind"] == GENERIC):   # PL2303 rows carry a GPS baud
                q["baud"] = KIND_BAUD.get(kind, q.get("baud"))
            q["maybe"] = True
            maybe.append(q)
    return sure + maybe


def find(kind, strict=False, ports=None):
    """The best port for `kind`, or None."""
    hits = find_all(kind, strict, ports)
    return hits[0] if hits else None


# ---------------------------------------------------------------- selftest
def _fake_tree(root, devices):
    """Build a fake /dev + /sys/class/tty under `root`. devices: {ttyname:
    {vid, pid, manufacturer?, product?} or None (a non-USB UART)}."""
    dev_root = os.path.join(root, "dev")
    sys_root = os.path.join(root, "sys", "class", "tty")
    usb_root = os.path.join(root, "sys", "devices", "usb1")
    os.makedirs(os.path.join(dev_root, "serial", "by-id"), exist_ok=True)
    os.makedirs(sys_root, exist_ok=True)
    for i, (tty, d) in enumerate(sorted(devices.items())):
        open(os.path.join(dev_root, tty), "w").close()
        if d is None:
            continue
        udev = os.path.join(usb_root, "1-%d" % (i + 1))
        iface = os.path.join(udev, "1-%d:1.0" % (i + 1), tty)
        os.makedirs(iface, exist_ok=True)
        for key, fname in (("vid", "idVendor"), ("pid", "idProduct"),
                           ("manufacturer", "manufacturer"), ("product", "product")):
            with open(os.path.join(udev, fname), "w") as f:
                f.write(d.get(key, "") + "\n")
        os.makedirs(os.path.join(sys_root, tty), exist_ok=True)
        os.symlink(iface, os.path.join(sys_root, tty, "device"))
        os.symlink(os.path.join(dev_root, tty),
                   os.path.join(dev_root, "serial", "by-id",
                                "usb-%s-if00" % "".join(
                                    c if c.isalnum() else "_" for c in (d.get("product") or tty))))
    return dev_root, sys_root


def selftest():
    import tempfile
    ok = True

    def ck(name, cond):
        nonlocal ok
        print("%s  %s" % ("ok  " if cond else "FAIL", name))
        ok = ok and bool(cond)

    # classification table
    ck("u-blox 7 is gps", classify("1546", "01a7")["kind"] == GPS)
    ck("u-blox any pid is gps", classify("1546", "0502")["kind"] == GPS)
    ck("RAK4631 is meshtastic", classify("239a", "8029")["kind"] == MESHTASTIC)
    ck("RAK4631 may run meshcore", MESHCORE in classify("239a", "8029")["also"])
    ck("CP210x is generic, maybe mesh", classify("10c4", "ea60")["kind"] == GENERIC
       and MESHTASTIC in classify("10c4", "ea60")["also"])
    ck("CP210x is never a gps maybe", GPS not in classify("10c4", "ea60")["also"])
    ck("CH340 may be a GMC", GEIGER_GMC in classify("1a86", "7523")["also"])
    ck("CH9102 may be mesh (T-Beam)", MESHTASTIC in classify("1a86", "55d4")["also"])
    ck("RadiaCode", classify("0483", "f123")["kind"] == GEIGER_RC)
    ck("product string beats bridge id", classify("10c4", "ea60", "Silicon Labs",
                                                  "HELTEC WiFi LoRa 32")["kind"] == MESHTASTIC)
    ck("GNSS string on a CH340", classify("1a86", "7523", "", "GNSS receiver")["kind"] == GPS)
    ck("GMC string", classify("1a86", "7523", "", "GQ GMC-320")["kind"] == GEIGER_GMC)
    ck("unknown id is generic, no maybes", classify("dead", "beef") == {
        "kind": GENERIC, "also": (), "name": "USB serial device", "baud": 115200})
    ck("Seeed wildcard takes the product name",
       classify("2886", "1234", "", "Wio Tracker L1")["name"] == "Seeed Wio Tracker")
    ck("flash table keeps XIAO RP2040", ("2886", "0042", "XIAO RP2040", "rp2040", "app") in flash_table())
    ck("flash table drops GPS pucks", all(r[0] != "1546" for r in flash_table()))
    ck("GPS pucks are not flash targets", ("1546", "01a7") in not_flash_targets())
    ck("every kind is known", all(r[3] in KINDS and all(a in KINDS for a in r[4]) for r in USB_IDS))

    # sysfs + by-id walk
    with tempfile.TemporaryDirectory() as tmp:
        dev_root, sys_root = _fake_tree(tmp, {
            "ttyACM0": {"vid": "303a", "pid": "1001", "product": "USB JTAG/serial debug unit"},
            "ttyACM1": {"vid": "1546", "pid": "01a7", "manufacturer": "u-blox AG",
                        "product": "u-blox 7 - GPS/GNSS Receiver"},
            "ttyUSB0": {"vid": "10c4", "pid": "ea60", "product": "CP2102 USB to UART Bridge Controller"},
            "ttyUSB1": {"vid": "239a", "pid": "8029", "manufacturer": "RAKwireless",
                        "product": "WisCore RAK4631 Board"},
            "ttyS0": None,
        })
        ports = list_ports(dev_root, sys_root)
        devs = [os.path.basename(p["dev"]) for p in ports]
        ck("lists USB ttys only by default", devs == ["ttyACM0", "ttyACM1", "ttyUSB0", "ttyUSB1"])
        ck("internal=True adds ttyS0",
           "ttyS0" in [os.path.basename(p["dev"]) for p in list_ports(dev_root, sys_root, internal=True)])
        g = find("gps", ports=ports)
        ck("find gps -> the u-blox", g and g["dev"].endswith("ttyACM1") and g["baud"] == 9600)
        ck("by-id link recorded", g and g["by_id"] and "/by-id/" in g["by_id"])
        m = find_all("meshtastic", ports=ports)
        ck("meshtastic: RAK first, then maybes",
           [os.path.basename(p["dev"]) for p in m] == ["ttyUSB1", "ttyACM0", "ttyUSB0"])
        ck("strict meshtastic -> RAK only", len(find_all("meshtastic", strict=True, ports=ports)) == 1)
        ck("uhf strict finds nothing", find("uhf", strict=True, ports=ports) is None)
        d = describe(os.path.join(dev_root, "ttyUSB0"), dev_root, sys_root)
        ck("describe CP210x", d["kind"] == GENERIC and d["vid"] == "10c4")
        d0 = describe("ttyS0", dev_root, sys_root)
        ck("describe ttyS0 = internal cap UART", d0["kind"] == INTERNAL and d0["baud"] == 115200)
        ck("missing tree -> []", list_ports(os.path.join(tmp, "nope"), sys_root) == [])
    print("serialdev selftest %s" % ("OK" if ok else "FAILED"))
    return 0 if ok else 1


# ---------------------------------------------------------------- CLI
def _main(argv):
    cmd = argv[1] if len(argv) > 1 else "list"
    if cmd == "selftest":
        return selftest()
    if cmd == "list":
        for p in list_ports(internal=True):
            extra = " (maybe %s)" % ", ".join(p["also"]) if p["also"] else ""
            print("%-14s %-18s %s:%s  %s%s" % (p["dev"], p["kind"], p["vid"] or "----",
                                             p["pid"] or "----", p["name"], extra))
        return 0
    if cmd == "find" and len(argv) > 2:
        hits = find_all(argv[2], strict="--strict" in argv)
        for p in hits:
            print("%s %s %s%s" % (p["dev"], p["baud"], p["name"], " (maybe)" if p.get("maybe") else ""))
        return 0 if hits else 1
    if cmd == "describe" and len(argv) > 2:
        import json
        print(json.dumps(describe(argv[2]), indent=2))
        return 0
    print("usage: serialdev.py [list | find KIND [--strict] | describe PORT | selftest]",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
