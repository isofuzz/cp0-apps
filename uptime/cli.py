#!/usr/bin/env python3
"""pulse headless CLI. Prints one JSON object; exits 1 if anything is down.

    cp0-uptime status            # device, mesh hosts and services, up/total
    cp0-uptime host <name>       # one host from PULSE_HOSTS
    cp0-uptime service <name>    # one service from PULSE_SERVICES
    cp0-uptime selftest          # checks on the sample data, no network

Uses the UI-free code in pulse.py. CP0_HEADLESS=1 and CP0_REAL=1 are set so the
checks are real when run on the device. Exits 2 when no hosts or services are
configured.
"""
import argparse
import importlib.util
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


def _load():
    spec = importlib.util.spec_from_file_location("pulse_mod", os.path.join(_HERE, "pulse.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _out(obj, ok=True):
    print(json.dumps(obj))
    sys.exit(0 if ok else 1)


def _need_config(pl):
    if not pl.configured():
        sys.stderr.write(pl.SETTINGS_HINT + "\n")
        sys.exit(2)


def cmd_status(_a):
    pl = _load()
    _need_config(pl)
    st = pl.status()
    _out(st, ok=(st["up"] == st["total"]))


def cmd_host(a):
    pl = _load()
    _need_config(pl)
    if a.name not in {lbl for _m, lbl in pl.HOSTS}:
        _out({"ok": False, "error": "unknown host '%s'" % a.name}, ok=False)
    d = pl.host_detail(a.name)
    _out(d, ok=bool(d.get("online")))


def cmd_service(a):
    pl = _load()
    _need_config(pl)
    if a.name not in {s[0] for s in pl.SERVICES}:
        _out({"ok": False, "error": "unknown service '%s'" % a.name}, ok=False)
    d = pl.service_detail(a.name)
    _out(d, ok=bool(d.get("up")))


def _load_metrics():
    spec = importlib.util.spec_from_file_location("pulse_metrics",
                                                  os.path.join(_HERE, "metrics.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def cmd_selftest(_a):
    """Checks the metric unit conversion and clamps, the settings parser, and
    the sample status roll-up. Uses no token and no network."""
    os.environ["CP0_FAKE"] = "1"
    m = _load_metrics()
    pl = _load()
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    out = m._shape({"cpu": 150.0, "mem_total": 8 * 1048576, "mem_avail": 2 * 1048576,
                    "disk_size": 100e9, "disk_avail": 40e9, "load": 0.5, "uptime": -5})
    ck("cpu clamped to 100", out["cpu"] == 100.0)
    ck("mem bytes -> MB", out["mem_total"] == 8 and out["mem_used"] == 6)
    ck("disk bytes -> GB", out["disk_total"] == 100.0 and out["disk_used"] == 60.0)
    ck("disk pct", out["disk_pct"] == 60)
    ck("uptime floored at 0", out["uptime"] == 0.0)
    ck("no data -> None", m._shape({}) is None)
    ck("fake stats has a host", m._fake_stats("server") is not None)
    ck("fake stats unknown host -> None", m._fake_stats("nope") is None)

    ck("parse services", pl._parse_services("a=h.lan, b=h:8443,c=https://x.lan:9/") ==
       [("a", "h.lan", 443), ("b", "h", 8443), ("c", "x.lan", 9)])
    ck("parse hosts", pl._parse_hosts("nas,pi=RaspberryPi") == [("nas", "nas"), ("raspberrypi", "pi")])
    ck("parse empty", pl._parse_services("") == [] and pl._parse_hosts(None) == [])

    st = pl.status()
    ck("status ok", st.get("ok"))
    ck("mesh + services", len(st["mesh"]) == len(pl.HOSTS) and len(st["services"]) == len(pl.SERVICES))
    ck("up <= total", 0 < st["up"] <= st["total"] == len(st["mesh"]) + len(st["services"]))
    ck("down host counted down", any(not h["online"] for h in st["mesh"]))

    passed = sum(1 for c in checks if c["ok"])
    _out({"ok": passed == len(checks), "passed": passed,
          "total": len(checks), "checks": checks}, ok=(passed == len(checks)))


def main():
    p = argparse.ArgumentParser(prog="cp0-uptime", description="host and service status (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="device, mesh hosts and services")
    sp = sub.add_parser("host", help="drill into one host")
    sp.add_argument("name")
    sp = sub.add_parser("service", help="drill into one service")
    sp.add_argument("name")
    sub.add_parser("selftest", help="checks on sample data, no network")
    a = p.parse_args()
    try:
        {"status": cmd_status, "host": cmd_host, "service": cmd_service,
         "selftest": cmd_selftest}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
