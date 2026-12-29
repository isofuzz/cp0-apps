#!/usr/bin/env python3
"""UI-free network lookups for the lookup app.

Replaces four terminal tools (my-ports, dns, whois, trace) whose output
overflowed the 40x9 terminal. main.py (screens) and cli.py (JSON CLI) both
import this module; it does no drawing.

Five lookups:
  my info  this device's IP, gateway, DNS servers and the ports it is listening
           on. Needs no target.
  dns      resolve a name to its IP addresses.
  whois    a domain's registration: registrar, creation and expiry dates.
  trace    the hops a packet takes to a host.
  shodan   what Shodan's public scan data lists as exposed on an IP or host:
           open ports, services, CVEs, hostnames, tags. It asks Shodan, not the
           target, and never scans anything itself.

They run standard tools (`ip`, `ss`, `dig`/`getent`, `whois`, `traceroute`/
`tracepath`). A missing tool gives an empty result instead of an error. Only the
name or host you enter is contacted; my info is local. shodan contacts only
Shodan (the free InternetDB, or the full API when SHODAN_KEY is saved).

Headless without CP0_REAL=1 (desktop, cp0-preview, selftest) it returns sample
results so every screen renders without network or tools. CP0_FAKE=1 forces
the sample.
"""
import os
import re
import shutil
import ipaddress
import json
import socket
import subprocess

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()

ACTIONS = ["my info", "dns", "whois", "trace", "shodan"]
NEEDS_TARGET = {"dns", "whois", "trace", "shodan"}

INTERNETDB_URL = "https://internetdb.shodan.io/%s"
SHODAN_HOST_URL = "https://api.shodan.io/shodan/host/%s?key=%s"

# Text for the `?` overlay. The target screen shows the first sentence.
HELP = {
    "my info": "This device's IP address, the gateway (router) it uses to reach "
               "other networks, the DNS servers it uses to look up names, and "
               "the ports it is listening on, which are the services it offers "
               "to the network. No target needed.",
    "dns": "DNS turns a name such as example.com into IP addresses. This asks "
           "the resolver for the host's A (IPv4) and AAAA (IPv6) records.",
    "whois": "WHOIS shows a domain's public registration: the registrar and "
             "when it was created and expires. A very new domain can be a "
             "sign of phishing.",
    "trace": "A trace lists each router (hop) a packet passes through on the "
             "way to a host, with the delay to each. Where the replies stop "
             "is where the path breaks.",
    "shodan": "Shows what Shodan's public scan data lists for an IP or host: "
              "open ports, services, known CVEs, hostnames and tags. This asks "
              "Shodan, not the target, and scans nothing itself. A saved "
              "SHODAN_KEY adds banners and the organisation; without one the "
              "free InternetDB is used. Pick your own public IP or a recent "
              "target instead of typing, or choose 'type an address'. "
              "Only look up hosts "
              "you own or are authorized to assess.",
}


# ---------------------------------------------------------------- screen flow
_FLOW = {
    ("menu", "pick_info"): "result",   # my info: straight to the result
    ("menu", "pick_target"): "target",  # dns/whois/trace: ask for a target first
    ("menu", "pick_list"): "pick",     # shodan: offer a pick list (no typing)
    ("pick", "run"): "result",         # a picked target: straight to the result
    ("pick", "type"): "target",        # the "type an address" row -> keyboard
    ("pick", "back"): "menu",
    ("target", "run"): "result",
    ("target", "back"): "menu",
    ("result", "back"): "menu",
}


def next_screen(screen, event):
    return _FLOW.get((screen, event), screen)


# ---------------------------------------------------------------- validation
_HOSTISH = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._:-]{0,253}[A-Za-z0-9])?$")


def valid_target(s):
    """A plausible hostname, domain or IP, with no spaces or shell metacharacters."""
    return bool(_HOSTISH.match((s or "").strip()))


# ---------------------------------------------------------------- tool runner
def have(tool):
    return FAKE or shutil.which(tool) is not None or shutil.which("gh0st") is not None


