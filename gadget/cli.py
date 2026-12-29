#!/usr/bin/env python3
"""Headless CLI for the usb app (cp0 convention). Thin wrapper over usbctl.py
(the privileged engine), which it runs via sudo.

  cp0-gadget status
  cp0-gadget stick [ro]
  cp0-gadget eth [--share] [--rndis]
  cp0-gadget serial
  cp0-gadget stop
  cp0-gadget stick-reset [MB]   erase the drive (new blank image)
  cp0-gadget selftest
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CTL = os.path.join(HERE, "usbctl.py")
sys.path.insert(0, os.path.join(HERE, "..", "sdk", "python"))


def ctl(args):
    r = subprocess.run(["sudo", "-n", "python3", CTL, *args], capture_output=True, text=True)
    sys.stdout.write(r.stdout)
    if r.returncode and r.stderr:
        sys.stderr.write(r.stderr)
    return r.returncode


def selftest():
    checks = []

    def ck(n, c):
        checks.append({"check": n, "ok": bool(c)})
    try:
        import cp0gadget as g
        ck("cp0gadget imports", True)
        ck("udc present", g.udc_name() is not None)
        ck("Gadget builds", hasattr(g.Gadget("x"), "add_mass_storage"))
        # status via the engine round-trips JSON
        r = subprocess.run(["sudo", "-n", "python3", CTL, "status"], capture_output=True, text=True)
        d = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
        ck("status returns json", d.get("ok") is True)
        ck("status has udc_state", "udc_state" in d)
        ck("no stray gadget bound", d.get("mode") in (None, "stick", "eth", "serial", "other"))
    except Exception as e:  # noqa: BLE001
        ck("exception: %s" % e, False)
    passed = sum(c["ok"] for c in checks)
    print(json.dumps({"ok": passed == len(checks), "passed": passed, "total": len(checks), "checks": checks}))
    return 0 if passed == len(checks) else 1


def main(argv):
    cmd = argv[0] if argv else "status"
    if cmd == "selftest":
        return selftest()
    if cmd in ("status", "stick", "eth", "serial", "stop", "stick-init", "stick-reset"):
        return ctl(argv)
    print(json.dumps({"ok": False, "error": "unknown command: %s" % cmd}))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
