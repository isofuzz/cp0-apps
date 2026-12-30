#!/usr/bin/env python3
"""UI-free LAN recon: which devices are on your network and what ports are open.

Does a device census of the local network (the interface's own prefix, at
most a /20) and a fast port scan of each device it
finds, then returns a ranked list of {ip, mac, vendor, open:[{port, service}]}.
No drawing, no cp0 GUI. main.py (the screens) and cli.py (the JSON CLI) both
import this; neither is imported here.

The real work shells out to standard nettools, never imported:
  * discovery: `arp-scan -l` when present (it returns IP, MAC and vendor in one
    pass), else `nmap -sn <cidr>`.
  * open ports: `nmap -F <ip>` (the fast top-100 scan) per host: a SYN scan
    (`sudo -n nmap -sS`) when passwordless sudo allows nmap, else a TCP connect
    scan (`nmap -sT`, full handshakes, logged by the services). scan_kind()
    says which, so the screens can label it honestly.
  * one host on request (the CLI's `ports`): `naabu -host <host> -tp N`, the
    top 100, 1000 or all ports of a single host you name. naabu_ports().
Tools are run straight from PATH (or ~/.local/bin, where user-installed ones
such as naabu live); if they are not installed but the Kali
container is, the same tool runs inside it via `gh0st kali -- <tool> ...`. A
missing tool returns an empty scan rather than crashing.

FAKE / CP0_REAL gate (same pattern as flasher.py / camera.py):
  * On the device (not headless, or CP0_REAL=1) it runs the real tools above.
  * Headless with no CP0_REAL (a computer, cp0-preview, selftest) serves a
    sample census of ~7 devices so every screen renders with no LAN and no tools
    installed. Force the sample anywhere with CP0_FAKE=1.
Importing or previewing never needs a network or any nettool installed.

Only scan a network you own or are allowed to test. The copy in main.py repeats
this; the census never reaches past the local network, and `ports` scans only
the one host you name.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import time
import sys  # noqa: F401  (kept for parity with the sibling apps' __main__ path dance)

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

try:
    import lanscan     # shared arp-scan args/parse (vendor files, dedupe), the SDK
except ImportError:
    sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                     "..", "sdk", "python")))
    try:
        import lanscan
    except ImportError:
        lanscan = None

# The /24 the sample census lives on (what FAKE presents as "your network").
FAKE_SUBNET = "192.168.1.0/24"

# Timeouts (seconds) for the real subprocess calls.
DISCOVER_TIMEOUT = 60
PORTS_TIMEOUT = 120
# naabu by port set: the top 100 took 5 s on the device; full is all 65535.
NAABU_TIMEOUTS = {"100": 90, "1000": 180, "full": 420}
NAABU_FLAGS = ["-rate", "300", "-c", "20", "-json", "-no-stdin", "-Pn"]


# ---------------------------------------------------------------- fake gate
def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()


# ---------------------------------------------------------------- sample census
# A sample home LAN so the preview and selftest render end-to-end with no
# network. Open-port counts vary (4/3/3/3/2/0/0) so the ranked list has shape and
# the teaching screens have something to show, including one insecure telnet port.
_FAKE_HOSTS = [
    {"ip": "192.168.1.1", "mac": "a4:2b:b0:11:22:33", "vendor": "Netgear",
     "open": [{"port": 53, "service": "dns"}, {"port": 80, "service": "http"},
              {"port": 443, "service": "https"}]},
    {"ip": "192.168.1.10", "mac": "b8:27:eb:44:55:66", "vendor": "Raspberry Pi",
     "open": [{"port": 22, "service": "ssh"}, {"port": 80, "service": "http"},
              {"port": 8123, "service": "home-assistant"}]},
    {"ip": "192.168.1.20", "mac": "00:11:32:aa:bb:cc", "vendor": "Synology",
     "open": [{"port": 22, "service": "ssh"}, {"port": 80, "service": "http"},
              {"port": 443, "service": "https"}, {"port": 445, "service": "smb"}]},
    {"ip": "192.168.1.33", "mac": "3c:52:82:de:ad:01", "vendor": "HP",
     "open": [{"port": 80, "service": "http"}, {"port": 631, "service": "ipp"}]},
    {"ip": "192.168.1.42", "mac": "ec:71:db:7f:00:42", "vendor": "Reolink",
     "open": [{"port": 23, "service": "telnet"}, {"port": 80, "service": "http"},
              {"port": 554, "service": "rtsp"}]},
    {"ip": "192.168.1.50", "mac": "a4:83:e7:90:12:34", "vendor": "Apple",
     "open": []},
    {"ip": "192.168.1.66", "mac": "d0:17:c2:ab:cd:ef", "vendor": "Samsung",
     "open": []},
]

# Realistic raw tool text for the "v" (raw output) escape hatch in the preview.
_FAKE_ARPSCAN = """\
Interface: wlan0, type: EN10MB, MAC: 7c:df:a1:00:11:22, IPv4: 192.168.1.5
Starting arp-scan 1.10.0 with 256 hosts
192.168.1.1   a4:2b:b0:11:22:33  Netgear
192.168.1.10  b8:27:eb:44:55:66  Raspberry Pi (Trading) Ltd
192.168.1.20  00:11:32:aa:bb:cc  Synology Incorporated
192.168.1.33  3c:52:82:de:ad:01  Hewlett Packard
192.168.1.42  ec:71:db:7f:00:42  Reolink Innovation Limited
192.168.1.50  a4:83:e7:90:12:34  Apple, Inc.
192.168.1.66  d0:17:c2:ab:cd:ef  Samsung Electronics
7 packets received by filter, 0 packets dropped"""


def _fake_nmap_block(h):
    """A believable `nmap -F` stdout block for one sample host."""
    lines = ["Nmap scan report for %s" % h["ip"],
             "Host is up (0.0021s latency)."]
    if h["open"]:
        lines.append("PORT     STATE SERVICE")
        for p in h["open"]:
            lines.append("%-8s open  %s" % ("%d/tcp" % p["port"], p["service"]))
    else:
        lines.append("All 100 scanned ports on %s are in ignored states." % h["ip"])
    return "\n".join(lines)


# ---------------------------------------------------------------- service help
# Plain-language, no-jargon one-liners for the ports/services the `?` overlay
# explains in the detail view. Unknown services fall back to a generic line.
SERVICE_HELP = {
    "ssh": "remote login / shell (encrypted)",
    "telnet": "remote login, unencrypted, risky",
    "http": "a web page / admin panel (unencrypted)",
    "https": "a web page / admin panel (encrypted)",
    "dns": "name lookups, usually the router",
    "smb": "windows / NAS file sharing",
    "netbios-ssn": "windows file sharing (older)",
    "microsoft-ds": "windows / NAS file sharing",
    "ftp": "file transfer, often unencrypted",
    "ipp": "a network printer",
    "printer": "a network printer",
    "rtsp": "a camera / video stream",
    "mqtt": "an IoT message bus",
    "vnc": "remote desktop (screen sharing)",
    "rdp": "windows remote desktop",
    "home-assistant": "a smart-home hub",
    "upnp": "device auto-discovery / media",
    "mdns": "local device auto-discovery",
    "domain": "name lookups, usually the router",
}


def service_help(service):
    """One plain-language line for a service name (always non-empty)."""
    return SERVICE_HELP.get((service or "").lower(), "a network service on this device")


# ---------------------------------------------------------------- screen-flow model
# The app's screen flow as a pure, headless-testable model so the GUI (main.py)
# and the selftest share one source of truth for the transitions.
_FLOW = {
    ("idle", "scan"): "scanning",
    ("scanning", "done"): "results",
    ("scanning", "back"): "idle",
    ("results", "open"): "detail",
    ("results", "scan"): "scanning",
    ("results", "back"): "idle",
    ("detail", "back"): "results",
}


def next_screen(screen, event):
    """Next screen for (screen, event); unchanged screen for an unknown pair."""
    return _FLOW.get((screen, event), screen)


# ---------------------------------------------------------------- parsing (pure)
_IPV4 = r"\d{1,3}(?:\.\d{1,3}){3}"
_ARP_RE = re.compile(r"^(%s)\s+([0-9a-fA-F:]{17})\s*(.*)$" % _IPV4)
_PORT_RE = re.compile(r"^(\d+)/(?:tcp|udp)\s+open\s+(\S+)")


def _extract_ip(s):
    m = re.search(r"(%s)" % _IPV4, s)
    return m.group(1) if m else None


def parse_arpscan(text):
    """arp-scan -l output -> [{ip, mac, vendor}]. Only the IP<tab>MAC<tab>vendor
    rows count; the banner and footer are skipped. Blank vendor -> 'unknown'.
    With the SDK's lanscan: one row per (ip, mac), 'private MAC' for randomised
    addresses, short vendor names."""
    if lanscan is not None:
        return lanscan.parse_arpscan(text)
    hosts = []
    for raw in text.splitlines():
        m = _ARP_RE.match(raw.strip())
        if m:
            hosts.append({"ip": m.group(1), "mac": m.group(2).lower(),
                          "vendor": (m.group(3).strip() or "unknown")})
    return hosts


def parse_nmap_sn(text):
    """nmap -sn output -> [{ip, mac, vendor}]. Pairs each 'Nmap scan report for'
    line with the 'MAC Address:' line that follows it (vendor from the paren)."""
    hosts, cur = [], None
    for raw in text.splitlines():
        ln = raw.strip()
        m = re.match(r"Nmap scan report for (.+)", ln)
        if m:
            cur = {"ip": _extract_ip(m.group(1)), "mac": None, "vendor": "unknown"}
            if cur["ip"]:
                hosts.append(cur)
        elif ln.startswith("MAC Address:") and cur is not None:
            rest = ln[len("MAC Address:"):].strip()
            mm = re.match(r"([0-9A-Fa-f:]{17})\s*(?:\(([^)]*)\))?", rest)
            if mm:
                cur["mac"] = mm.group(1).lower()
                if mm.group(2):
                    cur["vendor"] = mm.group(2).strip()
    return hosts


def parse_nmap_ports(text):
    """nmap -F output -> [{port, service}] for the OPEN ports only (closed /
    filtered rows are dropped). Ports come back as ints, in listed order."""
    ports = []
    for raw in text.splitlines():
        m = _PORT_RE.match(raw.strip())
        if m:
            ports.append({"port": int(m.group(1)), "service": m.group(2)})
    return ports


# ---------------------------------------------------------------- ranking (pure)
def _ip_key(ip):
    try:
        return tuple(int(o) for o in ip.split("."))
    except (ValueError, AttributeError):
        return (999, 999, 999, 999)


def rank_hosts(hosts):
    """Most-interesting-first: by open-port count (desc), then IP (asc). The
    gateway and the chatty NAS float up; silent phones sink to the bottom."""
    return sorted(hosts, key=lambda h: (-len(h.get("open") or []), _ip_key(h.get("ip"))))


# ---------------------------------------------------------------- environment
def mode():
    """'sample' when serving the fake census, 'real' when driving real tools."""
    return "sample" if FAKE else "real"


def _exe(tool):
    """How to run `tool`: its name when PATH has it, its full path when only
    ~/.local/bin has it (user-installed tools such as naabu; a non-login shell's
    PATH can miss that folder), else None."""
    if shutil.which(tool):
        return tool
    p = os.path.join(os.path.expanduser("~/.local/bin"), tool)
    if os.path.isfile(p) and os.access(p, os.X_OK):
        return p
    return None


def have(tool):
    """True if `tool` is runnable on this box (directly, or via the Kali box)."""
    return _exe(tool) is not None or shutil.which("gh0st") is not None


def _local_ip():
    """This box's primary IPv4, or None. A UDP 'connect' to a reserved
    (TEST-NET-1) address picks the source interface. No packet is sent and
    nothing leaves the machine."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))     # RFC-5737 reserved; never routed
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return None


