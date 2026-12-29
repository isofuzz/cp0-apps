#!/usr/bin/env python3
"""Headless JSON CLI for the gear app: what is plugged in, following the cp0 CLI convention.

    cp0-devices report          # (default) ~1 s: everything attached (USB with port and
                             # /dev node, Grove I2C Units, EXT caps) + the built-ins
                             # in one line. "summary" first is the answer; then
                             # "attached" [{name, where, use = the command or app
                             # that drives it}], "not_seen" (kit not attached).
                             # The SPI caps (CC1101, NFC) are probed once per boot;
                             # --deep probes them again
    cp0-devices usb             # USB only, instant (sysfs), raw ids for unknown ones
    cp0-devices grove [live|safe|uart|idle]   # the Grove port: live = 5 V + I2C on
                             # (the default; rescans), safe = 5 V off (plug/unplug
                             # freely), uart = for a Grove GPS / Unit IR, idle = back to
                             # the default if the board and battery are fine. No arg: mode
    cp0-devices radios          # every radio usable now: {present[], absent[], notes[]}
    cp0-devices doctor          # run each attached thing's quick/dry `use` action and
                             # say which would block and why (nothing transmits):
                             # checks [{item, action, ok, detail}], blocked []
    cp0-devices gps             # ~4 s: position (gpsd, else a USB GPS, else the LoRa cap's ttyS0)
    cp0-devices notify-add SYSPATH  # (used by the gear notifier service) post
                             # "+ name" as a Gh0st notice for a USB device just plugged in
    cp0-devices notify-remove SYSPATH  # (service) post "- name" when it is unplugged
    cp0-devices selftest        # headless assertions

It probes the real hardware (CP0_REAL=1 is the default). Set CP0_FAKE=1 for
the sample data; selftest checks both.
"""
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")
os.environ.setdefault("CP0_REAL", "1")     # on the device, probe real hardware

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_SDK = os.path.normpath(os.path.join(HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import gear  # noqa: E402

NOTICE_DIR = os.path.expanduser(os.environ.get("CP0_NOTICE_DIR") or "~/.local/state/gh0st/notify")
# A device is gone from /sys by the time its remove event fires, so its name is
# cached here on plug-in, keyed by the udev path, and read back on unplug.
NAME_CACHE = os.path.expanduser(os.environ.get("CP0_GEAR_NAME_CACHE") or "~/.cache/cp0/gear-plugged")


def _cache_key(syspath):
    return syspath.strip("/").replace("/", "_")[-80:]


def _cache_put(syspath, name):
    try:
        os.makedirs(NAME_CACHE, exist_ok=True)
        with open(os.path.join(NAME_CACHE, _cache_key(syspath)), "w") as f:
            f.write(name)
    except OSError:
        pass


def _cache_pop(syspath):
    p = os.path.join(NAME_CACHE, _cache_key(syspath))
    try:
        with open(p) as f:
            name = f.read().strip()
        os.unlink(p)
        return name or None
    except OSError:
        return None


def _post(title, body, tone="info"):
    """Write (replacing) the rolling gear.plugged notice the shell toasts."""
    import time
    os.makedirs(NOTICE_DIR, exist_ok=True)
    txt = "title=%s\nbody=%s\ntone=%s\ntime=%d\nopen=gear\n" % (title[:58], body[:118], tone, int(time.time()))
    tmp = os.path.join(NOTICE_DIR, ".gear.plugged")
    with open(tmp, "w") as f:
        f.write(txt)
    os.replace(tmp, os.path.join(NOTICE_DIR, "gear.plugged"))


def notify_add(syspath):
    """One Gh0st notice (a file the shell watches) for a USB device that just
    arrived, unless the gear app is open in front (it shows the change itself)
    or the toast is muted. The name is cached either way, so the matching
    unplug can name it."""
    if syspath.startswith("/devices/"):
        syspath = "/sys" + syspath                  # udev gives DEVPATH without /sys
    usb, _mode = gear.usb_now()
    vid = gear._read(os.path.join(syspath, "idVendor")).lower()
    pid = gear._read(os.path.join(syspath, "idProduct")).lower()
    dev = next((u for u in usb if u["id"] == "%s:%s" % (vid, pid)), None) if vid else None
    if dev is None:
        return {"ok": True, "posted": False, "why": "not an external device"}
    _cache_put(syspath, dev["name"])                # remember it for the unplug
    if not gear.plug_toast()[0]:
        return {"ok": True, "posted": False, "why": "muted"}
    if gear_in_front():
        return {"ok": True, "posted": False, "why": "gear is open"}
    body = dev["what"] if dev["known"] else "%s %s" % (dev["id"], dev["what"])
    if dev["blocked"]:
        body = "blocked by usbguard: " + body
    _post("+ %s" % dev["name"], body)
    return {"ok": True, "posted": True, "name": dev["name"]}


def notify_remove(syspath):
    """A Gh0st notice when a USB device we announced on plug-in is pulled out.
    Named from the plug-in cache (it is gone from /sys now); silent for a
    device we never cached, when muted, or while the gear app is open."""
    if syspath.startswith("/devices/"):
        syspath = "/sys" + syspath
    name = _cache_pop(syspath)
    if not name:
        return {"ok": True, "posted": False, "why": "not a tracked device"}
    on, on_remove = gear.plug_toast()
    if not on or not on_remove:
        return {"ok": True, "posted": False, "why": "muted"}
    if gear_in_front():
        return {"ok": True, "posted": False, "why": "gear is open"}
    _post("- %s" % name, "unplugged")
    return {"ok": True, "posted": True, "name": name}


def gear_in_front():
    """The gear app is running and not frozen (Gh0st freezes apps behind)."""
    pidf = os.path.expanduser("~/.cache/cp0/gear-app.pid")
    try:
        pid = int(open(pidf).read().strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    try:
        cg = open("/proc/%d/cgroup" % pid).read().strip().split("::", 1)[-1]
        ev = open("/sys/fs/cgroup%s/cgroup.events" % cg).read()
        return "frozen 1" not in ev
    except OSError:
        return True


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    os.environ["CP0_FAKE"] = "1"
    import importlib
    importlib.reload(gear)
    r = gear.report()
    ck("summary first", list(r)[:2] == ["ok", "summary"])
    ck("summary names the sample Alfa", "Alfa" in r["summary"])
    ck("attached well-formed", all({"kind", "name", "what", "where", "use"} <= set(a) for a in r["attached"]))
    ck("not_seen excludes attached", "Alfa" not in r["not_seen"] and "RTL-SDR" in r["not_seen"])
    m0 = gear.grove_mode()
    ck("grove toggle flips", gear.grove_toggle()[0] != m0)
    ck("grove toggle explicit", gear.grove_toggle("safe")[0] == "safe")
    ck("grove idle -> live", gear.grove_toggle("idle")[0] == "live")
    ck("grove poll sees the sample unit", [u["unit"] for u in gear.grove_poll()] == ["ENV Pro"])
    rd = gear.radios()
    ck("radios shape", rd["present"] and isinstance(rd["notes"], list))
    sys.path.insert(0, HERE)
    import main as M
    rows = M.rows_for(r, show_all=False)
    ck("ui rows: grove + usb rows + attached", rows[0][0] == "grove" and rows[1] == ("usb", "hub mode")
       and any(x[0] == "item" for x in rows))
    ck("ui rows all: absent kit listed", any(x[0] == "absent" for x in M.rows_for(r, show_all=True)))
    ck("diff names new items", M.diff(set(), {"Alfa AWUS036ACM"}) == [("+", "Alfa AWUS036ACM")])
    doc = gear.doctor()
    ck("doctor shape", {"ok", "attached", "checks", "blocked"} <= set(doc)
       and all({"item", "action", "ok", "detail"} <= set(c) for c in doc["checks"]))
    ck("doctor use-app parse", gear._use_apps("cp0-tool signals scan; cp0-tool tags read") == ["signals", "tags"])
    # USB Wi-Fi: every kit row's driver has a quirks entry, the kit names any
    # adapter as "seen", and the shared adapter picker passes its offline checks
    import re
    import mt7612u
    drvs = [m.group(1) for *_x, w in gear.WIFI_KIT for m in [re.search(r"\((\w+)\)", w)] if m]
    ck("wifi kit drivers all have quirks", drvs and all(mt7612u.quirks_for(d)["known"] for d in drvs))
    ck("wifi kit ids unique", len({(v, p) for v, p, *_x in gear.WIFI_KIT}) == len(gear.WIFI_KIT))
    ck("any wifi adapter counts as the kit item",
       "rtl8812au (e.g. awus036ach)" in dict(gear.KIT)["USB Wi-Fi adapter"])
    ck("wifi note from quirks", "unreliable" in gear._wifi_note("mt7921u"))
    ck("adapter picker selftest", mt7612u.selftest()["ok"])
    # plug-in toast: toggle persists, and the plug/unplug name cache round-trips
    import tempfile
    global NAME_CACHE
    td = tempfile.mkdtemp(prefix="gear-toast-")
    gear.TOAST_CFG, NAME_CACHE = os.path.join(td, "toast.json"), os.path.join(td, "cache")
    ck("toast default on", gear.plug_toast() == (True, True))
    gear.set_plug_toast(False)
    ck("toast toggle off persists", gear.plug_toast()[0] is False)
    gear.set_plug_toast(True)
    _cache_put("/sys/devices/x/1-2", "Alfa AWUS036ACM")
    ck("name cache round-trips", _cache_pop("/sys/devices/x/1-2") == "Alfa AWUS036ACM")
    ck("name cache pops once", _cache_pop("/sys/devices/x/1-2") is None)
    ck("unplug of untracked device is silent", notify_remove("/sys/devices/x/9-9")["posted"] is False)
    os.environ.pop("CP0_FAKE", None)
    importlib.reload(gear)
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks), "checks": checks}


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else "report"
    try:
        if cmd in ("report", "list", "state"):
            d = dict(gear.report(deep="--deep" in args), mode=gear.mode())
        elif cmd == "usb":
            usb, m = gear.usb_now()
            d = {"ok": True, "usb_switch": gear.USB_SWITCH.get(m, m), "usb": usb}
        elif cmd == "grove":
            note = ""
            if len(args) > 1:
                if args[1] not in ("live", "i2c", "safe", "uart", "idle"):
                    raise ValueError("grove live|safe|uart|idle")
                _m, note = gear.grove_toggle(args[1])
            mode = gear.grove_mode()
            route = gear.grove_route()
            d = {"ok": not note.startswith("in use") and "unplug" not in note, "hotplug": mode, "route": route}
            if note:
                d["note"] = note
            if mode == "live":
                g = gear._grove()
                d["units"] = [{"name": u["unit"], "addr": u["addr"], "use": u["use"]} for u in g["units"]]
            d["meaning"] = {"safe": "Grove off the bus and 5 V off: plug or unplug Grove Units now",
                            "live": ("Units powered and readable on their own bus: plug any time"
                                     if route == "gpio" else
                                     "Units powered and on the keyboard's bus: go safe before plugging or unplugging"),
                            "uart": "5 V on, Grove pins on UART (GPS / Unit IR)",
                            "missing": "no Grove power switch: the power expander didn't start"}.get(mode, mode)
        elif cmd in ("doctor", "selfcheck"):
            d = gear.doctor(deep="--deep" in args)
        elif cmd == "gps":
            d = gear.gps_fix()
        elif cmd == "radios":
            d = dict({"ok": True, "mode": gear.mode()}, **gear.radios())
        elif cmd == "notify-add" and len(args) > 1:
            d = notify_add(args[1])
        elif cmd == "notify-remove" and len(args) > 1:
            d = notify_remove(args[1])
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "unknown command: %s (report, usb, grove, radios, doctor)" % cmd}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.stdout.flush()
        os._exit(1)
    print(json.dumps(d, ensure_ascii=False))
    sys.stdout.flush()
    os._exit(0 if d.get("ok") else 1)        # a probe thread stuck in a driver can't hold us


if __name__ == "__main__":
    main()
