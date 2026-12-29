#!/usr/bin/env python3
"""UI-free status checks for the pulse app.

Three groups, none of which needs a secret:
  device    this Cardputer's RAM, disk, temperature, uptime and load (from /proc).
  mesh      which of your Tailscale hosts are online, from `tailscale status --json`.
  services  a TCP connect from this device to each service you list, with latency.

The hosts and services come from settings (env CP0_NAME, or NAME=value lines in
~/.config/cp0/settings):

  PULSE_HOSTS=nas,router,pi=raspberrypi
      Tailscale machines to show. `label=name` when the Tailscale machine name
      differs from the label you want on screen.
  PULSE_SERVICES=git=git.example.lan,files=files.example.lan:8443
      Services to probe, as `label=host` or `label=host:port` (port defaults to
      443). A full URL such as https://host:port/ also works.

A service belongs to a host when its hostname equals that host's name or ends in
`.<host>`, which is how the host drill-down knows what runs where.

main.py (GUI) and cli.py (JSON) both import this module. With CP0_FAKE=1, or
headless without CP0_REAL=1, it returns a built-in sample instead.
"""
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001  (cli may import before cp0 is on the path)
    cp0 = None
    HEADLESS = True


def setting(name):
    if cp0 is not None and hasattr(cp0, "setting"):
        return cp0.setting(name)
    return os.environ.get("CP0_" + name) or None


SETTINGS_HINT = "set PULSE_SERVICES in ~/.config/cp0/settings"


def _pairs(raw):
    """'a=x,b,c=y' -> [("a", "x"), ("b", "b"), ("c", "y")]."""
    out = []
    for item in (raw or "").split(","):
        item = item.strip()
        if not item:
            continue
        label, _, value = item.partition("=")
        label, value = label.strip(), value.strip()
        out.append((label, value or label))
    return out


def _parse_hosts(raw):
    """[(tailscale name, label)], names lowercased for matching."""
    return [(name.lower(), label) for label, name in _pairs(raw)]


def _parse_services(raw):
    """[(label, host, port)] from 'label=host[:port]' or 'label=https://host[:port]/'."""
    out = []
    for label, value in _pairs(raw):
        if "://" not in value:
            value = "//" + value
        u = urllib.parse.urlsplit(value)
        try:
            port = u.port or 443
        except ValueError:
            port = 443
        if u.hostname:
            out.append((label, u.hostname, port))
    return out


HOSTS = _parse_hosts(setting("PULSE_HOSTS"))
SERVICES = _parse_services(setting("PULSE_SERVICES"))


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()

# Sample setup for the preview, used only when nothing is configured.
if FAKE and not HOSTS and not SERVICES:
    HOSTS = _parse_hosts("server,vps,pi,desktop,laptop")
    SERVICES = _parse_services("home=home.local,todo=todo.server,budget=budget.server,"
                               "git=git.server,files=files.server,pass=pass.server")


def configured():
    return bool(HOSTS or SERVICES)


# In the sample, one host is offline and the last service is down.
_DOWN_HOST = HOSTS[min(3, len(HOSTS) - 1)][1] if HOSTS else None
_DOWN_SVC = SERVICES[-1][0] if SERVICES else None


# ---------------------------------------------------------------- device
def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def device():
    mem_total = mem_avail = 0
    for line in _read("/proc/meminfo").splitlines():
        if line.startswith("MemTotal:"):
            mem_total = int(line.split()[1]) // 1024
        elif line.startswith("MemAvailable:"):
            mem_avail = int(line.split()[1]) // 1024
    mem_used = max(0, mem_total - mem_avail)

    disk_used = disk_total = 0.0
    disk_pct = 0
    try:
        st = os.statvfs("/")
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        disk_total = total / 1e9
        disk_used = (total - free) / 1e9
        disk_pct = int((total - free) * 100 / total) if total else 0
    except OSError:
        pass

    t = _read("/sys/class/thermal/thermal_zone0/temp").strip()
    temp = round(int(t) / 1000.0, 1) if t.isdigit() else None

    up = _read("/proc/uptime").split()
    uptime = float(up[0]) if up else 0.0
    try:
        load = round(os.getloadavg()[0], 2)
    except OSError:
        load = 0.0

    return {"mem_used": mem_used, "mem_total": mem_total,
            "disk_used": round(disk_used, 1), "disk_total": round(disk_total, 1),
            "disk_pct": disk_pct, "temp": temp, "uptime": uptime, "load": load}