MAX_PREFIX = 20        # never sweep more than a /20 (4096 addresses)


def local_subnet():
    """The CIDR we scan, e.g. '192.168.1.0/24': the default-route interface's
    own address and prefix (`ip addr`), narrowed to a /20 around us if the
    network is bigger. FAKE -> the sample net. None if we can't tell."""
    if FAKE:
        return FAKE_SUBNET
    import ipaddress
    net = lanscan.local_net() if lanscan else {}
    ip, cidr = net.get("ip") or _local_ip(), net.get("cidr")
    if not ip:
        return None
    if not cidr:                                   # no `ip` tool: assume a /24
        return str(ipaddress.ip_interface(ip + "/24").network)
    n = ipaddress.ip_network(cidr)
    if n.prefixlen < MAX_PREFIX:
        n = ipaddress.ip_interface("%s/%d" % (ip, MAX_PREFIX)).network
    return str(n)


_KIND = None


def scan_kind():
    """'syn' when nmap can run as root here (root, or `sudo -n` allows it),
    else 'connect'. Worked out once."""
    global _KIND
    if _KIND is None:
        _KIND = "connect"
        if FAKE:
            _KIND = "syn"
        elif shutil.which("nmap"):
            if os.geteuid() == 0:
                _KIND = "syn"
            elif shutil.which("sudo"):
                rc, _o, _e = _run(["sudo", "-n", "-l", shutil.which("nmap")], 5)
                _KIND = "syn" if rc == 0 else "connect"
    return _KIND


