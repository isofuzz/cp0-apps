#!/usr/bin/env python3
"""findcam: is there a hidden camera in this room, or a Flock ALPR on this street?

Point it at an Airbnb or hotel room, or carry it down a road. It looks for
cameras on the air: camera setup networks and camera makers (onboard Wi-Fi,
always), devices that upload steadily like a video stream and Flock-style
probe requests (a USB Wi-Fi adapter, if plugged in), Flock battery packs and Raven
gunshot sensors (Bluetooth), and open camera ports on the network you joined
(opt-in LAN scan). Each device gets CLEAR / SUSPECT / ALERT with the reason,
and locate mode walks you to it. Known ALPRs from OpenStreetMap are listed
by distance when there is a GPS fix.

  idle      what it does, which sources are available, space to watch
  watching  overall level + flagged devices, worst first, reason on the right
  detail    enter: every reason, vendor, signal, upload, ports, clients;
            o marks a device as mine (CLEAR, sorted last), u unmarks
  locate    l: big signal meter, warmer/colder, beep pitch rises as you near
  known     k: known ALPR cameras near you (offline list + GPS), d updates it
  hand      h: a guided search by hand, for wired and SD-card cameras
  ? help    the threat and the limits in plain words
  v         raw tool output

Air is listen-only. Headless, a sample room renders every screen and no tool
runs.

Preview:
    tools/cp0-preview apps/findcam "space wait:2 enter l wait:2 esc esc esc"
"""
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import findcam as S

W, H = cp0.W, cp0.H

ABOUT = (
    "findcam looks for two kinds of camera: hidden Wi-Fi cameras (tucked into a "
    "smoke detector, clock or USB charger in a rental) and Flock Safety "
    "licence-plate readers (ALPR) on poles.\n\n"
    "Evidence it gathers:\n"
    "1. The air (onboard Wi-Fi). Cameras waiting to be set up run their own "
    "network with names like IPC-xxxx, MV12345678 or ESP32-CAM, and many carry "
    "their maker's hardware address (Hikvision, Dahua, Wyze...). Old Flock "
    "cameras run a Flock-XXXXXX hotspot.\n"
    "2. Upload and probes (needs a USB Wi-Fi adapter in monitor mode). A camera streams video up to the "
    "router all the time, at a steady rate; phones and laptops are bursty. Flock "
    "cameras send 'who's there?' probe requests every eighth of a second from "
    "the radio modules Flock buys; findcam checks the address and the probe's "
    "fingerprint.\n"
    "3. Bluetooth. Flock's solar battery packs advertise as Penguin-########## "
    "or FS Ext Battery, and Raven gunshot sensors show their own services.\n"
    "4. The network (only if you joined the Wi-Fi). It asks who is on "
    "your own /24 and checks a few camera ports. An open video (RTSP) or camera "
    "control (ONVIF) port means ALERT.\n"
    "5. Known ALPRs. A list of every ALPR mapped in OpenStreetMap for "
    "your country (DeFlock's map), stored on the device. With a GPS fix it "
    "shows the nearest with distance and an arrow; you can download or "
    "update it there, and the request names only the country, never your "
    "position.\n\n"
    "SUSPECT means some evidence; ALERT means strong or combined evidence. Open "
    "a device for every reason, then locate it: walk around and watch "
    "the signal get warmer. Wave at or cover the suspected spot: a "
    "motion-triggered camera's upload jumps. Your own cameras: open one and "
    "mark it mine; it turns CLEAR and moves to the bottom.\n\n"
    "Search by hand: press h for the places to check and how, one at a time. It's "
    "the only way to find a camera that is wired or records to a card.\n\n"
    "Limits: the radios can't see cameras that only record to an SD card, wired cameras "
    "on a network you're not on, or 5 GHz-only cameras without a dual-band USB "
    "adapter. Flock "
    "cameras upload over LTE and sleep between probe bursts, so drive or walk "
    "slowly. A bare ESP32 chip is in every smart plug, so alone it's only a "
    "hint. A clean result is not proof.\n\n"
    "The air part only listens. The LAN scan sends ordinary ARP requests and a "
    "short port probe, only on the network you joined. Use it to protect "
    "yourself; tell the host or platform if you find a camera."
)

