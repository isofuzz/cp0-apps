#!/usr/bin/env python3
"""findcam: find hidden Wi-Fi cameras and Flock Safety ALPR cameras.

(Formerly `spycam`. SPYCAM_* settings are still read as fallbacks for the
FINDCAM_* names.)

Two threats. Indoors: a cheap Wi-Fi camera hidden in a smoke detector, clock,
charger or picture frame, streaming a rental room to someone's phone.
Outdoors: Flock Safety automatic licence-plate readers (ALPR) on poles, which
log every passing car. Both leave traces on the air. findcam collects the
evidence and judges every device it sees as CLEAR / SUSPECT / ALERT with a
plain-English reason:

  1. Air, onboard radio (always works). A normal NetworkManager scan of the
     access points around you. A camera often runs its own access point while
     it waits to be set up ("IPC-8F2A61", "MV31418526" (V380), "Tapo_Cam_7C21",
     "HDWiFiCam..."), and many cameras carry their maker's hardware address
     (Hikvision, Dahua, Wyze, Reolink...). Both are matched against two tables
     below, CAMERA_SSIDS and CAMERA_VENDORS; edit them freely.
  2. Air, a USB Wi-Fi adapter in monitor mode (if plugged in; any chipset
     mt7612u.find_iface accepts, the code calls it "alfa"). tshark counts the bytes every
     STATION uploads (data frames heading to the access point, ToDS) and its
     signal. A camera streams video upstream all the time, steadily; a phone or
     laptop is bursty. A station that uploads at a sustained, low-variance rate
     for long enough is a camera candidate, and a camera maker's address makes
     it stronger. Hops 1/6/11, plus 5 GHz when the adapter's driver handles it
     (mt7612u.scan_channels); looking at one AP locks its channel.
     Only seconds the radio actually spent on a station's channel are counted.
     The same tshark process also takes probe requests (one BPF filter, so
     the CM0 runs one dissector): who sends them, wildcard or not, and the
     IE fingerprint, for the Flock signatures below.
  3. LAN (if the Zero is joined to the network, e.g. the rental's Wi-Fi).
     arp-scan of our own /24 (never wider) with vendor names, then a light nmap
     probe of the camera ports on each host. An open RTSP or ONVIF port is an
     ALERT on its own.
  4. Bluetooth LE (BlueZ via the SDK's blescan). Flock's solar battery packs
     and Raven gunshot sensors advertise over BLE; see the Flock section.
  5. Known ALPR locations (offline). `cli.py fetch-alpr --country US` pulls
     every ALPR mapped in OpenStreetMap for a whole country (DeFlock's data)
     into ~/.local/share/findcam/alpr.json; with a GPS fix the app lists the
     nearest ones with distance and a bearing arrow.

Flock Safety detection (sources, verified against the code, 2026-12-20)
-----------------------------------------------------------------------
  * flock-you, colonelpanichacks/flock-you @ main (2026-11-03), main.cpp and
    datasets/firmware_derived_signatures.md, NitekryDPaul_wifi_ouis.md:
      - SSID "Flock-XXXXXX" (last 6 hex of the camera's Wi-Fi MAC; built in
        the camera firmware's WifiApService) and bare "Flock". flock-you's
        README says the setup AP was turned off fleet-wide (~Dec 2025), so
        expect this mostly on old units. ALERT / SUSPECT.
      - OUI b4:1e:52 = Flock Safety (IEEE MA-L; confirmed in Wireshark's
        manuf file). ALERT.
      - 32 "community" OUIs (@NitekryDPaul, DeFlockJoplin): Liteon, USI,
        Silicon Labs, Espressif and Samsung module prefixes, plus 00:03:7f
        (Qualcomm Atheros QCA9377 firmware default MAC). These are contract
        manufacturers that also ship laptops and plugs, so alone they're weak
        (tag "flock?"). With a WILDCARD probe request (the cameras probe
        every ~125 ms, channel-hopping) it's SUSPECT (flock-you tier 3); with
        the probe IE fingerprint too it's ALERT (tier 4). 82:6b:f2 is
        locally administered, so the Flock OUI match never skips "private"
        MACs.
      - Probe IE fingerprint: flock-you's "2,12,127,221:506f9a16030103,45,
        191,221:0050f208000000" (tag list from DeFlockJoplin drive tests).
        tshark can't rebuild that exact ESP32-parsed string, so findcam
        matches its stable core: vendor IEs 50:6f:9a type 0x16 AND
        00:50:f2 type 0x08, plus HT (45) and VHT (191) capabilities.
      - BLE (firmware dump): name "Penguin-" + 10 digits or "FS Ext Battery"
        (Flock battery pack) ALERT; a bare 10-digit name SUSPECT; company
        ID 0x09C8 in manufacturer data (XUNTONG, confirmed in the Bluetooth
        SIG company list) SUSPECT; advertised service
        e8ccbb38-9532-46a8-9fe5-1814df172e6f (Flock accessory GATT) ALERT;
        16-bit services 0x3100-0x3500 (Raven gunshot sensor; not SIG-
        assigned) SUSPECT for one, ALERT for two or more; "DfuTarg" / Nordic
        legacy DFU service 00001530-1212-efde-1523-785feabcd123 weak (every
        Nordic chip in bootloader mode uses them).
  * flock-you @ 1d1a598 (2026-04-17), src/main.cpp: BLE name substrings
    "Flock" and "Pigvision" (SUSPECT; dropped from the current firmware, no
    stated source) and SoundThinking/ShotSpotter OUI d4:11:d6 (IEEE:
    "ShotSpotter, Inc.", tag "gunshot", ALERT).
  * DeFlock (FoggedLens/deflock, serverless/alpr_cache): the Overpass query
    node["man_made"="surveillance"]["surveillance:type"="ALPR"]; OSM wiki
    Tag:surveillance:type=ALPR for manufacturer=Flock Safety
    (manufacturer:wikidata=Q108485435), operator, direction.
  Not implemented: flock-you's addr1/addr3 "echo" matches (APs answering a
  camera; noisy) and Bluetooth Classic names (msm8953_32 / Android; too
  generic). Flock cameras upload over LTE, not Wi-Fi, so a camera that's
  asleep between probe bursts is invisible on the air.

Locate: pick a flagged device and walk toward it: a big signal meter, a
warmer/colder trend and a beep whose pitch rises with the signal.

What it is and isn't: the air part is passive. It never deauths, associates
or joins anything (the BlueZ scan may send BLE scan requests, which carry
only our adapter address). The LAN part is opt-in and active but polite
(ARP who-has requests plus a timed port probe of a handful of ports, only on
the network you joined). It can't see cameras that only record to an SD card,
cameras on a wired network you aren't on, or anything not on 2.4 GHz channels
1/6/11 (and 5 GHz APs only if the onboard radio scans them).

"mine": devices you own (your Arlo base, your doorbell) can be marked mine on
the detail screen; they're stored by MAC in ~/.local/share/findcam/mine.json,
drop to CLEAR and sort to the bottom.

Nothing here draws; main.py and cli.py import it. Headless without CP0_REAL a
built-in sample room (a Hikvision setup AP, a V380 AP, a Wyze cam and a cheap
RTSP cam streaming, a phone, a smart plug, plus a street with Flock gear and
an ESP32-CAM) stands in and no tool, D-Bus call or network request ever runs.
"""
import array
import bisect
import collections
import csv
import io
import ipaddress
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time

_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import wifiscan                 # noqa: E402  onboard nmcli scan (SDK)
import mt7612u as mt            # noqa: E402  USB Wi-Fi adapter monitor mode (SDK)
import blescan                  # noqa: E402  BlueZ advert reader (SDK, lazy dbus)
import gps as gpsmod            # noqa: E402  gpsd / USB GPS / LoRa-cap reader (SDK)

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
    _setting = cp0.setting
except Exception:  # noqa: BLE001  (no PIL on a bare computer)
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

    def _setting(name, default=None):
        return os.environ.get("CP0_" + name) or default

_DN = subprocess.DEVNULL
LEVELS = ("CLEAR", "SUSPECT", "ALERT")
OUI_PATH = "/usr/share/arp-scan/ieee-oui.txt"


def cfg(name, default=None):
    """A findcam setting: FINDCAM_<name>, else the old SPYCAM_<name>; UNITS and
    COUNTRY fall back to the shared settings of the same name."""
    v = _setting("FINDCAM_" + name) or _setting("SPYCAM_" + name)
    if not v and name in SHARED:
        v = _setting(name)
    return v or default


SHARED = ("UNITS", "COUNTRY")


def data_dir():
    """~/.local/share/findcam (FINDCAM_DATA overrides, for tests). Files from
    the old ~/.local/share/spycam are copied over once if present."""
    d = os.environ.get("FINDCAM_DATA") or os.path.join(
        os.path.expanduser("~"), ".local", "share", "findcam")
    old = os.path.join(os.path.expanduser("~"), ".local", "share", "spycam")
    if not os.environ.get("FINDCAM_DATA") and not os.path.isdir(d) and os.path.isdir(old):
        try:
            shutil.copytree(old, d)
        except OSError:
            pass
    return d

# ================================================================ edit me
# Camera makers, matched as a whole word against the OUI vendor name.
#   "cam"  the maker sells (mostly) cameras/doorbells: strong evidence (2 pts)
#   "iot"  chip/module/brand found in cheap cams but also in plugs, bulbs,
#          vacuums: weak evidence (1 pt, and weak evidence never adds past 1)
# Google/Nest and TP-Link (Tapo) are skipped on purpose: their addresses are
# shared with phones, speakers and routers, so they'd only add noise.
CAMERA_VENDORS = {
    "hikvision": ("Hikvision", "cam"),
    "ezviz": ("EZVIZ", "cam"),
    "dahua": ("Dahua", "cam"),
    "imou": ("Imou", "cam"),
    "uniview": ("Uniview", "cam"),
    "reolink": ("Reolink", "cam"),
    "wyze": ("Wyze", "cam"),
    "ring llc": ("Ring", "cam"),
    "arlo": ("Arlo", "cam"),
    "immedia semiconductor": ("Blink", "cam"),
    "eufy": ("eufy", "cam"),
    "anker innovations": ("eufy/Anker", "cam"),
    "axis communications": ("Axis", "cam"),
    "hanwha": ("Hanwha", "cam"),
    "samsung techwin": ("Hanwha", "cam"),
    "vivotek": ("Vivotek", "cam"),
    "foscam": ("Foscam", "cam"),
    "amcrest": ("Amcrest", "cam"),
    "lorex": ("Lorex", "cam"),
    "swann": ("Swann", "cam"),
    "xiaoyi": ("YI", "cam"),
    "wansview": ("Wansview", "cam"),
    "zmodo": ("Zmodo", "cam"),
    "canary connect": ("Canary", "cam"),
    "meari": ("Meari", "cam"),
    "imilab": ("IMILAB", "cam"),
    "milesight": ("Milesight", "cam"),
    "tiandy": ("Tiandy", "cam"),
    "geovision": ("GeoVision", "cam"),
    "espressif": ("Espressif", "iot"),
    "tuya": ("Tuya", "iot"),
    "beken": ("Beken", "iot"),
    "anyka": ("Anyka", "iot"),
    "hisilicon": ("HiSilicon", "iot"),
    "ingenic": ("Ingenic", "iot"),
    "sigmastar": ("SigmaStar", "iot"),
    "altobeam": ("AltoBeam", "iot"),
    "xiaomi": ("Xiaomi", "iot"),
    "bilian": ("Bilian", "iot"),
    "fn-link": ("Fn-Link", "iot"),
    "ai-thinker": ("Ai-Thinker", "iot"),
    "gaoshengda": ("Gaoshengda", "iot"),
}

# Camera setup-mode / default network names (case-insensitive regex, searched).
CAMERA_SSIDS = {
    r"ipcam": ("ipcam", "cam"),
    r"^ipc[-_ ]?[0-9a-f]": ("IPC setup", "cam"),
    r"hd[-_ ]?wifi[-_ ]?cam": ("HDWiFiCam", "cam"),
    r"smart[-_ ]?cam": ("smart cam", "cam"),
    r"^cam[-_]": ("CAM_ setup", "cam"),
    r"^mv\d{6,}": ("V380 (MV)", "cam"),
    r"v380": ("V380", "cam"),
    r"xmeye|^xm[-_]": ("XMEye", "cam"),
    r"^yi[-_]": ("YI cam", "cam"),
    r"wansview": ("Wansview", "cam"),
    r"^tapo[-_ ]?cam": ("Tapo cam", "cam"),
    r"^ezviz[-_]": ("EZVIZ", "cam"),
    r"^(chuangmi|isa|mijia)[-_]camera": ("Xiaomi cam", "cam"),
    r"^ring[-_ ]?setup|^ring[-_][0-9a-f]{4,}$": ("Ring setup", "cam"),
    r"^blink[-_]": ("Blink", "cam"),
    r"^ntgr_vmb_": ("Arlo base", "cam"),
    r"^(reolink|imou|lechange|dahua|hikvision|hik[-_])": ("cam brand", "cam"),
    r"wifi[-_ ]?cam|p2p[-_ ]?cam|mini[-_ ]?cam|spy[-_ ]?cam|hidden[-_ ]?cam"
    r"|nanny[-_ ]?cam|^camera[-_ ]|lookcam": ("cam name", "cam"),
    r"esp[-_ ]?32[-_ ]?cam|^esp[-_ ]?cam": ("ESP32-CAM", "cam"),
    r"^esp[-_]?[0-9a-f]{4,}": ("ESP default", "iot"),
    r"^smartlife[-_]": ("SmartLife", "iot"),
    r"^tuya": ("Tuya setup", "iot"),
    r"^(geeni|merkury)": ("Geeni", "iot"),
}