def scan_label():
    """How the ports were checked, in words for the screens."""
    return "syn scan" if scan_kind() == "syn" else "tcp connect scan"


# ---------------------------------------------------------------- tool runner
def _tool_cmd(tool, args):
    """argv for a nettool: prefer it on PATH, else run it in the Kali container
    (`gh0st kali -- <tool> ...`). None if neither is available. Root-only tools
    (arp-scan, for MAC/vendor) go through passwordless `sudo -n`; this app is
    unsandboxed, so that elevates."""
    exe = _exe(tool)
    if exe:
        if tool == "arp-scan":
            return ["sudo", "-n", exe] + args
        return [exe] + args
    if shutil.which("gh0st"):
        return ["gh0st", "kali", "--", tool] + args
    return None


_RUNNING = set()


def _run(argv, timeout, cancel=None):
    """Run a tool once, capture text. Returns (rc, stdout, stderr); never raises.
    rc 127 = tool missing, 124 = timed out, 130 = the `cancel` Event was set."""
    if argv is None:
        return 127, "", "tool not found"
    # cwd /tmp: arp-scan drops root and can't read its vendor files from ~
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, errors="replace", cwd="/tmp")
    except FileNotFoundError:
        return 127, "", "tool not found"
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)[:120]
    _RUNNING.add(p)
    end = time.monotonic() + timeout
    try:
        while True:
            try:
                so, se = p.communicate(timeout=0.3)
                return p.returncode, so, se
            except subprocess.TimeoutExpired:
                cancelled = cancel is not None and cancel.is_set()
                if cancelled or time.monotonic() > end:
                    p.kill()
                    so, _ = p.communicate()
                    return (130, so, "cancelled") if cancelled else (124, so, "timeout")
    finally:
        if p.poll() is None:
            p.kill()
        _RUNNING.discard(p)


