#!/usr/bin/env python3
"""lanwatch headless CLI, following the cp0 JSON convention.

    cp0-lanwatch state        # mode, gateway, tool availability, baseline path
    cp0-lanwatch scan         # ~15 s: who's on the LAN, what's NEW since last time,
                              # risky open ports on the router + newcomers, ARP
                              # spoofing, and a letter grade (grade, grade_why[]).
                              # Short: {level, net, summary, grade, new[], router,
                              # flags[]}. The baseline is per-network (by subnet),
                              # so a different network is never compared to this one.
    cp0-lanwatch scan --all   # the same plus hosts[] (every device: ip vendor 'name')
    cp0-lanwatch scan --rows  # the raw analysis rows (mac, flags, first/last seen)
    cp0-lanwatch trust        # mark every device on the LAN now as known (only when
                              # the user says they're all theirs)
    cp0-lanwatch selftest     # assertions on parsing, detection and the sample

CP0_HEADLESS=1 is forced and CP0_REAL is left alone, so without CP0_REAL=1 this
only uses the built-in sample network and never scans a real one or writes the
baseline. With it, `scan` updates the baseline the way the app does (the first
run saves every device as known). Needs passwordless sudo (arp-scan, nmap).
"""
import argparse
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import lanwatch as L  # noqa: E402

_ARP = """\
192.168.1.1\ta4:2b:b0:11:22:33\tNetgear
192.168.1.10\tB8:27:EB:44:55:66\tRaspberry Pi (Trading) Ltd
192.168.1.20\t00:11:32:aa:bb:cc\t(Unknown) (DUP: 2)
3 packets received by filter, 0 packets dropped"""

