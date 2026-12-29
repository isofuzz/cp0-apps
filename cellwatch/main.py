#!/usr/bin/env python3
"""cellwatch: is a fake cell tower (IMSI catcher / Stingray) near you?

Scans GSM 850/900 with the RTL-SDR (kalibrate-rtl) and judges the cells it
hears. In the US no carrier runs GSM any more, so any GSM cell is a red flag;
elsewhere it compares against a baseline you saved for the place.

  idle      region, place + baseline age; s scan, b baseline, p place, r region
  scanning  progress per band (esc cancels and kills kal)
  results   overall level and each cell: band, channel, MHz, power bar, flags
  detail    enter on a cell: strength, offset, every reason; t trusts it here
  ? help    the threat, the method, the limits

Receive only. Headless, sample kal output renders every screen and no process
runs.

Preview:
    tools/cp0-preview apps/cellwatch "s wait:2 enter esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cellwatch as C

W, H = cp0.W, cp0.H

ABOUT = (
    "cellwatch listens for a fake cell tower: an IMSI catcher, or 'Stingray'.\n\n"
    "The usual trick: jam or refuse LTE so your phone drops to 2G GSM, then offer "
    "a GSM cell the attacker runs. GSM never proves the tower is real, and its "
    "encryption is weak or can be turned off.\n\n"
    "In the US, no carrier runs GSM any more. AT&T shut it on 1 Jan 2017; "
    "T-Mobile, the last one, on 3 Aug 2026; Verizon never had it. So with region "
    "'us' ANY GSM cell is a SUSPECT, and a strong one is an ALERT. Abroad (or near "
    "a small regional network that may still run GSM) switch to region 'other' "
    "with r: then only your baseline counts.\n\n"
    "Baseline: stand where you usually are, scan, press b. Later scans there flag "
    "NEW cells, cells that BLINK in since the last scan, a cell LOUD over the rest, "
    "a known cell with a BOOST of 15 dB, and a CLOCK that's kHz off the others "
    "(SDR-built fake cells often have poor clocks; real ones agree within 1 kHz). "
    "ALERT = new/blink/boost AND strong. It beeps.\n\n"
    "How: kal (kalibrate-rtl) sweeps each band and finds cells by their GSM "
    "beacon burst. A scan takes minutes on this CPU. l keeps scanning in a loop.\n\n"
    "Limits: it sees GSM only, on 850 and 900. It can't see LTE/5G catchers, or "
    "GSM on PCS-1900/DCS-1800 (above the dongle's range). It doesn't decode cell "
    "IDs, so a copy of a real cell's channel hides. Power changes as you move. "
    "In the US, 929-932 MHz pagers can look like GSM, so us scans 850 only "
    "(CELLWATCH_BANDS to change). A hit is a reason to look, not proof.\n\n"
    "Settings (~/.config/cp0/settings): CELLWATCH_REGION us|other, "
    "CELLWATCH_BANDS GSM850,EGSM, CELLWATCH_GAIN dB, CELLWATCH_STRONG_DB (dB over "
    "the floor, default 20).\n\n"
    "Receive only: it never transmits. Use it to protect yourself."
)

KEYS = {
    "idle": [("s", "scan"), ("b", "save the baseline"), ("p", "change place"),
             ("r", "region: us or other"), ("enter", "last results (once you have some)")],
    "scanning": [],
    "results": [("up/down", "pick a cell"), ("enter", "open it"), ("s", "scan again"),
                ("b", "save the baseline"), ("l", "loop scanning on or off"),
                ("m", "mute or unmute"), ("v", "raw kal output")],
    "detail": [("up/down", "scroll the reasons"), ("t", "trust this cell (flagged only)"),
               ("v", "raw kal output")],
}

FLAG_SHORT = {"GSM": "gsm", "NEW": "new", "BLINK": "blink", "LOUD": "loud",
              "BOOST": "boost", "CLOCK": "clock"}
BAND_SHORT = {"GSM-850": "850", "GSM-900": "900", "E-GSM-900": "900", "GSM-R-900": "R"}


def level_badge(app, x, y, lvl, size=22):
    """Pure B/W level: ALERT in reverse video, SUSPECT bold white, CLEAR grey."""
    w = app.text_width(lvl, size, bold=True)
    if lvl == "ALERT":
        app.rect(x - 4, y - 1, w + 8, size + 6, fill=cp0.WHITE)
        app.text(x, y, lvl, size=size, bold=True, color=cp0.BLACK)
    else:
        app.text(x, y, lvl, size=size, bold=True,
                 color=cp0.WHITE if lvl == "SUSPECT" else cp0.MID)
    return w


def bar(app, x, y, w, frac, h=7):
    frac = max(0.0, min(1.0, frac))
    app.rect(x, y, w, h, color=cp0.DIM)
    if frac > 0:
        app.rect(x + 1, y + 1, max(1, int((w - 2) * frac)), h - 2, fill=cp0.WHITE)


def strength_frac(c):
    if c.get("snr") is not None:
        return c["snr"] / 40.0
    if c.get("db") is not None:
        return (c["db"] - 80.0) / 50.0
    return 0.0


def plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def draw_idle(app, region, place, base, last):
    app.clear()
    app.title("cellwatch", right="fake-tower watch")
    rows = [("region", region, "no GSM here since 2026" if region == "us" else "baseline only"),
            ("place", place[:20], ""),
            ("baseline", (plural(len(base["cells"]), "cell")) if base else "none",
             ("saved %s ago" % C.age_str(base.get("saved"))) if base else "b saves one")]
    if last:
        rows.append(("last", last["level"], "%s · %s ago · enter" % (
            plural(len(last["rows"]), "cell"), C.age_str(last["time"]))))
    y = 30
    for label, val, note in rows:
        app.text(8, y, label, size=13, color=cp0.MID)
        app.text(80, y, val, size=13, bold=True)
        if note:
            app.text(8, y + 1, note, size=11, color=cp0.DIM, align="right", width=W - 16)
        y += 18
    y = 106
    for ln in app.wrap(C.HONEST, W - 16, 12)[:3]:
        app.text(8, y, ln, size=12, color=cp0.MID)
        y += 14
    app.hint("s scan · b base · p place · r region · ?")
    app.show()


def draw_scanning(app, pr, loop):
    app.clear()
    bands = pr["bands"]
    cur = bands[min(pr["idx"], len(bands) - 1)]
    app.title("cellwatch", right="band %d/%d" % (pr["idx"] + 1, len(bands)))
    app.text(0, 32, cur["name"], size=20, bold=True, align="center", width=W)
    frac = cur["frac"]
    bar(app, 24, 62, W - 48, frac, h=10)
    app.text(0, 78, "%ds of ~%ds · %d cells so far" % (cur["secs"], cur["est"], pr["found"]),
             size=12, color=cp0.MID, align="center", width=W)
    y = 100
    for b in bands[:3]:
        st = {"wait": "waiting", "run": "scanning %d%%" % int(100 * b["frac"]),
              "ok": "done · %d cells · %ds" % (b["cells"], b["secs"]),
              "error": "failed", "cancelled": "cancelled"}.get(b["status"], b["status"])
        on = b["status"] == "run"
        app.text(24, y, b["name"], size=13, bold=on, color=cp0.WHITE if on else cp0.MID)
        app.text(24, y, st, size=12, color=cp0.WHITE if on else cp0.DIM,
                 align="right", width=W - 48)
        y += 16
    app.hint("esc cancel%s · listen only" % (" · loop on" if loop else ""))
    app.show()


def draw_results(app, res, sel, region, place, muted, loop, pr=None):
    app.clear()
    rows, gone = res["rows"], res["gone"]
    app.title("cellwatch", right="%s · %s" % (region, place[:12]))
    level_badge(app, 12, 30, res["level"])
    flagged = sum(1 for r in rows if r["flags"])
    app.text(8, 30, "%d cells · %d flagged" % (len(rows), flagged) if rows else "no GSM cells",
             size=12, color=cp0.MID, align="right", width=W - 16)
    if pr:
        cur = pr["bands"][min(pr["idx"], len(pr["bands"]) - 1)]
        sub = "rescanning %s %d%%" % (BAND_SHORT.get(cur["name"], cur["name"]), 100 * cur["frac"])
    else:
        sub = "%s ago · took %ds" % (C.age_str(res["time"]), res["secs"])
    app.text(8, 45, sub, size=11, color=cp0.DIM, align="right", width=W - 16)
    items = list(rows) + [dict(g, gone=True) for g in gone]
    if not items:
        msg = res["notes"][0] if res["notes"] else "nothing heard"
        for i, ln in enumerate(app.wrap(msg, W - 32, 13)[:2]):
            app.text(0, 84 + 18 * i, ln, size=13, color=cp0.MID, align="center", width=W)
        app.hint("s scan · b base · %s · ? · esc back" % ("l stop" if loop else "l loop"))
        app.show()
        return items
    y0, rh, n = 62, 18, 5
    top = min(max(0, sel - n + 1), max(0, len(items) - n))
    for i, r in enumerate(items[top:top + n]):
        j = top + i
        y = y0 + i * rh
        on = j == sel
        fg = cp0.BLACK if on else cp0.WHITE
        if on:
            app.rect(4, y, W - 8, rh - 1, fill=cp0.WHITE)
        gone_row = r.get("gone")
        dim = cp0.BLACK if on else (cp0.DIM if gone_row else cp0.MID)
        ty = y + 2
        app.text(10, ty, BAND_SHORT.get(r["band"], r["band"][:4]), size=12, color=dim)
        app.text(34, ty, str(r["chan"]), size=13, bold=True, color=dim if gone_row else fg)
        app.text(72, ty, "%.1f" % r["freq"], size=12, color=dim)
        if gone_row:
            app.text(122, ty, "gone (in baseline)", size=12, color=dim)
        else:
            bx = 122
            if on:
                app.rect(bx, y + 5, 60, 7, color=cp0.BLACK)
                f = max(0.0, min(1.0, strength_frac(r)))
                if f:
                    app.rect(bx + 1, y + 6, max(1, int(58 * f)), 5, fill=cp0.BLACK)
            else:
                bar(app, bx, y + 5, 60, strength_frac(r))
            tag = "·".join(FLAG_SHORT[f] for f in r["flags"][:2]) or "ok"
            if len(r["flags"]) > 2:
                tag += "+"
            if r["level"] == "ALERT":
                tag = "! " + tag
            app.text(10, ty, tag, size=12, bold=r["level"] != "CLEAR",
                     color=fg if r["flags"] else dim, align="right", width=W - 20)
    if len(items) > n:
        h = max(6, (n * rh) * n // len(items))
        yy = y0 + (n * rh - h) * top // max(1, len(items) - n)
        app.rect(W - 3, yy, 2, h, fill=cp0.DIM)
    app.hint("enter · s scan · b base · %s · %s" % (
        "l stop" if loop else "l loop", "m on" if muted else "m mute"))
    app.show()
    return items


def draw_detail(app, r, scroll=0):
    """Returns the max scroll offset, so up/down can page the reasons."""
    app.clear()
    app.title("cellwatch", right=("gone" if r.get("gone") else r["level"].lower()))
    app.text(8, 29, "%s  ch %d" % (r["band"], r["chan"]), size=16, bold=True)
    app.text(8, 32, "%.1f MHz" % r["freq"], size=13, color=cp0.MID, align="right", width=W - 16)
    if r.get("gone"):
        lines = app.wrap("In this place's baseline but not heard this scan. Often just "
                         "fading or a busy tower; worth a look if a new cell showed up "
                         "at the same time.", W - 16, 12)
        y = 54
    else:
        bar(app, 8, 55, 110, strength_frac(r), h=9)
        s = ("%.0f dB over floor" % r["snr"]) if r.get("snr") is not None else (
            "%.0f dB" % r["db"] if r.get("db") is not None else "power ?")
        if r.get("base_db") is not None:
            s += " · base %.0f" % r["base_db"]
        app.text(126, 52, s, size=12)
        off = "offset %+.2f kHz" % r["offset_khz"]
        if r.get("dev_khz") is not None and r["dev_khz"] != r["offset_khz"]:
            off += " · %+.1f vs others" % r["dev_khz"]
        app.text(8, 69, off, size=12, color=cp0.MID)
        lines = []
        for why in (r["why"] or ["nothing odd about this cell"]):
            for i, ln in enumerate(app.wrap(why, W - 26, 12)):
                lines.append(("- " if i == 0 else "  ") + ln)
        y = 87
    rows = max(1, (H - 22 - y) // 14)
    scroll = max(0, min(scroll, len(lines) - rows))
    for ln in lines[scroll:scroll + rows]:
        app.text(8, y, ln, size=12)
        y += 14
    more = len(lines) > rows
    app.hint("%s%sv raw · esc back" % ("t trust here · " if r.get("flags") else "",
                                      "f/x more · " if more else ""))
    return max(0, len(lines) - rows)


def main():
    app = cp0.App("cellwatch", fps=8)
    store = C.Store()
    region = C.setting_region()
    place = store.place()
    scan, res, detail = None, None, None
    screen, sel = "idle", 0
    muted, loop, items = False, False, []
    beeps, next_beep = 0, 0.0
    dscroll, dmax = 0, 0

    def start_scan(show=True):
        nonlocal scan, screen
        if scan is None:
            scan = C.Scan(C.setting_bands(region), gain=C.setting_gain(), store=store).start()
        if show:
            screen = "scanning"

    def judge(cells, bands, secs, raw, when):
        base = store.baseline(place)
        prev = store.last(place)
        lvl, rows, gone, notes = C.analyze(cells, region, base, prev=prev, bands=bands)
        return {"level": lvl, "rows": rows, "gone": gone, "notes": notes, "cells": cells,
                "bands": bands, "secs": secs, "raw": raw, "time": when}

    def save_baseline():
        nonlocal res
        if not res:
            app.message("Scan first. Then b saves what you heard as the baseline "
                        "for '%s'." % place, title="baseline")
            return
        base = store.baseline(place)
        n = len(res["cells"])
        if region == "us" and n:
            app.message("No US carrier runs GSM any more (since Aug 2026). Saving makes "
                        "these %d cells 'normal' at '%s'. Only do it if you know what "
                        "they are (e.g. a lab, or a pager that kal mistakes)." % (n, place),
                        title="baseline: careful", hint="enter next")
            if not app.running:
                return
        opts = (["replace with this scan (%d cells)" % n, "add this scan's cells", "cancel"]
                if base else ["save this scan (%d cells)" % n, "cancel"])
        ch = app.menu(opts, title="baseline · %s" % place[:14])
        if ch is None or opts[ch] == "cancel":
            return
        saved = store.save_baseline(place, res["cells"], region,
                                    merge=bool(base) and ch == 1)
        if saved is None:
            app.message("Could not save the baseline for '%s' (disk full or not "
                        "writable: %s). The old baseline, if any, is unchanged." %
                        (place, C.data_dir()), title="baseline: not saved")
            return
        res = judge(res["cells"], res["bands"], res["secs"], res["raw"], res["time"])
        app.message("Saved %d cells as the baseline for '%s'." %
                    (len(saved["cells"]), place), title="baseline")

    def pick_place():
        nonlocal place, res
        names = store.places()
        if place not in names:
            names = [place] + names
        opts = names + ["+ new place"]
        ch = app.menu(opts, title="place", selected=names.index(place))
        if ch is None:
            return
        if opts[ch] == "+ new place":
            name = app.input("name this place (home, work, hotel...)")
            if not name or not name.strip():
                return
            name = name.strip()[:32]
        else:
            name = opts[ch]
        place = name
        store.set_place(place)
        if res:
            res = judge(res["cells"], res["bands"], res["secs"], res["raw"], res["time"])

    try:
        while app.running:
            app.esc_quits = (screen == "idle")
            for k in app.keys(0.12):
                if k.name in ("?", "help"):
                    app.esc_quits = False
                    app.message(ABOUT, title="cellwatch  about", keys=KEYS[screen])
                elif screen == "idle":
                    if k.name == "s":
                        start_scan()
                    elif k.name == "b":
                        save_baseline()
                    elif k.name == "p":
                        pick_place()
                    elif k.name == "r":
                        region = "other" if region == "us" else "us"
                        if res:
                            res = judge(res["cells"], res["bands"], res["secs"],
                                        res["raw"], res["time"])
                    elif k.name == "enter" and res:
                        screen = "results"
                elif screen == "scanning":
                    if k.name == "esc":
                        scan.cancel()
                        scan, loop = None, False
                        screen = "results" if res else "idle"
                elif screen == "results":
                    if k.name == "up":
                        sel = max(0, sel - 1)
                    elif k.name == "down":
                        sel = min(max(0, len(items) - 1), sel + 1)
                    elif k.name == "enter" and items:
                        detail = items[min(sel, len(items) - 1)]
                        screen, dscroll = "detail", 0
                    elif k.name == "s":
                        start_scan()
                    elif k.name == "b":
                        save_baseline()
                    elif k.name == "l":
                        loop = not loop
                        if loop:
                            start_scan(show=scan is None and not res)
                        elif scan is not None:
                            scan.cancel()
                            scan = None
                    elif k.name == "m":
                        muted = not muted
                        beeps = 0
                    elif k.name == "v":
                        app.message("\n".join(res["raw"]) or "(no output)",
                                    title="raw kal  (%s)" % C.mode())
                    elif k.name == "esc":
                        screen = "idle"
                elif screen == "detail":
                    if k.name == "up":
                        dscroll = max(0, dscroll - 1)
                    elif k.name == "down":
                        dscroll = min(dmax, dscroll + 1)
                    elif k.name == "t" and detail.get("flags"):
                        if store.trust(place, detail, region) is None:
                            app.message("Could not save: the baseline file is not "
                                        "writable (%s)." % C.data_dir(),
                                        title="trust: not saved")
                            continue
                        res = judge(res["cells"], res["bands"], res["secs"], res["raw"],
                                    res["time"])
                        detail = next((r for r in res["rows"] if r["chan"] == detail["chan"]),
                                      detail)
                    elif k.name == "v":
                        app.message("\n".join(res["raw"]) or "(no output)",
                                    title="raw kal  (%s)" % C.mode())
                    elif k.name == "esc":
                        screen = "results"
            if not app.running:
                break

            # a finished scan becomes the result
            if scan is not None and scan.state in ("done", "error", "cancelled"):
                s, scan = scan, None
                if s.state == "done":
                    res = judge(s.cells, s.bands, s.finished - s.started, list(s.raw), s.finished)
                    store.save_last(place, s.cells, s.bands)
                    if s.warn:
                        app.message(s.warn, title="cellwatch  warning")
                    if screen == "scanning":
                        screen, sel = "results", 0
                    if res["level"] == "ALERT" and not muted:
                        beeps, next_beep = 3, 0.0
                    if loop and app.running:
                        start_scan(show=False)      # keep watching in the background
                elif s.state == "error":
                    loop = False
                    screen = "results" if res else "idle"
                    if s.busy:          # someone else has the dongle: we never opened it
                        app.message("Held by %s. Close it first (only one app can use the "
                                    "dongle at a time), then press s to scan again." % s.busy,
                                    title="cellwatch  SDR busy")
                    else:
                        app.message(s.err + ("\n\n" + s.warn if s.warn else ""),
                                    title="cellwatch  scan failed")
            if beeps and time.time() >= next_beep:
                cp0.tone(freq=1040, ms=110, volume=0.4)
                beeps -= 1
                next_beep = time.time() + 0.35

            if screen == "idle":
                draw_idle(app, region, place, store.baseline(place), res)
            elif screen == "scanning" and scan is not None:
                draw_scanning(app, scan.progress(), loop)
            elif screen == "results" and res:
                items = draw_results(app, res, sel, region, place, muted, loop,
                                     scan.progress() if scan is not None else None)
            elif screen == "detail" and detail:
                dmax = draw_detail(app, detail, dscroll)
                app.show()
    finally:
        if scan is not None:
            scan.cancel()
        C.sdr_release_all()         # never leave the dongle claimed (atexit too)


if __name__ == "__main__":
    main()
