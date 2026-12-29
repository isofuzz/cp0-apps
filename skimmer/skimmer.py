#!/usr/bin/env python3
"""skimmer: is there a Bluetooth card skimmer in this gas pump / ATM / terminal?

THE THREAT
  A pump skimmer is a small board wired inline on the card-reader (and often
  keypad) ribbon cable inside the dispenser. It logs every swipe and PIN, and
  the thief collects the data later by driving up and pulling it over
  Bluetooth, so they never have to open the pump again. To keep cost down the
  boards use cheap off-the-shelf serial-to-Bluetooth modules (HC-05/HC-06,
  Roving Networks RN-42, ...) left on their factory defaults.

THE SIGNATURES (see SIGNATURES below; one editable table)
  A module on factory defaults has a recognisable Bluetooth "scan profile":
    * device name: HC-05, HC-06, linvor, RNBT-xxxx, ... (BLE clones: HMSoft,
      BT05, JDY-xx, ...)
    * address prefix (OUI): the module maker's block (00:06:66 Roving
      Networks, 98:D3:31 Bolutek), or an unregistered prefix with the
      manufacture date burnt in as 20:YY:MM:DD (Bluetana, sec. 4.1)
    * Class of Device: major class 0x1F "Uncategorized" (0x1F00). All 87
      skimmers in the Bluetana study (64 found in the field + 23 from law
      enforcement) had it; legitimate gadgets almost always set a real class
      (phone, audio, car kit)
    * BLE serial modules advertise the 0xFFE0 service (0xFFE1 characteristic)
    * signal strength: a skimmer is INSIDE the pump, so it is loudest when you
      stand at that pump (Bluetana used exactly this to pick the pump)

  Scoring (assess()):
    ALERT    module name + hardware evidence (OUI, class 0x1F00 or the FFE0
             serial service), or skimmer OUI + class 0x1F00 with no name
             (Bluetana's "red": the name often isn't heard)
    SUSPECT  module name alone, or skimmer OUI alone; or a bare-module class /
             serial service alone while it is very close
    CLEAR    everything else (phones, headphones, AirPods, car kits)
  A strong signal (>= SKIMMER_NEAR dBm, default -60) raises the confidence.

  Hobby projects (robots, Arduino kits, OBD dongles) use the very same modules,
  so a hit in a parking lot means little. A hit at the pump/ATM you are
  standing at, getting stronger as you step closer, is what matters.

PASSIVE ONLY
  It turns BlueZ discovery on (BR/EDR inquiry + LE scan, Transport "auto") and
  reads what BlueZ already collected: address, name, Class, RSSI, UUIDs. It
  never connects, pairs, or sends anything. The old active test from the
  SparkFun Skimmer Scanner app (pair with PIN 1234, send 'P', a skimmer
  answers 'M') is deliberately out of scope: it touches someone else's device
  and can disturb evidence for the police (Bluetana sec. 3.1).

Headless without CP0_REAL, a sample gas-station scan stands in and Bluetooth is
never touched. main.py and cli.py import this; nothing here draws.
"""
import fnmatch
import os
import re
import sys
import threading
import time

_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

LEVELS = ("CLEAR", "SUSPECT", "ALERT")
DEFAULT_SECONDS = 30       # one scan; Bluetana: median detection 3 s, 80% < 60 s
DEFAULT_NEAR = -60         # dBm: "you're standing at it"
POLL = 0.6