def _argv(tool, args):
    if shutil.which(tool):
        return [tool] + args
    if shutil.which("gh0st"):
        return ["gh0st", "kali", "--", tool] + args
    return None


def _run(tool, args, timeout=15):
    """Run a tool once and return its stdout, or '' on any failure."""
    argv = _argv(tool, args)
    if argv is None:
        return ""
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------- sample data
_FAKE_MYINFO = {
    "ip": "192.168.1.5", "gateway": "192.168.1.1",
    "dns": ["192.168.1.1", "1.1.1.1"],
    "ports": [{"port": 22, "proto": "tcp", "proc": "sshd"},
              {"port": 5353, "proto": "udp", "proc": "avahi"},
              {"port": 8123, "proto": "tcp", "proc": "python"}],
}
_FAKE_DNS = {"name": "example.com",
             "a": ["93.184.216.34"], "aaaa": ["2606:2800:220:1:248:1893:25c8:1946"]}
_FAKE_WHOIS = {"domain": "example.com", "registrar": "ICANN", "created": "1995-08-14",
               "expires": "2025-08-13", "ns": ["a.iana-servers.net", "b.iana-servers.net"]}
_FAKE_TRACE = [
    {"n": 1, "host": "192.168.1.1", "ms": 1.2},
    {"n": 2, "host": "10.0.0.1", "ms": 9.4},
    {"n": 3, "host": "203.0.113.1", "ms": 12.1},
    {"n": 4, "host": "93.184.216.34", "ms": 21.7},
]
_FAKE_EXPOSURE = {
    "ip": "203.0.113.7", "source": "internetdb",
    "ports": [{"port": 22, "service": "ssh"}, {"port": 80, "service": "http"},
              {"port": 443, "service": "https"}, {"port": 8080, "service": "http-alt"}],
    "cpes": ["cpe:/a:openbsd:openssh:8.2p1", "cpe:/a:nginx:nginx:1.18.0"],
    "hostnames": ["host.example.com"],
    "tags": ["cloud"],
    "vulns": ["CVE-2021-41617", "CVE-2020-15778"],
}
_FAKE_RAW = {
    "shodan": '{"ip": "203.0.113.7", "ports": [22, 80, 443, 8080], "hostnames": '
              '["host.example.com"], "tags": ["cloud"], "vulns": '
              '["CVE-2021-41617", "CVE-2020-15778"]} (sample)',
    "my info": "ip addr / ip route / ss -tulnp (sample)",
    "dns": "; <<>> dig example.com <<>>\nexample.com. 3600 IN A 93.184.216.34",
    "whois": "Domain Name: EXAMPLE.COM\nRegistrar: ICANN\nCreation Date: 1995-08-14",
    "trace": "traceroute to example.com\n 1  192.168.1.1  1.2 ms\n 4  93.184.216.34  21.7 ms",
}


# ---------------------------------------------------------------- my info (local)
def _local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))     # RFC 5737 test address; UDP connect sends nothing
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return None


def parse_ss(text):
    """`ss -tulnpH` output to [{port, proto, proc}] for listening sockets,
    de-duplicated by (proto, port). The process name comes from
    users:(("name",...)) when present."""
    seen, out = set(), []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        proto = parts[0].lower()
        if proto not in ("tcp", "udp"):
            continue
        local = parts[4]
        m = re.search(r":(\d+)$", local)
        if not m:
            continue
        port = int(m.group(1))
        key = (proto, port)
        if key in seen:
            continue
        seen.add(key)
        pm = re.search(r'users:\(\("([^"]+)"', line)
        out.append({"port": port, "proto": proto, "proc": pm.group(1) if pm else "?"})
    out.sort(key=lambda d: (d["port"], d["proto"]))
    return out


