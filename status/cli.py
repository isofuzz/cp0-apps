#!/usr/bin/env python3
"""status headless CLI, following the cp0 JSON convention.

    cp0-status all             # everything: power, compute, network, hardware, system
    cp0-status <section>       # one of power|compute|network|hardware|system
    cp0-status selftest        # checks on the sample data

Prints one JSON object: {ok, verdict, warnings[], mode, ...sections}. Exits 1
when there is any warning, so `cp0-status >/dev/null || ...` works.
CP0_HEADLESS=1 and CP0_REAL=1 are set, so it reads real values on the device.
The data comes from status.py, the same module the GUI uses.
"""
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

import status as st  # noqa: E402


def _out(obj, ok=True):
    print(json.dumps(obj))
    sys.exit(0 if ok else 1)


def cmd_all(section=None):
    snap = st.snapshot()
    warns = st.warnings(snap)
    out = {"ok": not warns, "verdict": st.verdict(warns), "mode": st.mode(),
           "warnings": [{"section": s, "text": t} for s, t in warns]}
    if section:
        out["warnings"] = [x for x in out["warnings"] if x["section"] == section]
        out["ok"] = not out["warnings"]
        out[section] = snap[section]
    else:
        out.update(snap)
    _out(out, ok=out["ok"])


def selftest():
    os.environ["CP0_FAKE"] = "1"
    import importlib
    importlib.reload(st)
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    snap = st.merge(st.fast(), st.slow())
    ck("five sections", all(snap.get(k) is not None for k in st.SECTIONS))
    warns = st.warnings(snap)
    ck("sample: one warning (a failed unit)", warns == [("system", "gpsd.socket failed")])
    ck("verdict counts", st.verdict(warns) == "1 warn" and st.verdict([]) == "ok")
    ck("section_ok", st.section_ok(warns, "power") and not st.section_ok(warns, "system"))

    # the fast tier alone (slow still running) must not crash or invent warnings
    part = st.merge(st.fast(), None)
    ck("partial snapshot", part["hardware"] is None and st.warnings(part) == [])

    def bad(path, value):
        s = json.loads(json.dumps(snap))
        node = s
        for k in path[:-1]:
            node = node[k]
        node[path[-1]] = value
        return [t for _s, t in st.warnings(s)]

    ck("low battery warns", "battery 9%" in bad(("power", "pct"), 9))
    ck("0% battery warns (not read as 100%)", "battery 0%" in bad(("power", "pct"), 0))
    ck("charging low battery does not",
       not any("battery" in t for t in st.warnings(dict(snap, power=dict(snap["power"], pct=9, state="charging")))
               if isinstance(t, str)))
    ck("guard off warns", "guard off" in bad(("power", "guard", "armed"), False))
    ck("hot cpu warns", "cpu 80C" in bad(("compute", "temp"), 80.0))
    ck("full sd warns", "sd 95% full" in bad(("compute", "root", "pct"), 95))
    ck("offline warns", "offline" in bad(("network", "wifi", "connected"), False))
    ck("ping unreachable warns", "%s unreachable" % (st.PING or "server") in
       bad(("network", "mesh", "ping", "reach"), False))
    ck("no ping set, no warning", not any("unreachable" in t for t in bad(("network", "mesh", "ping"), None)))
    ck("tailscale down warns", "tailscale stopped" in
       bad(("network", "mesh"), {"ts_up": False, "ts_state": "stopped"}))
    ck("stock gh0st warns", "stock gh0st" in bad(("system", "fork"), False))
    ck("no fork tag, no warning", "stock gh0st" not in bad(("system", "fork"), None))
    ck("missing hold warns", any(t.startswith("hold missing") for t in
                                 bad(("system", "holds_ok"), False)))
    ck("sync failure warns", "cp0-sync failed" in bad(("system", "sync", "result"), "failed"))
    ck("updates are not warnings", "144" not in " ".join(t for _s, t in warns))

    # pure parsers
    ck("short_name", st.short_name("ENV (Grove)") == "env" and st.short_name("USB LAN") == "usb lan")
    import main as M
    ck("dur", M.dur(5280) == "1h28" and M.dur(90061) == "1d1h" and M.dur(30) == "30s")
    ck("short_ver fork", M.short_ver("0.7.2+myfork.text.20261217c") == ("0.7.2+myfork", "text.20261217c"))
    ck("short_ver stock", M.short_ver("0.7.1+20261211.16d6bda") == ("0.7.1", "20261211.16d6bda"))

    passed = sum(1 for c in checks if c["ok"])
    _out({"ok": passed == len(checks), "passed": passed, "total": len(checks), "checks": checks},
         ok=passed == len(checks))


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    try:
        if cmd == "selftest":
            selftest()
        elif cmd in ("all", "status"):
            cmd_all()
        elif cmd in st.SECTIONS:
            cmd_all(cmd)
        else:
            _out({"ok": False, "error": "unknown command '%s' (all|%s|selftest)" % (cmd, "|".join(st.SECTIONS))},
                 ok=False)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        _out({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, ok=False)


if __name__ == "__main__":
    main()
