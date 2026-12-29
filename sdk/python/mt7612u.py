#!/usr/bin/env python3
"""mt7612u.py: shared helpers for the external USB Wi-Fi adapter on the
CardputerZero (any common monitor-capable chipset, not only the MT7612U).

The module keeps its historical name so callers don't change; `wifiadapter.py`
is a same-API alias. The adapter is found by driver, never by interface name
(see find_iface), and is never the radio carrying the default route (the
onboard brcmfmac, which holds the network link and SSH).

Supported drivers, best first (QUIRKS below holds the per-driver details):
  mt76x2u    MT7612U: Alfa AWUS036ACM. Tested on the device. 2.4 GHz only
             here (5 GHz monitor is flaky) and needs the cold-RX warm-up.
  mt76x0u    MT7610U: Alfa AWUS036ACHM, TP-Link Archer T2U/T1U.
  mt7925u    MT7925 (Wi-Fi 7) USB sticks, Netgear A8500/A9000.
  rtw88_*    RTL8812AU/8811AU/8821AU/8814AU/8822BU: Alfa AWUS036ACH/ACS,
             AWUS1900, TP-Link Archer T2U Plus/T3U/T4U. Monitor + injection,
             no active monitor.
  ath9k_htc  AR9271: Alfa AWUS036NHA, TP-Link TL-WN722N v1 (2.4 GHz);
             AR7010 sticks are dual-band.
  rt2800usb  RT3070/RT5372/RT5572: Alfa AWUS036NH, Panda PAU06/PAU09.
  mt7921u    MT7921AU: Alfa AWUS036AXML, Panda PAU0F. Picked last: monitor
             mode is reportedly broken on the 6.18 kernel (managed scans work).
Everything except mt76x2u is untested on hardware here (in-tree drivers on
the device's kernel; behaviour taken from the driver docs and bug trackers).
Any other USB driver whose phy advertises monitor mode is used too, ranked
after the known-good list, 2.4 GHz only until proven.

Override: the cp0 setting WIFI_ADAPTER=<iface> (env CP0_WIFI_ADAPTER, or a
line in ~/.config/cp0/settings) forces one interface; 'auto' (default) picks.

The functions were pulled out of the Wi-Fi apps that use them:
  apps/wraith/sense.py       find_iface, monitor_up, the cold-RX re-kick, the
                             channel-hopping beacon sweep
  apps/probe/probe.py        monitor_up + warm-up
  apps/sentry/sentry.py      warm-up + hopper
  apps/wardrive/wardrive.py  managed-mode `iw scan` parse + prep
It ships to the device's site-packages next to cp0.

Stdlib only. Shells out to iw/ip/nmcli/tshark via `sudo -n` (the device has
passwordless sudo). Any gh0st app that calls the monitor/scan helpers must be
listed in /etc/gh0st/unsandboxed: gh0st runs apps in a bwrap sandbox with
no_new_privs + unshare-net, so `sudo iw` fails silently inside it.

Library:
    from mt7612u import find_iface, monitor_up, warm, scan, Hopper, restore
    iface = find_iface()               # 'wlan1' or None (not plugged in)
    if warm(iface):                    # monitor mode (+ cold-RX re-kick on mt76x2u)
        hop = Hopper(iface); hop.start()   # hops the channels this driver handles
        ...  # your own tshark capture on `iface`
        hop.stop()
    restore(iface)                     # always: back to managed + up when done

    nets = scan(iface)                 # managed-mode scan -> [{bssid,ssid,...}]
    scan_channels(iface)               # (1, 6, 11[, 36 ... 161]) for this driver
    quirks_for(driver_of(iface))       # {needs_warm, bands, monitor_ok, notes, ...}

CLI (quick on-device check):
    mt7612u.py find        # detected iface + driver + quirks (or "none")
    mt7612u.py adapters    # every USB Wi-Fi candidate, ranked
    mt7612u.py warm        # monitor up + warm; report whether frames flowed
    mt7612u.py scan        # managed-mode scan; print the networks heard
    mt7612u.py restore     # put the adapter back to managed + up (sane state)
    mt7612u.py selftest    # offline checks of the selection logic (fake sysfs)
"""
from __future__ import annotations