def my_info():
    """This device's IP, gateway, DNS servers and listening ports."""
    if FAKE:
        return {k: (list(v) if isinstance(v, list) else v) for k, v in _FAKE_MYINFO.items()}
    ip = _local_ip()
    gw = None
    m = re.search(r"default via (\S+)", _run("ip", ["route", "show", "default"]))
    if m:
        gw = m.group(1)
    dns = []
    try:
        for ln in open("/etc/resolv.conf"):
            mm = re.match(r"\s*nameserver\s+(\S+)", ln)
            if mm:
                dns.append(mm.group(1))
    except OSError:
        pass
    ports = parse_ss(_run("ss", ["-tulnpH"]))
    return {"ip": ip, "gateway": gw, "dns": dns, "ports": ports}


# ---------------------------------------------------------------- dns
def dns(target):
    """Resolve `target` to its A and AAAA addresses with getaddrinfo."""
    if FAKE:
        return dict(_FAKE_DNS, name=target or _FAKE_DNS["name"])
    if not valid_target(target):
        return {"name": target, "a": [], "aaaa": [], "error": "bad name"}
    a, aaaa = [], []
    try:
        for fam, _, _, _, sa in socket.getaddrinfo(target, None):
            addr = sa[0]
            if fam == socket.AF_INET and addr not in a:
                a.append(addr)
            elif fam == socket.AF_INET6 and addr not in aaaa:
                aaaa.append(addr)
    except OSError as e:
        return {"name": target, "a": [], "aaaa": [], "error": str(e)[:40]}
    return {"name": target, "a": a, "aaaa": aaaa}


def raw_dns(target):
    if FAKE:
        return _FAKE_RAW["dns"]
    return _run("dig", [target]) or _run("getent", ["hosts", target]) or "(no dig/getent)"


# ---------------------------------------------------------------- whois
def parse_whois(text):
    """Registrar, dates and name servers from raw whois text. Case-insensitive,
    best effort."""
    def grab(*keys):
        for k in keys:
            m = re.search(r"(?im)^\s*%s\s*:\s*(.+)$" % re.escape(k), text)
            if m:
                return m.group(1).strip()
        return None
    ns = re.findall(r"(?im)^\s*name server\s*:\s*(\S+)", text)
    return {"registrar": grab("Registrar", "Sponsoring Registrar"),
            "created": grab("Creation Date", "Created", "created"),
            "expires": grab("Registry Expiry Date", "Expiry Date", "Expiration Date"),
            "ns": [n.lower() for n in ns][:4]}


def whois(target):
    if FAKE:
        return dict(_FAKE_WHOIS, domain=target or _FAKE_WHOIS["domain"])
    if not valid_target(target):
        return {"domain": target, "error": "bad domain"}
    text = _run("whois", [target], timeout=20)
    if not text:
        return {"domain": target, "error": "whois unavailable"}
    return dict(parse_whois(text), domain=target)


def raw_whois(target):
    return _FAKE_RAW["whois"] if FAKE else (_run("whois", [target], timeout=20) or "(no whois)")


# ---------------------------------------------------------------- trace
def parse_trace(text):
    """traceroute or tracepath output to [{n, host, ms}], using the first IP and
    the first ms value on each numbered line. Hops with no reply get host '*'."""
    hops = []
    for line in text.splitlines():
        m = re.match(r"\s*(\d+)\s+(.*)", line)
        if not m:
            continue
        n = int(m.group(1))
        rest = m.group(2)
        ipm = re.search(r"(\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F:]{3,})", rest)
        msm = re.search(r"([\d.]+)\s*ms", rest)
        host = ipm.group(1) if ipm else ("*" if "*" in rest else "?")
        hops.append({"n": n, "host": host, "ms": float(msm.group(1)) if msm else None})
    return hops


def trace(target):
    if FAKE:
        return [dict(h) for h in _FAKE_TRACE]
    if not valid_target(target):
        return []
    text = _run("traceroute", ["-n", "-w", "2", "-q", "1", "-m", "20", target], timeout=40)
    if not text:
        text = _run("tracepath", ["-n", target], timeout=40)
    return parse_trace(text)


def raw_trace(target):
    if FAKE:
        return _FAKE_RAW["trace"]
    return (_run("traceroute", ["-n", target], timeout=40)
            or _run("tracepath", ["-n", target], timeout=40) or "(no traceroute)")


