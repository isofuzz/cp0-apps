#!/usr/bin/env python3
"""UI-free health of this CardputerZero, in five sections.

  power     battery %, charging state, time estimate, draw, the low-battery guard
  compute   cpu load, frequency and temperature, ram, zram, swap, free space on
            the SD card and boot partition, uptime
  network   wifi ssid, signal and ip, tailscale, usb lan, bluetooth, and
            optionally whether one tailnet machine answers
  hardware  what's plugged in (from gear), the Grove mux (UART or I2C), the 5V rails
  system    gh0st version, apt holds, pending updates, cp0-sync, failed systemd units

There are two tiers so the GUI stays cheap. fast() reads sysfs and /proc plus one
`iw` call (about 20 ms) and can run every few seconds. slow() runs tailscale,
systemctl, bluetoothctl and the gear probe, and runs every 30 s or on refresh.
merge() combines them into one snapshot and warnings() lists what needs a look.
Nothing is fetched from the network: the update count is the gh0st update
engine's last check, read from its state file.

Optional settings (env CP0_NAME, or NAME=value in ~/.config/cp0/settings):
  STATUS_PING   a tailnet machine name. Its Tailscale IP is probed on TCP 443
                and shown on the network page; a failed probe is a warning.
  STATUS_FORK   a gh0st version tag such as `myfork` (as in 0.7.2+myfork.build).
                If set, a gh0st version without it is a warning.
  STATUS_HOLDS  apt packages you keep on hold, e.g. `gh0st,gh0st-term`. A
                missing hold is a warning.

Uses pulse.py (device stats, tailscale binary, TCP probe) and gear.py
(peripheral inventory) from the sibling apps, loaded by path.

Headless without CP0_REAL=1 (or with CP0_FAKE=1) it returns sample data.
"""
import glob
import importlib.util
import json
import os
import subprocess
import time

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001  (cli may import before cp0 is on the path)
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def setting(name):
    if cp0 is not None and hasattr(cp0, "setting"):
        return cp0.setting(name)
    return os.environ.get("CP0_" + name) or None


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()

_HERE = os.path.dirname(os.path.abspath(__file__))
_APPS = os.path.dirname(_HERE)

PSU = "/sys/class/power_supply/bq27220-0"
GUARD = "cp0-battery-guard"
GUARD_LOW = 5                              # the guard script's default CP0_BATT_LOW
EXPECTED_HOLDS = tuple(h.strip() for h in (setting("STATUS_HOLDS") or "").split(",") if h.strip())
FORK_TAG = (setting("STATUS_FORK") or "").strip()
PING = (setting("STATUS_PING") or "").strip()
UPDATE_STATE = "/var/lib/gh0st/update/state"
# cp0-sync's state dir and the folders it uploads; mirrored from that script.
SYNC_STATE = os.path.expanduser("~/.local/state/cp0-sync")
SYNC_PHOTOS = os.path.expanduser("~/Pictures")
SYNC_RECS = os.path.expanduser("~/sounds/field")
PHOTO_EXT = (".jpg", ".jpeg", ".png", ".dng", ".heic", ".mp4")
REC_EXT = (".wav", ".flac", ".opus", ".aif", ".aiff", ".mp3")
USB_LAN_DRIVERS = ("r8152", "ax88179_178a", "cdc_ether", "cdc_ncm", "asix", "smsc95xx", "lan78xx")

# thresholds for a warning
BATT_LOW = 15          # % while discharging
CPU_HOT = 75.0         # C
BATT_HOT = 50.0        # C
RAM_LOW_MB = 40        # MemAvailable
DISK_FULL = 90         # % of root
SYNC_STALE = 15 * 60   # s since cp0-sync last finished


