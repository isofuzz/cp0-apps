#!/usr/bin/env python3
"""morse: play, key, and decode Morse code on the CardputerZero.

  menu      pick a mode: PLAY, KEY, or DECODE
  PLAY      type text, press enter, hear it as tones and watch the dits/dahs
  KEY       tap it in -- k is a dit (·), l is a dah (—); gaps end letters/words
  DECODE    listen on the mic and read the code back as text
  RADIO     the same decoder, listening to the RTL-SDR dongle on the 40m/20m
            ham bands instead of the mic (needs the dongle; receive only)
  TONES     touch tones (DTMF): the digits dialled on a phone keypad, heard
            on the mic or on the radio (s switches the source)
  ? help    the modes, the timing, and the honest limitations

Headless, no audio plays and no mic opens: PLAY shows the code, DECODE reads the
canned sample, KEY still works (it is just key taps), RADIO decodes a
synthetic CW signal pushed through the radio's audio path, TONES decodes
synthetic touch tones the same way.

Preview:
    tools/cp0-preview apps/morse "enter wait:1 text:sos enter wait:1 esc esc"
"""
import math
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import morse as M
import dtmf as T

W, H = cp0.W, cp0.H

MODES = ["PLAY  type & hear it", "KEY  tap it in", "DECODE  from the mic",
         "RADIO  decode from sdr", "TONES  touch tones (dtmf)"]
TUNE_KEYS = {"left": ("fine", -1), "right": ("fine", 1), "down": ("coarse", -1), "up": ("coarse", 1),
             "z": ("fine", -1), "c": ("fine", 1), "x": ("coarse", -1), "f": ("coarse", 1)}

ABOUT = (
    "morse plays, keys, and decodes International Morse code.\n\n"
    "Timing is standard: one 'unit' is 1200/WPM ms. A dit is 1 unit of tone, a "
    "dah 3; gaps are 1 unit inside a letter, 3 between letters, 7 between words. "
    "Set the speed with the MORSE_WPM setting (default 20).\n\n"
    "PLAY: type text and it plays the tones and shows the dots and dashes.\n\n"
    "KEY: tap the code in. Stop tapping for a moment and "
    "morse ends the letter; stop longer and it starts a new word. (The keyboard "
    "only reports key-down, never key-up, so a real straight key -- hold for "
    "tone -- isn't possible; this paddle is the honest substitute.)\n\n"
    "DECODE: listen on the microphone. It watches the sound level, times the "
    "tones and gaps, and prints the text. It needs a working mic (pw-record or "
    "arecord); without one it shows the built-in sample instead.\n\n"
    "RADIO: the same decoder, fed by the RTL-SDR dongle instead of the mic. It "
    "starts on the 40m ham band (7.030 MHz, LSB); b switches to 20m (14.060, "
    "USB) and back. A CW station sounds as a beep on the speaker; the screen "
    "shows its pitch and the decoded text. Any pitch from 300 to 2800 Hz "
    "decodes, so tune until you hear a clear beep. It assumes the MORSE_WPM "
    "speed, needs a decent signal and a long wire antenna for these bands, "
    "and only receives.\n\n"
    "TONES: touch tones (DTMF), the two-note beeps of a phone keypad: 0-9, "
    "star, hash and A-D. It starts on the microphone (someone dialling "
    "nearby, a recording). The radio starts "
    "on 146.520 MHz, narrow FM; b switches between the 2m and 70cm ham bands. "
    "Repeaters are controlled with these "
    "tones. The big line is the number being dialled; two seconds of quiet "
    "ends it and moves it to the list below with the time it began. "
    "Nothing is saved. A tone must last about 40 ms; music with two "
    "pure notes at the right pitches can fool it, speech rarely does. Only "
    "one source listens at a time, so the mic never hears the radio.\n\n"
    "Ethics: a learning and signalling tool -- nothing here is secret."
)

TUNE = [("left/right", "tune 1 kHz"), ("up/down", "tune 10 kHz"),
        ("b", "switch band"), ("t", "type a frequency in MHz")]
KEYS = {
    "menu": [("up/down", "pick a mode"), ("enter", "open it")],
    "play": [("type", "write the message"), ("enter", "play it"), ("del", "delete a letter")],
    "key": [("k", "dit"), ("l", "dah"), ("del", "undo the last dot or dash"),
            ("c", "clear the text")],
    "decode": [],
    "radio": TUNE,
    "tones": [("s", "switch mic / radio"), ("del", "clear the digits")] + TUNE,
}


def trunc(s, n):
    return s if len(s) <= n else "…" + s[-(n - 1):]


# ---------------------------------------------------------------- menu
def draw_menu(app, sel, wpm):
    app.clear()
    app.title("morse", right="%d wpm" % wpm)
    app.list(MODES, sel, y=40, row_h=22, size=15)
    app.hint("enter pick · ? help · esc quit")
    app.show()