# ---------------------------------------------------------------- shodan
_PORT_INFO = {
    21: ("ftp", "File transfer, often unencrypted. Exposed FTP is a common way in."),
    22: ("ssh", "Remote login. Fine if keys are used and it is patched."),
    23: ("telnet", "Remote login with no encryption. It should not face the internet."),
    25: ("smtp", "Mail delivery between servers."),
    53: ("dns", "A DNS server. Open resolvers can be abused for attacks."),
    80: ("http", "A plain web server."),
    110: ("pop3", "Mail download, usually unencrypted."),
    111: ("rpcbind", "Maps RPC services such as NFS. Rarely meant to be public."),
    123: ("ntp", "Time sync. Old servers can be abused for amplification."),
    139: ("netbios", "Windows file sharing, legacy. Should stay on the LAN."),
    143: ("imap", "Mail access, usually unencrypted."),
    161: ("snmp", "Device management. Default community strings leak a lot."),
    389: ("ldap", "Directory service. Should stay internal."),
    443: ("https", "A web server using TLS."),
    445: ("smb", "Windows file sharing. Should not face the internet."),
    465: ("smtps", "Mail submission over TLS."),
    587: ("submission", "Mail submission from clients."),
    993: ("imaps", "Mail access over TLS."),
    995: ("pop3s", "Mail download over TLS."),
    1433: ("mssql", "A Microsoft SQL Server database. Should not be public."),
    1723: ("pptp", "An old VPN protocol with known weaknesses."),
    1883: ("mqtt", "IoT messaging, often with no password."),
    3306: ("mysql", "A MySQL database. Should not be public."),
    3389: ("rdp", "Windows remote desktop. A frequent ransomware entry point."),
    5432: ("postgres", "A PostgreSQL database. Should not be public."),
    5900: ("vnc", "Remote screen sharing, often weakly protected."),
    6379: ("redis", "A Redis store that often has no password."),
    8080: ("http-alt", "A web server on an alternate port, often an admin panel or proxy."),
    8443: ("https-alt", "A TLS web server on an alternate port."),
    9200: ("elasticsearch", "A search database that is often open without a login."),
    27017: ("mongodb", "A MongoDB database. Often found open without a login."),
}

_LAST_RAW = {"shodan": ""}


def port_service(port):
    info = _PORT_INFO.get(int(port))
    return info[0] if info else "?"


def explain_port(port):
    info = _PORT_INFO.get(int(port))
    return "%d: %s" % (port, info[1]) if info else \
        "%d: no standard service known. Check what runs there." % port


def explain_cve(cve):
    return ("%s: a published flaw in software seen on this host. Shodan matches "
            "by version, so it can be wrong. Look it up at nvd.nist.gov." % cve)


def parse_internetdb(obj):
    """InternetDB JSON ({ip, ports, cpes, hostnames, tags, vulns}) to the shared
    exposure shape."""
    obj = obj if isinstance(obj, dict) else {}
    ports = sorted({int(p) for p in obj.get("ports") or [] if str(p).isdigit()})
    return {"ip": obj.get("ip"), "source": "internetdb",
            "ports": [{"port": p, "service": port_service(p)} for p in ports],
            "cpes": list(obj.get("cpes") or []),
            "hostnames": list(obj.get("hostnames") or []),
            "tags": list(obj.get("tags") or []),
            "vulns": sorted(obj.get("vulns") or [])}


def parse_shodan_host(obj):
    """Full host API JSON to the shared exposure shape, adding product/version
    per port plus org and os when Shodan has them."""
    obj = obj if isinstance(obj, dict) else {}
    svc = {}
    for d in obj.get("data") or []:
        try:
            port = int(d.get("port"))
        except (TypeError, ValueError):
            continue
        name = (d.get("product") or (d.get("_shodan") or {}).get("module")
                or port_service(port))
        if d.get("version") and d.get("product"):
            name = "%s %s" % (name, d["version"])
        svc.setdefault(port, name)
    ports = sorted({int(p) for p in obj.get("ports") or []} | set(svc))
    vulns = obj.get("vulns") or []
    if isinstance(vulns, dict):
        vulns = list(vulns)
    out = {"ip": obj.get("ip_str"), "source": "shodan",
           "ports": [{"port": p, "service": svc.get(p) or port_service(p)} for p in ports],
           "cpes": [],
           "hostnames": list(obj.get("hostnames") or []),
           "tags": list(obj.get("tags") or []),
           "vulns": sorted(vulns)}
    for k in ("org", "os"):
        if obj.get(k):
            out[k] = obj[k]
    return out