def stop_all():
    """Kill any tool still running, so nothing outlives the app."""
    for p in list(_RUNNING):
        try:
            p.kill()
        except OSError:
            pass


def _log(raw, argv, out):
    if raw is not None:
        raw.append("$ " + " ".join(argv))
        if out.strip():
            raw.append(out.strip())


# ---------------------------------------------------------------- discovery
def discover(subnet, raw=None):
    """Hosts on `subnet` as [{ip, mac, vendor}]. arp-scan first (it gives MAC +
    vendor in one pass), else nmap -sn. FAKE -> the sample census."""
    if FAKE:
        if raw is not None:
            _log(raw, ["arp-scan", "-l"], _FAKE_ARPSCAN)
        return [{"ip": h["ip"], "mac": h["mac"], "vendor": h["vendor"]}
                for h in _FAKE_HOSTS]
    # no -q: it suppresses the vendor column (every vendor came out "unknown")
    argv = _tool_cmd("arp-scan", lanscan.arpscan_args() if lanscan else ["-l", "-x"])
    if argv is not None:
        rc, out, _ = _run(argv, DISCOVER_TIMEOUT)
        _log(raw, argv, out)
        hosts = parse_arpscan(out)
        if hosts:
            return hosts
    if not subnet:
        return []
    argv = _tool_cmd("nmap", ["-sn", subnet])
    if argv is None:
        return []
    rc, out, _ = _run(argv, DISCOVER_TIMEOUT)
    _log(raw, argv, out)
    return parse_nmap_sn(out)


