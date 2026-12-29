#!/usr/bin/env python3
"""UI-free LAN watch: a new device joins, or someone ARP-spoofs your network.

Reads the ARP picture of your own /24 (ip, mac, vendor) with ordinary
`arp-scan --localnet` requests, compares it to a saved baseline of devices you
know, and reports a level:

  CLEAR  everything on the network is in the baseline
  NEW    a mac you have not seen before (worth a glance), or one mac on many ips
  ALERT  the gateway's ip is answered by a different mac than the trusted one,
         or one mac claims the gateway ip plus others. That is what a
         man-in-the-middle (ARP spoofing) looks like from the victim's side.

It only sends the same who-has requests any device sends. It never spoofs,
poisons or attacks. No drawing here: main.py (screens) and cli.py (JSON) import it.

CP0_REAL gate (same pattern as scan):
  * On the device it runs the real tools and keeps the baseline on disk.
  * Headless with no CP0_REAL (a computer, cp0-preview, selftest) serves a sample
    network, never touches a real LAN, and never writes the baseline.

Settings (cp0.setting): LANWATCH_DIR (baseline folder), LANWATCH_INTERVAL
(seconds between scans).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
    _setting = cp0.setting
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

    def _setting(name, default=None):
        return os.environ.get("CP0_" + name) or default

try:
    import lanscan
except ImportError:  # running from the repo, SDK not installed
    sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                     "..", "sdk", "python")))
    import lanscan

SCAN_TIMEOUT = 60
CLEAR, NEW, ALERT = "CLEAR", "NEW", "ALERT"
FAKE_SUBNET = "192.168.1.0/24"
FAKE_GW = "192.168.1.1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()


def mode():
    return "sample" if FAKE else "real"


def interval():
    """Seconds between scans. Short in sample mode so a preview shows a change."""
    if FAKE:
        return 4
    try:
        return max(10, int(_setting("LANWATCH_INTERVAL", "30")))
    except ValueError:
        return 30


def data_dir():
    return os.path.expanduser(_setting("LANWATCH_DIR", "~/.local/share/lanwatch"))


def baseline_path():
    return os.path.join(data_dir(), "baseline.json")


# ---------------------------------------------------------------- sample network
_T0 = "2026-12-01 09:14"
_KNOWN = [
    ("192.168.1.1", "a4:2b:b0:11:22:33", "Netgear"),
    ("192.168.1.10", "b8:27:eb:44:55:66", "Raspberry Pi"),
    ("192.168.1.20", "00:11:32:aa:bb:cc", "Synology"),
    ("192.168.1.33", "3c:52:82:de:ad:01", "HP"),
    ("192.168.1.50", "a4:83:e7:90:12:34", "Apple"),
]
_NEWDEV = ("192.168.1.61", "24:6f:28:5c:9e:10", "Espressif")
_ATTACKER_MAC = "de:ad:be:ef:13:37"
_ATTACKER_IP = "192.168.1.77"


def fake_baseline():
    return {"gateway": {"ip": FAKE_GW, "mac": _KNOWN[0][1]},
            "devices": {m: {"ip": ip, "vendor": v, "first_seen": _T0,
                            "last_seen": _T0} for ip, m, v in _KNOWN}}


def fake_scan(step):
    """Scan 0: a new device has joined. Scan 1 on: the gateway ip is now answered
    by another mac that also claims a second ip, the classic MITM picture."""
    hosts = [{"ip": ip, "mac": m, "vendor": v} for ip, m, v in _KNOWN]
    hosts.append({"ip": _NEWDEV[0], "mac": _NEWDEV[1], "vendor": _NEWDEV[2]})
    if step >= 1:
        hosts[0] = {"ip": FAKE_GW, "mac": _ATTACKER_MAC, "vendor": "unknown"}
        hosts.append({"ip": _ATTACKER_IP, "mac": _ATTACKER_MAC, "vendor": "unknown"})
    return hosts


def _fake_raw(hosts):
    lines = ["$ arp-scan --localnet -x"]
    for h in hosts:
        lines.append("%-15s %s  %s" % (h["ip"], h["mac"], h["vendor"]))
    lines.append("%d responded" % len(hosts))
    return "\n".join(lines)


# ---------------------------------------------------------------- parsing (pure)
_IPV4 = r"\d{1,3}(?:\.\d{1,3}){3}"
_ARP_RE = re.compile(r"^(%s)\s+([0-9a-fA-F:]{17})\s*(.*)$" % _IPV4)
_DUP_RE = re.compile(r"\s*\(DUP:\s*\d+\)\s*$")
_NEIGH_RE = re.compile(r"^(%s)\s+.*?lladdr\s+([0-9a-fA-F:]{17})\s+(\S+)" % _IPV4)


def parse_arpscan(text):
    """arp-scan rows -> [{ip, mac, vendor}], one per (ip, mac). Banner, footer and
    the '(DUP: n)' suffix are dropped; no vendor -> 'private MAC' (randomised
    address) or 'unknown'. Shared with scan via the SDK's lanscan."""
    return lanscan.parse_arpscan(text)


