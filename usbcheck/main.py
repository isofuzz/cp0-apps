#!/usr/bin/env python3
"""usbcheck: see what a USB device really is, and decide whether to trust it.

A flash drive should be just storage. A BadUSB -- a booby-trapped stick, an
O.MG cable, a Rubber Ducky -- also pretends to be a keyboard so it can type
commands the moment it is plugged in. The Zero runs an always-on usbguard LOCK
that blocks any USB keyboard/HID device (incl. at the login screen); usbsee is
where you see devices, inspect a blocked one safely, and whitelist the ones you
trust.

  idle       what this does, the lock state, and "space to watch"
  watching   every device, its BadUSB judgment, and whether the lock allows it
  detail     enter on a device: ids, interfaces; a = trust, x = forget
  whitelist  w: the devices you've trusted; x forget, L lock on/off
  s          shield: pause the lock + stop drivers binding, to inspect safely
  ? help     the idea in plain words, with the ethics line
  v          the raw device list

It reads the host side: keep the left-edge USB-SW switch in its default (Host)
position and plug the device into the left USB-C or the USB-A port (both on the
internal hub; the right USB-C charges, and is the device port in Slave). It
only reads /sys; it never writes to the device and never mounts it.

The LOCK (usbguard) is always on and does the protecting. usbsee's SHIELD is a
manual inspect mode (press s): it pauses the lock and disables USB driver
auto-binding, so you can plug an unknown device, read every interface, and have
it bind nothing -- it can't type or mount. Restored on exit.

Preview:
    tools/cp0-preview apps/usbsee "space wait:2 enter esc w esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import usbsee as U

W, H = cp0.W, cp0.H

ABOUT = (
    "usbwatch tells you what a USB device really is, and lets you decide what to "
    "trust.\n\n"
    "Every USB device announces 'interfaces' -- storage, a keyboard, audio, a "
    "webcam. A plain flash drive announces storage and nothing else. A BadUSB -- "
    "a booby-trapped stick, an O.MG cable, a Rubber Ducky -- also announces a "
    "keyboard, so the instant you plug it in it can type commands as if it were "
    "you.\n\n"
    "THE LOCK: the Zero runs usbguard, always on. It blocks any USB device that "
    "presents a keyboard/HID interface -- including at the login screen -- and "
    "allows everything else (flash drives, SDR, radios, MIDI). So a Rubber Ducky "
    "can't type even if you're away from the device.\n\n"
    "usbwatch reads every interface each device claims and judges it:\n"
    "CLEAR: ordinary -- storage, a hub, a webcam.\n"
    "SUSPECT: a lone keyboard/HID.\n"
    "ALERT: storage AND a keyboard at once, or a lone keyboard whose USB id is a "
    "known keystroke-injection controller (Digispark, Malduino, Ducky-style). It "
    "beeps.\n\n"
    "TRUST: if a blocked device is one you actually want -- your own USB keyboard "
    "-- open it and add it to the whitelist; the lock then allows it. The "
    "whitelist screen lets you forget a device, or switch the whole lock off.\n\n"
    "SHIELD: a manual inspect mode. It pauses the lock and stops drivers "
    "binding, so you can plug something sketchy, read every interface here, and "
    "have it DO nothing (can't type, can't mount). Restored when you leave.\n\n"
    "This reads the HOST side: keep the left-edge USB-SW switch in its default "
    "position and use the left USB-C or the USB-A port (the right USB-C is for "
    "charging, and only carries data in Slave mode). usbwatch only reads "
    "/sys; it never writes to the device or mounts it.\n\n"
    "Ethics: use it to check devices before you trust them on your own machines."
)

SHIELD_KEY = ("s", "shield on or off (pauses the lock)")
KEYS = {
    "idle": [("space", "start watching"),
             ("w", "whitelist"), SHIELD_KEY],
    "watching": [("up/down", "pick a device"),
                 ("enter", "open its detail"),
                 ("w", "whitelist"), SHIELD_KEY,
                 ("m", "mute or unmute the alarm"),
                 ("v", "raw list of devices"),
                 ("esc", "stop watching")],
    "detail": [("a", "trust this device"),
               ("x", "forget it (if trusted)"), SHIELD_KEY],
    "whitelist": [("up/down", "pick an entry"),
                  ("x", "forget it"),
                  ("L", "lock on or off"), SHIELD_KEY],
}

LVL_COL = {"CLEAR": cp0.GOOD, "SUSPECT": cp0.WARN, "ALERT": cp0.BAD}
FLAG_SHORT = {"BADUSB": "BADUSB", "HID": "hid", "STORAGE": "drive",
              "HUB": "hub", "OTHER": "device"}


def trunc(s, n):
    return s if len(s) <= n else s[:n - 1] + "…"


def is_trusted(d, trusted):
    for t in trusted:
        if t["vid"].lower() == d["vid"].lower() and t["pid"].lower() == d["pid"].lower() \
                and (not t["serial"] or t["serial"] == d.get("serial", "")):
            return True
    return False


def shield_text(shield):
    if shield.active and shield.err:            # a restore failed: say so loudly
        return "shield stuck · " + shield.err[:40] + " · s retry", cp0.BAD
    if shield.active:
        return "shield on · safe to plug in", cp0.GOOD
    if shield.available is False and shield.err == "headless":
        return "lock active · s to inspect", cp0.DIM
    if shield.available is False:
        return "shield off · " + (shield.err or "no privilege"), cp0.WARN
    return "lock active · s to inspect", cp0.MID


def lock_text(lock_on):
    if lock_on:
        return "lock on · keyboards blocked", cp0.GOOD
    return "lock OFF · unprotected", cp0.BAD


def draw_idle(app, shield, lock_on):
    app.clear()
    app.title("usbwatch", right="usb host")
    app.text(0, 28, "what is that USB stick?", size=18, bold=True,
             align="center", width=W)
    app.text(0, 56, "sees every device, blocks rogue", size=13,
             color=cp0.MID, align="center", width=W)
    app.text(0, 74, "keyboards, trusts the ones you pick", size=13,
             color=cp0.MID, align="center", width=W)
    ltext, lcol = lock_text(lock_on)
    app.text(0, 100, ltext, size=13, bold=True, color=lcol, align="center", width=W)
    app.text(0, 126, "space to watch", size=15, bold=True, color=cp0.ACCENT,
             align="center", width=W)
    app.hint("space · w whitelist · s shield · ? · esc")
    app.show()


def draw_watch(app, st, sel, muted, shield, trusted):
    app.clear()
    lvl, devs = st["level"], st["devices"]
    app.title("usbwatch", right="%d dev" % len(devs) if devs else "")
    stext, scol = shield_text(shield)
    if st["scans"] == 0:
        app.text(0, 70, "reading…", size=18, color=cp0.MID, align="center", width=W)
        app.hint("? help · esc back")
        app.show()
        return []
    if not devs:
        app.text(0, 48, stext, size=13, bold=True, color=scol, align="center", width=W)
        app.text(0, 74, "nothing plugged in", size=18, color=cp0.MID,
                 align="center", width=W)
        app.text(0, 100, "plug a device into the host port", size=12,
                 color=cp0.DIM, align="center", width=W)
        app.hint("w whitelist · s shield · ? · esc")
        app.show()
        return []
    app.text(10, 22, lvl, size=24, bold=True, color=LVL_COL[lvl])
    flagged = [d for d in devs if d["flag"] in ("BADUSB", "HID")]
    sub = ("%d flagged" % len(flagged)) if flagged else "all ordinary"
    app.text(8, 26, sub, size=12, color=cp0.MID, align="right", width=W - 16)
    app.text(8, 46, stext, size=11, color=scol)
    order = sorted(devs, key=lambda d: (-U.LEVELS.index(d["level"]), d["product"]))
    lines = []
    for d in order:
        name = d["product"] if d["product"] != "?" else d["vendor"]
        if is_trusted(d, trusted):
            right, col = "trusted", cp0.GOOD
        elif not d.get("allowed", True):
            right, col = "blocked", cp0.BAD
        elif d["flag"] in ("BADUSB", "HID"):
            right, col = FLAG_SHORT.get(d["flag"], "device"), LVL_COL[d["level"]]
        else:
            right, col = FLAG_SHORT.get(d["flag"], "device"), cp0.MID
        lines.append((trunc(name, 16), right, col))
    app.list(lines, min(sel, max(0, len(lines) - 1)), y=62, row_h=17, size=14)
    app.hint("enter · w list · s shield · m %s · esc" % ("unmute" if muted else "mute"))
    app.show()
    return order


def draw_detail(app, d, trusted):
    app.clear()
    col = LVL_COL[d["level"]]
    app.title("usbwatch", right=FLAG_SHORT.get(d["flag"], "device"))
    app.text(8, 22, trunc(d["product"], 24), size=17, bold=True)
    app.text(8, 42, trunc("%s · %s:%s" % (d["vendor"], d["vid"], d["pid"]), 34),
             size=12, color=cp0.MID)
    app.text(8, 58, "interfaces: " + (", ".join(d["iface_names"]) or "none"),
             size=12, color=col)
    trust = is_trusted(d, trusted)
    if trust:
        app.text(8, 74, "whitelisted · lock allows it", size=12, color=cp0.GOOD)
    elif not d.get("allowed", True):
        app.text(8, 74, "blocked by the lock", size=12, color=cp0.BAD)
    y = 94
    if d["why"]:
        for ln in app.wrap(d["why"], W - 16, 12)[:2]:
            app.text(8, y, ln, size=12, color=cp0.WHITE)
            y += 14
    hid = "03" in d.get("ifaces", [])
    if trust:
        app.hint("x forget · s shield · ? · esc")
    elif hid:
        app.hint("a trust this device · s shield · ? · esc")
    else:
        app.hint("s shield · ? help · esc back")
    app.show()


def draw_whitelist(app, trusted, sel, lock_on):
    app.clear()
    ltext, lcol = lock_text(lock_on)
    app.title("usbwatch", right="whitelist")
    app.text(8, 24, ltext, size=12, bold=True, color=lcol)
    if not trusted:
        app.text(0, 66, "nothing trusted yet", size=16, color=cp0.MID,
                 align="center", width=W)
        app.text(0, 90, "trust a device from its detail screen", size=11,
                 color=cp0.DIM, align="center", width=W)
        app.hint("L lock on/off · ? · esc")
        app.show()
        return
    lines = []
    for t in trusted:
        tag = t["serial"][:8] if t["serial"] else "any unit"
        lines.append((trunc(t["label"] or (t["vid"] + ":" + t["pid"]), 17), tag, cp0.GOOD))
    app.list(lines, min(sel, max(0, len(lines) - 1)), y=44, row_h=18, size=14)
    app.hint("x forget · L lock on/off · esc")
    app.show()


def main():
    app = cp0.App("usbcheck", fps=8)
    shield = U.Shield()
    guard = U.Guard()
    lock_on = guard.active()
    trusted = guard.list_trusted()
    watch = None
    screen, sel, wsel, muted, detail = "idle", 0, 0, False, None
    last_beep, order = 0.0, []

    def refresh_guard():
        nonlocal trusted, lock_on
        trusted = guard.list_trusted()
        lock_on = guard.active()

    try:
        while app.running:
            app.esc_quits = (screen == "idle")
            for k in app.keys(0.1):
                if k.name in ("?", "help"):
                    app.esc_quits = False
                    app.message(ABOUT, title="usbwatch  about", keys=KEYS[screen])
                elif k.name == "s":
                    shield.exit() if shield.active else shield.enter()
                elif k.name == "w" and screen in ("idle", "watching"):
                    refresh_guard()
                    wsel, screen = 0, "whitelist"
                elif screen == "idle":
                    if k.name == "space":
                        watch = U.Watcher()
                        watch.start()
                        refresh_guard()
                        screen, sel = "watching", 0
                elif screen == "watching":
                    if k.name == "up":
                        sel = max(0, sel - 1)
                    elif k.name == "down":
                        sel = min(max(0, len(order) - 1), sel + 1)
                    elif k.name == "m":
                        muted = not muted
                    elif k.name == "v":
                        lines = ["%s %s:%s [%s] %s%s" % (d["product"], d["vid"], d["pid"],
                                 ",".join(d["ifaces"]), d["flag"],
                                 "" if d.get("allowed", True) else " BLOCKED") for d in order]
                        app.message("\n".join(lines) or "(nothing)",
                                    title="raw devices  (%s)" % U.mode())
                    elif k.name == "enter" and order:
                        detail = order[min(sel, len(order) - 1)]
                        screen = "detail"
                    elif k.name == "esc":
                        watch.stop()
                        watch, screen = None, "idle"
                elif screen == "detail":
                    if k.name == "a" and not is_trusted(detail, trusted):
                        if guard.trust(detail):
                            refresh_guard()
                            app.message("Trusted %s.\nThe lock now allows it; replug "
                                        "if it was already in." % trunc(detail["product"], 20),
                                        title="whitelisted")
                    elif k.name == "x" and is_trusted(detail, trusted):
                        guard.forget(detail["vid"], detail["pid"], detail.get("serial", ""))
                        refresh_guard()
                    elif k.name == "esc":
                        screen = "watching"
                elif screen == "whitelist":
                    if k.name == "up":
                        wsel = max(0, wsel - 1)
                    elif k.name == "down":
                        wsel = min(max(0, len(trusted) - 1), wsel + 1)
                    elif k.name == "x" and trusted:
                        t = trusted[min(wsel, len(trusted) - 1)]
                        guard.forget(t["vid"], t["pid"], t["serial"])
                        refresh_guard()
                    elif k.name == "L":
                        guard.set_lock(not lock_on)
                        refresh_guard()
                    elif k.name == "esc":
                        screen = "watching" if watch else "idle"
            if not app.running:
                break

            if screen == "idle":
                draw_idle(app, shield, lock_on)
                continue
            if screen == "whitelist":
                draw_whitelist(app, trusted, wsel, lock_on)
                continue
            st = watch.status()
            if st["level"] == "ALERT" and not muted:
                now = time.time()
                if now - last_beep > 1.2:
                    cp0.tone(freq=1040, ms=90, volume=0.4)
                    last_beep = now
            if screen == "watching":
                order = draw_watch(app, st, sel, muted, shield, trusted) or []
            else:
                cur = next((d for d in st["devices"]
                            if d["vid"] == detail["vid"] and d["pid"] == detail["pid"]
                            and d["path"] == detail["path"]), detail)
                draw_detail(app, cur, trusted)
    finally:
        if not shield.exit():      # always restore autobind + usbguard
            print("usbcheck: shield %s" % shield.err, file=sys.stderr)
        if watch:
            watch.stop()


if __name__ == "__main__":
    main()
