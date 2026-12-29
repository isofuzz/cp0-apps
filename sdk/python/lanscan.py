"""lanscan.py -- the shared, fast way to look at the LAN this device is on.

Pure helpers (no screen, no FAKE gate: callers decide when to run for real).
Used by lanwatch (census + report) and scan (discovery), so every app gets
the same vendor names and the same dedupe.

    import lanscan
    net = lanscan.local_net()                 # iface, ip, cidr, gw, ssid
    hosts = lanscan.parse_arpscan(text)       # [{ip, mac, vendor}], deduped
    names = lanscan.nbt_names(net["cidr"])    # {ip: NetBIOS name}, ~7 s for a /24
    ports = lanscan.port_check([gw, ...])     # {ip: [(port, service)]}, top 100

Learned on the device (2026-12-22, the old `sitrep` script):

  * arp-scan drops root after opening the socket, and then can't read its
    vendor files when started from a 0700 home dir: every vendor comes out
    "(Unknown)". Run it with cwd=/tmp and point it at the files explicitly
    (ARPSCAN_ARGS). `-q` also suppresses vendors, so never pass it.
  * --retry makes the same ip+mac answer twice; dedupe on (ip, mac). Two MACs
    answering for ONE ip are kept: that is what ARP spoofing looks like.
  * A locally-administered MAC with no vendor is a phone/laptop using a
    randomised address: say "private MAC", not "unknown".
  * Port-check only a few hosts (router, newcomers) with a short host timeout;
    a whole-subnet nmap takes minutes on this CPU.
"""
import ipaddress
import os
import re
import shutil
import subprocess

OUI = "/usr/share/arp-scan/ieee-oui.txt"
MACS = "/usr/share/arp-scan/mac-vendor.txt"

# Ports worth a sentence when a router or a new device has them open.
RISKY = {21: "ftp", 23: "telnet", 445: "smb", 3389: "rdp", 5900: "vnc", 7547: "tr-069",
         8080: "web admin", 8443: "web admin", 1900: "upnp", 2323: "telnet"}

_IPV4 = r"\d{1,3}(?:\.\d{1,3}){3}"
_ARP_RE = re.compile(r"^(%s)\s+([0-9a-fA-F:]{17})\s*(.*)$" % _IPV4)
_DUP_RE = re.compile(r"\s*\(DUP:\s*\d+\)\s*$")
_CORP_RE = re.compile(r"[,]?\s*\b(co\.?|ltd\.?|inc\.?|incorporated|corp(oration)?\.?|llc|limited|gmbh|"
                      r"technolog(y|ies)|electronics|communications?)\b\.?", re.I)


def arpscan_args(iface=None, retry=2):
    """arp-scan arguments (no 'arp-scan', no sudo) for the local net, with the
    vendor files named explicitly. Run the command with cwd='/tmp'."""
    a = ["--localnet", "-x", "--retry=%d" % retry]
    if iface:
        a += ["-I", iface]
    if os.path.exists(OUI):
        a.append("--ouifile=" + OUI)
    if os.path.exists(MACS):
        a.append("--macfile=" + MACS)
    return a


def private_mac(mac):
    """True for a locally-administered (randomised) MAC."""
    try:
        return bool(int(mac.split(":")[0], 16) & 2)
    except (ValueError, IndexError, AttributeError):
        return False


def short_vendor(v):
    """'Raspberry Pi (Trading) Ltd' -> 'Raspberry Pi (Trading)', 24 chars max."""
    v = _CORP_RE.sub("", v or "")
    v = re.sub(r"\s+", " ", v).strip(" ,.")
    return v[:24] or "unknown"


def vendor_of(raw, mac):
    v = _DUP_RE.sub("", raw or "").strip()
    if not v or v.startswith("(Unknown"):
        return "private MAC" if private_mac(mac) else "unknown"
    return short_vendor(v)


