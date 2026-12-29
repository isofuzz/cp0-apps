#!/usr/bin/env python3
"""clonewatch: is a Wi-Fi network near you pretending to be one you trust?

apwatch scans the Wi-Fi around you and compares it with the networks it has seen
before. If a known name (SSID) shows up on an access point it has never seen with
that name, it says so. That is what an evil twin looks like from the outside.

  idle      what this does, and "space to watch"
  watching  the level big (CLEAR / SUSPECT / ALERT) and the nearby APs, flagged
  detail    enter on a flagged AP: the trusted BSSID vs the impostor, and what to do
  ? help    the idea in plain words, with the ethics line
  v         the raw scan output

It only listens. Headless, a sample scan with one clean network and one evil twin
renders every screen, and no scan runs.

Preview:
    tools/cp0-preview apps/apwatch "space wait:2 enter ? esc esc v esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import apwatch as A

W, H = cp0.W, cp0.H

ABOUT = (
    "clonewatch warns you when a Wi-Fi network is pretending to be one you trust.\n\n"
    "Every access point has a hardware address, its BSSID, and a name, its SSID. "
    "Anyone can broadcast your network's name from their own gear. That is an evil "
    "twin: your phone sees a familiar name and may join it, and then the owner of "
    "the twin sees your traffic. An open twin of a secured network is the "
    "classic version.\n\n"
    "clonewatch remembers which BSSIDs it has seen for each name. Then it compares "
    "every scan with that memory.\n"
    "TWIN: a known name on a new BSSID, while the real one is also in range.\n"
    "IMPOSTOR: a known name on a new BSSID, and the real one is gone.\n"
    "OPEN-CLONE: an open network using the name of one you normally see secured.\n\n"
    "CLEAR means nothing odd. SUSPECT means a new BSSID for a known name, which "
    "can also be a new router or a mesh node. ALERT means a strong open clone, and "
    "it beeps. On ALERT, do not join it. Check with whoever runs the real network. "
    "If the BSSID is yours, trust it from the detail screen.\n\n"
    "The first time a name is seen, clonewatch trusts it, since it has no history to "
    "judge by. Run it first on networks you know are real.\n\n"
    "clonewatch only listens, using a normal Wi-Fi scan. It never sends a deauth or "
    "starts an access point.\n\n"
    "Ethics: use it to protect your own networks and devices. Do not use what it "
    "shows you against anyone else's."
)

KEYS = {
    "idle": [("space", "start watching")],
    "watching": [("up/down", "pick an access point"), ("enter", "open its detail"),
                 ("v", "raw scan output"), ("m", "mute or unmute the alarm")],
    "detail": [("t", "trust this BSSID (flagged ones only)"), ("v", "raw scan output")],
}

LVL_COL = {"CLEAR": cp0.GOOD, "SUSPECT": cp0.WARN, "ALERT": cp0.BAD}
FLAG_SHORT = {"TWIN": "twin", "IMPOSTOR": "impostor", "OPEN-CLONE": "open clone"}


def trunc(s, n):
    return s if len(s) <= n else s[:n - 1] + "…"


def draw_idle(app):
    app.clear()
    app.title("clonewatch", right="wi-fi")
    app.text(0, 34, "fake network alarm", size=18, bold=True, align="center", width=W)
    app.text(0, 62, "watches the Wi-Fi around you and warns", size=13,
             color=cp0.MID, align="center", width=W)
    app.text(0, 80, "when a network copies one you trust", size=13,
             color=cp0.MID, align="center", width=W)
    app.text(0, 98, "listen only, nothing is sent", size=12,
             color=cp0.DIM, align="center", width=W)
    app.text(0, 126, "space to watch", size=15, bold=True, color=cp0.ACCENT,
             align="center", width=W)
    app.hint("space watch · ? help · esc quit")
    app.show()


def draw_watch(app, st, sel, muted):
    app.clear()
    lvl, rows = st["level"], st["rows"]
    app.title("clonewatch", right="%d aps" % len(rows) if rows else "")
    if st["err"]:
        app.text(0, 40, "no scan", size=22, bold=True, color=cp0.WARN,
                 align="center", width=W)
        y = 76
        for ln in app.wrap(st["err"], W - 24, 13)[:4]:
            app.text(0, y, ln, size=13, color=cp0.MID, align="center", width=W)
            y += 16
        app.hint("v raw · ? help · esc back")
        app.show()
        return
    if st["scans"] == 0:
        app.text(0, 70, "scanning…", size=18, color=cp0.MID, align="center", width=W)
        app.hint("? help · esc back")
        app.show()
        return
    app.text(10, 24, lvl, size=26, bold=True, color=LVL_COL[lvl])
    flagged = [r for r in rows if r["flag"]]
    sub = ("%d flagged" % len(flagged)) if flagged else "nothing odd"
    app.text(8, 30, sub, size=12, color=cp0.MID, align="right", width=W - 16)
    app.text(8, 46, "scan %d" % st["scans"], size=11, color=cp0.DIM,
             align="right", width=W - 16)
    if st.get("save_err"):
        app.text(8, 46, trunc(st["save_err"], 34), size=11, color=cp0.WARN)
    # flagged APs first so the problem is never below the fold
    order = flagged + [r for r in rows if not r["flag"]]
    lines = []
    for r in order:
        name = r["ssid"] or "(hidden)"
        right = "%d %s" % (r["signal"], FLAG_SHORT.get(r["flag"], "ok"))
        col = LVL_COL[r["level"]] if r["flag"] else cp0.MID
        lines.append((trunc(name, 17), right, col))
    app.list(lines, min(sel, max(0, len(lines) - 1)), y=60, row_h=18, size=14)
    app.hint("enter detail · v raw · m %s · ? · esc" % ("unmute" if muted else "mute"))
    app.show()
    return order


def draw_detail(app, r):
    app.clear()
    col = LVL_COL[r["level"]]
    app.title("clonewatch", right=r["flag"].lower())
    app.text(8, 24, trunc(r["ssid"], 22), size=18, bold=True)
    app.text(8, 46, "suspect  %s" % r["bssid"], size=12, color=col)
    app.text(8, 60, "%d dBm · ch %d · %s" % (r["signal"], r["channel"],
             "secured" if r["secure"] else "open"), size=12, color=cp0.MID)
    if r["trusted"]:
        app.text(8, 78, "trusted  %s" % r["trusted"], size=12, color=cp0.GOOD)
        ts = ("%d dBm · ch %d" % (r["trusted_signal"], r["trusted_channel"])
              if r["trusted_signal"] is not None else "not in range now")
        app.text(8, 92, ts, size=12, color=cp0.MID)
    y = 112
    for ln in app.wrap("Don't join it. Ask whoever runs the network.", W - 16, 12)[:2]:
        app.text(8, y, ln, size=12, color=cp0.WHITE)
        y += 14
    app.hint("t trust it · ? help · esc back")
    app.show()


def draw_detail_clean(app, r):
    app.clear()
    app.title("clonewatch", right="known")
    app.text(8, 24, trunc(r["ssid"] or "(hidden)", 22), size=18, bold=True)
    app.text(8, 50, r["bssid"], size=12, color=cp0.MID)
    app.text(8, 66, "%d dBm · ch %d · %s" % (r["signal"], r["channel"],
             "secured" if r["secure"] else "open"), size=12, color=cp0.MID)
    app.text(8, 92, "nothing odd about this one", size=13, color=cp0.GOOD)
    app.hint("? help · esc back")
    app.show()


def main():
    app = cp0.App("clonewatch", fps=8)
    watch = None
    screen, sel, muted, detail = "idle", 0, False, None
    last_beep, order = 0.0, []
    try:
        while app.running:
            app.esc_quits = (screen == "idle")
            for k in app.keys(0.1):
                if k.name in ("?", "help"):
                    app.esc_quits = False
                    app.message(ABOUT, title="clonewatch  about", keys=KEYS[screen])
                elif screen == "idle":
                    if k.name == "space":
                        watch = A.Watcher()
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
                                    title="raw scan  (%s)" % A.mode())
                    elif k.name == "enter" and order:
                        detail = order[min(sel, len(order) - 1)]
                        screen = "detail"
                    elif k.name == "esc":
                        watch.stop()
                        watch, screen = None, "idle"
                elif screen == "detail":
                    if k.name == "t" and detail["flag"]:
                        if not watch.trust(detail):
                            app.message("Could not save the baseline, so this BSSID is "
                                        "not trusted. Check that %s is writable." % A.data_dir(),
                                        title="not saved")
                        screen = "watching"
                    elif k.name == "v":
                        app.message("\n".join(watch.raw) or "(no scan yet)",
                                    title="raw scan  (%s)" % A.mode())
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
                # follow the same AP across scans so the detail stays live
                cur = next((r for r in st["rows"] if r["bssid"] == detail["bssid"]), detail)
                detail = cur
                (draw_detail if cur["flag"] else draw_detail_clean)(app, cur)
    finally:
        if watch:
            watch.stop()


if __name__ == "__main__":
    main()
