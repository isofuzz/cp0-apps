#!/usr/bin/env python3
"""wifi_attack: the shared CardputerZero Wi-Fi driver for adapter detection,
monitor mode, airodump AP+client scanning and deauth. Used by the `recon` and
`deauth` apps.

All real hardware I/O is gated on cp0.HEADLESS: under a preview and on-device
`cp0-app test`, HEADLESS is set, so every iw / airmon-ng / airodump-ng /
aireplay-ng / sudo call is skipped and FAKE data is served instead; on the
device FAKE is False and the real paths run. Real paths are marked
"needs on-device verification".

Safety rules (every app that imports this relies on them):
  * The built-in wlan0 carries the default route and is never put into monitor
    mode. Monitor and deauth only run on a monitor-capable USB adapter (the Alfa
    AWUS036ACM, MT7612U) that is not the default-route interface.
  * Everything shells out with an argument list (never shell=True); BSSIDs and
    channels come only from our own scan and are re-validated before use.
  * Every Popen is tracked and killed on exit (kill_all / restore_all).
  * sudo is passwordless on the device; the calls use `sudo -n` so they never block.
"""
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

import cp0

FAKE = cp0.HEADLESS

SCAN_SECS = 8.0                 # airodump scan sweep length (monitor mode)
SCRATCH = os.path.join(tempfile.gettempdir(), "cp0-wifi")   # airodump scratch files
os.makedirs(SCRATCH, exist_ok=True)


_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")


# ---------------------------------------------------------------- validation
def valid_bssid(b):
    return bool(_MAC_RE.match(b or ""))


def valid_chan(c):
    try:
        return 1 <= int(str(c)) <= 196
    except (TypeError, ValueError):
        return False


def safe_name(s):
    s = re.sub(r"[^A-Za-z0-9_.-]+", "_", (s or "net").strip())
    return (s.strip("._") or "net")[:24]


# ---------------------------------------------------------------- subprocess
# Every Popen is tracked and killed on exit / mode-change so a quit app never
# leaves airodump, a deauth flood or hcxdumptool running.
_PROCS = []


def _run(args, timeout=6):
    """Run once, capture text. Returns stdout ('' on any failure). Never raises."""
    try:
        return subprocess.run(args, capture_output=True, text=True,
                              timeout=timeout).stdout
    except Exception:  # noqa: BLE001
        return ""


def _spawn(args, **kw):
    if args and os.path.basename(args[0]) in cp0.HEAVY:
        args = cp0.capped(args)                  # crackers get a memory ceiling
    p = subprocess.Popen(args, **kw)
    _PROCS.append(p)
    return p


def _kill(p):
    try:
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=0.6)
            except Exception:  # noqa: BLE001
                p.kill()
    except Exception:  # noqa: BLE001
        pass


def kill_all():
    for p in _PROCS:
        _kill(p)
    _PROCS.clear()


def have(tool):
    """Is a CLI tool installed? (Always True in FAKE so previews show every path.)"""
    return FAKE or bool(shutil.which(tool))


# ---------------------------------------------------------------- adapters
# Needs on-device verification: the `iw dev` / `iw phy` / `ip route` parsing
# below is a best effort. The built-in is the interface carrying the default
# route (never touched). A monitor-capable adapter supports monitor mode and is
# not the default-route interface (the Alfa). Exact driver names and iw output
# can only be confirmed on the hardware; on any error, return just the built-in.
def _default_route_iface():
    for line in _run(["ip", "route", "show", "default"]).splitlines():
        m = re.search(r"\bdev\s+(\S+)", line)
        if m:
            return m.group(1)
    return None


def _phy_monitor_support():
    """phy name -> True if it advertises monitor mode (from `iw phy`)."""
    res, cur, in_modes = {}, None, False
    for line in _run(["iw", "phy"], timeout=8).splitlines():
        s = line.strip()
        if s.startswith("Wiphy "):
            cur = s.split()[1]
            res[cur] = False
            in_modes = False
        elif "Supported interface modes" in s:
            in_modes = True
        elif in_modes and s.startswith("*"):
            if "monitor" in s:
                res[cur] = True
        elif in_modes and s:
            in_modes = False
    return res


def _driver(ifname):
    try:
        return os.path.basename(os.readlink("/sys/class/net/%s/device/driver" % ifname))
    except OSError:
        return ""


