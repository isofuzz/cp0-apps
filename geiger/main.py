#!/usr/bin/env python3
"""geiger: a Geiger-counter dashboard for the CardputerZero.

Reads a glass GM tube (M4011 / J305) on the MTools Geiger cap: each ionising
event is one pulse on EXT pin 5 (BCM GPIO22). The app counts pulses over a 60 s
window to show CPM, estimates the dose in uSv/h with a per-tube factor, plots a
live CPM sparkline, and -- the headline -- shows a big colour-coded status word
(low / normal / elevated / high / very high) so you know at a glance if it's hot.
An optional click sounds once per count, at the real (Poisson) count times, so
the clicking RATE itself tells you the level: sparse ticks = low, a dense
crackle = high.

The GPIO reader has not been run on the real module yet: BEST-EFFORT and UNVERIFIED
(see backend.py). Headless (cp0-app test / cp0-preview) the app serves
Poisson-distributed fake background, marked fake. On the device with no counter it
shows "no counter" and no numbers, and an error while reads fail.

Headless preview (no hardware):
    tools/cp0-preview apps/geiger wait:2 t s wait:1 esc
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_SDK = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import cp0
import cp0widgets as w
from backend import Geiger
from audio import Clicker

TICK = 0.05            # 20 Hz: fold in pulses and click per event, near real time
CLICK_CAP = 3          # most clicks fired per tick (bounds a spike's audio)
BANNER_Y, BANNER_H = 118, 32

ABOUT = (
    "geiger reads a glass GM tube (M4011 / J305) on the MTools Geiger cap, one "
    "ionising event per pulse. It counts pulses over a 60s window for CPM, "
    "estimates the dose in uSv/h with a per-tube factor, plots a live CPM "
    "sparkline, and shows a big colour-coded status word (low / normal / "
    "elevated / high / very high) so you know at a glance if it's hot. An optional "
    "click sounds once per count, at the real (Poisson) count times, so the "
    "clicking rate itself tells you the level.\n\n"
    "It also reads a GQ GMC-300/320/500/600 on USB serial or a RadiaCode "
    "101/102/103 (pip package radiacode), found by itself or forced with "
    "GEIGER_SOURCE=gpio|gmc|radiacode in ~/.config/cp0/settings. Those report a "
    "rate, so their clicks are synthesized at that rate; a RadiaCode's dose is "
    "its own, a GMC's is its CPM times the tube factor. Both are untested on "
    "hardware.\n\n"
    "Headless (preview/test) it serves Poisson-distributed fake background, marked "
    "fake. On the device with no counter it says so and shows no numbers; if reads "
    "start failing (or a USB counter goes quiet) it shows an error instead of a reading."
)
KEYS = [("t", "switch tube (M4011/J305)"), ("s", "toggle click sound"),
        ("r", "reset session")]


def _status_right(g):
    if g.source == "gpio":
        return "GM ok" if g.live else "GM err"
    if g.source == "fake":
        return "fake"
    if g.source == "none":
        return "no counter"
    return g.label if g.live else g.label + " err"     # "gmc-320", "radiacode"


def draw(app, g, sound):
    app.clear()
    app.title("geiger", right=_status_right(g))
    # The tube chip only matters where the app turns CPM into a dose itself.
    w.chips(app, [(g.tube, g.source != "radiacode"),
                  (g.source if g.source != "fake" else "gpio", g.source != "fake"),
                  ("fake", g.source == "fake")])
    # hero numbers: CPM big-left, dose big-right ("--" when there's no live reading)
    live = g.live
    w.big_number(app, 8, 40, "%d" % round(g.cpm) if live else "--", unit="cpm", label="count rate")
    w.big_number(app, 176, 40, "%.2f" % g.usv_h if live else "--", unit="uSv/h", label="dose est", size=28)
    # live CPM history over a faint chart-recorder grid + session total
    w.sparkline(app, g.hist, 8, 90, 150, 20, grid=True)
    app.text(8, 104, "cpm", size=11, color=cp0.DIM)
    right = ("total %d" % g.total) if live else (g.acq_error or "no reading")[:34]
    app.text(8, 104, right, size=11, color=cp0.DIM if live else cp0.WARN,
             align="right", width=cp0.W - 16)
    _banner(app, g, sound)
    app.hint("t tube  s %s  r reset  esc quit" % ("click on" if sound else "click off"))


def _banner(app, g, sound):
    """The headline: a big colour-coded status word. On the hot levels it fills a
    full-width bar (black word on colour) so it's impossible to miss; low/normal
    stay calm -- the word in its colour on black."""
    word, color, fill = g.status()
    label = word.upper()
    cy = BANNER_Y + BANNER_H // 2
    if fill:
        app.rect(0, BANNER_Y, cp0.W, BANNER_H, fill=color)
        app.text(10, cy - 11, "!", size=22, color=cp0.BLACK, bold=True)
        app.text(0, cy - 12, label, size=22, color=cp0.BLACK, bold=True,
                 align="center", width=cp0.W)
        app.text(0, cy - 8, "!", size=22, color=cp0.BLACK, bold=True,
                 align="right", width=cp0.W - 10)
    else:
        app.line(0, BANNER_Y, cp0.W, BANNER_Y, cp0.DIM)
        app.text(0, cy - 12, label, size=22, color=color, bold=True,
                 align="center", width=cp0.W)


def main():
    app = cp0.App("geiger", fps=20)
    g = Geiger()
    clicker = Clicker()
    clicker.open()
    sound = cp0.setting("GEIGER_CLICK", "1") != "0"
    last_sample = 0.0
    shown = None
    need_draw = True
    try:
        while app.running:
            for k in app.keys(TICK):
                if k.name == "t":
                    g.cycle_tube(); need_draw = True
                elif k.name == "s":
                    sound = not sound; need_draw = True
                elif k.name == "r":
                    g.reset(); need_draw = True
                elif k.name in ("?", "help"):
                    app.message(ABOUT, title="geiger  about", keys=KEYS)
                    need_draw = True
            now = time.time()
            n = g.tick()
            if n and sound:
                for _ in range(min(n, CLICK_CAP)):
                    clicker.click()              # one crisp tick per count
            if now - last_sample >= 1.0:
                last_sample = now
                g.sample()
            # redraw only when a shown value changes (or a key set need_draw)
            state = (round(g.cpm), g.status()[0], sound, g.live)
            if state != shown:
                shown = state
                need_draw = True
            if need_draw and app.running:
                draw(app, g, sound)
                app.show()
                need_draw = False
    finally:
        clicker.close()
        g.close()


if __name__ == "__main__":
    main()