def _resolve(target):
    """An IP string for `target`, or None. IPv6 literals pass through."""
    t = target.strip()
    try:
        ipaddress.ip_address(t)
        return t
    except ValueError:
        pass
    try:
        return socket.gethostbyname(t)
    except OSError:
        return None


def exposure(target):
    """What Shodan's public data lists for `target` (an IP or hostname).

    Queries Shodan only, never the target. With SHODAN_KEY saved it uses the
    full host API, else the free InternetDB. The key goes into the request and
    nowhere else: errors are reported without the URL, which would carry it."""
    if FAKE:
        return dict(_FAKE_EXPOSURE, target=target or _FAKE_EXPOSURE["ip"])
    if not valid_target(target):
        return {"target": target, "error": "bad target"}
    ip = _resolve(target)
    if not ip:
        return {"target": target, "error": "cannot resolve"}
    if not ipaddress.ip_address(ip).is_global:
        return {"target": target, "ip": ip, "error": "private address"}
    key = cp0.secret("SHODAN_KEY") if cp0 else None
    try:
        if key:
            r = cp0.fetch(SHODAN_HOST_URL % (ip, key), timeout=15)
            parse = parse_shodan_host
        else:
            r = cp0.fetch(INTERNETDB_URL % ip, timeout=15)
            parse = parse_internetdb
        if r.status_code == 404:
            out = dict(parse({}), ip=ip, target=target)
            out["none"] = True
            _LAST_RAW["shodan"] = "no data for %s" % ip
            return out
        if r.status_code in (401, 403):
            return {"target": target, "ip": ip, "error": "key rejected" if key else "denied"}
        if r.status_code == 429:
            return {"target": target, "ip": ip, "error": "rate limited"}
        r.raise_for_status()
        body = r.json()
    except Exception as e:  # noqa: BLE001
        # No str(e): requests puts the full URL, key included, in its messages.
        return {"target": target, "ip": ip, "error": "request failed (%s)" % type(e).__name__}
    _LAST_RAW["shodan"] = json.dumps(body, indent=1)[:4000]
    out = parse(body)
    out["ip"] = out["ip"] or ip
    out["target"] = target
    return out


def exposure_items(data):
    """Display rows for an exposure result as [(text, note or None)]. Rows with
    a note respond to enter with a one-line explanation."""
    rows = []
    if not data:
        return [("(no result)", None)]
    if data.get("target") and data.get("ip") and data["target"] != data["ip"]:
        rows.append(("host  %s" % data["target"], None))
    rows.append(("ip    %s" % (data.get("ip") or "--"), None))
    if data.get("error"):
        rows.append(("error %s" % data["error"], None))
        return rows
    if data.get("none"):
        rows.append(("shodan has no data for this ip", None))
        return rows
    if data.get("org"):
        rows.append(("org   %s" % data["org"], None))
    if data.get("os"):
        rows.append(("os    %s" % data["os"], None))
    ports = data.get("ports") or []
    rows.append(("", None))
    rows.append(("open ports (%d):" % len(ports), None))
    for p in ports:
        rows.append(("  %5d  %s" % (p["port"], p["service"]), explain_port(p["port"])))
    if not ports:
        rows.append(("  none listed", None))
    vulns = data.get("vulns") or []
    rows.append(("", None))
    rows.append(("vulns (%d):" % len(vulns), None))
    for v in vulns:
        rows.append(("  %s" % v, explain_cve(v)))
    if not vulns:
        rows.append(("  none listed", None))
    names = data.get("hostnames") or []
    if names:
        rows.append(("", None))
        rows.append(("hostnames:", None))
        rows += [("  %s" % n, None) for n in names]
    if data.get("tags"):
        rows.append(("", None))
        rows.append(("tags  %s" % ", ".join(data["tags"]), None))
    rows.append(("", None))
    rows.append(("source: %s" % ("shodan api" if data.get("source") == "shodan"
                                 else "internetdb (public)"), None))
    return rows


