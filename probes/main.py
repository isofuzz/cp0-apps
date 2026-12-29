#!/usr/bin/env python3
"""probe: see what the Wi-Fi devices around you are looking for.

Phones and laptops constantly ask "is <network> here?", naming networks they
remember. probe listens passively (monitor mode on the adapter) and shows the
devices nearby and the networks each one is searching for. Those names are a
small trail of where that device has been.

  list     devices around you, loudest first; enter opens one
  detail   the networks that device is looking for
  ? help   what a probe is, the privacy caveat, and the ethics line

It is passive: it never transmits or connects, only listens to frames already in
the air. Modern phones randomise their MAC and often send nameless broadcast
probes, so you'll see fewer named networks than you'd expect. probe marks
(random) MACs, and this is a thinner window than it used to be.

With no adapter a sample of devices streams in so every screen renders.

Preview:
    tools/cp0-preview apps/probe "wait:2 enter ? esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import probe as E

W, H = cp0.W, cp0.H

ABOUT = (
    "probe shows what the devices around you are looking for.\n\n"
    "When a phone or laptop wants Wi-Fi, it sends probe requests: little "
    "broadcasts asking 'is this network here?', often naming networks it has "
    "joined before. probe listens for those. The names a device probes are the "
    "Wi-Fi it remembers: home, work, a hotel, an airport lounge.\n\n"
    "Why you see less than you'd think: modern phones fight exactly this. They "
    "make up a random MAC address (probe marks these '(random)') and mostly send "
    "nameless broadcast probes. So many devices show up with no network names, "
    "which is the privacy features working. What names you do see are real.\n\n"
    "Passive by design: probe never transmits, never connects and never joins "
    "anything. It only hears frames already in the air, like listening to a "
    "room. Watching the probes around you is fine. Use it to understand the air, "
    "not to track people.\n\n"
    "Tip: toggle your own phone's Wi-Fi off and on near the adapter to watch it "
    "probe for your saved networks."
)


def dev_id(d):
    return "(random)" if d["rand"] else d["mac"]


def draw_list(app, devs, sel, stats):
    src = stats.get("source", "live")
    app.title("probes", right=("%d dev" % stats["devices"]) if src == "live"
              else (src if src == "sample" else src + " · sample"))
    if not devs:
        app.text(0, 56, "listening for probes…", size=16, bold=True,
                 align="center", width=W)
        app.text(0, 84, "devices nearby will appear here", size=12, color=cp0.MID,
                 align="center", width=W)
        app.text(0, 100, "as they search for Wi-Fi", size=12, color=cp0.MID,
                 align="center", width=W)
        app.hint("? what is this · esc quit")
        return
    rows = []
    for d in devs:
        who = "(random)" if d["rand"] else d["mac"][-8:]
        nets = len(d["ssids"])
        top = d["ssids"][0] if d["ssids"] else "-"
        left = "%s  %s" % (who, top if nets else "(no name)")
        right = "%s%s" % (("%d" % d["rssi"]) if d["rssi"] is not None else "?",
                          ("·%d" % nets) if nets else "")
        rows.append((left, right))
    app.list(rows, sel, y=28)
    app.hint("enter open · ? help · esc quit")


def draw_detail(app, d):
    app.title(dev_id(d), right="%s dBm" % (d["rssi"] if d["rssi"] is not None else "?"))
    app.text(8, 26, "random MAC (private)" if d["rand"] else "real MAC",
             size=11, color=cp0.DIM)
    app.text(8, 26, "%d probes" % d["probes"], size=11, color=cp0.DIM,
             align="right", width=W - 16)
    app.line(8, 44, W - 8, 44, cp0.DIM)
    ssids = d["ssids"]
    if not ssids:
        app.text(0, 76, "no network names", size=16, bold=True,
                 align="center", width=W)
        app.text(0, 102, "only nameless broadcast probes,", size=11, color=cp0.MID,
                 align="center", width=W)
        app.text(0, 116, "this device guards its privacy", size=11, color=cp0.MID,
                 align="center", width=W)
        app.hint("? what this means · esc back")
        return
    app.text(8, 50, "looking for", size=11, color=cp0.DIM)
    y = 66
    for s in ssids[:5]:
        app.text(14, y, "· " + s[:30], size=14, color=cp0.WHITE)
        y += 18
    if len(ssids) > 5:
        app.text(14, y, "+%d more" % (len(ssids) - 5), size=11, color=cp0.DIM)
    app.hint("? what this means · esc back")


def main():
    app = cp0.App("probes", fps=8)
    app.busy("waking the adapter…")
    sniff = E.Sniffer()
    sniff.start()

    screen = "list"
    sel = 0
    devs = sniff.snapshot()
    try:
        while app.running:
            app.esc_quits = (screen == "list")
            devs = sniff.snapshot()
            stats = sniff.stats()
            if sel >= len(devs):
                sel = max(0, len(devs) - 1)

            for k in app.keys(0.1):
                n = k.name
                if n in ("?", "help"):
                    old, app.esc_quits = app.esc_quits, False
                    try:
                        app.message(ABOUT, title="probe  about")
                    finally:
                        app.esc_quits = old
                    continue
                if screen == "list":
                    if n in ("down", "j") and devs:
                        sel = min(len(devs) - 1, sel + 1)
                    elif n in ("up", "k"):
                        sel = max(0, sel - 1)
                    elif n == "enter" and devs:
                        screen = "detail"
                elif screen == "detail":
                    if n in ("esc", "del", "left"):
                        screen = "list"

            if not app.running:
                break

            app.clear()
            if screen == "detail" and devs:
                draw_detail(app, devs[min(sel, len(devs) - 1)])
            else:
                screen = "list"
                draw_list(app, devs, sel, stats)
            app.show()
    finally:
        sniff.stop()


if __name__ == "__main__":
    main()
