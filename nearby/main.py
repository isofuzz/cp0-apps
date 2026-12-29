#!/usr/bin/env python3
"""nearby: a passive Bluetooth/BLE radar.

btradar puts the CardputerZero's Bluetooth adapter into listen-only discovery
and picks up every nearby device that is advertising (phones, earbuds, watches,
beacons, tracker tags) or answering a classic inquiry. Each device is a blip on
a radar disc, closer to the centre for a stronger signal (a rough distance
estimate), with a live list beside it. Enter opens a detail card with name,
address, vendor, RSSI and advertised services.

btradar is passive. It never connects to, pairs with or reads data from a
device; it only reads what devices already broadcast.

  Tab      cycle all devices <-> named only
  up/down  pick a device        Enter  detail card
  ?        help                  esc   quit

The BlueZ D-Bus code is in btscan.py. Without BlueZ (headless preview, or a
desktop) it serves a fake sample of five devices so every screen renders.

Preview on a computer:
    tools/cp0-preview apps/btradar
    tools/cp0-preview apps/btradar wait:1 down down enter wait:1 esc tab wait:1 ? esc esc
"""
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # find btscan.py

import cp0
import btscan

# radar geometry (left side); the list lives to the right of x=LIST_X
CX, CY, RADIUS = 80, 94, 56
LIST_X = 150
MAX_DIST = 25.0          # metres mapped to the outer ring
GRACE = 1.5              # suppress the 'new device' chirp during this warm-up


KEYS = [("up/down", "pick a device"), ("tab", "all devices or named only"),
        ("enter", "open the device card (up/down scrolls its services)")]

ABOUT = (
    "nearby listens for Bluetooth devices around you and plots them on a "
    "radar. It is passive: it never connects to, pairs with or reads data from "
    "anything. It only shows what devices already broadcast.\n\n"
    "The disc: you are the dot in the centre. Each blip is a device, and the "
    "stronger its signal, the closer it sits to the centre. Distance is a rough "
    "estimate from RSSI (signal strength) and walls and bodies throw it off, so "
    "read it as near or far rather than metres. The spoke a blip sits on is a "
    "fixed slot derived from its address, not a real bearing (Bluetooth can't "
    "tell direction). The sweep line is decoration.\n\n"
    "No signal: classic devices (older speakers, car kits) answer an inquiry "
    "without a strength reading, so they sit on the outer ring.\n\n"
    "The list: every device by signal, strongest first. Named only hides unnamed "
    "devices (many phones and trackers rotate a random address and never send a "
    "name). The card shows the address and type, the vendor guessed "
    "from the manufacturer id, live RSSI, and the advertised service UUIDs.\n\n"
    "A device that goes quiet drops off after a few seconds. Many phones "
    "randomise their address, so one handset can show up as several "
    "short-lived blips.")


def help_overlay(app):
    app.esc_quits = False
    try:
        app.message(ABOUT, title="nearby · help", keys=KEYS)
    finally:
        app.esc_quits = True


# ---------------------------------------------------------------- helpers
def _fit(app, s, maxw, size=12, bold=False):
    """Trim s (adding an ellipsis) until it fits maxw pixels."""
    s = str(s)
    if app.text_width(s, size, bold) <= maxw:
        return s
    while s and app.text_width(s + "…", size, bold) > maxw:
        s = s[:-1]
    return s + "…"


def _label(d):
    return d.get("name") or d.get("alias") or d["address"]


def sort_devices(devs):
    """Strongest/closest first; the no-RSSI (classic) devices last."""
    return sorted(devs, key=lambda d: (d["dist"] is None, d["dist"] if d["dist"] is not None else 0.0))


def _blip_radius(d):
    dist = d.get("dist")
    if dist is None:
        return RADIUS                       # classic / no RSSI -> outer ring
    return int(RADIUS * min(1.0, max(0.04, dist / MAX_DIST)))