import glob
import os
import re
import subprocess
import threading
import time

# ---------------------------------------------------------------- params
SETTING = "WIFI_ADAPTER"           # cp0 setting: an iface name, or 'auto'
CH_24 = (1, 6, 11)
CH_5 = (36, 40, 44, 48, 149, 153, 157, 161)   # non-DFS 5 GHz
# The safe 2.4 GHz default, kept for callers that import it. Per-adapter lists
# come from scan_channels(iface).
SCAN_CHANNELS = CH_24
# Never the adapter: onboard radios (they carry the link and SSH).
ONBOARD_DRIVERS = ("brcmfmac", "brcmsmac")

# Per-driver quirks. Keys ending in '*' match by prefix. rank: lower wins when
# several adapters are plugged in. bands: what the driver handles reliably in
# monitor mode (intersected with what the phy reports). needs_warm: the
# mt76x2u cold-RX glitch (monitor up with no RX until re-kicked).
# monitor_ok: False = monitor mode known-broken (still used for managed scans).
QUIRKS = {
    "mt76x2u":   {"rank": 0, "needs_warm": True, "bands": ("2.4",), "monitor_ok": True,
                  "tested": True,
                  "notes": "MT7612U (Alfa AWUS036ACM); 5 GHz monitor flaky, so 2.4 only"},
    "mt76x2":    {"rank": 0, "needs_warm": True, "bands": ("2.4",), "monitor_ok": True,
                  "tested": False, "notes": "older name of the mt76x2u driver"},
    "mt76x0u":   {"rank": 1, "needs_warm": False, "bands": ("2.4", "5"), "monitor_ok": True,
                  "tested": False, "notes": "MT7610U (Alfa AWUS036ACHM, Archer T2U)"},
    "mt7925u":   {"rank": 2, "needs_warm": False, "bands": ("2.4", "5"), "monitor_ok": True,
                  "tested": False, "notes": "MT7925 Wi-Fi 7 USB"},
    "rtw88_*":   {"rank": 3, "needs_warm": False, "bands": ("2.4", "5"), "monitor_ok": True,
                  "tested": False,
                  "notes": "Realtek 88xxAU/BU (Alfa ACH/ACS/AWUS1900); no active monitor"},
    "ath9k_htc": {"rank": 4, "needs_warm": False, "bands": ("2.4", "5"), "monitor_ok": True,
                  "tested": False, "notes": "AR9271 (AWUS036NHA, TL-WN722N v1) is 2.4 only"},
    "rt2800usb": {"rank": 5, "needs_warm": False, "bands": ("2.4", "5"), "monitor_ok": True,
                  "tested": False, "notes": "RT3070/RT5372 2.4 only, RT5572 dual-band"},
    "mt7921u":   {"rank": 9, "needs_warm": False, "bands": ("2.4", "5"), "monitor_ok": False,
                  "tested": False,
                  "notes": "MT7921AU (AXML, PAU0F); monitor reportedly broken on 6.18"},
}
# Any other USB driver whose phy advertises monitor mode.
UNKNOWN_QUIRKS = {"rank": 8, "needs_warm": False, "bands": ("2.4",), "monitor_ok": None,
                  "tested": False, "notes": "unknown driver: 2.4 GHz only until proven"}

_DN = subprocess.DEVNULL


# ---------------------------------------------------------------- process glue
def _sudo(*args, timeout=6):
    """Fire-and-forget `sudo -n <args>`; swallow everything (best-effort setup)."""
    try:
        subprocess.run(["sudo", "-n", *args], stdout=_DN, stderr=_DN, timeout=timeout)
    except Exception:  # noqa: BLE001
        pass