# Camera ports probed on the LAN: port -> (tag, points, reason). 3 = ALERT alone.
CAMERA_PORTS = {
    554: ("rtsp", 3, "RTSP video stream port 554 is open"),
    8554: ("rtsp", 3, "RTSP video stream port 8554 is open"),
    8899: ("onvif", 3, "ONVIF camera-control port 8899 is open"),
    37777: ("dahua", 2, "Dahua camera/DVR port 37777 is open"),
    34567: ("xmeye", 2, "XMEye camera port 34567 is open"),
    8000: ("8000", 1, "port 8000 open (Hikvision SDK, but many apps use it)"),
    6668: ("tuya", 1, "Tuya smart-device port 6668 (plugs use it too)"),
    1935: ("rtmp", 1, "RTMP streaming port 1935 is open"),
}

# ---------------------------------------------------------------- Flock / ALPR
# Sources for every entry: see the module docstring. Points follow the house
# scoring: 3 = ALERT alone, 2 = SUSPECT alone, 1 = weak (adds at most 1).
FLOCK_OUI_OWN = {"b4:1e:52": "Flock Safety"}            # IEEE MA-L
GUNSHOT_OUI = {"d4:11:d6": "ShotSpotter"}               # IEEE: ShotSpotter, Inc.
# Radio-module prefixes seen on Flock cameras (flock-you's community list +
# the QCA9377 firmware default). Contract manufacturers: weak alone.
FLOCK_OUI_MODULE = frozenset("""
70:c9:4e 3c:91:80 d8:f3:bc 80:30:49 b8:35:32 14:5a:fc 74:4c:a1 08:3a:88
9c:2f:9d c0:35:32 94:08:53 e4:aa:ea f4:6a:dd e0:0a:f6 24:b2:b9 00:f4:8d
d0:39:57 e8:d0:fc e0:4f:43 b8:1e:a4 70:08:94 58:8e:81 ec:1b:bd 3c:71:bf
58:00:e3 90:35:ea 5c:93:a2 64:6e:69 48:27:ea a4:cf:12 14:b5:cd 82:6b:f2
00:03:7f""".split())

FLOCK_SSIDS = [
    (re.compile(r"^flock-[0-9a-f]{6}$", re.I), 3, "Flock camera hotspot name (Flock-XXXXXX)"),
    (re.compile(r"^flock$", re.I), 2, "network named exactly \"Flock\" (provisioned Flock unit)"),
]

# BLE advert signatures: (regex on the advertised name, points, reason)
FLOCK_BLE_NAMES = [
    (re.compile(r"^penguin-\d{10}$", re.I), 3, "Flock solar battery pack (Penguin-##########)"),
    (re.compile(r"^fs ext battery$", re.I), 3, "Flock external battery (\"FS Ext Battery\")"),
    (re.compile(r"^\d{10}$"), 2, "a bare 10-digit name, how Flock battery packs also show up"),
    (re.compile(r"flock", re.I), 2, "Bluetooth name contains \"Flock\""),
    (re.compile(r"pigvision", re.I), 2, "Bluetooth name contains \"Pigvision\""),
    (re.compile(r"^dfutarg$", re.I), 1, "\"DfuTarg\": a Nordic chip updating firmware (Flock packs do this too)"),
]
FLOCK_BLE_MFG = {0x09C8: (2, "maker ID 0x09C8 (XUNTONG), the chip in Flock battery packs")}
FLOCK_GATT = "e8ccbb38-9532-46a8-9fe5-1814df172e6f"
NORDIC_DFU = "00001530-1212-efde-1523-785feabcd123"
RAVEN_RANGE = (0x3100, 0x3500)
RAVEN_NAMES = {0x3100: "GPS", 0x3101: "GPS", 0x3102: "GPS", 0x3200: "power",
               0x3300: "network", 0x3400: "upload", 0x3500: "errors"}
# Probe-request IE fingerprint core (vendor OUI, OUI type) pairs + tags
FLOCK_IE_VENDORS = (("50:6f:9a", 0x16), ("00:50:f2", 0x08))
FLOCK_IE_TAGS = (45, 191)

# ---------------------------------------------------------------- thresholds
UP_WINDOW = 75              # s of upload history judged
UP_MIN_LISTEN = 12          # s actually heard on the station's channel, minimum
UP_MIN_BPS = 12000          # mean upstream bytes/s (~100 kbit/s, a low-res stream)
UP_ACTIVE_BYTES = 1500      # a heard second "has traffic" at >= this many bytes
UP_MIN_ACTIVE = 0.8         # ... and >= 80% of heard seconds must have traffic
UP_MAX_CV = 0.9             # std/mean of per-second bytes: steady, not bursty
JUMP_RECENT = 5             # newest heard seconds compared with the rest
JUMP_FACTOR = 3.0           # recent rate >= 3x the earlier rate = a jump
HOP_CHANNELS = (1, 6, 11)   # sample data + fallback; live = mt.scan_channels(adapter)
HOP_5GHZ = True             # 5 GHz-only cameras: hop 5 GHz when the adapter can
HOP_DWELL = 3.0             # s per channel (more whole seconds per dwell)
AIR_EVERY = 8.0             # s between onboard scans (4 s while locating an AP)
AIR_FORGET = 90.0           # drop an AP not heard for this long
STA_FORGET = 120.0
LAN_TIMEOUT = 120           # s cap on the nmap probe
RSSI_FLOOR, RSSI_CEIL = -95.0, -30.0


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def mode():
    return "sample" if _fake() else "real"


# ================================================================ matching (pure)
def norm_mac(mac):
    return (mac or "").strip().lower().replace("-", ":")


def is_random_mac(mac):
    """Locally administered (private / randomised) address: phones and laptops
    make these up; cameras almost never do. Its vendor is meaningless."""
    try:
        return bool(int(norm_mac(mac)[:2], 16) & 0x02)
    except ValueError:
        return False


_VENDOR_RX = [(re.compile(r"\b%s\b" % re.escape(k), re.I), lab, s)
              for k, (lab, s) in CAMERA_VENDORS.items()]
_SSID_RX = [(re.compile(p, re.I), lab, s) for p, (lab, s) in CAMERA_SSIDS.items()]


def vendor_class(vendor):
    """OUI vendor name -> (strength 'cam'|'iot', short label) or (None, None).
    Strong matches win over weak ones."""
    if not vendor:
        return None, None
    best = (None, None)
    for rx, lab, s in _VENDOR_RX:
        if rx.search(vendor):
            if s == "cam":
                return s, lab
            best = (s, lab)
    return best


def ssid_class(ssid):
    """Network name -> (strength, label) or (None, None)."""
    if not ssid:
        return None, None
    best = (None, None)
    for rx, lab, s in _SSID_RX:
        if rx.search(ssid):
            if s == "cam":
                return s, lab
            best = (s, lab)
    return best


_GENERIC = {"shenzhen", "hangzhou", "zhejiang", "beijing", "shanghai", "guangzhou",
            "guangdong", "hui", "the"}


def vendor_short(vendor):
    """'Hangzhou Hikvision Digital Technology Co.,Ltd.' -> 'Hikvision'."""
    s, lab = vendor_class(vendor)
    if lab:
        return lab
    words = [w for w in re.split(r"[\s,.()]+", vendor or "") if w]
    for w in words:
        if w.lower() not in _GENERIC:
            return w[:10]
    return ""


# ================================================================ Flock (pure)
def oui_of(mac):
    return norm_mac(mac)[:8]


def uuid16(u):
    """'00003100-0000-1000-8000-00805f9b34fb' / '3100' / '0x3100' -> 0x3100, else None."""
    u = (u or "").strip().lower()
    m = re.match(r"^0000([0-9a-f]{4})-0000-1000-8000-00805f9b34fb$", u)
    if m:
        return int(m.group(1), 16)
    m = re.match(r"^(?:0x)?([0-9a-f]{4})$", u)
    return int(m.group(1), 16) if m else None


def probe_ie_match(tags, ouis, types):
    """Probe-request IEs -> True if they carry the Flock fingerprint core:
    vendor IEs 50:6f:9a and 00:50:f2, OUI types 0x16 and 0x08 among them, and
    tags 45 (HT) + 191 (VHT)."""
    ouis = {(o or "").lower() for o in ouis or ()}
    types = set(types or ())
    return (all(o in ouis and t in types for o, t in FLOCK_IE_VENDORS)
            and all(t in (tags or ()) for t in FLOCK_IE_TAGS))


def _ev(pts, tag, text, strong=None):
    return {"pts": pts, "strong": pts >= 2 if strong is None else strong, "tag": tag,
            "text": text}


def flock_evidence(dev):
    """Flock Safety / ALPR / gunshot-sensor evidence for one merged device.
    Tag "flock" for anything that points at Flock on its own (>= 2 points),
    "flock?" for the weak module-OUI hint, "gunshot" for ShotSpotter."""
    ev = []
    mac = dev.get("mac", "")
    # a random BLE address has no maker; its first bytes can collide with an OUI
    oui = "" if dev.get("kind") == "ble" and dev.get("random") else oui_of(mac)
    if oui in FLOCK_OUI_OWN:
        ev.append(_ev(3, "flock", "hardware address registered to Flock Safety (%s)" % oui))
    if oui in GUNSHOT_OUI:
        ev.append(_ev(3, "gunshot", "hardware address registered to ShotSpotter "
                                    "(SoundThinking), the gunshot-sensor company"))
    module = oui in FLOCK_OUI_MODULE
    if dev.get("kind") == "ap" and dev.get("ssid"):
        for rx, pts, why in FLOCK_SSIDS:
            if rx.search(dev["ssid"]):
                tail = dev["ssid"][-6:].lower()
                if pts >= 3 and mac.replace(":", "").endswith(tail):
                    why += ", and it matches its MAC"
                ev.append(_ev(pts, "flock", why))
                break
    pr = dev.get("probe")
    if pr and pr.get("n"):
        if module or oui in FLOCK_OUI_OWN:
            if pr.get("wild") and pr.get("ie"):
                ev.append(_ev(3, "flock", "sends Flock-style probe requests (wildcard + "
                                          "Flock IE fingerprint) from a Flock radio module"))
            elif pr.get("wild"):
                ev.append(_ev(2, "flock", "sends wildcard probe requests from a radio module "
                                          "Flock uses (%d heard)" % pr["wild"]))
        elif pr.get("wild") and pr.get("ie"):
            ev.append(_ev(1, "flock?", "probe requests look like Flock's (IE fingerprint), "
                                       "but the address isn't a Flock module"))
    if module and not any(e["tag"] == "flock" for e in ev):
        ev.append(_ev(1, "flock?", "address is from a radio module found in Flock cameras "
                                   "(%s); laptops and plugs use it too" % oui))
    ble = dev.get("ble")
    if ble:
        name = (ble.get("name") or "").strip()
        for rx, pts, why in FLOCK_BLE_NAMES:
            if name and rx.search(name):
                ev.append(_ev(pts, "flock" if pts >= 2 else "flock?", why))
                break
        for cid in ble.get("mfg") or {}:
            if cid in FLOCK_BLE_MFG:
                pts, why = FLOCK_BLE_MFG[cid]
                ev.append(_ev(pts, "flock", why))
        uuids = [u.lower() for u in (ble.get("uuids") or [])] + \
            [u.lower() for u in (ble.get("service_data") or {})]
        if FLOCK_GATT in uuids:
            ev.append(_ev(3, "flock", "advertises the Flock accessory Bluetooth service"))
        raven = sorted({v for v in (uuid16(u) for u in uuids)
                        if v is not None and RAVEN_RANGE[0] <= v <= RAVEN_RANGE[1]})
        if raven:
            what = ", ".join("0x%04X%s" % (v, " " + RAVEN_NAMES[v] if v in RAVEN_NAMES else "")
                             for v in raven[:3])
            ev.append(_ev(3 if len(raven) >= 2 else 2, "flock",
                          "Raven gunshot-sensor service%s (%s)" % ("s" if len(raven) > 1 else "",
                                                                   what)))
        if NORDIC_DFU in uuids and not any(e["text"].startswith("\"DfuTarg\"") for e in ev):
            ev.append(_ev(1, "flock?", "Nordic firmware-update service (Flock packs use it, "
                                       "so does every Nordic gadget)"))
    return ev


