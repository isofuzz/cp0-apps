#!/usr/bin/env python3
"""trackers: is a Bluetooth tracker following me?

trackers listens passively to Bluetooth LE advertisements and watches which
devices stay near you over time. An AirTag, Tile, SmartTag or Chipolo that was
slipped into your bag or car keeps advertising from wherever you go, so it shows
up in sweep after sweep at a steady strength. Passers-by and shop beacons do not.

It never connects to, pairs with or sends anything to a device. Without BlueZ
(headless preview, a desktop) it plays a built-in sample so every screen renders.

  space    start a sweep (idle)        enter  list / detail
  up/down  pick                         m      mark a device as yours
  l        find it (on a device): warmer / colder meter and beep
  v        raw data                     ?      help        esc  back / quit
  t        tyre sensors on/off (during a sweep; needs the RTL-SDR dongle)

Tyre sensors are a second, separate source: with t, rtl_433 listens on the
RTL-SDR for car tyre-pressure sensors (TPMS) and the same car turning up near
you again and again is listed next to the Bluetooth devices, as "tyre ...".
It is off until asked for, because it takes the dongle; t again, esc, or
quitting gives the dongle back.

The logic is in trackers.py; the BlueZ polling is in btscan.py.

Preview on a computer:
    tools/cp0-preview apps/trackers "space wait:5 enter down enter ? esc v esc esc esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # find trackers.py

import cp0
import cp0widgets as w
import trackers as T

ABOUT = (
    "trackers checks whether a Bluetooth tracker is staying near you.\n\n"
    "What they are: AirTags, Tile, Samsung SmartTags and Chipolos are small "
    "tags that broadcast a Bluetooth signal so their owner can find them. They "
    "are meant for keys and bags. Someone can also drop one into your bag, "
    "jacket or car to follow you.\n\n"
    "How it works: it listens, round after round. It remembers when each "
    "device first showed up, how often it was heard and how strong it was. A "
    "device that stays close for several minutes while you move is marked "
    "FOLLOWING.\n\n"
    "Did you move? About once a minute it notes which Wi-Fi networks are "
    "around you (and the GPS position, if a LoRa cap has a fix). If most of "
    "them changed while a device was with you, you moved. If you stayed put, "
    "a device that sits near you is only marked 'watch': it is probably a "
    "neighbour's or your own. The 'you:' line shows moved, still, or unknown "
    "(no Wi-Fi or GPS to tell; then it judges on time alone, as before). "
    "TRACKERS_NEED_MOVE=0 in ~/.config/cp0/settings turns the check off.\n\n"
    "Known tag types are named from what they advertise (Apple's "
    "Find My payload, Tile, SmartTag and Chipolo identifiers). Anything else "
    "is judged on persistence alone.\n\n"
    "For a good result, walk around for ten minutes or so. A real follower "
    "keeps pace with you. A shop beacon or a neighbour's gadget stays where it "
    "is and fades as you leave. Fixed beacons in a shop are normal, and so are "
    "your own phone, watch and earbuds: mark them as yours.\n\n"
    "Limits: a tag that is out of range, or one that only advertises every "
    "few seconds, can be missed. Many tags change their address, so a long "
    "run of short sightings can be the same tag. Treat a flag as a reason to "
    "look, not as proof.\n\n"
    "Cars: with the RTL-SDR dongle plugged in, a sweep can also listen for "
    "car tyre-pressure sensors. Every car has four, each "
    "with a fixed ID, so the same ID near you again and again is the same "
    "car. Rows that start with 'tyre' are these, and x3 means three separate "
    "sightings. A car is flagged after three sightings a few minutes apart, "
    "in different places; one parked next to you stays at 'watch'. Mark your "
    "own car as yours. It listens on 315 and 433.92 MHz in turn, so it misses "
    "some packets, and a sensor only speaks about once a minute while the "
    "car moves. While it is on, no other app can use the dongle; turning it "
    "off or stopping the sweep gives it back.\n\n"
    "Finding it: open a device and press l. The number and the beep rise as you "
    "get closer. Move slowly, and hold the Zero against each pocket and seam in "
    "turn: a tag in your bag reads far stronger when you touch the right spot.\n\n"
    "Tags change their Bluetooth address to stay anonymous. When a tag goes quiet "
    "and one new tag of the same type appears in its place, they are counted as "
    "the same one.\n\n"
    "It is passive: it never connects to or pairs with anything.\n\n"
    "Use it on your own devices and to check yourself. Do not use it to hunt "
    "for other people's belongings.")

KEYS = {
    "idle": [("space", "start a sweep")],
    "scanning": [("enter", "open the list"),
                 ("t", "tyre sensors on or off"),
                 ("m", "mark the top device as yours"),
                 ("v", "raw view"),
                 ("esc", "stop the sweep")],
    "list": [("up/down", "pick a device"),
             ("enter", "open its detail"),
             ("m", "mark it as yours, or not"),
             ("v", "raw view"),
             ("esc", "back to the sweep")],
    "detail": [("l", "find it (signal meter)"),
               ("up/down", "scroll"),
               ("m", "mark it as yours, or not"),
               ("v", "raw view"),
               ("esc", "back to the list")],
    "find": [("b", "beep on or off"),
             ("esc", "back to the device")],
}

LEVEL_COLOR = {"following": cp0.BAD, "watch": cp0.WARN, "passing": cp0.MID}


def _fit(app, s, maxw, size=12, bold=False):
    s = str(s)
    if app.text_width(s, size, bold) <= maxw:
        return s
    while s and app.text_width(s + "…", size, bold) > maxw:
        s = s[:-1]
    return s + "…"


def _row(d):
    mark = "! " if d["level"] == "following" else ("~ " if d["level"] == "watch" else "")
    right = "%s %s" % (T.fmt_dur(d["span"]), d["dist"])
    return (mark + d["label"], right, LEVEL_COLOR[d["level"]])


def _fit_rows(app, rows):
    out = []
    for left, right, col in rows:
        out.append((_fit(app, left, cp0.W - 40 - app.text_width(right, 13)), right, col))
    return out


def help_overlay(app, screen="idle"):
    prev = app.esc_quits
    app.esc_quits = False
    try:
        app.message(ABOUT, title="trackers  about", keys=KEYS[screen])
    finally:
        app.esc_quits = prev


# ---------------------------------------------------------------- screens
def draw_idle(app, feeder_mode_real):
    app.clear()
    app.title("trackers", right="ready" if feeder_mode_real else "sample")
    app.text(0, 30, "is a tracker following you?", size=15, bold=True,
             align="center", width=cp0.W)
    msg = ("It listens for Bluetooth tags that keep showing up near you. "
           "Walk around a bit while it runs, so a real follower stands out "
           "from fixed beacons.")
    y = 56
    for ln in app.wrap(msg, cp0.W - 32, 12):
        app.text(0, y, ln, size=12, color=cp0.MID, align="center", width=cp0.W)
        y += 15
    app.text(0, 124, "space  start a sweep", size=13, bold=True, align="center", width=cp0.W)
    app.hint("space start · ? help · esc quit")


def draw_unavailable(app, fd):
    app.clear()
    app.title("trackers", right="unavailable")
    app.text(0, 36, "bluetooth unavailable", size=17, bold=True, color=cp0.WARN,
             align="center", width=cp0.W)
    y = 66
    for ln in app.wrap(fd.note or "no bluetooth adapter", cp0.W - 32, 12)[:3]:
        app.text(0, y, ln, size=12, color=cp0.MID, align="center", width=cp0.W)
        y += 15
    app.text(0, 122, "not watching: no alarm will sound", size=11, color=cp0.DIM,
             align="center", width=cp0.W)
    app.hint("space retry · esc back")


def draw_scanning(app, fd, rows, now):
    if fd.mode == "unavailable":
        draw_unavailable(app, fd)
        return
    fol = [d for d in rows if d["level"] == "following"]
    app.clear()
    app.title("trackers", right="%s · %d" % (T.fmt_clock(fd.sweep.elapsed(now)), len(rows)))
    y = 27
    if fol:
        app.rect(0, 24, cp0.W, 20, fill=cp0.BAD)
        extra = " +%d" % (len(fol) - 1) if len(fol) > 1 else ""
        app.text(8, 27, _fit(app, "FOLLOWING  " + fol[0]["label"] + extra, cp0.W - 16, 13, True),
                 size=13, bold=True, color=cp0.WHITE)
        y = 48
    else:
        src = "sample" if fd.mode == "sample" else "listening"
        watch = sum(1 for d in rows if d["level"] == "watch")
        app.text(8, 27, "%s · %d heard · %d to watch%s" % (
            src, len(rows), watch, " · tyres on" if fd.tpms_on else ""),
                 size=12, color=cp0.MID)
        y = 46
    if fd.sweep.need_move:
        chip = T.CHIP[fd.sweep.motion.status(now)["state"]]
    else:
        chip = "move check off"
    app.text(8, y, chip, size=10, color=cp0.MID, align="right", width=cp0.W - 16)
    if fd.tpms_note:                                # why the tyre source is off
        app.text(8, y, _fit(app, fd.tpms_note, cp0.W - 120, 10), size=10, color=cp0.WARN)
    elif rows or fd.tpms_on:
        app.text(8, y, "bluetooth + car tyres (sdr)" if fd.tpms_on else "most persistent",
                 size=10, color=cp0.DIM)
    if rows:
        app.list(_fit_rows(app, [_row(d) for d in rows[:4]]), -1, y=y + 12,
                 row_h=18, size=13)
    else:
        app.text(0, 90, "nothing heard yet", size=13, color=cp0.MID, align="center", width=cp0.W)
    app.hint("enter list · t tyres · m mine · esc stop")


def draw_list(app, fd, rows, sel, now):
    app.clear()
    fol = any(d["level"] == "following" for d in rows)
    app.title("trackers", right="FOLLOWING" if fol else "%d heard" % len(rows))
    if rows:
        app.list(_fit_rows(app, [_row(d) for d in rows]), sel, y=26, row_h=19, size=14)
    else:
        app.text(0, 80, "nothing heard yet", size=13, color=cp0.MID, align="center", width=cp0.W)
    app.hint("enter detail · m mine · v raw · esc back")


def draw_detail(app, d, top, need_move=True):
    """Returns the number of advice lines (so the caller can clamp scrolling)."""
    app.clear()
    if d is None:
        app.title("device")
        app.text(0, 78, "no longer heard", size=14, color=cp0.MID, align="center", width=cp0.W)
        app.hint("esc back")
        return 0
    app.title("device", right=T.fmt_dur(d["span"]) + " seen")
    app.text(8, 26, _fit(app, d["label"], cp0.W - 16, 15, True), size=15, bold=True)
    tyre = d.get("src") == "tpms"
    sub = d["address"] + ("  " + d["vendor"] if d["vendor"] else "")
    if d.get("was"):
        sub = "%s  changed address %dx" % (d["address"], len(d["was"]))
    if tyre:
        sub = "%s  id %s" % (d["model"], d["id"])
    app.text(8, 45, _fit(app, sub, cp0.W - 16, 11), size=11, color=cp0.MID)
    head = {"following": "FOLLOWING", "watch": "watching", "passing": "passing"}[d["level"]]
    if d["mine"]:
        head = "marked yours"
    app.text(8, 59, head, size=13, bold=True, color=LEVEL_COLOR[d["level"]] if not d["mine"] else cp0.MID)
    app.text(8, 60, _fit(app, d["kind"] or "unknown type", 150, 11), size=11, color=cp0.MID,
             align="right", width=cp0.W - 16)
    if tyre:
        app.text(8, 74, "%d sightings over %s · %d packets" % (
            d["sightings"], T.fmt_dur(d["span"]), d["rounds"]), size=12)
        app.text(8, 87, _fit(app, "last %s ago%s" % (
            T.fmt_dur(d["gap"]), " · " + d["reading"] if d["reading"] else ""),
            cp0.W - 16, 12), size=12)
    else:
        app.text(8, 74, "seen %s · %d%% of rounds" % (T.fmt_dur(d["span"]),
                                                      round(d["ratio"] * 100)), size=12)
        sig = "--" if d["avg"] is None else "%d dBm" % round(d["avg"])
        app.text(8, 87, "signal %s · %s · %s" % (sig, d["dist"], d["trend"]), size=12)
    mv = T.move_text(d["move"]) + ("" if need_move else " (check off)")
    app.text(8, 100, _fit(app, mv, cp0.W - 16, 12), size=12,
             color=cp0.WARN if d["capped"] else cp0.WHITE)
    app.line(8, 117, cp0.W - 8, 117, cp0.DIM)
    lines = app.wrap(T.advice(d), cp0.W - 24, 11)
    rows = 2
    top = max(0, min(top, max(0, len(lines) - rows)))
    for i in range(rows):
        if top + i < len(lines):
            app.text(8, 121 + i * 13, lines[top + i], size=11)
    pos = " %d/%d" % (min(top + rows, len(lines)), len(lines)) if len(lines) > rows else ""
    app.hint(("" if tyre else "l find it · ") + "up/dn%s · m mine · esc" % pos)
    return len(lines)


def draw_find(app, d, sig, beep):
    """Walk to it: one big number, a warmer/colder word, a meter and a trace."""
    app.clear()
    app.title("find it", right=_fit(app, d["label"] if d else "", 200, 12))
    if sig is None or sig["age"] > 20:
        app.text(0, 58, "--", size=34, bold=True, align="center", width=cp0.W)
        app.text(0, 104, "lost it: go back to where it was last strong", size=12, color=cp0.MID,
                 align="center", width=cp0.W)
        app.hint("b %s · esc back" % ("quiet" if beep else "beep"))
        return
    old = "%ds ago" % sig["age"] if sig["age"] >= 6 else "signal"
    w.big_number(app, 12, 28, "%d" % round(sig["rssi"]), unit="dBm", label=old)
    word = sig["trend"].upper()
    x = cp0.W - 14 - app.text_width(word, 20, True)
    if word == "WARMER":
        app.rect(x - 4, 31, cp0.W - 10 - x + 4, 24, fill=cp0.WHITE)
    app.text(x, 30, word, size=20, bold=True, color={"WARMER": cp0.BLACK, "COLDER": cp0.WHITE}.get(
        word, cp0.MID))
    app.text(8, 60, "best %d" % round(sig["best"]), size=11, color=cp0.MID, align="right",
             width=cp0.W - 22)
    w.meter(app, 12, 88, cp0.W - 24, T.meter_frac(sig["rssi"]), h=11)
    if len(sig["hist"]) >= 2:
        w.sparkline(app, sig["hist"], 12, 104, cp0.W - 24, 20, color=cp0.MID)
    tip = ("very close: check seams, pockets, linings" if sig["rssi"] >= -50 else
           "move slowly, a few seconds per spot")
    app.text(0, 131, tip, size=11, color=cp0.MID, align="center", width=cp0.W)
    app.hint("b %s · esc back" % ("quiet" if beep else "beep"))


# ---------------------------------------------------------------- main loop
def main():
    app = cp0.App("trackers", fps=12)
    fd = T.Feeder()
    screen, sel, top, detail_addr = "idle", 0, 0, None
    detail_max = 0
    alerted = set()
    beep, next_beep = True, 0.0                      # the finder's beep
    try:
        while app.running:
            app.esc_quits = (screen == "idle")
            now = fd.now()
            rows = fd.report() if screen != "idle" else []
            fol = [d for d in rows if d["level"] == "following"]
            if detail_addr:
                detail_addr = fd.current(detail_addr)   # it may have changed address
            for d in fol if fd.live else ():        # beep only for live data
                if alerted.intersection(d.get("was") or ()):
                    alerted.add(d["address"])       # the same tag, already announced
                if d["address"] not in alerted:
                    alerted.add(d["address"])
                    cp0.tone(1760, 140)
                    cp0.tone(1320, 200)
            if rows:
                sel = max(0, min(sel, len(rows) - 1))
            else:
                sel = 0

            for k in app.keys():
                n = k.name
                if n in ("?", "help"):
                    help_overlay(app, screen)
                elif screen == "idle":
                    if n == "space":
                        alerted.clear()
                        fd.start()
                        screen = "scanning"
                elif n == "v":
                    app.esc_quits = False
                    app.message(fd.raw_text(now), title="trackers  raw")
                elif screen == "scanning" and fd.mode == "unavailable":
                    if n == "space":                    # retry the adapter
                        fd.stop()
                        fd.start()
                    elif n in ("esc", "del"):
                        fd.stop()
                        screen = "idle"
                elif screen == "scanning":
                    if n == "enter":
                        screen, sel = "list", 0
                    elif n == "t":                      # tyre sensors: takes / frees the dongle
                        fd.tpms_toggle()
                    elif n == "m" and rows:
                        fd.mark_mine(rows[0]["address"], not rows[0]["mine"])
                    elif n in ("esc", "del"):
                        fd.stop()
                        screen = "idle"
                elif screen == "list":
                    if n in ("up", "f", "k") and rows:
                        sel = (sel - 1) % len(rows)
                    elif n in ("down", "x", "j") and rows:
                        sel = (sel + 1) % len(rows)
                    elif n == "enter" and rows:
                        detail_addr, top, screen = rows[sel]["address"], 0, "detail"
                    elif n == "m" and rows:
                        fd.mark_mine(rows[sel]["address"], not rows[sel]["mine"])
                    elif n in ("esc", "del"):
                        screen = "scanning"
                elif screen == "detail":
                    if n in ("up", "f"):
                        top = max(0, top - 1)
                    elif n in ("down", "x"):
                        top = min(top + 1, detail_max)
                    elif n == "m":
                        cur = fd.get(detail_addr, now)
                        if cur:
                            fd.mark_mine(detail_addr, not cur["mine"])
                    elif n == "l" and not str(detail_addr).startswith("tpms:"):
                        screen = "find"
                    elif n in ("esc", "del"):
                        screen = "list"
                elif screen == "find":
                    if n == "b":
                        beep = not beep
                    elif n in ("esc", "del"):
                        screen = "detail"

            if screen == "idle":
                draw_idle(app, T.real_allowed())
            elif screen == "scanning":
                draw_scanning(app, fd, rows, now)
            elif screen == "list":
                draw_list(app, fd, rows, sel, now)
            elif screen == "find":
                sig = fd.signal(detail_addr)
                draw_find(app, fd.get(detail_addr, now), sig, beep)
                if beep and fd.live and sig and sig["age"] <= 6 and time.time() >= next_beep:
                    frac = T.meter_frac(sig["rssi"])
                    cp0.tone(freq=int(300 + 1400 * frac), ms=50, volume=0.3)
                    next_beep = time.time() + 1.1 - 0.9 * frac
            else:
                n_lines = draw_detail(app, fd.get(detail_addr, now), top, fd.sweep.need_move)
                detail_max = max(0, n_lines - 2)        # draw_detail shows 2 rows
                top = min(top, detail_max)
            app.show()
    finally:
        fd.stop()


if __name__ == "__main__":
    main()