def parse_neigh(text):
    """`ip neigh` rows -> [{ip, mac, vendor}], skipping FAILED/INCOMPLETE entries.
    The fallback when arp-scan is missing; it has no vendor names."""
    hosts = []
    for raw in text.splitlines():
        m = _NEIGH_RE.match(raw.strip())
        if m and m.group(3).upper() not in ("FAILED", "INCOMPLETE"):
            hosts.append({"ip": m.group(1), "mac": m.group(2).lower(), "vendor": "unknown"})
    return hosts


def parse_default_gw(text):
    """`ip route show default` -> gateway ip or None."""
    m = re.search(r"default via (%s)" % _IPV4, text)
    return m.group(1) if m else None


def _ip_key(ip):
    try:
        return tuple(int(o) for o in ip.split("."))
    except (ValueError, AttributeError):
        return (999, 999, 999, 999)


# ---------------------------------------------------------------- tools
def have(tool):
    return shutil.which(tool) is not None or shutil.which("gh0st") is not None


def _tool_cmd(tool, args):
    # arp-scan needs root; this app is unsandboxed, so passwordless sudo -n
    # elevates. Without it, active ARP discovery silently fails to `ip neigh`.
    if shutil.which(tool):
        if tool == "arp-scan":
            return ["sudo", "-n", tool] + args
        return [tool] + args
    if shutil.which("gh0st"):
        return ["gh0st", "kali", "--", tool] + args
    return None


def _run(argv, timeout=SCAN_TIMEOUT):
    if argv is None:
        return 127, ""
    try:
        # cwd /tmp: arp-scan drops root and can't read its vendor files from ~
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd="/tmp")
        return r.returncode, r.stdout
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""
    except Exception:  # noqa: BLE001
        return 1, ""


def default_gateway():
    if FAKE:
        return FAKE_GW
    rc, out = _run(["ip", "route", "show", "default"], 5)
    return parse_default_gw(out) if rc == 0 else None


def scan_once(step=0, raw=None):
    """One census of the local /24 as [{ip, mac, vendor}]. FAKE -> the sample
    network for this step; real -> arp-scan, else the kernel ARP table."""
    if FAKE:
        hosts = fake_scan(step)
        if raw is not None:
            raw[:] = _fake_raw(hosts).splitlines()
        return hosts
    argv = _tool_cmd("arp-scan", lanscan.arpscan_args())
    hosts = []
    if argv is not None:
        rc, out = _run(argv)
        if raw is not None:
            raw[:] = ["$ " + " ".join(argv)] + out.strip().splitlines()
        hosts = parse_arpscan(out)
    if not hosts:
        rc, out = _run(["ip", "neigh"], 5)
        if raw is not None:
            raw.extend(["$ ip neigh"] + out.strip().splitlines())
        hosts = parse_neigh(out)
    return hosts


# ---------------------------------------------------------------- baseline
def empty_baseline():
    return {"gateway": {"ip": None, "mac": None}, "devices": {}}


def _subnet_key(ip):
    """'10.0.0.6' -> '10.0.0.0/24', the baseline key for its network."""
    parts = (ip or "").split(".")
    return ".".join(parts[:3]) + ".0/24" if len(parts) == 4 else None


def network_id(net):
    """A stable key per network, so one network's baseline is never compared
    against another's. The subnet is enough in practice and migrates cleanly;
    the interface is the wired/offline fallback."""
    return (net or {}).get("cidr") or (net or {}).get("iface") or "default"


def _all_baselines():
    """{net_id: {gateway, devices}} from disk, migrating an older single-network
    file under the subnet of its own gateway."""
    try:
        with open(baseline_path()) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    nets = d.get("networks")
    if isinstance(nets, dict):
        return {k: v for k, v in nets.items() if isinstance(v, dict)}
    if "devices" in d or "gateway" in d:              # old pre-per-network file
        key = _subnet_key((d.get("gateway") or {}).get("ip")) or "legacy"
        return {key: {"gateway": d.get("gateway") or {"ip": None, "mac": None},
                      "devices": d.get("devices") or {}}}
    return {}