# ================================================================ OUI database
class OuiDB:
    """Vendor lookup in arp-scan's IEEE file (/usr/share/arp-scan/ieee-oui.txt:
    'HEXPREFIX<tab>Vendor', 6 hex digits, plus 7/9-digit MA-M/MA-S blocks).
    Lookups are batched: one pass over the file resolves every new prefix, and
    results (misses too) are cached, so the CM0 doesn't hold 40k entries."""

    def __init__(self, path=OUI_PATH, fallback=None):
        self.path = path
        self.fallback = dict(fallback or {})
        self.cache = {}
        self._lock = threading.Lock()

    @staticmethod
    def _hex(mac):
        return re.sub(r"[^0-9A-F]", "", norm_mac(mac).upper())

    def lookup_many(self, macs):
        out, want = {}, {}
        with self._lock:
            for m in macs:
                m = norm_mac(m)
                if not m:
                    continue
                if is_random_mac(m):
                    out[m] = ""
                elif m in self.cache:
                    out[m] = self.cache[m]
                else:
                    want[m] = self._hex(m)
            if not want:
                return out
            prefixes = {h[:n] for h in want.values() for n in (9, 7, 6)}
            found = {}
            if self.path and os.path.exists(self.path):
                try:
                    with open(self.path, encoding="utf-8", errors="replace") as f:
                        for line in f:
                            if not line or line[0] == "#":
                                continue
                            key, _, vend = line.strip().partition("\t")
                            if not vend:
                                key, _, vend = key.partition(" ")
                            key = key.upper()
                            if key in prefixes:
                                found[key] = vend.strip()
                except OSError:
                    pass
            for k, v in self.fallback.items():
                found.setdefault(self._hex(k), v)
            for m, h in want.items():
                v = found.get(h[:9]) or found.get(h[:7]) or found.get(h[:6]) or ""
                self.cache[m] = v
                out[m] = v
        return out

    def lookup(self, mac):
        return self.lookup_many([mac]).get(norm_mac(mac), "")


# ================================================================ uploader (pure)
class ListenLog:
    """When the monitor radio was on which channel: a list of (t, channel)
    switch times. Upload stats only count whole seconds spent on a station's
    channel, so hopping 1/6/11 doesn't make a steady camera look bursty."""

    def __init__(self):
        self.sw = []
        self._lock = threading.Lock()

    def add(self, t, ch):
        with self._lock:
            if self.sw and self.sw[-1][1] == ch:
                return
            self.sw.append((t, ch))
            cut = t - UP_WINDOW - 30
            while len(self.sw) > 2 and self.sw[1][0] < cut:
                self.sw.pop(0)

    def current(self):
        with self._lock:
            return self.sw[-1][1] if self.sw else None

    def full_seconds(self, ch, t0, t1):
        """Integer seconds s with [s, s+1) inside [t0, t1) wholly on `ch`."""
        out = set()
        with self._lock:
            sw = list(self.sw)
        for i, (start, c) in enumerate(sw):
            if c != ch:
                continue
            end = sw[i + 1][0] if i + 1 < len(sw) else t1
            a, b = max(start, t0), min(end, t1)
            s = int(math.ceil(a))
            while s + 1 <= b:
                out.add(s)
                s += 1
        return out


def uploader_stats(bins, listened, now, window=UP_WINDOW):
    """bins {second: upstream bytes}, listened {seconds heard on its channel}.
    Returns {listened, bps, active, cv, recent_bps, jump, uploader}."""
    secs = sorted(s for s in listened if now - window <= s < int(now))
    n = len(secs)
    st = {"listened": n, "bps": 0.0, "active": 0.0, "cv": None,
          "recent_bps": 0.0, "jump": 0.0, "uploader": False}
    if not n:
        return st
    vals = [bins.get(s, 0) for s in secs]
    mean = sum(vals) / n
    st["bps"] = mean
    st["active"] = sum(1 for v in vals if v >= UP_ACTIVE_BYTES) / n
    if mean > 0:
        var = sum((v - mean) ** 2 for v in vals) / n
        st["cv"] = math.sqrt(var) / mean
    if n > JUMP_RECENT + 4:
        recent = sum(vals[-JUMP_RECENT:]) / JUMP_RECENT
        before = sum(vals[:-JUMP_RECENT]) / (n - JUMP_RECENT)
        st["recent_bps"] = recent
        if recent >= UP_MIN_BPS and recent >= JUMP_FACTOR * max(before, 500.0):
            st["jump"] = recent / max(before, 500.0)
    st["uploader"] = (n >= UP_MIN_LISTEN and mean >= UP_MIN_BPS
                      and st["active"] >= UP_MIN_ACTIVE
                      and st["cv"] is not None and st["cv"] <= UP_MAX_CV)
    return st


def fmt_rate(bps):
    if bps >= 1e6:
        return "%.1f MB/s" % (bps / 1e6)
    if bps >= 1000:
        return "%.0f kB/s" % (bps / 1000)
    return "%d B/s" % bps


# ================================================================ judging (pure)
def port_evidence(ports, cam_vendor=False):
    """Open ports -> evidence list. RTSP/ONVIF force an ALERT."""
    ev = []
    for p in sorted(set(ports or ())):
        if p not in CAMERA_PORTS:
            continue
        tag, pts, why = CAMERA_PORTS[p]
        strong = pts >= 2 or (p == 8000 and cam_vendor)
        ev.append({"pts": max(pts, 2) if strong else pts, "strong": strong, "tag": tag,
                   "text": why, "force": pts >= 3})
    return ev


# which reason names the row when several tie (most telling first)
TAG_RANK = {"flock": 0, "gunshot": 0, "rtsp": 1, "onvif": 2, "uploads": 3, "cam ssid": 4,
            "dahua": 5, "xmeye": 6, "cam maker": 7, "jump": 8, "esp32": 9, "iot chip": 10,
            "flock?": 11}


def judge(dev):
    """Fill dev['evidence'], 'score', 'level', 'tag', 'why', 'flock'. Scoring:
    strong evidence adds its points; all weak evidence together adds at most 1.
    ALERT at >= 3 (or an open RTSP/ONVIF port), SUSPECT at 2, else CLEAR.
    A device marked mine (dev['mine'] = label) keeps its evidence and score
    but is always CLEAR, tagged "mine"."""
    ev = []
    rnd = dev.get("random", False)
    vs, vl = vendor_class(dev.get("vendor"))
    if vs and not rnd:
        if vs == "cam":
            ev.append({"pts": 2, "strong": True, "tag": "cam maker",
                       "text": "hardware maker %s sells cameras" % vl})
        elif vl == "Espressif":
            ev.append({"pts": 1, "strong": False, "tag": "esp32",
                       "text": "Espressif (ESP32) chip: in every smart plug, but also "
                               "in DIY ESP32-CAM spy cams"})
        else:
            ev.append({"pts": 1, "strong": False, "tag": "iot chip",
                       "text": "%s chip/brand, common in cheap cams (and plugs)" % vl})
    if dev.get("kind") == "ap" and dev.get("ssid"):
        ss, sl = ssid_class(dev["ssid"])
        if ss == "cam":
            ev.append({"pts": 2, "strong": True, "tag": "cam ssid",
                       "text": "network name looks like a camera in setup mode (%s)" % sl})
        elif ss == "iot":
            ev.append({"pts": 1, "strong": False, "tag": "iot ssid",
                       "text": "network name is a smart-device setup name (%s)" % sl})
    up = dev.get("up")
    if up and up.get("uploader"):
        rate = fmt_rate(up["bps"])
        if rnd:
            ev.append({"pts": 1, "strong": False, "tag": "uploads",
                       "text": "uploads steadily (%s) but uses a private MAC, "
                               "so probably a phone or laptop" % rate})
        else:
            ev.append({"pts": 2, "strong": True, "tag": "uploads",
                       "text": "uploads steadily, %s over %ds heard, like a "
                               "video stream" % (rate, up["listened"])})
    if up and up.get("jump"):
        ev.append({"pts": 1, "strong": False, "tag": "jump",
                   "text": "upload just jumped x%.0f (motion-triggered?)" % up["jump"]})
    ev += port_evidence(dev.get("ports"), cam_vendor=(vs == "cam" and not rnd))
    ev += flock_evidence(dev)
    strong = sum(e["pts"] for e in ev if e["strong"])
    weak = sum(e["pts"] for e in ev if not e["strong"])
    score = strong + min(1, weak)
    if any(e.get("force") for e in ev) or score >= 3:
        level = "ALERT"
    elif score >= 2:
        level = "SUSPECT"
    else:
        level = "CLEAR"
    ev.sort(key=lambda e: (-int(bool(e.get("force"))), -int(e["strong"]), -e["pts"],
                           TAG_RANK.get(e["tag"], 9)))
    flock = any(e["tag"] in ("flock", "gunshot") and e["strong"] for e in ev)
    tag = ev[0]["tag"] if ev else ""
    if flock and tag not in ("flock", "gunshot"):
        tag = next(e["tag"] for e in ev if e["tag"] in ("flock", "gunshot") and e["strong"])
    mine = dev.get("mine")
    if mine is not None:
        ev.insert(0, {"pts": 0, "strong": False, "tag": "mine",
                      "text": "you marked this as yours%s" % (
                          " (%s)" % mine if mine and mine != dev.get("name") else "")})
        level, tag = "CLEAR", "mine"
    dev.update(evidence=ev, score=score, level=level, tag=tag, flock=flock,
               why="; ".join(e["text"] for e in ev) or "nothing camera-like")
    return dev


def display_name(dev):
    if dev.get("kind") == "ap":
        return dev.get("ssid") or "(hidden) " + dev["mac"][-5:]
    tail = dev["mac"][-5:]
    if dev.get("kind") == "ble":
        name = ((dev.get("ble") or {}).get("name") or "").strip()
        if name:
            return name
        who = "ble" if dev.get("random") else (vendor_short(dev.get("vendor")) or "ble")
        return "%s %s" % (who, tail)
    who = "private" if dev.get("random") else (vendor_short(dev.get("vendor")) or "device")
    if dev.get("ip"):
        return "%s %s" % (dev["ip"], who)
    return "%s %s" % (who, tail)


def merge(aps, stations, hosts, vendors=None, own=(), probes=None, ble=None, mine=None):
    """Join the sources into one device list keyed by MAC (a LAN host and an
    air station with the same MAC are the same device). Pure.
      aps      {bssid: {ssid, channel, signal, secure}}
      stations {mac: {bssid, channel, rssi, up(stats)}}
      hosts    {mac: {ip, vendor, ports}}
      probes   {mac: {n, wild, ie, rssi, channel, ssids}}  probe-request senders
      ble      {addr: {name, rssi, mfg, uuids, service_data, addr_type}}
      mine     {mac: label}
    Probe-only senders on a private MAC and BLE devices with no evidence are
    left out (every phone does both)."""
    vendors = vendors or {}
    mine = mine or {}
    own = {norm_mac(m) for m in own if m}
    devs = {}

    def get(mac, kind):
        d = devs.get(mac)
        if d is None:
            d = devs[mac] = {"mac": mac, "kind": kind, "ssid": "", "vendor": "",
                             "channel": 0, "rssi": None, "secure": None, "bssid": "",
                             "ap_ssid": "", "ip": "", "ports": [], "sources": [],
                             "random": is_random_mac(mac), "up": None, "probe": None,
                             "ble": None}
        return d

    for mac, a in aps.items():
        if mac in own:
            continue
        d = get(mac, "ap")
        d.update(ssid=a.get("ssid", ""), channel=a.get("channel", 0),
                 rssi=a.get("signal"), secure=a.get("secure"))
        d["sources"].append("air")
    for mac, s in stations.items():
        if mac in own or mac in aps:
            continue
        d = get(mac, "sta")
        d.update(bssid=s.get("bssid", ""), channel=s.get("channel", 0),
                 rssi=s.get("rssi"), up=s.get("up"))
        d["ap_ssid"] = aps.get(d["bssid"], {}).get("ssid", "")
        d["sources"].append("alfa")
    for mac, h in hosts.items():
        if mac in own:
            continue
        d = get(mac, "host")
        d.update(ip=h.get("ip", ""), ports=sorted(h.get("ports") or []))
        if h.get("vendor") and h["vendor"].lower() not in ("unknown", "(unknown)"):
            d["vendor"] = h["vendor"]
        d["sources"].append("lan")
    for mac, p in (probes or {}).items():
        if mac in own:
            continue
        flocky = oui_of(mac) in FLOCK_OUI_MODULE or oui_of(mac) in FLOCK_OUI_OWN
        if mac not in devs and is_random_mac(mac) and not flocky:
            continue
        d = devs.get(mac) or get(mac, "sta")
        d["probe"] = p
        if d["rssi"] is None:
            d["rssi"] = p.get("rssi")
        if not d["channel"]:
            d["channel"] = p.get("channel", 0)
        d["sources"].append("probe")
    for addr, b in (ble or {}).items():
        addr = norm_mac(addr)
        if addr in own or addr in devs:
            continue
        d = get(addr, "ble")
        d["random"] = (b.get("addr_type") or "").lower() == "random"
        d.update(ble=b, rssi=b.get("rssi"))
        d["sources"].append("ble")
    for mac, d in list(devs.items()):
        if not d["vendor"] and not (d["kind"] == "ble" and d["random"]):
            d["vendor"] = vendors.get(mac, "")
        if mac in mine:
            d["mine"] = mine[mac] or ""
        d["name"] = display_name(d)
        judge(d)
        if d["kind"] == "ble" and not d["evidence"]:
            del devs[mac]                   # an ordinary phone / watch / tag
    return list(devs.values())


