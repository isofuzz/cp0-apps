#!/usr/bin/env python3
"""sonify: hear what a peripheral senses, and record it.

A general listening app. Pick a source -- the built-in motion/field sensors, the
SDR, or a radio (sub-GHz, Wi-Fi, Bluetooth, the nRF52840 dongle, NFC, IR) -- and
sonify turns its signal into sound: a sensor's value becomes a tone you slide
into your hearing with a knob, and a radio's traffic becomes clicks pitched by
where each signal sits in the RF band. It plays that and records exactly what you
hear to a wav.

  menu    pick a source. Ready ones are bright; planned ones are greyed with a
          note. Enter opens it; a planned one explains itself.
  listen  the live signal: a value, a bar for where it sits in its range, and the
          output tone. Controls:
            left / right  shift the pitch band (the knob)
            up / down     widen / narrow the octave span
            space         mute / unmute the voice
            enter         start / stop recording (-> ~/sounds/field)
            l             set a label (folded into the filename)
            ? or Fn+h     help      esc  back to the menu

The engine and sources are split out (engine.py, sources.py) and stay off the
network: recordings are just wavs under ~/sounds/field. The app only writes the
files -- carrying them anywhere else is left to whatever sync you run.

Headless preview (fake magnetometer, no audio):
    CP0_FAKE=1 CP0_NO_AUDIO=1 tools/cp0-preview apps/sonify
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import engine as eng
import sources as src

W, H = cp0.W, cp0.H

ABOUT = (
    "sonify turns what a peripheral senses into sound you can hear and record.\n\n"
    "Pick a source on the menu. Bright entries are ready now; greyed ones need "
    "their hardware plugged in (an adapter, a cap, the dongle) and say so.\n\n"
    "Sensors (magnetometer, motion, tilt, light) are a steady tone: the big "
    "number is the raw value, the bar shows where it sits in the range seen, and "
    "the voice maps that onto a pitch.\n\n"
    "Radios (wifi, bluetooth, nrf52, sub-ghz, nfc, ir) click per signal: each "
    "one is pitched by where it sits in the RF band -- low for 2.4 GHz, high for "
    "5 GHz -- and louder the closer it is. You hear the spectrum fill up.\n\n"
    "Recording saves the exact audio you hear to a wav under ~/sounds/field. The "
    "app only writes the file -- it doesn't touch the network."
)

KEYS_MENU = [("up/down", "pick a source"), ("enter", "open it")]
KEYS_COMMON = [("space", "mute"), ("enter", "start / stop recording"),
               ("l", "label for the clip name")]
KEYS_SENSOR = [("left/right", "slide the pitch band"),
               ("up/down", "widen or narrow the octave span")] + KEYS_COMMON
KEYS_SDR = [("left/right", "tune"), ("up/down", "move the demod slice"),
            ("m", "mode"), ("b", "band"), ("a", "am / fm"),
            ("s", "save a waterfall snapshot")] + KEYS_COMMON

GAIN = 0.35               # master, leaves headroom for event pings


def mmss(s):
    s = int(s)
    return "%d:%02d" % (s // 60, s % 60)


def help_overlay(app, keys=None):
    old, app.esc_quits = app.esc_quits, False
    try:
        app.message(ABOUT, title="sonify · help", keys=keys or KEYS_MENU)
    finally:
        app.esc_quits = old


# ---------------------------------------------------------------- menu
def menu(app):
    """Pick a source. Returns a Source to open, or None to quit."""
    sel = 0
    while app.running:
        rows = []
        busy = {}                                  # row -> who has its hardware
        for s in src.SOURCES:
            here = False
            try:
                here = s.present()
                who = s.busy() if s.ready and here else ""
                if who:
                    busy[len(rows)] = who
            except Exception:  # noqa: BLE001 - a probe must never crash the menu
                here = False
            if len(rows) in busy:
                rows.append((s.title, "busy", cp0.WARN))
            elif s.ready and here:
                rows.append((s.title, "ready", cp0.GOOD))
            elif s.ready:
                rows.append((s.title, "no hw", cp0.DIM))
            else:
                rows.append((s.title, "soon", cp0.DIM))
        app.clear()
        app.title("sonify", right="? help")
        app.list(rows, sel, bottom=H - 22)
        if sel in busy:
            app.hint(("busy: %s is using it" % busy[sel])[:40])
        else:
            app.hint(src.SOURCES[sel].blurb)
        app.show()
        for k in app.keys(0.5):
            if k.name == "up":
                sel = (sel - 1) % len(rows)
            elif k.name == "down":
                sel = (sel + 1) % len(rows)
            elif k.name in ("?", "h"):
                help_overlay(app)
            elif k.name == "enter":
                return src.SOURCES[sel]
    return None


def planned_note(app, source):
    old, app.esc_quits = app.esc_quits, False
    try:
        app.message("%s\n\nNot wired up yet. The driver exists on the device; "
                    "this is the next source to add -- it will drop straight into "
                    "this same screen." % source.blurb,
                    title="sonify · " + source.title)
    finally:
        app.esc_quits = old


# ---------------------------------------------------------------- listen
def listen(app, source):
    """Live sonification of one source until esc. Owns the voice and recording."""
    if not source.ready:
        planned_note(app, source)
        return
    try:
        source.start()
    except Exception:  # noqa: BLE001
        pass

    voice = eng.Voice()
    voice.open()
    mapping = eng.Mapping()
    muted = False
    label = ""
    flash = ""            # transient status line (e.g. "saved ...")
    flash_until = 0.0
    last = time.monotonic()

    old_esc, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            now = time.monotonic()
            dt, last = now - last, now

            try:
                r = source.read()
            except Exception:  # noqa: BLE001 - a flaky read shouldn't kill the app
                r = None

            # Sound it, per kind. scalar -> a mapped tone; pcm -> the source's own
            # audio; event -> a click per hit over a silent bed (so pings + record
            # still run through the voice).
            freq = 0.0
            if source.kind in ("pcm", "spectrum"):
                nframes = max(64, int(eng.RATE * min(dt, 0.1)))
                data = source.pull(nframes)       # always pull (drains the stream)
                if not muted:
                    voice.play_pcm(data)
                elif data:                        # muted: silence keeps the clip's timing
                    voice.silence(len(data) // 2)
            elif source.kind == "event":
                evs = source.events()             # (freq, amp) pairs since last call
                if not muted:
                    for f, a in evs:
                        voice.ping(f, amp=a)
                voice.step(dt, 0.0, 0.0)
            else:                                 # scalar
                if r is not None:
                    freq = mapping.freq(r.value, r.lo, r.hi)
                    amp = 0.0 if muted else GAIN * r.amp
                else:
                    freq, amp = voice._freq, 0.0
                voice.step(dt, freq, amp)

            if voice.failed_path:                 # a wav write failed mid-recording
                flash = "rec FAILED, incomplete: %s (%s)" % (
                    os.path.basename(voice.failed_path), voice.rec_error or "?")
                flash_until = time.monotonic() + 6.0
                voice.failed_path = None
            fl = flash if now < flash_until else ""
            if source.kind == "spectrum":
                _draw_sdr(app, source, r, muted, voice, fl)
            else:
                _draw_listen(app, source, r, mapping, freq, muted, voice, fl)
            app.show()

            for k in app.keys(0.03):
                if k.name == "space":
                    muted = not muted
                elif k.name in ("left", "right", "up", "down") and source.kind == "scalar":
                    if k.name == "left":
                        mapping.nudge_shift(-1)
                    elif k.name == "right":
                        mapping.nudge_shift(+1)
                    elif k.name == "up":
                        mapping.nudge_octaves(+0.25)
                    else:
                        mapping.nudge_octaves(-0.25)
                elif k.name == "enter":
                    if voice.recording:
                        path = voice.stop_record()
                        if voice.rec_error:
                            flash = "rec incomplete: %s (%s)" % (
                                os.path.basename(path or ""), voice.rec_error)
                        else:
                            flash = "saved " + os.path.basename(path or "")
                        flash_until = time.monotonic() + 3.0
                    else:
                        p = voice.start_record(eng.rec_path(source.key, label))
                        if p:
                            flash = "recording..."
                            flash_until = time.monotonic() + 1.5
                        else:
                            flash = "can't record: %s" % voice.rec_error
                            flash_until = time.monotonic() + 4.0
                elif k.name == "l":
                    v = app.input("label for recordings", label)
                    if v is not None:
                        label = v.strip()
                elif k.name == "s" and source.kind == "spectrum":
                    p = source.snapshot()
                    flash = ("snapshot saved " + os.path.basename(p)) if p else "snapshot failed"
                    flash_until = time.monotonic() + 3.0
                elif k.name in ("?", "h"):
                    help_overlay(app, KEYS_SENSOR if source.kind == "scalar"
                                 else KEYS_SDR if source.kind == "spectrum"
                                 else KEYS_COMMON)
                    last = time.monotonic()
                elif k.name in ("esc", "del"):
                    return
                elif source.kind != "scalar":     # tune/mode/band keys etc.
                    source.on_key(k.name)
    finally:
        voice.close()
        try:
            source.stop()
        except Exception:  # noqa: BLE001
            pass
        app.esc_quits = old_esc


def _draw_sdr(app, source, r, muted, voice, flash):
    """The SDR screen: a live spectrum of the captured band with the demod slice
    marked, then the tuned frequency and mode underneath."""
    app.clear()
    right = "REC " + mmss(voice.rec_seconds) if voice.recording else "esc back"
    app.title(source.title, right=right)

    sp = source.spectrum
    gx0, gx1, base, top = 8, W - 8, 104, 26        # spectrum graph box
    app.line(gx0, base, gx1, base, color=cp0.DIM)
    err = source.status()                          # no radio: say why, not silence
    if err:
        app.text(0, 64, err[:30], size=16, color=cp0.WARN, align="center", width=W)
    elif sp is not None and len(sp):
        n = len(sp)
        lo = float(min(sp))
        hi = float(max(sp))
        rng = (hi - lo) or 1.0
        gw = gx1 - gx0
        for i in range(n):
            v = (float(sp[i]) - lo) / rng
            x = gx0 + i * gw // n
            h = int(v * (base - top))
            if h > 0:
                app.line(x, base, x, base - h, color=cp0.GOOD)
        cur = source.cursor()
        if cur is not None:                        # the demod slice marker
            cx = gx0 + int(cur * gw)
            app.line(cx, top - 2, cx, base, color=cp0.ACCENT)
            app.text(cx - 6, top - 14, "v", size=11, color=cp0.ACCENT)
    else:
        app.text(0, 64, "tuning...", size=16, color=cp0.MID, align="center", width=W)

    # readout: center freq big, mode + peak under it
    rows = (r.rows if r else [])
    center = rows[0][1] if rows else source.title
    app.text(8, base + 6, center, size=20, bold=True,
             color=cp0.MID if muted else cp0.WHITE)
    if flash:                                      # flash replaces the sub-line
        app.text(8, base + 30, flash[:42], size=11, color=cp0.ACCENT)
    else:
        sub = "   ".join("%s %s" % (lbl, val) for lbl, val in rows[1:])
        app.text(8, base + 30, sub, size=11, color=cp0.MID)
    app.hint("<>tune ^vslice m:mode b:band  s:snap ent:rec")


def _draw_listen(app, source, r, mapping, freq, muted, voice, flash):
    app.clear()
    right = "REC " + mmss(voice.rec_seconds) if voice.recording else "esc back"
    app.title(source.title, right=right)

    if r is None:
        app.text(0, 66, "no signal", size=18, color=cp0.WARN, align="center", width=W)
        st = ""
        try:
            st = source.status()
        except Exception:  # noqa: BLE001
            st = ""
        if st:
            app.text(0, 92, st, size=12, color=cp0.MID, align="center", width=W)
        app.hint("waiting...  esc back")
        return

    # big value + unit
    app.text(12, 30, "%.3g" % r.value, size=30, bold=True,
             color=cp0.MID if muted else cp0.WHITE)
    app.text(14, 62, r.unit, size=12, color=cp0.MID)

    # range bar: where the value sits in lo..hi
    bx, by, bw, bh = 12, 80, W - 24, 14
    app.rect(bx, by, bw, bh, color=cp0.DIM)
    span = (r.hi - r.lo) or 1e-9
    t = max(0.0, min(1.0, (r.value - r.lo) / span))
    app.rect(bx, by, max(2, int(bw * t)), bh, fill=cp0.ACCENT)
    app.text(bx, by + bh + 2, "%.3g" % r.lo, size=10, color=cp0.DIM)
    app.text(bx, by + bh + 2, "%.3g" % r.hi, size=10, color=cp0.DIM,
             align="right", width=bw)

    # top-right readout: the tone+knob for a scalar; the live state otherwise
    if source.kind == "scalar":
        fmin, fmax = mapping.bounds()
        tone = "muted" if muted else "%d Hz" % int(freq)
        app.text(12, 34, tone, size=16, bold=True,
                 color=cp0.MID if muted else cp0.GOOD, align="right", width=W - 24)
        app.text(12, 56, "%d-%d Hz  %.2f oct" % (int(fmin), int(fmax), mapping.octaves),
                 size=10, color=cp0.MID, align="right", width=W - 24)
    else:
        state = "muted" if muted else ("playing" if source.kind == "pcm" else "listening")
        app.text(12, 40, state, size=16, bold=True,
                 color=cp0.MID if muted else cp0.GOOD, align="right", width=W - 24)

    # a couple of source rows
    y = 112
    for lbl, val in (r.rows or [])[:2]:
        app.text(12, y, lbl, size=11, color=cp0.MID)
        app.text(12, y, val, size=11, color=cp0.WHITE, align="right", width=W - 24)
        y += 15

    if flash:
        app.text(0, H - 34, flash, size=12, color=cp0.ACCENT, align="center", width=W)
    app.hint("%s  space mute  enter rec  ?help" % source.controls)


# ---------------------------------------------------------------- entry
def main():
    app = cp0.App("sonify")
    try:
        while app.running:
            source = menu(app)
            if source is None:
                break
            listen(app, source)
    finally:
        cp0.stop_sounds()


if __name__ == "__main__":
    main()