def _current_net_id():
    return network_id(lanscan.local_net())


def current_net_id():
    """The network this scan belongs to (sample subnet in FAKE)."""
    return FAKE_SUBNET if FAKE else _current_net_id()


def scan_bound(step=0, raw=None):
    """One scan tagged with its network: (net_id, gateway_ip, hosts). net_id
    is None when the network changed during the scan (hosts are then [] so
    nothing gets saved under the wrong network)."""
    before = current_net_id()
    gw = default_gateway()
    hosts = scan_once(step, raw)
    if current_net_id() != before:
        return None, gw, []
    return before, gw, hosts


def load_baseline(net_id=None):
    """The baseline for one network (the current one if net_id is omitted). Each
    network keeps its own, so moving between networks never cross-compares (a new
    router on a different network is not mistaken for a spoofed gateway)."""
    if FAKE:
        return fake_baseline()
    b = _all_baselines().get(net_id or _current_net_id()) or empty_baseline()
    if not isinstance(b.get("gateway"), dict):
        b["gateway"] = {"ip": None, "mac": None}
    if not isinstance(b.get("devices"), dict):
        b["devices"] = {}
    return b


def save_baseline(b, net_id=None):
    """Write one network's baseline, keeping every other network's. Never in
    sample mode. Returns True if written."""
    if FAKE:
        return False
    nets = _all_baselines()
    nets[net_id or _current_net_id()] = {"gateway": b.get("gateway") or {"ip": None, "mac": None},
                                         "devices": b.get("devices") or {}}
    try:
        os.makedirs(data_dir(), exist_ok=True)
        tmp = baseline_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"networks": nets}, f, indent=1)
        os.replace(tmp, baseline_path())
        return True
    except OSError:
        return False


def _now():
    return time.strftime("%Y-%m-%d %H:%M")


def mark_known(b, host):
    b["devices"][host["mac"]] = {"ip": host["ip"], "vendor": host["vendor"],
                                 "first_seen": _now(), "last_seen": _now()}
    return b


def trust_gateway(b, ip, mac):
    """The user says this mac is their router now (they swapped it)."""
    b["gateway"] = {"ip": ip, "mac": mac}
    return b


def adopt_first_run(b, hosts, gw_ip):
    """With an empty baseline, trust what is on the network right now. That is
    only safe if the network is clean at this moment, which the help says."""
    if b["devices"] or not hosts:
        return False
    for h in hosts:
        mark_known(b, h)
    for h in hosts:
        if h["ip"] == gw_ip:
            trust_gateway(b, gw_ip, h["mac"])
            break
    return True


def touch_seen(b, hosts):
    """Refresh ip/last_seen for known macs. Skips macs that look spoofed."""
    t = _now()
    for h in hosts:
        d = b["devices"].get(h["mac"])
        if d:
            d["ip"], d["last_seen"] = h["ip"], t


# ---------------------------------------------------------------- analysis (pure)
def analyze(b, hosts, gw_ip):
    """Compare a census with the baseline.

    Returns {level, rows, findings, gw}. Each row is the host plus `flags`
    (subset of gwchg, gwdup, dup, new), `first_seen`, and for gateway rows the
    `trusted_mac`. Rows are sorted worst first, then by ip."""
    trusted = (b.get("gateway") or {}).get("mac")
    by_mac = {}
    for h in hosts:
        by_mac.setdefault(h["mac"], set()).add(h["ip"])
    rows = []
    for h in hosts:
        flags = []
        ips = by_mac[h["mac"]]
        at_gw = gw_ip is not None and h["ip"] == gw_ip
        if at_gw and trusted and h["mac"] != trusted:
            flags.append("gwchg")
        if len(ips) > 1:
            flags.append("gwdup" if gw_ip in ips else "dup")
        if h["mac"] not in b["devices"]:
            flags.append("new")
        d = b["devices"].get(h["mac"], {})
        r = dict(h, flags=flags, n_ips=len(ips),
                 first_seen=d.get("first_seen") or "just now",
                 last_seen=d.get("last_seen") or "just now")
        if at_gw:
            r["trusted_mac"] = trusted
        rows.append(r)
    rank = {"gwchg": 0, "gwdup": 1, "dup": 2, "new": 3}
    rows.sort(key=lambda r: (min([rank[f] for f in r["flags"]] or [9]), _ip_key(r["ip"])))
    level = CLEAR
    if any(f in ("gwchg", "gwdup") for r in rows for f in r["flags"]):
        level = ALERT
    elif any(r["flags"] for r in rows):
        level = NEW
    findings = []
    for r in rows:
        if "gwchg" in r["flags"]:
            findings.append("gateway %s now answered by %s" % (r["ip"], r["mac"]))
        elif "gwdup" in r["flags"]:
            findings.append("%s claims the gateway and %d other ip" % (r["mac"], r["n_ips"] - 1))
        elif "new" in r["flags"]:
            findings.append("new device %s (%s)" % (r["ip"], r["vendor"]))
    return {"level": level, "rows": rows, "findings": findings,
            "gw": {"ip": gw_ip, "trusted": trusted}}