def analyze(devs):
    """Sort worst first, devices marked mine last; overall level = worst
    device level (mine devices are CLEAR, so they never raise it)."""
    devs = sorted(devs, key=lambda d: (d.get("mine") is not None,
                                       -LEVELS.index(d["level"]), -d["score"],
                                       -(d["rssi"] if d["rssi"] is not None else -999)))
    worst = max((LEVELS.index(d["level"]) for d in devs), default=0)
    return LEVELS[worst], devs


# ================================================================ parsers (pure)
def _truthy(v):
    v = (v or "").strip()
    if v == "":
        return None
    return v.lower() in ("1", "true", "yes")


def _num(v):
    try:
        return float(v.split(",")[0])
    except (ValueError, AttributeError, IndexError):
        return None


# One capture serves both jobs: data frames (upload stats) and probe requests
# (Flock). wlan.ssid is last because an SSID may contain any byte, tabs too.
TSHARK_FIELDS = ("frame.time_epoch", "wlan.ta", "wlan.sa", "wlan.bssid",
                 "wlan.fc.tods", "wlan.fc.fromds", "frame.len",
                 "radiotap.dbm_antsignal", "radiotap.channel.freq",
                 "wlan.fc.type_subtype", "wlan.tag.number", "wlan.tag.oui",
                 "wlan.tag.vendor.oui.type", "wlan.wfa.ie.type", "wlan.ssid")


def _ints(v):
    """'45,191' / '0x2d,0xbf' -> [45, 191] (bad items skipped)."""
    out = []
    for x in (v or "").split(","):
        try:
            out.append(int(x.strip(), 0))
        except ValueError:
            pass
    return out


def _oui_str(v):
    """A tshark OUI value ('50:6f:9a', '0x506f9a', '5271450', '50-6f-9a') -> 'xx:xx:xx'."""
    v = (v or "").strip().lower()
    if re.match(r"^[0-9a-f]{2}([:-])[0-9a-f]{2}\1[0-9a-f]{2}$", v):
        return v.replace("-", ":")
    try:
        n = int(v, 0) if v.startswith("0x") else int(v)
    except ValueError:
        return ""
    return "%02x:%02x:%02x" % ((n >> 16) & 255, (n >> 8) & 255, n & 255)


def decode_ssid(v):
    """tshark prints wlan.ssid as text on old versions and as hex bytes on new
    ones. Hex that decodes to printable UTF-8 is decoded; anything else is
    kept as it came ('cafe' stays 'cafe': 0xca 0xfe isn't printable)."""
    v = v or ""
    h = v.replace(":", "") if re.match(r"^([0-9a-fA-F]{2}:)+[0-9a-fA-F]{2}$", v) else v
    if h and len(h) % 2 == 0 and re.match(r"^[0-9a-fA-F]+$", h):
        try:
            s = bytes.fromhex(h).decode("utf-8")
            if s.isprintable():
                return s
        except ValueError:
            pass
    return v


def parse_tshark_line(line):
    """One `-T fields` line (TSHARK_FIELDS order) -> {t, ta, sa, bssid, up,
    nbytes, rssi, channel, probe, ...} or None. Booleans may print as 1/0 or
    True/False depending on the tshark version; both work. `up` = a
    station->AP data frame; `probe` = a probe request, with `wild` (wildcard
    SSID), `ssid`, `tags`, vendor-IE `ouis` and their `types` (Wireshark puts
    the type in one of two fields depending on the OUI, so the two lists
    don't line up; the fingerprint only asks "both present")."""
    p = line.rstrip("\n").split("\t")
    if len(p) < 7:
        return None
    t = _num(p[0])
    ta, sa, bssid = (norm_mac(x.split(",")[0]) for x in p[1:4])
    tods, fromds = _truthy(p[4]), _truthy(p[5])
    nbytes = _num(p[6]) or 0
    rssi = _num(p[7]) if len(p) > 7 else None
    freq = _num(p[8]) if len(p) > 8 else None
    if not ta and not sa:
        return None
    st = _ints(p[9])[:1] if len(p) > 9 else []
    probe = bool(st) and st[0] == 4
    up = bool(sa) and bool(bssid) and tods is not False and fromds is not True \
        and sa != bssid and not probe
    rec = {"t": t or time.time(), "ta": ta or sa, "sa": sa, "bssid": bssid, "up": up,
           "nbytes": int(nbytes), "rssi": rssi, "probe": probe,
           "channel": wifiscan.freq_to_channel(int(freq)) if freq else 0}
    if probe:
        tags = _ints(p[10]) if len(p) > 10 else []
        ouis = [o for o in (_oui_str(x) for x in p[11].split(","))] \
            if len(p) > 11 and p[11] else []
        types = (_ints(p[12]) if len(p) > 12 else []) + (_ints(p[13]) if len(p) > 13 else [])
        ssid = decode_ssid("\t".join(p[14:])) if len(p) > 14 else ""
        rec.update(ssid=ssid, wild=(ssid == "" and (not tags or 0 in tags)),
                   tags=tags, ouis=[o for o in ouis if o], types=types)
    return rec


_IPV4 = r"\d{1,3}(?:\.\d{1,3}){3}"
_ARP_RE = re.compile(r"^(%s)\s+([0-9a-fA-F:]{17})\s*(.*)$" % _IPV4)


def parse_arpscan(text):
    """arp-scan rows -> {mac: {ip, vendor}} (banner/footer/DUP lines dropped)."""
    hosts = {}
    for raw in text.splitlines():
        m = _ARP_RE.match(raw.strip())
        if not m:
            continue
        mac = norm_mac(m.group(2))
        if mac in hosts:
            continue
        vendor = re.sub(r"\s*\(DUP:\s*\d+\)\s*$", "", m.group(3)).strip()
        hosts[mac] = {"ip": m.group(1), "vendor": vendor, "ports": []}
    return hosts


def parse_nmap_grep(text):
    """`nmap -oG -` -> {ip: [open tcp ports]}."""
    out = {}
    for line in text.splitlines():
        m = re.match(r"Host:\s+(%s)\s.*?Ports:\s*(.*)$" % _IPV4, line)
        if not m:
            continue
        ports = out.setdefault(m.group(1), [])
        for item in m.group(2).split(","):
            f = item.strip().split("/")
            if len(f) >= 3 and f[1] == "open" and f[2] == "tcp":
                try:
                    ports.append(int(f[0]))
                except ValueError:
                    pass
    return out


def parse_default_route(text):
    """`ip route show default` -> (gateway ip, dev) or (None, None)."""
    m = re.search(r"default via (%s) dev (\S+)" % _IPV4, text)
    return (m.group(1), m.group(2)) if m else (None, None)


def parse_ip_addr(text):
    """`ip -4 -o addr show dev X` -> (ip, prefixlen) or (None, None)."""
    m = re.search(r"inet (%s)/(\d+)" % _IPV4, text)
    return (m.group(1), int(m.group(2))) if m else (None, None)


def scan_net(ip, prefix):
    """The network to scan: our /24, or narrower if the real subnet is narrower.
    Never wider than a /24, so a hotel /16 doesn't become a 65k-host sweep."""
    return str(ipaddress.ip_network("%s/%d" % (ip, max(int(prefix), 24)), strict=False))


def rssi_frac(rssi):
    if rssi is None:
        return 0.0
    return max(0.0, min(1.0, (rssi - RSSI_FLOOR) / (RSSI_CEIL - RSSI_FLOOR)))


def trend_of(samples, fast=0.5, slow=0.12):
    """RSSI samples (oldest first) -> (fast_ema, slow_ema, delta, word). Works for
    the fast Alfa stream and slow onboard scans alike."""
    if not samples:
        return None, None, 0.0, "waiting"
    f = s = float(samples[0])
    for v in samples[1:]:
        f += fast * (v - f)
        s += slow * (v - s)
    d = f - s
    word = "warmer" if d >= 2.5 else "colder" if d <= -2.5 else "steady"
    return f, s, d, word


def beep_freq(rssi):
    """Locate beep pitch: 300 Hz far away up to 1800 Hz right next to it."""
    return int(300 + 1500 * rssi_frac(rssi))


# ================================================================ tools / sources
def _run(argv, timeout=10):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""
    except Exception:  # noqa: BLE001
        return 1, ""


def _mac_of(iface):
    try:
        with open("/sys/class/net/%s/address" % iface) as f:
            return norm_mac(f.read())
    except OSError:
        return ""


def onboard_iface():
    """The built-in radio (brcmfmac), never the USB adapter. FINDCAM_IFACE overrides."""
    want = cfg("IFACE", "auto")
    if want and want != "auto":
        return want
    alfa = mt.find_iface()
    best = None
    for path in sorted(os.listdir("/sys/class/net")) if os.path.isdir("/sys/class/net") else []:
        if path == alfa or not os.path.isdir("/sys/class/net/%s/wireless" % path):
            continue
        if mt.driver_of(path) == "brcmfmac":
            return path
        best = best or path
    return best or (wifiscan.find_iface() if not alfa else None)


SAMPLE_SOURCES = {
    "onboard": "wlan0", "alfa": "wlan1", "tshark": True,
    "lan": {"dev": "wlan0", "ip": "192.168.8.14", "net": "192.168.8.0/24",
            "gw": "192.168.8.1"},
    "tools": {"nmcli": True, "tshark": True, "arp-scan": True, "nmap": True},
    "own": ["b8:27:eb:00:00:14", "00:c0:ca:00:00:01"],
    "ble": "hci0",
}


def ble_wanted():
    return str(cfg("BLE", "1")).lower() not in ("0", "off", "no", "false")


def sources():
    """Which evidence sources are available right now. Sample mode: all of them,
    and nothing runs."""
    if _fake():
        return dict(SAMPLE_SOURCES)
    tools = {t: shutil.which(t) is not None for t in ("nmcli", "tshark", "arp-scan", "nmap")}
    onboard = onboard_iface()
    alfa = mt.find_iface()
    lan = None
    rc, out = _run(["ip", "route", "show", "default"], 5)
    gw, dev = parse_default_route(out) if rc == 0 else (None, None)
    if dev and dev != alfa:
        rc, out = _run(["ip", "-4", "-o", "addr", "show", "dev", dev], 5)
        ip, pre = parse_ip_addr(out) if rc == 0 else (None, None)
        if ip:
            lan = {"dev": dev, "ip": ip, "net": scan_net(ip, pre), "gw": gw}
    own = [m for m in (_mac_of(onboard) if onboard else "",
                       _mac_of(alfa) if alfa else "",
                       _mac_of(lan["dev"]) if lan else "") if m]
    ble = None
    if ble_wanted() and blescan.available() and os.path.isdir("/sys/class/bluetooth"):
        ble = next(iter(sorted(os.listdir("/sys/class/bluetooth"))), None)
    return {"onboard": onboard, "alfa": alfa, "tshark": tools["tshark"], "lan": lan,
            "tools": tools, "own": own, "ble": ble}


# ================================================================ sample room
AIRBNB = "50:c7:bf:a1:b2:c3"
SAMPLE_NMCLI = "\n".join([
    # a Hikvision camera still in setup mode, open, close by
    r"44\:19\:B6\:8F\:2A\:61:IPC-8F2A61:1:2412 MHz:70:",
    # a V380 cheap cam's setup AP
    r"0C\:8C\:24\:31\:41\:85:MV31418526:11:2462 MHz:55:",
    # an ESP default AP (smart plug?): weak only
    r"A4\:CF\:12\:6E\:01\:9B:ESP_6E019B:1:2412 MHz:40:",
    # the rental's own Wi-Fi and the neighbours
    r"50\:C7\:BF\:A1\:B2\:C3:Airbnb-Guest:6:2437 MHz:86:WPA2",
    r"10\:DA\:43\:B6\:EE\:70:Neighbor-2G:1:2412 MHz:35:WPA2",
    r"3C\:37\:86\:DB\:17\:FC:CornerCafe:11:2462 MHz:30:WPA2",
    # outside: an old Flock pole camera still running its setup hotspot
    r"3C\:91\:80\:5A\:1C\:07:Flock-5A1C07:6:2437 MHz:38:WPA2",
    # a DIY ESP32-CAM spy cam's AP
    r"24\:6F\:28\:3B\:9E\:41:ESP32-CAM:1:2412 MHz:62:",
    # the guest's own Arlo base station (camera maker SSID: flagged until marked mine)
    r"10\:DA\:43\:5C\:01\:AA:NTGR_VMB_1580305410:11:2462 MHz:58:WPA2",
])