_NEIGH = """\
192.168.1.1 dev wlan0 lladdr a4:2b:b0:11:22:33 REACHABLE
192.168.1.9 dev wlan0  FAILED
192.168.1.10 dev wlan0 lladdr b8:27:eb:44:55:66 STALE"""


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    a = L.parse_arpscan(_ARP)
    ck("arp-scan: 3 hosts", len(a) == 3)
    ck("arp-scan: mac lowercased", a[1]["mac"] == "b8:27:eb:44:55:66")
    ck("arp-scan: DUP suffix dropped", "DUP" not in a[2]["vendor"])
    n = L.parse_neigh(_NEIGH)
    ck("neigh: skips FAILED", [h["ip"] for h in n] == ["192.168.1.1", "192.168.1.10"])
    ck("route: default gw", L.parse_default_gw("default via 192.168.1.1 dev wlan0") == "192.168.1.1")
    ck("route: none", L.parse_default_gw("") is None)

    b = L.fake_baseline()
    gw = L.FAKE_GW
    clear = L.analyze(b, [{"ip": ip, "mac": m, "vendor": v} for ip, m, v in L._KNOWN], gw)
    ck("clear: level", clear["level"] == L.CLEAR and not clear["findings"])
    new = L.analyze(b, L.fake_scan(0), gw)
    ck("new: level NEW", new["level"] == L.NEW)
    ck("new: row flagged", new["rows"][0]["flags"] == ["new"] and new["rows"][0]["ip"] == "192.168.1.61")
    al = L.analyze(b, L.fake_scan(1), gw)
    ck("alert: level ALERT", al["level"] == L.ALERT)
    ck("alert: gateway row first", al["rows"][0]["ip"] == gw and "gwchg" in al["rows"][0]["flags"])
    ck("alert: trusted mac kept", al["rows"][0]["trusted_mac"] == "a4:2b:b0:11:22:33")
    ck("alert: dup marked", any("gwdup" in r["flags"] for r in al["rows"]))
    ck("alert: label SPOOF", L.flag_label(al["rows"][0]["flags"]) == "SPOOF")
    dup = L.analyze(b, [{"ip": "192.168.1.10", "mac": "b8:27:eb:44:55:66", "vendor": "x"},
                        {"ip": "192.168.1.11", "mac": "b8:27:eb:44:55:66", "vendor": "x"}], gw)
    ck("dup off-gateway: NEW not ALERT", dup["level"] == L.NEW)

    L.mark_known(b, new["rows"][0])
    ck("mark known: clears NEW", L.analyze(b, L.fake_scan(0), gw)["level"] == L.CLEAR)
    e = L.empty_baseline()
    ck("first run adopts", L.adopt_first_run(e, L.fake_scan(0), gw) and e["gateway"]["mac"])
    ck("first run once", not L.adopt_first_run(e, L.fake_scan(0), gw))

    dd = L.parse_arpscan("192.168.1.5\tda:11:22:33:44:55\t(Unknown: locally administered)\n"
                         "192.168.1.5\tda:11:22:33:44:55\t(Unknown: locally administered) (DUP: 2)\n"
                         "192.168.1.1\ta4:2b:b0:11:22:33\tNETGEAR\n"
                         "192.168.1.1\tde:ad:be:ef:13:37\t(Unknown)\n"
                         "192.168.1.7\t00:11:32:aa:bb:cc\tSynology Incorporated\n")
    ck("arp-scan: same ip+mac deduped", len(dd) == 4)
    ck("arp-scan: 2 macs on one ip kept (spoof sign)",
       len([h for h in dd if h["ip"] == "192.168.1.1"]) == 2)
    ck("arp-scan: randomised mac -> private MAC", dd[0]["vendor"] == "private MAC")
    ck("arp-scan: vendor shortened", dd[3]["vendor"] == "Synology")
    import lanscan
    ck("nbtscan parse", lanscan.parse_nbtscan("192.168.1.33  HP-PRINTER  <server>  HP  00:11\n")
       == {"192.168.1.33": "HP-PRINTER"})
    ck("nmap -oG parse", lanscan.parse_nmap_grep(
        "Host: 192.168.1.1 ()\tPorts: 21/open/tcp//ftp///, 80/open/tcp//http///, 81/closed/tcp//x///")
       == {"192.168.1.1": [(21, "ftp"), (80, "http")]})
    rep = L.report()
    ck("report: sample is NEW with the newcomer", rep["level"] == L.NEW and len(rep["new"]) == 1)
    ck("report: router ftp flagged", any("ftp (21)" in f for f in rep["flags"]))
    ck("report: short (no host list unless --all)", "hosts" not in rep and len(json.dumps(rep)) < 1100)
    # letter grade (generalised, objective signals only)
    ck("report: has a letter grade", rep.get("grade") in
       ("A", "A-", "B+", "B", "B-", "C+", "C", "C-", "D+", "D", "D-", "F"))
    ck("report: router's ftp drops it below A", rep["grade"] != "A")
    spoof = L.grade(L.analyze(L.fake_baseline(), L.fake_scan(1), L.FAKE_GW), {}, L.FAKE_GW)
    ck("gateway spoof grades poorly", spoof["grade"] in ("D+", "D", "D-", "F"))
    ck("clean network grades A", L.grade({"rows": []}, {}, L.FAKE_GW)["grade"] == "A")
    # per-network baselines: subnet keys and migration of an old single-network file
    ck("subnet key", L._subnet_key("10.0.0.6") == "10.0.0.0/24")
    ck("network id from cidr", L.network_id({"cidr": "10.0.0.0/24"}) == "10.0.0.0/24")
    import tempfile
    _p = os.path.join(tempfile.mkdtemp(prefix="lanw-"), "baseline.json")
    with open(_p, "w") as _f:
        json.dump({"gateway": {"ip": "192.168.1.1", "mac": "aa:bb:cc:dd:ee:ff"},
                   "devices": {"aa:bb:cc:dd:ee:ff": {}}}, _f)
    _orig, L.baseline_path = L.baseline_path, (lambda: _p)
    try:
        nets = L._all_baselines()
    finally:
        L.baseline_path = _orig
    ck("old flat baseline migrates under its subnet",
       "192.168.1.0/24" in nets and nets["192.168.1.0/24"]["gateway"]["ip"] == "192.168.1.1")

    # a non-object root or bogus per-network record never crashes loading
    with open(_p, "w") as _f:
        json.dump([1, 2], _f)
    L.baseline_path = lambda: _p
    try:
        ck("list-root baseline ignored", L._all_baselines() == {})
        with open(_p, "w") as _f:
            json.dump({"networks": {"10.0.0.0/24": 5}}, _f)
        ck("non-dict network record dropped", L._all_baselines() == {})
    finally:
        L.baseline_path = _orig
    nid, _gw, _hosts = L.scan_bound(0, [])
    ck("scan_bound tags the sample network", nid == L.FAKE_SUBNET and _hosts)

    ck("sample mode", L.mode() == "sample")
    ck("sample: never writes baseline", L.save_baseline(b) is False)
    raw = []
    L.scan_once(0, raw)
    ck("sample: raw captured", bool(raw))
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-lanwatch", description="LAN watch (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    for c in ("state", "scan", "trust", "selftest"):
        sp = sub.add_parser(c)
        if c == "scan":
            sp.add_argument("--all", action="store_true", help="also list every device")
            sp.add_argument("--rows", action="store_true", help="raw analysis rows")
    a = p.parse_args()
    try:
        if a.cmd == "state":
            d = {"ok": True, "mode": L.mode(), "gateway": L.default_gateway(),
                 "baseline": L.baseline_path(), "interval": L.interval(),
                 "tools": {t: L.have(t) for t in ("arp-scan", "nbtscan", "nmap")}}
        elif a.cmd == "scan" and a.rows:
            hosts = L.scan_once(1)
            res = L.analyze(L.load_baseline(), hosts, L.default_gateway())
            d = {"ok": True, "mode": L.mode(), "level": res["level"],
                 "findings": res["findings"], "count": len(hosts), "hosts": res["rows"]}
        elif a.cmd in ("scan", "trust"):
            d = L.report(trust=a.cmd == "trust", all_hosts=a.cmd == "scan" and a.all)
        elif a.cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "unknown command"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d, ensure_ascii=False))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
