#!/usr/bin/env python3
"""pineap: passively spot a Wi-Fi Pineapple / KARMA rogue access point.

A "Pineapple" (or any KARMA/MANA box) lures devices by beaconing a crowd of
unrelated network names from ONE radio -- "attwifi", "xfinitywifi",
"Starbucks", a stranger's home SSID -- so that whatever network your phone has
joined before, it still sees a familiar name and connects. From the outside
that looks like a single radio (one BSSID block, one channel, one signal level)
carrying many UNRELATED SSIDs, instead of the one-or-two related names a normal
access point beacons.

pineap groups every AP in a passive scan into "radios" by the top five octets
of the BSSID and the channel, then counts the distinct SSIDs each radio
advertises:

  CLEAR    no radio is beaconing a suspicious number of names
  SUSPECT  a radio beacons several names (could be a busy multi-SSID router)
  ALERT    a radio beacons many UNRELATED names -- the KARMA signature; it beeps

A normal router that broadcasts a family of names (HomeNet / HomeNet-Guest /
HomeNet-5G) from sequential BSSIDs is NOT a pineapple, so pineap recognises a
shared name family and keeps those CLEAR/SUSPECT -- never ALERT. The number of
names it takes to ALERT is PINEAP_MIN (default 5).

It only listens: a normal NetworkManager scan (`nmcli device wifi list`, no
root, built-in adapter), the same probe requests any phone sends. It never
deauths, associates, or creates an AP.

Nothing here draws; main.py and cli.py import it. Headless without CP0_REAL a
sample scan with one pineapple and one benign multi-SSID router stands in, and
no tool runs.
"""
import json
import os
import sys
import threading
import time

_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import wifiscan

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

SCAN_EVERY = 6.0            # seconds between scans
LEVELS = ("CLEAR", "SUSPECT", "ALERT")
DEFAULT_MIN = 5            # distinct unrelated names for ALERT


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def mode():
    return "sample" if _fake() else "real"


def setting_iface():
    if cp0 is not None:
        return cp0.setting("PINEAP_IFACE", "auto")
    return os.environ.get("CP0_PINEAP_IFACE") or "auto"