def _sudo_out(*args, timeout=20):
    """`sudo -n <args>` capturing stdout. Returns (rc, stdout)."""
    try:
        r = subprocess.run(["sudo", "-n", *args], capture_output=True, text=True,
                           timeout=timeout)
        return r.returncode, r.stdout
    except Exception:  # noqa: BLE001
        return 1, ""


def kill_captures():
    """Reap any stray capture holding the adapter. Exact-name (-x) so it can't
    match this Python process, which `pkill -f tshark` would."""
    _sudo("pkill", "-x", "dumpcap", timeout=3)
    _sudo("pkill", "-x", "tshark", timeout=3)


# ---------------------------------------------------------------- quirks (pure)
def quirks_for(driver):
    """The QUIRKS entry for a driver name (exact, then 'prefix*'), else
    UNKNOWN_QUIRKS. Always returns a fresh dict with a 'known' flag."""
    d = driver or ""
    q = QUIRKS.get(d)
    if q is None:
        for key, val in QUIRKS.items():
            if key.endswith("*") and d.startswith(key[:-1]):
                q = val
                break
    out = dict(q if q is not None else UNKNOWN_QUIRKS)
    out["known"] = q is not None
    return out


def channels_for(driver, phy_bands=None, five=True):
    """Channels to hop for a driver: 2.4 GHz always, plus 5 GHz when the driver
    handles it reliably, the phy has it (phy_bands None = unknown, trust the
    driver) and the caller wants it."""
    bands = set(quirks_for(driver)["bands"])
    if phy_bands:
        bands &= set(phy_bands)
    if five and "5" in bands:
        return CH_24 + CH_5
    return CH_24


def parse_phy_info(text):
    """`iw phy <phy> info` -> {"monitor": bool, "bands": set of '2.4'/'5'/'6'}."""
    monitor, bands, in_modes = False, set(), False
    for line in text.splitlines():
        s = line.strip()
        if "Supported interface modes" in s:
            in_modes = True
            continue
        if in_modes:
            if s.startswith("*"):
                if s[1:].strip() == "monitor":
                    monitor = True
                continue
            in_modes = False
        m = re.match(r"\*\s*(\d{4})(?:\.\d+)?\s*MHz", s)
        if m and "disabled" not in s:
            f = int(m.group(1))
            bands.add("2.4" if f < 3000 else ("5" if f < 5925 else "6"))
    return {"monitor": monitor, "bands": bands}


def parse_proc_route(text):
    """/proc/net/route -> the interface of the first default route, or None."""
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) >= 8 and f[1] == "00000000" and f[7] == "00000000":
            return f[0]
    return None


def rank_adapters(cands, default_route=None):
    """Order candidate adapters best first and drop the ones we must not use.
    cands: [{ifname, driver, usb (bool), monitor (bool|None from the phy)}].
    Dropped: the default-route interface, onboard drivers, non-USB devices,
    and unknown drivers whose phy doesn't advertise monitor mode.
    Returns the kept dicts, each with its quirks under 'quirks'."""
    kept = []
    for c in cands:
        drv = c.get("driver") or ""
        if not drv or c.get("ifname") == default_route:
            continue
        if drv in ONBOARD_DRIVERS or not c.get("usb"):
            continue
        q = quirks_for(drv)
        if not q["known"] and not c.get("monitor"):
            continue
        kept.append(dict(c, quirks=q))
    kept.sort(key=lambda c: (c["quirks"]["rank"], c["ifname"]))
    return kept


def pick_adapter(cands, default_route=None, want="auto"):
    """The interface name to use, or None. `want` (the WIFI_ADAPTER setting)
    picks one by name, but still never the default route or an onboard radio."""
    ranked = rank_adapters(cands, default_route)
    if want and want != "auto":
        return next((c["ifname"] for c in ranked if c["ifname"] == want), None)
    return ranked[0]["ifname"] if ranked else None


# ---------------------------------------------------------------- discovery
def _setting(name, default=None):
    """A cp0 setting without importing cp0 (which needs Pillow); see cp0conf."""
    import cp0conf
    return cp0conf.setting(name, default)

