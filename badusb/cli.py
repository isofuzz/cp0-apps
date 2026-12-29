#!/usr/bin/env python3
"""badusb headless CLI, following the cp0 JSON convention.

Reuses the transport-agnostic core (hidkeys.py in the SDK, via badusb.py) for
parsing. The GUI (main.py) is not run and the USB gadget is never touched:
this CLI only parses and reports. Prints one JSON object per run, exits
non-zero on failure.

    cp0-badusb state                 # mode, backend status, demo list
    cp0-badusb parse                 # parse the first demo, print its steps
    cp0-badusb parse --demo browser  # parse one demo by id
    cp0-badusb parse --script "STRING hi\\nENTER"  # parse arbitrary text
    cp0-badusb selftest              # headless assertions on parsing + safety

CP0_HEADLESS=1 is forced. CP0_REAL is deliberately left unset: this CLI never
binds a gadget or types. The only thing that ever sends real keystrokes is
main.py's confirm+arm screen, on the device. Only use badusb against your own
computers.
"""
import argparse
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import badusb as B  # noqa: E402


def _script_for(args):
    if args.script is not None:
        return args.script.replace("\\n", "\n")
    d = B.demo_by_id(args.demo) if args.demo else B.DEMOS[0]
    if d is None:
        raise ValueError("no such demo: %s" % args.demo)
    return d["script"]


def _selftest():
    """Headless assertions: key/modifier mapping, named keys, string/delay
    parsing, the shipped demos, and that a headless run never reaches the real
    gadget path. Prints {ok,passed,total,checks}."""
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # --- character -> keycode mapping (US layout)
    ck("char: 'a' no shift", B.char_to_keycode("a") == (0x04, False))
    ck("char: 'A' needs shift", B.char_to_keycode("A") == (0x04, True))
    ck("char: '1' no shift", B.char_to_keycode("1") == (0x1E, False))
    ck("char: '!' needs shift, same code as '1'", B.char_to_keycode("!") == (0x1E, True))
    ck("char: unsupported -> None", B.char_to_keycode("é") is None)

    # --- combo parsing: modifiers + a final key
    gui_r = B.parse_script("GUI r")[0]
    ck("combo: GUI r is one step", gui_r["kind"] == "combo")
    ck("combo: GUI r mods", gui_r["mods"] == ["gui"])
    ck("combo: GUI r keycode is 'r'", gui_r["keycode"] == B.US_LAYOUT["r"][0])
    ck("combo: GUI r modbyte", gui_r["modbyte"] == B.MODIFIER_BITS["gui"])
    ck("combo: GUI r label", gui_r["label"] == "GUI + r")

    ctrl_alt_del = B.parse_script("CTRL ALT DEL")[0]
    ck("combo: CTRL ALT DEL mods", set(ctrl_alt_del["mods"]) == {"ctrl", "alt"})
    ck("combo: CTRL ALT DEL keycode is named DELETE",
       ctrl_alt_del["keycode"] == B.NAMED_KEYS["DELETE"])

    enter = B.parse_script("ENTER")[0]
    ck("combo: bare ENTER", enter["kind"] == "combo" and enter["keycode"] == 0x28
       and enter["mods"] == [])

    shift_a = B.parse_script("SHIFT a")[0]
    ck("combo: SHIFT a needs shift modifier", "shift" in shift_a["mods"])
    ck("combo: SHIFT a modbyte includes shift bit",
       shift_a["modbyte"] & B.MODIFIER_BITS["shift"])

    gui_alone = B.parse_script("GUI")[0]
    ck("combo: bare GUI has no keycode", gui_alone["kind"] == "combo"
       and gui_alone.get("keycode") is None and gui_alone["mods"] == ["gui"])

    # --- STRING / DELAY / REM / blank
    s = B.parse_script("STRING Hello World")[0]
    ck("string: text kept verbatim", s["kind"] == "string" and s["text"] == "Hello World")

    d = B.parse_script("DELAY 250")[0]
    ck("delay: ms parsed as int", d["kind"] == "delay" and d["ms"] == 250)

    rem = B.parse_script("REM a comment\n\nENTER")
    ck("rem + blank: dropped, only ENTER remains", len(rem) == 1 and rem[0]["kind"] == "combo")

    bad = B.parse_script("FROBNICATE")[0]
    ck("unknown key: flagged as an error step", bad["kind"] == "error")
    ck("unknown key: never crashes has_errors()", B.has_errors([bad]) is True)

    # --- reports: each key press is followed by its all-zero release
    ops = B.steps_to_reports(B.parse_script("GUI r\nDELAY 10\nSTRING hi"))
    reports = [o for o in ops if o[0] == "report"]
    ck("reports: GUI r + 'hi' = 3 presses + 3 releases", len(reports) == 6)
    ck("reports: every report is 8 bytes", all(len(p) == 8 for _, p in reports))
    ck("reports: releases are all-zero", reports[1][1] == bytes(8))
    ck("reports: GUI r modifier byte is set", reports[0][1][0] == B.MODIFIER_BITS["gui"])
    ck("reports: delay kept in order", ops[2][0] == "delay" and ops[2][1] == 10)

    # --- shipped demos: all benign scripts must parse cleanly
    for dmo in B.DEMOS:
        st = B.parse_script(dmo["script"])
        ck("demo '%s' parses with no errors" % dmo["id"], not B.has_errors(st) and len(st) > 0)

    # --- custom text: STRING-only, no auto key presses added
    cst = B.parse_script(B.custom_script("hello there"))
    ck("custom: exactly one STRING step", len(cst) == 1 and cst[0]["kind"] == "string")
    ck("custom: no auto ENTER or GUI added", cst[0]["text"] == "hello there")

    # --- mode / backend checks never raise, and agree with the env
    ck("mode: sample headless with no CP0_REAL", B.mode() == "sample")
    ck("backend_ready: callable, boolean, no crash", isinstance(B.backend_ready(), bool))
    ck("backend_status: 'sample' when headless", B.backend_status() == "sample")

    # --- the one rule that matters: headless never reaches the real gadget path
    sample_steps = B.parse_script("GUI r\nDELAY 5\nSTRING hi\nENTER")
    orig_real = B._run_real
    called = {"hit": False}

    def _trap(*a, **kw):
        called["hit"] = True
        raise AssertionError("real gadget path invoked while headless")
    B._run_real = _trap
    try:
        r = B.run_payload(sample_steps)
    finally:
        B._run_real = orig_real
    ck("headless run_payload never calls the real gadget path", called["hit"] is False)
    ck("headless run_payload is marked simulated", r.get("simulated") is True)
    ck("headless run_payload typed every non-error step",
       r.get("typed") == sum(1 for s in sample_steps if s["kind"] != "error"))

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-badusb", description="USB HID injector (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    pp = sub.add_parser("parse")
    g = pp.add_mutually_exclusive_group()
    g.add_argument("--demo", help="demo id (see 'state' for the list)")
    g.add_argument("--script", help="raw Ducky-style script text ('\\n' for newlines)")
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            d = {"ok": True, "mode": B.mode(), "backend": B.backend_status(),
                 "demos": [{"id": x["id"], "name": x["name"], "desc": x["desc"]} for x in B.DEMOS]}
        elif a.cmd == "parse":
            script = _script_for(a)
            steps = B.parse_script(script)
            d = {"ok": True, "script": script, "count": len(steps), "steps": steps,
                 "errors": sum(1 for s in steps if s["kind"] == "error")}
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
