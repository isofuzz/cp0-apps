#!/usr/bin/env python3
"""sniff headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/sniff/sniff.py (parse_line, Aggregator and
Sniffer). sniff.py is imported, never modified, and the GUI (main.py) is not run.
Prints one JSON object per run and exits non-zero on failure.

    cp0-traffic state           # mode (real|sample), interface, tcpdump availability
    cp0-traffic sniff [--secs N]  # listen N seconds: top talkers and protocol mix
    cp0-traffic selftest        # headless assertions on parsing, aggregation, flow

CP0_HEADLESS=1 and CP0_REAL=1 are forced so on the device it runs real tcpdump
(directly, or via `gh0st kali`). With no NIC and no root it falls back to the
sample stream, so `sniff` and `selftest` still emit valid JSON. Only sniff
networks you own or are allowed to test.
"""
import argparse
import importlib
import json
import os
import sys
import time

os.environ.setdefault("CP0_HEADLESS", "1")
os.environ.setdefault("CP0_REAL", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import sniff as S  # noqa: E402


# ---------------------------------------------------------------- sample data
# Real tcpdump lines the parser must shape correctly (pinned by the selftest).
_LINES = [
    "IP 192.168.1.10.51514 > 140.82.113.26.443: tcp 1452",
    "IP 140.82.113.26.443 > 192.168.1.10.51514: tcp 1452",
    "IP 192.168.1.50.54000 > 192.168.1.1.53: UDP, length 76",
    "IP 192.168.1.1.53 > 192.168.1.50.54000: UDP, length 180",
    "IP 192.168.1.42.1900 > 239.255.255.250.1900: UDP, length 300",
    "IP6 fe80::1.5353 > ff02::fb.5353: UDP, length 90",
    "ARP, Request who-has 192.168.1.1 tell 192.168.1.50, length 28",
    "IP 192.168.1.10 > 192.168.1.1: ICMP echo request, id 1, seq 1, length 64",
]


def _selftest():
    """Headless assertions: tcpdump-line parsing, protocol classification, the
    aggregation (top talkers + protocol mix + rate), and the screen-flow model.
    Prints {ok,passed,total,checks}."""
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # --- parse_line: IPv4 tcp with host.port + trailing length
    p = S.parse_line(_LINES[0])
    ck("tcp: src/dst split", p["src"] == "192.168.1.10" and p["dst"] == "140.82.113.26")
    ck("tcp: ports", p["sport"] == 51514 and p["dport"] == 443)
    ck("tcp: length", p["length"] == 1452)
    ck("tcp: category web (443)", p["cat"] == "web")

    # --- UDP with 'length N'
    p = S.parse_line(_LINES[2])
    ck("udp: l4 udp", p["l4"] == "udp")
    ck("udp: dns (53)", p["cat"] == "dns" and p["length"] == 76)

    # --- IPv6 UDP mdns
    p = S.parse_line(_LINES[5])
    ck("ipv6: parsed", p is not None and p["l4"] == "udp")
    ck("ipv6: mdns (5353)", p["cat"] == "mdns")

    # --- ARP
    p = S.parse_line(_LINES[6])
    ck("arp: cat arp", p["cat"] == "arp")
    ck("arp: tell=src who-has=dst",
       p["src"] == "192.168.1.50" and p["dst"] == "192.168.1.1")

    # --- ICMP
    p = S.parse_line(_LINES[7])
    ck("icmp: cat icmp", p is not None and p["cat"] == "icmp")

    # --- junk / blank -> None
    ck("junk -> None", S.parse_line("garbage line") is None and S.parse_line("") is None)

    # --- classify: dst port wins, unknown falls back to l4
    ck("classify: ssh (22)", S.classify("tcp", 40000, 22) == "ssh")
    ck("classify: unknown -> l4", S.classify("tcp", 40000, 40001) == "tcp")
    ck("proto_help: known", "web" in S.PROTO_HELP and bool(S.proto_help("web")))
    ck("proto_help: unknown non-empty", bool(S.proto_help("zzz")))

    # --- Aggregator: top talkers + protocol mix + rate, with fixed timestamps
    agg = S.Aggregator(rate_window=10)
    t0 = 1_000_000
    for i, ln in enumerate(_LINES):
        agg.add(S.parse_line(ln), now=t0 + i % 3)
    tot = agg.totals()
    ck("agg: counted packets", tot["packets"] == len([l for l in _LINES if S.parse_line(l)]))
    talkers = agg.top_talkers(limit=10)
    ck("agg: talkers ranked by bytes desc",
       [t["bytes"] for t in talkers] == sorted((t["bytes"] for t in talkers), reverse=True))
    ck("agg: busiest host is the big tcp flow",
       talkers[0]["ip"] in ("192.168.1.10", "140.82.113.26"))
    mix = dict(agg.proto_mix())
    ck("agg: protocol mix has web+dns", "web" in mix and "dns" in mix)
    ck("agg: rate series length", len(agg.rate_series(seconds=5)) == 5)
    ck("agg: host carries its cats", bool(agg.hosts["192.168.1.10"]["cats"]))

    # --- screen-flow model
    ck("flow: idle+start->live", S.next_screen("idle", "start") == "live")
    ck("flow: live+open->detail", S.next_screen("live", "open") == "detail")
    ck("flow: live+stop->idle", S.next_screen("live", "stop") == "idle")
    ck("flow: detail+back->live", S.next_screen("detail", "back") == "live")
    ck("flow: unknown -> unchanged", S.next_screen("live", "nope") == "live")

    # --- sample mode shape (force FAKE, reload so it re-evaluates)
    os.environ["CP0_FAKE"] = "1"
    importlib.reload(S)
    pkts = S._sample_packets()
    ck("sample: non-empty packet list", len(pkts) > 10)
    ck("sample: every packet has a category", all(p.get("cat") for p in pkts))
    ck("sample: mode is sample", S.mode() == "sample")
    os.environ.pop("CP0_FAKE", None)

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def _run_sniff(secs):
    """Listen for `secs` seconds, then snapshot the aggregates."""
    sn = S.Sniffer()
    sn.start()
    time.sleep(max(0.2, secs))
    sn.stop()
    agg = sn.agg
    return {"ok": True, "mode": S.mode(), "iface": S.iface(),
            "secs": secs, "totals": agg.totals(),
            "talkers": agg.top_talkers(limit=8),
            "protocols": [{"cat": k, "packets": v} for k, v in agg.proto_mix()],
            "error": sn.error}


def main():
    p = argparse.ArgumentParser(prog="cp0-traffic", description="live traffic watch (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    ps = sub.add_parser("sniff")
    ps.add_argument("--secs", type=float, default=3.0)
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            d = {"ok": True, "mode": S.mode(), "iface": S.iface(),
                 "tools": {"tcpdump": S.have("tcpdump")}}
        elif a.cmd == "sniff":
            d = _run_sniff(a.secs)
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