def _link_name(path):
    try:
        return os.path.basename(os.readlink(path))
    except OSError:
        return None


def driver_of(iface, root="/sys/class/net"):
    return _link_name(os.path.join(root, iface, "device", "driver")) if iface else None


def _is_usb(devpath):
    sub = _link_name(os.path.join(devpath, "subsystem"))
    if sub:
        return sub == "usb"
    return "/usb" in os.path.realpath(devpath)


def _phy_name(iface, root="/sys/class/net"):
    try:
        with open(os.path.join(root, iface, "phy80211", "name")) as f:
            return f.read().strip() or None
    except OSError:
        return None


def _iw_phy_info(phy):
    """Parsed `iw phy <phy> info` ({} when iw is missing or fails). No sudo."""
    if not phy:
        return {}
    try:
        r = subprocess.run(["iw", "phy", phy, "info"], capture_output=True,
                           text=True, timeout=5)
        return parse_phy_info(r.stdout) if r.returncode == 0 else {}
    except Exception:  # noqa: BLE001
        return {}


def default_route_iface(route_file="/proc/net/route"):
    try:
        with open(route_file) as f:
            return parse_proc_route(f.read())
    except OSError:
        return None


def list_candidates(root="/sys/class/net", phy_info=_iw_phy_info):
    """Every wireless interface under `root` as a candidate dict. iw is only
    asked about drivers not in QUIRKS (known drivers don't need it)."""
    out = []
    for path in sorted(glob.glob(os.path.join(root, "*"))):
        n = os.path.basename(path)
        if not (os.path.isdir(os.path.join(path, "wireless"))
                or os.path.exists(os.path.join(path, "phy80211"))):
            continue
        drv = driver_of(n, root)
        if not drv:
            continue
        c = {"ifname": n, "driver": drv, "usb": _is_usb(os.path.join(path, "device")),
             "monitor": None, "phy": _phy_name(n, root)}
        if c["usb"] and drv not in ONBOARD_DRIVERS and not quirks_for(drv)["known"]:
            c["monitor"] = bool(phy_info(c["phy"]).get("monitor"))
        out.append(c)
    return out


def adapters(root="/sys/class/net", route_file="/proc/net/route", phy_info=_iw_phy_info):
    """Usable USB Wi-Fi adapters, best first (each with its quirks)."""
    return rank_adapters(list_candidates(root, phy_info), default_route_iface(route_file))


def find_iface(want=None, root="/sys/class/net", route_file="/proc/net/route",
               phy_info=_iw_phy_info):
    """The best monitor-capable USB Wi-Fi adapter, wherever it enumerates
    (wlan1, wlx..., etc), by driver rank (QUIRKS). Never the onboard radio or the
    interface carrying the default route. `want` (default: the WIFI_ADAPTER
    setting) names one interface instead of 'auto'. None when nothing usable
    is plugged in."""
    if want is None:
        want = _setting(SETTING, "auto")
    return pick_adapter(list_candidates(root, phy_info), default_route_iface(route_file), want)


def scan_channels(iface=None, driver=None, five=True):
    """Channels to hop on this adapter: 1/6/11, plus 36-48 and 149-161 when its
    driver handles 5 GHz reliably and its phy has the band. five=False keeps
    to 2.4 GHz (more dwell per channel)."""
    drv = driver or driver_of(iface)
    phy_bands = _iw_phy_info(_phy_name(iface)).get("bands") if iface else None
    return channels_for(drv, phy_bands, five)


# ---------------------------------------------------------------- monitor mode
def monitor_up(iface):
    """Put `iface` into monitor mode and bring it up. NetworkManager is told to
    leave it alone first; otherwise NM keeps it 'managed' and periodically
    rescans/resets it, which drops it out of monitor mode mid-capture
    (intermittent 'no frames'). Never touches wlan0."""
    if not iface:
        return
    kill_captures()
    _sudo("nmcli", "dev", "set", iface, "managed", "no")
    _sudo("ip", "link", "set", iface, "down")
    _sudo("iw", "dev", iface, "set", "monitor", "control")
    _sudo("iw", "dev", iface, "set", "type", "monitor")
    _sudo("ip", "link", "set", iface, "up")