TIP = "wave at spots: a motion cam's upload jumps"
HONEST = "radios miss wired and SD-card cameras: h"

KEYS = {
    "idle": [("space", "start watching"), ("n", "watch + scan the lan"),
             ("h", "search by hand (wired, SD-card)"),
             ("k", "known alprs near you")],
    "hand": [("enter", "tick it and go on"), ("up/down", "other places"),
             ("esc", "back (ticks are kept)")],
    "watch": [("enter", "open device detail"), ("a", "toggle show all devices"),
              ("n", "scan the lan"), ("h", "search by hand (wired, SD-card)"),
              ("k", "known alprs near you"),
              ("m", "mute/unmute alerts"), ("up/down", "select device")],
    "detail": [("l", "locate (signal meter)"), ("o/u", "mark/unmark as mine"),
               ("v", "raw tool output")],
    "locate": [("m", "mute/unmute beeps")],
    "near": [("d", "download/update the alpr list"), ("up/down", "scroll the list")],
}


def trunc(app, s, width, size):
    if app.text_width(s, size) <= width:
        return s
    while s and app.text_width(s + "…", size) > width:
        s = s[:-1]
    return s + "…"


def level_badge(app, x, y, lvl, size=20):
    """B/W level: ALERT in reverse video, SUSPECT bold white, CLEAR grey."""
    tw = app.text_width(lvl, size, bold=True)
    if lvl == "ALERT":
        app.rect(x - 4, y + 1, tw + 8, size + 4, fill=cp0.WHITE)
        app.text(x, y, lvl, size=size, bold=True, color=cp0.BLACK)
    else:
        app.text(x, y, lvl, size=size, bold=True,
                 color=cp0.WHITE if lvl == "SUSPECT" else cp0.MID)
    return tw


def arrow(app, cx, cy, deg, r=6, color=cp0.WHITE):
    """A small arrow pointing at `deg` (0 = up), centred on (cx, cy)."""
    a = math.radians(deg)
    sx, sy = math.sin(a), -math.cos(a)
    tip = (cx + r * sx, cy + r * sy)
    app.line(cx - r * sx, cy - r * sy, tip[0], tip[1], color=color, width=2)
    for side in (150, -150):
        b = math.radians(deg + side)
        app.line(tip[0], tip[1], tip[0] + 4 * math.sin(b), tip[1] - 4 * math.cos(b),
                 color=color, width=2)


MARK = {"ALERT": "!", "SUSPECT": "?", "CLEAR": " "}
TAG_COL = {"ALERT": cp0.WHITE, "SUSPECT": cp0.MID, "CLEAR": cp0.DIM}


