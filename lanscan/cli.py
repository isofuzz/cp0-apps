#!/usr/bin/env python3
"""scan headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/scan/scan.py (discovery and port scan). scan.py
is imported, never modified, and the GUI (main.py) is not run. Prints one JSON
object per run and exits non-zero on failure.

    cp0-lanscan state      # mode (real|sample), the subnet we'd scan, tool availability
    cp0-lanscan scan       # full scan: ranked [{ip,mac,vendor,open:[{port,service}]}]
    cp0-lanscan selftest   # headless assertions on parsing, fake shape and flow

CP0_HEADLESS=1 and CP0_REAL=1 are forced so on the device it drives the real
nettools (arp-scan / nmap, directly or via `gh0st kali`). With no tools and no
LAN it falls back to the sample census, so `scan` and `selftest` still emit valid
JSON. Only scan networks you own or are allowed to test.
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

    os.environ.pop("CP0_FAKE", None)
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-lanscan", description="LAN recon (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sub.add_parser("scan")
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            d = {"ok": True, "mode": S.mode(), "subnet": S.local_subnet(),
                 "tools": {"arp-scan": S.have("arp-scan"), "nmap": S.have("nmap")}}
        elif a.cmd == "scan":
            hosts = S.scan_network()
            d = {"ok": True, "mode": S.mode(), "subnet": S.local_subnet(),
                 "count": len(hosts), "hosts": hosts}
        elif a.cmd == "selftest":
            d = _selftest()
        else:  # pragma: no cover
            d = {"ok": False, "error": "unknown command"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
