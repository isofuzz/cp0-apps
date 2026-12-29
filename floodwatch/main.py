#!/usr/bin/env python3
"""floodwatch: is something flooding the air with Bluetooth adverts?

blewatch listens for BLE advertisements and watches the rate at which NEW
addresses appear. A spam tool (a Flipper, a phone app blasting fake pairing
pop-ups) rotates its address on every packet, so it shows up as a flood of new
random addresses in a few seconds. That is what blewatch flags.

  idle      what this does, and "space to watch"
  watching  the level big (CLEAR / SUSPECT / ALERT), the per-window counts, and
            the most recent new devices
  detail    enter on a device: address, type, signal, name
  ? help    the idea in plain words, with the ethics line
  v         the raw recent-device list

It only listens. Headless, a sample flood renders every screen with no radio.

Preview:
    tools/cp0-preview apps/blewatch "space wait:2 enter esc ? esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import blewatch as B

W, H = cp0.W, cp0.H

ABOUT = (
    "floodwatch warns you when something is flooding the air with Bluetooth "
    "advertisements.\n\n"
    "Every BLE device sends out little 'I'm here' packets called advertisements. "
    "Some attacks and pranks abuse this: a Flipper Zero or a phone app can blast "
    "hundreds of fake pop-ups a second. To hide, the spammer changes its address "
    "on every packet, so each pop-up looks like a brand-new device.\n\n"
    "floodwatch counts, over a rolling 10-second window, how many NEW addresses it "
    "has heard and how many of those are random.\n"
    "CLEAR: normal background chatter.\n"
    "SUSPECT: an unusually high rate of new addresses.\n"
    "ALERT: a flood of new random addresses -- the spam signature -- and it "
    "beeps.\n\n"
    "A busy place (a train, a conference) has more BLE traffic than an empty "
    "room, so set the threshold (BLEWATCH_MIN) to taste. BLEWATCH_RSSI adds a "
    "signal floor: raise it toward -50 dBm to count only nearby spammers and let "
    "far-off chatter through (the default -100 counts everything). It only "
    "listens: it reads what the Bluetooth adapter hears and never connects, "
    "pairs, or transmits.\n\n"
    "Ethics: use it to notice attacks on your own space. The addresses it shows "
    "are what any BLE scanner sees."
)

KEYS = {
    "idle": [("space", "start watching")],
    "watching": [("up/down", "pick a device"), ("enter", "open its detail"),
                 ("v", "list of recent new addresses"), ("m", "mute or unmute the alarm")],
    "detail": [],
}

LVL_COL = {"CLEAR": cp0.GOOD, "SUSPECT": cp0.WARN, "ALERT": cp0.BAD}


def trunc(s, n):
    return s if len(s) <= n else s[:n - 1] + "…"


def draw_idle(app):
    app.clear()
    app.title("floodwatch", right="bluetooth")
    app.text(0, 34, "BLE spam alarm", size=18, bold=True, align="center", width=W)
    app.text(0, 62, "counts new Bluetooth adverts and warns", size=13,
             color=cp0.MID, align="center", width=W)
    app.text(0, 80, "when a flood of fake devices appears", size=13,
             color=cp0.MID, align="center", width=W)
    app.text(0, 98, "listen only, nothing is sent", size=12,
             color=cp0.DIM, align="center", width=W)
    app.text(0, 126, "space to watch", size=15, bold=True, color=cp0.ACCENT,
             align="center", width=W)
    app.hint("space watch · ? help · esc quit")
    app.show()


def draw_watch(app, st, sel, muted):
    app.clear()
    lvl, stats = st["level"], st["stats"]
    app.title("floodwatch", right="%d near" % stats["present"])
    if st["err"]:
        app.text(0, 40, "no bluetooth", size=20, bold=True, color=cp0.WARN,
                 align="center", width=W)
        y = 76
        for ln in app.wrap(st["err"], W - 24, 13)[:4]:
            app.text(0, y, ln, size=13, color=cp0.MID, align="center", width=W)
            y += 16
        app.hint("? help · esc back")
        app.show()
        return []
    if st["scans"] == 0:
        app.text(0, 70, "listening…", size=18, color=cp0.MID, align="center", width=W)
        app.hint("? help · esc back")
        app.show()
        return []
    app.text(10, 24, lvl, size=26, bold=True, color=LVL_COL[lvl])
    app.text(8, 30, "%d new/10s · %d random" % (stats["new_total"], stats["new_random"]),
             size=12, color=cp0.MID, align="right", width=W - 16)
    floor = st.get("rssi_floor", B.DEFAULT_RSSI)
    sub = "flood at ≥%d random" % st["min"]
    if floor is not None and floor > B.DEFAULT_RSSI:
        sub = "≥%d random · only ≥%d dBm" % (st["min"], floor)
    app.text(8, 46, sub, size=11, color=cp0.DIM, align="right", width=W - 16)
    recent = st["recent"]
    lines = []
    for e in recent:
        name = e.get("name") or e["addr"]
        rssi = e.get("rssi")
        right = "%s %s" % ("%d" % rssi if rssi is not None else "–", e.get("type", "?")[:4])
        col = cp0.WARN if e.get("type") == "random" else cp0.MID
        lines.append((trunc(name, 17), right, col))
    if not lines:
        app.text(0, 92, "quiet", size=16, color=cp0.GOOD, align="center", width=W)
    else:
        app.list(lines, min(sel, max(0, len(lines) - 1)), y=60, row_h=18, size=14)
    app.hint("enter detail · v raw · m %s · ? · esc" % ("unmute" if muted else "mute"))
    app.show()
    return recent


def draw_detail(app, e):
    app.clear()
    app.title("floodwatch", right=e.get("type", "device"))
    app.text(8, 26, trunc(e.get("name") or "(no name)", 24), size=17, bold=True)
    app.text(8, 50, e["addr"], size=13, color=cp0.MID)
    rssi = e.get("rssi")
    app.text(8, 70, "signal %s dBm" % ("%d" % rssi if rssi is not None else "—"),
             size=12, color=cp0.MID)
    app.text(8, 86, "address type: %s" % e.get("type", "?"), size=12, color=cp0.MID)
    if e.get("type") == "random":
        y = 108
        for ln in app.wrap("A random address rotates often; a flood of these is "
                           "the spam signature.", W - 16, 12)[:3]:
            app.text(8, y, ln, size=12, color=cp0.DIM)
            y += 14
    app.hint("? help · esc back")
    app.show()


def main():
    app = cp0.App("floodwatch", fps=8)
    watch = None
    screen, sel, muted, detail = "idle", 0, False, None
    last_beep, order = 0.0, []
    try:
        while app.running:
            app.esc_quits = (screen == "idle")
            for k in app.keys(0.1):
                if k.name in ("?", "help"):
                    app.esc_quits = False
                    app.message(ABOUT, title="floodwatch  about", keys=KEYS[screen] or None)
                elif screen == "idle":
                    if k.name == "space":
                        watch = B.Watcher()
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
                        lines = ["%s %s %s %s" % (e["addr"], e.get("type", "?"),
                                 e.get("rssi"), e.get("name") or "") for e in order]
                        app.message("\n".join(lines) or "(nothing yet)",
                                    title="recent new  (%s)" % B.mode())
                    elif k.name == "enter" and order:
                        detail = order[min(sel, len(order) - 1)]
                        screen = "detail"
                    elif k.name == "esc":
                        watch.stop()
                        watch, screen = None, "idle"
                elif screen == "detail":
                    if k.name == "esc":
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
                order = st["recent"]
                cur = next((e for e in order if e["addr"] == detail["addr"]), detail)
                draw_detail(app, cur)
    finally:
        if watch:
            watch.stop()


if __name__ == "__main__":
    main()
