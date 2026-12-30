#!/usr/bin/env python3
"""scan headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/scan/scan.py (discovery and port scan). scan.py
is imported, never modified, and the GUI (main.py) is not run. Prints one JSON
object per run and exits non-zero on failure.

    cp0-lanscan state      # mode (real|sample), the subnet we'd scan, tool availability
    cp0-lanscan scan       # full scan: ranked [{ip,mac,vendor,open:[{port,service}]}]
    cp0-lanscan ports <ip or host> [--top 100|1000|full]
                           # one host's open ports (naabu), as {host, ports:[{port,protocol,tls}],
                           # count}. --top full tries all 65535 ports (about 7 minutes): run it as
                           # `cp0-tool --timeout 360 lanscan ports <host> --top full`
    cp0-lanscan selftest   # headless assertions on parsing, fake shape and flow

CP0_HEADLESS=1 and CP0_REAL=1 are forced so on the device it drives the real
nettools (arp-scan / nmap, directly or via `gh0st kali`). With no tools and no
LAN it falls back to the sample census, so `scan`, `ports` and `selftest` still
emit valid JSON. Only scan networks you own or are allowed to test. `ports`,
like `scan`, is a plain read of one host you name: it changes nothing there.
"""
import argparse
import importlib
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")
os.environ.setdefault("CP0_REAL", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import scan as S  # noqa: E402


# ---------------------------------------------------------------- sample data
# Real tool output the parsers must shape correctly (pinned by the selftest).
_ARP_SAMPLE = """\
Interface: wlan0, type: EN10MB, MAC: 7c:df:a1:00:11:22, IPv4: 192.168.1.5
Starting arp-scan 1.10.0 with 256 hosts
192.168.1.1\ta4:2b:b0:11:22:33\tNetgear
192.168.1.10\tb8:27:eb:44:55:66\tRaspberry Pi (Trading) Ltd
192.168.1.20\t00:11:32:aa:bb:cc\tSynology Incorporated

3 packets received by filter, 0 packets dropped"""

_SN_SAMPLE = """\
Starting Nmap 7.94
Nmap scan report for 192.168.1.1
Host is up (0.0012s latency).
MAC Address: A4:2B:B0:11:22:33 (Netgear)
Nmap scan report for nas.lan (192.168.1.20)
Host is up (0.0020s latency).
MAC Address: 00:11:32:AA:BB:CC (Synology Incorporated)
Nmap done: 256 IP addresses (2 hosts up)"""

_PORTS_SAMPLE = """\
Starting Nmap 7.94
Nmap scan report for 192.168.1.20
Host is up (0.0020s latency).
PORT     STATE    SERVICE
22/tcp   open     ssh
80/tcp   open     http
443/tcp  open     https
445/tcp  open     smb
631/tcp  closed   ipp
8080/tcp filtered http-proxy
Nmap done: 1 IP address (1 host up)"""

# naabu -json: the banner and log lines are noise here (they go to stderr in
# real life); only the JSON lines count.
_NAABU_SAMPLE = """\
[INF] current naabu version v2.8.0 (latest)
[INF] Started capturing packets
{"ip":"192.168.1.20","timestamp":"2026-01-01T00:00:01.691457271Z","port":80,"protocol":"tcp","tls":false}
{"ip":"192.168.1.20","timestamp":"2026-01-01T00:00:01.694436241Z","port":443,"protocol":"tcp","tls":true}
{"ip":"192.168.1.20","timestamp":"2026-01-01T00:00:01.701436241Z","port":22,"protocol":"tcp","tls":false}
{"ip":"192.168.1.20","timestamp":"2026-01-01T00:00:01.711436241Z","port":445,"protocol":"tcp","tls":false}
[INF] Found 4 ports on host 192.168.1.20 (tcp)"""


def _selftest():
    """Headless assertions: tool-output parsing, ranking, the service primer, the
    screen-flow model, and the FAKE census shape. Prints {ok,passed,total,checks}."""
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # --- arp-scan parsing: only the host rows, banner/footer skipped
    arp = S.parse_arpscan(_ARP_SAMPLE)
    ck("arp-scan: 3 hosts", len(arp) == 3)
    ck("arp-scan: ip/mac/vendor", arp[0] == {"ip": "192.168.1.1",
       "mac": "a4:2b:b0:11:22:33", "vendor": "Netgear"})
    ck("arp-scan: mac lowercased", arp[1]["mac"] == "b8:27:eb:44:55:66")

    # --- nmap -sn parsing: report line paired with its MAC line + vendor paren
    sn = S.parse_nmap_sn(_SN_SAMPLE)
    ck("nmap -sn: 2 hosts", len(sn) == 2)
    ck("nmap -sn: ip from 'host (ip)'", sn[1]["ip"] == "192.168.1.20")
    ck("nmap -sn: vendor from paren", sn[1]["vendor"] == "Synology Incorporated")

    # --- nmap -F parsing: OPEN ports only, as ints, closed/filtered dropped
    ports = S.parse_nmap_ports(_PORTS_SAMPLE)
    nums = [p["port"] for p in ports]
    ck("nmap -F: 4 open ports", nums == [22, 80, 443, 445])
    ck("nmap -F: drops closed/filtered", 631 not in nums and 8080 not in nums)
    ck("nmap -F: ports are ints", all(isinstance(p["port"], int) for p in ports))
    ck("nmap -F: services named", ports[0]["service"] == "ssh")

    # --- naabu -json parsing: only the JSON lines, sorted by port, ints
    nb = S.parse_naabu(_NAABU_SAMPLE)
    ck("naabu: 4 open ports, sorted", [p["port"] for p in nb] == [22, 80, 443, 445])
    ck("naabu: row shape {port, protocol, tls}",
       set(nb[0]) == {"port", "protocol", "tls"} and all(isinstance(p["port"], int) for p in nb))
    ck("naabu: protocol lowercased, tls only on 443",
       all(p["protocol"] == "tcp" for p in nb)
       and [p["tls"] for p in nb] == [False, False, True, False])
    ck("naabu: empty / junk -> []", S.parse_naabu("") == []
       and S.parse_naabu("banner\n{not json\n{}\n{\"port\": \"x\"}\n{\"port\": 0}\n") == [])
    ck("naabu: a repeated row dropped, udp kept apart from tcp",
       [(p["port"], p["protocol"]) for p in
        S.parse_naabu('{"port":53,"protocol":"udp"}\n{"port":53}\n{"port":53}\n')]
       == [(53, "tcp"), (53, "udp")])

    # --- one host: an IP or a name, never a list, a range or a flag
    ck("host: ipv4, ipv6, name, single label",
       [S.one_host(x) for x in ("192.168.1.1", " fe80::1 ", "nas.lan", "nas", "Example.COM")]
       == ["192.168.1.1", "fe80::1", "nas.lan", "nas", "Example.COM"])
    for bad in ("", "  ", "192.168.1.0/24", "192.168.1.1,192.168.1.2", "192.168.1.1-50",
                "a b", "192.168.1.1\n192.168.1.2", "-Pn", "999.1.1.1", "host;rm", "x:y", "ho$t"):
        try:
            S.one_host(bad)
            ck("host rejects %r" % bad, False)
        except ValueError:
            ck("host rejects %r" % bad, True)

    # --- the naabu command: the host and port set, fixed flags, no shell
    ck("naabu: timeouts per port set", S.NAABU_TIMEOUTS == {"100": 90, "1000": 180, "full": 420})
    ck("naabu: flags for one scan", S.naabu_args("192.168.1.20", "1000")
       == ["-host", "192.168.1.20", "-tp", "1000"] + S.NAABU_FLAGS)
    real_exe = S._exe
    # pretend naabu is installed where PATH does not look (its ~/.local/bin path)
    S._exe = lambda tool: "/opt/bin/naabu" if tool == "naabu" else real_exe(tool)
    argv = S.naabu_argv("192.168.1.20", "1000")
    S._exe = real_exe
    ck("naabu: argv is naabu + args, one element per flag",
       argv == ["/opt/bin/naabu"] + S.naabu_args("192.168.1.20", "1000"))
    ck("naabu: the fixed flags of every scan",
       S.NAABU_FLAGS == ["-rate", "300", "-c", "20", "-json", "-no-stdin", "-Pn"])
    try:
        S.naabu_ports("192.168.1.20", "50")
        ck("naabu: unknown port set refused", False)
    except ValueError:
        ck("naabu: unknown port set refused", True)

    # --- ranking: most-open first, then IP ascending
    ranked = S.rank_hosts([
        {"ip": "192.168.1.50", "open": []},
        {"ip": "192.168.1.20", "open": [1, 2, 3, 4]},
        {"ip": "192.168.1.1", "open": [1, 2, 3]},
        {"ip": "192.168.1.10", "open": [1, 2, 3]},
    ])
    ck("rank: most-open first", [h["ip"] for h in ranked]
       == ["192.168.1.20", "192.168.1.1", "192.168.1.10", "192.168.1.50"])

    # --- service primer: known get specifics, unknown gets a non-empty fallback
    ck("service help: ssh known", "ssh" in S.SERVICE_HELP and "http" in S.SERVICE_HELP)
    ck("service help: case-insensitive", S.service_help("SSH") == S.service_help("ssh"))
    ck("service help: unknown -> fallback",
       bool(S.service_help("made-up")) and S.service_help("made-up") != S.service_help("ssh"))

    # --- screen-flow model: the states main.py walks
    ck("flow: idle+scan->scanning", S.next_screen("idle", "scan") == "scanning")
    ck("flow: scanning+done->results", S.next_screen("scanning", "done") == "results")
    ck("flow: results+open->detail", S.next_screen("results", "open") == "detail")
    ck("flow: detail+back->results", S.next_screen("detail", "back") == "results")
    ck("flow: results+back->idle", S.next_screen("results", "back") == "idle")
    ck("flow: unknown pair -> unchanged", S.next_screen("results", "nope") == "results")

    # --- FAKE census shape (force the sample, reload so FAKE re-evaluates)
    os.environ["CP0_FAKE"] = "1"
    importlib.reload(S)
    hosts = S.scan_network()
    ck("fake: 6-8 hosts", 6 <= len(hosts) <= 8)
    ck("fake: host shape", all({"ip", "mac", "vendor", "open"} <= set(h) for h in hosts))
    ck("fake: open is [{port,service}]",
       all(all({"port", "service"} <= set(p) for p in h["open"]) for h in hosts))
    ck("fake: ranked by open desc",
       [len(h["open"]) for h in hosts]
       == sorted((len(h["open"]) for h in hosts), reverse=True))
    ck("fake: subnet is a /24", (S.local_subnet() or "").endswith("/24"))
    ck("fake: mode is sample", S.mode() == "sample")

    # --- raw capture: the escape-hatch log fills with tool-style output
    raw = []
    S.scan_network(raw=raw)
    ck("fake: raw output captured", bool(raw) and any("nmap" in ln for ln in raw))

    # --- one host's ports in sample mode: the sample host's ports, nothing run
    def boom(*_a, **_k):
        raise AssertionError("a real tool ran in sample mode")
    real_run = S._run
    S._run = boom
    raw = []
    res = S.naabu_ports("192.168.1.20", "100", raw)
    ck("fake ports: the host's 4 ports, sorted, tls on 443",
       [p["port"] for p in res["ports"]] == [22, 80, 443, 445] and res["ports"][2]["tls"])
    ck("fake ports: {host, top, count, error=None}",
       res["host"] == "192.168.1.20" and res["top"] == "100" and res["count"] == 4
       and res["error"] is None)
    ck("fake ports: raw output captured", bool(raw) and any("naabu -host" in ln for ln in raw))
    quiet = S.naabu_ports("10.0.0.9")
    ck("fake ports: nothing open is not an error", quiet["ports"] == [] and quiet["count"] == 0
       and quiet["error"] is None)
    merged = S.merge_ports([{"port": 80, "service": "nginx"}], [{"port": 80}, {"port": 22}])
    ck("merge: naabu's ports added by number, known names kept",
       [p["port"] for p in merged] == [22, 80] and merged[1]["service"] == "nginx"
       and bool(merged[0]["service"]))
    S._run = real_run

    os.environ.pop("CP0_FAKE", None)
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-lanscan", description="LAN recon (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sub.add_parser("scan")
    pp = sub.add_parser("ports", help="one host's open ports (naabu)")
    pp.add_argument("host", help="an IP address or a host name")
    pp.add_argument("--top", choices=("100", "1000", "full"), default="100",
                    help="ports to try: the top 100 (default), the top 1000, or all of "
                         "them (full, slow: run it as cp0-tool --timeout 360 lanscan ports ...)")
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            d = {"ok": True, "mode": S.mode(), "subnet": S.local_subnet(),
                 "tools": {"arp-scan": S.have("arp-scan"), "nmap": S.have("nmap"),
                            "naabu": S.have("naabu")}}
        elif a.cmd == "scan":
            hosts = S.scan_network()
            d = {"ok": True, "mode": S.mode(), "subnet": S.local_subnet(),
                 "count": len(hosts), "hosts": hosts}
        elif a.cmd == "ports":
            res = S.naabu_ports(a.host, a.top)
            d = {"ok": res["error"] is None, "mode": S.mode(), "host": res["host"],
                 "ports": res["ports"], "count": res["count"]}
            if res["error"]:
                d["error"] = res["error"]
        elif a.cmd == "selftest":
            d = _selftest()
        else:  # pragma: no cover
            d = {"ok": False, "error": "unknown command"}
    except ValueError as e:          # a bad host or port set, said plainly
        d = {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