# ---------------------------------------------------------------- play
def draw_play(app, buf, code, playing, wpm):
    app.clear()
    app.title("morse · play", right="%d wpm" % wpm)
    app.text(8, 30, "text:", size=12, color=cp0.MID)
    shown = trunc(buf, 30) if buf else "type a message…"
    app.text(8, 46, shown + ("_" if not playing else ""), size=16,
             color=cp0.WHITE if buf else cp0.DIM)
    app.text(8, 76, "code:", size=12, color=cp0.MID)
    for i, ln in enumerate(app.wrap(code or "—", W - 16, 15)[:3]):
        app.text(8, 92 + i * 18, ln, size=15, color=cp0.ACCENT)
    if playing:
        app.text(0, H - 34, "♪ playing…", size=14, bold=True, color=cp0.GOOD,
                 align="center", width=W)
    app.hint("type · enter play · del edit · esc back")
    app.show()


# ---------------------------------------------------------------- key
def draw_key(app, code, text, pending):
    app.clear()
    app.title("morse · key", right="paddle")
    app.text(8, 28, "k = ·   l = —", size=15, bold=True, color=cp0.ACCENT)
    disp = (code or "") + ("|" if code else "")
    app.text(8, 52, "letter: " + (disp or "—"), size=16, color=cp0.WHITE)
    app.text(8, 78, "decoded:", size=12, color=cp0.MID)
    for i, ln in enumerate(app.wrap(text or "—", W - 16, 16)[-2:]):
        app.text(8, 94 + i * 20, ln, size=16, bold=True, color=cp0.GOOD)
    app.hint("k dit · l dah · del back · c clear · esc")
    app.show()


# ---------------------------------------------------------------- decode
def draw_decode(app, st, sample_decoded):
    app.clear()
    app.title("morse · decode", right="mic" if st and not st["err"] else "no mic")
    if st is None or st["err"]:
        app.text(8, 30, "no microphone here", size=15, color=cp0.WARN)
        app.text(8, 50, "showing the built-in sample:", size=12, color=cp0.MID)
        app.text(8, 70, M.SAMPLE_TEXT, size=13, color=cp0.DIM)
        app.text(8, 92, "decoded:", size=12, color=cp0.MID)
        app.text(8, 108, sample_decoded, size=18, bold=True, color=cp0.GOOD)
        app.hint("? help · esc back")
        app.show()
        return
    # live level bar
    lvl = min(1.0, st["level"] / 6000.0)
    app.text(8, 30, "listening…", size=13, color=cp0.MID)
    app.rect(8, 48, W - 16, 14, color=cp0.DIM)
    if int((W - 16) * lvl) >= 1:                   # Pillow rejects a zero-width box
        app.rect(8, 48, int((W - 16) * lvl), 14, fill=cp0.GOOD if st["on"] else cp0.ACCENT)
    app.text(8, 72, "decoded:", size=12, color=cp0.MID)
    for i, ln in enumerate(app.wrap(st["text"] or "—", W - 16, 16)[-3:]):
        app.text(8, 88 + i * 20, ln, size=16, bold=True, color=cp0.WHITE)
    app.hint("? help · esc back")
    app.show()


# ---------------------------------------------------------------- radio
def draw_radio(app, rd, st):
    app.clear()
    p = rd.player
    if p is None:                                  # no dongle / busy / no sdr support
        app.title("morse · radio", right="no sdr")
        app.text(8, 30, "can't use the radio", size=15, color=cp0.WARN)
        for i, ln in enumerate(app.wrap(st["err"], W - 16, 13)[:3]):
            app.text(8, 54 + i * 17, ln, size=13, color=cp0.MID)
        app.hint("? help · esc back")
        app.show()
        return
    app.title("morse · radio", right="sample" if rd.fake else "on air")
    app.text(8, 26, "%s %s" % (p.label(), p.band["unit"]), size=16, bold=True)
    app.text(8, 29, p.band["label"], size=12, color=cp0.MID, align="right", width=W - 16)
    # log scale: the radio path puts the hiss near 120 and the decoder keys at 400
    lvl = max(0.0, min(1.0, math.log10(max(st["level"], 1.0) / 120.0) / 1.5))
    app.rect(8, 50, 190, 10, color=cp0.DIM)
    if int(190 * lvl) >= 1:
        app.rect(8, 50, int(190 * lvl), 10, fill=cp0.GOOD if st["on"] else cp0.ACCENT)
    tone = "tone %d Hz" % st["pitch"] if st["pitch"] else "no tone"
    app.text(8, 48, tone, size=12, color=cp0.WHITE if st["pitch"] else cp0.DIM,
             align="right", width=W - 16)
    note = st["err"] or ("no audio · check the dongle" if st["silent"] else "decoded:")
    app.text(8, 66, note, size=12, color=cp0.MID)
    for i, ln in enumerate(app.wrap(st["text"] or "—", W - 16, 16)[-3:]):
        app.text(8, 82 + i * 20, ln, size=16, bold=True, color=cp0.WHITE)
    app.hint("arrows tune · b band · t mhz · esc back")
    app.show()