# offline vendor names for the sample (real mode reads the IEEE file)
SAMPLE_VENDORS = {
    "44:19:b6": "Hangzhou Hikvision Digital Technology Co.,Ltd.",
    "a0:9f:10": "Shenzhen Bilian Electronic Co.,Ltd",
    "a4:cf:12": "Espressif Inc.",
    "50:c7:bf": "TP-LINK TECHNOLOGIES CO.,LTD.",
    "10:da:43": "NETGEAR",
    "3c:37:86": "NETGEAR",
    "2c:aa:8e": "Wyze Labs Inc",
    "a4:83:e7": "Apple, Inc.",
    "d8:1f:12": "Tuya Smart Inc.",
    "24:6f:28": "Espressif Inc.",
    "3c:91:80": "Liteon Technology Corporation",
    "14:5a:fc": "Liteon Technology Corporation",
    "e8:d0:fc": "Liteon Technology Corporation",
}

# stations the Alfa "hears": (mac, bssid, channel, profile, rate B/s, rssi)
SAMPLE_STATIONS = [
    ("2c:aa:8e:4b:19:07", AIRBNB, 6, "steady", 38000, -48),   # Wyze cam streaming
    ("a0:9f:10:9e:c3:5d", AIRBNB, 6, "steady", 22000, -61),   # cheap RTSP cam
    ("3e:91:7a:4d:2c:0f", AIRBNB, 6, "bursty", 60000, -55),   # phone, private MAC
    ("a4:cf:12:6e:01:9a", "10:da:43:b6:ee:70", 1, "idle", 200, -70),  # smart plug
    ("a4:83:e7:90:12:34", "3c:37:86:db:17:fc", 11, "bursty", 30000, -75),  # laptop
]

# probe-request senders the Alfa hears: (mac, channel, probes/s, wildcard, Flock IEs, ssid, rssi)
SAMPLE_PROBES = [
    ("14:5a:fc:62:0e:31", 6, 8, True, True, "", -74),     # Flock pole cam (Liteon module)
    ("e8:d0:fc:11:22:33", 11, 1, False, False, "HomeNet", -82),  # a Liteon laptop
]

# BLE adverts heard: Flock battery pack, a Raven sensor, an ESP32 board, a phone
SAMPLE_BLE = [
    {"address": "D3:5E:91:0A:22:7C", "addr_type": "random", "rssi": -71,
     "name": "Penguin-4021337705", "mfg": {0x09C8: b"TN72023022000771"},
     "service_data": {}, "uuids": []},
    {"address": "E6:12:A0:4B:9C:11", "addr_type": "random", "rssi": -80, "name": None,
     "mfg": {}, "service_data": {},
     "uuids": ["00003100-0000-1000-8000-00805f9b34fb", "00003200-0000-1000-8000-00805f9b34fb",
               "00003400-0000-1000-8000-00805f9b34fb"]},
    {"address": "24:6F:28:3B:9E:43", "addr_type": "public", "rssi": -63, "name": None,
     "mfg": {}, "service_data": {}, "uuids": []},
    {"address": "5A:21:7F:0C:99:E1", "addr_type": "random", "rssi": -58, "name": None,
     "mfg": {0x004C: b"\x10\x05"}, "service_data": {}, "uuids": []},
]

SAMPLE_ARPSCAN = """\
192.168.8.1\t50:c7:bf:a1:b2:c2\tTP-LINK TECHNOLOGIES CO.,LTD.
192.168.8.23\ta0:9f:10:9e:c3:5d\tShenzhen Bilian Electronic Co.,Ltd
192.168.8.31\t2c:aa:8e:4b:19:07\tWyze Labs Inc
192.168.8.40\td8:1f:12:5a:77:20\tTuya Smart Inc.
192.168.8.57\ta4:83:e7:90:12:34\tApple, Inc."""

SAMPLE_NMAP = """\
# Nmap 7.95 scan initiated as: nmap -n -Pn -sS -oG - ...
Host: 192.168.8.23 ()\tStatus: Up
Host: 192.168.8.23 ()\tPorts: 554/open/tcp//rtsp///, 8899/open/tcp//ospf-lite///
Host: 192.168.8.40 ()\tPorts: 6668/open/tcp//irc///
# Nmap done: 5 IP addresses (5 hosts up) scanned in 4.12 seconds"""


def _h(s):
    """Stable small hash (str hash() is salted per process)."""
    return sum(s.encode())


def sample_aps(t=None):
    t = time.time() if t is None else t
    aps = {}
    for a in wifiscan.parse_nmcli(SAMPLE_NMCLI):
        a["signal"] += round(4 * math.sin(t / 6.0 + _h(a["bssid"]) % 7), 1)
        aps[a["bssid"]] = a
    return aps


def sample_ble(t=None):
    t = time.time() if t is None else t
    out = {}
    for b in SAMPLE_BLE:
        d = dict(b, rssi=round(b["rssi"] + 3 * math.sin(t / 4.0 + _h(b["address"]) % 5), 1))
        out[norm_mac(b["address"])] = d
    return out


def probe_rec(t, mac, ch, wild, ie, ssid, rssi):
    """A parse_tshark_line-shaped probe request (sample data, tests)."""
    return {"t": t, "ta": mac, "sa": mac, "bssid": "ff:ff:ff:ff:ff:ff", "up": False,
            "nbytes": 120, "rssi": rssi, "channel": ch, "probe": True, "ssid": ssid,
            "wild": wild, "tags": [0, 1, 50, 3, 127, 221, 45, 191, 221] if ie else [0, 1, 50, 45],
            "ouis": ["50:6f:9a", "00:50:f2"] if ie else [], "types": [0x16, 0x08] if ie else []}


def sample_lan():
    hosts = parse_arpscan(SAMPLE_ARPSCAN)
    ports = parse_nmap_grep(SAMPLE_NMAP)
    for h in hosts.values():
        h["ports"] = ports.get(h["ip"], [])
    return hosts


def _sample_bytes(rng, profile, rate):
    if profile == "steady":
        return int(rate * (1 + rng.uniform(-0.15, 0.15)))
    if profile == "bursty":
        return 0 if rng.random() < 0.7 else int(rate * rng.uniform(2, 5))
    return 200 if rng.random() < 0.3 else 0


# ================================================================ alfa capture
class ChanHopper(mt.Hopper):
    """mt7612u.Hopper that records every switch in a ListenLog and can be locked
    to one channel (looking at one AP / locating). fake=True runs no command."""

    def __init__(self, iface, log, fake=False, channels=HOP_CHANNELS, dwell=HOP_DWELL):
        super().__init__(iface, channels, dwell)
        self.log, self.fake = log, fake
        self.lock_ch = None
        self._kick = threading.Event()

    def run(self):
        i = 0
        while not self._stop.is_set():
            ch = self.lock_ch or self.channels[i % len(self.channels)]
            if ch != self.log.current():
                if not self.fake:
                    mt.set_channel(self.iface, ch)
                self.log.add(time.time(), ch)
            if not self.lock_ch:
                i += 1
            self._kick.wait(self.dwell)
            self._kick.clear()

    def lock(self, ch):
        self.lock_ch = ch or None
        self._kick.set()

    def stop(self):
        self._stop.set()
        self._kick.set()


class StationTable:
    """Per-station upstream bytes per second + per-transmitter RSSI samples."""

    PROBE_MAX = 200             # probe senders kept (a city street has many)

    def __init__(self):
        self.sta = {}
        self.rssi = {}
        self.probes = {}
        self.frames = 0
        self._lock = threading.Lock()

    def _probe(self, rec, cur_ch):
        mac = rec["ta"]
        p = self.probes.get(mac)
        if p is None:
            if len(self.probes) >= self.PROBE_MAX:
                del self.probes[min(self.probes, key=lambda m: self.probes[m]["last"])]
            p = self.probes[mac] = {"n": 0, "wild": 0, "ie": False, "rssi": None,
                                    "channel": 0, "ssids": [], "first": rec["t"],
                                    "last": rec["t"]}
        p["n"] += 1
        if rec.get("wild"):
            p["wild"] += 1
        if rec.get("ssid") and rec["ssid"] not in p["ssids"] and len(p["ssids"]) < 5:
            p["ssids"].append(rec["ssid"])
        if probe_ie_match(rec.get("tags"), rec.get("ouis"), rec.get("types")):
            p["ie"] = True
        if rec["rssi"] is not None:
            p["rssi"] = rec["rssi"] if p["rssi"] is None else \
                round(p["rssi"] + 0.3 * (rec["rssi"] - p["rssi"]), 1)
        p["channel"] = rec["channel"] or cur_ch or p["channel"]
        p["last"] = max(p["last"], rec["t"])

    def add(self, rec, cur_ch=None):
        with self._lock:
            self.frames += 1
            if rec["rssi"] is not None and rec["ta"]:
                q = self.rssi.get(rec["ta"])
                if q is None:
                    q = self.rssi[rec["ta"]] = collections.deque(maxlen=240)
                q.append((rec["t"], rec["rssi"]))
            if rec.get("probe") and rec["ta"]:
                self._probe(rec, cur_ch)
                return
            if not rec["up"]:
                return
            s = self.sta.get(rec["sa"])
            if s is None:
                s = self.sta[rec["sa"]] = {"bins": collections.defaultdict(int),
                                           "bssid": "", "channel": 0, "rssi": None,
                                           "last": 0.0}
            s["bins"][int(rec["t"])] += rec["nbytes"]
            s["bssid"] = rec["bssid"] or s["bssid"]
            s["channel"] = rec["channel"] or cur_ch or s["channel"]
            if rec["rssi"] is not None:
                s["rssi"] = rec["rssi"] if s["rssi"] is None else \
                    round(s["rssi"] + 0.3 * (rec["rssi"] - s["rssi"]), 1)
            s["last"] = max(s["last"], rec["t"])

    def probe_snapshot(self, now):
        """{mac: {n, wild, ie, rssi, channel, ssids, rate}} for senders heard
        in the last STA_FORGET seconds; older ones are dropped."""
        out = {}
        with self._lock:
            for mac in list(self.probes):
                p = self.probes[mac]
                if now - p["last"] > STA_FORGET:
                    del self.probes[mac]
                    continue
                span = max(1.0, p["last"] - p["first"])
                out[mac] = dict(p, ssids=list(p["ssids"]), rate=p["n"] / span)
        return out

    def snapshot(self, log, now):
        out, cache = {}, {}
        with self._lock:
            for mac in list(self.sta):
                s = self.sta[mac]
                if now - s["last"] > STA_FORGET:
                    del self.sta[mac]
                    continue
                for k in [k for k in s["bins"] if k < now - UP_WINDOW - 5]:
                    del s["bins"][k]
                ch = s["channel"]
                if ch not in cache:
                    cache[ch] = log.full_seconds(ch, now - UP_WINDOW, now)
                out[mac] = {"bssid": s["bssid"], "channel": ch, "rssi": s["rssi"],
                            "up": uploader_stats(dict(s["bins"]), cache[ch], now)}
        return out

    def samples(self, mac, since):
        with self._lock:
            return [(t, r) for t, r in self.rssi.get(mac, ()) if t >= since]


def tshark_argv(iface, target=None, bpf=True):
    """The one capture: station->AP data frames (ToDS) for upload stats, probe
    requests for Flock, plus every frame a locate target transmits (an AP's
    beacons) when one is set. Both selections are done in the kernel BPF
    filter, so the CM0 only dissects the frames we use. occurrence=a so the
    multi-valued IE fields (tag numbers, vendor OUIs) come out whole."""
    fields = []
    for f in TSHARK_FIELDS:
        fields += ["-e", f]
    if bpf:
        flt = "(type data and dir tods) or (type mgt subtype probe-req)"
        if target:
            flt = "%s or (wlan addr2 %s)" % (flt, target)
        sel = ["-f", flt]
    else:
        flt = "(wlan.fc.type==2 && wlan.fc.tods==1 && wlan.fc.fromds==0)" \
              " || wlan.fc.type_subtype==4"
        if target:
            flt = "%s || wlan.ta==%s" % (flt, target)
        sel = ["-Y", flt]
    return (["sudo", "-n", "tshark", "-i", iface, "-l", "-n"] + sel +
            ["-T", "fields", "-E", "separator=/t", "-E", "occurrence=a",
             "-E", "aggregator=,"] + fields)


def nmap_argv(ips, sudo=True):
    ports = ",".join(str(p) for p in sorted(CAMERA_PORTS))
    base = ["nmap", "-n", "-Pn", "-T4", "--max-retries", "1", "--host-timeout", "20s",
            "--max-rtt-timeout", "500ms", "--open", "-p", ports, "-oG", "-"]
    if sudo:
        return ["sudo", "-n"] + base[:1] + ["-sS"] + base[1:] + list(ips)
    return base[:1] + ["-sT"] + base[1:] + list(ips)


def arpscan_argv(dev, net):
    return ["sudo", "-n", "arp-scan", "-I", dev, "-x", "--retry=2", net]


