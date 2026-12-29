#!/usr/bin/env python3
"""Headless JSON CLI for the geiger app, following the cp0 CLI convention.

Reuses the Geiger reader from backend.py (no screen). Prints one JSON object and
exits non-zero on failure.

    cp0-geiger read [--seconds N]    # integrate for N seconds, then report
    cp0-geiger selftest              # GMC/RadiaCode parsing + source choice, no hardware

CP0_HEADLESS defaults to 1, so the reader serves fake Poisson background. To read
the real tube on the device, run with CP0_HEADLESS=0 (needs the Geiger cap).
"""
import argparse
import json
import os
import sys
import time

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)


def cmd_read(a):
    import backend
    g = backend.Geiger()
    try:
        end = time.time() + max(0.0, a.seconds)
        while time.time() < end:
            g.tick()
            time.sleep(0.1)
        g.tick()
        band = g.status()[0]
        obj = {
            "ok": True,
            "source": g.source,
            "device": g.label,
            "present": g.present,
            "live": g.live,
            "tube": g.tube,
            "usv_per_cpm": round(g.factor, 5),
            "cpm": round(g.cpm, 1),
            "usv_h": round(g.usv_h, 4),
            "band": band,
            "total": g.total,
        }
        if not g.live:                       # no measurement: don't report numbers as one
            obj["ok"] = False
            obj["error"] = g.acq_error
            for k in ("cpm", "usv_h", "band"):
                obj[k] = None
        elif g.error:
            obj["error"] = g.error
    finally:
        g.close()
    print(json.dumps(obj))
    sys.exit(0 if obj["ok"] else 1)


def cmd_selftest(_a):
    import backend
    backend.selftest()
    print(json.dumps({"ok": True}))
    sys.exit(0)


def main():
    p = argparse.ArgumentParser(prog="cp0-geiger", description="headless Geiger counter (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("read", help="integrate for a few seconds and report")
    rp.add_argument("--seconds", type=float, default=3.0)
    sub.add_parser("selftest", help="parsers and source choice, no hardware")
    a = p.parse_args()
    try:
        {"read": cmd_read, "selftest": cmd_selftest}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