# ---------------------------------------------------------------- tones
def draw_tones(app, tn, st):
    app.clear()
    radio = tn.source == "radio"
    dead = bool(st["err"]) and (not radio or tn.player is None)
    if dead:                                       # no mic / no dongle / busy / no numpy
        app.title("morse · tones", right="no sdr" if radio else "no mic")
        app.text(8, 30, "can't use the %s" % ("radio" if radio else "microphone"),
                 size=15, color=cp0.WARN)
        for i, ln in enumerate(app.wrap(st["err"], W - 16, 13)[:3]):
            app.text(8, 54 + i * 17, ln, size=13, color=cp0.MID)
        app.hint("s %s instead · ? help · esc back" % ("mic" if radio else "radio"))
        app.show()
        return
    app.title("morse · tones", right="sample" if tn.fake else "on air" if radio else "mic")
    if radio:
        p = tn.player
        app.text(8, 26, "%s %s" % (p.label(), p.band["unit"]), size=14, bold=True)
        app.text(8, 28, p.band["label"], size=12, color=cp0.MID, align="right", width=W - 16)
    else:
        app.text(8, 26, "microphone", size=14, bold=True)
    # log scale: a quiet room sits at the left; FM hiss on an empty channel
    # reads high, as loud as it sounds
    lvl = max(0.0, min(1.0, math.log10(max(st["level"], 1.0) / 30.0) / 2.7))
    app.rect(8, 47, 190, 8, color=cp0.DIM)
    if int(190 * lvl) >= 1:
        app.rect(8, 47, int(190 * lvl), 8, fill=cp0.GOOD if st["on"] else cp0.ACCENT)
    note = st["err"] or ("no audio · check the dongle" if st["silent"] else
                         "tone" if st["on"] else "listening")
    app.text(8, 43, note, size=12, color=cp0.WHITE if st["on"] else cp0.MID,
             align="right", width=W - 16)
    digits = st["digits"]
    while digits and app.text_width(digits, 26, True) > W - 16:
        digits = "…" + digits[2:]
    if digits:
        app.text(8, 58, digits, size=26, bold=True)
    else:
        app.text(8, 65, "no tones yet", size=14, color=cp0.DIM)
    for i, (clock, seq) in enumerate(reversed(st["history"][-3:])):
        app.text(8, 94 + i * 16, clock, size=13, color=cp0.MID)
        app.text(76, 94 + i * 16, trunc(seq, 28), size=13, color=cp0.WHITE)
    app.hint("arrows tune · b band · t mhz · s mic · esc" if radio
             else "s radio · del clear · ? help · esc back")
    app.show()


