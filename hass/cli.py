#!/usr/bin/env python3
"""home JSON CLI. Uses ha.py (manifest discovery, live states, service calls);
the GUI is not run. Prints one JSON object. Exit status: 0 ok, 1 failure,
2 not configured.

    cp0-hass list                         # discovered entities and live state
    cp0-hass ask <words...>               # ask Home Assistant's conversation agent
    cp0-hass toggle <entity> --yes        # flip a switch/light/fan/humidifier
    cp0-hass set <entity> <value> --yes   # number.set_value, or humidifier target humidity
    cp0-hass mode <entity> <mode> --yes   # humidifier.set_mode

`ask` sends text to Home Assistant's own conversation agent (/api/conversation/
process), the same brain the GUI's talk mode uses. A question ("what's the
humidity") only reads; a command ("turn on the lamp") actuates, so word it as
you mean it.

Every write changes a real device, so it needs --yes. CP0_HEADLESS=1 and
CP0_REAL=1 are set so it talks to Home Assistant without a screen. Needs
HOME_URL in ~/.config/cp0/settings and a token in ~/.config/cp0/tokens/ha-token.
"""
import argparse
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

import ha  # noqa: E402


def _out(obj):
    print(json.dumps(obj))
    sys.exit(0 if obj.get("ok") else 1)


def _need_url():
    if not ha.FAKE and not ha.url_set():
        print(ha.NEED_URL, file=sys.stderr)
        sys.exit(2)


def _find(entity):
    d = ha.fetch()
    for _area, items in d["areas"]:
        for it in items:
            if it["entity_id"] == entity:
                return it
    return None


def cmd_list(_a):
    d = ha.fetch()
    ents = []
    for _area, items in d["areas"]:
        for it in items:
            st = it.get("state") or {}
            ents.append({"entity_id": it["entity_id"], "name": ha.short_name(it),
                         "area": it.get("area"), "domain": it.get("domain"),
                         "state": st.get("state"), "attributes": st.get("attributes", {})})
    _out({"ok": bool(d.get("ok")), "error": d.get("error"), "demo": ha.FAKE,
          "count": len(ents), "entities": ents})


def cmd_ask(a):
    text = " ".join(a.words).strip()
    if not text:
        _out({"ok": False, "error": "nothing to ask"})
    r = ha.converse(text)
    _out({"ok": bool(r.get("ok")), "said": text, "speech": r.get("speech"),
          "conversation_id": r.get("conversation_id"), "offline": r.get("offline", False)})


def cmd_toggle(a):
    if not a.yes:
        _out({"ok": False, "error": "refused: this changes a real device, re-run with --yes"})
    _out({"ok": bool(ha.toggle(a.entity)), "entity": a.entity, "action": "toggle"})


def cmd_set(a):
    if not a.yes:
        _out({"ok": False, "error": "refused: this changes a real device, re-run with --yes"})
    try:
        val = float(a.value)
    except ValueError:
        _out({"ok": False, "error": "value must be a number"})
    it = _find(a.entity)
    dom = it.get("domain") if it else a.entity.split(".", 1)[0]
    if dom == "humidifier":
        ok = ha.set_humidity(a.entity, int(val))
    else:
        ok = ha.set_number(a.entity, int(val) if val == int(val) else val)
    _out({"ok": bool(ok), "entity": a.entity, "value": a.value, "domain": dom})


def cmd_mode(a):
    if not a.yes:
        _out({"ok": False, "error": "refused: this changes a real device, re-run with --yes"})
    _out({"ok": bool(ha.set_mode(a.entity, a.mode)), "entity": a.entity, "mode": a.mode})


def main():
    p = argparse.ArgumentParser(prog="cp0-hass", description="Home Assistant remote, JSON output")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="discovered entities and live state")
    sp = sub.add_parser("ask", help="ask Home Assistant's conversation agent")
    sp.add_argument("words", nargs="+")
    sp = sub.add_parser("toggle", help="flip a switch/light/fan/humidifier (--yes)")
    sp.add_argument("entity")
    sp.add_argument("--yes", action="store_true")
    sp = sub.add_parser("set", help="number value, or humidifier target humidity (--yes)")
    sp.add_argument("entity")
    sp.add_argument("value")
    sp.add_argument("--yes", action="store_true")
    sp = sub.add_parser("mode", help="humidifier mode, e.g. normal/auto (--yes)")
    sp.add_argument("entity")
    sp.add_argument("mode")
    sp.add_argument("--yes", action="store_true")
    a = p.parse_args()
    _need_url()
    try:
        {"list": cmd_list, "ask": cmd_ask, "toggle": cmd_toggle,
         "set": cmd_set, "mode": cmd_mode}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
