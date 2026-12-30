#!/usr/bin/env python3
"""sonify: hear what a peripheral senses, and record it.

A general listening app. Pick a source -- the built-in motion/field sensors, the
SDR, or a radio (sub-GHz, Wi-Fi, Bluetooth, the nRF52840 dongle, NFC, IR) -- and
sonify plays its signal itself, moved by whole octaves into hearing: a gyro's
3 Hz wobble x2^6, a 2.4 GHz advert /2^22, a 38 kHz remote /2^4 with its real
keying. Octaves keep the ratios and the timing, so what you hear has the shape
of what is there. It plays that and records exactly what you hear to a wav.

  menu    pick a source. Ready ones are bright; planned ones are greyed with a
          note. Enter opens it; a planned one explains itself.
  listen  the live signal: a value, a bar for where it sits in its range, and
          what it sounds at. Controls:
            left / right  an octave lower / higher (the knob)
            up / down     sensitivity, 6 dB a step
            a             octave sound / the older value->tone sound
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

try:
    import probe as pr
except Exception:  # noqa: BLE001
    pr = None

W, H = cp0.W, cp0.H

ABOUT = (
    "sonify plays what a peripheral senses as sound you can hear and record: "
    "the signal itself, moved by whole octaves until it lands in your hearing.\n\n"
    "Pick a source on the menu. Bright entries are ready now; greyed ones need "
    "their hardware plugged in (an adapter, a cap, the dongle) and say so.\n\n"
    "Octaves keep every ratio and the timing stays real, so harmonics stay "
    "harmonic, two close signals beat, and a rhythm keeps its rhythm. The screen "
    "shows the move, like /2^22 or x2^6. left/right shift it an octave; up/down "
    "is sensitivity.\n\n"
    "Sensors (magnetometer, motion, tilt, light) are multiplied up: a 3 Hz shake "
    "of the gyro plays at 192 Hz. Holding still is silence; how hard it moves is "
    "how loud.\n\n"
    "Radios are divided down, each signal at its own carrier: Wi-Fi networks "
    "breathe at their channels, every BLE advert blips, a remote keeps its real "
    "keying, an NFC card buzzes with its answer. Closer is louder.\n\n"
    "a switches to the older sound: a sensor's value mapped onto a tone, radios "
    "clicking per hit.\n\n"
    "probe (near field) hunts what a circuit leaks, with a probe kit on the SDR; "
    "its own ? page explains it.\n\n"
    "Recording saves the exact audio you hear to a wav under ~/sounds/field. The "
    "app only writes the file -- it doesn't touch the network."
)

KEYS_MENU = [("up/down", "pick a source"), ("enter", "open it")]
KEYS_COMMON = [("space", "mute"), ("enter", "start / stop recording"),
               ("l", "label for the clip name")]
KEYS_OCTAVE = [("left/right", "an octave lower / higher"), ("up/down", "sensitivity"),
               ("a", "octave sound / value->tone")] + KEYS_COMMON
KEYS_SENSOR = [("left/right", "tone: slide the pitch band"),
               ("up/down", "tone: widen or narrow the span"),
               ("a", "back to the octave sound")] + KEYS_COMMON
KEYS_SDR = [("left/right", "tune"), ("up/down", "move the demod slice"),
            ("m", "mode"), ("b", "band"), ("a", "am / fm"),
            ("s", "save a waterfall snapshot")] + KEYS_COMMON

KEYS_PROBE = [("left/right", "pick a hotspot (locked: jump to it)"),
              ("down", "lock on it and hear it live"), ("up", "back to scanning"),
              ("a", "sound: octave-shifted / signal / level tone"),
              ("o", "octave shift: auto, lower, higher"),
              ("1-9", "lock on hotspot N"), ("0", "zero again, probe in the air"),
              ("r", "mark a reference, again to clear"), ("s", "save a picture of the hunt"),
              ("g", "gain (zeros again)"), ("b", "range (zeros again)")] + KEYS_COMMON

ABOUT_PROBE = (
    "Screw a near-field probe onto the SDR and hunt what a device leaks: the big "
    "loop finds the board, the small loop finds the spot, the tip finds the pin.\n\n"
    "It starts by zeroing: hold the probe in the air for a few seconds while it "
    "learns the room (radio stations, the Zero's own noise). After that only what "
    "the probe is near shows up.\n\n"
    "What you hear is the emissions themselves, shifted down by whole octaves: "
    "frequency / 2^17 on 24-500 MHz, so 48 MHz plays at 366 Hz. Octaves keep "
    "every ratio, so a clock and its harmonics sound as one buzzy note, two clocks "
    "a little apart beat against each other, and switching noise is a cluster. "
    "Closer is louder. o shifts it an octave lower or higher.\n\n"
    "Scanning: the strip is the range, low to high. White is now, grey is the "
    "worst seen since the zero. The sweep plays through it, so what it just "
    "measured rings out. Numbers mark hotspots, each with a guess at what it is: "
    "a clock and its harmonics, a transmitter band, broadband switching noise.\n\n"
    "Locked on one (down), you hear just it, live, with its own wobble on top: "
    "data on a clock, mains ripple on a supply, a remote's keying. Move the probe "
    "until it's loudest. a cycles the sound: octave, the plain AM-demodulated "
    "signal, or a level tone that climbs an octave every 10 dB.\n\n"
    "Before a fix (a ferrite, a shield, a new cable), press r: the worst so far "
    "becomes the dotted reference and the hold starts fresh. After the fix, each "
    "hotspot shows how much it dropped.\n\n"
    "The dongle starts at 24 MHz. A switching supply runs lower than that, so "
    "you see its harmonics. Pictures go to ~/Pictures/rf."
)

GAIN = 0.35               # master, leaves headroom for event pings
GAIN_OCTAVE = 0.8         # the octave sound (already soft-clipped to 0.9)
SENS_DB = (-24, 24)       # up/down sensitivity limits, 6 dB a step
SOUND_NAMES = {"octave": "octave-shifted emissions", "signal": "the signal, AM-demodulated",
               "tone": "level tone"}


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
    if source.kind == "probe":
        listen_probe(app, source)
        return
    try:
        source.start()
    except Exception:  # noqa: BLE001
        pass

    voice = eng.Voice()
    voice.open()
    mapping = eng.Mapping()
    band = None
    try:
        band = source.band() if source.kind in ("scalar", "event") else None
    except Exception:  # noqa: BLE001
        band = None
    octave = band is not None and eng.np is not None    # the default sound when the source has one
    synth = eng.Synth()
    auto = eng.octave_shift(band[0], band[1], source.center_hz or eng.OCT_CENTER_HZ) if band else 0
    shift_off, sens = 0, 0
    top = None                                           # (source Hz, audio Hz, until) for the screen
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
            if octave:
                shift = auto + shift_off
                k2 = 2.0 ** shift
                g = 10 ** (sens / 20.0)
                parts = {}
                try:
                    src_parts = source.partials()
                    bursts = source.take_bursts()
                except Exception:  # noqa: BLE001
                    src_parts, bursts = {}, []
                if source.kind == "event":
                    source.events()                       # drained; this sound has its own
                best = None
                for key, (hz, a, wd) in src_parts.items():
                    ah = hz * k2
                    if eng.OCT_LO_HZ <= ah <= eng.OCT_HI_HZ and a > 0:
                        parts[key] = (ah, a * g, wd * k2)
                        if best is None or a > best[2]:
                            best = (hz, ah, a)
                for hz, a, segs, dec in bursts:
                    ah = hz * k2
                    if eng.OCT_LO_HZ <= ah <= eng.OCT_HI_HZ:
                        synth.burst(ah, a * g, segs, dec)
                        if best is None:
                            best = (hz, ah, a)
                if best is not None:
                    top = (best[0], best[1], now + 1.5)
                buf = synth.render(int(eng.RATE * min(dt, 0.1)), parts)
                if muted:
                    voice.silence(len(buf))
                elif len(buf):
                    voice.play_samples(buf * GAIN_OCTAVE)
            elif source.kind in ("pcm", "spectrum"):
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
                oct_view = None
                if octave:
                    oct_view = (auto + shift_off, sens, top if top and now < top[2] else None)
                _draw_listen(app, source, r, mapping, freq, muted, voice, fl, oct_view)
            app.show()

            for k in app.keys(0.03):
                if k.name == "space":
                    muted = not muted
                elif k.name == "a" and band is not None and eng.np is not None:
                    octave = not octave
                    flash = "sound: " + ("the signal, octaves moved" if octave else
                                         "value -> tone" if source.kind == "scalar" else "clicks")
                    flash_until = time.monotonic() + 2.0
                elif k.name in ("left", "right") and octave:
                    shift_off = max(-4, min(4, shift_off + (1 if k.name == "right" else -1)))
                    flash = "%s  (%s)" % (eng.shift_label(auto + shift_off),
                                          "auto" if not shift_off else "%+d oct" % shift_off)
                    flash_until = time.monotonic() + 1.5
                elif k.name in ("up", "down") and octave:
                    sens = max(SENS_DB[0], min(SENS_DB[1], sens + (6 if k.name == "up" else -6)))
                    flash = "sensitivity %+d dB" % sens
                    flash_until = time.monotonic() + 1.5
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
                    help_overlay(app, KEYS_OCTAVE if octave
                                 else KEYS_SENSOR if source.kind == "scalar"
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


def _draw_listen(app, source, r, mapping, freq, muted, voice, flash, oct_view=None):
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

    # top-right readout: what it sounds at (octave), the tone+knob, or the state
    if oct_view is not None:
        shift, sens, top = oct_view
        if muted:
            big = "muted"
        elif top:
            big = "%d Hz" % int(round(top[1]))
        else:
            big = "quiet"
        app.text(12, 34, big, size=16, bold=True,
                 color=cp0.MID if muted or not top else cp0.GOOD, align="right", width=W - 24)
        sub = (src.fmt_hz(top[0]) + "  " if top else "") + eng.shift_label(shift)
        if sens:
            sub += "  %+ddB" % sens
        app.text(12, 56, sub, size=10, color=cp0.MID, align="right", width=W - 24)
    elif source.kind == "scalar":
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
    if oct_view is not None:
        app.hint("<>octave  ^v sens  a %s  ent rec  ?help"
                 % ("tone" if source.kind == "scalar" else "clicks"))
    elif source.kind in ("scalar", "event") and source.band() is not None:
        app.hint("%s  a octave  ent rec  ?help" % source.controls)
    else:
        app.hint("%s  space mute  enter rec  ?help" % source.controls)


# ---------------------------------------------------------------- probe
def _toggle_rec(voice, key, label):
    """Start or stop recording; returns (flash text, seconds to show it)."""
    if voice.recording:
        path = voice.stop_record()
        if voice.rec_error:
            return "rec incomplete: %s (%s)" % (os.path.basename(path or ""), voice.rec_error), 4.0
        return "saved " + os.path.basename(path or ""), 3.0
    if voice.start_record(eng.rec_path(key, label)):
        return "recording...", 1.5
    return "can't record: %s" % voice.rec_error, 4.0


def listen_probe(app, source):
    """The near-field hunt: zero, scan, lock. Sound per state: pings while
    scanning, a level tone (or the demodulated signal) while locked."""
    source.start()
    p = source.p
    voice = eng.Voice()
    voice.open()
    muted = False
    label = ""
    flash, flash_until = "", 0.0
    last = time.monotonic()
    old_esc, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            now = time.monotonic()
            dt, last = now - last, now
            st = p.state if p else "off"
            snd = p.sound if p else "octave"
            if st in ("scan", "lock") and snd == "octave":
                buf = p.render(int(eng.RATE * min(dt, 0.1)))
                p.take_pings()                             # the sweep is heard in the partials
                if muted:
                    voice.silence(len(buf))
                elif len(buf):
                    voice.play_samples(buf * GAIN_OCTAVE)
            elif st == "lock" and snd == "signal":
                data = p.take_audio(max(64, int(eng.RATE * min(dt, 0.1))))
                if muted and data:
                    voice.silence(len(data) // 2)
                elif data:
                    voice.play_pcm(data)
            elif st == "lock":
                amp = 0.0 if muted else GAIN * pr.tone_amp(p.level)
                if p.take_new_high() and not muted:
                    voice.ping(pr.tone_hz(p.level) * 2.0, ms=60, amp=0.5)
                voice.step(dt, pr.tone_hz(p.level), amp)
            else:
                for pos, db in (p.take_pings() if p else []):
                    if muted:
                        continue
                    if pos < 0:                            # a pass ended: a soft tick
                        voice.ping(110.0, ms=25, amp=0.15)
                    else:
                        voice.ping(pr.ping_hz(pos), ms=45, amp=pr.ping_amp(db))
                voice.step(dt, 0.0, 0.0)

            if voice.failed_path:
                flash = "rec FAILED, incomplete: %s (%s)" % (
                    os.path.basename(voice.failed_path), voice.rec_error or "?")
                flash_until = now + 6.0
                voice.failed_path = None
            _draw_probe(app, source, p, muted, voice, flash if now < flash_until else "")
            app.show()

            for k in app.keys(0.03):
                n = k.name
                if n in ("esc", "del"):
                    return
                if n in ("?", "h"):
                    old = app.esc_quits
                    try:
                        app.message(ABOUT_PROBE, title="sonify · probe", keys=KEYS_PROBE)
                    finally:
                        app.esc_quits = old
                    last = time.monotonic()
                elif n == "space":
                    muted = not muted
                elif n == "enter":
                    flash, secs = _toggle_rec(voice, source.key, label)
                    flash_until = time.monotonic() + secs
                elif n == "l":
                    v = app.input("label for recordings", label)
                    if v is not None:
                        label = v.strip()
                elif p is None or p.error:
                    continue
                elif n == "left":
                    p.next_hot(-1)
                elif n == "right":
                    p.next_hot(+1)
                elif n == "down" and p.state == "scan":
                    if not p.lock():
                        flash, flash_until = "nothing to lock on yet", time.monotonic() + 2.0
                elif n == "up" and p.state == "lock":
                    p.unlock()
                elif n in "123456789" and len(n) == 1 and p.state != "zero":
                    if int(n) <= len(p.hotspots):
                        p.lock(int(n) - 1)
                elif n == "0":
                    p.zero()
                elif n == "a":
                    p.cycle_sound()
                    flash = "sound: " + SOUND_NAMES[p.sound]
                    flash_until = time.monotonic() + 2.0
                elif n == "o":
                    p.cycle_octave()
                    flash = "octave shift: /2^%d%s" % (p.octaves, {0: " (auto)", 1: " (lower)",
                                                                   -1: " (higher)"}[p.oct_offset])
                    flash_until = time.monotonic() + 2.0
                elif n == "r" and p.state != "zero":
                    p.mark_ref()
                    flash = "reference marked" if p.ref is not None else "reference cleared"
                    flash_until = time.monotonic() + 2.0
                elif n == "s":
                    path = source.snapshot()
                    flash = ("saved " + os.path.basename(path)) if path else "picture failed"
                    flash_until = time.monotonic() + 3.0
                elif n == "g":
                    p.cycle_gain()
                elif n == "b":
                    p.cycle_range()
    finally:
        voice.close()
        try:
            source.stop()
        except Exception:  # noqa: BLE001
            pass
        app.esc_quits = old_esc


GX0, GX1 = 8, W - 8               # the probe strip spans these columns


def _fit(app, s, size, width=W - 16):
    """Trim s to fit width pixels at this size (".." marks the cut)."""
    if app.text_width(s, size) <= width:
        return s
    while s and app.text_width(s + "..", size) > width:
        s = s[:-1]
    return s + ".."
DB_TOP = 40.0                     # dB of excess at the top of the strip / meter


def _strip(app, p, top, base, numbers=True):
    """The range as a strip: grey max-hold, white live, dotted reference,
    hotspot numbers, and a tick for where the sweep is."""
    n = GX1 - GX0
    h = base - top
    app.line(GX0, base, GX1, base, color=cp0.DIM)
    mx, live, ref = p.columns(n, "max"), p.columns(n, "live"), p.columns(n, "ref")
    for x in range(n):
        vm = min(DB_TOP, float(mx[x]))
        if vm >= 1.0:
            app.line(GX0 + x, base, GX0 + x, base - int(vm / DB_TOP * h), color=cp0.DIM)
        if p.state != "lock":
            vl = min(DB_TOP, float(live[x]))
            if vl >= 1.0:
                app.line(GX0 + x, base, GX0 + x, base - int(vl / DB_TOP * h), color=cp0.WHITE)
        if ref is not None and x % 3 == 0:
            vr = min(DB_TOP, float(ref[x]))
            y = base - int(vr / DB_TOP * h)
            app.line(GX0 + x, y, GX0 + x + 1, y, color=cp0.MID)
    if p.state == "scan":
        sx = GX0 + int(p.sweep_pos * n)
        app.line(sx, base + 1, sx, base + 3, color=cp0.MID)
    if numbers:
        last_x = -99
        for i, hs in enumerate(p.hotspots):
            x = GX0 + p.col_of_mhz(hs.mhz, n)
            sel = i == p.sel
            if x - last_x < 9 and not sel:
                continue
            y = max(top - 2, base - int(min(DB_TOP, hs.excess) / DB_TOP * h) - 13)
            app.text(x - 3, y, str(i + 1), size=10, bold=sel,
                     color=cp0.ACCENT if sel else cp0.MID)
            last_x = x


def _draw_probe(app, source, p, muted, voice, flash):
    app.clear()
    right = "REC " + mmss(voice.rec_seconds) if voice.recording else "esc back"
    if p is None or p.error:
        app.title("probe", right=right)
        app.text(0, 62, (p.error if p else "no probe engine")[:30], size=16,
                 color=cp0.WARN, align="center", width=W)
        app.text(0, 88, "plug the SDR in, close other radio apps", size=11,
                 color=cp0.MID, align="center", width=W)
        app.hint("esc back")
        return

    if p.state == "zero":
        app.title("probe · zeroing", right=right)
        app.text(0, 44, "hold the probe in the air", size=16, bold=True,
                 align="center", width=W)
        app.text(0, 68, "learning the room · %s · gain %d" % (p.range_label, p.gain_db),
                 size=11, color=cp0.MID, align="center", width=W)
        bx, by, bw = 40, 96, W - 80
        app.rect(bx, by, bw, 8, color=cp0.DIM)
        app.rect(bx, by, max(2, int(bw * min(1.0, p.zero_progress))), 8, fill=cp0.ACCENT)
        if flash:
            app.text(0, 118, _fit(app, flash, 11), size=11, color=cp0.ACCENT, align="center", width=W)
        app.hint("0 restart  b range  g gain  esc back")
        return

    hs = p.hotspots[p.sel] if p.hotspots and p.sel < len(p.hotspots) else None
    if p.state == "lock":
        app.title("probe · %s MHz" % pr._mhz(p.lock_mhz or (hs.mhz if hs else 0)), right=right)
        lv = p.level
        app.text(8, 28, "+%d" % int(round(lv)), size=40, bold=True,
                 color=cp0.MID if muted else cp0.WHITE)
        app.text(8 + app.text_width("+%d" % int(round(lv)), 40, True) + 4, 52, "dB",
                 size=12, color=cp0.MID)
        if muted:
            sound = "muted"
        elif p.sound == "octave":
            sound = "%d Hz" % int(round(pr.octave_hz(p.lock_mhz or (hs.mhz if hs else 0), p.octaves)))
        elif p.sound == "signal":
            sound = "signal"
        else:
            sound = "tone %d Hz" % int(pr.tone_hz(lv))
        app.text(8, 32, sound, size=15, bold=True, color=cp0.MID if muted else cp0.GOOD,
                 align="right", width=W - 16)
        sub = "peak +%d" % int(round(p.peak))
        if p.lock_ref is not None:
            sub += "  ref +%d  (%+d)" % (int(round(p.lock_ref)), int(round(p.peak - p.lock_ref)))
        app.text(8, 54, sub, size=11, color=cp0.MID, align="right", width=W - 16)
        # meter with peak and reference ticks
        mx0, my, mw = GX0, 78, GX1 - GX0
        app.rect(mx0, my, mw, 8, color=cp0.DIM)
        app.rect(mx0, my, max(2, int(mw * min(1.0, lv / DB_TOP))), 8, fill=cp0.ACCENT)
        px = mx0 + int(mw * min(1.0, p.peak / DB_TOP))
        app.line(px, my - 3, px, my + 10, color=cp0.WHITE)
        if p.lock_ref is not None:
            rx = mx0 + int(mw * min(1.0, p.lock_ref / DB_TOP))
            app.line(rx, my - 3, rx, my + 10, color=cp0.MID)
        # the last ~10 s, fixed scale so the shape means something
        top, base = 92, 128
        app.line(GX0, base, GX1, base, color=cp0.DIM)
        pts = list(p.hist)
        if len(pts) >= 2:
            n = GX1 - GX0
            step = n / float(pr.HIST_N)
            prev = None
            for i, v in enumerate(pts):
                x = GX1 - int((len(pts) - 1 - i) * step)
                y = base - int(min(DB_TOP, v) / DB_TOP * (base - top))
                if prev:
                    app.line(prev[0], prev[1], x, y, color=cp0.WHITE)
                prev = (x, y)
        line = flash or ("too strong: g for less gain" if p.clip else (hs.guess if hs else ""))
        app.text(8, 134, _fit(app, line, 11), size=11,
                 color=cp0.ACCENT if flash else cp0.WARN if p.clip else cp0.MID)
        app.hint("<>next  ^scan  a sound  r ref  ent rec")
        return

    # scan
    app.title("probe · %s" % p.range_label, right=right)
    _strip(app, p, 34, 82)
    _l, lo, hi = pr.RANGES[p.range_i]
    for s, al in (("%d" % lo, "left"), ("MHz", "center"), ("%d" % hi, "right")):
        app.text(GX0, 85, s, size=10, color=cp0.DIM, align=al, width=GX1 - GX0)
    if hs:
        app.text(8, 100, "%d  %s MHz" % (p.sel + 1, pr._mhz(hs.mhz)), size=18, bold=True)
        app.text(8, 102, "+%d dB" % int(round(hs.excess)), size=15, bold=True,
                 color=cp0.GOOD, align="right", width=W - 16)
        guess = hs.guess
        if hs.ref_db is not None:
            guess = "%+d dB vs ref · %s" % (int(round(hs.excess - hs.ref_db)), guess)
        line2 = flash or ("too strong: g for less gain" if p.clip else guess)
        app.text(8, 126, _fit(app, line2, 11), size=11,
                 color=cp0.ACCENT if flash else cp0.WARN if p.clip else cp0.MID)
        app.hint("<>pick  v lock  0 zero  r ref  ent rec")
    else:
        app.text(0, 102, "bring the probe close to something", size=13,
                 color=cp0.WHITE, align="center", width=W)
        line2 = flash or ("too strong: g for less gain" if p.clip
                          else "pass %d · quiet over the room · sound /2^%d" % (p.passes + 1, p.octaves)
                          if p.ref is None else "reference kept · scanning fresh")
        app.text(0, 124, _fit(app, line2, 11), size=11, color=cp0.ACCENT if flash
                 else cp0.WARN if p.clip else cp0.MID, align="center", width=W)
        app.hint("0 zero  b range  g gain  ? help  esc back")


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