# ================================================================ mine (trust list)
class Mine:
    """Devices the user owns, by MAC/BSSID: {mac: {"label", "added"}} in
    ~/.local/share/findcam/mine.json. path=None keeps it in memory only (the
    headless preview, so pressing o there never writes to the computer)."""

    def __init__(self, path="auto"):
        if path == "auto":
            path = None if _fake() and not os.environ.get("FINDCAM_DATA") else \
                os.path.join(data_dir(), "mine.json")
        self.path = path
        self.items = {}
        self._lock = threading.Lock()
        if path:
            try:
                with open(path) as f:
                    d = json.load(f)
                self.items = {norm_mac(k): v for k, v in (d.get("mine") or {}).items()}
            except (OSError, ValueError, AttributeError):
                self.items = {}

    def labels(self):
        with self._lock:
            return {m: v.get("label", "") for m, v in self.items.items()}

    def has(self, mac):
        return norm_mac(mac) in self.items

    def _save(self):
        if not self.path:
            return True
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"v": 1, "mine": self.items}, f, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
            return True
        except OSError:
            return False

    def mark(self, mac, label=""):
        with self._lock:
            self.items[norm_mac(mac)] = {"label": (label or "")[:40],
                                         "added": time.strftime("%Y-%m-%d")}
            return self._save()

    def unmark(self, mac):
        with self._lock:
            self.items.pop(norm_mac(mac), None)
            return self._save()


# ================================================================ known ALPRs (OSM)
# DeFlock's selection (FoggedLens/deflock serverless/alpr_cache), for a whole
# country. Output is Overpass CSV so the CM0 parses it line by line instead
# of holding a ~40 MB JSON document. Never a bbox or "around" query: the
# request must not reveal where the user is.
ALPR_COLS = ("::lat", "::lon", "operator", "manufacturer", "brand", "direction",
             "camera:direction")
OVERPASS_URLS = ("https://overpass-api.de/api/interpreter",
                 "https://overpass.private.coffee/api/interpreter",
                 "https://overpass.kumi.systems/api/interpreter")
USER_AGENT = "cp0-findcam/1.0"
ALPR_MAX_BYTES = 64 * 1024 * 1024
_CARD = {"N": 0, "NNE": 22, "NE": 45, "ENE": 67, "E": 90, "ESE": 112, "SE": 135, "SSE": 157,
         "S": 180, "SSW": 202, "SW": 225, "WSW": 247, "W": 270, "WNW": 292, "NW": 315,
         "NNW": 337}
CARDINALS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def alpr_path():
    return os.path.join(data_dir(), "alpr.json")


def overpass_query(country="US", timeout=400):
    """The whole-country Overpass QL. country: ISO 3166-1 alpha-2."""
    cc = (country or "").strip().upper()
    if not re.match(r"^[A-Z]{2}$", cc):
        raise ValueError("country must be a 2-letter ISO code like US, got %r" % country)
    cols = ",".join(c if c.startswith("::") else '"%s"' % c for c in ALPR_COLS)
    return ('[out:csv(%s;true;"\\t")][timeout:%d];'
            'area["ISO3166-1"="%s"][admin_level=2]->.a;'
            'node["man_made"="surveillance"]["surveillance:type"="ALPR"](area.a);'
            'out qt;' % (cols, int(timeout), cc))


def parse_direction(v):
    """OSM direction ('45', '331;164', 'NE', '90-180') -> first bearing in
    degrees 0..359, or -1 when absent/unparsable."""
    v = (v or "").strip().upper()
    if not v:
        return -1
    first = re.split(r"[;,]", v)[0].strip()
    if first in _CARD:
        return _CARD[first]
    m = re.match(r"^(-?\d+(?:\.\d+)?)(?:\s*-\s*(-?\d+(?:\.\d+)?))?$", first)
    if not m:
        return -1
    a = float(m.group(1))
    if m.group(2) is not None:             # a range: its middle
        b = float(m.group(2))
        a = a + ((b - a) % 360) / 2.0
    return int(round(a)) % 360


def _alpr_rows_csv(lines):
    """Overpass CSV lines (header first) -> (lat, lon, operator, maker, dir)."""
    rd = csv.reader(lines, delimiter="\t")
    head = next(rd, None) or []
    idx = {h.lstrip("@:"): i for i, h in enumerate(head)}
    if "lat" not in idx or "lon" not in idx:
        raise ValueError("not an Overpass CSV (no @lat/@lon header): %r" % head[:3])

    def col(r, k):
        i = idx.get(k)
        return r[i].strip() if i is not None and i < len(r) else ""
    for r in rd:
        try:
            lat, lon = float(col(r, "lat")), float(col(r, "lon"))
        except ValueError:
            continue
        yield (lat, lon, col(r, "operator"), col(r, "manufacturer") or col(r, "brand"),
               parse_direction(col(r, "direction") or col(r, "camera:direction")))


def _alpr_rows_json(obj):
    for e in obj.get("elements", []):
        t = e.get("tags") or {}
        if "lat" not in e:
            continue
        yield (float(e["lat"]), float(e["lon"]), (t.get("operator") or "").strip(),
               (t.get("manufacturer") or t.get("brand") or "").strip(),
               parse_direction(t.get("direction") or t.get("camera:direction")))


def compact_alpr(rows, country="US", fetched=None):
    """Rows -> the small stored dict. Coordinates are rounded to 5 decimals
    (~1 m) and kept as integers, sorted by latitude, latitude delta-coded;
    names go in one string table; every other tag is dropped."""
    names, nidx = [""], {"": 0}

    def ni(s):
        s = s[:40]
        if s not in nidx:
            nidx[s] = len(names)
            names.append(s)
        return nidx[s]
    pts = sorted({(int(round(la * 1e5)), int(round(lo * 1e5)), ni(op), ni(mf), d)
                  for la, lo, op, mf, d in rows})
    lat, prev = [], 0
    for p in pts:
        lat.append(p[0] - prev)
        prev = p[0]
    return {"v": 1, "country": (country or "").upper(),
            "fetched": fetched or time.strftime("%Y-%m-%d"),
            "source": "OpenStreetMap contributors (ODbL), via the Overpass API",
            "n": len(pts), "names": names,
            "dlat": lat, "lon": [p[1] for p in pts], "op": [p[2] for p in pts],
            "mf": [p[3] for p in pts], "dir": [p[4] for p in pts]}


def write_alpr(data, path=None):
    path = path or alpr_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, path)
    return path, os.path.getsize(path)


def alpr_from_file(src, country="US", fetched=None):
    """A saved Overpass answer (CSV or JSON) -> compact dict. For a download
    made elsewhere (e.g. on a computer) and copied over."""
    with open(src, encoding="utf-8", errors="replace") as f:
        head = f.read(1)
        f.seek(0)
        if head == "{":
            rows = list(_alpr_rows_json(json.load(f)))
        else:
            rows = list(_alpr_rows_csv(f))
    return compact_alpr(rows, country, fetched)


def fetch_alpr(country="US", timeout=400, urls=None, path=None, progress=None):
    """Download every ALPR node in `country` from Overpass, compact it, write
    alpr.json. Real mode only. The request names only the country; the
    User-Agent is generic. The whole download is bounded by `timeout` + 30 s
    (socket reads AND the total), tried on each Overpass server in turn.
    Returns {path, n, bytes, downloaded, server}; raises RuntimeError."""
    if _fake():
        raise RuntimeError("sample mode: set CP0_REAL=1 to download (headless never "
                           "touches the network)")
    import urllib.parse
    import urllib.request
    q = overpass_query(country, timeout)
    urls = urls or ([cfg("OVERPASS")] if cfg("OVERPASS") else list(OVERPASS_URLS))
    errs = []
    for url in urls:
        deadline = time.time() + timeout + 30
        try:
            req = urllib.request.Request(
                url, data=urllib.parse.urlencode({"data": q}).encode(),
                headers={"User-Agent": USER_AGENT, "Accept": "text/csv"})
            buf, got = io.BytesIO(), 0
            with urllib.request.urlopen(req, timeout=timeout + 30) as r:
                while True:
                    if time.time() > deadline:
                        raise TimeoutError("took longer than %ds" % (timeout + 30))
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > ALPR_MAX_BYTES:
                        raise RuntimeError("answer too big (> %d MB)" % (ALPR_MAX_BYTES >> 20))
                    buf.write(chunk)
                    if progress:
                        progress(got)
            text = io.TextIOWrapper(io.BytesIO(buf.getvalue()), encoding="utf-8",
                                    errors="replace")
            del buf
            first = text.readline()
            if "@lat" not in first:
                # Overpass errors come back as HTML, sometimes with HTTP 200
                raise RuntimeError("server error: %s" % re.sub(r"<[^>]+>|\s+", " ",
                                                             first + text.read(600))[:160])
            text.seek(0)
            data = compact_alpr(_alpr_rows_csv(text), country)
            if not data["n"]:
                raise RuntimeError("no ALPR cameras mapped in %s (or a bad answer)" % country)
            out, size = write_alpr(data, path)
            return {"path": out, "n": data["n"], "bytes": size, "downloaded": got,
                    "server": url.split("/")[2]}
        except Exception as e:  # noqa: BLE001
            errs.append("%s: %s" % (url.split("/")[2], e))
    raise RuntimeError("; ".join(errs) or "no server")