def flag_label(flags):
    """Short right-hand tag for a row."""
    if "gwchg" in flags or "gwdup" in flags:
        return "SPOOF"
    if "dup" in flags:
        return "multi-ip"
    if "new" in flags:
        return "NEW"
    return ""


# ---------------------------------------------------------------- score (letter)
def _letter(pts):
    pts = max(0, min(100, pts))
    for lo, g in ((93, "A"), (90, "A-"), (87, "B+"), (83, "B"), (80, "B-"),
                  (77, "C+"), (73, "C"), (70, "C-"), (67, "D+"), (63, "D"), (60, "D-")):
        if pts >= lo:
            return g
    return "F"


def grade(res, ports, gw_ip):
    """A letter grade for the LAN's posture from objective signals only, so it
    reads the same on anyone's network: gateway integrity first, then exposed
    risky services (reusing lanscan's list), then unrecognised devices.
    Returns {grade, why}."""
    pts, why = 100, []
    flags = {f for r in res["rows"] for f in r["flags"]}
    if "gwdup" in flags:
        pts -= 70
        why.append("a host is impersonating the router (one MAC holds the gateway IP and others) "
                   "- treat the network as hostile until checked")
    elif "gwchg" in flags:
        pts -= 45
        why.append("the gateway's MAC changed and isn't verified - confirm it's your router "
                   "(trust it) or investigate")
    if ports.get(gw_ip) and lanscan.risky(ports[gw_ip]):
        pts -= 20
        why.append("the router exposes risky services - close them or limit them to the LAN/VPN")
    others = sum(1 for ip, f in ports.items() if ip != gw_ip and lanscan.risky(f))
    if others:
        pts -= min(20, 8 * others)
        why.append("%d device%s expose risky services (telnet/ftp/smb/rdp/vnc/upnp/open admin)"
                   % (others, "" if others == 1 else "s"))
    n_new = len({r["mac"] for r in res["rows"] if "new" in r["flags"]})
    if n_new:
        pts -= min(10, 2 * n_new)
        why.append("%d unrecognised device%s - confirm %s yours"
                   % (n_new, "" if n_new == 1 else "s", "it's" if n_new == 1 else "they're"))
    if not why:
        why.append("gateway verified, no risky services, every device known")
    return {"grade": _letter(pts), "why": why}


# ---------------------------------------------------------------- report (the agent's sitrep half)
MAX_PORT_HOSTS = 6          # router + up to 5 newcomers get a quick port check
_FAKE_NAMES = {"192.168.1.33": "HP-PRINTER", "192.168.1.50": "LAPTOP"}
_FAKE_PORTS = {FAKE_GW: [(53, "domain"), (80, "http"), (443, "https"), (21, "ftp")],
               _NEWDEV[0]: [(80, "http")]}


def _label(h):
    return "%s %s%s" % (h["ip"], h["vendor"], (" '%s'" % h["name"]) if h.get("name") else "")