def _rekick(iface):
    """Bounce the monitor vif without the nmcli/type churn: a quick
    down/monitor/up. The mt76x2u sometimes comes up in monitor mode with no RX
    (the 'cold-RX glitch'); this wakes it."""
    kill_captures()
    _sudo("ip", "link", "set", iface, "down")
    _sudo("iw", "dev", iface, "set", "monitor", "control")
    _sudo("ip", "link", "set", iface, "up")
    time.sleep(0.6)


def warm(iface, channel=6, tries=4):
    """monitor_up, set a channel, and confirm frames flow with a 2 s / 3-frame
    tshark. On mt76x2u (QUIRKS needs_warm) a fresh monitor_up sometimes delivers
    0 frames even with beacons all around (the cold-RX glitch), so it re-kicks
    the vif and retries up to `tries` times; other drivers get one check and no
    re-kick.

    Returns True once frames flow (radio is warm, leave it as-is for your
    capture), False if it never delivered. Needs tshark. Returns False for a
    None iface.
    """
    if not iface:
        return False
    rekick = quirks_for(driver_of(iface))["needs_warm"]
    for _ in range(tries if rekick else 1):
        monitor_up(iface)
        _sudo("iw", "dev", iface, "set", "channel", str(channel))
        try:
            r = subprocess.run(
                ["sudo", "-n", "tshark", "-i", iface, "-n", "-a",
                 "duration:2", "-c", "3"],
                stdout=subprocess.PIPE, stderr=_DN, text=True, timeout=5)
            if r.stdout.strip():
                return True
        except Exception:  # noqa: BLE001
            pass
        if rekick:
            _rekick(iface)
    return False


def set_channel(iface, channel):
    _sudo("iw", "dev", iface, "set", "channel", str(channel))


class Hopper(threading.Thread):
    """Background channel hopper for a live monitor-mode capture (the pattern
    probe/sentry use). Set the channel, dwell, repeat, until .stop(). With no
    `channels` it hops what this adapter's driver handles (scan_channels).

        hop = Hopper(iface); hop.start(); ...; hop.stop()
    """

    def __init__(self, iface, channels=None, dwell=2.5):
        super().__init__(daemon=True)
        self.iface = iface
        self.channels = tuple(channels or scan_channels(iface))
        self.dwell = dwell
        self._stop = threading.Event()

    def run(self):
        i = 0
        while not self._stop.is_set():
            set_channel(self.iface, self.channels[i % len(self.channels)])
            i += 1
            self._stop.wait(self.dwell)

    def stop(self):
        self._stop.set()


# ---------------------------------------------------------------- managed scan
def chan_of(freq_mhz):
    """2.4/5 GHz channel number from a centre frequency in MHz."""
    f = int(freq_mhz)
    if 2412 <= f <= 2484:
        return 14 if f == 2484 else (f - 2407) // 5
    if 5000 <= f <= 5900:
        return (f - 5000) // 5
    return 0


def _auth_from_block(block):
    has_rsn = "RSN:" in block
    has_wpa = "WPA:" in block
    sae = "SAE" in block
    privacy = "Privacy" in block
    if has_rsn:
        return "[WPA3-SAE][ESS]" if sae else "[WPA2-PSK-CCMP][ESS]"
    if has_wpa:
        return "[WPA-PSK-TKIP][ESS]"
    if privacy:
        return "[WEP][ESS]"
    return "[ESS]"