def list_adapters():
    """List Wi-Fi interfaces with capabilities. Each dict:
        ifname, phy, driver, type (managed/monitor), monitor (supports monitor),
        default_route (bool), capable (monitor-capable USB adapter = the Alfa).
    FAKE returns the built-in wlan0 (scan only) and the Alfa wlan1 (monitor);
    set CP0_FAKE=noalfa to preview the scan-only (no monitor adapter) path."""
    if FAKE:
        if os.environ.get("CP0_FAKE") == "noalfa":
            return [{"ifname": "wlan0", "phy": "phy0", "driver": "brcmfmac",
                     "type": "managed", "monitor": False, "default_route": True,
                     "capable": False}]
        return [
            {"ifname": "wlan0", "phy": "phy0", "driver": "brcmfmac", "type": "managed",
             "monitor": False, "default_route": True, "capable": False},
            {"ifname": "wlan1", "phy": "phy1", "driver": "mt76x2u", "type": "managed",
             "monitor": True, "default_route": False, "capable": True},
        ]
    mon_support = _phy_monitor_support()
    dflt = _default_route_iface()
    adapters, cur_phy, cur_if = [], None, None
    pending = {}
    for line in _run(["iw", "dev"], timeout=8).splitlines():
        s = line.strip()
        if s.startswith("phy#"):
            cur_phy = "phy" + s[4:]
            pending = {}
        elif s.startswith("Unnamed/non-netdev"):   # e.g. a P2P-device; its `type`
            pending = {}                            # line must not clobber the last iface
        elif s.startswith("Interface "):
            cur_if = s.split(None, 1)[1]
            pending = {"ifname": cur_if, "phy": cur_phy, "type": "managed"}
            adapters.append(pending)
        elif s.startswith("type ") and pending:
            pending["type"] = s.split(None, 1)[1]
    for a in adapters:
        a["driver"] = _driver(a["ifname"])
        a["monitor"] = bool(mon_support.get(a["phy"], False)) or a["type"] == "monitor"
        a["default_route"] = a["ifname"] == dflt
        a["capable"] = a["monitor"] and not a["default_route"]
    if not adapters:                      # at least report the built-in
        adapters = [{"ifname": dflt or "wlan0", "phy": "phy0", "driver": "", "type": "managed",
                     "monitor": False, "default_route": True, "capable": False}]
    return adapters


def monitor_adapter(adapters):
    """The first monitor-capable adapter (the Alfa), or None."""
    for a in adapters:
        if a.get("capable"):
            return a
    return None


# ---------------------------------------------------------------- monitor mode
# Needs on-device verification: `airmon-ng start <iface>` renames the interface
# (usually to <iface>mon or monN). Parse its output, then confirm by finding the
# monitor-type iface on the same phy via `iw dev`. `airmon-ng check kill` is
# deliberately not run: it would tear down NetworkManager and disturb the
# built-in wlan0 and the default route. Teardown: `airmon-ng stop <monif>`.
_MONITOR = {"monif": None, "base": None}


def _find_monitor_iface(phy):
    cur_phy = None
    cur_if = None
    for line in _run(["iw", "dev"], timeout=8).splitlines():
        s = line.strip()
        if s.startswith("phy#"):
            cur_phy = "phy" + s[4:]
        elif s.startswith("Interface "):
            cur_if = s.split(None, 1)[1]
        elif s.startswith("type ") and cur_phy == phy and "monitor" in s:
            return cur_if
    return None


def start_monitor(adapter):
    """Put a monitor-capable adapter into monitor mode. Returns the monitor
    iface name (e.g. wlan1mon) or None. FAKE just returns a plausible name."""
    if FAKE:
        _MONITOR["monif"] = adapter["ifname"] + "mon"
        _MONITOR["base"] = adapter["ifname"]
        return _MONITOR["monif"]
    if not adapter or not adapter.get("capable"):
        return None
    out = _run(["sudo", "-n", "airmon-ng", "start", adapter["ifname"]], timeout=15)
    monif = None
    m = re.search(r"monitor mode.*enabled.*?\]?(\w+mon|\bmon\d+)", out)
    if m:
        monif = m.group(1)
    monif = monif or _find_monitor_iface(adapter["phy"]) or (adapter["ifname"] + "mon")
    _MONITOR["monif"] = monif
    _MONITOR["base"] = adapter["ifname"]
    return monif


