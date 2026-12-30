#!/usr/bin/env python3
"""UI-free network lookups for the lookup app.

Replaces four terminal tools (my-ports, dns, whois, trace) whose output
overflowed the 40x9 terminal. main.py (screens) and cli.py (JSON CLI) both
import this module; it does no drawing.

Seven lookups:
  my info  this device's IP, gateway, DNS servers and the ports it is listening
           on. Needs no target.
  dns      resolve a name to its IP addresses.
  whois    a domain's registration: registrar, creation and expiry dates.
  trace    the hops a packet takes to a host.
  shodan   what Shodan's public scan data lists as exposed on an IP or host:
           open ports, services, CVEs, hostnames, tags. It asks Shodan, not the
           target, and never scans anything itself.
  subs     a public domain's subdomains as public sources (certificate logs,
           DNS records, search engines) list them. It asks those sources, not
           the domain, and refuses local names before anything is sent: they
           stay on this device.
  exploits published exploits for a product, version or CVE, from the copy of
           Exploit-DB on this device (searchsploit). Contacts nothing.

They run standard tools (`ip`, `ss`, `dig`/`getent`, `whois`, `traceroute`/
`tracepath`, `subfinder` from PATH or ~/.local/bin). A missing tool gives an
empty result instead of an error. Only the name or host you enter is contacted;
my info is local. shodan contacts only Shodan (the free InternetDB, or the full
API when SHODAN_KEY is saved); subs contacts only its public sources.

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

ACTIONS = ["my info", "dns", "whois", "trace", "subs", "exploits", "shodan"]
NEEDS_TARGET = {"dns", "whois", "trace", "subs", "exploits", "shodan"}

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
    "exploits": "Searches a copy of Exploit-DB on this device for published "
                "exploits. Type a product and version, such as apache 2.4.49, "
                "or a CVE number. Nothing is sent anywhere. A match means an "
                "exploit was published for something like it: check the version "
                "in the title against yours. No match does not mean safe.",
    "subs": "Lists the subdomains of a domain that public sources (certificate "
             "logs, DNS records, search engines) know about, such as mail. or "
             "dev. hosts. This asks those sources, not the domain's servers, "
             "and scans nothing. It takes a public domain only: local names "
             "stay on this device. Only look up domains you own or are "
             "authorized to assess.",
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


_TERM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/+-]{1,47}$")


def valid_input(action, s):
    """Can `action` run on what was typed? exploits takes words, the rest a host."""
    return bool(_TERM.match((s or "").strip())) if action == "exploits" else valid_target(s)


# Suffixes that name a private network or are reserved for local use (RFC 6761,
# 6762 and 8375, plus the usual home-LAN ones). A lookup that asks the internet
# refuses them: local names stay on this device, nothing about them goes out.
_LOCAL_SUFFIXES = ("local", "lan", "home", "home.arpa", "internal", "test", "example",
                   "invalid", "localhost", "onion")


def _local_suffixes():
    """The built-in list plus your own private suffixes (setting LOCAL_SUFFIXES,
    space or comma separated, e.g. the names your tailnet or homelab uses)."""
    extra = os.environ.get("CP0_LOCAL_SUFFIXES")
    if extra is None:
        try:
            import sys
            sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python"))
            import cp0conf
            extra = cp0conf.setting("LOCAL_SUFFIXES", "")
        except Exception:
            extra = ""
    mine = tuple(s.strip(" .").lower() for s in re.split(r"[\s,]+", extra or "") if s.strip(" ."))
    return _LOCAL_SUFFIXES + mine
_PUBLIC_SUFFIX = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})$")   # a TLD's shape
_DNS_LABEL = re.compile(r"^[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?$")


def public_domain(s):
    """A public domain name, lowercased and without its final dot: at least two
    labels under one that looks like a public suffix. ValueError for anything
    else: an IP address, a single-label name, a name under a local-use suffix
    (.local, .lan, .home.arpa, .internal, your LOCAL_SUFFIXES, ...), or a shape a domain
    cannot have. Local names stay on this device: refusing one here, before
    anything is sent, is the point."""
    t = (s or "").strip().lower().rstrip(".")
    # an IP literal, IPv4 or IPv6, before anything else (also 999.1.1.1 and such)
    if ":" in t or (t and t.replace(".", "").isdigit()):
        raise ValueError("an IP address is not a domain name; local names stay on this device "
                         "and nothing about them is sent to the internet")
    if not valid_target(t):
        raise ValueError("type a domain name, such as example.com")
    labels = t.split(".")
    if len(labels) < 2 or any(t == suf or t.endswith("." + suf) for suf in _local_suffixes()):
        raise ValueError("%s is a local or private name; local names stay on this device "
                         "and nothing about them is sent to the internet" % t)
    if len(t) > 253 or not all(_DNS_LABEL.match(lb) for lb in labels):
        raise ValueError("type a domain name, such as example.com")
    if not _PUBLIC_SUFFIX.match(labels[-1]):
        raise ValueError("%s has no public suffix; type a public domain such as example.com" % t)
    return t


# ---------------------------------------------------------------- tool runner
def _exe(tool):
    """How to run `tool`: its name when PATH has it, its full path when only
    ~/.local/bin has it (user-installed tools such as subfinder; a non-login
    shell's PATH can miss that folder), else None."""
    if shutil.which(tool):
        return tool
    p = os.path.join(os.path.expanduser("~/.local/bin"), tool)
    if os.path.isfile(p) and os.access(p, os.X_OK):
        return p
    return None


def have(tool):
    return FAKE or _exe(tool) is not None or shutil.which("gh0st") is not None


def _argv(tool, args):
    exe = _exe(tool)
    if exe:
        return [exe] + args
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


def _run_rc(argv, timeout):
    """Run one argv list: (rc, stdout, stderr); never raises. rc 124 = timed out,
    126 = it could not start."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError:
        return 126, "", "could not start"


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
    "subs": "www.example.com\nmail.example.com\ndev.example.com",
}
# The sample subdomains: these labels in front of whatever public domain was
# asked for, so the shape holds for any name.
_FAKE_SUBS = ["dev", "mail", "www"]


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

_LAST_RAW = {"shodan": "", "subs": "", "exploits": ""}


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


# ---------------------------------------------------------------- subdomains
SUBFINDER_TIMEOUT = 60      # measured 18 s on the device; the cap is a backstop
SUBS_MAX = 200               # names kept: the screen and the CLI stay small


def parse_subs(text, domain):
    """subfinder -silent output (one name per line) -> the names under `domain`,
    sorted, unique, at most SUBS_MAX. Blank lines, lines that are not names and
    names outside the domain are dropped."""
    dom = "." + (domain or "").lower().rstrip(".")
    seen = set()
    for raw in (text or "").splitlines():
        name = raw.strip().lower().rstrip(".")
        if name.endswith(dom) and valid_target(name):
            seen.add(name)
    return sorted(seen)[:SUBS_MAX]


def subfinder_args(domain):
    """subfinder's flags for one passive search on `domain`: public sources
    only, no brute force (-nW) and no extra sources (-all)."""
    return ["-d", domain, "-silent", "-nc", "-timeout", "15", "-max-time", "1", "-t", "3"]


def subfinder_argv(domain):
    """argv for one subfinder run, or None when subfinder is nowhere to run
    (see _argv: PATH or ~/.local/bin, else the Kali container)."""
    return _argv("subfinder", subfinder_args(domain))


def subs(domain):
    """The subdomains of a public domain as public sources list them, found by
    subfinder (passive: it asks certificate logs, DNS records and search
    engines, never the domain's own servers) -> {domain, subdomains, count,
    error}. `subdomains` is sorted, unique and at most SUBS_MAX names; none
    found is not an error. `error` is set only when the search could not run
    (subfinder missing, timed out or failed). ValueError, before anything is
    sent, for a name that is not a public domain: local names stay on this
    device. FAKE -> a sample for any public domain, nothing asked."""
    dom = public_domain(domain)
    out = {"domain": dom, "subdomains": [], "count": 0, "error": None}
    if FAKE:
        out["subdomains"] = [lb + "." + dom for lb in _FAKE_SUBS]
        _LAST_RAW["subs"] = "\n".join(out["subdomains"])
    else:
        argv = subfinder_argv(dom)
        if argv is None:
            out["error"] = "subfinder not found"
            return out
        rc, so, se = _run_rc(argv, SUBFINDER_TIMEOUT)
        _LAST_RAW["subs"] = so[:4000]
        out["subdomains"] = parse_subs(so, dom)
        if rc == 124:
            out["error"] = "subfinder timed out after %d s" % SUBFINDER_TIMEOUT
        elif rc == 126:
            out["error"] = "subfinder not found"
        elif rc != 0 and not out["subdomains"]:
            last = (se.strip().splitlines() or [""])[-1][:120]
            out["error"] = "subfinder exit %d%s" % (rc, ": " + last if last else "")
    out["count"] = len(out["subdomains"])
    return out


# ---------------------------------------------------------------- exploits
EXPLOITS_TIMEOUT = 60       # about 6 s on the device
EXPLOITS_MAX = 60
_FAKE_EXPLOITS = [{"Title": "Example Server 1.18 - Sample Entry", "EDB-ID": "00001",
                   "Date_Published": "2021-01-01", "Type": "remote", "Platform": "linux",
                   "Verified": "1", "Codes": "CVE-2021-0001", "Path": "/opt/exploitdb/sample.py"}]


def exploits_args(term):
    """searchsploit's flags for one search. A CVE number has its own flag."""
    m = re.fullmatch(r"(?i)cve-(\d{4}-\d{4,})", term)
    return ["-j", "--cve", m.group(1)] if m else ["-j"] + term.split()


def parse_exploits(text):
    """searchsploit -j -> [{title, id, date, type, platform, verified, codes, path}],
    newest first, at most EXPLOITS_MAX. ValueError when it is not its report."""
    try:
        rows = json.loads(text, strict=False)["RESULTS_EXPLOIT"]
        out = [{"title": r["Title"], "id": r.get("EDB-ID", ""), "date": r.get("Date_Published", ""),
                "type": r.get("Type", ""), "platform": r.get("Platform", ""),
                "verified": r.get("Verified") == "1",
                "codes": [c for c in r.get("Codes", "").split(";") if c.startswith("CVE-")],
                "path": r.get("Path", "")} for r in rows]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("searchsploit gave no readable answer") from None
    out.sort(key=lambda r: r["date"], reverse=True)
    return out[:EXPLOITS_MAX]


def exploits(term):
    """Published exploits matching `term` -> {term, results, count, error}. Reads
    the local database only."""
    term = " ".join((term or "").split())
    out = {"term": term, "results": [], "count": 0, "error": None}
    if not valid_input("exploits", term):
        raise ValueError("type a product and version, or a CVE number")
    if FAKE:
        so = json.dumps({"RESULTS_EXPLOIT": _FAKE_EXPLOITS})
    else:
        argv = _argv("searchsploit", exploits_args(term))
        rc, so, _se = _run_rc(argv, EXPLOITS_TIMEOUT) if argv else (126, "", "")
        if rc in (124, 126):
            out["error"] = "searchsploit timed out" if rc == 124 else "searchsploit not found"
            return out
    _LAST_RAW["exploits"] = so[:4000]
    try:
        out["results"] = parse_exploits(so)
    except ValueError as e:
        out["error"] = str(e)
    out["count"] = len(out["results"])
    return out


def exploit_items(data):
    """[(line, note)] for the result screen; enter shows the note."""
    out = [("%s: %d found" % (data["term"], data["count"]), None)]
    if data["error"]:
        out.append(("error  " + data["error"], None))
    for r in data["results"]:
        out.append((r["title"], "%s\n\npublished %s · %s · %s%s\n%s\n\nThe code is on this device:\n%s" % (
            r["title"], r["date"] or "?", r["type"], r["platform"],
            " · tested by Exploit-DB" if r["verified"] else "",
            ", ".join(r["codes"]) or "no CVE listed", r["path"])))
    return out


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
    if action == "subs":
        return subs(target)
    if action == "exploits":
        return exploits(target)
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
    if action == "exploits":
        return _LAST_RAW["exploits"] or "(no data)"
    if action == "subs":
        return _LAST_RAW["subs"] or (_FAKE_RAW["subs"] if FAKE else "(no data)")
    return ""


def mode():
    return "sample" if FAKE else "real"
