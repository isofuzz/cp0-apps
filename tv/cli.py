#!/usr/bin/env python3
"""tv JSON CLI. Uses tv.py (adb control of an Android TV); the GUI is not run.
Prints one JSON object. Exit status: 0 ok, 1 failure, 2 not configured.

    cp0-tv state                 # ready | unauthorized | offline | absent | no-adb
    cp0-tv connect               # adb connect to the TV
    cp0-tv press up|down|left|right|center|back|home|volup|voldown|mute|power|playpause|...
    cp0-tv launch netflix|max|jellyfin|moonlight|steamlink    (or a package name)
    cp0-tv type "the office"     # type into the focused text field
    cp0-tv apps                  # which of the known apps are installed

CP0_HEADLESS=1 and CP0_REAL=1 are set so it runs adb without a screen. Needs
TV_ADDR in ~/.config/cp0/settings. CP0_FAKE=1 returns sample results.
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
    spec = importlib.util.spec_from_file_location("tv_mod", os.path.join(_HERE, "tv.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    p = argparse.ArgumentParser(prog="cp0-tv", description="Android TV remote over adb, JSON output")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sub.add_parser("connect")
    sub.add_parser("apps")
    sp = sub.add_parser("press"); sp.add_argument("key")
    sl = sub.add_parser("launch"); sl.add_argument("app")
    st = sub.add_parser("type"); st.add_argument("text", nargs="+")
    a = p.parse_args()

    T = _load()
    if not T.FAKE and not T.addr_set():
        print(T.NEED_ADDR, file=sys.stderr)
        sys.exit(2)
    try:
        if a.cmd == "state":
            d = {"ok": True, "state": T.state()}
        elif a.cmd == "connect":
            s, m = T.connect()
            d = {"ok": s == "ready", "state": s, "message": m}
        elif a.cmd == "apps":
            present = T.installed_packages()
            d = {"ok": True, "apps": [{"key": k, "label": lbl, "package": pkg,
                                       "installed": pkg in present} for (k, lbl, pkg) in T.APPS]}
        elif a.cmd == "press":
            ok, m = T.press(a.key)
            d = {"ok": ok, "key": a.key, "message": m}
        elif a.cmd == "launch":
            pkg = dict((lbl, pkg) for (_, lbl, pkg) in T.APPS).get(a.app, a.app)
            ok, m = T.launch(pkg)
            d = {"ok": ok, "package": pkg, "message": m}
        elif a.cmd == "type":
            ok, m = T.type_text(" ".join(a.text))
            d = {"ok": ok, "message": m}
        else:  # pragma: no cover
            d = {"ok": False, "error": "unknown command"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