# ======================================================================
# SIGNATURES: the one table to edit. Sources:
#   [BT]  Bhaskar et al., "Please Pay Inside: Evaluating Bluetooth-based
#         Detection of Gas Pump Skimmers" (Bluetana), USENIX Security 2019,
#         sec. 3.1 module table + Table 3 (64 field + 23 LE skimmers)
#   [KR]  Bowers, Scaife, Traynor et al., "Kiss from a Rogue" (2019): teardown
#         of the skimmer-detector apps + Table II real skimmers
#   [SF]  SparkFun "Gas Pump Skimmers" / Skimmer Scanner app (2017)
#   [IEEE] IEEE OUI registry (via the Wireshark manuf file, checked 2026-12)
#   [MOD] module datasheets / maker docs
#   [FOR] hobbyist forum address dumps -- plausible, verify on hardware
# ======================================================================
SIGNATURES = {
    # device-name globs, matched case-insensitively against the whole name
    "names": [
        ("hc-0[3456]",      "HC-03/05/06 serial module",   "[SF] [KR] [BT]"),
        ("linvor",          "HC-06 (old firmware default)", "[MOD]"),
        ("h-c-2010-06-01",  "HC-06 clone default",         "[FOR]"),
        ("rnbt-*",          "RN-41/RN-42 (RNBT-xxxx)",     "[BT] [KR]"),
        ("firefly-*",       "Roving / BlueSMiRF default",  "[FOR]"),
        ("free2move*",      "Free2move serial module",     "[KR] OUI list"),
        ("bt04-a",          "BT04-A serial module",        "[MOD]"),
        ("hc-0[28]",        "HC-02 / HC-08 serial module", "[MOD]"),
        ("jdy-*",           "JDY-xx serial module",        "[MOD]"),
        ("hmsoft",          "HM-10 BLE serial default",    "[MOD]"),
        ("hm-1[01]",        "HM-10/11 BLE serial",         "[MOD]"),
        ("bt05",            "AT-09 / CC41 BLE serial",     "[MOD]"),
        ("mlt-bt05",        "MLT-BT05 BLE serial",         "[MOD]"),
        ("cc41-a",          "CC41-A BLE serial",           "[MOD]"),
    ],
    # address prefixes (public addresses only), upper-case "AA:BB:CC"
    "ouis": [
        ("00:06:66", "Roving Networks (RN-41/42)",      "[BT] T3, [KR] T2, [IEEE]"),
        ("98:D3:31", "Shenzhen Bolutek (HC-05/06)",     "[BT] T3, [IEEE]"),
        ("98:D3:32", "HC-family, unregistered",          "[FOR]"),
        ("98:D3:33", "HC-family, unregistered",          "[FOR]"),
        ("98:D3:34", "HC-family, unregistered",          "[FOR]"),
        ("98:D3:35", "HC-family, unregistered",          "[BT] T3"),
        ("98:D3:36", "HC-family, unregistered",          "[FOR]"),
        ("98:D3:37", "HC-family, unregistered",          "[FOR]"),
        ("00:0B:CE", "Free2move AB",                     "[KR] (Skim Plus list), [IEEE]"),
        ("EC:E9:F8", "Guang Zhou TRI-SUN",               "[KR] (Skim Plus list), [IEEE]"),
        ("00:21:13", "HC-05 squatter (IEEE: Padtec)",    "[FOR]"),
        ("00:14:03", "HC-06 squatter (IEEE: Renasis)",   "[FOR]"),
    ],
    # 20:YY:MM:DD date-burnt prefixes. No IEEE block 20:1x/20:2x has a
    # month-looking 3rd byte (01-12), so this does not catch Apple/Intel etc.
    "date_prefix": re.compile(r"^20:[12][0-9]:(0[1-9]|1[0-2]):"),
    "date_source": "[BT] sec. 4.1 (YY:YY:MM:DD), [KR] T2 (20:16:11:.., 20:17:01:..)",
    # BLE serial service / characteristic (HM-10, BT05, JDY, HC-08 ...)
    "serial_uuids": [
        ("0000ffe0-0000-1000-8000-00805f9b34fb", "FFE0 serial service"),
        ("0000ffe1-0000-1000-8000-00805f9b34fb", "FFE1 serial characteristic"),
    ],
    # Class of Device major class 0x1F = Uncategorized (0x1F00): [BT] sec. 4.1
    "cod_major_uncategorized": 0x1F,
}

_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")
_COD_MAJOR = {0: "misc", 1: "computer", 2: "phone", 3: "network", 4: "audio/video",
              5: "peripheral", 6: "imaging", 7: "wearable", 8: "toy", 9: "health",
              0x1F: "uncategorized"}


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def mode():
    return "sample" if _fake() else "real"


def _setting(name, default, lo, hi):
    raw = cp0.setting(name, default) if cp0 is not None \
        else os.environ.get("CP0_" + name, default)
    try:
        return max(lo, min(hi, int(raw)))
    except (TypeError, ValueError):
        return default


def setting_seconds():
    return _setting("SKIMMER_SECONDS", DEFAULT_SECONDS, 5, 600)


def setting_near():
    return _setting("SKIMMER_NEAR", DEFAULT_NEAR, -100, 0)


# ---------------------------------------------------------------- matching
def clean_name(name):
    """BlueZ falls back to Alias = the address ("98-D3-31-..") when no name was
    heard. Treat that (and blanks) as no name."""
    if not name:
        return None
    n = str(name).strip()
    if not n or _MAC_RE.match(n):
        return None
    return n


def match_name(name):
    """-> (glob, module label, source) or None. Case-insensitive, whole name."""
    n = clean_name(name)
    if not n:
        return None
    low = n.lower()
    for glob, label, src in SIGNATURES["names"]:
        if fnmatch.fnmatchcase(low, glob):
            return glob, label, src
    return None