# ---------------------------------------------------------------- helpers
def _read(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def _int(s, default=None):
    try:
        return int(str(s).strip())
    except (TypeError, ValueError):
        return default


def _run(cmd, timeout=3):
    """stdout of a short command, or '' on any failure."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:  # noqa: BLE001
        return ""


_mods = {}


def _sibling(app, mod):
    """Import ../<app>/<mod>.py by path."""
    if mod in _mods:
        return _mods[mod]
    path = os.path.join(_APPS, app, mod + ".py")
    spec = importlib.util.spec_from_file_location("status_" + mod, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    _mods[mod] = m
    return m


def pulse():
    return _sibling("pulse", "pulse")


def gear():
    return _sibling("gear", "gear")


# ---------------------------------------------------------------- power
def _uevent(path):
    out = {}
    for line in _read(os.path.join(path, "uevent")).splitlines():
        k, _, v = line.partition("=")
        if k.startswith("POWER_SUPPLY_"):
            out[k[13:]] = v
    return out


def power():
    u = _uevent(PSU)
    if not u:
        return {"present": False}
    state = (u.get("STATUS") or "unknown").lower()
    cap = _int(u.get("CAPACITY"))
    cur = abs(_int(u.get("CURRENT_NOW"), 0)) / 1000.0           # mA
    tte = _int(u.get("TIME_TO_EMPTY_NOW"))
    ttf = _int(u.get("TIME_TO_FULL_NOW"))
    charge = _int(u.get("CHARGE_NOW"))
    if state == "discharging" and not tte and charge and cur > 1:
        tte = int(charge / 1000.0 / cur * 3600)
    full, design = _int(u.get("CHARGE_FULL")), _int(u.get("CHARGE_FULL_DESIGN"))
    temp = _int(u.get("TEMP"))
    return {
        "present": True,
        "pct": cap,
        "state": state,                                           # charging/discharging/full/...
        "time_to_empty": tte if state == "discharging" else None,  # s
        "time_to_full": ttf if state == "charging" else None,      # s
        "ma": round(cur),
        "watts": round(_int(u.get("POWER_AVG"), 0) / 1e6, 2),
        "volts": round(_int(u.get("VOLTAGE_NOW"), 0) / 1e6, 2),
        "temp": round(temp / 10.0, 1) if temp is not None else None,
        "health": (u.get("HEALTH") or "").lower() or None,
        "cycles": _int(u.get("CYCLE_COUNT")),
        "mah_full": round(full / 1000) if full else None,
        "wear_pct": round(full * 100 / design) if full and design else None,
    }


def guard():
    """The low-battery guard: a system timer that powers off cleanly at LOW %."""
    active = _run(["systemctl", "show", GUARD + ".timer", "-p", "ActiveState", "--value"]).strip()
    env = _run(["systemctl", "show", GUARD + ".service", "-p", "Environment", "--value"])
    low = GUARD_LOW
    for kv in env.split():
        if kv.startswith("CP0_BATT_LOW="):
            low = _int(kv.split("=", 1)[1], GUARD_LOW)
    return {"armed": active == "active", "state": active or "unknown", "low": low}


# ---------------------------------------------------------------- compute
_prev_cpu = None


def _cpu_pct():
    """Busy % since the last call (None on the first)."""
    global _prev_cpu
    f = _read("/proc/stat").split("\n", 1)[0].split()
    if len(f) < 5 or f[0] != "cpu":
        return None
    v = [int(x) for x in f[1:]]
    idle, total = v[3] + (v[4] if len(v) > 4 else 0), sum(v)
    prev, _prev_cpu = _prev_cpu, (idle, total)
    if not prev or total == prev[1]:
        return None
    return round(100.0 * (1 - (idle - prev[0]) / float(total - prev[1])), 1)


def _meminfo():
    m = {}
    for line in _read("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        m[k] = _int(v.split()[0] if v.split() else None, 0) // 1024     # MB
    return m


def _swaps():
    """[{name, kind, size_mb, used_mb}] from /proc/swaps."""
    out = []
    for line in _read("/proc/swaps").splitlines()[1:]:
        f = line.split()
        if len(f) >= 4:
            name = os.path.basename(f[0])
            out.append({"name": name, "zram": name.startswith("zram"),
                        "size_mb": _int(f[2], 0) // 1024, "used_mb": _int(f[3], 0) // 1024})
    return out


def _zram():
    """zram0: stored (uncompressed) vs RAM it really costs, and the ratio."""
    mm = _read("/sys/block/zram0/mm_stat").split()
    size = _int(_read("/sys/block/zram0/disksize"))
    if len(mm) < 3 or not size:
        return None
    orig, comp, used = int(mm[0]), int(mm[1]), int(mm[2])
    return {"size_mb": size // 1048576, "stored_mb": orig // 1048576,
            "ram_mb": used // 1048576, "ratio": round(orig / float(comp), 1) if comp else None}


def _fs(path):
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    if not total:
        return None
    return {"total_gb": round(total / 1e9, 1), "free_gb": round(free / 1e9, 1),
            "pct": int((total - free) * 100 / total)}


def compute():
    d = pulse().device()                     # ram/disk/temp/uptime/load, shared with pulse
    m = _meminfo()
    freq = _int(_read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq"))
    fmax = _int(_read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq"))
    load = _read("/proc/loadavg").split()[:3]
    swaps = _swaps()
    swapfile = [s for s in swaps if not s["zram"]]
    return {
        "cpu_pct": _cpu_pct(),
        "mhz": freq // 1000 if freq else None,
        "mhz_max": fmax // 1000 if fmax else None,
        "cores": os.cpu_count(),
        "temp": d.get("temp"),
        "load": [float(x) for x in load] if len(load) == 3 else [d.get("load", 0.0)] * 3,
        "ram_used": d["mem_used"], "ram_total": d["mem_total"],
        "ram_avail": m.get("MemAvailable"),
        "zram": _zram(),
        "swap_used": sum(s["used_mb"] for s in swapfile),
        "swap_total": sum(s["size_mb"] for s in swapfile),
        "root": _fs("/"),                    # the microSD card
        "boot": _fs("/boot/firmware"),
        "uptime": d.get("uptime"),
    }


# ---------------------------------------------------------------- network
def _addrs():
    """{ifname: first IPv4} from `ip -j`."""
    try:
        data = json.loads(_run(["ip", "-j", "-4", "addr"]) or "[]")
    except ValueError:
        return {}
    out = {}
    for i in data:
        for a in i.get("addr_info") or []:
            if a.get("family") == "inet":
                out.setdefault(i.get("ifname"), a.get("local"))
    return out


def _ifaces():
    out = {}
    for p in glob.glob("/sys/class/net/*"):
        n = os.path.basename(p)
        drv = os.path.realpath(os.path.join(p, "device/driver"))
        out[n] = {"driver": os.path.basename(drv) if os.path.exists(os.path.join(p, "device/driver")) else None,
                  "up": _read(os.path.join(p, "operstate")) == "up",
                  "carrier": _read(os.path.join(p, "carrier")) == "1",
                  "monitor": _read(os.path.join(p, "type")) == "803"}
    return out


def _iw_link(ifname):
    out = _run(["iw", "dev", ifname, "link"], timeout=2)
    if not out or out.startswith("Not connected"):
        return None
    d = {}
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("SSID:"):
            d["ssid"] = line[5:].strip()
        elif line.startswith("signal:"):
            d["dbm"] = _int(line.split()[1])
        elif line.startswith("tx bitrate:"):
            try:
                d["mbit"] = round(float(line.split()[2]))
            except (IndexError, ValueError):
                pass
        elif line.startswith("freq:"):
            try:
                d["ghz"] = 5 if float(line.split()[1]) > 4000 else 2.4
            except (IndexError, ValueError):
                pass
    return d


def link():
    """Local links: wifi, other radios, usb lan, bluetooth rfkill. Cheap."""
    ifs, ips = _ifaces(), _addrs()
    wifi = None
    if "wlan0" in ifs:
        wifi = _iw_link("wlan0") or {}
        wifi["ip"] = ips.get("wlan0")
        wifi["connected"] = bool(wifi.get("ssid"))
    extra = [{"name": n, "driver": i["driver"], "monitor": i["monitor"], "up": i["up"]}
             for n, i in sorted(ifs.items()) if n.startswith("wlan") and n != "wlan0"]
    lan = None
    for n, i in sorted(ifs.items()):
        if i["driver"] in USB_LAN_DRIVERS or n.startswith("enx"):
            lan = {"name": n, "driver": i["driver"], "link": i["carrier"], "ip": ips.get(n)}
            break
    bt_block = None
    for p in glob.glob("/sys/class/rfkill/rfkill*"):
        if _read(os.path.join(p, "type")) == "bluetooth":
            bt_block = _read(os.path.join(p, "soft")) == "1" or _read(os.path.join(p, "hard")) == "1"
    return {"wifi": wifi, "radios": extra, "lan": lan,
            "bt_present": os.path.isdir("/sys/class/bluetooth/hci0"), "bt_blocked": bt_block,
            "default_via": _default_iface()}


def _default_iface():
    for line in _read("/proc/net/route").splitlines()[1:]:
        f = line.split()
        if len(f) > 2 and f[1] == "00000000":
            return f[0]
    return None


_ping_ip = None


def mesh():
    """Tailscale state, our IP, peers online and, if STATUS_PING is set, whether
    that machine answers on TCP 443. When its IP is already known it is probed
    before `tailscale status`, so the path read afterwards (direct or relay) is
    the one the probe used."""
    global _ping_ip
    p = pulse()
    early = p._probe(_ping_ip, 443) if PING and _ping_ip else None
    try:
        d = json.loads(_run([p._ts_bin(), "status", "--json"], timeout=5) or "{}")
    except ValueError:
        d = {}
    if not d:
        return {"ts_up": False, "ts_state": "not running", "ts_ip": None,
                "peers_online": 0, "peers": 0, "ping": _no_ping()}
    me = d.get("Self") or {}
    peers = list((d.get("Peer") or {}).values())
    ping = _no_ping()
    want = PING.lower()
    for n in peers if want else ():
        dns = (n.get("DNSName") or "").lower().rstrip(".")
        keys = {(n.get("HostName") or "").lower(), dns, dns.split(".")[0]}
        keys.update(n.get("TailscaleIPs") or [])
        if want in keys:
            ip = (n.get("TailscaleIPs") or [None])[0]
            if early and ip == _ping_ip:
                ok, ms = early
            else:
                ok, ms = p._probe(ip, 443) if ip else (False, None)
            _ping_ip = ip
            # no direct address means the probe went over a DERP relay
            path = "direct" if n.get("CurAddr") else ("relay " + n["Relay"] if n.get("Relay") else "relay")
            ping = {"name": PING, "found": True, "online": bool(n.get("Online")), "ip": ip,
                    "reach": ok, "ms": ms, "path": path, "handshake": p._age(n.get("LastHandshake"))}
            break
    state = d.get("BackendState") or "unknown"
    return {"ts_up": state == "Running", "ts_state": state.lower(),
            "ts_ip": (me.get("TailscaleIPs") or [None])[0],
            "peers_online": sum(1 for n in peers if n.get("Online")), "peers": len(peers),
            "ping": ping}


def _no_ping():
    """None when STATUS_PING is unset, else a 'not in tailnet' entry."""
    return {"name": PING, "found": False} if PING else None


def bluetooth():
    out = _run(["bluetoothctl", "show"], timeout=2)
    if not out:
        return {"powered": None, "connected": 0}
    powered = "Powered: yes" in out
    conn = _run(["bluetoothctl", "devices", "Connected"], timeout=2) if powered else ""
    return {"powered": powered, "connected": sum(1 for ln in conn.splitlines() if ln.startswith("Device "))}


# ---------------------------------------------------------------- hardware
def _led(name):
    v = _read("/sys/class/leds/%s/brightness" % name)
    return None if v == "" else _int(v, 0) > 0


SHORT = {"PN532Killer": "pn532", "RTL-SDR": "sdr", "USB LAN": "usb lan", "USB storage": "usb disk",
         "FTDI serial": "ftdi", "CP210x serial": "cp210x", "Alfa Wi-Fi": "alfa"}


def short_name(name):
    """Short name for one-line summaries: 'ENV (Grove)' -> 'env', 'PN532Killer' -> 'pn532'."""
    if name.endswith(" (Grove)"):
        return name[:-8].lower()
    return SHORT.get(name, name.lower())


def hardware():
    inv = gear().inventory()
    plugged = [i["name"] for i in inv["plugin"] if i["present"]]
    onboard = inv["onboard"]
    fun = _led("grove_fun")
    return {
        "plugged": plugged,
        "onboard_ok": sum(1 for i in onboard if i["present"]), "onboard_total": len(onboard),
        "onboard_missing": [i["name"] for i in onboard if not i["present"]],
        "caps": [{"name": i["name"], "present": i["present"]} for i in inv["caps"]],
        "grove": None if fun is None else ("i2c" if fun else "uart"),
        "grove_5v": _led("grove_5v_out"),
        "ext_5v": _led("ext_5v_out"),
    }


# ---------------------------------------------------------------- system
def _dpkg():
    """(gh0st version, held package names) from dpkg's status file, no apt."""
    cur, holds, ver = None, [], None
    try:
        with open("/var/lib/dpkg/status") as f:
            for line in f:
                if line.startswith("Package: "):
                    cur = line[9:].strip()
                elif line.startswith("Status: ") and line.split()[1:2] == ["hold"]:
                    holds.append(cur)
                elif cur == "gh0st" and line.startswith("Version: "):
                    ver = line[9:].strip()
    except OSError:
        pass
    return ver, holds


def _updates():
    """The update engine's last check (no apt run, no fetch)."""
    pkgs = sec = 0
    kv = {}
    for line in _read(UPDATE_STATE).splitlines():
        if line.startswith("pkg\t"):
            pkgs += 1
            f = line.split("\t")
            if len(f) > 5 and f[5] == "security":
                sec += 1
        elif "=" in line:
            k, _, v = line.partition("=")
            kv[k] = v
    checked = _int(kv.get("checked"), 0)
    return {"count": pkgs, "security": sec, "outcome": kv.get("outcome") or None,
            "checked_ago": int(time.time() - checked) if checked else None}


def _unsynced():
    """Files cp0-sync hasn't uploaded yet, using its path|size|mtime ledger keys."""
    n = 0
    for root, exts, ledger in ((SYNC_PHOTOS, PHOTO_EXT, "immich.ledger"),
                               (SYNC_RECS, REC_EXT, "samples.ledger")):
        try:
            with open(os.path.join(SYNC_STATE, ledger)) as f:
                seen = set(f.read().splitlines())
        except OSError:
            seen = set()
        for d, _dirs, files in os.walk(root):
            for fn in files:
                if fn.lower().endswith(exts):
                    p = os.path.join(d, fn)
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    if "%s|%d|%d" % (p, st.st_size, int(st.st_mtime)) not in seen:
                        n += 1
    return n


def _sync():
    if not os.path.isdir(SYNC_STATE):
        return {"installed": False, "result": None, "ago": None, "timer": None, "unsynced": 0}
    out = _run(["systemctl", "--user", "show", "cp0-sync.service", "-p", "Result", "-p", "ActiveState",
                "-p", "ExecMainExitTimestamp", "-p", "ExecMainStartTimestamp", "--timestamp=unix"])
    kv = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if kv.get("ActiveState") in ("activating", "active", "deactivating"):     # a run is going now
        ts = _int((kv.get("ExecMainStartTimestamp") or "").lstrip("@"))
        return {"installed": True, "result": "running", "ago": int(time.time() - ts) if ts else 0,
                "timer": "active", "unsynced": _unsynced()}
    ts = _int((kv.get("ExecMainExitTimestamp") or "").lstrip("@"))
    timer = _run(["systemctl", "--user", "show", "cp0-sync.timer", "-p", "ActiveState", "--value"]).strip()
    if not kv:
        # The app sandbox hides systemd's user socket. Each cp0-sync run touches
        # this ledger, so its mtime is when the last run started.
        try:
            ts = int(os.stat(os.path.join(SYNC_STATE, "samples.ledger")).st_mtime)
        except OSError:
            ts = None
    return {"installed": True, "result": kv.get("Result") or None, "ago": int(time.time() - ts) if ts else None,
            "timer": timer or None, "unsynced": _unsynced()}


def _failed():
    names = []
    for user in (False, True):
        cmd = ["systemctl"] + (["--user"] if user else []) + ["--failed", "--plain", "--no-legend"]
        for line in _run(cmd).splitlines():
            f = line.split()
            if f:
                names.append(f[0])
    return names


def _os_name():
    for line in _read("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip('"').replace("GNU/Linux ", "")
    return None


def system():
    ver, holds = _dpkg()
    return {
        "gh0st": ver,
        # None when no fork tag is configured
        "fork": bool(ver and "+" + FORK_TAG in ver) if FORK_TAG else None,
        "holds": holds,
        "holds_ok": all(h in holds for h in EXPECTED_HOLDS),
        "holds_missing": [h for h in EXPECTED_HOLDS if h not in holds],
        "updates": _updates(),
        "sync": _sync(),
        "failed": _failed(),
        "kernel": os.uname().release,
        "os": _os_name(),
    }


# ---------------------------------------------------------------- tiers
def fast():
    if FAKE:
        return _fake_fast()
    return {"power": power(), "compute": compute(), "link": link()}


def slow():
    if FAKE:
        return _fake_slow()
    return {"guard": guard(), "mesh": mesh(), "bt": bluetooth(),
            "hardware": hardware(), "system": system()}


def merge(f, s):
    """Combine the fast and slow tiers into the five sections."""
    s = s or {}
    pw = dict(f["power"])
    pw["guard"] = s.get("guard")
    net = dict(f["link"])
    net["mesh"] = s.get("mesh")
    net["bt"] = s.get("bt")
    return {"power": pw, "compute": f["compute"], "network": net,
            "hardware": s.get("hardware"), "system": s.get("system")}


def snapshot():
    """Everything once, for the CLI. Primes the cpu counter so cpu_pct has a value."""
    if not FAKE:
        _cpu_pct()
        time.sleep(0.3)
    return merge(fast(), slow())


SECTIONS = ("power", "compute", "network", "hardware", "system")


def warnings(snap):
    """[(section, text)] for everything that needs a look. Pending updates and
    unsynced files are shown but are not warnings."""
    w = []
    p = snap.get("power") or {}
    if not p.get("present"):
        w.append(("power", "no battery gauge"))
    else:
        pct = p.get("pct")                              # 0% is a reading, None is not
        if p.get("state") == "discharging" and pct is not None and pct <= BATT_LOW:
            w.append(("power", "battery %d%%" % p["pct"]))
        if (p.get("temp") or 0) >= BATT_HOT:
            w.append(("power", "battery %.0fC" % p["temp"]))
        g = p.get("guard")
        if g is not None and not g.get("armed"):
            w.append(("power", "guard off"))
    c = snap.get("compute") or {}
    if (c.get("temp") or 0) >= CPU_HOT:
        w.append(("compute", "cpu %.0fC" % c["temp"]))
    if c.get("ram_avail") is not None and c["ram_avail"] < RAM_LOW_MB:
        w.append(("compute", "ram %dM left" % c["ram_avail"]))
    if (c.get("root") or {}).get("pct", 0) >= DISK_FULL:
        w.append(("compute", "sd %d%% full" % c["root"]["pct"]))
    n = snap.get("network") or {}
    wifi, lan = n.get("wifi") or {}, n.get("lan") or {}
    if not wifi.get("connected") and not lan.get("link"):
        w.append(("network", "offline"))
    m = n.get("mesh")
    if m is not None:
        if not m.get("ts_up"):
            w.append(("network", "tailscale " + (m.get("ts_state") or "down")))
        elif m.get("ping") and not m["ping"].get("reach"):
            w.append(("network", "%s unreachable" % m["ping"]["name"]))
    h = snap.get("hardware")
    if h and h.get("onboard_missing"):
        w.append(("hardware", "%d onboard missing" % len(h["onboard_missing"])))
    s = snap.get("system")
    if s:
        if s.get("gh0st") and s.get("fork") is False:
            w.append(("system", "stock gh0st"))
        if not s.get("holds_ok"):
            w.append(("system", "hold missing: " + ",".join(s["holds_missing"])))
        sy = s.get("sync") or {}
        if sy.get("result") not in (None, "success", "running"):
            w.append(("system", "cp0-sync " + sy["result"]))
        elif sy.get("ago") is not None and sy["ago"] > SYNC_STALE:
            w.append(("system", "cp0-sync stale"))
        for u in s.get("failed") or []:
            w.append(("system", u + " failed"))
    return w


def verdict(warns):
    return "ok" if not warns else "%d warn" % len(warns)


def section_ok(warns, name):
    return not any(sec == name for sec, _t in warns)


def mode():
    return "sample" if FAKE else "live"


# ---------------------------------------------------------------- sample
def _fake_fast():
    global _fake_tick
    _fake_tick = (_fake_tick + 1) % 7
    return {
        "power": {"present": True, "pct": 64, "state": "discharging", "time_to_empty": 3 * 3600 + 40 * 60,
                  "time_to_full": None, "ma": 412, "watts": 1.58, "volts": 3.86, "temp": 31.4,
                  "health": "good", "cycles": 9, "mah_full": 1750, "wear_pct": 100},
        "compute": {"cpu_pct": 6.0 + _fake_tick, "mhz": 700, "mhz_max": 1000, "cores": 4, "temp": 46.7,
                    "load": [0.16, 0.21, 0.31], "ram_used": 191, "ram_total": 414, "ram_avail": 222,
                    "zram": {"size_mb": 207, "stored_mb": 53, "ram_mb": 12, "ratio": 4.3},
                    "swap_used": 0, "swap_total": 4095,
                    "root": {"total_gb": 62.6, "free_gb": 36.5, "pct": 43},
                    "boot": {"total_gb": 0.3, "free_gb": 0.2, "pct": 7}, "uptime": 6669.0},
        "link": {"wifi": {"ssid": "home", "dbm": -47, "mbit": 65, "ghz": 2.4, "ip": "192.168.1.41",
                          "connected": True},
                 "radios": [{"name": "wlan1", "driver": "mt76x2u", "monitor": True, "up": True}],
                 "lan": {"name": "eth0", "driver": "r8152", "link": False, "ip": None},
                 "bt_present": True, "bt_blocked": False, "default_via": "wlan0"},
    }


_fake_tick = 0


def _fake_slow():
    return {
        "guard": {"armed": True, "state": "active", "low": 5},
        "mesh": {"ts_up": True, "ts_state": "running", "ts_ip": "100.100.1.5", "peers_online": 8,
                 "peers": 13, "ping": {"name": PING or "server", "found": True, "online": True,
                                       "ip": "100.100.1.2", "reach": True, "ms": 38,
                                       "path": "relay nyc", "handshake": 21}},
        "bt": {"powered": True, "connected": 0},
        "hardware": {"plugged": ["USB LAN", "Alfa Wi-Fi"], "onboard_ok": 8, "onboard_total": 8,
                     "onboard_missing": [],
                     "caps": [{"name": "NFC cap bus", "present": False},
                              {"name": "sub-GHz/LoRa/nRF bus", "present": True}],
                     "grove": "i2c", "grove_5v": True, "ext_5v": True},
        "system": {"gh0st": "0.7.1+20261211.16d6bda", "fork": None,
                   "holds": ["gh0st", "gh0st-term"], "holds_ok": True, "holds_missing": [],
                   "updates": {"count": 144, "security": 20, "outcome": "ok", "checked_ago": 3500},
                   "sync": {"installed": True, "result": "success", "ago": 70, "timer": "active", "unsynced": 2},
                   "failed": ["gpsd.socket"], "kernel": "6.18.60+rpt-rpi-v8", "os": "Debian 13 (trixie)"},
    }