# ---------------------------------------------------------------- mesh
def _ts_bin():
    return (shutil.which("tailscale") or
            next((p for p in ("/usr/bin/tailscale", "/usr/sbin/tailscale")
                  if os.path.exists(p)), "tailscale"))


def _ts_peers():
    """{lowercase machine name: online} from `tailscale status --json`."""
    try:
        raw = subprocess.run([_ts_bin(), "status", "--json"],
                             capture_output=True, timeout=4, text=True).stdout
        d = json.loads(raw)
    except Exception:  # noqa: BLE001
        return {}
    m = {}

    def add(node, is_self=False):
        if not node:
            return
        online = True if is_self else bool(node.get("Online"))
        keys = [node.get("HostName"), (node.get("DNSName") or "").split(".")[0]]
        for k in keys:
            if k:
                m[k.lower()] = online

    add(d.get("Self"), is_self=True)
    for p in (d.get("Peer") or {}).values():
        add(p)
    return m


def mesh():
    if not HOSTS:
        return []
    peers = _ts_peers()
    out = []
    for match, label in HOSTS:
        out.append({"name": label, "online": bool(peers.get(match)),
                    "known": match in peers})
    return out


# ---------------------------------------------------------------- services
def _probe(host, port, timeout=1.5):
    t = time.time()
    try:
        s = socket.create_connection((host, port), timeout=timeout)
        s.close()
        return True, int((time.time() - t) * 1000)
    except Exception:  # noqa: BLE001
        return False, None


def services():
    if not SERVICES:
        return []
    with ThreadPoolExecutor(max_workers=8) as ex:
        res = list(ex.map(lambda sv: (sv[0],) + _probe(sv[1], sv[2]), SERVICES))
    return [{"name": n, "up": u, "ms": ms} for (n, u, ms) in res]


def device_now():
    """Device stats, or the sample in FAKE mode (a desktop has no /proc to read)."""
    return _fake_status()["device"] if FAKE else device()


# ---------------------------------------------------------------- aggregate
def status():
    if FAKE:
        return _fake_status()
    d = device()
    m = mesh()
    s = services()
    up = sum(1 for h in m if h["online"]) + sum(1 for x in s if x["up"])
    return {"ok": True, "configured": configured(), "device": d, "mesh": m,
            "services": s, "up": up, "total": len(m) + len(s)}


# ---------------------------------------------------------------- drill-down
_SVC = {s[0]: (s[1], s[2]) for s in SERVICES}
_MATCH = {lbl: m for m, lbl in HOSTS}


def host_services(label):
    """Labels of the services whose hostname is the host's name or ends in .<host>."""
    names = {label.lower(), _MATCH.get(label, label)}
    return [lbl for lbl, host, _port in SERVICES
            if any(host == n or host.endswith("." + n) for n in names)]


def _ts_node(match):
    """The tailscale node whose HostName or DNSName matches, or None."""
    try:
        raw = subprocess.run([_ts_bin(), "status", "--json"],
                             capture_output=True, timeout=4, text=True).stdout
        d = json.loads(raw)
    except Exception:  # noqa: BLE001
        return None
    for node in [d.get("Self")] + list((d.get("Peer") or {}).values()):
        if not node:
            continue
        keys = [(node.get("HostName") or "").lower(),
                (node.get("DNSName") or "").split(".")[0].lower()]
        if match in keys:
            return node
    return None


def _age(iso):
    """Seconds since an ISO-8601 timestamp, or None if unset or unparseable."""
    if not iso or iso.startswith("0001"):
        return None
    try:
        import datetime
        s = iso.replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(s)
        now = datetime.datetime.now(dt.tzinfo)
        return max(0, int((now - dt).total_seconds()))
    except Exception:  # noqa: BLE001
        return None


def _ts_ping(name, timeout=5):
    """(latency_ms, link) where link is 'direct' or 'relay', or None."""
    try:
        out = subprocess.run([_ts_bin(), "ping", "-c", "1", "--timeout", "3s", name],
                             capture_output=True, timeout=timeout, text=True).stdout
    except Exception:  # noqa: BLE001
        return None
    import re
    m = re.search(r"via (\S+) in ([\d.]+)ms", out)
    if not m:
        return None
    link = "relay" if "derp" in m.group(1).lower() else "direct"
    return {"ms": int(float(m.group(2))), "link": link}


