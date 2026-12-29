#!/usr/bin/env python3
"""usbsee headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/usbsee/usbsee.py. Prints one JSON object per
run and exits non-zero on failure.

    cp0-usbcheck state      # mode (real|sample)
    cp0-usbcheck list       # every USB device, decoded and judged
    cp0-usbcheck selftest   # assertions on classification, reads nothing

CP0_HEADLESS=1 is forced. Without CP0_REAL=1 the sample bus is used. With it,
`list` reads the real /sys/bus/usb/devices (read-only; nothing is written to any
device and nothing is mounted).
"""
import json
import os
import sys

os.environ["CP0_HEADLESS"] = "1"

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import usbsee as U  # noqa: E402


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # classification is the whole point: get the BadUSB signature right
    ck("classify: storage+HID is BADUSB/ALERT",
       U.classify(["08", "03"], "Flash Disk", "") == ("BADUSB", "ALERT",
       "one device is BOTH storage and a keyboard"))
    ck("classify: HID+storage order-independent",
       U.classify(["03", "08"], "x", "")[0] == "BADUSB")
    ck("classify: lone HID is SUSPECT",
       U.classify(["03"], "Keyboard", "")[:2] == ("HID", "SUSPECT"))
    ck("classify: a real keyboard's vid/pid stays SUSPECT",
       U.classify(["03"], "KB216", "", "413c", "2113")[:2] == ("HID", "SUSPECT"))
    ck("classify: lone HID from a known BadUSB controller is ALERT",
       U.classify(["03"], "Digispark", "", "16c0", "27db")[:2] == ("BADUSB", "ALERT"))
    ck("classify: known controller is matched case-insensitively",
       U.classify(["03"], "x", "", "16C0", "27DB")[:2] == ("BADUSB", "ALERT"))
    ck("classify: known controller idle (no HID yet) is SUSPECT",
       U.classify(["ff"], "DFU", "", "03eb", "2403")[:2] == ("BADUSB", "SUSPECT"))
    ck("classify: storage+HID stays ALERT even from an unknown id",
       U.classify(["08", "03"], "x", "", "dead", "beef")[:2] == ("BADUSB", "ALERT"))
    ck("classify: storage only is CLEAR",
       U.classify(["08"], "Ultra", "")[:2] == ("STORAGE", "CLEAR"))
    ck("classify: hub only is CLEAR",
       U.classify(["09"], "Hub", "")[:2] == ("HUB", "CLEAR"))
    ck("classify: webcam (video+audio) is CLEAR/OTHER",
       U.classify(["0e", "01"], "Cam", "")[1] == "CLEAR")
    ck("classify: empty is CLEAR", U.classify([], "", "")[1] == "CLEAR")

    devs = U.sample_devices()
    ck("sample: five devices", len(devs) == 5)
    badusb = [d for d in devs if d["flag"] == "BADUSB"]
    ck("sample: two BADUSB (storage+HID and a known controller)", len(badusb) == 2)
    storage_hid = [d for d in badusb if set(d["iface_names"]) == {"keyboard/HID", "storage"}]
    ck("sample: one BADUSB shows both interfaces", len(storage_hid) == 1)
    ck("sample: the Digispark is flagged by its id, not its interfaces",
       any(d["flag"] == "BADUSB" and d["level"] == "ALERT" and d["ifaces"] == ["03"]
           for d in devs))
    ck("sample: overall ALERT", U.overall(devs) == "ALERT")
    ck("sample: hub and stick are CLEAR",
       all(d["level"] == "CLEAR" for d in devs if d["flag"] in ("HUB", "STORAGE")))

    # interface class names decode
    ck("names: 03 is keyboard/HID", U.CLASS_NAMES["03"] == "keyboard/HID")
    ck("names: 08 is storage", U.CLASS_NAMES["08"] == "storage")

    # a benign stick with ONLY storage never alerts, even named oddly
    ck("benign: a stick named 'keyboard' with only MSC is still CLEAR",
       U.classify(["08"], "keyboard-themed stick", "")[1] == "CLEAR")

    ck("headless: mode is sample", U.mode() == "sample")

    # the shield must be a safe no-op headless (never shells out under test)
    sh = U.Shield()
    ck("shield: no-op under headless", sh.enter() is False and sh.available is False)
    sh.exit()
    ck("shield: stays inactive after a no-op enter/exit", sh.active is False)

    # shield restore logic against a stubbed sudo (no shelling out)
    import types
    calls = []
    world = {"ap": "0", "guard": "inactive", "fail": set()}

    def fake_sudo(*args, timeout=8):
        calls.append(args)
        key = " ".join(args)
        if any(f in key for f in world["fail"]):
            if "RAISE" in world["fail"]:
                raise OSError("boom")
            return types.SimpleNamespace(returncode=1, stdout="", stderr="denied")
        if args[:2] == ("systemctl", "is-active"):
            return types.SimpleNamespace(returncode=0, stdout=world["guard"] + "\n", stderr="")
        if args[:2] == ("systemctl", "stop"):
            world["guard"] = "inactive"
        if args[:2] == ("systemctl", "start"):
            world["guard"] = "active"
        if args[0] == "sh":
            world["ap"] = args[2].split()[1]
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")
    saved = (U._sudo, U._fake, U.Shield._read_autoprobe)
    U._sudo, U._fake = fake_sudo, (lambda: False)
    U.Shield._read_autoprobe = staticmethod(lambda: world["ap"])
    try:
        s1 = U.Shield()
        ok1 = s1.enter()
        s1.exit()
        ck("shield: autoprobe already 0 stays 0, usbguard not started",
           ok1 and world["ap"] == "0" and world["guard"] == "inactive"
           and not any(c[0] == "sh" for c in calls))
        world.update(ap="1", guard="active")
        s2 = U.Shield()
        ck("shield: enter pauses guard + autoprobe 0",
           s2.enter() and world["ap"] == "0" and world["guard"] == "inactive")
        ck("shield: exit restores the original 1 + guard", s2.exit() and world["ap"] == "1"
           and world["guard"] == "active" and not s2.active)
        world["fail"] = {"printf 0", "RAISE"}
        s3 = U.Shield()
        ck("shield: exception after pausing usbguard rolls it back",
           s3.enter() is False and world["guard"] == "active" and not s3.active)
        world["fail"] = set()
        s4 = U.Shield()
        s4.enter()
        world["fail"] = {"start usbguard"}
        ck("shield: failed restore reported, stays active for retry",
           s4.exit() is False and s4.active and "usbguard" in s4.err)
        world["fail"] = set()
        ck("shield: retry restores", s4.exit() and world["guard"] == "active" and not s4.active)
    finally:
        U._sudo, U._fake = saved[0], saved[1]
        U.Shield._read_autoprobe = saved[2]

    # whitelist rule editing (pure text ops on usbguard's rules.conf)
    base = U._SAMPLE_RULES
    ck("whitelist: sample parses one trusted device",
       len(U.parse_trusted(base)) == 1)
    added = U.insert_trusted(base, "413c", "2113", "", "Dell KB216")
    ck("whitelist: insert adds the device",
       any(t["pid"] == "2113" for t in U.parse_trusted(added)))
    ck("whitelist: a trusted allow rule sits ABOVE the HID block rule",
       added.index("413c:2113") < added.index("block with-interface"))
    ck("whitelist: insert is idempotent",
       U.insert_trusted(added, "413c", "2113", "", "x") == added)
    ck("whitelist: serial is matched, so two units differ",
       len(U.parse_trusted(U.insert_trusted(added, "413c", "2113", "SNX", "2nd"))) == 3)
    removed = U.remove_trusted(added, "413c", "2113", "")
    ck("whitelist: forget removes just that device",
       not any(t["pid"] == "2113" and not t["serial"] for t in U.parse_trusted(removed)))
    ck("whitelist: a label with # or quotes is sanitised",
       '#' not in U.trusted_rule("1", "2", "", 'ev"il#tag')[len("allow id 1:2   # usbsee: "):])
    ck("whitelist: Guard is a safe fake headless (no sudo)",
       U.Guard().active() is True and len(U.Guard().list_trusted()) == 1)

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "state":
            d = {"ok": True, "mode": U.mode(), "usb_root": U.USB_ROOT}
        elif cmd == "list":
            devs = U.sample_devices() if U.mode() == "sample" else U.enumerate_devices()
            d = {"ok": True, "mode": U.mode(), "level": U.overall(devs),
                 "count": len(devs), "devices": devs,
                 "flagged": [x for x in devs if x["flag"] in ("BADUSB", "HID")]}
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "usage: cli.py state|list|selftest"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