def stop_monitor():
    """Take the adapter back out of monitor mode and restore it. Safe to call
    any time (no-op if monitor was never started)."""
    monif = _MONITOR.get("monif")
    if not monif:
        return
    if not FAKE:
        _run(["sudo", "-n", "airmon-ng", "stop", monif], timeout=15)
    _MONITOR["monif"] = None
    _MONITOR["base"] = None


def restore_all():
    """Called on exit: kill every subprocess and leave the radio as we found it."""
    kill_all()
    stop_monitor()


def set_channel(monif, chan):
    """Lock the monitor iface to a channel. A standalone deauth (no airodump
    running) must transmit on the target AP's channel or the frames go nowhere.
    Needs on-device verification: `iw dev <monif> set channel N`."""
    if FAKE or not monif or not valid_chan(chan):
        return
    _run(["sudo", "-n", "iw", "dev", monif, "set", "channel", str(int(chan))], timeout=6)


# ---------------------------------------------------------------- airodump CSV
def parse_airodump_csv(text):
    """Parse an airodump-ng CSV dump into (aps, stations).
      aps:      list of dict ssid/bssid/sig/sec/chan
      stations: list of dict mac/bssid/sig  (bssid = the AP it is associated to)
    sig is 0..100 (converted from dBm power)."""
    aps, stations = [], []
    section = "ap"
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("BSSID,"):
            section = "ap"
            continue
        if line.startswith("Station MAC,"):
            section = "sta"
            continue
        cols = [c.strip() for c in line.split(",")]
        if section == "ap" and len(cols) >= 14 and valid_bssid(cols[0]):
            aps.append({
                "bssid": cols[0].lower(),
                "chan": cols[3],
                "sec": (cols[5] or "open").split()[0].lower() if cols[5] else "open",
                "sig": _dbm_pct(cols[8]),
                "ssid": cols[13] or "<hidden>",
            })
        elif section == "sta" and len(cols) >= 6 and valid_bssid(cols[0]):
            ap = cols[5].lower()
            if valid_bssid(ap):
                stations.append({"mac": cols[0].lower(), "bssid": ap,
                                 "sig": _dbm_pct(cols[3])})
    return aps, stations


def _dbm_pct(s):
    try:
        dbm = int(s)
    except (TypeError, ValueError):
        return 0
    if dbm == -1 or dbm == 0:          # airodump uses -1 for "unknown"
        return 0
    return max(0, min(100, 2 * (dbm + 100)))


# ---------------------------------------------------------------- scan
# sample networks (and associated clients) so a preview looks real
SAMPLE = [
    {"ssid": "home-wifi", "sig": 92, "sec": "wpa2", "chan": "6", "bssid": "a1:b2:c3:d4:e5:01",
     "clients": [{"mac": "de:ad:be:ef:00:11", "sig": 64}, {"mac": "de:ad:be:ef:00:12", "sig": 40}]},
    {"ssid": "home-wifi-iot", "sig": 70, "sec": "wpa2", "chan": "6", "bssid": "a1:b2:c3:d4:e5:0a",
     "clients": [{"mac": "de:ad:be:ef:00:21", "sig": 55}]},
    {"ssid": "Verizon_Z9P47", "sig": 84, "sec": "wpa2", "chan": "11", "bssid": "a1:b2:c3:d4:e5:02",
     "clients": []},
    {"ssid": "XFSETUP-5FE6", "sig": 61, "sec": "wpa2", "chan": "1", "bssid": "a1:b2:c3:d4:e5:03",
     "clients": []},
    {"ssid": "<hidden>", "sig": 58, "sec": "wpa2ent", "chan": "36", "bssid": "a1:b2:c3:d4:e5:04",
     "clients": []},
    {"ssid": "CoffeeBar", "sig": 44, "sec": "open", "chan": "6", "bssid": "a1:b2:c3:d4:e5:05",
     "clients": [{"mac": "de:ad:be:ef:00:31", "sig": 30}]},
    {"ssid": "nest-guest", "sig": 39, "sec": "wpa2", "chan": "44", "bssid": "a1:b2:c3:d4:e5:06",
     "clients": []},
    {"ssid": "DIRECT-5fHP", "sig": 33, "sec": "wpa2", "chan": "11", "bssid": "a1:b2:c3:d4:e5:07",
     "clients": []},
    {"ssid": "linksys", "sig": 20, "sec": "wep", "chan": "6", "bssid": "a1:b2:c3:d4:e5:09",
     "clients": []},
]