# ---------------------------------------------------------------- screens
def draw_idle(app, src):
    app.clear()
    app.title("findcam", right="sample" if S.mode() == "sample" else "wi-fi · ble")
    app.text(0, 30, "hidden camera + ALPR finder", size=17, bold=True, align="center", width=W)
    app.text(0, 53, "camera networks, steady uploaders, ports,", size=12, color=cp0.MID,
             align="center", width=W)
    app.text(0, 68, "Flock probes + batteries, per device", size=12, color=cp0.MID,
             align="center", width=W)
    if src is None:
        app.text(0, 92, "checking radios…", size=12, color=cp0.DIM, align="center", width=W)
    else:
        items = [("onboard", bool(src.get("onboard"))), ("usb wi-fi", bool(src.get("alfa"))),
                 ("ble", bool(src.get("ble"))), ("lan", bool(src.get("lan")))]
        cw = sum(app.text_width(l, 11) + 15 for l, _ in items) - 5
        w.chips(app, items, x=(W - cw) // 2, y=90)
    app.text(0, 110, HONEST, size=11, color=cp0.DIM, align="center", width=W)
    app.text(0, 128, "space watch · h search by hand", size=13, bold=True,
             align="center", width=W)
    app.hint("n watch +lan · k known alprs · ? help · esc")
    app.show()


def draw_hand(app, i, done):
    """One place at a time: where, how, and which ones are ticked."""
    name, where, how = S.HAND_STEPS[i]
    n = len(S.HAND_STEPS)
    app.clear()
    app.title("search by hand", right="%d of %d done" % (len(done), n))
    gap = 4
    bw = (W - 16 - gap * (n - 1)) / n
    for j in range(n):                             # one segment per place
        x = 8 + j * (bw + gap)
        app.rect(x, 28, bw, 4, fill=cp0.WHITE if j in done else cp0.DIM)
        if j == i:
            app.rect(x, 34, bw, 1, fill=cp0.WHITE)
    app.text(8, 39, name, size=17, bold=True)
    if i in done:
        app.text(8, 42, "done", size=12, color=cp0.MID, align="right", width=W - 16)
    app.text(8, 60, where, size=12, color=cp0.MID)
    y = 78
    for ln in app.wrap(how, W - 16, 13)[:5]:
        app.text(8, y, ln, size=13)
        y += 15
    app.hint("enter %s · up/dn places · esc" % ("untick" if i in done else "done"))
    app.show()


def _status_line(st):
    bits = ["usb " + (st["alfa"] if st["sources"]["alfa"] else "-")]
    if st["sources"].get("ble"):
        bits.append("ble " + st["ble"])
    if st["sources"]["lan"]:
        lan = st["lan"]
        bits.append("lan " + ("n" if lan == "off" else lan.split(" (")[0]))
    return " · ".join(bits)


def draw_watch(app, st, sel, show_all, muted):
    app.clear()
    devs = st["devices"]
    order = devs if show_all else [d for d in devs if d["score"] >= 1]
    app.title("findcam", right="%d seen%s" % (len(devs), " · muted" if muted else ""))
    if st["scans"] == 0 and not st["frames"]:
        msg = st["air"] if st["air"] not in ("ok", "off") else "listening…"
        app.text(0, 70, trunc(app, msg, W - 20, 15), size=15, color=cp0.MID,
                 align="center", width=W)
        app.hint("? help · esc back")
        app.show()
        return []
    level_badge(app, 12, 26, st["level"])
    c = st["counts"]
    bits = []
    if c["ALERT"] or c["SUSPECT"]:
        bits.append("%d alert · %d suspect" % (c["ALERT"], c["SUSPECT"]))
    if st.get("flock"):
        bits.append("%d flock" % st["flock"])
    sub = " · ".join(bits) or "nothing camera-like"
    app.text(8, 27, trunc(app, sub, 212, 11), size=11, color=cp0.MID, align="right",
             width=W - 16)
    app.text(8, 40, trunc(app, _status_line(st), 212, 11), size=11, color=cp0.DIM,
             align="right", width=W - 16)
    app.line(8, 54, W - 8, 54, cp0.DIM)
    if not order:
        app.text(0, 80, "no camera evidence yet", size=13, color=cp0.MID,
                 align="center", width=W)
        app.text(0, 98, "a shows all %d devices" % len(devs), size=11, color=cp0.DIM,
                 align="center", width=W)
    else:
        rows = []
        for d in order:
            tag = d["tag"] or ("ap" if d["kind"] == "ap" else "")
            left = MARK[d["level"]] + " " + trunc(app, d["name"], 200, 13)
            col = cp0.DIM if d.get("mine") is not None else TAG_COL[d["level"]]
            rows.append((left, tag, col))
        app.list(rows, min(sel, len(rows) - 1), y=57, row_h=18, size=13)
    app.hint("enter · a %s · n lan · k alpr · m mute · ?" %
             ("less" if show_all else "all"))
    app.show()
    return order


def _kind_line(d):
    kind = {"ap": "access point", "sta": "wi-fi client", "host": "lan device",
            "ble": "bluetooth le"}[d["kind"]]
    bits = [kind]
    if d["vendor"]:
        bits.append(S.vendor_short(d["vendor"]) or d["vendor"][:12])
    elif d["random"]:
        bits.append("private mac" if d["kind"] != "ble" else "random addr")
    if d["channel"]:
        bits.append("ch%d" % d["channel"])
    if d["rssi"] is not None:
        bits.append("%d dBm" % d["rssi"])
    return " · ".join(bits)


def draw_detail(app, d, st):
    app.clear()
    mine = d.get("mine") is not None
    app.title(trunc(app, d["name"], 200, 15), right="mine" if mine else d["level"])
    app.text(8, 28, trunc(app, _kind_line(d), W - 16, 12), size=12)
    sub = [d["mac"]]
    if d["kind"] == "ap":
        sub.append("open" if d["secure"] is False else "secured")
    if d["ap_ssid"]:
        sub.append("on " + d["ap_ssid"])
    if d["ip"]:
        sub.append(d["ip"])
    app.text(8, 44, trunc(app, " · ".join(sub), W - 16, 11), size=11, color=cp0.MID)
    y = 61
    lines = []
    for e in d["evidence"] or [{"text": "nothing camera-like so far"}]:
        wr = app.wrap(e["text"], W - 18 - app.text_width("· ", 12), 12)
        lines.append(("· " + wr[0], cp0.WHITE))
        lines += [("  " + ln, cp0.WHITE) for ln in wr[1:]]
    extra = []
    up = d.get("up")
    if up and up["listened"]:
        extra.append("up %s · %d%% active · %ds heard" % (
            S.fmt_rate(up["bps"]), round(100 * up["active"]), up["listened"]))
    pr = d.get("probe")
    if pr and pr.get("n"):
        extra.append("probes %d · %d wildcard · fingerprint %s" % (
            pr["n"], pr["wild"], "yes" if pr.get("ie") else "no"))
    ble = d.get("ble")
    if ble:
        bits = ["mfg %04X" % c for c in sorted(ble.get("mfg") or {})][:2]
        nsvc = len(ble.get("uuids") or [])
        if nsvc:
            bits.append("%d services" % nsvc)
        extra.append("ble " + (" · ".join(bits) or "no maker data"))
    if d["ip"]:
        extra.append("ports: " + (" ".join(str(p) for p in d["ports"]) or "none open"))
    if d["kind"] == "ap" and st["sources"]["alfa"]:
        cl = [x for x in st["devices"] if x["bssid"] == d["mac"]]
        upl = sum(1 for x in cl if x.get("up") and x["up"]["uploader"])
        extra.append("clients %d · %d uploading steadily" % (len(cl), upl))
    room = (148 - y) // 14
    lines = lines[:max(1, room - len(extra))] + [(x, cp0.MID) for x in extra]
    for ln, col in lines[:room]:
        app.text(8, y, trunc(app, ln, W - 16, 12) if col == cp0.WHITE else
                 trunc(app, ln, W - 16, 11), size=12 if col == cp0.WHITE else 11, color=col)
        y += 14
    app.hint("l locate · %s · v raw · ? · esc" % ("u not mine" if mine else "o mine"))
    app.show()


def draw_locate(app, d, r, muted, note=""):
    tip = TIP if not d.get("flock") and d["kind"] != "ble" else \
        "walk: the number rises as you get closer"
    app.clear()
    app.title("locate", right=trunc(app, d["name"], 190, 12))
    if r["rssi"] is None:
        app.text(0, 54, "--", size=34, bold=True, align="center", width=W)
        app.text(0, 98, note or "waiting for a signal…", size=12, color=cp0.MID,
                 align="center", width=W)
        app.text(0, 124, tip, size=11, color=cp0.DIM, align="center", width=W)
        app.hint("m %s · esc back" % ("unmute" if muted else "mute"))
        app.show()
        return
    rssi = int(round(r["rssi"]))
    src = r["src"] + (" · %ds old" % r["age"] if r["age"] and r["age"] > 6 else "")
    w.big_number(app, 12, 28, str(rssi), unit="dBm", label=src)
    word = r["trend"]
    tw = app.text_width(word.upper(), 20, bold=True)
    x = W - 14 - tw
    if word == "warmer":
        app.rect(x - 4, 31, tw + 8, 24, fill=cp0.WHITE)
        app.text(x, 30, word.upper(), size=20, bold=True, color=cp0.BLACK)
    else:
        app.text(x, 30, word.upper(), size=20, bold=True,
                 color=cp0.WHITE if word == "colder" else cp0.MID)
    app.text(8, 58, "%+.0f dB" % r["delta"], size=11, color=cp0.MID,
             align="right", width=W - 22)
    w.meter(app, 12, 88, W - 24, S.rssi_frac(r["rssi"]), h=11)
    if len(r["hist"]) >= 2:
        w.sparkline(app, r["hist"], 12, 104, W - 24, 16, color=cp0.MID)
    up = d.get("up")
    if up and up["listened"]:
        jump = " · jump x%.0f" % up["jump"] if up.get("jump") else ""
        app.text(12, 124, "up %s%s" % (S.fmt_rate(up.get("recent_bps") or up["bps"]), jump),
                 size=11, color=cp0.WHITE)
        app.text(0, 138, tip, size=11, color=cp0.DIM, align="center", width=W)
    else:
        app.text(0, 131, tip, size=11, color=cp0.DIM, align="center", width=W)
    app.hint("m %s · esc back" % ("unmute" if muted else "mute"))
    app.show()


NEAR_ROWS = 5


def draw_near(app, db, fix, sel, gps_src, busy=None):
    """Known ALPRs near the fix. Returns the list shown (for scrolling)."""
    app.clear()
    right = "sample" if gps_src == "sample" else (
        ("gps %s sat" % fix["sats"]) if fix and fix.get("sats") else
        ("gps" if fix else "no fix"))
    app.title("known ALPRs", right=right)
    if busy:
        app.text(0, 62, busy, size=15, align="center", width=W)
        app.text(0, 88, "the request names only the country", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("esc back (keeps going)")
        app.show()
        return []
    if db is None:
        app.text(0, 44, "no ALPR list on the device yet", size=15, align="center", width=W)
        app.text(0, 68, "d downloads every ALPR mapped in", size=12, color=cp0.MID,
                 align="center", width=W)
        app.text(0, 84, "OpenStreetMap for %s (a few minutes)" % S.cfg("COUNTRY", "US"),
                 size=12, color=cp0.MID, align="center", width=W)
        app.text(0, 108, "or: cli.py fetch-alpr --country US", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("d download · esc back")
        app.show()
        return []
    app.text(8, 28, trunc(app, "%s list · %s · %s cameras" % (
        db.country, db.fetched, format(db.n, ",")), W - 16, 11), size=11, color=cp0.DIM)
    if not fix:
        app.text(0, 58, "no GPS fix", size=17, bold=True, align="center", width=W)
        why = {"none": "no GPS found (gpsd or LoRa cap)", "off": "GPS is off (FINDCAM_GPS)",
               "gpsd": "gpsd is running; waiting for satellites",
               "serial": "reading the LoRa cap GPS; go outside"}.get(gps_src, gps_src)
        app.text(0, 84, why, size=12, color=cp0.MID, align="center", width=W)
        app.text(0, 104, "distances need your position", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("d update list · esc back")
        app.show()
        return []
    cams = db.near(fix["lat"], fix["lon"], limit=20)
    if not cams:
        app.text(0, 70, "none mapped within 25 km", size=15, align="center", width=W)
        app.hint("d update list · esc back")
        app.show()
        return []
    moving = fix.get("track") is not None and (fix.get("speed") or 0) >= 2.0
    sel = min(sel, len(cams) - 1)
    top = max(0, min(sel - NEAR_ROWS + 1, len(cams) - NEAR_ROWS)) if sel >= NEAR_ROWS else 0
    y0, rh = 44, 19
    for i, c in enumerate(cams[top:top + NEAR_ROWS]):
        j = top + i
        yy = y0 + i * rh
        on = j == sel
        fg = cp0.BLACK if on else cp0.WHITE
        if on:
            app.rect(4, yy, W - 8, rh - 1, fill=cp0.WHITE)
        rel = (c["bearing"] - fix["track"]) % 360 if moving else c["bearing"]
        arrow(app, 16, yy + rh // 2, rel, color=fg)
        left = "%s %s" % (S.fmt_dist(c["dist"]), S.cardinal(c["bearing"]))
        app.text(30, yy + 1, left, size=13, bold=True, color=fg)
        bits = [c["maker"] or ("" if c["operator"] else "maker unknown")]
        if c["dir"] >= 0:
            bits.append("faces %s" % S.cardinal(c["dir"]))
        if c["operator"] and c["operator"] != c["maker"]:
            bits.append(c["operator"])
        who = " · ".join(b for b in bits if b)
        lw = app.text_width(left, 13, bold=True)
        app.text(8, yy + 3, trunc(app, who, W - 52 - lw, 11), size=11,
                 color=cp0.BLACK if on else cp0.MID, align="right", width=W - 18)
    app.text(8, 140, "arrows: %s" % ("up = where you're heading" if moving else "north is up"),
             size=11, color=cp0.DIM)
    app.hint("f/x scroll · d update list · esc back")
    app.show()
    return cams


# ---------------------------------------------------------------- loop
def _load_db():
    return S.AlprDB(S.sample_alpr()) if S.mode() == "sample" else S.AlprDB.load()


def main():
    app = cp0.App("findcam", fps=8)
    sess = None
    src_job = app.background(S.sources)
    src = None
    screen, sel, show_all, muted = "idle", 0, False, False
    cur, order = None, []
    alerted, last_beep = set(), 0.0
    note = ""
    gps, db_job, db, fetch_job, near_sel, near_back = None, None, None, None, 0, "idle"
    fetch_bytes = [0]
    hand_i, hand_done, hand_back = 0, set(), "idle"
    try:
        while app.running:
            app.esc_quits = (screen == "idle")
            if src is None and src_job["done"]:
                src = src_job.get("result") or {}
            for k in app.keys(0.1):
                if k.name in ("?", "help"):
                    app.message(ABOUT, title="findcam  about", keys=KEYS.get(screen))
                elif k.name == "h" and screen in ("idle", "watch"):
                    hand_back, screen = screen, "hand"
                elif screen == "hand":
                    n = len(S.HAND_STEPS)
                    if k.name in ("up", "left"):
                        hand_i = (hand_i - 1) % n
                    elif k.name in ("down", "right"):
                        hand_i = (hand_i + 1) % n
                    elif k.name in ("enter", "space"):
                        if hand_i in hand_done:
                            hand_done.discard(hand_i)
                        else:
                            hand_done.add(hand_i)
                            hand_i = min(n - 1, hand_i + 1)
                    elif k.name == "esc":
                        screen = hand_back
                elif k.name == "k" and screen in ("idle", "watch"):
                    near_back, screen, near_sel = screen, "near", 0
                    if gps is None:
                        gps = S.GpsFeed()
                        gps.start()
                    if db is None and db_job is None:
                        db_job = app.background(_load_db)
                elif screen == "near":
                    if k.name == "up":
                        near_sel = max(0, near_sel - 1)
                    elif k.name == "down":
                        near_sel = min(19, near_sel + 1)
                    elif k.name == "d" and not fetch_job:
                        cc = S.cfg("COUNTRY", "US").upper()
                        ch = app.menu(["download all ALPRs in %s" % cc, "cancel"],
                                      title="known ALPRs")
                        if ch == 0:
                            fetch_bytes[0] = 0
                            fetch_job = app.background(
                                S.fetch_alpr, cc,
                                progress=lambda n: fetch_bytes.__setitem__(0, n))
                    elif k.name == "esc":
                        if gps:
                            gps.stop()
                            gps = None
                        screen = near_back
                elif screen == "idle":
                    if k.name in ("space", "n") and src is not None:
                        sess = S.Session(src)
                        sess.start()
                        if k.name == "n":
                            sess.scan_lan()
                        screen, sel = "watch", 0
                elif k.name == "v" and sess:
                    app.message(sess.raw_text(), title="raw  (%s)" % S.mode())
                elif k.name == "m":
                    muted = not muted
                elif screen == "watch":
                    if k.name == "up":
                        sel = max(0, sel - 1)
                    elif k.name == "down":
                        sel = min(max(0, len(order) - 1), sel + 1)
                    elif k.name == "a":
                        show_all, sel = not show_all, 0
                    elif k.name == "n":
                        if not sess.scan_lan() and not sess.src.get("lan"):
                            app.message("Join the network first (the rental's Wi-Fi), "
                                        "then press n. findcam only scans the /24 it is on.",
                                        title="lan scan")
                    elif k.name == "enter" and order:
                        cur = order[min(sel, len(order) - 1)]
                        sess.focus(cur)
                        screen = "detail"
                    elif k.name == "esc":
                        sess.stop()
                        sess, screen, alerted = None, "idle", set()
                elif screen == "detail":
                    if k.name in ("l", "enter"):
                        ok, why = sess.can_locate(cur)
                        if ok:
                            sess.locate(cur)
                            note, screen = "", "locate"
                        else:
                            app.message(why, title="locate")
                    elif k.name == "o" and cur.get("mine") is None:
                        if not sess.mark_mine(cur):
                            app.message("couldn't save the mine list", title="mine")
                    elif k.name == "u" and cur.get("mine") is not None:
                        sess.unmark_mine(cur)
                    elif k.name == "esc":
                        sess.unfocus()
                        screen = "watch"
                elif screen == "locate":
                    if k.name == "esc":
                        sess.target = None
                        screen = "detail"
            if not app.running:
                break

            if db_job and db_job["done"]:
                db, db_job = db_job.get("result"), None
            if fetch_job and fetch_job["done"]:
                if fetch_job.get("error"):
                    app.message("download failed:\n%s" % fetch_job["error"], title="known ALPRs")
                else:
                    r = fetch_job.get("result") or {}
                    app.message("saved %s cameras (%d kB)." % (format(r.get("n", 0), ","),
                                                              r.get("bytes", 0) // 1024),
                                title="known ALPRs")
                    db, db_job = None, app.background(_load_db)
                fetch_job = None

            if screen == "idle":
                draw_idle(app, src)
                continue
            if screen == "near":
                busy = None
                if fetch_job:
                    busy = "downloading %.1f MB" % (fetch_bytes[0] / 1e6) if fetch_bytes[0] \
                        else "asking OpenStreetMap…"
                elif db_job:
                    busy = "loading the list…"
                fix = gps.fix() if gps else None
                shown = draw_near(app, db, fix, near_sel, gps.source if gps else "none", busy)
                near_sel = min(near_sel, max(0, len(shown) - 1))
                continue
            if screen == "hand" and not sess:
                draw_hand(app, hand_i, hand_done)
                continue
            st = sess.status()
            now = time.time()
            alerts = {d["mac"] for d in st["devices"] if d["level"] == "ALERT"}
            if alerts - alerted and not muted:
                cp0.tone(freq=1040, ms=160, volume=0.4)
            alerted |= alerts
            if screen == "hand":                    # the watch keeps going behind it
                draw_hand(app, hand_i, hand_done)
                continue
            if screen == "watch":
                order = draw_watch(app, st, sel, show_all, muted)
                continue
            cur = next((d for d in st["devices"] if d["mac"] == cur["mac"]), cur)
            if screen == "detail":
                draw_detail(app, cur, st)
            else:
                r = sess.reading(cur["mac"])
                draw_locate(app, cur, r, muted, note)
                if r["rssi"] is not None and not muted:
                    gap = max(0.2, 1.1 - S.rssi_frac(r["rssi"]))
                    if now - last_beep > gap:
                        cp0.tone(freq=S.beep_freq(r["rssi"]), ms=60, volume=0.35)
                        last_beep = now
    finally:
        if sess:
            sess.stop()
        if gps:
            gps.stop()


if __name__ == "__main__":
    main()