def parse_arpscan(text):
    """arp-scan rows -> [{ip, mac, vendor}], one per (ip, mac), in answer order.
    Banner and footer lines are skipped."""
    hosts, seen = [], set()
    for raw in (text or "").splitlines():
        m = _ARP_RE.match(raw.strip())
        if not m:
            continue
        ip, mac = m.group(1), m.group(2).lower()
        if (ip, mac) in seen:
            continue
        seen.add((ip, mac))
        hosts.append({"ip": ip, "mac": mac, "vendor": vendor_of(m.group(3), mac)})
    return hosts


def parse_nbtscan(text):
    """`nbtscan -q` rows -> {ip: name}."""
    out = {}
    for ln in (text or "").splitlines():
        p = ln.split()
        if len(p) >= 2 and re.match(r"^%s$" % _IPV4, p[0]) and p[1] not in ("<unknown>",):
            out[p[0]] = p[1]
    return out


def parse_nmap_grep(text):
    """nmap -oG rows -> {ip: [(port, service)]} (open TCP ports only). A host that
    was scanned but has nothing open maps to []."""
    out = {}
    for ln in (text or "").splitlines():
        m = re.match(r"^Host: (\S+).*?Ports: (.*)$", ln)
        if not m:
            continue
        found = []
        for p in m.group(2).split(","):
            f = p.strip().split("/")
            if len(f) > 4 and f[1] == "open":
                try:
                    found.append((int(f[0]), f[4] or "?"))
                except ValueError:
                    pass
        out[m.group(1)] = found
    return out


def run(argv, timeout=30, sudo=False):
    """stdout of argv ('' on any failure). cwd is /tmp (see arp-scan above)."""
    if not argv or not shutil.which(argv[0]):
        return ""
    if sudo and os.geteuid() != 0:
        argv = ["sudo", "-n"] + list(argv)
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd="/tmp")
        return r.stdout
    except (subprocess.TimeoutExpired, OSError):
        return ""


def local_net():
    """{iface, ip, cidr, gw, ssid} of the default route (values None if offline)."""
    out = {"iface": None, "ip": None, "cidr": None, "gw": None, "ssid": None}
    m = re.search(r"default via (\S+) dev (\S+)", run(["ip", "-4", "route", "show", "default"], 5))
    if not m:
        return out
    out["gw"], out["iface"] = m.group(1), m.group(2)
    a = re.search(r"inet (\S+)", run(["ip", "-4", "-o", "addr", "show", "dev", out["iface"]], 5))
    if a:
        out["ip"] = a.group(1).split("/")[0]
        out["cidr"] = str(ipaddress.ip_interface(a.group(1)).network)
    if out["iface"].startswith("wl"):
        out["ssid"] = run(["iwgetid", "-r"], 3).strip() or None
    return out


def nbt_names(cidr, timeout=12):
    """NetBIOS names (Windows, Macs with sharing, printers, NAS): {ip: name}."""
    if not cidr:
        return {}
    return parse_nbtscan(run(["nbtscan", "-q", "-t", "800", cidr], timeout))


def port_check(ips, top=100, host_timeout="25s", timeout=60):
    """{ip: [(port, service)]} for a FEW hosts, top ports: a SYN scan through
    sudo -n, or a TCP connect scan as this user when sudo isn't allowed (an
    empty answer is then never mistaken for "nothing open")."""
    ips = [ip for ip in ips if ip]
    if not ips:
        return {}
    args = ["-Pn", "-n", "-T4", "--top-ports", str(top), "--host-timeout", host_timeout,
            "-oG", "-"] + ips
    out = run(["nmap", "-sS"] + args, timeout, sudo=True)
    if "# Nmap done" not in out:
        out = run(["nmap", "-sT"] + args, timeout)
    return parse_nmap_grep(out)


def risky(found):
    """[(port, name)] of the RISKY ports in a port_check() list."""
    return [(p, RISKY[p]) for p, _ in found or [] if p in RISKY]
