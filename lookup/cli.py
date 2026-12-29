#!/usr/bin/env python3
"""lookup headless CLI. Prints one JSON object per run, using lookup.py.

    cp0-lookup state                 # mode (real|sample), tool availability
    cp0-lookup myinfo                # this device's IP/gateway/DNS/ports
    cp0-lookup dns <name>            # resolve a name
    cp0-lookup whois <domain>        # a domain's registration
    cp0-lookup trace <host>          # hops to a host
    cp0-lookup shodan <ip|host>      # Shodan public exposure data (InternetDB, or full API with SHODAN_KEY)
    cp0-lookup selftest              # parser and flow checks

CP0_HEADLESS=1 and CP0_REAL=1 are set so it runs the real tools on the device.
"""
import argparse
import importlib
import json
import os
import sys
import tempfile

os.environ.setdefault("CP0_HEADLESS", "1")
os.environ.setdefault("CP0_REAL", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import lookup as L  # noqa: E402
cp0 = L.cp0


_SS_SAMPLE = """\
tcp   LISTEN 0 128  0.0.0.0:22    0.0.0.0:*  users:(("sshd",pid=600,fd=3))
tcp   LISTEN 0 128  [::]:22       [::]:*     users:(("sshd",pid=600,fd=4))
udp   UNCONN 0 0    0.0.0.0:5353  0.0.0.0:*  users:(("avahi-daemon",pid=410,fd=12))
tcp   LISTEN 0 4096 0.0.0.0:8123  0.0.0.0:*  users:(("python",pid=900,fd=7))
garbage line that should be ignored"""

_TRACE_SAMPLE = """\
traceroute to example.com (93.184.216.34), 20 hops max
 1  192.168.1.1  1.204 ms
 2  10.0.0.1  9.4 ms
 3  * * *
 4  93.184.216.34  21.7 ms"""

_WHOIS_SAMPLE = """\
Domain Name: EXAMPLE.COM
Registrar: ICANN Reserved
Creation Date: 1995-08-14T04:00:00Z
Registry Expiry Date: 2025-08-13T04:00:00Z
Name Server: A.IANA-SERVERS.NET
Name Server: B.IANA-SERVERS.NET"""


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # ss: listening sockets, de-duplicated, process named, junk skipped
    ports = L.parse_ss(_SS_SAMPLE)
    nums = [(p["port"], p["proto"]) for p in ports]
    ck("ss: 3 listeners (22 deduped)", nums == [(22, "tcp"), (5353, "udp"), (8123, "tcp")])
    ck("ss: process named", ports[0]["proc"] == "sshd")

    # whois: headline fields and name servers
    w = L.parse_whois(_WHOIS_SAMPLE)
    ck("whois: registrar", w["registrar"] == "ICANN Reserved")
    ck("whois: created", w["created"].startswith("1995-08-14"))
    ck("whois: expires", w["expires"].startswith("2025-08-13"))
    ck("whois: 2 nameservers", len(w["ns"]) == 2 and w["ns"][0] == "a.iana-servers.net")

    # trace: numbered hops, first IP and first ms, '*' hop
    hops = L.parse_trace(_TRACE_SAMPLE)
    ck("trace: 4 hops", len(hops) == 4)
    ck("trace: hop1 ip+ms", hops[0]["host"] == "192.168.1.1" and abs(hops[0]["ms"] - 1.204) < 0.01)
    ck("trace: star hop", hops[2]["host"] == "*" and hops[2]["ms"] is None)
    ck("trace: last hop ip", hops[3]["host"] == "93.184.216.34")

    # shodan: InternetDB and full-API parsing, explanations, rows
    idb = L.parse_internetdb({"ip": "203.0.113.7", "ports": [443, 22, 22],
                              "cpes": ["cpe:/a:nginx:nginx"], "hostnames": ["h.example.com"],
                              "tags": ["cloud"], "vulns": ["CVE-2021-41617", "CVE-2020-15778"]})
    ck("shodan: ports sorted, deduped, named",
       [(p["port"], p["service"]) for p in idb["ports"]] == [(22, "ssh"), (443, "https")])
    ck("shodan: vulns/hostnames/tags", len(idb["vulns"]) == 2 and idb["hostnames"] == ["h.example.com"]
       and idb["tags"] == ["cloud"])
    ck("shodan: empty object ok", L.parse_internetdb({})["ports"] == [])
    full = L.parse_shodan_host({"ip_str": "203.0.113.7", "ports": [80], "org": "Example",
                                "vulns": {"CVE-2020-1": {}}, "hostnames": [],
                                "data": [{"port": 80, "product": "nginx", "version": "1.18"}]})
    ck("shodan: full api product+version", full["ports"][0]["service"] == "nginx 1.18")
    ck("shodan: full api vulns dict, org", full["vulns"] == ["CVE-2020-1"] and full["org"] == "Example")
    rows = L.exposure_items(idb)
    ck("shodan: port/cve rows have notes", all(n for t, n in rows if t.strip().startswith(("22", "CVE"))))
    ck("shodan: rows list a vulns count", any(t == "vulns (2):" for t, _ in rows))
    ck("shodan: error row", L.exposure_items({"target": "x", "ip": "1.2.3.4", "error": "e"})[-1][0].startswith("error"))

    # shodan pick list — history round-trip in a temp dir, public_ip stubbed so
    # the selftest needs no network. FAKE is False here, so this is the real path.
    _real_pub = L.public_ip
    L.public_ip = lambda: "203.0.113.7"
    with tempfile.TemporaryDirectory() as hd:
        _od, _oh = L.SHODAN_DIR, L.HISTORY
        L.SHODAN_DIR, L.HISTORY = hd, os.path.join(hd, "shodan-history")
        try:
            ck("pick: empty history to start", L.history_targets() == [])
            L.remember_target("203.0.113.9")
            L.remember_target("198.51.100.4")
            L.remember_target("203.0.113.9")        # re-add moves it to the top
            ck("pick: newest first, deduped",
               L.history_targets() == ["203.0.113.9", "198.51.100.4"])
            L.remember_target("bad target with spaces")
            ck("pick: invalid target refused",
               "bad target with spaces" not in L.history_targets())
            cands = L.shodan_candidates()
            ck("pick: public ip is the first row",
               cands[0] == ("my public ip", "203.0.113.7"))
            ck("pick: last row is type (target None)", cands[-1][1] is None)
            ck("pick: recents listed newest-first",
               [t for lbl, t in cands if lbl == "recent"] == ["203.0.113.9", "198.51.100.4"])
        finally:
            L.SHODAN_DIR, L.HISTORY = _od, _oh
    L.public_ip = _real_pub

    # target validation rejects spaces and shell metacharacters
    ck("valid: good domain", L.valid_target("example.com") and L.valid_target("1.1.1.1"))
    ck("valid: reject space/meta", not L.valid_target("a b") and not L.valid_target("x;rm -rf")
       and not L.valid_target(""))

    ck("flow: menu+info->result", L.next_screen("menu", "pick_info") == "result")
    ck("flow: menu+target->target", L.next_screen("menu", "pick_target") == "target")
    ck("flow: target+run->result", L.next_screen("target", "run") == "result")
    ck("flow: result+back->menu", L.next_screen("result", "back") == "menu")

    # sample mode (force FAKE and reload)
    os.environ["CP0_FAKE"] = "1"
    importlib.reload(L)
    mi = L.my_info()
    ck("sample: my info shape", {"ip", "gateway", "dns", "ports"} <= set(mi))
    ck("sample: dns has A", bool(L.dns("example.com")["a"]))
    ck("sample: whois has registrar", bool(L.whois("example.com")["registrar"]))
    ck("sample: trace has hops", len(L.trace("example.com")) >= 2)
    sx = L.exposure("203.0.113.7")
    ck("sample: shodan shape", sx["ports"] and sx["vulns"] and sx["hostnames"] and sx["source"] == "internetdb")
    ck("sample: shodan raw", bool(L.raw("shodan", "203.0.113.7")))
    ck("sample: public ip stand-in", bool(L.public_ip()))
    ck("sample: history is the sample set", len(L.history_targets()) >= 1)
    ck("sample: remember is a no-op",
       L.remember_target("203.0.113.9") is None and "203.0.113.9" not in L.history_targets())
    sc = L.shodan_candidates()
    ck("sample: candidates end with the type row", sc and sc[-1][1] is None)
    ck("sample: mode is sample", L.mode() == "sample")
    ck("sample: raw non-empty", bool(L.raw("my info")) and bool(L.raw("dns", "example.com")))
    os.environ.pop("CP0_FAKE", None)

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-lookup", description="network lookups (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sub.add_parser("myinfo")
    for c in ("dns", "whois", "trace", "shodan"):
        sp = sub.add_parser(c)
        sp.add_argument("target")
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            d = {"ok": True, "mode": L.mode(),
                 "tools": {t: L.have(t) for t in ("ss", "whois", "traceroute", "dig")},
                 "shodan": {"source": "api" if cp0 and cp0.secret("SHODAN_KEY") else "internetdb"}}
        elif a.cmd == "myinfo":
            d = {"ok": True, "mode": L.mode(), "info": L.my_info()}
        elif a.cmd in ("dns", "whois", "trace", "shodan"):
            if not L.valid_target(a.target):
                d = {"ok": False, "error": "invalid target"}
            else:
                d = {"ok": True, "mode": L.mode(), "action": a.cmd,
                     "target": a.target, "result": L.run(a.cmd, a.target)}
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