def match_oui(addr, addr_type="public"):
    """-> (prefix, vendor, source) or None. Random (LE privacy) addresses carry
    no vendor, so they never match."""
    if not addr or (addr_type or "public") == "random":
        return None
    a = addr.upper().replace("-", ":")
    for pre, vendor, src in SIGNATURES["ouis"]:
        if a.startswith(pre):
            return pre, vendor, src
    if SIGNATURES["date_prefix"].match(a):
        return a[:8], "date-burnt prefix (20:YY:MM, HC-style)", SIGNATURES["date_source"]
    return None


def match_cod(cls):
    """True if the Class of Device's major class is Uncategorized (0x1F00)."""
    if cls is None:
        return False
    return ((int(cls) >> 8) & 0x1F) == SIGNATURES["cod_major_uncategorized"]


def match_uuid(uuids):
    """-> label of the first serial-module UUID advertised, or None."""
    have = {str(u).lower() for u in (uuids or [])}
    for u, label in SIGNATURES["serial_uuids"]:
        if u in have:
            return label
    return None


def cod_text(cls):
    if cls is None:
        return "none (BLE or not sent)"
    major = (int(cls) >> 8) & 0x1F
    return "0x%06X %s" % (int(cls), _COD_MAJOR.get(major, "major %d" % major))


# ---------------------------------------------------------------- scoring
def assess(dev, near=DEFAULT_NEAR):
    """Judge one device dict {address, addr_type, rssi, name, cls, uuids, ...}.
    Pure. Returns a copy with level, score (0-99), tags and evidence lines."""
    name_hit = match_name(dev.get("name"))
    oui_hit = match_oui(dev.get("address"), dev.get("addr_type"))
    cod_hit = match_cod(dev.get("cls"))
    uuid_hit = match_uuid(dev.get("uuids"))
    rssi = dev.get("rssi")
    peak = dev.get("peak")
    if peak is not None and peak > -200 and (rssi is None or peak > rssi):
        rssi = peak            # judge on the strongest moment of the scan
    is_near = rssi is not None and rssi >= near

    hw = bool(oui_hit or cod_hit or uuid_hit)
    if name_hit and hw:
        level = "ALERT"
    elif oui_hit and cod_hit:
        # a bare module, name unheard or custom: Bluetana's "red" either way
        level = "ALERT"
    elif name_hit or oui_hit:
        level = "SUSPECT"
    elif (cod_hit or uuid_hit) and is_near:
        level = "SUSPECT"
    else:
        level = "CLEAR"

    score = 30 * bool(name_hit) + 30 * bool(oui_hit) + 15 * cod_hit + 15 * bool(uuid_hit)
    if score and is_near:
        score += 20
    score = min(99, score)

    tags = [t for t, on in (("name", name_hit), ("oui", oui_hit), ("cod", cod_hit),
                            ("ffe0", uuid_hit), ("near", is_near and score)) if on]
    ev = []
    if name_hit:
        ev.append((True, "name %s: %s" % (clean_name(dev.get("name")), name_hit[1])))
    else:
        ev.append((False, "name: %s" % (clean_name(dev.get("name")) or "not heard")))
    if oui_hit:
        ev.append((True, "prefix %s: %s" % (oui_hit[0], oui_hit[1])))
    else:
        ev.append((False, "prefix: %s" % ("random addr" if dev.get("addr_type") == "random"
                                          else "not a module maker")))
    ev.append((cod_hit, "class %s" % cod_text(dev.get("cls"))))
    if uuid_hit:
        ev.append((True, uuid_hit))
    if rssi is None:
        ev.append((False, "signal: unknown"))
    elif is_near:
        ev.append((True, "peak %d dBm: very close" % rssi))
    else:
        ev.append((False, "peak %d dBm: %s" % (rssi, "nearby" if rssi >= near - 15
                                                  else "far, likely not this pump")))
    out = dict(dev)
    out.update(level=level, score=score, tags=tags, evidence=ev, near=bool(is_near))
    return out


def rank(assessed):
    """Sort: ALERT first, then SUSPECT, CLEAR; within a level by score, rssi."""
    return sorted(assessed, key=lambda d: (-LEVELS.index(d["level"]), -d["score"],
                                           -(d["rssi"] if d.get("rssi") is not None else -200)))


def summary(assessed):
    c = {lv: 0 for lv in LEVELS}
    for d in assessed:
        c[d["level"]] += 1
    worst = "ALERT" if c["ALERT"] else "SUSPECT" if c["SUSPECT"] else "CLEAR"
    return worst, c


