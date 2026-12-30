#!/usr/bin/env python3
"""bugsweep: is a hidden transmitter in this room? An RF bug sweep (TSCM-style).

Take a baseline somewhere you trust (hallway, outside), then sweep the room.
Carriers that are present or much louder in the room than in the baseline are
suspects; pick one and walk it down with the locate meter.

  idle      z/c pick a preset, b baseline, s sweep room, baseline age shown
  sweeping  progress + the live spectrum of the pass
  results   CLEAR / SUSPECT / ALERT and the suspects (freq, +dB, band hint)
  watch     w: sweep again and again and add the passes up, for bugs that
            only send now and then; enter locates, esc shows the results
  locate    enter on a suspect: big level, warmer/colder, rising beep
  ultra     u: listen for ultrasonic beacon tones (16-23.5 kHz) with the mic;
            l the hit log, i ignore a pitch, m mute
  ? help    the method, the limits, receive-only

Receive-only. Headless, synthetic sweeps render every screen and no tool runs.

Preview:
    tools/cp0-preview apps/bugsweep "b wait:3 s wait:3 down enter wait:2 esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import bugsweep as B
import ultrasonic as U

W, H = cp0.W, cp0.H
WHITE, BLACK, MID, DIM = cp0.WHITE, cp0.BLACK, cp0.MID, cp0.DIM

ABOUT = (
    "bugsweep looks for a hidden radio transmitter (a 'bug') in a room, the way "
    "professional sweepers do.\n\n"
    "1. Baseline: stand somewhere you trust -- the hallway, outside -- and press b. "
    "It records everything that is everywhere: FM, TV and cell towers, pagers, "
    "aircraft, and this Zero's own electrical noise.\n\n"
    "2. Room: walk into the room and press s. Anything that is present, or much "
    "louder, in the room than in the baseline is a suspect. Towers cancel out.\n\n"
    "3. Locate: pick a suspect and press enter. The meter and the beep rise as you "
    "get closer. Walk toward warmer. Lower the gain when it pegs.\n\n"
    "SUSPECT: something is louder here. ALERT: a carrier 20+ dB over the baseline "
    "in a band bugs use; it beeps. Without a baseline it only lists strong carriers "
    "outside broadcast bands -- weaker evidence, never ALERT.\n\n"
    "Watch: press w and leave it running. It sweeps over and over and keeps every "
    "suspect it catches, with how many passes heard it: steady, bursts or once. "
    "That finds bugs that record and then send in short bursts, which a single "
    "sweep usually misses. Each pass listens to a band only briefly, so give it "
    "half an hour, and make some noise: some bugs only send when they hear you.\n\n"
    "Sweep twice: a real bug is there every time (seen 2/2); weather sensors, key "
    "fobs and phones come and go.\n\n"
    "Limits: the dongle hears about 0.5-1766 MHz; the sweeps cover 24-1766 MHz "
    "(the kit antenna hears almost nothing lower, and bugs sit higher). It can't hear 2.4/5.8 GHz Wi-Fi "
    "cameras (use findcam), wired bugs, recorders that don't transmit, or a bug that "
    "is off. One that rarely sends can still slip past a watch. Your own phone shows up on the cell uplink: put it "
    "away, or switch it to airplane mode.\n\n"
    "It only listens (rtl_power and rtl_sdr are receive-only). Only one app can "
    "hold the dongle: if sdr or another app has it, bugsweep says who and waits. "
    "Close that app, then retry.\n\n"
    "The ultrasonic check listens with the microphone for the near-silent "
    "tones some apps and ads use to track devices."
)

ULTRA_ABOUT = (
    "Ultrasonic beacons are tones at about 17.5-22 kHz: too high for most adults "
    "to hear, easy for a phone's microphone. Some apps, TV ads, shops and venues "
    "use them to link your devices together or to log that you were there.\n\n"
    "This listens with the Zero's microphone from 16 to 23.5 kHz and flags narrow "
    "tones that stand out from the room's noise and last at least a quarter "
    "second.\n\n"
    "steady: one pitch that stays on. pulsed: it repeats on a rhythm (shown in "
    "seconds), the usual beacon shape. multi-tone: several pitches close together "
    "in quick succession, which is how data is sent.\n\n"
    "Walk around: the level rises near the source (a speaker, a TV, a smart "
    "device). The log lists the hits.\n\n"
    "Limits: the microphone samples at 48 kHz, so nothing above 24 kHz is "
    "audible to it. A quiet beacon across a large room can sit under the noise "
    "floor. Chargers, screens and some lights whine up here too: once you know a "
    "pitch is harmless, ignore it.\n\n"
    "It only listens, and only while this screen is open. No audio is saved; the "
    "log keeps the pitch, level, time and pattern of each hit."
)

KEYS = {
    "idle": [("left/right", "pick a preset"), ("u", "ultrasonic check"),
             ("r", "last results (once you have some)"), ("v", "the rtl_power commands"),
             ("b", "take the baseline, outside the room"), ("s", "sweep the room"),
             ("w", "watch: keep sweeping, to catch bursts")],
    "sweeping": [("b/s", "retry (after an error)"), ("v", "the rtl_power commands"),
                 ("esc", "cancel")],
    "results": [("up/down", "pick a suspect"), ("enter", "locate it"), ("s", "sweep again"),
                ("w", "watch: keep sweeping"), ("b", "retake the baseline"), ("m", "mute or unmute the beeps")],
    "watch": [("up/down", "pick a suspect"), ("enter", "locate it (pauses the watch)"),
              ("m", "mute or unmute the beeps"), ("esc", "stop, show the results")],
    "locate": [("g", "next gain (or retry)"), ("m", "mute or unmute the beep")],
}
ULTRA_KEYS = {
    "ultra": [("l", "log of hits"), ("i", "ignore a pitch"), ("m", "mute or unmute"),
              ("u", "retry the microphone (after an error)")],
    "ulog": [("up/down", "pick a hit"), ("i", "ignore its pitch")],
}


def trunc(app, s, width, size):
    if app.text_width(s, size) <= width:
        return s
    while s and app.text_width(s + "…", size) > width:
        s = s[:-1]
    return s + "…"


def level_badge(app, x, y, lvl, size=22):
    """The verdict word; ALERT in reverse video (pure B/W emphasis)."""
    tw = app.text_width(lvl, size, bold=True)
    if lvl == "ALERT":
        app.rect(x - 4, y, tw + 8, size + 6, fill=WHITE)
        app.text(x, y + 1, lvl, size=size, bold=True, color=BLACK)
    else:
        app.text(x, y + 1, lvl, size=size, bold=True, color=WHITE if lvl == "SUSPECT" else MID)
    return tw


# ---------------------------------------------------------------- screens
def draw_idle(app, preset, flash, have_results):
    app.clear()
    app.title("bugsweep", right="rf bug sweep · rx only")
    app.text(0, 28, "‹  %s  ›" % preset, size=18, bold=True, align="center", width=W)
    app.text(0, 50, B.preset_summary(preset), size=11, color=MID, align="center", width=W)
    bl = B.load_baseline(preset)
    gain = B.setting_gain()
    if flash:
        line, col = flash, WHITE
    elif bl is None:
        line, col = "no baseline yet: take one outside the room", MID
    elif bl.get("gain") != gain:
        line, col = "baseline at gain %s, now %s: retake it" % (bl.get("gain"), gain), WHITE
    else:
        line, col = "baseline %s" % B.fmt_age(time.time() - bl["t"]), WHITE
    app.text(0, 66, trunc(app, line, W - 16, 12), size=12, color=col, align="center", width=W)
    for x, key, what in ((16, "b", "baseline"), (118, "s", "sweep room"), (232, "w", "watch")):
        app.text(x, 85, key, size=15, bold=True)
        app.text(x + 16, 87, what, size=12, color=MID)
    y = 110
    for ln in app.wrap(B.HONESTY, W - 16, 11)[:3]:
        app.text(0, y, ln, size=11, color=DIM, align="center", width=W)
        y += 13
    app.hint("u ultrasonic · z c preset · %s" % ("r results" if have_results else "v cmds"))
    app.show()


_STRIP = {}


def draw_sweep(app, st):
    app.clear()
    kind = "baseline" if st["kind"] == "baseline" else "room"
    app.title("bugsweep", right="%s %d/%d" % (kind, min(st["done"] + 1, st["total"]), st["total"]))
    if st["state"] == "error":
        err = st["err"]
        if st.get("busy"):
            head = "SDR busy"
            detail = ("held by %s. Close it first (only one app can use the dongle at "
                      "a time), then press b or s to retry." % st["busy"])
        elif "busy" in err:
            head = "SDR busy"
            detail = ("another program has the dongle open. Close sdr / sonify / "
                      "rtl_433, check the USB hub, then try again.")
        elif "PLL" in err:
            head, detail = "wrong SDR driver", err
        else:
            head, detail = (err if len(err) < 26 else "sweep failed"), err
        app.text(0, 40, head, size=18, bold=True, align="center", width=W)
        y = 70
        for ln in app.wrap(detail, W - 24, 12)[:4]:
            app.text(0, y, ln, size=12, color=MID, align="center", width=W)
            y += 15
        app.hint("b / s retry · v cmds · esc back")
        app.show()
        return
    head = "taking baseline" if kind == "baseline" else "sweeping the room"
    app.text(8, 30, head, size=15, bold=True)
    app.text(8, 32, "~%ds" % max(1, int(st["eta"] + 0.5)), size=12, color=MID,
             align="right", width=W - 16)
    app.text(8, 50, st["band"] or "...", size=12, color=MID)
    w.meter(app, 8, 68, W - 16, st["frac"])
    key = (id(st.get("owner")), st["done"])        # recompute only when a chunk lands
    if _STRIP.get("key") != key:
        _STRIP["key"], _STRIP["val"] = key, B.display_strip(st["bands"], W - 16)
    cols, edges = _STRIP["val"]
    w.spectrum_row(app, cols, 8, 84, W - 16, 40)
    for e in edges:
        app.line(8 + e, 125, 8 + e, 128, color=MID)
    bands = st["bands"]
    app.text(8, 128, "%d" % (bands[0]["f0"] / 1e6), size=11, color=DIM)
    app.text(8, 128, "%d MHz" % (bands[-1]["f1"] / 1e6), size=11, color=DIM,
             align="right", width=W - 16)
    tip = ("stand where you trust: hallway, outside" if kind == "baseline"
           else "phone away · stand mid-room")
    app.text(0, 140, tip, size=11, color=MID, align="center", width=W)
    app.hint("esc cancel")
    app.show()


def draw_results(app, res, sel, muted):
    app.clear()
    lvl, sus, info = res["level"], res["suspects"], res["info"]
    right = ("vs baseline %s" % B.fmt_age(time.time() - res["base_t"])
             if info["baseline"] else "no baseline")
    app.title("bugsweep", right=right)
    level_badge(app, 12, 27, lvl)
    flagged = [s for s in sus if not s["known"]]
    sub = ("%d suspect%s" % (len(flagged), "" if len(flagged) == 1 else "s")) if flagged \
        else "nothing stood out"
    app.text(8, 29, sub, size=12, color=WHITE, align="right", width=W - 16)
    note = ("weaker evidence" if not info["baseline"] and not info["note"].startswith("baseline")
            else info["note"] or "%s · gain %d" % (res["preset"], res["gain"]))
    app.text(8, 44, trunc(app, note, 190, 11), size=11, color=MID, align="right", width=W - 16)
    if not sus:
        y = 76
        for ln in app.wrap(B.HONESTY, W - 24, 12)[:4]:
            app.text(0, y, ln, size=12, color=MID, align="center", width=W)
            y += 15
        app.hint("s sweep again · b baseline · ? · esc")
        app.show()
        return
    s = sus[min(sel, len(sus) - 1)]
    bits = ["%s MHz" % B.fmt_mhz(s["f"]), "%.0f dB" % s["db"]]
    bits.append("%d kHz" % round(s["width"] / 1e3) if s["width"] < 1e6
                else "%.1f MHz" % (s["width"] / 1e6))
    if s.get("sweeps", 1) > 1:
        bits.append("seen %d/%d" % (s["seen"], s["sweeps"]))
    app.text(8, 56, " · ".join(bits), size=11, color=WHITE)
    rows = []
    for x in sus:
        amt = ("+%d" % round(x["excess"])) if x["excess"] is not None \
            else ("%ddB" % round(x["snr"]))
        mark = "!" if x["level"] == "ALERT" else " "
        left = "%s %8s %4s" % (mark, B.fmt_mhz(x["f"]), amt)
        rows.append((left, trunc(app, x["label"], 150, 11), DIM if x["known"] else MID))
    app.list(rows, min(sel, len(rows) - 1), y=71, bottom=H - 19, row_h=16, size=13)
    app.hint("enter locate · s again · w watch · m %s" % ("unmute" if muted else "mute"))
    app.show()


def draw_watch(app, wt, st, sel, muted):
    """The watch: the running tally, with this pass as a thin bar at the top."""
    app.clear()
    app.title("bugsweep", right="watching %s · pass %d" % (
        clock(time.time() - wt.t0), wt.passes + 1))
    app.rect(8, 24, W - 16, 3, fill=DIM)
    app.rect(8, 24, max(1, int((W - 16) * st["frac"])), 3, fill=WHITE)
    r = wt.result()
    level_badge(app, 12, 30, r["level"], size=18)
    flagged = [s for s in wt.found if not s["known"]]
    app.text(8, 31, "%d suspect%s" % (len(flagged), "" if len(flagged) == 1 else "s") if flagged
             else "nothing yet" if wt.passes else "first pass…", size=12, align="right", width=W - 16)
    line = st["band"] or "…"
    if wt.found:                                    # the picked one, in full
        x = wt.found[min(sel, len(wt.found) - 1)]
        line = "%s · %s" % (x["label"], "+%d dB" % round(x["excess"]) if x["excess"] is not None
                            else "%d dB" % round(x["snr"]))
    app.text(8, 45, trunc(app, line, 200, 11), size=11, color=MID, align="right", width=W - 16)
    if not wt.found:
        y = 76
        for ln in app.wrap("Leave it running and make some noise: a bug that sends in "
                           "bursts shows up in a later pass.", W - 24, 12)[:4]:
            app.text(0, y, ln, size=12, color=MID, align="center", width=W)
            y += 15
        app.hint("m %s · esc stop" % ("unmute" if muted else "mute"))
        app.show()
        return
    rows = []
    for x in wt.found:
        left = "%s %8s  %s" % ("!" if x["level"] == "ALERT" else " ", B.fmt_mhz(x["f"]),
                               trunc(app, x["label"], 118, 13))
        heard = "%d/%d %s" % (x["seen"], x["sweeps"], B.pattern(x))
        rows.append((left, heard.strip(), DIM if x["known"] else MID))
    app.list(rows, min(sel, len(rows) - 1), y=61, bottom=H - 19, row_h=18, size=13)
    app.hint("enter locate · m %s · esc stop" % ("unmute" if muted else "mute"))
    app.show()


def clock(sec):
    return "%d:%02d" % (sec // 60, sec % 60) if sec < 3600 else \
        "%dh%02d" % (sec // 3600, sec % 3600 // 60)


def draw_locate(app, s, m, trend, gain, err, busy=None):
    app.clear()
    app.title("locate", right="%s MHz" % B.fmt_mhz(s["f"]))
    if err:
        if busy:
            head, detail = "SDR busy", "held by %s. Close it first, then press g to retry." % busy
        elif "busy" in err:
            head, detail = "SDR busy", "close other SDR apps, check the USB hub, then press g."
        else:
            head = err if len(err) < 26 else "no signal stream"
            detail = err if len(err) >= 26 else "close other SDR apps, check the USB hub"
        app.text(0, 50, head, size=18, bold=True, align="center", width=W)
        for i, ln in enumerate(app.wrap(detail, W - 24, 12)[:3]):
            app.text(0, 80 + i * 15, ln, size=12, color=MID, align="center", width=W)
        app.hint("g retry · esc back")
        app.show()
        return
    if m is None or trend.fast is None:
        app.text(0, 70, "tuning...", size=18, color=MID, align="center", width=W)
        app.hint("g gain %d · esc back" % gain)
        app.show()
        return
    snr = trend.fast - m["floor"]
    w.big_number(app, 10, 30, "%d" % round(snr), unit="dB", label="above the noise floor")
    word = trend.word()
    app.text(180, 30, word, size=22, bold=True, color=WHITE if word != "steady" else MID)
    app.text(180, 58, "best %d dB" % round(trend.best - m["floor"]), size=11, color=MID)
    frac = max(0.0, min(1.0, snr / 40.0))
    w.meter(app, 10, 90, W - 20, frac)
    w.sparkline(app, [v - m["floor"] for v in trend.hist], 10, 104, W - 20, 26)
    if m["clip"] > 0.01:
        st = "gain %d · clipping: press g to lower gain" % gain
    elif frac > 0.9:
        st = "gain %d · pegged: press g to lower gain" % gain
    else:
        st = "gain %d · %s" % (gain, s["label"])
    app.text(10, 136, trunc(app, st, W - 20, 11), size=11, color=WHITE if "press" in st else DIM)
    app.hint("g gain · m mute · esc back")
    app.show()


# ---------------------------------------------------------------- ultrasonic
SPEC_X, SPEC_Y, SPEC_H = 8, 57, 48
SPEC_W = W - 16


def _fx(f):
    """x pixel of frequency f on the ultrasonic spectrum."""
    return SPEC_X + int((f - U.F_LO) / (U.F_HI - U.F_LO) * (SPEC_W - 1))


def _hit_line(h):
    bits = ["%s kHz" % U.fmt_khz(h["freq"]), "+%d dB" % round(h["snr"]), h["pattern"]]
    return " · ".join(bits)


def draw_ultra(app, st, flash, muted):
    app.clear()
    right = "listening %s" % U.fmt_dur(st["elapsed"]) if not st["err"] else "mic off"
    app.title("ultrasonic", right=right)
    if st["err"]:
        app.text(0, 46, "microphone unavailable", size=17, bold=True, align="center", width=W)
        for i, ln in enumerate(app.wrap(st["err"], W - 24, 12)[:3]):
            app.text(0, 76 + i * 15, ln, size=12, color=MID, align="center", width=W)
        app.hint("u retry · ? help · esc back")
        app.show()
        return
    on = [a for a in st["active"] if a["on"]]
    hits = st["hits"]
    if st["warming"]:
        word, sub = "LISTENING", "learning the room's noise"
    elif on:
        word, sub = "TONE", _hit_line(on[0])
    elif hits:
        word, sub = "HEARD", "%d hit%s · none sounding now" % (len(hits), "" if len(hits) == 1 else "s")
    else:
        word, sub = "QUIET", "no beacon tones"
    size = 18
    tw = app.text_width(word, size, bold=True)
    if flash or (word == "TONE"):
        app.rect(8, 24, tw + 8, size + 5, fill=WHITE)
        app.text(12, 25, word, size=size, bold=True, color=BLACK)
    else:
        app.text(12, 25, word, size=size, bold=True, color=WHITE if word == "HEARD" else MID)
    app.text(tw + 24, 29, trunc(app, sub, W - tw - 32, 12), size=12,
             color=WHITE if word in ("TONE", "HEARD") else MID)
    # beacon band bracket above the trace
    x0, x1 = _fx(U.BEACON_LO), _fx(U.BEACON_HI)
    app.line(x0, 54, x1, 54, color=DIM)
    app.line(x0, 52, x0, 55, color=DIM)
    app.line(x1, 52, x1, 55, color=DIM)
    w.spectrum_row(app, st["cols"], SPEC_X, SPEC_Y, SPEC_W, SPEC_H)
    for a in st["active"]:                       # a marker over each tracked tone
        x = _fx(a["freq"])
        col = WHITE if a["on"] else MID
        app.line(x - 2, 49, x + 2, 49, color=col)
        app.line(x, 49, x, 55, color=col)
    for f in (16000, 18000, 20000, 22000):
        x = _fx(f)
        app.line(x, SPEC_Y + SPEC_H + 1, x, SPEC_Y + SPEC_H + 3, color=MID)
        app.text(x - (0 if f == 16000 else 6), SPEC_Y + SPEC_H + 3, "%d" % (f // 1000),
                 size=11, color=DIM)
    app.text(8, SPEC_Y + SPEC_H + 3, "kHz", size=11, color=DIM, align="right", width=SPEC_W)
    fl = st["floor"]
    tail = "floor %d dBFS" % round(fl) if fl is not None else "floor …"
    if muted:
        tail += " · muted"
    if hits and not on:
        h = hits[0]
        app.text(8, 124, trunc(app, "last: " + _hit_line(h), W - 16, 12), size=12, color=MID)
    elif on:
        a = on[0]
        app.text(8, 124, "on %.1fs of the last %s" % (a["on_s"], U.fmt_dur(a["age"])),
                 size=12, color=MID)
    app.text(8, 139, tail, size=11, color=DIM)
    app.text(8, 139, "%d hit%s" % (len(hits), "" if len(hits) == 1 else "s"), size=11,
             color=DIM, align="right", width=W - 16)
    app.hint("l log · i ignore · m %s · esc back" % ("unmute" if muted else "mute"))
    app.show()


def ulog_rows(st, past):
    rows = []
    for h in st["hits"]:
        when = time.strftime("%H:%M:%S", time.localtime(h["wall"]))
        left = "%s  +%-3d" % (U.fmt_khz(h["freq"]), round(h["snr"]))
        rows.append((left, "%s  %s" % (h["pattern"], when), WHITE if h.get("live") else MID, h))
    start = time.time() - st["elapsed"]
    for h in past:
        if h.get("wall", 0) >= start:
            continue
        when = time.strftime("%b %d %H:%M", time.localtime(h.get("wall", 0)))
        left = "%s  +%-3d" % (U.fmt_khz(h["freq"]), round(h["snr"]))
        rows.append((left, "%s  %s" % (h["pattern"], when), DIM, h))
    return rows


def draw_ulog(app, rows, sel):
    app.clear()
    app.title("ultrasonic log", right="%d hit%s" % (len(rows), "" if len(rows) == 1 else "s"))
    if not rows:
        app.text(0, 60, "no hits yet", size=16, bold=True, align="center", width=W)
        app.text(0, 86, "hits appear here as they are heard", size=12, color=MID,
                 align="center", width=W)
        app.hint("esc back")
        app.show()
        return
    app.text(10, 25, "kHz    dB over floor", size=11, color=DIM)
    app.text(10, 25, "pattern  time", size=11, color=DIM, align="right", width=W - 20)
    app.list([r[:3] for r in rows], min(sel, len(rows) - 1), y=40, bottom=H - 19,
             row_h=16, size=13)
    app.hint("i ignore this pitch · esc back")
    app.show()


def show_cmds(app, preset, sweeper):
    if sweeper is not None and sweeper.cmds:
        cmds = sweeper.cmds
    else:
        cmds = [" ".join(B.rtl_power_cmd(c["f0"], c["f1"], c["bin"], B.setting_gain()))
                for c in B.chunks(preset)]
    app.message("mode: %s\n\n" % B.mode() + "\n\n".join(cmds), title="rtl_power  %s" % preset)


# ---------------------------------------------------------------- main loop
def main():
    app = cp0.App("bugsweep", fps=10)
    screen, pi = "idle", 0
    preset = B.PRESET_ORDER[pi]
    sweeper = loc = None
    res, sel, muted, flash = None, 0, False, ""
    watch = None                    # the Watcher; kept after a stop so w can resume it
    trend = B.Trend()
    seen = {}                       # preset -> [freqs of earlier room sweeps]
    alert_beeps, next_beep = 0, 0.0
    last_seq = -1
    need = True
    ul = None                       # ultrasonic Listener, alive only on its screens
    uflash, usel, upast = 0.0, 0, []

    def ask_ignore(freq):
        nonlocal need
        i = app.menu(["cancel", "ignore %s kHz from now on" % U.fmt_khz(freq)],
                     selected=0, title="ignore this pitch?")
        if i == 1 and ul and not ul.ignore(freq):
            app.message("Ignored for now, but it could not be saved (%s is not "
                        "writable), so it comes back next time." % U.data_dir(),
                        title="not saved")
        need = True

    def stop_ul():
        nonlocal ul
        if ul:
            ul.stop()
            ul = None

    def start_sweep(kind):
        nonlocal sweeper, screen, flash
        if sweeper:
            sweeper.cancel()
        flash = ""
        sweeper = B.Sweeper(preset, kind).start()
        screen = "sweeping"

    def start_watch():
        """A new watch, or carry on the one whose results are on screen."""
        nonlocal watch, screen, sel, flash
        if not (watch and res and res["suspects"] is watch.found):
            watch, sel = B.Watcher(preset, B.load_baseline(preset)), 0
        flash, screen = "", "watch"
        watch.start()

    def end_watch():
        nonlocal res, screen
        watch.stop()
        if watch.passes:
            res, screen = watch.result(), "results"
        else:
            screen = "idle"

    def stop_loc():
        nonlocal loc
        if loc:
            loc.stop()
            loc = None

    try:
        while app.running:
            app.esc_quits = (screen == "idle")
            for k in app.keys(0.1):
                need = True
                if k.name in ("?", "help"):
                    if screen in ("ultra", "ulog"):
                        app.message(ULTRA_ABOUT, title="ultrasonic  about", keys=ULTRA_KEYS[screen])
                    else:
                        app.message(ABOUT, title="bugsweep  about", keys=KEYS[screen])
                elif screen == "ultra":
                    st = ul.status()
                    if k.name == "esc":
                        stop_ul()
                        screen = "idle"
                    elif k.name == "u" and st["err"]:
                        stop_ul()
                        ul = U.Listener().start()
                    elif k.name == "l":
                        upast, usel, screen = ([] if ul.fake else U.load_log()), 0, "ulog"
                    elif k.name == "m":
                        muted = not muted
                    elif k.name == "i":
                        cand = [a for a in st["active"] if a["on"]] or st["hits"]
                        if cand:
                            ask_ignore(cand[0]["freq"])
                elif screen == "ulog":
                    rows = ulog_rows(ul.status(), upast)
                    if k.name == "up":
                        usel = max(0, usel - 1)
                    elif k.name == "down":
                        usel = min(max(0, len(rows) - 1), usel + 1)
                    elif k.name == "i" and rows:
                        ask_ignore(rows[min(usel, len(rows) - 1)][3]["freq"])
                        usel = 0
                    elif k.name == "esc":
                        screen = "ultra"
                elif screen == "idle":
                    if k.name in ("left", "right"):
                        pi = (pi + (1 if k.name == "right" else -1)) % len(B.PRESET_ORDER)
                        preset, flash = B.PRESET_ORDER[pi], ""
                    elif k.name == "b":
                        start_sweep("baseline")
                    elif k.name == "s":
                        start_sweep("room")
                    elif k.name == "w":
                        res = None if watch and res and res["suspects"] is watch.found else res
                        start_watch()
                    elif k.name == "u":
                        ul = U.Listener().start()
                        uflash, screen = 0.0, "ultra"
                    elif k.name == "r" and res:
                        screen = "results"
                    elif k.name == "v":
                        show_cmds(app, preset, None)
                elif screen == "sweeping":
                    st = sweeper.status()
                    if k.name == "esc":
                        sweeper.cancel()
                        screen, flash = "idle", "" if st["state"] == "error" else "cancelled"
                    elif st["state"] == "error" and k.name in ("b", "s"):
                        start_sweep("baseline" if k.name == "b" else "room")
                    elif k.name == "v":
                        show_cmds(app, preset, sweeper)
                elif screen == "watch":
                    n = len(watch.found)
                    if k.name == "up":
                        sel = max(0, sel - 1)
                    elif k.name == "down":
                        sel = min(max(0, n - 1), sel + 1)
                    elif k.name == "m":
                        muted, alert_beeps = not muted, 0
                    elif k.name == "enter" and n:
                        end_watch()
                        s = res["suspects"][min(sel, n - 1)]
                        trend.reset()
                        loc = B.Locator(s["f"], max(25e3, min(200e3, s["width"]))).start()
                        screen = "locate"
                    elif k.name == "esc":
                        end_watch()
                elif screen == "results":
                    n = len(res["suspects"])
                    if k.name == "up":
                        sel = max(0, sel - 1)
                    elif k.name == "down":
                        sel = min(max(0, n - 1), sel + 1)
                    elif k.name == "m":
                        muted = not muted
                        alert_beeps = 0
                    elif k.name == "s":
                        preset = res["preset"]
                        start_sweep("room")
                    elif k.name == "w":
                        preset = res["preset"]
                        start_watch()
                    elif k.name == "b":
                        preset = res["preset"]
                        start_sweep("baseline")
                    elif k.name == "enter" and n:
                        s = res["suspects"][min(sel, n - 1)]
                        trend.reset()
                        loc = B.Locator(s["f"], max(25e3, min(200e3, s["width"]))).start()
                        screen = "locate"
                    elif k.name == "esc":
                        screen = "idle"
                elif screen == "locate":
                    if k.name == "g":
                        if loc.err or loc.stale(4.0):
                            loc.set_gain(loc.gain)          # retry, same gain
                        else:
                            gi = B.LOC_GAINS.index(loc.gain) if loc.gain in B.LOC_GAINS else 0
                            loc.set_gain(B.LOC_GAINS[(gi + 1) % len(B.LOC_GAINS)])
                        trend.reset()
                    elif k.name == "m":
                        muted = not muted
                    elif k.name == "esc":
                        stop_loc()
                        screen = "results"
            if not app.running:
                break

            now = time.time()
            if ul is not None:
                fresh = ul.new_hits()
                if fresh:
                    uflash = now + 1.5
                    if not muted:
                        ul.quiet(0.6)
                        alert_beeps, next_beep = 3, now
            if screen in ("ultra", "ulog") and alert_beeps and now >= next_beep and not muted:
                cp0.tone(freq=1320, ms=70, volume=0.4)
                alert_beeps -= 1
                next_beep = now + 0.18
            if screen == "ultra":
                draw_ultra(app, ul.status(cols=SPEC_W), now < uflash, muted)
            elif screen == "ulog":
                draw_ulog(app, ulog_rows(ul.status(), upast), usel)
            elif screen == "idle":
                if need:
                    draw_idle(app, preset, flash, res is not None)
                    need = False
            elif screen == "sweeping":
                st = sweeper.status()
                if st["state"] == "done":
                    r = sweeper.result
                    if sweeper.warn:
                        app.message(sweeper.warn, title="bugsweep  warning")
                    if r["kind"] == "baseline":
                        # a full or read-only card must not kill the app or
                        # throw away the sweep: offer to retry
                        while app.running:
                            try:
                                B.save_baseline(r)
                                flash = "baseline saved: now walk in, press s"
                                break
                            except OSError as e:
                                c = app.menu(["retry saving", "discard this baseline"],
                                             selected=0,
                                             title="not saved: %s" % (e.strerror or e)[:22])
                                if c != 0:
                                    flash = "baseline NOT saved (disk?)"
                                    break
                        screen = "idle"
                    else:
                        bl = B.load_baseline(r["preset"])
                        lvl, sus, info = B.analyze(r, bl)
                        prior = seen.setdefault(r["preset"], [])
                        B.mark_seen(sus, prior)
                        prior.append([s["f"] for s in sus])
                        res = {"level": lvl, "suspects": sus, "info": info,
                               "preset": r["preset"], "gain": r["gain"],
                               "base_t": bl["t"] if bl else None}
                        sel, screen = 0, "results"
                        if lvl == "ALERT" and not muted:
                            alert_beeps, next_beep = 3, now
                    sweeper = None
                    need = True
                    continue
                if st["state"] == "cancelled":
                    screen, need = "idle", True
                    continue
                draw_sweep(app, st)
            elif screen == "watch":
                st = watch.sweeper.status()
                if st["state"] == "done":
                    pick = watch.found[sel]["f"] if sel < len(watch.found) else 0
                    fresh = watch.add(watch.sweeper.result)
                    seen.setdefault(watch.preset, []).append(
                        [x["f"] for x in watch.found if x["hits"][-1] == watch.passes])
                    sel = next((i for i, x in enumerate(watch.found)
                                if pick and x["f_lo"] <= pick <= x["f_hi"]), 0)
                    if any(x["level"] == "ALERT" for x in fresh) and not muted:
                        alert_beeps, next_beep = 3, now
                    watch.start()
                    continue
                if st["state"] == "error":          # the sweep screen explains it
                    sweeper, watch.sweeper, screen = watch.sweeper, None, "sweeping"
                    if watch.passes:
                        res = watch.result()
                    continue
                if alert_beeps and now >= next_beep and not muted:
                    cp0.tone(freq=1040, ms=90, volume=0.4)
                    alert_beeps -= 1
                    next_beep = now + 0.35
                draw_watch(app, watch, st, sel, muted)
            elif screen == "results":
                if alert_beeps and now >= next_beep and not muted:
                    cp0.tone(freq=1040, ms=90, volume=0.4)
                    alert_beeps -= 1
                    next_beep = now + 0.35
                if need:
                    draw_results(app, res, sel, muted)
                    need = False
            elif screen == "locate":
                s = res["suspects"][min(sel, len(res["suspects"]) - 1)]
                m = loc.read()
                if m is not None and m["seq"] != last_seq:
                    last_seq = m["seq"]
                    trend.push(m["level"])
                    if not muted and now >= next_beep:
                        frac = max(0.0, min(1.0, (trend.fast - m["floor"]) / 40.0))
                        cp0.tone(freq=int(300 + 1400 * frac), ms=45, volume=0.3)
                        next_beep = now + 0.45
                err = loc.err or ("no data from the dongle: SDR busy or unplugged?"
                                  if loc.stale(4.0) else "")
                draw_locate(app, s, m, trend, loc.gain, err, loc.busy)
    finally:
        if sweeper:
            sweeper.cancel()
        if watch:
            watch.stop()
        stop_loc()
        stop_ul()
        B.sdr_release_all()         # never leave the dongle claimed (atexit too)


if __name__ == "__main__":
    main()
