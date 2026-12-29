#!/usr/bin/env python3
"""alerts JSON CLI. Uses ntfy.py (the reader and seen state); the GUI is not
run. Read-only. Prints one JSON object. Exit status: 0 ok, 1 failure,
2 not configured.

    cp0-alerts list [--window all|7d|30d]   # recent notifications, newest first
    cp0-alerts seen                          # mark everything shown as seen

CP0_HEADLESS=1 and CP0_REAL=1 are set so it talks to the server without a
screen. Needs ALERTS_URL in ~/.config/cp0/settings and a token in
~/.config/cp0/tokens/ntfy-token.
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
    spec = importlib.util.spec_from_file_location("ntfy_mod", os.path.join(_HERE, "ntfy.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _need_url(nt):
    if not nt.FAKE and not nt.url_set():
        print(nt.NEED_URL, file=sys.stderr)
        sys.exit(2)


def cmd_list(a):
    nt = _load()
    _need_url(nt)
    d = nt.fetch(a.window)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


def cmd_seen(_a):
    nt = _load()
    _need_url(nt)
    d = nt.fetch()
    mx = nt.mark_seen(d.get("msgs", [])) if d.get("ok") else 0
    print(json.dumps({"ok": d.get("ok", False), "marked_through": mx,
                      "count": len(d.get("msgs", []))}))
    sys.exit(0 if d.get("ok") else 1)


def main():
    p = argparse.ArgumentParser(prog="cp0-alerts", description="ntfy inbox as JSON (read-only)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("list", help="recent notifications")
    sp.add_argument("--window", default="all")
    sub.add_parser("seen", help="mark everything shown as seen")
    a = p.parse_args()
    try:
        {"list": cmd_list, "seen": cmd_seen}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
