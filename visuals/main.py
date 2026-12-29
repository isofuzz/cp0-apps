#!/usr/bin/env python3
"""screen: drive the Cardputer's HDMI output -- a creative-coding / VJ canvas.

Plug a monitor or TV into HDMI. The little Cardputer screen stays your control
surface (and shows a live thumbnail of what the big screen is painting); the
HDMI panel is the canvas. Pick a pattern and palette, choose what drives it (a
built-in beat, the microphone, or how you tilt the device), and go.

The two displays are independent (HDMI is the vc4 GPU, the LCD is a separate SPI
panel Gh0st owns), so this never disturbs the shell. With no monitor plugged it
still runs -- you just watch the thumbnail on the LCD.

Keys:  < > pattern   ^ v palette   m source   s speed   space pause   esc stop
       (arrows are z/c and f/x on the Cardputer)

Headless preview:  cp0-app test visuals wait:2 c c wait:1 esc
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PIL import Image

import cp0
import cp0hdmi
import patterns
import reactive
import photos

W, H = cp0.W, cp0.H

# ---- knobs (change these freely) ------------------------------------------
RENDER_SIZE = (1280, 720)   # internal render resolution; scaled to the panel
FPS = 30                    # HDMI frame cap
SPEEDS = [0.5, 1.0, 2.0]    # time multiplier, cycled with 's'
# ---------------------------------------------------------------------------

ABOUT = ("Turn the Cardputer's HDMI output into a creative canvas. Plug in a monitor or TV; "
         "the little screen is your controller and a live preview, the big screen is the canvas. "
         "Patterns react to a built-in beat, the microphone, or tilting the device. The HDMI "
         "panel is a separate display from the shell's screen, so this never disturbs Gh0st. "
         "No monitor? It still runs and you watch the thumbnail here. Patterns and palettes live "
         "in patterns.py; add your own.")

SOURCE_LABEL = {"beat": "beat", "audio": "mic", "tilt": "tilt"}


class Screen:
    def __init__(self, app):
        self.app = app
        self.pat_i = 0
        self.pal_i = 0
        self.speed_i = 1
        self.mode = "beat"
        self.paused = False
        self.view = "vj"          # "vj" (patterns) or "photos" (slideshow)
        self.canvas = cp0hdmi.Canvas(size=RENDER_SIZE)
        self.react = reactive.Reactive(self.mode)
        self.slideshow = photos.Slideshow()
        self.photo_n = 0
        self.t = 0.0
        self.level = 0.0

    # ---- state helpers ----
    @property
    def pattern_name(self):
        return patterns.PATTERN_NAMES[self.pat_i]

    @property
    def palette_name(self):
        return patterns.PALETTE_ORDER[self.pal_i]

    @property
    def speed(self):
        return SPEEDS[self.speed_i]

    def cycle(self, attr, order, step):
        i = (getattr(self, attr) + step) % len(order)
        setattr(self, attr, i)

    def handle(self, k, now):
        n = k.name
        if n == "p" or k.ch == "p":                 # toggle slideshow / VJ
            self.view = "photos" if self.view == "vj" else "vj"
            if self.view == "photos":
                self.slideshow.rescan()
            return True
        if n in ("esc", "del"):
            return False
        if self.view == "photos":
            if n in ("left", "z"):
                self.slideshow.advance(-1, now)
            elif n in ("right", "c"):
                self.slideshow.advance(+1, now)
            return True
        # VJ view
        if n in ("left", "z"):
            self.cycle("pat_i", patterns.PATTERN_NAMES, -1)
        elif n in ("right", "c"):
            self.cycle("pat_i", patterns.PATTERN_NAMES, +1)
        elif n in ("up", "f"):
            self.cycle("pal_i", patterns.PALETTE_ORDER, +1)
        elif n in ("down", "x"):
            self.cycle("pal_i", patterns.PALETTE_ORDER, -1)
        elif n == "m" or k.ch == "m":
            i = (reactive.MODES.index(self.mode) + 1) % len(reactive.MODES)
            self.mode = reactive.MODES[i]
            self.react.set_mode(self.mode)
        elif n == "s" or k.ch == "s":
            self.speed_i = (self.speed_i + 1) % len(SPEEDS)
        elif n == "space":
            self.paused = not self.paused
        return True

    # ---- drawing the LCD controller ----
    def draw_lcd(self, live):
        app = self.app
        # live thumbnail of the HDMI frame as the background
        try:
            import pygame
            thumb = pygame.transform.smoothscale(self.canvas.surface, (W, H))
            app.img.paste(Image.frombytes("RGB", (W, H), pygame.image.tostring(thumb, "RGB")), (0, 0))
        except Exception:  # noqa: BLE001
            app.clear()
        # top strip: name + HDMI state
        app.rect(0, 0, W, 20, color=(0, 0, 0), fill=(0, 0, 0))
        app.text(6, 3, "hdmi", size=14, color=cp0.WHITE, bold=True)
        if live:
            app.text(W - 6, 3, "HDMI live", size=12, color=cp0.GOOD, align="right")
        else:
            app.text(W - 6, 3, "no monitor", size=12, color=cp0.DIM, align="right")
        # bottom panel: status + hints (differs by view)
        app.rect(0, H - 44, W, 44, color=(0, 0, 0), fill=(0, 0, 0))
        if self.view == "photos":
            total = self.slideshow.count
            status = "photos  %d/%d" % (self.photo_n, total) if total else "photos  (none in ~/Pictures)"
            app.text(6, H - 42, status, size=13, color=cp0.ACCENT)
            app.text(6, H - 17, "< > photo  p back to VJ  esc", size=11, color=cp0.MID)
        else:
            status = "%s  %s  %s  %.1fx%s" % (self.pattern_name, self.palette_name,
                                              SOURCE_LABEL[self.mode], self.speed,
                                              "  paused" if self.paused else "")
            app.text(6, H - 42, status, size=13, color=cp0.ACCENT)
            bw = int((W - 12) * max(0.0, min(1.0, self.level)))
            app.rect(6, H - 26, W - 12, 6, color=cp0.DIM)
            app.rect(6, H - 26, bw, 6, color=cp0.GOOD, fill=cp0.GOOD)
            app.text(6, H - 17, "< > pattern  ^v palette  m src  s speed  p photos  esc", size=11, color=cp0.MID)
        app.show()

    # ---- main loop ----
    def run(self):
        app = self.app
        app.esc_quits = False
        self.react.start()
        budget = 1.0 / FPS
        t0 = time.time()
        last_lcd = 0.0
        headless = os.environ.get("CP0_HEADLESS") == "1"
        try:
            while app.running:
                fstart = time.time()
                now = time.time()
                if self.view == "photos":
                    self.photo_n = self.slideshow.draw(self.canvas.surface, now)
                else:
                    self.level, tilt = self.react.sample()
                    if not self.paused:
                        self.t = (now - t0) * self.speed
                    ctx = patterns.Ctx(self.canvas.width, self.canvas.height, self.t,
                                       self.level, tilt, patterns.PALETTES[self.palette_name])
                    patterns.by_name(self.pattern_name)(self.canvas.surface, ctx)
                live = self.canvas.present()
                if now - last_lcd > 0.15:
                    self.draw_lcd(live)
                    last_lcd = now
                remain = budget - (time.time() - fstart)
                for k in app.keys(max(0.0, remain)):
                    if not self.handle(k, now):
                        return
                if headless and now - t0 > 8:    # safety: never spin forever headless
                    return
        finally:
            self.react.close()
            self.canvas.close()


def main():
    app = cp0.App("visuals")
    if "--about" in sys.argv:
        app.message(ABOUT, title="hdmi")
        return 0
    Screen(app).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