def port_scan(ip, raw=None):
    """Open ports on `ip` as [{port, service}] via `nmap -F`. FAKE -> the host's
    sample ports. [] if nmap is unavailable or nothing is open."""
    if FAKE:
        for h in _FAKE_HOSTS:
            if h["ip"] == ip:
                if raw is not None:
                    _log(raw, ["nmap", "-sS", "-F", ip], _fake_nmap_block(h))
                return [dict(p) for p in h["open"]]
        return []
    args = ["-F", "-T4", "--host-timeout", "30s", ip]
    if scan_kind() == "syn" and os.geteuid() != 0:
        argv = ["sudo", "-n", shutil.which("nmap"), "-sS"] + args
    else:
        argv = _tool_cmd("nmap", ["-sS" if scan_kind() == "syn" else "-sT"] + args)
    if argv is None:
        return []
    rc, out, _ = _run(argv, PORTS_TIMEOUT)
    _log(raw, argv, out)
    return parse_nmap_ports(out)


# ---------------------------------------------------------------- one host's ports (naabu)
# The CLI's `ports`: a fast scan of one host you name (an IP or a host name),
# any host, not only one the census found. Separate from port_scan(), which nmap
# runs on each device of the local census.
_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")     # one DNS label


def one_host(target):
    """The one host to scan: an IP address or a host name, as naabu takes it.
    ValueError for anything else: nothing, a list, a range or a flag (one
    host, never many), or characters a name cannot have. Nothing is looked up
    or contacted here."""
    t = str(target or "").strip()
    a_range = re.fullmatch(r"[\d.]+-[\d.]+", t) is not None       # 192.168.1.1-50
    if not t or t.startswith("-") or re.search(r"[\s,/\\]", t) or a_range:
        raise ValueError("type one host to scan, an IP or a name, not a list or a range")
    if re.fullmatch(_IPV4, t) or ":" in t:
        import ipaddress
        try:
            return str(ipaddress.ip_address(t))
        except ValueError:
            raise ValueError("that is not a valid IP address") from None
    labels = t.split(".")
    if len(t) > 253 or any(not _LABEL.match(lb) for lb in labels):
        raise ValueError("that is not a valid host name or IP address")
    return t


def parse_naabu(text):
    """`naabu -json` stdout -> [{port, protocol, tls}] sorted by port, one row per
    (port, protocol). Only lines that start with '{' count: the banner and
    logs go to stderr, and a line that is not a good JSON object with a port
    is skipped."""
    ports, seen = [], set()
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln.startswith("{"):
            continue
        try:
            obj = json.loads(ln)
            port = int(obj["port"])
        except (ValueError, TypeError, KeyError):
            continue
        proto = str(obj.get("protocol") or "tcp").lower()
        if not 0 < port < 65536 or (port, proto) in seen:
            continue
        seen.add((port, proto))
        ports.append({"port": port, "protocol": proto, "tls": bool(obj.get("tls"))})
    ports.sort(key=lambda p: (p["port"], p["protocol"]))
    return ports


def naabu_args(host, top):
    """naabu's flags for one scan of `host` over the port set `top` (100, 1000
    or full), without the binary's name."""
    return ["-host", host, "-tp", top] + NAABU_FLAGS


def naabu_argv(host, top):
    """argv for one naabu scan, or None when naabu is nowhere to run (see
    _tool_cmd: PATH or ~/.local/bin, else the Kali container)."""
    return _tool_cmd("naabu", naabu_args(host, top))


_FAKE_NAABU_TIME = "2026-01-01T00:00:00.000000000Z"