def open_tones(source):
    """Start one touch-tone source. Only one exists at a time (see main)."""
    tn = T.RadioTones() if source == "radio" else T.MicTones()
    tn.start()                                     # sets .err instead of raising
    return tn


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("morse", fps=12, letter_arrows=False)
    wpm = M.setting_wpm()
    screen, sel = "menu", 0
    buf, code, play_th = "", "", None
    k_code, k_text, k_last = "", "", 0.0
    mic, sample_decoded = None, M.decode_from_durations(M.sample_durations(wpm), M.unit_ms(wpm))
    radio, retune_due = None, None
    tones = None
    LETTER_GAP, WORD_GAP = 0.6, 1.4

    def start_play():
        nonlocal play_th
        if not buf.strip():
            return
        if play_th is not None and play_th.is_alive():   # one playback at a time
            return
        play_th = threading.Thread(target=M.play_text, args=(buf, wpm), daemon=True)
        play_th.start()

    try:
        while app.running:
            app.esc_quits = (screen == "menu")
            if retune_due is not None and time.time() >= retune_due:
                retune_due = None                  # tuning keys went quiet: restart audio
                for rx in (radio, tones):
                    if rx and rx.player:
                        rx.player.retune()
            playing = bool(play_th and play_th.is_alive())
            raw = screen == "play"
            for k in app.keys(0.08, raw=raw):
                if k.name in ("?", "help"):
                    app.esc_quits = False
                    app.message(ABOUT, title="morse  about", keys=KEYS[screen])
                    continue
                if screen == "menu":
                    if k.name in ("up",):
                        sel = (sel - 1) % len(MODES)
                    elif k.name in ("down",):
                        sel = (sel + 1) % len(MODES)
                    elif k.name == "enter":
                        screen = ["play", "key", "decode", "radio", "tones"][sel]
                        if screen == "tones":
                            tones = open_tones("mic")
                        if screen == "radio":
                            radio = M.RadioDecoder(wpm)
                            radio.start()          # claims the dongle, or sets .err
                        if screen == "key":
                            k_code, k_text, k_last = "", "", time.time()
                        if screen == "decode":
                            mic = M.MicDecoder(wpm)
                            mic.start()
                    elif k.name == "esc":
                        app.quit()
                elif screen == "play":
                    if k.name == "enter":
                        start_play()
                    elif k.name in ("del", "backspace"):
                        buf = buf[:-1]
                    elif k.name == "esc":
                        screen = "menu"
                    elif k.ch and k.ch.isprintable() and len(k.ch) == 1:
                        buf += k.ch
                elif screen == "key":
                    now = time.time()
                    if k.name in ("k", "l"):
                        gap = now - k_last
                        if code_due(gap, WORD_GAP) and k_code:
                            k_text = commit(k_text, k_code, word=True)
                            k_code = ""
                        elif gap > LETTER_GAP and k_code:
                            k_text = commit(k_text, k_code)
                            k_code = ""
                        k_code += "." if k.name == "k" else "-"
                        k_last = now
                    elif k.name in ("del", "backspace"):
                        k_code = k_code[:-1]
                    elif k.name == "c":
                        k_code, k_text = "", ""
                    elif k.name == "esc":
                        if k_code:
                            k_text = commit(k_text, k_code)
                        screen, k_code = "menu", ""
                elif screen == "decode":
                    if k.name == "esc":
                        if mic:
                            mic.stop()
                        mic, screen = None, "menu"
                elif screen == "tones":
                    p = tones.player
                    if k.name == "esc":
                        tones.stop()               # mic closed / dongle freed
                        tones, screen, retune_due = None, "menu", None
                    elif k.name == "s":
                        # the old source is fully stopped (radio audio off the
                        # speaker) before the other one opens
                        src = "mic" if tones.source == "radio" else "radio"
                        tones.stop()
                        retune_due = None
                        tones = open_tones(src)
                    elif k.name in ("del", "backspace"):
                        tones.clear()
                    elif p is None:
                        pass
                    elif k.name in TUNE_KEYS:
                        p.tune(*TUNE_KEYS[k.name])
                        retune_due = time.time() + 0.4
                    elif k.name == "b":
                        tones.next_band()
                        retune_due = time.time() + 0.1
                    elif k.name == "t":
                        txt = app.input("frequency in MHz", default="%g" % p.freq)
                        try:
                            tones.tune_to(float(txt or ""))
                            retune_due = time.time() + 0.1
                        except ValueError:
                            pass
                elif screen == "radio":
                    p = radio.player
                    if k.name == "esc":
                        radio.stop()               # stops rtl_fm, frees the dongle
                        radio, screen, retune_due = None, "menu", None
                    elif p is None:
                        pass
                    elif k.name in TUNE_KEYS:
                        p.tune(*TUNE_KEYS[k.name])
                        retune_due = time.time() + 0.4
                    elif k.name == "b":
                        radio.next_band()
                        retune_due = time.time() + 0.1
                    elif k.name == "t":
                        txt = app.input("frequency in MHz", default="%g" % p.freq)
                        try:
                            radio.tune_to(float(txt or ""))
                            retune_due = time.time() + 0.1
                        except ValueError:
                            pass

            if not app.running:
                break
            if screen == "menu":
                draw_menu(app, sel, wpm)
            elif screen == "play":
                draw_play(app, buf, M.encode_text(buf), playing, wpm)
            elif screen == "key":
                # idle auto-flush so a finished letter/word settles on its own
                if k_code and time.time() - k_last > WORD_GAP:
                    k_text = commit(k_text, k_code, word=True)
                    k_code = ""
                elif k_code and time.time() - k_last > LETTER_GAP:
                    k_text = commit(k_text, k_code)
                    k_code = ""
                draw_key(app, k_code, k_text, False)
            elif screen == "radio":
                draw_radio(app, radio, radio.status())
            elif screen == "tones":
                draw_tones(app, tones, tones.status())
            else:
                draw_decode(app, mic.status() if mic else None, sample_decoded)
    finally:
        if mic:
            mic.stop()
        if radio:
            radio.stop()
        if tones:
            tones.stop()


def code_due(gap, word_gap):
    return gap > word_gap


def commit(text, code, word=False):
    ch = M.FROM_CODE.get(code, "?")
    out = text + ch
    if word:
        out += " "
    return out


if __name__ == "__main__":
    main()
