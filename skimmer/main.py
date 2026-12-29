#!/usr/bin/env python3
"""skimmer: check a gas pump / ATM / card terminal for a Bluetooth skimmer.

Stand at the pump, press s. skimmer listens (Classic + BLE, passive) for the
cheap serial Bluetooth modules skimmers are built on and ranks what it heard.

  idle      how to use it, "s to scan"
  scanning  progress, live device count, hits so far (beeps on a new ALERT)
  results   ALERT / SUSPECT / CLEAR, sorted: name, address, signal, reason tags
  detail    enter on a device: every piece of evidence and what to do
  ? help    the idea in plain words

q / esc goes back (esc on idle quits). It never connects, pairs or transmits.
Headless, a sample gas-station scan renders every screen with no radio.

Preview:
    tools/cp0-preview apps/skimmer "s wait:2 enter enter esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import skimmer as S

W, H = cp0.W, cp0.H
ROW_H = 27
LIST_Y = 29
LIST_ROWS = 4

ABOUT = (
    "skimmer looks for Bluetooth card skimmers hidden in gas pumps, ATMs and "
    "payment terminals.\n\n"
    "Many skimmers are a small board on the card reader's cable, with a cheap "
    "serial Bluetooth module so the thief can download the stolen cards from "
    "the parking lot. Those modules are usually left on factory settings, so "
    "they look alike: names like HC-05, HC-06, linvor or RNBT-xxxx (BLE ones: "
    "HMSoft, BT05, JDY-xx), the module maker's address prefix, and the "
    "'uncategorized' device class (0x1F00).\n\n"
    "ALERT: a module name plus a matching address prefix / class / serial "
    "service, or a module prefix plus that class. SUSPECT: one of those alone. "
    "A strong signal (you're standing at it) raises the confidence.\n\n"
    "Hobby gear (robots, Arduino kits, OBD dongles) uses the same modules, so a "
    "hit in a parking lot means little. A hit at the pump or ATM in front of "
    "you, getting stronger as you step closer, is what matters.\n\n"
    "If it alerts: don't touch or open anything. Pay inside or use another "
    "pump, and tell the attendant (at an ATM, the bank).\n\n"
    "It only listens. It never connects, pairs or sends anything. A skimmer "
    "that uses another radio, or hides from scans, won't show up, so a clean "
    "scan is not a guarantee. SKIMMER_SECONDS sets the scan length (default "
    "30), SKIMMER_NEAR the 'very close' signal (default -60 dBm)."
)
KEYS = [("s", "start a scan (rescan from the results)"),
        ("enter", "stop the scan / open a result"), ("up/down", "pick / scroll"),
        ("q", "back (stop the scan)")]

VERDICT = {
    "ALERT": "Serial Bluetooth module, the kind skimmers use.",
    "SUSPECT": "Partly matches a skimmer module.",
    "CLEAR": "Nothing skimmer-like about it.",
}


def trunc(app, s, width, size, bold=False):
    s = str(s)
    if app.text_width(s, size, bold) <= width:
        return s
    while s and app.text_width(s + "…", size, bold) > width:
        s = s[:-1]
    return s + "…"


def level_tag(app, x_right, y, level, on_white=False):
    """ALERT as an inverted box, SUSPECT plain, CLEAR dim. Right-aligned."""
    word = {"ALERT": "ALERT", "SUSPECT": "SUSPECT", "CLEAR": "clear"}[level]
    tw = app.text_width(word, 11, True)
    if level == "ALERT":
        fg, bg = (cp0.WHITE, cp0.BLACK) if on_white else (cp0.BLACK, cp0.WHITE)
        app.rect(x_right - tw - 6, y - 1, tw + 6, 14, fill=bg)
        app.text(x_right - tw - 3, y, word, size=11, bold=True, color=fg)
    else:
        col = cp0.BLACK if on_white else (cp0.WHITE if level == "SUSPECT" else cp0.DIM)
        app.text(x_right - tw - 3, y, word, size=11, bold=level == "SUSPECT", color=col)


# ---------------------------------------------------------------- screens
def draw_idle(app):
    app.clear()
    app.title("skimmer", right="bluetooth")
    app.text(0, 36, "card skimmer check", size=18, bold=True, align="center", width=W)
    app.text(0, 66, "stand at the pump or ATM, press s", size=13,
             align="center", width=W)
    app.text(0, 88, "looks for the serial Bluetooth modules", size=12,
             color=cp0.MID, align="center", width=W)
    app.text(0, 104, "skimmers use · listen only", size=12,
             color=cp0.MID, align="center", width=W)
    app.text(0, 128, "s to scan", size=15, bold=True, align="center", width=W)
    app.hint("s scan · ? help · esc quit")
    app.show()


def draw_scanning(app, st):
    app.clear()
    el, tot = st["elapsed"], st["seconds"]
    app.title("skimmer", right="scanning %ds/%ds" % (int(el), tot))
    if st["err"]:
        app.text(0, 40, "no bluetooth", size=20, bold=True, align="center", width=W)
        y = 74
        for ln in app.wrap(st["err"], W - 24, 12)[:4]:
            app.text(0, y, ln, size=12, color=cp0.MID, align="center", width=W)
            y += 15
        app.hint("q back")
        app.show()
        return
    w.meter(app, 8, 34, W - 16, el / max(1, tot))
    w.big_number(app, 12, 52, st["heard"], label="devices heard", size=34)
    c = st["counts"]
    app.text(8, 56, "%d alert" % c["ALERT"], size=15, bold=bool(c["ALERT"]),
             color=cp0.WHITE if c["ALERT"] else cp0.DIM, align="right", width=W - 16)
    app.text(8, 76, "%d suspect" % c["SUSPECT"], size=13,
             color=cp0.WHITE if c["SUSPECT"] else cp0.DIM, align="right", width=W - 16)
    top = st["results"][0] if st["results"] else None
    if top and top["level"] != "CLEAR":
        nm = S.clean_name(top.get("name")) or top["address"]
        app.text(8, 116, trunc(app, nm, 170, 13, True), size=13, bold=True)
        level_tag(app, W - 8, 117, top["level"])
        app.text(8, 132, "%s dBm · %s" % (top.get("rssi"), "+".join(top["tags"])),
                 size=11, color=cp0.MID)
    else:
        app.text(0, 120, "nothing skimmer-like yet", size=13, color=cp0.MID,
                 align="center", width=W)
    app.hint("enter results · q stop")
    app.show()


def draw_results(app, st, res, sel, top):
    app.clear()
    c = st["counts"]
    app.title("skimmer", right="%d alert · %d suspect · %d heard" %
              (c["ALERT"], c["SUSPECT"], len(res)))
    if st["err"] and not res:
        app.text(0, 50, "no bluetooth", size=20, bold=True, align="center", width=W)
        for i, ln in enumerate(app.wrap(st["err"], W - 24, 12)[:4]):
            app.text(0, 82 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
        app.hint("s rescan · q back")
        app.show()
        return
    if not res:
        app.text(0, 64, "nothing heard", size=18, bold=True, align="center", width=W)
        app.text(0, 92, "step closer to the pump and rescan", size=12,
                 color=cp0.MID, align="center", width=W)
        app.hint("s rescan · q back")
        app.show()
        return
    for i in range(LIST_ROWS):
        j = top + i
        if j >= len(res):
            break
        d = res[j]
        y = LIST_Y + i * ROW_H
        on = j == sel
        if on:
            app.rect(4, y, W - 8, ROW_H - 1, fill=cp0.WHITE)
        fg = cp0.BLACK if on else cp0.WHITE
        sub = cp0.BLACK if on else cp0.MID
        nm = S.clean_name(d.get("name")) or "(no name)"
        app.text(10, y + 1, trunc(app, nm, 200, 13, True), size=13, bold=True,
                 color=fg if d["level"] != "CLEAR" or on else cp0.MID)
        level_tag(app, W - 8, y + 2, d["level"], on_white=on)
        app.text(10, y + 14, d["address"], size=11, color=sub)
        rssi = d.get("peak") if d.get("peak", -200) > -200 else d.get("rssi")
        right = "%s dBm" % rssi if rssi is not None else "– dBm"
        if d["tags"]:
            right += " · " + "+".join(t for t in d["tags"] if t != "near")
        app.text(10, y + 14, right, size=11, color=sub, align="right", width=W - 22)
    if len(res) > LIST_ROWS:
        span = LIST_ROWS * ROW_H
        hh = max(6, span * LIST_ROWS // len(res))
        yy = LIST_Y + (span - hh) * top // max(1, len(res) - LIST_ROWS)
        app.rect(W - 3, yy, 2, hh, fill=cp0.DIM)
    app.hint("enter detail · s rescan · q back")
    app.show()


def detail_lines(app, d):
    """Build the detail page as (text, size, color, bold) rows: verdict and
    what to do first, then every piece of evidence, then the context."""
    out = []
    wd = W - 16
    lvl = d["level"]
    rssi = d.get("rssi")
    out.append(("%s  ·  %s  ·  %s dBm" % (d["address"], d.get("transport") or "?",
                                         rssi if rssi is not None else "–"),
                11, cp0.MID, False))
    for ln in app.wrap(VERDICT[lvl], wd, 13, True):
        out.append((ln, 13, cp0.WHITE, True))
    if lvl == "ALERT" or (lvl == "SUSPECT" and d.get("near")):
        out.append(("don't touch it · tell the attendant / bank", 12, cp0.WHITE, False))
    elif lvl == "SUSPECT":
        out.append(("weak: step closer, does it get stronger?", 12, cp0.WHITE, False))
    out.append(("", 4, cp0.BLACK, False))
    for ok, txt in d["evidence"]:
        mark = "+ " if ok else "- "
        for k, ln in enumerate(app.wrap(txt, wd - 14, 12)):
            out.append(((mark if k == 0 else "  ") + ln, 12,
                        cp0.WHITE if ok else cp0.DIM, False))
    out.append(("", 4, cp0.BLACK, False))
    if lvl == "CLEAR":
        tail = "Looks like an ordinary gadget (phone, earbuds, car kit)."
    else:
        where = ("It is loudest right here: likely in this pump or ATM. "
                 if d.get("near") else
                 "Weak signal: walk pump to pump and watch it get stronger. ")
        tail = (where + "Don't open or pull anything. Pay inside or use another "
                "pump, and tell the attendant (ATM: the bank). Hobby gear uses these "
                "modules too: a hit AT the pump is what matters.")
    for ln in app.wrap(tail, wd, 12):
        out.append((ln, 12, cp0.MID, False))
    return out


def draw_detail(app, d, scroll):
    app.clear()
    app.title("skimmer", right="%d%% match" % d["score"])
    nm = S.clean_name(d.get("name")) or "(no name heard)"
    app.text(8, 28, trunc(app, nm, W - 90, 16, True), size=16, bold=True)
    level_tag(app, W - 8, 31, d["level"])
    rows = detail_lines(app, d)
    y0, y1 = 50, H - 21
    y, i = y0, scroll
    while i < len(rows) and y + rows[i][1] <= y1:
        txt, size, col, bold = rows[i]
        if txt:
            app.text(8, y, txt, size=size, color=col, bold=bold)
        y += size + 3
        i += 1
    more = i < len(rows)
    app.hint(("f/x scroll · " if (more or scroll) else "") + "q back")
    app.show()
    return len(rows), more


# ---------------------------------------------------------------- main loop
def main():
    app = cp0.App("skimmer", fps=8)
    sess = None
    screen, sel, top, scroll = "idle", 0, 0, 0
    res, st, detail = [], None, None
    alerted, last_beep = set(), 0.0
    d_more = False

    def start_scan():
        nonlocal sess, screen, alerted
        if sess:
            sess.stop()
        sess = S.Session()
        sess.start()
        alerted = set()
        screen = "scanning"

    def finish_scan():
        nonlocal sess, screen, res, st, sel, top
        if sess:
            sess.stop()
            st = sess.status()
            res = st["results"]
            sess = None
        sel = top = 0
        screen = "results"

    try:
        while app.running:
            app.esc_quits = (screen == "idle")
            for k in app.keys(0.12):
                back = k.name in ("esc", "q")
                if k.name in ("?", "help"):
                    app.message(ABOUT, title="skimmer  about", keys=KEYS)
                elif screen == "idle":
                    if k.name == "s":
                        start_scan()
                    elif k.name == "q":
                        app.running = False
                elif screen == "scanning":
                    if k.name == "enter" or back:
                        finish_scan()
                elif screen == "results":
                    if k.name == "up":
                        sel = max(0, sel - 1)
                    elif k.name == "down":
                        sel = min(max(0, len(res) - 1), sel + 1)
                    elif k.name == "enter" and res:
                        detail, scroll, screen = res[sel], 0, "detail"
                    elif k.name == "s":
                        start_scan()
                    elif back:
                        screen = "idle"
                elif screen == "detail":
                    if k.name == "up":
                        scroll = max(0, scroll - 1)
                    elif k.name == "down" and d_more:
                        scroll += 1
                    elif back:
                        screen = "results"
            if not app.running:
                break

            if screen == "idle":
                draw_idle(app)
            elif screen == "scanning":
                cur = sess.status()
                new = {d["address"] for d in cur["results"] if d["level"] == "ALERT"} - alerted
                if new and not cur["err"]:
                    alerted |= new
                    now = time.time()
                    if now - last_beep > 0.8:
                        cp0.tone(freq=1040, ms=120, volume=0.4)
                        last_beep = now
                if cur["done"]:
                    finish_scan()
                    continue
                draw_scanning(app, cur)
            elif screen == "results":
                top = min(max(top, sel - LIST_ROWS + 1), sel)
                draw_results(app, st, res, sel, top)
            else:
                _, d_more = draw_detail(app, detail, scroll)
    finally:
        if sess:
            sess.stop()


if __name__ == "__main__":
    main()