def _fake_naabu_block(h):
    """A believable `naabu -json` stdout block for one sample host: one JSON
    object per open port, fields in naabu's order."""
    return "\n".join(json.dumps({"ip": h["ip"], "timestamp": _FAKE_NAABU_TIME,
                                 "port": p["port"], "protocol": "tcp",
                                 "tls": p["port"] == 443}) for p in h["open"])


def naabu_ports(host, top="100", raw=None, cancel=None):
    """Open ports on one host with naabu -> {host, top, ports, count, error}.
    `top` is "100" (default), "1000" or "full" (all 65535: slow, give it a
    long timeout). `ports` is what parse_naabu gives: [{port, protocol, tls}]
    sorted by port. A host with nothing open, or one that does not answer, is
    not an error: an empty list and error None. `error` is set only when the
    scan could not finish (naabu missing, timed out or failed). `raw`, if a
    list, collects the command and its output for the escape-hatch view.
    FAKE -> the sample hosts' ports. ValueError for a bad host or top."""
    if top not in NAABU_TIMEOUTS:
        raise ValueError("top ports: 100, 1000 or full")
    host = one_host(host)
    out = {"host": host, "top": top, "ports": [], "count": 0, "error": None}
    if FAKE:
        for h in _FAKE_HOSTS:
            if h["ip"] == host:
                block = _fake_naabu_block(h)
                _log(raw, ["naabu"] + naabu_args(host, top), block)
                out["ports"] = parse_naabu(block)
                break
        out["count"] = len(out["ports"])
        return out
    argv = naabu_argv(host, top)
    if argv is None:
        out["error"] = "naabu not found"
        return out
    rc, so, se = _run(argv, NAABU_TIMEOUTS[top], cancel)
    _log(raw, argv, so)
    out["ports"] = parse_naabu(so)
    out["count"] = len(out["ports"])
    if rc == 124:
        out["error"] = "naabu timed out after %d s" % NAABU_TIMEOUTS[top]
    elif rc == 127:
        out["error"] = "naabu not found"
    elif rc != 0 and not out["count"]:
        last = (se.strip().splitlines() or [""])[-1][:120]
        out["error"] = "naabu exit %d%s" % (rc, ": " + last if last else "")
    return out


def merge_ports(known, found):
    """A device's ports ([{port, service}]) plus the ones naabu found, by port.
    naabu gives no service name, so new ones get the usual name for that port."""
    out = {p["port"]: dict(p) for p in known}
    for p in found:
        if p["port"] not in out:
            try:
                svc = socket.getservbyport(p["port"], p.get("protocol") or "tcp")
            except (OSError, OverflowError):
                svc = "unknown"
            out[p["port"]] = {"port": p["port"], "service": svc}
    return [out[k] for k in sorted(out)]


# ---------------------------------------------------------------- full scan
def scan_network(progress=None, raw=None):
    """Discover every host, port-scan each, return a ranked list of
    {ip, mac, vendor, open}. `progress(done, total, ip)` fires as it goes (for a
    live GUI status); `raw`, if a list, collects the underlying tool output for
    the escape-hatch view."""
    subnet = local_subnet()
    if FAKE:
        ranked = rank_hosts([dict(h, open=[dict(p) for p in h["open"]])
                             for h in _FAKE_HOSTS])
        if raw is not None:
            _log(raw, ["arp-scan", "-l"], _FAKE_ARPSCAN)
        if progress:
            import time
            for i, h in enumerate(ranked):
                time.sleep(0.12)            # let the GUI's "scanning" screen breathe
                if raw is not None:
                    _log(raw, ["nmap", "-sS", "-F", h["ip"]], _fake_nmap_block(h))
                progress(i + 1, len(ranked), h["ip"])
        elif raw is not None:
            for h in ranked:
                _log(raw, ["nmap", "-sS", "-F", h["ip"]], _fake_nmap_block(h))
        return ranked

    hosts = discover(subnet, raw=raw) if subnet else []
    total = len(hosts)
    for i, h in enumerate(hosts):
        if progress:
            progress(i, total, h["ip"])
        h["open"] = port_scan(h["ip"], raw=raw)
    if progress:
        progress(total, total, None)
    return rank_hosts(hosts)