# ---------------------------------------------------------------- radar screen
def draw_radar(app, shown, sel, scanner, named_only):
    app.clear()
    # surface the active source (BlueZ vs the nRF52840 dongle) + state
    src = getattr(scanner, "source_label", "BlueZ")
    right = ("%s·FAKE" % src) if scanner.fake else ("%s %d" % (src, len(shown)))
    app.title("bt radar", right=right)

    # concentric rings + cross-hair
    for rr in (RADIUS, RADIUS * 2 // 3, RADIUS // 3):
        app.draw.ellipse([CX - rr, CY - rr, CX + rr, CY + rr], outline=cp0.DIM)
    app.line(CX - RADIUS, CY, CX + RADIUS, CY, cp0.DIM)
    app.line(CX, CY - RADIUS, CX, CY + RADIUS, cp0.DIM)

    # rotating sweep line (decorative)
    ang = math.radians((time.time() * 90.0) % 360.0)
    app.line(CX, CY, CX + int(RADIUS * math.cos(ang)), CY + int(RADIUS * math.sin(ang)),
             cp0.MID, width=1)

    # blips
    sel_addr = shown[sel]["address"] if shown else None
    for d in shown:
        r = _blip_radius(d)
        a = math.radians(d.get("angle", 0.0))
        bx = CX + int(r * math.cos(a))
        by = CY + int(r * math.sin(a))
        on = d["address"] == sel_addr
        rad = 3 if on else 2
        app.draw.ellipse([bx - rad, by - rad, bx + rad, by + rad],
                         fill=cp0.WHITE if on else cp0.MID)
        if on:
            app.draw.ellipse([bx - rad - 3, by - rad - 3, bx + rad + 3, by + rad + 3],
                             outline=cp0.WHITE)
    app.draw.ellipse([CX - 2, CY - 2, CX + 2, CY + 2], fill=cp0.WHITE)   # you

    draw_list(app, shown, sel)

    if not shown:
        msg = "no named devices" if named_only else "scanning..."
        app.text(LIST_X, 84, msg, size=12, color=cp0.MID)
    app.hint("up/dn pick  tab %s  enter info  esc" %
             ("all" if named_only else "named"))


def draw_list(app, shown, sel):
    x0 = LIST_X
    w = cp0.W - x0 - 6
    y0, rh = 30, 16
    vis = max(1, (cp0.H - 20 - y0) // rh)
    top = 0 if sel < vis else min(sel - vis + 1, max(0, len(shown) - vis))
    for i in range(vis):
        j = top + i
        if j >= len(shown):
            break
        d = shown[j]
        yy = y0 + i * rh
        on = j == sel
        if on:
            app.rect(x0 - 2, yy - 1, w + 4, rh - 1, fill=cp0.WHITE)
        rssi = d.get("rssi")
        rtxt = "%d" % round(rssi) if rssi is not None else "--"
        tc = cp0.BLACK if on else cp0.WHITE
        rc = cp0.BLACK if on else cp0.MID
        label = _fit(app, _label(d), w - app.text_width(rtxt, 11) - 10, size=12)
        app.text(x0, yy + 1, label, size=12, color=tc)
        app.text(x0, yy + 2, rtxt, size=11, color=rc, align="right", width=w)
    if len(shown) > vis:                        # scroll bar
        h = max(6, (vis * (cp0.H - 20 - y0)) // len(shown))
        yy = y0 + (cp0.H - 20 - y0 - h) * top // max(1, len(shown) - vis)
        app.rect(cp0.W - 3, yy, 2, h, fill=cp0.DIM)


# ---------------------------------------------------------------- detail screen
def _addr_kind(cls):
    """Rough class-of-device family name for a classic device, from its Class."""
    if cls is None:
        return None
    major = (cls >> 8) & 0x1F
    return {1: "computer", 2: "phone", 4: "audio/video", 5: "peripheral",
            6: "imaging", 7: "wearable", 8: "toy", 9: "health"}.get(major, "device")


def screen_detail(app, scanner, addr):
    app.esc_quits = False
    top = 0
    try:
        while app.running:
            d = scanner.get(addr)
            app.clear()
            if d is None:
                app.title("device")
                app.text(0, 78, "gone out of range", size=15, color=cp0.MID,
                         align="center", width=cp0.W)
                app.hint("esc back")
                app.show()
                for k in app.keys(0.3):
                    if k.name in ("esc", "del", "enter"):
                        return
                continue

            rssi = d.get("rssi")
            app.title("device", right="%d dBm" % round(rssi) if rssi is not None else "no rssi")
            app.text(8, 27, _fit(app, _label(d), cp0.W - 16, size=16, bold=True),
                     size=16, bold=True)

            app.text(8, 48, d["address"], size=13)
            kind = d.get("addr_type") or ""
            fam = _addr_kind(d.get("cls"))
            if fam:
                kind = (kind + " · " + fam).strip(" ·")
            if kind:
                app.text(8, 49, kind, size=11, color=cp0.MID, align="right", width=cp0.W - 16)

            ven = btscan.vendor_of(d) or "unknown vendor"
            app.text(8, 65, _fit(app, "vendor: " + ven, cp0.W - 16, size=12), size=12, color=cp0.MID)

            dist = d.get("dist")
            line = "rssi %s" % ("%d dBm" % round(rssi) if rssi is not None else "--")
            line += "   dist ~%s" % ("%.1f m" % dist if dist is not None else "n/a")
            if d.get("txpower") is not None:
                line += "   tx %d" % d["txpower"]
            app.text(8, 80, line, size=12)

            app.line(8, 97, cp0.W - 8, 97, cp0.DIM)
            app.text(8, 99, "services", size=11, color=cp0.DIM)

            uuids = d.get("uuids") or []
            rh, ry0 = 13, 112
            rows = max(1, (cp0.H - 18 - ry0) // rh)
            top = max(0, min(top, max(0, len(uuids) - rows)))
            if not uuids:
                app.text(8, ry0, "(none advertised)", size=12, color=cp0.MID)
            else:
                for i in range(rows):
                    j = top + i
                    if j >= len(uuids):
                        break
                    app.text(8, ry0 + i * rh, _fit(app, uuids[j], cp0.W - 16, size=11), size=11)
                if len(uuids) > rows:
                    app.text(8, 99, "%d/%d" % (min(top + rows, len(uuids)), len(uuids)),
                             size=11, color=cp0.MID, align="right", width=cp0.W - 16)

            app.hint("up/dn scroll · esc back")
            app.show()
            for k in app.keys(0.3):
                if k.name in ("esc", "del"):
                    return
                if k.name in ("up", "f"):
                    top = max(0, top - 1)
                elif k.name in ("down", "x"):
                    top += 1
    finally:
        app.esc_quits = True


# ---------------------------------------------------------------- main loop
def main():
    app = cp0.App("nearby", fps=12)
    scanner = btscan.make_scanner()      # dongle BLE when present+flashed, else BlueZ
    scanner.start()
    sel = 0
    named_only = False
    try:
        while app.running:
            devs = sort_devices(scanner.snapshot())
            shown = [d for d in devs if d.get("name") or d.get("alias")] if named_only else devs

            if time.time() - scanner._started_at > GRACE and scanner.take_new():
                cp0.tone(1320, 60)
            else:
                scanner.take_new()              # drain so warm-up blips don't pile up

            if shown:
                sel = max(0, min(sel, len(shown) - 1))
            else:
                sel = 0

            for k in app.keys():
                if k.name in ("up", "f", "k"):
                    if shown:
                        sel = (sel - 1) % len(shown)
                elif k.name in ("down", "x", "j"):
                    if shown:
                        sel = (sel + 1) % len(shown)
                elif k.name == "tab":
                    named_only = not named_only
                    sel = 0
                elif k.name == "enter":
                    if shown:
                        screen_detail(app, scanner, shown[sel]["address"])
                elif k.name in ("?", "help"):
                    help_overlay(app)

            draw_radar(app, shown, sel, scanner, named_only)
            app.show()
    finally:
        scanner.stop()


if __name__ == "__main__":
    main()
