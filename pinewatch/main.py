#!/usr/bin/env python3
"""pinewatch: is a Wi-Fi Pineapple fishing for your devices near you?

pineap scans the Wi-Fi around you and groups the access points by their radio.
A normal access point beacons one name, or a family of names (HomeNet,
HomeNet-Guest). A Pineapple / KARMA box beacons a crowd of UNRELATED names from
one radio, hoping your phone recognises one and joins. pineap flags that.

  idle      what this does, and "space to watch"
  watching  the level big (CLEAR / SUSPECT / ALERT) and each radio, flagged
  detail    enter on a radio: every name it is beaconing, and what to do
  ? help    the idea in plain words, with the ethics line
  v         the raw scan output

It only listens. Headless, a sample scan with one pineapple and one benign
multi-SSID router renders every screen, and no scan runs.

Preview:
    tools/cp0-preview apps/pineap "space wait:2 enter ? esc esc v esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import pineap as P

W, H = cp0.W, cp0.H

ABOUT = (
    "pinewatch warns you when a Wi-Fi access point is fishing for your devices.\n\n"
    "A 'Pineapple' or KARMA box beacons a whole crowd of network names from one "
    "radio -- attwifi, xfinitywifi, a coffee shop, a stranger's home network -- so "
    "that whatever your phone has joined before, it sees a familiar name and "
    "connects to the attacker instead.\n\n"
    "From the outside that looks like ONE radio (one block of nearly identical "
    "hardware addresses, one channel, one signal level) carrying many UNRELATED "
    "names. A normal router only beacons one name, or a family that shares a base "
    "(HomeNet, HomeNet-Guest, HomeNet-5G). pinewatch groups the air by radio and "
    "counts the distinct names each one beacons.\n\n"
    "CLEAR: nothing odd. SUSPECT: a radio beacons several names -- often just a "
    "busy multi-SSID router. ALERT: a radio beacons many unrelated names, the "
    "KARMA signature, and it beeps. On ALERT, don't join any of those names on an "
    "untrusted network.\n\n"
    "It only listens, using a normal Wi-Fi scan -- the same probe requests any "
    "phone sends. It never deauths, never associates, never starts an access "
    "point. A router that legitimately broadcasts five related names will show as "
    "SUSPECT (MULTI), not ALERT. The alarm can be muted.\n\n"
    "Ethics: use it to protect your own devices and networks. Do not use what it "
    "shows you against anyone else's."
)

KEYS = {
    "idle": [("space", "start watching")],
    "watching": [("up/down", "pick a radio"), ("enter", "see the names it beacons"),
                 ("v", "raw scan output"), ("m", "mute / unmute the alarm")],
    "detail": [("v", "raw scan output")],
}

LVL_COL = {"CLEAR": cp0.GOOD, "SUSPECT": cp0.WARN, "ALERT": cp0.BAD}
FLAG_SHORT = {"KARMA": "karma", "MULTI": "multi-ssid", "ODD": "odd"}


def trunc(s, n):
    return s if len(s) <= n else s[:n - 1] + "…"


def draw_idle(app):
    app.clear()
    app.title("pinewatch", right="wi-fi")
    app.text(0, 34, "pineapple hunter", size=18, bold=True, align="center", width=W)
    app.text(0, 62, "spots a rogue AP beaconing a crowd", size=13,
             color=cp0.MID, align="center", width=W)
    app.text(0, 80, "of fake network names to lure phones", size=13,
             color=cp0.MID, align="center", width=W)
    app.text(0, 98, "listen only, nothing is sent", size=12,
             color=cp0.DIM, align="center", width=W)
    app.text(0, 126, "space to watch", size=15, bold=True, color=cp0.ACCENT,
             align="center", width=W)
    app.hint("space watch · ? help · esc quit")
    app.show()


def draw_watch(app, st, sel, muted):
    app.clear()
    lvl, radios = st["level"], st["radios"]
    app.title("pinewatch", right="%d radios" % len(radios) if radios else "")
    if st["err"]:
        app.text(0, 40, "no scan", size=22, bold=True, color=cp0.WARN,
                 align="center", width=W)
        y = 76
        for ln in app.wrap(st["err"], W - 24, 13)[:4]:
            app.text(0, y, ln, size=13, color=cp0.MID, align="center", width=W)
            y += 16
        app.hint("v raw · ? help · esc back")
        app.show()
        return []
    if st["scans"] == 0:
        app.text(0, 70, "scanning…", size=18, color=cp0.MID, align="center", width=W)
        app.hint("? help · esc back")
        app.show()
        return []
    app.text(10, 24, lvl, size=26, bold=True, color=LVL_COL[lvl])
    flagged = [r for r in radios if r["flag"]]
    sub = ("%d flagged" % len(flagged)) if flagged else "nothing odd"
    app.text(8, 30, sub, size=12, color=cp0.MID, align="right", width=W - 16)
    app.text(8, 46, "scan %d · ≥%d names" % (st["scans"], st["min"]), size=11,
             color=cp0.DIM, align="right", width=W - 16)
    order = flagged + [r for r in radios if not r["flag"]]
    lines = []
    for r in order:
        right = "ch%d %dn·%s" % (r["channel"], r["count"], FLAG_SHORT.get(r["flag"], "ok"))
        col = LVL_COL[r["level"]] if r["flag"] else cp0.MID
        lines.append((r["prefix"], right, col))
    app.list(lines, min(sel, max(0, len(lines) - 1)), y=60, row_h=18, size=14)
    app.hint("enter names · v raw · m %s · ? · esc" % ("unmute" if muted else "mute"))
    app.show()
    return order


def draw_detail(app, r):
    app.clear()
    col = LVL_COL[r["level"]]
    app.title("pinewatch", right=FLAG_SHORT.get(r["flag"], "radio"))
    app.text(8, 24, "%s  ch%d" % (r["prefix"], r["channel"]), size=16, bold=True)
    app.text(8, 44, "%d names · %d dBm · %s" % (
        r["count"], r["signal"],
        "all open" if r["open"] == r["count"] else
        ("%d open" % r["open"] if r["open"] else "secured")),
        size=12, color=col)
    # the names this radio is beaconing, a few per line
    names = ", ".join(r["ssids"]) or "(all hidden)"
    y = 64
    for ln in app.wrap(names, W - 16, 12)[:4]:
        app.text(8, y, ln, size=12, color=cp0.WHITE)
        y += 14
    if r["why"]:
        for ln in app.wrap(r["why"], W - 16, 12)[:2]:
            app.text(8, y, ln, size=12, color=cp0.MID)
            y += 14
    if r["flag"] == "KARMA":
        app.text(8, max(y, 132), "Don't join these on untrusted wi-fi.", size=12,
                 color=cp0.WHITE)
    app.hint("? help · esc back")
    app.show()


def main():
    app = cp0.App("pinewatch", fps=8)
    watch = None
    screen, sel, muted, detail = "idle", 0, False, None
    last_beep, order = 0.0, []
    try:
        while app.running:
            app.esc_quits = (screen == "idle")
            for k in app.keys(0.1):
                if k.name in ("?", "help"):
                    app.esc_quits = False
                    app.message(ABOUT, title="pinewatch  about", keys=KEYS[screen])
                elif screen == "idle":
                    if k.name == "space":
                        watch = P.Watcher()
                        watch.start()
                        screen, sel = "watching", 0
                elif screen == "watching":
                    if k.name == "up":
                        sel = max(0, sel - 1)
                    elif k.name == "down":
                        sel = min(max(0, len(order) - 1), sel + 1)
                    elif k.name == "m":
                        muted = not muted
                    elif k.name == "v":
                        app.message("\n".join(watch.raw) or "(no scan yet)",
                                    title="raw scan  (%s)" % P.mode())
                    elif k.name == "enter" and order:
                        detail = order[min(sel, len(order) - 1)]
                        screen = "detail"
                    elif k.name == "esc":
                        watch.stop()
                        watch, screen = None, "idle"
                elif screen == "detail":
                    if k.name == "v":
                        app.message("\n".join(watch.raw) or "(no scan yet)",
                                    title="raw scan  (%s)" % P.mode())
                    elif k.name == "esc":
                        screen = "watching"
            if not app.running:
                break

            if screen == "idle":
                draw_idle(app)
                continue
            st = watch.status()
            if st["level"] == "ALERT" and not muted and not st["err"]:
                now = time.time()
                if now - last_beep > 1.2:
                    cp0.tone(freq=1040, ms=90, volume=0.4)
                    last_beep = now
            if screen == "watching":
                order = draw_watch(app, st, sel, muted) or []
            else:
                cur = next((r for r in st["radios"]
                            if r["prefix"] == detail["prefix"]
                            and r["channel"] == detail["channel"]), detail)
                draw_detail(app, cur)
    finally:
        if watch:
            watch.stop()


if __name__ == "__main__":
    main()