def host_detail(label):
    """One mesh host: tailscale link details, utilisation if metrics are set up,
    and the services that run on it."""
    if FAKE:
        return _fake_host_detail(label)
    match = _MATCH.get(label, label)
    node = _ts_node(match)
    online = bool(node.get("Online")) if node else False
    d = {"label": label, "online": online,
         "os": (node.get("OS") if node else None) or None,
         "ip": (node.get("TailscaleIPs") or [None])[0] if node else None,
         "rx": node.get("RxBytes") if node else None,
         "tx": node.get("TxBytes") if node else None,
         "handshake": _age(node.get("LastHandshake")) if node else None,
         "latency": None, "link": None, "services": []}
    if online:
        p = _ts_ping(match)
        if p:
            d["latency"], d["link"] = p["ms"], p["link"]
    # None means the host isn't in metrics; {"_need_token": True} means no token.
    d["stats"] = None
    if online:
        try:
            import metrics
            d["stats"] = metrics.host_stats(label)
        except Exception:  # noqa: BLE001  (a metrics failure shouldn't hide the host)
            d["stats"] = None
    with ThreadPoolExecutor(max_workers=6) as ex:
        names = host_services(label)
        probed = list(ex.map(lambda n: (n,) + _probe(*_SVC[n]), names))
    d["services"] = [{"name": n, "up": u, "ms": ms} for (n, u, ms) in probed]
    return d


def service_detail(label):
    """One service: an HTTPS GET, with status code and round-trip time.
    Any HTTP answer, 3xx and 4xx included, counts as up. Certificates are not
    verified because services on a private network often use an internal CA."""
    if FAKE:
        return _fake_service_detail(label)
    import ssl
    import urllib.error
    import urllib.request
    host, port = _SVC[label]
    url = "https://%s/" % host if int(port or 443) == 443 else "https://%s:%s/" % (host, port)
    # An up/down probe that sends no credentials: a bad certificate must not read as "down".
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    t = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"),
                                    timeout=5, context=ctx) as r:
            return {"name": label, "host": host, "port": port, "url": url,
                    "up": True, "code": r.status, "ms": int((time.time() - t) * 1000)}
    except urllib.error.HTTPError as e:
        return {"name": label, "host": host, "port": port, "url": url,
                "up": True, "code": e.code, "ms": int((time.time() - t) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"name": label, "host": host, "port": port, "url": url,
                "up": False, "code": None, "ms": None, "err": str(e)[:48]}


def _fake_host_detail(label):
    if label == _DOWN_HOST:
        d = {"online": False, "os": "windows", "ip": "100.100.1.4",
             "rx": 0, "tx": 0, "handshake": 9240, "latency": None, "link": None}
    elif HOSTS and label == HOSTS[0][1]:
        d = {"online": True, "os": "linux", "ip": "100.100.1.2",
             "rx": 1403108, "tx": 542260, "handshake": 21, "latency": 7, "link": "direct"}
    else:
        d = {"online": True, "os": "linux", "ip": "100.100.1.9",
             "rx": 88211, "tx": 40122, "handshake": 44, "latency": 31, "link": "relay"}
    d["label"] = label
    try:
        import metrics
        d["stats"] = metrics.host_stats(label) if d["online"] else None
    except Exception:  # noqa: BLE001
        d["stats"] = None
    svc = host_services(label)
    d["services"] = [{"name": n, "up": n != _DOWN_SVC,
                      "ms": (12 + 3 * i if n != _DOWN_SVC else None)}
                     for i, n in enumerate(svc)]
    return d


def _fake_service_detail(label):
    host, port = _SVC.get(label, ("unknown", 443))
    if label == _DOWN_SVC:
        return {"name": label, "host": host, "port": port, "url": "https://%s/" % host,
                "up": False, "code": None, "ms": None, "err": "connection refused"}
    return {"name": label, "host": host, "port": port, "url": "https://%s/" % host,
            "up": True, "code": 200 if label == "files" else 302, "ms": 14}


def _fake_status():
    d = {"mem_used": 237, "mem_total": 414, "disk_used": 9.3, "disk_total": 59.0,
         "disk_pct": 16, "temp": 41.9, "uptime": 16620.0, "load": 0.08}
    ms = [14, 11, 19, 9, 22, 13, 17, 8]
    m = [{"name": lbl, "online": lbl != _DOWN_HOST, "known": True} for _n, lbl in HOSTS]
    s = [{"name": lbl, "up": lbl != _DOWN_SVC, "ms": None if lbl == _DOWN_SVC else ms[i % len(ms)]}
         for i, (lbl, _h, _p) in enumerate(SERVICES)]
    up = sum(1 for h in m if h["online"]) + sum(1 for x in s if x["up"])
    return {"ok": True, "configured": configured(), "device": d, "mesh": m,
            "services": s, "up": up, "total": len(m) + len(s)}
