#!/usr/bin/env python3
"""logic headless CLI (cp0 JSON convention).

Reuses apps/logic/la.py (sigrok-cli for the Bitmagic fx2lafw / a Tigard as a slow
analyzer). GUI capture is the `logic` launcher app; this CLI is the dry check.
Run with CP0_HEADLESS=0 (it reads the real USB bus, no framebuffer).

    cp0-tool logic state   # is an analyzer plugged in, and is the fx2 firmware there

Reports without driving the bus, so it never blocks a capture that's running.
"""
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "0")
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
import la  # noqa: E402


def cmd_state(_a):
    st = la.detect()
    ok = st.present
    fw = la.firmware_ok()
    blocked = ok and st.driver == "fx2lafw" and not fw
    out = {"ok": bool(ok), "present": bool(ok), "analyzer": st.analyzer if ok else None,
           "driver": st.driver, "tigard_on_bus": bool(st.tigard), "fx2_firmware": bool(fw)}
    if not ok:
        out["note"] = ("no logic analyzer on USB. Plug the Bitmagic (fx2lafw, 1d50:608c) "
                       "or use a Tigard as a slow analyzer. Then the `logic` app captures.")
    elif blocked:
        out["ok"] = False
        out["note"] = ("the fx2lafw host firmware is missing: `sudo apt install "
                       "sigrok-firmware-fx2lafw`, then replug. Capture in the `logic` app.")
    else:
        out["note"] = "ready; capture in the `logic` launcher app (sigrok)."
    print(json.dumps(out))
    sys.exit(0 if out["ok"] else 1)


def main():
    import argparse
    ap = argparse.ArgumentParser(prog="logic")
    sub = ap.add_subparsers(dest="cmd")
    sp = sub.add_parser("state", help="is an analyzer attached and ready (default)")
    sp.set_defaults(fn=cmd_state)
    a = ap.parse_args()
    (getattr(a, "fn", None) or cmd_state)(a)


if __name__ == "__main__":
    main()