def _sample_scan():
    import copy
    return copy.deepcopy(SAMPLE)


def scan_managed():
    """Nearby APs via nmcli (works on any interface, including the built-in).
    No client list: a managed scan can't see associated stations. FAKE returns
    the sample without clients populated."""
    if FAKE:
        nets = _sample_scan()
        for n in nets:
            n["clients"] = []          # managed scan can't enumerate clients
        return nets
    if not shutil.which("nmcli"):
        return []
    out = _run(["nmcli", "-t", "-f", "SIGNAL,SECURITY,CHAN,BSSID,SSID",
                "dev", "wifi", "list", "--rescan", "yes"], timeout=25)
    nets, seen = [], set()
    for line in out.splitlines():
        p = [x.replace("\\:", ":") for x in re.split(r"(?<!\\):", line)]
        if len(p) < 5:
            continue
        bssid = p[3]
        if not valid_bssid(bssid) or bssid in seen:
            continue
        seen.add(bssid)
        nets.append({"sig": int(p[0]) if p[0].isdigit() else 0,
                     "sec": (p[1] or "open").split()[0].lower(),
                     "chan": p[2], "bssid": bssid.lower(),
                     "ssid": p[4] or "<hidden>", "clients": []})
    nets.sort(key=lambda n: -n["sig"])
    return nets


def scan_monitor(monif):
    """A short all-channel airodump sweep on the monitor iface, parsed from CSV,
    so each AP also carries its associated CLIENTS. FAKE -> sample with clients.

    Needs on-device verification: the airodump-ng CSV field order, the
    dBm->percent mapping, and that the sweep length finds the quieter networks."""
    if FAKE:
        time.sleep(0.05)
        return _sample_scan()
    if not monif or not shutil.which("airodump-ng"):
        return []
    prefix = os.path.join(SCRATCH, "scan")
    _cleanup(prefix)
    p = _spawn(["sudo", "-n", "airodump-ng", "-w", prefix, "--output-format", "csv",
                "--write-interval", "1", monif],
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(SCAN_SECS)
    _kill(p)
    csv = prefix + "-01.csv"
    try:
        text = open(csv, errors="replace").read()
    except OSError:
        return []
    aps, stations = parse_airodump_csv(text)
    by = {a["bssid"]: dict(a, clients=[]) for a in aps}
    for st in stations:
        if st["bssid"] in by:
            by[st["bssid"]]["clients"].append({"mac": st["mac"], "sig": st["sig"]})
    nets = sorted(by.values(), key=lambda n: -n["sig"])
    return nets


def _cleanup(prefix):
    try:
        d = os.path.dirname(prefix)
        base = os.path.basename(prefix)
        for f in os.listdir(d):
            if f.startswith(base + "-"):
                os.remove(os.path.join(d, f))
    except OSError:
        pass


# ---------------------------------------------------------------- deauth
def deauth(monif, bssid, client=None, count=5):
    """Send `count` deauth frames to force a reconnect. Only against an AP you
    own; the UI confirms first. client=None broadcasts. Returns (ok, msg).

    Needs on-device verification: `aireplay-ng --deauth` needs the adapter locked
    to the AP's channel (airodump on the same monif handles that during capture);
    some drivers want `--ignore-negative-one`."""
    if not valid_bssid(bssid):
        return False, "bad bssid"
    if client is not None and not valid_bssid(client):
        return False, "bad client"
    if FAKE:
        return True, "sent %d deauth -> %s" % (count, client or "broadcast")
    if not monif or not shutil.which("aireplay-ng"):
        return False, "aireplay-ng / monitor adapter missing"
    args = ["sudo", "-n", "aireplay-ng", "--deauth", str(int(count)), "-a", bssid]
    if client:
        args += ["-c", client]
    args.append(monif)
    _spawn(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True, "sent %d deauth -> %s" % (count, client or "broadcast")