def setting_min():
    raw = cp0.setting("PINEAP_MIN", DEFAULT_MIN) if cp0 is not None \
        else os.environ.get("CP0_PINEAP_MIN", DEFAULT_MIN)
    try:
        return max(3, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_MIN


def find_iface():
    return wifiscan.find_iface(setting_iface())


# ---------------------------------------------------------------- detection
def radio_key(ap):
    """Group APs onto the same physical radio: the first five BSSID octets plus
    the channel. A Pineapple hands out a different name per BSSID but increments
    only the last octet, so the whole crowd shares this key."""
    prefix = ap["bssid"].rsplit(":", 1)[0]
    return (prefix, ap["channel"])


def _common_prefix(strings):
    """The shared leading characters of every string (character-wise, not path-
    aware). '' if they share nothing."""
    if not strings:
        return ""
    s1, s2 = min(strings), max(strings)
    i = 0
    while i < len(s1) and i < len(s2) and s1[i] == s2[i]:
        i += 1
    return s1[:i]


def _family(ssids):
    """True if these names look like one network's family (a shared base, e.g.
    HomeNet / HomeNet-Guest / HomeNet-5G) rather than an unrelated crowd. One
    name is never a crowd. Any single odd name collapses the common prefix, which
    is exactly when we want to stop calling it benign."""
    ss = [s for s in ssids if s]
    if len(ss) < 2:
        return True
    pre = _common_prefix([s.lower() for s in ss])
    return len(pre.strip(" -_.")) >= 3


def analyze(aps, min_ssids=DEFAULT_MIN):
    """Cluster a scan by radio and judge each. Returns (level, radios): radios
    are dicts {prefix, channel, ssids (sorted), count, signal (best dBm), open,
    secure, flag ('' | KARMA | MULTI | ODD), level, why}, worst first. Pure."""
    groups = {}
    for ap in aps:
        g = groups.setdefault(radio_key(ap), {"aps": [], "ssids": set()})
        g["aps"].append(ap)
        if ap["ssid"]:
            g["ssids"].add(ap["ssid"])
    radios, worst = [], 0
    for (prefix, channel), g in groups.items():
        names = sorted(g["ssids"])
        n = len(names)
        best = max((a["signal"] for a in g["aps"]), default=-100.0)
        openc = sum(1 for a in g["aps"] if not a["secure"])
        secure = any(a["secure"] for a in g["aps"])
        fam = _family(names)
        flag, level, why = "", "CLEAR", ""
        if n >= min_ssids and not fam:
            flag, level = "KARMA", "ALERT"
            why = "one radio beaconing %d unrelated names" % n
        elif n >= min_ssids and fam:
            flag, level = "MULTI", "SUSPECT"
            why = "%d names, but one name family (looks like a multi-SSID router)" % n
        elif n >= 3 and not fam:
            flag, level = "ODD", "SUSPECT"
            why = "%d unrelated names on one radio" % n
        radios.append({"prefix": prefix, "channel": channel, "ssids": names,
                       "count": n, "signal": best, "open": openc, "secure": secure,
                       "flag": flag, "level": level, "why": why})
        worst = max(worst, LEVELS.index(level))
    radios.sort(key=lambda r: (-LEVELS.index(r["level"]), -r["count"], -r["signal"]))
    return LEVELS[worst], radios


# ---------------------------------------------------------------- sample data
SAMPLE_NMCLI = "\n".join([
    # a pineapple: one radio, six unrelated OPEN names, loud and close
    r"DE\:AD\:BE\:EF\:00\:01:attwifi:6:2437 MHz:96:",
    r"DE\:AD\:BE\:EF\:00\:02:xfinitywifi:6:2437 MHz:95:",
    r"DE\:AD\:BE\:EF\:00\:03:Starbucks WiFi:6:2437 MHz:94:",
    r"DE\:AD\:BE\:EF\:00\:04:Google Starbucks:6:2437 MHz:94:",
    r"DE\:AD\:BE\:EF\:00\:05:HomeDepot:6:2437 MHz:93:",
    r"DE\:AD\:BE\:EF\:00\:06:JetBlue WiFi:6:2437 MHz:92:",
    # a benign multi-SSID home router: one radio, a name family, secured
    r"A4\:2B\:B0\:11\:22\:30:HomeNet:36:5180 MHz:78:WPA2",
    r"A4\:2B\:B0\:11\:22\:31:HomeNet-Guest:36:5180 MHz:77:WPA2",
    r"A4\:2B\:B0\:11\:22\:32:HomeNet-5G:36:5180 MHz:76:WPA2",
    # ordinary neighbours, one name each
    r"10\:DA\:43\:B6\:EE\:70:Neighbor-2G:1:2412 MHz:55:WPA2",
    r"3C\:37\:86\:DB\:17\:FC:CornerCafe:11:2462 MHz:40:WPA2",
])


def sample_scan(jitter=0):
    aps = wifiscan.parse_nmcli(SAMPLE_NMCLI)
    for a in aps:
        a["signal"] += jitter
    return aps


# ---------------------------------------------------------------- watcher
class Watcher:
    """Scans on a thread and exposes status() to the GUI (mirrors apwatch)."""

    def __init__(self):
        self.fake = _fake()
        self.iface = None if self.fake else find_iface()
        self.min = setting_min()
        self.level, self.radios, self.err = "CLEAR", [], ""
        self.raw, self.scans, self.last = [], 0, 0.0
        self._lock = threading.Lock()
        self._stop = False
        self._wake = threading.Event()

    def start(self):
        self._stop = False
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        n = 0
        while not self._stop:
            if self.fake:
                aps, err = sample_scan((-1, 0, 1, 0)[n % 4]), ""
                raw = SAMPLE_NMCLI.splitlines()
            elif not self.iface:
                aps, err, raw = [], "no wi-fi adapter (set PINEAP_IFACE)", []
            else:
                aps, err, raw = wifiscan.run_scan(self.iface)
            n += 1
            with self._lock:
                if not err:
                    self.level, self.radios = analyze(aps, self.min)
                    self.raw = raw
                self.err = err
                self.scans += 1
                self.last = time.time()
            self._wake.wait(SCAN_EVERY if not err else 10)
            self._wake.clear()

    def status(self):
        with self._lock:
            return {"level": self.level, "radios": list(self.radios), "err": self.err,
                    "scans": self.scans, "iface": self.iface, "min": self.min,
                    "mode": mode()}

    def stop(self):
        self._stop = True
        self._wake.set()


if __name__ == "__main__":
    lvl, radios = analyze(sample_scan())
    print(lvl)
    for r in radios:
        print(r["prefix"], "ch%d" % r["channel"], r["count"], r["flag"], r["ssids"])