def parse_iw_scan(text):
    """`iw dev X scan` -> [{bssid, ssid, channel, rssi, auth}] (one per BSS)."""
    nets = []
    for block in re.split(r"(?m)^BSS ", text)[1:]:
        m = re.match(r"([0-9a-fA-F:]{17})", block)
        if not m:
            continue
        bssid = m.group(1).lower()
        fm = re.search(r"freq:\s*(\d+)", block)
        sm = re.search(r"signal:\s*(-?\d+(?:\.\d+)?)\s*dBm", block)
        nm = re.search(r"(?m)^\s*SSID:\s*(.*)$", block)
        ssid = nm.group(1).rstrip() if nm else ""
        nets.append({"bssid": bssid, "ssid": ssid,
                     "channel": chan_of(fm.group(1)) if fm else 0,
                     "rssi": int(float(sm.group(1))) if sm else -100,
                     "auth": _auth_from_block(block)})
    return nets


def prep_managed(iface):
    """Make `iface` ready for a managed-mode scan. The USB adapter may have been
    left in monitor mode by a sensing app, so reset it to station mode and up. A
    plain `iw scan` works in managed mode on any adapter, no monitor mode needed.

    Don't call this on the onboard radio (brcmfmac) or whatever carries the
    default route: it holds the network link and SSH and is already managed +
    up. This helper is for the external adapter only (find_iface)."""
    if not iface:
        return
    _sudo("ip", "link", "set", iface, "down")
    _sudo("iw", "dev", iface, "set", "type", "managed")
    _sudo("ip", "link", "set", iface, "up")


def scan(iface, prep=True):
    """One active managed-mode scan on `iface` -> network list (may be empty).
    Set prep=False if the iface is already a managed, up station."""
    if not iface:
        return []
    if prep:
        prep_managed(iface)
    rc, out = _sudo_out("iw", "dev", iface, "scan", timeout=20)
    return parse_iw_scan(out) if rc == 0 else []


# ---------------------------------------------------------------- teardown
def restore(iface):
    """Put the adapter back to a normal state: managed by NetworkManager, station
    mode, up. Call it when a sensing session ends so the next app (and `iw scan`)
    doesn't find a stuck monitor vif."""
    if not iface:
        return
    kill_captures()
    _sudo("ip", "link", "set", iface, "down")
    _sudo("iw", "dev", iface, "set", "type", "managed")
    _sudo("ip", "link", "set", iface, "up")
    _sudo("nmcli", "dev", "set", iface, "managed", "yes")


# ---------------------------------------------------------------- selftest
def _fake_sysfs(base, ifaces):
    """Build a fake /sys/class/net under `base` from
    [(ifname, driver, bus 'usb'|'sdio'|None, wireless)]. Returns the net root."""
    net = os.path.join(base, "net")
    for n, drv, bus, wireless in ifaces:
        dev = os.path.join(base, "devices", bus or "virtual", n)
        os.makedirs(os.path.join(net, n), exist_ok=True)
        os.makedirs(os.path.join(base, "drivers", drv), exist_ok=True)
        os.makedirs(dev, exist_ok=True)
        os.symlink(os.path.join(base, "drivers", drv), os.path.join(dev, "driver"))
        if bus:
            os.makedirs(os.path.join(base, "bus", bus), exist_ok=True)
            os.symlink(os.path.join(base, "bus", bus), os.path.join(dev, "subsystem"))
        os.symlink(dev, os.path.join(net, n, "device"))
        if wireless:
            os.makedirs(os.path.join(net, n, "wireless"))
            os.makedirs(os.path.join(net, n, "phy80211"))
            with open(os.path.join(net, n, "phy80211", "name"), "w") as f:
                f.write("phy-%s\n" % n)
    return net


_ROUTE_HDR = "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"


def _route(dflt):
    rows = [_ROUTE_HDR]
    if dflt:
        rows.append("%s\t00000000\t0108A8C0\t0003\t0\t0\t600\t00000000\n" % dflt)
    rows.append("wlan0\t0008A8C0\t00000000\t0001\t0\t0\t600\t00FFFFFF\n")
    return "".join(rows)