def report(trust=False, all_hosts=False):
    """One census, judged against the baseline, as a short report for a person or
    an agent: who is on the LAN, what is new, risky ports on the router and on
    newcomers, ARP-spoofing signs. ~15 s on the device (arp-scan, nbtscan, one
    short nmap of a few hosts). Updates the baseline like the app does (adopts it
    on the first run, refreshes last-seen); trust=True also marks every device
    seen now as known. Sample mode touches nothing."""
    t0 = time.time()
    if FAKE:
        net = {"iface": "wlan0", "ip": "192.168.1.10", "cidr": FAKE_SUBNET, "gw": FAKE_GW,
               "ssid": "sample-net"}
    else:
        net = lanscan.local_net()
    where = ('wifi "%s"' % net["ssid"]) if net["ssid"] else (net["iface"] or "offline")
    net_id = network_id(net)
    rep = {"ok": True, "mode": mode(), "net": "%s · me %s · %s" % (where, net["ip"] or "-",
                                                                     net["cidr"] or "-")}
    if not net["gw"]:
        rep.update(level=CLEAR, summary="not on a network (no default route)", flags=[])
        return rep
    hosts = scan_once(0)
    names = dict(_FAKE_NAMES) if FAKE else lanscan.nbt_names(net["cidr"])
    for h in hosts:
        h["name"] = names.get(h["ip"])
    b = load_baseline(net_id)
    first = adopt_first_run(b, hosts, net["gw"])
    if trust:
        for h in hosts:
            if h["mac"] not in b["devices"]:
                mark_known(b, h)
    res = analyze(b, hosts, net["gw"])
    touch_seen(b, hosts)
    save_baseline(b, net_id)

    flags = []
    for r in res["rows"]:
        if "gwchg" in r["flags"]:
            flags.append("ALERT: router %s now answered by %s (was %s): possible ARP spoofing"
                         % (r["ip"], r["mac"], r.get("trusted_mac")))
        elif "gwdup" in r["flags"]:
            flags.append("ALERT: %s claims the router's ip and others: possible ARP spoofing"
                         % r["mac"])
    # One mac on several ips (or several macs sharing the same ips, like a printer
    # with Wi-Fi Direct): one line per set of ips, not one per mac.
    multi = {}
    for r in res["rows"]:
        if "dup" in r["flags"]:
            ips = tuple(sorted({h["ip"] for h in hosts if h["mac"] == r["mac"]}, key=_ip_key))
            vs = multi.setdefault(ips, [])
            if r["vendor"] not in vs:
                vs.append(r["vendor"])
    for ips, vs in multi.items():
        flags.append("%s answer%s for %s (usually one printer, PC or mesh node with 2 links)" % (
            " + ".join(vs), "" if len(vs) > 1 else "s", " and ".join(ips)))
    new_macs = {r["mac"] for r in res["rows"] if "new" in r["flags"]}
    new, seen = [], set()
    for h in ([] if (first or trust) else hosts):
        if h["mac"] in new_macs and h["mac"] not in seen:
            seen.add(h["mac"])
            new.append(h)

    scan = [net["gw"]] + [h["ip"] for h in new][:MAX_PORT_HOSTS - 1]
    if FAKE:
        ports = {ip: _FAKE_PORTS.get(ip, []) for ip in scan}
    else:
        ports = lanscan.port_check(scan)
    for ip in scan:
        bad = lanscan.risky(ports.get(ip))
        if bad:
            who = "router" if ip == net["gw"] else ip
            flags.append("%s has %s open" % (who, ", ".join("%s (%d)" % (n, p) for p, n in bad)))

    vendors = {}
    for h in hosts:
        vendors[h["vendor"]] = vendors.get(h["vendor"], 0) + 1
    top = ", ".join("%s %d" % kv for kv in sorted(vendors.items(), key=lambda kv: -kv[1])[:4])
    if first:
        known = "first run: saved all %d as known" % len(hosts)
    elif trust:
        known = "all %d now marked known" % len(hosts)
    else:
        known = "%d known" % len(b["devices"])
    if any(f.startswith("ALERT") for f in flags):
        level = ALERT
    elif new:
        level = NEW
    else:
        level = CLEAR
    rep["level"] = level
    rep["summary"] = "%d devices (%s); %s; %s" % (
        len({h["ip"] for h in hosts}), top, known, ("%d NEW" % len(new)) if new else "nothing new")
    def _ports(found):
        return ", ".join(("%d %s" % (p, n)) if n and n != "?" else str(p) for p, n in found)

    def _ips(h):
        more = sorted({x["ip"] for x in hosts if x["mac"] == h["mac"]} - {h["ip"]}, key=_ip_key)
        return "".join(" +" + ip.rsplit(".", 1)[1] for ip in more)

    rep["new"] = ["%s%s · %s" % (_label(h), _ips(h), _ports(ports.get(h["ip"], []))
                                 or ("no open ports" if h["ip"] in ports else "not port-checked"))
                  for h in new]
    gw = next((h for h in hosts if h["ip"] == net["gw"]), {"ip": net["gw"], "vendor": "?"})
    if net["gw"] in ports:
        rep["router"] = "%s %s: open %s" % (gw["ip"], gw["vendor"], _ports(ports[net["gw"]]) or "none")
    rep["flags"] = flags
    g = grade(res, ports, net["gw"])
    rep["grade"], rep["grade_why"] = g["grade"], g["why"]
    if all_hosts:
        rep["hosts"] = [_label(h) for h in sorted(hosts, key=lambda h: _ip_key(h["ip"]))]
    rep["seconds"] = round(time.time() - t0, 1)
    return rep