def haversine_m(la1, lo1, la2, lo2):
    r = 6371008.8
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = p2 - p1, math.radians(lo2 - lo1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(la1, lo1, la2, lo2):
    """Initial great-circle bearing from point 1 to point 2, 0 = north."""
    p1, p2 = math.radians(la1), math.radians(la2)
    dl = math.radians(lo2 - lo1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def cardinal(deg):
    return CARDINALS[int(((deg % 360) + 22.5) // 45) % 8]


def fmt_dist(m):
    """Miles/feet by default; FINDCAM_UNITS=metric for km/m."""
    if str(cfg("UNITS", "imperial")).lower() == "metric":
        if m < 1000:
            return "%d m" % int(round(m / 10.0) * 10)
        return ("%.1f km" if m < 10000 else "%.0f km") % (m / 1000.0)
    ft = m * 3.28084
    if ft < 1000:
        return "%d ft" % int(round(ft / 10.0) * 10)
    mi = m / 1609.344
    return ("%.1f mi" if mi < 10 else "%.0f mi") % mi


class AlprDB:
    """The stored list, loaded into compact arrays. The US list (148k
    cameras, 3.0 MB on disk, Dec 2026) is ~2.4 MB of arrays; json.load peaks
    near 20 MB while loading. near() scans only a latitude band."""

    def __init__(self, data):
        if not isinstance(data, dict):
            raise ValueError("camera db is not an object")
        self.country = data.get("country", "")
        self.fetched = data.get("fetched", "")
        self.names = data.get("names") or [""]
        if not isinstance(self.names, list):
            raise ValueError("camera db names is not a list")
        lat, acc = [], 0
        for d in data.get("dlat") or []:
            acc += d
            lat.append(acc)
        self.lat = array.array("i", lat)
        self.lon = array.array("i", data.get("lon") or [])
        self.op = array.array("i", data.get("op") or [])
        self.mf = array.array("i", data.get("mf") or [])
        self.dir = array.array("h", data.get("dir") or [])
        self.n = len(self.lat)
        # a damaged/truncated file must fail here, not as IndexError mid-render
        if not (len(self.lon) == len(self.op) == len(self.mf) == len(self.dir) == self.n):
            raise ValueError("camera db arrays have different lengths")
        nn = len(self.names)
        if self.n and (min(self.op) < 0 or max(self.op) >= nn
                       or min(self.mf) < 0 or max(self.mf) >= nn):
            raise ValueError("camera db name index out of range")
        self._memo = (None, None)

    @classmethod
    def load(cls, path=None):
        path = path or alpr_path()
        try:
            with open(path) as f:
                return cls(json.load(f))
        except (OSError, ValueError, TypeError, OverflowError):
            return None

    def near(self, lat, lon, limit=20, radius_m=25000):
        """Cameras within radius_m, nearest first. The last answer is reused
        while the fix moves less than ~10 m (the UI asks every frame; one scan
        of a dense US city band is ~25 ms on a Mac, ~10x that on the CM0)."""
        key = (round(lat, 4), round(lon, 4), limit, radius_m)
        if self._memo[0] == key:
            return self._memo[1]
        res = self._near(lat, lon, limit, radius_m)
        self._memo = (key, res)
        return res

    def _near(self, lat, lon, limit, radius_m):
        band = radius_m / 111320.0
        i0 = bisect.bisect_left(self.lat, int((lat - band) * 1e5))
        i1 = bisect.bisect_right(self.lat, int((lat + band) * 1e5))
        out = []
        for i in range(i0, i1):
            la, lo = self.lat[i] / 1e5, self.lon[i] / 1e5
            if abs(lo - lon) * 111320.0 * max(0.05, math.cos(math.radians(lat))) > radius_m:
                continue
            dm = haversine_m(lat, lon, la, lo)
            if dm <= radius_m:
                out.append((dm, i))
        out.sort()
        return [{"dist": dm, "bearing": bearing_deg(lat, lon, self.lat[i] / 1e5,
                                                     self.lon[i] / 1e5),
                 "lat": self.lat[i] / 1e5, "lon": self.lon[i] / 1e5,
                 "operator": self.names[self.op[i]], "maker": self.names[self.mf[i]],
                 "dir": self.dir[i]} for dm, i in out[:limit]]


SAMPLE_FIX = {"lat": 40.74128, "lon": -73.98902, "sats": 9, "track": None, "speed": 0.0,
              "src": "sample"}


def sample_alpr():
    """A made-up handful of cameras around the sample fix (no real places)."""
    la, lo = SAMPLE_FIX["lat"], SAMPLE_FIX["lon"]
    rows = [(la + 0.0021, lo + 0.0009, "", "Flock Safety", 200),
            (la - 0.0040, lo + 0.0062, "Example PD", "Flock Safety", 15),
            (la + 0.0102, lo - 0.0051, "", "Motorola Solutions", -1),
            (la - 0.0151, lo - 0.0123, "Example Mall", "Flock Safety", 270),
            (la + 0.0301, lo + 0.0270, "", "Genetec", 90),
            (la - 0.0632, lo + 0.0411, "", "Flock Safety", 180)]
    return compact_alpr(rows, "US", "sample")


# ================================================================ GPS
def _gpsd_active():
    for unit in ("gpsd.socket", "gpsd"):
        rc, out = _run(["systemctl", "is-active", unit], 4)
        if out.strip() == "active":
            return True
    return False


class GpsFeed:
    """Latest fix for the known-ALPR list. FINDCAM_GPS = auto (default: gpsd
    if it runs, else the SDK gps.py: a USB GPS or the LoRa cap's NMEA), gpsd,
    serial or off. gpsd also gives course + speed, so arrows can turn
    relative to the direction of travel. Sample mode: a fixed fix, no I/O."""

    def __init__(self, fake=None):
        self.fake = _fake() if fake is None else fake
        self.source = "none"
        self.error = ""
        self._fix = None
        self._t = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._proc = None
        self._serial = None

    def start(self):
        if self.fake:
            self.source = "sample"
            self._set(dict(SAMPLE_FIX))
            return
        want = str(cfg("GPS", "auto")).lower()
        if want == "off":
            self.source, self.error = "off", "FINDCAM_GPS=off"
            return
        if want in ("auto", "gpsd") and shutil.which("gpspipe") and _gpsd_active():
            self.source = "gpsd"
            threading.Thread(target=self._gpsd_loop, daemon=True).start()
        elif want in ("auto", "serial"):
            self.source = "serial"
            # auto: SDK gps.py still tries gpsd's socket, then a USB GPS, then ttyS0
            self._serial = gpsmod.Gps(source="serial" if want == "serial" else "auto")
            self._serial.start()
        else:
            self.source, self.error = "none", "gpsd not running"

    def _set(self, fix):
        with self._lock:
            self._fix, self._t = fix, time.time()

    def _gpsd_loop(self):
        try:
            self._proc = subprocess.Popen(["gpspipe", "-w"], stdout=subprocess.PIPE,
                                          stderr=_DN, text=True)
        except OSError as e:
            self.error = "gpspipe: %s" % e
            return
        sats = None
        for line in self._proc.stdout:
            if self._stop.is_set():
                break
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("class") == "SKY":
                sats = sum(1 for x in o.get("satellites", []) if x.get("used")) or sats
            elif o.get("class") == "TPV" and o.get("mode", 1) >= 2 and "lat" in o:
                self._set({"lat": o["lat"], "lon": o["lon"], "sats": sats,
                           "track": o.get("track"), "speed": o.get("speed"), "src": "gpsd"})

    def fix(self, max_age=15.0):
        """The latest fix if it is fresh, else None."""
        if self._serial is not None:
            f = self._serial.fix
            if f and self._serial.fresh(max_age):
                return {"lat": f["lat"], "lon": f["lon"], "sats": f.get("sats"),
                        "track": f.get("track"), "speed": f.get("speed"),
                        "src": "gpsd" if self._serial.source == "gpsd" else "serial"}
            if self._serial.error:
                self.error = self._serial.error
            return None
        with self._lock:
            if self._fix and (self.fake or time.time() - self._t <= max_age):
                return dict(self._fix)
        return None

    def stop(self):
        self._stop.set()
        if self._serial is not None:
            self._serial.stop()
            self._serial = None
        p, self._proc = self._proc, None
        if p and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass


# ================================================================ session
class Session:
    """Runs the sources on threads and exposes status() / reading() to the GUI.

        s = Session(); s.start()          # air (+ Alfa if present)
        s.scan_lan()                      # opt-in LAN pass
        s.focus(dev) / s.unfocus()        # lock Alfa to an AP's channel
        s.locate(dev)                     # + RSSI stream for one device
        s.mark_mine(dev) / s.unmark_mine(dev)
        st = s.status(); s.stop()
    """

    def __init__(self, src=None, mine=None):
        self.fake = _fake()
        self.src = src or sources()
        self.mine = mine if mine is not None else Mine()
        self.ble = {}
        self.ble_rssi = {}
        self.ble_state = "off"
        self._ble_scanner = None
        self.oui = OuiDB(None if self.fake else OUI_PATH,
                         fallback=SAMPLE_VENDORS if self.fake else None)
        self.log = ListenLog()
        self.table = StationTable()
        self.aps, self.air_rssi = {}, {}
        self.hosts = {}
        self.vendors = {}
        self.air_state, self.alfa_state, self.lan_state = "off", "off", "off"
        self.scans = 0
        self.raw = {"air": [], "alfa": collections.deque(maxlen=30), "lan": []}
        self.target = None              # mac being located
        self.focus_ch = None
        self._tshark_target = None
        self._proc = None
        self._hop = None
        self._lock = threading.Lock()
        self._cap_lock = threading.Lock()
        self._stop = threading.Event()
        self._air_wake = threading.Event()
        self._lan_job = None
        self._rng = random.Random(7)

    # ---------------------------------------------------------------- lifecycle
    def start(self):
        self._stop.clear()
        if self.src.get("onboard") or self.fake:
            threading.Thread(target=self._air_loop, daemon=True).start()
        else:
            self.air_state = "no onboard wi-fi"
        if self.src.get("alfa") and self.src.get("tshark"):
            threading.Thread(target=self._alfa_main, daemon=True).start()
        elif self.src.get("alfa"):
            self.alfa_state = "no tshark"
        if self.src.get("ble"):
            threading.Thread(target=self._ble_loop, daemon=True).start()

    def stop(self):
        self._stop.set()
        self._air_wake.set()
        self.target = None
        if self._hop:
            self._hop.stop()
        self._kill_tshark()
        sc, self._ble_scanner = self._ble_scanner, None
        if sc is not None:
            try:
                sc.stop()
            except Exception:  # noqa: BLE001
                pass
        self.ble_state = "off"
        if not self.fake and self.src.get("alfa") and self.alfa_state != "off":
            try:
                mt.restore(self.src["alfa"])
            except Exception:  # noqa: BLE001
                pass
        self.alfa_state = "off"

    # ---------------------------------------------------------------- onboard air
    def _air_loop(self):
        while not self._stop.is_set():
            now = time.time()
            if self.fake:
                aps, err, raw = sample_aps(now), "", SAMPLE_NMCLI.splitlines()
            else:
                lst, err, raw = wifiscan.run_scan(self.src["onboard"])
                aps = {a["bssid"]: a for a in lst}
            with self._lock:
                if not err:
                    for b, a in aps.items():
                        a["seen"] = now
                        self.aps[b] = a
                        q = self.air_rssi.setdefault(b, collections.deque(maxlen=60))
                        q.append((now, a["signal"]))
                    for b in [b for b, a in self.aps.items() if now - a["seen"] > AIR_FORGET]:
                        del self.aps[b]
                    self.raw["air"] = raw
                    self.scans += 1
                self.air_state = err or "ok"
            self._resolve(list(aps))
            fast = self.target in self.aps and not self.src.get("alfa")
            self._air_wake.wait(4.0 if fast else AIR_EVERY if not err else 10.0)
            self._air_wake.clear()

    # ---------------------------------------------------------------- bluetooth
    def _ble_loop(self):
        """Passive BLE adverts (BlueZ discovery, read-only, via the SDK
        blescan). Sample mode: the built-in adverts, no D-Bus."""
        if self.fake:
            self.ble_state = "ok"
            while not self._stop.is_set():
                b = sample_ble()
                with self._lock:
                    self.ble = b
                    self._ble_hist(b)
                self._resolve([a for a, d in b.items() if d.get("addr_type") == "public"])
                self._stop.wait(1.0)
            return
        sc = blescan.Scanner()
        if not sc.start():
            self.ble_state = (sc.error or "no bluetooth").split(" (")[0]
            return
        self._ble_scanner = sc
        if self._stop.is_set():
            sc.stop()
            return
        self.ble_state = "ok"
        while not self._stop.is_set():
            snap = {norm_mac(d["address"]): d for d in sc.snapshot()}
            with self._lock:
                self.ble = snap
                self._ble_hist(snap)
            self.ble_state = "ok" if not sc.error else sc.error.split(" (")[0]
            self._resolve([a for a, d in snap.items() if d.get("addr_type") == "public"])
            self._stop.wait(2.0)

    def _ble_hist(self, snap):
        """RSSI history per BLE address for locate (call with the lock held).
        Only addresses that are being located or look interesting are kept
        long; the rest are pruned with the snapshot."""
        now = time.time()
        for a, d in snap.items():
            if d.get("rssi") is None:
                continue
            q = self.ble_rssi.get(a)
            if q is None:
                q = self.ble_rssi[a] = collections.deque(maxlen=60)
            if not q or q[-1][1] != d["rssi"] or now - q[-1][0] > 1.5:
                q.append((now, d["rssi"]))
        for a in [a for a in self.ble_rssi if a not in snap and a != self.target]:
            del self.ble_rssi[a]

    def _resolve(self, macs):
        new = [m for m in macs if m not in self.vendors]
        if new:
            got = self.oui.lookup_many(new)
            with self._lock:
                self.vendors.update(got)

    # ---------------------------------------------------------------- alfa
    def _alfa_main(self):
        iface = self.src["alfa"]
        self.alfa_state = "warming"
        if self.fake:
            self._fake_backfill()
        elif not mt.warm(iface, channel=HOP_CHANNELS[0]):
            self.alfa_state = "no frames (replug the USB Wi-Fi?)"
            return
        if self._stop.is_set():             # quit while warming: undo monitor mode
            if not self.fake:
                mt.restore(iface)
            return
        chans = HOP_CHANNELS if self.fake else (mt.scan_channels(iface, five=HOP_5GHZ)
                                                or HOP_CHANNELS)
        self._hop = ChanHopper(iface, self.log, fake=self.fake, channels=chans)
        if self.focus_ch:
            self._hop.lock(self.focus_ch)
        self._hop.start()
        self.alfa_state = "ok"
        if self.fake:
            self._fake_loop()
            return
        self._start_tshark()
        last_resolve, fails = 0.0, 0
        while not self._stop.is_set():
            self._stop.wait(2.0)
            p = self._proc
            if p and p.poll() is not None and not self._stop.is_set():
                fails += 1
                if fails > 3:
                    self.alfa_state = "tshark keeps exiting"
                    self._proc = None
                    continue
                self._start_tshark(self._tshark_target)
                if self._proc and self._proc.poll() is None:
                    self.alfa_state = "ok"
            if time.time() - last_resolve > 5:
                with self.table._lock:
                    macs = list(self.table.sta) + list(self.table.probes)
                self._resolve(macs)
                last_resolve = time.time()

    def _start_tshark(self, target=None):
        with self._cap_lock:
            if not self._stop.is_set():
                self._start_tshark_locked(target)

    def _start_tshark_locked(self, target):
        self._kill_tshark()
        iface = self.src["alfa"]
        self._tshark_target = target
        for bpf in (True, False):
            argv = tshark_argv(iface, target, bpf=bpf)
            try:
                self._proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=_DN,
                                              text=True, bufsize=1)
            except OSError as e:
                self.alfa_state = "tshark: %s" % e
                return
            self.raw["alfa"].append("$ " + " ".join(argv))
            time.sleep(3.0)                 # a bad capture filter exits at once
            if self._proc.poll() is None:
                break
        threading.Thread(target=self._reader, args=(self._proc,), daemon=True).start()

    def _reader(self, proc):
        n = 0
        for line in proc.stdout:
            if self._stop.is_set() or proc is not self._proc:
                break
            rec = parse_tshark_line(line)
            if rec:
                self.table.add(rec, self.log.current())
                n += 1
                if n % 200 == 1:
                    self.raw["alfa"].append(line.rstrip())

    def _kill_tshark(self):
        p, self._proc = self._proc, None
        if p and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass
        if p and not self.fake:
            mt.kill_captures()

    def _fake_record(self, t, mac, bssid, ch, nbytes, rssi, up=True):
        self.table.add({"t": t, "ta": mac, "sa": mac if up else "", "bssid": bssid,
                        "up": up, "nbytes": nbytes, "rssi": rssi, "channel": ch})

    def _fake_rssi(self, base, t, mac):
        return round(base + 7 * math.sin(t / 5.0 + (_h(mac) % 11)) +
                     self._rng.uniform(-1.5, 1.5), 1)

    def _fake_backfill(self):
        """Pretend we've been hopping for a minute, so stats show at once."""
        now = time.time()
        t0 = now - UP_WINDOW - 3
        i, t = 0, t0
        while t < now:
            self.log.add(t, HOP_CHANNELS[i % 3])
            i += 1
            t += HOP_DWELL
        for mac, bssid, ch, prof, rate, rssi in SAMPLE_STATIONS:
            for s in sorted(self.log.full_seconds(ch, t0, now)):
                self._fake_record(s + 0.5, mac, bssid, ch, _sample_bytes(self._rng, prof, rate),
                                  self._fake_rssi(rssi, s, mac))
        for s in range(int(now) - 20, int(now)):
            self._fake_probes(s)
        self.raw["alfa"].append("(sample) %d frames backfilled" % self.table.frames)

    def _fake_probes(self, s):
        for mac, ch, rate, wild, ie, ssid, rssi in SAMPLE_PROBES:
            if s in self.log.full_seconds(ch, s, s + 1):
                for k in range(rate):
                    self.table.add(probe_rec(s + k / float(rate), mac, ch, wild, ie, ssid,
                                             self._fake_rssi(rssi, s, mac)))

    def _fake_loop(self):
        last = int(time.time())
        self._resolve([m for m, *_ in SAMPLE_STATIONS] + [m for m, *_ in SAMPLE_PROBES])
        while not self._stop.is_set():
            self._stop.wait(0.5)
            now = time.time()
            for s in range(last, int(now)):
                for mac, bssid, ch, prof, rate, rssi in SAMPLE_STATIONS:
                    if s in self.log.full_seconds(ch, s, s + 1):
                        self._fake_record(s + 0.5, mac, bssid, ch,
                                          _sample_bytes(self._rng, prof, rate),
                                          self._fake_rssi(rssi, s, mac))
                self._fake_probes(s)
            last = max(last, int(now))
            tgt = self.target
            if tgt and tgt in self.aps:       # sample AP beacons while locating
                base = self.aps[tgt]["signal"]
                self._fake_record(now, tgt, tgt, self.aps[tgt]["channel"], 0,
                                  self._fake_rssi(base, now, tgt), up=False)

    # ---------------------------------------------------------------- lan
    def scan_lan(self):
        """Start one LAN pass on a thread (no-op if running or not joined)."""
        if not self.src.get("lan"):
            self.lan_state = "not joined to a network"
            return False
        if self._lan_job and self._lan_job.is_alive():
            return False
        self._lan_job = threading.Thread(target=self._lan_pass, daemon=True)
        self._lan_job.start()
        return True

    def _lan_pass(self):
        lan = self.src["lan"]
        self.lan_state = "arp-scan"
        if self.fake:
            time.sleep(0.8)
            self.lan_state = "probing"
            time.sleep(0.8)
            hosts = sample_lan()
            raw = ["$ " + " ".join(arpscan_argv(lan["dev"], lan["net"]))] + \
                SAMPLE_ARPSCAN.splitlines() + ["$ " + " ".join(nmap_argv(
                    [h["ip"] for h in hosts.values()]))] + SAMPLE_NMAP.splitlines()
        else:
            hosts, raw = self._lan_real(lan)
            if hosts is None:
                return
        own_ip = lan.get("ip")
        hosts = {m: h for m, h in hosts.items() if h["ip"] != own_ip}
        with self._lock:
            self.hosts = hosts
            self.raw["lan"] = raw
        self._resolve([m for m, h in hosts.items() if not h.get("vendor")])
        self.lan_state = "%d hosts" % len(hosts)

    def _lan_real(self, lan):
        if not self.src["tools"].get("arp-scan"):
            self.lan_state = "arp-scan missing"
            return None, []
        argv = arpscan_argv(lan["dev"], lan["net"])
        rc, out = _run(argv, 60)
        raw = ["$ " + " ".join(argv)] + out.strip().splitlines()
        net = ipaddress.ip_network(lan["net"])
        hosts = {m: h for m, h in parse_arpscan(out).items()
                 if ipaddress.ip_address(h["ip"]) in net}
        ips = [h["ip"] for h in hosts.values() if h["ip"] != lan.get("ip")]
        if not ips:
            self.lan_state = "nobody answered (guest isolation?)"
            return hosts, raw
        if not self.src["tools"].get("nmap"):
            self.lan_state = "nmap missing"
            return hosts, raw
        self.lan_state = "probing %d" % len(ips)
        ports = {}
        for i in range(0, len(ips), 64):
            chunk = ips[i:i + 64]
            argv = nmap_argv(chunk)
            rc, out = _run(argv, LAN_TIMEOUT)
            if rc != 0 and "Host:" not in out:          # no sudo: connect scan
                argv = nmap_argv(chunk, sudo=False)
                rc, out = _run(argv, LAN_TIMEOUT)
            raw += ["$ " + " ".join(argv)] + out.strip().splitlines()
            ports.update(parse_nmap_grep(out))
        for h in hosts.values():
            h["ports"] = ports.get(h["ip"], [])
        return hosts, raw

    # ---------------------------------------------------------------- focus/locate
    def focus(self, dev):
        """Looking at a device: lock the Alfa to its channel (an AP's clients, or
        a station's AP). A LAN-only host uses our own network's channel."""
        ch = dev.get("channel") or 0
        if not ch and dev.get("ip"):
            own = self.aps.get(self._own_bssid() or "", {})
            ch = own.get("channel", 0)
        self.focus_ch = ch or None
        if self._hop:
            self._hop.lock(self.focus_ch)

    def unfocus(self):
        self.focus_ch = None
        self.target = None
        if self._hop:
            self._hop.lock(None)

    def locate(self, dev):
        self.focus(dev)
        self.target = dev["mac"]
        self._air_wake.set()
        if self.fake or not self.src.get("alfa") or self.alfa_state != "ok":
            return
        if dev.get("kind") == "ap" and self._tshark_target != dev["mac"]:
            threading.Thread(target=self._start_tshark, args=(dev["mac"],),
                             daemon=True).start()
        if dev.get("ip"):
            threading.Thread(target=self._ping_loop, args=(dev["mac"], dev["ip"]),
                             daemon=True).start()

    def _ping_loop(self, mac, ip):
        """While locating a LAN device, ping it once a second so it keeps
        transmitting (a sleeping camera is otherwise silent)."""
        while self.target == mac and not self._stop.is_set():
            _run(["ping", "-c", "1", "-W", "1", ip], 3)
            self._stop.wait(1.0)

    def _own_bssid(self):
        if self.fake:
            return AIRBNB
        dev = (self.src.get("lan") or {}).get("dev")
        if not dev:
            return None
        rc, out = _run(["iw", "dev", dev, "link"], 3)
        m = re.search(r"Connected to ([0-9a-f:]{17})", out)
        return m.group(1) if m else None

    def can_locate(self, dev):
        if dev.get("kind") in ("ap", "ble"):
            return True, ""
        if self.src.get("alfa") and self.alfa_state == "ok":
            return True, ""
        return False, "locating a device that isn't an access point needs a USB Wi-Fi adapter"

    def reading(self, mac):
        """Latest locate data: {rssi, delta, trend, hist, src} (rssi None = none yet)."""
        now = time.time()
        alfa = self.table.samples(mac, now - 30)
        with self._lock:
            air = [(t, r) for t, r in self.air_rssi.get(mac, ()) if t >= now - 120]
            ble = [(t, r) for t, r in self.ble_rssi.get(mac, ()) if t >= now - 60]
        if ble:
            use, src = ble, "ble"
        elif alfa and now - alfa[-1][0] < 6:
            use, src = alfa, "alfa"
        else:
            use, src = air, "onboard"
        vals = [r for _, r in use]
        if src == "alfa" and len(vals) > 90:
            vals = vals[-90:]
        f, s, d, word = trend_of(vals)
        return {"rssi": vals[-1] if vals else None, "fast": f, "delta": d,
                "trend": word, "hist": vals[-60:], "src": src if vals else "",
                "age": now - use[-1][0] if use else None}

    # ---------------------------------------------------------------- status
    # ---------------------------------------------------------------- mine
    def mark_mine(self, dev):
        return self.mine.mark(dev["mac"], dev.get("name") or "")

    def unmark_mine(self, dev):
        return self.mine.unmark(dev["mac"])

    # ---------------------------------------------------------------- status
    def status(self):
        now = time.time()
        stations = self.table.snapshot(self.log, now)
        probes = self.table.probe_snapshot(now)
        with self._lock:
            aps = dict(self.aps)
            hosts = dict(self.hosts)
            vendors = dict(self.vendors)
            ble = dict(self.ble)
        level, devs = analyze(merge(aps, stations, hosts, vendors, self.src.get("own", ()),
                                    probes=probes, ble=ble, mine=self.mine.labels()))
        hop = self._hop
        alfa = self.alfa_state
        if alfa == "ok" and hop:
            alfa = "ch%d" % hop.lock_ch if hop.lock_ch else "hop"
        return {"level": level, "devices": devs, "mode": mode(),
                "counts": {lv: sum(1 for d in devs if d["level"] == lv) for lv in LEVELS},
                "flagged": sum(1 for d in devs if d["score"] >= 1),
                "flock": sum(1 for d in devs if d.get("flock") and d.get("mine") is None),
                "mine": sum(1 for d in devs if d.get("mine") is not None),
                "air": self.air_state, "alfa": alfa, "lan": self.lan_state,
                "ble": self.ble_state if self.src.get("ble") else "-",
                "scans": self.scans, "frames": self.table.frames,
                "sources": {"onboard": bool(self.src.get("onboard")),
                            "alfa": bool(self.src.get("alfa")),
                            "lan": bool(self.src.get("lan")),
                            "ble": bool(self.src.get("ble"))}}

    def raw_text(self):
        with self._lock:
            parts = ["# air (%s)" % (self.src.get("onboard") or "-")] + \
                [ln.replace("\\:", ":") for ln in self.raw["air"]]
            parts += ["", "# alfa (%s)" % (self.src.get("alfa") or "-")] + list(self.raw["alfa"])
            parts += ["", "# lan"] + (list(self.raw["lan"]) or ["(n not pressed yet)"])
            ble = sorted(self.ble.values(), key=lambda d: -(d.get("rssi") or -999))[:40]
        parts += ["", "# ble (%s, %d heard)" % (self.ble_state, len(ble))]
        for d in ble:
            parts.append("%s %s %s %s%s" % (d.get("address", ""), d.get("rssi"),
                                            d.get("name") or "-",
                                            " ".join("mfg:%04x" % c for c in d.get("mfg") or {}),
                                            " " + " ".join(u[:8] for u in d.get("uuids") or [])))
        with self.table._lock:
            pr = sorted(self.table.probes.items(), key=lambda kv: -kv[1]["last"])[:30]
        parts += ["", "# probe requests (%d senders)" % len(pr)]
        for mac, p in pr:
            parts.append("%s n=%d wild=%d ie=%s %s" % (mac, p["n"], p["wild"],
                                                       "yes" if p["ie"] else "no",
                                                       ",".join(p["ssids"])))
        return "\n".join(parts)


def one_pass(seconds=75, lan=True, src=None):
    """Blocking scan for the CLI: one onboard scan, `seconds` of Alfa capture if
    present, one LAN pass if joined. Sample mode returns at once."""
    s = Session(src)
    s.start()
    try:
        wait = 1.5 if s.fake else (seconds if s.src.get("alfa") else 12)
        if lan:
            s.scan_lan()
        t_end = time.time() + wait
        while time.time() < t_end:
            time.sleep(0.25)
        if s._lan_job:
            s._lan_job.join(LAN_TIMEOUT + 70)
        return s.status()
    finally:
        s.stop()



# ---------------------------------------------------------------- hand search
# For the cameras no radio can see. (short name, where to look, what to do)
HAND_STEPS = [
    ("lights off", "the whole room, dark",
     "Shine a phone torch along walls and shelves, held beside your eye. "
     "A lens gives back a small, steady, bluish or reddish glint."),
    ("infrared", "the whole room, dark",
     "Look around through a phone's front camera. Night-vision LEDs you can't see "
     "show up there as faint white or purple dots."),
    ("facing the bed", "anything that points at it",
     "Clock, charger, speaker, TV box, picture frame, air freshener. Look for a "
     "pinhole, or a dark shiny dot that has no reason to be there."),
    ("up high", "smoke alarm, vents, lamps",
     "A hole on the side of a smoke alarm, or two alarms close together, is worth a "
     "look. Don't take down or cover a real alarm."),
    ("plugs and wires", "outlets, usb chargers, strips",
     "Unplug any charger that isn't yours. Follow each cable: one that runs into a "
     "wall, or to a thing that needs no power, feeds something."),
    ("bathroom", "mirror, vent, hooks, shelf",
     "Shine the torch flat against the mirror: a normal one shows only you, a see-through "
     "one shows a space behind it. Check hooks and shampoo bottles."),
    ("in the open", "books, plants, toys, tissue box",
     "Pick things up. A camera with a battery and a card is heavier than it should be, "
     "and may be warm or have a card slot or reset hole."),
    ("if you find one", "leave it in place",
     "Photograph it and where it points, cover it and leave the room. Call the "
     "police, tell the platform. Its card is the evidence: don't pull it."),
]


if __name__ == "__main__":
    st = one_pass()
    print(st["level"])
    for d in st["devices"]:
        if d["score"]:
            print("%-8s %-22s %-10s %s" % (d["level"], d["name"], d["tag"], d["why"]))
