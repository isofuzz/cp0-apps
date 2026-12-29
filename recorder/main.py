#!/usr/bin/env python3
"""recorder: an audio recorder for the CardputerZero.

A replacement for the stock Recorder, as a cp0 GUI app. Two screens:

  * RECORD: a large mm:ss timer and a live level bar. Enter starts and stops
    recording, with a beep each time. Clips are saved as
    data/rec-<date>-<time>.wav.
  * CLIPS: saved recordings with length and size, newest first. Enter plays
    one with a progress bar, d deletes one (asks y/n first), esc goes back.

  * INPUT: i on the record screen picks the input (built-in mic, a USB
    interface...) and stereo / 24-bit when that input has them. Untouched,
    a take is mono 16-bit from the default input, as it always was.

  * RADIO source: s on the record screen switches the input from the mic to
    the RTL-SDR dongle (if one is plugged in). It plays the radio on the
    speaker; arrows tune, b picks the band, t types a frequency, enter records
    what you hear. s again goes back to the mic and frees the dongle.

recorder.py does the audio work: pw-record or arecord to capture, pw-play or
aplay to play back, whichever the device has. Off the device it fakes audio,
so the app previews on a computer without a microphone.

Preview on a computer (no hardware):
    tools/cp0-preview apps/recorder
    tools/cp0-preview apps/recorder "wait:1 enter wait:2 enter wait:1 l enter wait:2 esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import recorder as R

W, H = cp0.W, cp0.H

ABOUT = (
    "Record screen: the large clock is the elapsed time and the bar below it "
    "shows the input level. A beep marks each start and stop. Clips are saved "
    "as data/rec-<date>-<time>.wav (48 kHz; mono 16-bit unless you pick "
    "otherwise). esc stops a take first, then quits.\n\n"
    "Input: pick another microphone or a USB audio interface, and stereo or "
    "24-bit when it has them. Back to the default input any time.\n\n"
    "Clips screen: your recordings with length and size, newest first. Delete "
    "asks y/n first. esc stops playback.\n\n"
    "Radio needs an RTL-SDR dongle: it switches the input from the mic to the "
    "radio and plays it on the speaker. A take is named with the band and "
    "frequency, and tuning is locked during it. Receive only.\n\n"
    "Audio goes through PipeWire (pw-record, pw-play) if available, otherwise "
    "ALSA (arecord, aplay). Without a microphone the app fakes the level and "
    "adds two demo clips, so every screen still works."
)

KEYS_REC = [("enter", "start / stop recording"), ("l/tab/down", "your clips"),
            ("i", "pick the input, stereo, 24-bit"), ("s", "switch to the radio")]
KEYS_RADIO = [("enter", "record what you hear"), ("left/right", "tune"),
              ("up/down", "tune in bigger steps"), ("b", "pick the band"),
              ("t", "type a frequency in MHz"), ("s", "back to the mic")]
KEYS_CLIPS = [("enter", "play the clip"), ("d/del", "delete it"),
              ("up/down", "pick a clip")]


# ---------------------------------------------------------------- helpers
def mmss(secs):
    secs = int(secs)
    return "%d:%02d" % (secs // 60, secs % 60)


def help_overlay(app, keys=None):
    old, app.esc_quits = app.esc_quits, False
    try:
        app.message(ABOUT, title="recorder · help", keys=keys or KEYS_REC)
    finally:
        app.esc_quits = old


def confirm(app, question, detail=""):
    """A y/n page. Returns True only on `y`."""
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("recorder")
            for i, ln in enumerate(app.wrap(question, size=15, bold=True)[:2]):
                app.text(8, 40 + i * 20, ln, size=15, bold=True)
            if detail:
                for i, ln in enumerate(app.wrap(detail, size=12)[:3]):
                    app.text(8, 86 + i * 15, ln, size=12, color=cp0.MID)
            app.hint("y yes · n no")
            app.show()
            for k in app.keys(0.5):
                if k.name == "y":
                    return True
                if k.name in ("n", "esc", "del"):
                    return False
    finally:
        app.esc_quits = old
    return False


# ---------------------------------------------------------------- record screen
def draw_record(app, rec, level, count, flash, radio=None):
    """`radio` is the Radio when it is the selected source (then rec is it too)."""
    app.clear()
    if rec.recording:
        app.title("recorder", "REC")
        app.draw.ellipse([W - 92, 9, W - 82, 19], fill=cp0.BAD)   # red dot next to REC
    elif radio:
        app.title("recorder", "radio")
    else:
        app.title("recorder", "FAKE" if rec.fake else "")

    # big elapsed clock
    app.text(0, 40, mmss(rec.elapsed), size=46, bold=True, align="center", width=W)

    # VU bar
    bx, by, bw, bh = 28, 104, W - 56, 14
    app.rect(bx, by, bw, bh, color=cp0.DIM)
    fillw = int(bw * max(0.0, min(1.0, level)))
    if fillw >= 1:
        col = cp0.BAD if level > 0.9 else (cp0.WARN if level > 0.7 else cp0.GOOD)
        app.rect(bx, by, fillw, bh, fill=col)
    app.text(bx, by - 13, "level" if rec.recording else "input", size=10, color=cp0.DIM)

    # footer: flash message or clip count
    if flash and time.time() - flash[1] < 1.6:
        app.text(0, 126, flash[0], size=12, color=cp0.MID, align="center", width=W)
    elif radio:                                    # what is tuned (and so, recorded)
        app.text(0, 126, "no audio · check the dongle" if radio.silent() else radio.describe(),
                 size=12, color=cp0.MID, align="center", width=W)
    else:
        line = "%d clip%s saved" % (count, "" if count == 1 else "s")
        if rec.describe_input():                   # only when not the default take
            line = rec.describe_input() + " · " + line
        app.text(0, 126, line, size=12, color=cp0.MID, align="center", width=W)

    app.hint("enter stop · esc stop" if rec.recording
             else "enter rec · arrows tune · b band · s mic" if radio
             else "enter rec · l clips · i input · s radio · ?")


def input_screen(app, mic):
    """Pick the input and its format. Every row is an app.menu entry: the
    input opens a list of sources, the other two toggle."""
    sel = 0
    while app.running:
        src = mic.source
        rows = ["input: " + (src["name"] if src else "default"),
                "channels: " + ("stereo" if mic.channels == 2 else "mono"),
                "depth: %d-bit" % mic.bits]
        c = app.menu(rows, title="recorder · input", selected=sel)
        if c is None:
            return
        sel = c
        if c == 0:
            app.busy("finding inputs...")
            found = R.list_sources()
            names = ["default input"] + [s["name"] for s in found]
            cur = next((i + 1 for i, s in enumerate(found) if src and s["id"] == src["id"]), 0)
            k = app.menu(names, title="input", selected=cur)
            if k is not None:
                mic.set_source(found[k - 1] if k else None)
        elif c == 1:
            if mic.channels == 1 and not R.can_stereo(src):
                app.message("this input is mono.", title="channels")
            else:
                mic.channels = 2 if mic.channels == 1 else 1
        elif c == 2:
            if mic.bits == 16 and not R.can_deep(src):
                app.message("this input only gives 16-bit.", title="depth")
            else:
                mic.bits = 24 if mic.bits == 16 else 16


TUNE_KEYS = {"left": ("fine", -1), "right": ("fine", 1), "down": ("coarse", -1), "up": ("coarse", 1)}


def radio_key(app, radio, n):
    """Tuning keys while the radio is the source and idle. Returns
    (handled, flash text or None, retune wanted)."""
    p = radio.player
    if n in TUNE_KEYS:
        p.tune(*TUNE_KEYS[n])
        return True, None, True
    if n == "b":
        c = R.rtlsdr.choose_band(app, p.band_i)    # HF bands only if the dongle hears HF
        if c is not None and c != p.band_i:
            p.set_band(c)
            return True, None, True
        return True, None, False
    if n == "t":
        txt = app.input("frequency in MHz", default="%g" % p.freq)
        try:
            want = float(txt or "")
        except ValueError:
            return True, None, False
        if not p.set_freq(want):
            return True, "%g MHz is out of range" % want, False
        return True, None, True
    return False, None, False


def record_screen(app, mic, radio):
    """Home screen. Returns when esc is pressed while idle."""
    level = 0.0
    flash = None
    retune_due = None                              # restart the radio once tuning keys go quiet
    rec = mic                                      # the selected source: mic or radio
    app.esc_quits = False                          # esc stops a take before quitting
    while app.running:
        if retune_due is not None and time.time() >= retune_due:
            retune_due = None
            if radio.on:
                radio.player.retune()
        for k in app.keys(1.0 / app.fps):
            n = k.name
            if n == "s" and not rec.recording:     # switch source: mic <-> radio
                if radio.on:
                    radio.close()
                    rec, flash = mic, ("source: mic", time.time())
                elif radio.open():
                    rec, flash = radio, None
                else:
                    flash = (radio.error or "radio unavailable", time.time())
                continue
            if radio.on and not rec.recording:
                done, msg, retune = radio_key(app, radio, n)
                if done:
                    app.esc_quits = False          # menu/input restore it; keep ours
                    if msg:
                        flash = (msg, time.time())
                    if retune:
                        retune_due = time.time() + 0.4
                    continue
            if n == "enter":
                if rec.recording:
                    path = rec.stop()
                    cp0.tone(660, 90)
                    flash = ("saved " + os.path.basename(path), time.time()) if path \
                        else (rec.error or "nothing recorded", time.time())
                else:
                    if rec.start():
                        cp0.tone(990, 90)
                        flash = None
                    else:
                        flash = (rec.error or "cannot record", time.time())
            elif n in ("l", "down", "tab") and not rec.recording:
                clips_screen(app, rec)
                app.esc_quits = False
            elif n == "i" and not rec.recording and not radio.on:
                input_screen(app, mic)
                app.esc_quits = False
            elif n in ("?", "help"):
                help_overlay(app, KEYS_RADIO if radio.on else KEYS_REC)
                app.esc_quits = False
            elif n == "esc":
                if rec.recording:                  # first esc stops the take
                    path = rec.stop()
                    cp0.tone(660, 90)
                    flash = ("saved " + os.path.basename(path), time.time()) if path \
                        else (rec.error or "nothing recorded", time.time())
                else:
                    app.quit()

        err = rec.check()                          # capture/writer died mid-take
        if err:
            cp0.tone(330, 120)
            flash = (err, time.time())
        # decay slowly so the bar is readable
        target = rec.level() if (rec.recording or radio.on) else 0.0
        level = max(target, level * 0.72)
        count = len(R.recordings())
        draw_record(app, rec, level, count, flash, radio if radio.on else None)
        app.show()


# ---------------------------------------------------------------- playback screen
def play_screen(app, item):
    proc = R.play(item["path"])
    dur = item["dur"] or 0.0
    t0 = time.time()
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            el = time.time() - t0
            done = proc.poll() is not None if proc is not None else (dur and el >= dur)
            app.clear()
            app.title("recorder", "playing")
            app.text(8, 40, item["name"][:32], size=16, bold=True)
            frac = 1.0 if done else ((el / dur) if dur else 0.0)
            app.rect(8, 80, W - 16, 8, color=cp0.DIM)
            fillw = int((W - 16) * max(0.0, min(1.0, frac)))
            if fillw >= 1:
                app.rect(8, 80, fillw, 8, fill=cp0.WHITE)
            app.text(8, 92, mmss(min(el, dur) if dur else el), size=12, color=cp0.MID)
            app.text(8, 92, mmss(dur), size=12, color=cp0.MID, align="right", width=W - 16)
            app.text(0, 116, "done" if done else "playing", size=13,
                     color=cp0.DIM if done else cp0.WHITE, align="center", width=W)
            app.hint("esc stop")
            app.show()
            if done:
                time.sleep(0.4)
                return
            for k in app.keys(0.1):
                if k.name in ("esc", "del", "enter", "space", "left"):
                    return
    finally:
        R.stop_play(proc)
        app.esc_quits = old


# ---------------------------------------------------------------- clips screen
def clips_screen(app, rec):
    sel = 0
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            clips = R.recordings()
            if clips:
                sel = max(0, min(sel, len(clips) - 1))
            app.clear()
            app.title("recorder · clips",
                      "%d/%d" % (sel + 1, len(clips)) if clips else "0")
            if not clips:
                app.text(0, 70, "no recordings yet", size=14, color=cp0.MID,
                         align="center", width=W)
                app.text(0, 92, "esc to go back and record one", size=12, color=cp0.DIM,
                         align="center", width=W)
            else:
                rows = [(c["name"], "%s · %s" % (mmss(c["dur"]), R.human_size(c["size"])))
                        for c in clips]
                app.list(rows, sel)
            app.hint("enter play · d delete · esc back")
            app.show()
            for k in app.keys(0.4):
                n = k.name
                if n in ("up", "f", "k"):
                    if clips:
                        sel = (sel - 1) % len(clips)
                elif n in ("down", "x", "j"):
                    if clips:
                        sel = (sel + 1) % len(clips)
                elif n == "enter":
                    if clips:
                        play_screen(app, clips[sel])
                elif n in ("d", "del", "delete"):
                    if clips:
                        c = clips[sel]
                        if confirm(app, "Delete this clip?", c["name"]):
                            R.delete(c["path"])
                            sel = max(0, sel - 1)
                elif n in ("?", "help"):
                    help_overlay(app, KEYS_CLIPS)
                elif n in ("esc", "left"):
                    return
    finally:
        app.esc_quits = old


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("recorder", fps=12)
    rec = R.Recorder()
    radio = R.Radio()                              # inert until s is pressed
    if rec.fake:
        R.ensure_samples()
    try:
        record_screen(app, rec, radio)
    finally:
        rec.cancel()                               # don't leave the capture tool running
        radio.close()                              # stop rtl_fm, free the dongle


if __name__ == "__main__":
    main()