_IW_PHY_24 = """Wiphy phy1
\tSupported interface modes:
\t\t * managed
\t\t * monitor
\tBand 1:
\t\tFrequencies:
\t\t\t* 2412.0 MHz [1] (20.0 dBm)
\t\t\t* 2437.0 MHz [6] (20.0 dBm)
"""
_IW_PHY_DUAL = _IW_PHY_24 + """\tBand 2:
\t\tFrequencies:
\t\t\t* 5180.0 MHz [36] (20.0 dBm)
\t\t\t* 5260.0 MHz [52] (disabled)
"""
_IW_PHY_NOMON = "Wiphy phy2\n\tSupported interface modes:\n\t\t * managed\n\t\t * AP\n"


def selftest():
    """Offline checks of the pure selection logic and the sysfs reader against
    a fake sysfs tree. -> {ok, passed, total, checks}. Touches no radio."""
    import shutil
    import tempfile
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # quirks + channels
    ck("exact quirk", quirks_for("mt76x2u")["needs_warm"] and quirks_for("mt76x2u")["known"])
    ck("prefix quirk", quirks_for("rtw88_8812au")["rank"] == QUIRKS["rtw88_*"]["rank"])
    ck("unknown quirk", not quirks_for("weird_usb")["known"]
       and quirks_for("weird_usb")["bands"] == ("2.4",))
    ck("only mt76x2u needs warm",
       [d for d in QUIRKS if QUIRKS[d]["needs_warm"]] == ["mt76x2u", "mt76x2"])
    ck("mt76x2u stays 2.4", channels_for("mt76x2u") == CH_24)
    ck("rtw88 gets 5 GHz", channels_for("rtw88_8821au") == CH_24 + CH_5)
    ck("phy without 5 GHz trims it", channels_for("ath9k_htc", {"2.4"}) == CH_24)
    ck("five=False trims it", channels_for("mt76x0u", five=False) == CH_24)
    ck("unknown phy bands trust driver", channels_for("rt2800usb", None) == CH_24 + CH_5)
    # parsers
    p = parse_phy_info(_IW_PHY_DUAL)
    ck("phy info: monitor + bands", p["monitor"] and p["bands"] == {"2.4", "5"})
    ck("phy info: no monitor", not parse_phy_info(_IW_PHY_NOMON)["monitor"])
    ck("route: default iface", parse_proc_route(_route("wlan0")) == "wlan0")
    ck("route: none", parse_proc_route(_route(None)) is None)

    # ranking (pure dicts)
    def c(n, d, usb=True, mon=None):
        return {"ifname": n, "driver": d, "usb": usb, "monitor": mon}
    cands = [c("wlan0", "brcmfmac", usb=False), c("wlan1", "mt7921u"),
             c("wlan2", "rtw88_8812au"), c("wlan3", "mt76x2u")]
    ck("best of several: mt76x2u", pick_adapter(cands) == "wlan3")
    ck("mt7921u last", [a["ifname"] for a in rank_adapters(cands)] == ["wlan3", "wlan2", "wlan1"])
    ck("never the onboard", pick_adapter([cands[0]]) is None)
    ck("never the default route",
       pick_adapter([c("wlan1", "rtw88_8814au")], default_route="wlan1") is None)
    ck("default route skipped, next one used",
       pick_adapter(cands[1:], default_route="wlan3") == "wlan2")
    ck("non-USB dropped", pick_adapter([c("wlan5", "mt76x0u", usb=False)]) is None)
    ck("unknown needs monitor",
       pick_adapter([c("wlan6", "weird_usb", mon=False)]) is None
       and pick_adapter([c("wlan6", "weird_usb", mon=True)]) == "wlan6")
    ck("unknown ranks before mt7921u",
       pick_adapter([c("wlan1", "mt7921u"), c("wlan6", "weird_usb", mon=True)]) == "wlan6")
    ck("want picks by name", pick_adapter(cands, want="wlan1") == "wlan1")
    ck("want can't pick the onboard", pick_adapter(cands, want="wlan0") is None)
    ck("want can't pick the default route",
       pick_adapter(cands, default_route="wlan2", want="wlan2") is None)

    # the sysfs reader on a fake tree
    tmp = tempfile.mkdtemp(prefix="mt7612u-selftest-")
    try:
        net = _fake_sysfs(tmp, [("wlan0", "brcmfmac", "sdio", True),
                                ("eth0", "r8152", "usb", False),
                                ("wlx00c0ca", "rtw88_8812au", "usb", True),
                                ("wlan2", "odd_usb", "usb", True)])
        route = os.path.join(tmp, "route")
        with open(route, "w") as f:
            f.write(_route("wlan0"))
        asked = []

        def phy_info(phy):
            asked.append(phy)
            return parse_phy_info(_IW_PHY_24 if phy == "phy-wlan2" else _IW_PHY_NOMON)
        got = list_candidates(net, phy_info)
        ck("reader: wireless only", [g["ifname"] for g in got] == ["wlan0", "wlan2", "wlx00c0ca"])
        ck("reader: usb flag", {g["ifname"]: g["usb"] for g in got}
           == {"wlan0": False, "wlan2": True, "wlx00c0ca": True})
        ck("reader: iw only for unknown drivers", asked == ["phy-wlan2"])
        ck("find_iface on fake sysfs",
           find_iface("auto", net, route, phy_info) == "wlx00c0ca")
        ck("adapters ranked", [a["ifname"] for a in adapters(net, route, phy_info)]
           == ["wlx00c0ca", "wlan2"])
        with open(route, "w") as f:
            f.write(_route("wlx00c0ca"))         # the USB stick is the uplink
        ck("uplink adapter is skipped", find_iface("auto", net, route, phy_info) == "wlan2")
        ck("driver_of on fake sysfs", driver_of("wlan2", net) == "odd_usb")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    passed = sum(1 for x in checks if x["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


# ---------------------------------------------------------------- CLI
def _main(argv):
    cmd = argv[1] if len(argv) > 1 else "find"
    if cmd == "selftest":
        r = selftest()
        for x in r["checks"]:
            if not x["ok"]:
                print("FAIL", x["check"])
        print("selftest %d/%d %s" % (r["passed"], r["total"], "ok" if r["ok"] else "FAILED"))
        return 0 if r["ok"] else 1
    if cmd == "adapters":
        ranked = adapters()
        for a in ranked:
            q = a["quirks"]
            print("%-12s %-14s rank=%d bands=%s monitor_ok=%s  %s" %
                  (a["ifname"], a["driver"], q["rank"], "+".join(q["bands"]),
                   q["monitor_ok"], q["notes"]))
        return 0 if ranked else 1
    iface = find_iface()
    if cmd == "find":
        drv = driver_of(iface) if iface else None
        q = quirks_for(drv) if iface else {}
        print("iface=%s driver=%s channels=%s notes=%s" %
              (iface, drv, ",".join(map(str, scan_channels(iface))) if iface else "-",
               q.get("notes", "-")))
        return 0 if iface else 1
    if iface is None:
        print("no USB Wi-Fi adapter found (not plugged in; WIFI_ADAPTER=%s)"
              % _setting(SETTING, "auto"))
        return 1
    if cmd == "warm":
        ok = warm(iface)
        print("iface=%s warm=%s (frames %s)" %
              (iface, ok, "flowing" if ok else "not flowing after re-kicks"))
        return 0 if ok else 1
    if cmd == "scan":
        nets = scan(iface)
        print("iface=%s networks=%d" % (iface, len(nets)))
        for n in sorted(nets, key=lambda x: -x["rssi"])[:20]:
            print("  %-17s ch%-3s %4d dBm  %-22s %s" %
                  (n["bssid"], n["channel"], n["rssi"],
                   (n["ssid"] or "(hidden)")[:22], n["auth"]))
        return 0 if nets else 1
    if cmd == "restore":
        restore(iface)
        print("iface=%s restored to managed + up" % iface)
        return 0
    print("usage: mt7612u.py {find|adapters|warm|scan|restore|selftest}")
    return 2


if __name__ == "__main__":
    import sys
    raise SystemExit(_main(sys.argv))
