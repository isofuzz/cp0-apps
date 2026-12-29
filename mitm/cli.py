#!/usr/bin/env python3
"""mitm headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/mitm/mitm.py (discovery, parsing, the
event/flow models). mitm.py is imported, never modified, and the GUI
(main.py) is not run. Prints one JSON object per run and exits non-zero on
failure.

    cp0-mitm state      # mode (real|sample), iface, gateway, bettercap present
    cp0-mitm scan       # discovery only: ranked [{ip,mac,vendor,name,gateway}]
    cp0-mitm selftest   # headless assertions on parsing, fake shape and flow

There is no "spoof" / "start" subcommand here on purpose: the one active step
(ARP-spoofing a target) only exists behind main.py's on-screen confirm, so a
script can never trigger it. CP0_HEADLESS=1 and CP0_REAL=1 are forced so on
the device `scan` drives real bettercap for discovery; with no bettercap and
no LAN it falls back to the sample household, so `scan` and `selftest` still
emit valid JSON. Only point this at your own devices and network, or ones you
are authorised to test.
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

import mitm as M  # noqa: E402


# ---------------------------------------------------------------- sample data
# Real bettercap output the parser must shape correctly (pinned by the selftest).
_NET_SHOW_SAMPLE = """\
> net.probe on
> net.show
+----------------+-------------------+---------+--------------+
| IP             | MAC                | Name    | Vendor       |
+----------------+-------------------+---------+--------------+
| 192.168.1.1    | a4:2b:b0:11:22:33  | router  | Netgear      |
| 192.168.1.20   | 00:11:32:aa:bb:cc  | nas.lan | Synology     |
| 192.168.1.33   | a4:83:e7:90:12:34  |         | Apple        |
+----------------+-------------------+---------+--------------+
"""

_EVENT_SAMPLE = [
    "[14:02:03] [net.sniff.dns] 192.168.1.42 -> api.reolink.com",
    "[14:02:12] [net.sniff.credential] 192.168.1.42 -> cloud.reolink.com user=admin pass=admin123",
    "not an event line, just banner noise",
]


def _selftest():
    """Headless assertions: net.show parsing, event parsing, ranking, the
    screen-flow model, and the FAKE household shape. Prints
    {ok, passed, total, checks}. Never starts a spoof."""
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # --- net.show parsing: only the data rows, rules/header/echoes skipped
    hosts = M.parse_net_show(_NET_SHOW_SAMPLE, gateway_ip="192.168.1.1")
    ck("net.show: 3 hosts", len(hosts) == 3)
    ck("net.show: ip/mac/vendor/name", hosts[0] == {"ip": "192.168.1.1",
       "mac": "a4:2b:b0:11:22:33", "name": "router", "vendor": "Netgear", "gateway": True})
    ck("net.show: blank name -> None", hosts[2]["name"] is None)
    ck("net.show: gateway flagged once", sum(1 for h in hosts if h["gateway"]) == 1)

    # --- ranking: gateway first, then IP ascending
    ranked = M.rank_hosts([
        {"ip": "192.168.1.50", "gateway": False},
        {"ip": "192.168.1.1", "gateway": True},
        {"ip": "192.168.1.10", "gateway": False},
    ])
    ck("rank: gateway first", ranked[0]["ip"] == "192.168.1.1")
    ck("rank: then ip ascending", [h["ip"] for h in ranked[1:]]
       == ["192.168.1.10", "192.168.1.50"])

    # --- label: name wins, then vendor, then unknown
    ck("label: name wins", M.label({"name": "nas.lan", "vendor": "Synology"}) == "nas.lan")
    ck("label: vendor fallback", M.label({"name": None, "vendor": "Apple"}) == "Apple")
    ck("label: unknown fallback", M.label({}) == "unknown")

    # --- event parsing: tag/host split, human text, credential flag
    ev = M.parse_event(_EVENT_SAMPLE[0])
    ck("event: tag parsed", ev["tag"] == "net.sniff.dns")
    ck("event: host parsed", ev["host"] == "192.168.1.42")
    ck("event: not flagged as a cred", not ev["cred"])
    cred_ev = M.parse_event(_EVENT_SAMPLE[1])
    ck("event: credential flagged", cred_ev["cred"] is True)
    ck("event: credential text non-empty", bool(cred_ev["text"]))
    ck("event: banner line -> None", M.parse_event(_EVENT_SAMPLE[2]) is None)

    # --- screen-flow model: the states main.py walks
    ck("flow: idle+scan->scanning", M.next_screen("idle", "scan") == "scanning")
    ck("flow: scanning+done->results", M.next_screen("scanning", "done") == "results")
    ck("flow: results+pick->confirm", M.next_screen("results", "pick") == "confirm")
    ck("flow: confirm+start->running", M.next_screen("confirm", "start") == "running")
    ck("flow: confirm+cancel->results", M.next_screen("confirm", "cancel") == "results")
    ck("flow: running+stop->results", M.next_screen("running", "stop") == "results")
    ck("flow: unknown pair -> unchanged", M.next_screen("results", "nope") == "results")

    # --- FAKE household shape (force the sample, reload so FAKE re-evaluates)
    os.environ["CP0_FAKE"] = "1"
    importlib.reload(M)
    fake_hosts = M.discover_hosts(M.default_iface())
    ck("fake: 6 hosts", len(fake_hosts) == 6)
    ck("fake: host shape", all({"ip", "mac", "vendor", "name", "gateway"} <= set(h)
       for h in fake_hosts))
    ck("fake: exactly one gateway", sum(1 for h in fake_hosts if h["gateway"]) == 1)
    ck("fake: gateway first after ranking", fake_hosts[0]["gateway"])
    ck("fake: iface is wlan0", M.default_iface() == "wlan0")
    ck("fake: gateway ip set", M.default_gateway() == "192.168.1.1")
    ck("fake: mode is sample", M.mode() == "sample")

    # --- FAKE session: a Session never spawns a process, and still produces
    # a tidy summary (the credential feed included) that stop() can't grow.
    sess = M.Session(M.default_iface(), "192.168.1.42")
    sess.start()
    ck("fake session: no real process", sess._proc is None)
    for _ in range(len(M._FAKE_FEED)):    # force one canned event per poll
        sess._fake_next = 0
        sess.poll()
    summ = sess.summary()
    ck("fake session: saw the target host", "192.168.1.42" in summ["events"][-1]["text"]
       if summ["events"] else False)
    ck("fake session: caught a credential", len(summ["creds"]) >= 1)
    sess.stop()
    before = sess.summary()
    sess.poll()
    ck("fake session: stop() freezes the feed", sess.summary() == before)

    # --- raw capture: the escape-hatch log fills with bettercap-style output
    raw = []
    M.discover_hosts(M.default_iface(), raw=raw)
    ck("fake: raw output captured", bool(raw) and any("bettercap" in ln for ln in raw))

    os.environ.pop("CP0_FAKE", None)
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-mitm", description="LAN MITM via bettercap (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sub.add_parser("scan")
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            iface = M.default_iface()
            d = {"ok": True, "mode": M.mode(), "iface": iface,
                 "gateway": M.default_gateway(), "bettercap": M.have()}
        elif a.cmd == "scan":
            iface = M.default_iface() or "wlan0"
            hosts = M.discover_hosts(iface)
            d = {"ok": True, "mode": M.mode(), "iface": iface,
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