# ---------------------------------------------------------------- pick a target
# Typing an IP from memory on the 46-key board is painful, so the shodan screen
# offers a pick list instead: this device's own public IP (the usual target for
# checking your own exposure) and the last few targets you looked up.
SHODAN_DIR = os.path.expanduser("~/.local/share/lookup")
HISTORY = os.path.join(SHODAN_DIR, "shodan-history")
HISTORY_MAX = 8


def public_ip():
    """This device's public (WAN) IP, as Shodan would index it, or None.

    A DNS query to a public resolver (OpenDNS), not a web call and not a scan.
    Sample mode returns a stand-in and asks nothing."""
    if FAKE:
        return _FAKE_EXPOSURE["ip"]
    out = _run("dig", ["+short", "myip.opendns.com", "@resolver1.opendns.com"],
               timeout=8)
    for line in (out or "").splitlines():
        ip = line.strip()
        try:
            if ipaddress.ip_address(ip).is_global:
                return ip
        except ValueError:
            continue
    return None


def history_targets():
    """The last few shodan targets, most-recent first. Sample in headless."""
    if FAKE:
        return ["198.51.100.23", "scanme.example.org"]
    out, seen = [], set()
    try:
        with open(HISTORY) as fh:
            for line in fh:
                t = line.strip()
                if t and t not in seen:
                    seen.add(t)
                    out.append(t)
    except OSError:
        return []
    return out[:HISTORY_MAX]


def remember_target(target):
    """Put `target` at the top of the shodan history (deduped, capped). Never
    writes in sample mode, and only remembers a valid target."""
    t = (target or "").strip()
    if FAKE or not valid_target(t):
        return
    items = [t] + [x for x in history_targets() if x != t]
    items = items[:HISTORY_MAX]
    try:
        os.makedirs(SHODAN_DIR, exist_ok=True)
        tmp = HISTORY + ".tmp"
        with open(tmp, "w") as fh:
            fh.write("\n".join(items) + "\n")
        os.replace(tmp, HISTORY)
    except OSError:
        pass


def shodan_candidates():
    """Rows for the shodan pick screen as [(label, target)]. The final row has
    target None: the UI turns it into the keyboard entry. Fetches the public IP,
    so call it off the UI thread."""
    rows = []
    pub = public_ip()
    if pub:
        rows.append(("my public ip", pub))
    for t in history_targets():
        if t != pub:
            rows.append(("recent", t))
    rows.append(("type an address", None))
    return rows


# ---------------------------------------------------------------- dispatch
def run(action, target=None):
    """Run one lookup and return its structured result."""
    if action == "my info":
        return my_info()
    if action == "dns":
        return dns(target)
    if action == "whois":
        return whois(target)
    if action == "trace":
        return trace(target)
    if action == "shodan":
        return exposure(target)
    return None


def raw(action, target=None):
    """The raw tool output behind a lookup, shown with `v`."""
    if action == "my info":
        if FAKE:
            return _FAKE_RAW["my info"]
        return "\n".join(["$ ip addr", _run("ip", ["-br", "addr"]),
                          "$ ip route", _run("ip", ["route"]),
                          "$ ss -tulnp", _run("ss", ["-tulnpH"])]).strip()
    if action == "dns":
        return raw_dns(target)
    if action == "whois":
        return raw_whois(target)
    if action == "trace":
        return raw_trace(target)
    if action == "shodan":
        return _FAKE_RAW["shodan"] if FAKE else (_LAST_RAW["shodan"] or "(no data)")
    return ""


def mode():
    return "sample" if FAKE else "real"