# ---------------------------------------------------------------- sample data
def sample_devices():
    """A believable gas-station scan: two skimmers inside the pump, a hobby BLE
    module in a car, and the usual phones / earbuds / car kit."""
    return [
        {"address": "98:D3:31:F4:2A:10", "addr_type": "public", "rssi": -47,
         "name": "HC-05", "cls": 0x001F00, "uuids": [], "transport": "bredr"},
        {"address": "20:17:01:09:24:37", "addr_type": "public", "rssi": -58,
         "name": None, "cls": 0x001F00, "uuids": [], "transport": "bredr"},
        {"address": "00:06:66:81:E9:FB", "addr_type": "public", "rssi": -91,
         "name": "RNBT-E9FB", "cls": None, "uuids": [], "transport": "bredr"},
        {"address": "5D:21:9A:3C:77:E2", "addr_type": "random", "rssi": -83,
         "name": "JDY-08", "cls": None, "uuids": [], "transport": "le"},
        {"address": "3C:28:6D:12:9F:40", "addr_type": "public", "rssi": -66,
         "name": "Pixel 8", "cls": 0x5A020C, "uuids": [], "transport": "bredr"},
        {"address": "AC:80:0A:55:01:9C", "addr_type": "public", "rssi": -72,
         "name": "WH-1000XM4", "cls": 0x240404, "uuids": [], "transport": "bredr"},
        {"address": "6A:0F:3B:D2:11:8C", "addr_type": "random", "rssi": -61,
         "name": "AirPods Pro", "cls": None, "uuids": [], "transport": "le",
         "mfg": {0x004C: b"\x07\x19"}},
        {"address": "00:1E:AE:40:B2:07", "addr_type": "public", "rssi": -79,
         "name": "My Car", "cls": 0x200408, "uuids": [], "transport": "bredr"},
    ]


# ---------------------------------------------------------------- live scan
def _classic_scanner_cls():
    """The BR/EDR-capable scanner, imported lazily so the FAKE path never even
    imports the D-Bus seam."""
    import btclassic
    return btclassic.ClassicScanner


class Session:
    """One scan. start() -> poll status() -> stop(). In FAKE mode the sample
    devices 'appear' one by one; Bluetooth is never touched."""

    def __init__(self, seconds=None):
        self.fake = _fake()
        self.seconds = seconds or setting_seconds()
        self.near = setting_near()
        self.scanner = None
        self.err = ""
        self.t0 = 0.0
        self.done = False
        self._seen = {}            # addr -> latest device dict (heard this scan)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self.t0 = time.time()
        if not self.fake:
            self.scanner = _classic_scanner_cls()()
            if not self.scanner.start():
                self.err = self.scanner.error or "no BlueZ adapter"
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _observe(self, now):
        if self.fake:
            n = int((now - self.t0) / 0.5) + 1
            return [dict(d) for d in sample_devices()[:n]]
        sc = self.scanner
        if sc is None:
            return []
        snap = sc.snapshot()
        self.err = sc.error or ""
        # BlueZ keeps cached devices with no RSSI; only count ones heard now
        return [d for d in snap if d.get("rssi") is not None]

    def _loop(self):
        try:
            while not self._stop.is_set():
                now = time.time()
                for d in self._observe(now):
                    with self._lock:
                        old = self._seen.get(d["address"])
                        rssi = d.get("rssi")
                        cur = rssi if rssi is not None else -200   # 0 dBm is a real value
                        if old:
                            # keep the best evidence across polls (name arrives late,
                            # rssi peaks as you step closer)
                            d["name"] = d.get("name") or old.get("name")
                            d["cls"] = d.get("cls") if d.get("cls") is not None else old.get("cls")
                            d["uuids"] = sorted(set(d.get("uuids") or []) | set(old.get("uuids") or []))
                            d["peak"] = max(old.get("peak", -200), cur)
                        else:
                            d["peak"] = cur
                        self._seen[d["address"]] = d
                if now - self.t0 >= self.seconds:
                    break
                self._stop.wait(POLL)
        except Exception as e:  # noqa: BLE001  never leave the GUI stuck "scanning"
            self.err = "scan failed: %s: %s" % (type(e).__name__, e)
        finally:
            self._release()
            self.done = True

    def _release(self):
        sc, self.scanner = self.scanner, None
        if sc is not None:
            sc.stop()

    def results(self):
        with self._lock:
            devs = [dict(d) for d in self._seen.values()]
        return rank([assess(d, self.near) for d in devs])

    def status(self):
        res = self.results()
        worst, counts = summary(res)
        el = min(self.seconds, time.time() - self.t0) if self.t0 else 0.0
        return {"mode": mode(), "err": self.err, "elapsed": el, "seconds": self.seconds,
                "done": self.done, "heard": len(res), "level": worst, "counts": counts,
                "results": res, "near": self.near}

    def stop(self):
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._release()
        self.done = True


if __name__ == "__main__":
    for d in rank([assess(x) for x in sample_devices()]):
        print("%-7s %2d %-17s %4s %-12s %s" % (d["level"], d["score"], d["address"],
              d["rssi"], d.get("name") or "-", "+".join(d["tags"])))
