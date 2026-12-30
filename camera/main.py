#!/usr/bin/env python3
"""camera: a full-screen viewfinder for the CardputerZero's IMX219 camera.

Meant to feel like a DS or Game Boy Camera. The live frame fills the screen in
colour. On top sit a white rule-of-thirds grid and a thin strip at the bottom,
which hides 2.5 s after the last key press (any key brings it back). Shots are
saved to ~/Pictures as cam-YYYYMMDD-HHMMSS.jpg.

  space  photo (self-timer runs first if set; hold it down to record video too)
  v      start / stop a video
  l      next look (shift+l: previous)   1-9 jump to a look
  e      exposure and colour controls (see below)
  k      lock what auto chose (shutter, iso, white balance)
  a      everything back to auto         m mute the shutter and beeps
  g      rule-of-thirds grid   t self-timer (off / 3s / 5s / 10s)
  h      histogram             r auto-rotate photos upright
  ?      help                  esc quit

Controls (e): a small strip over the bottom of the frame. left/right picks a
control, up/down changes it, del puts that one back to auto, tab cycles three
pages: main (ev, shutter, iso, wb), more (metering, ae mode, flicker, brightness,
contrast, colour, sharpness, denoise, wb red/blue) and look (the current look
and its own options; see Looks below). It closes on e or esc, or by itself after
a few idle seconds. While anything is off auto, a tiny note in the top-right
corner says what. Settings, the look and its options, and the grid persist in
~/.config/cp0/camera.json.

Shutter leaves auto at the stop nearest what auto picked. Past 1/8 s the
viewfinder keeps running at 1/8 s with the gain raised to match, and the still
gets the real shutter (up to the sensor's 5.9 s), with an "exposing" bar.

The IMU gives the camera a sense of up. Hold it in a portrait grip, or upside
down, and the photo still comes out the right way round: the saved still is
rotated to match how you held it (the viewfinder itself never turns). A small
arrow on the edge facing the ground appears whenever the device is off level, so
you can see which way is up at a glance. r turns auto-rotate off (then every shot
saves as plain landscape). Videos are not rotated.

A tap on space takes a photo. v starts and stops a video, and holding space
down records one too (let go to stop). Either way the clip keeps the look you
see (what you see is what it saves) and stops on its own after two minutes.
Clips are ~/Pictures/vid-<date>-<time>.mp4 (silent), beside the photos. The
shutter click and the beeps play through the speaker, so the volume and the Fn
mute key already apply; m mutes them inside the app too. (The space-hold is
device-only: on a computer preview a tap and a hold both just take a photo, so
use v to record there.)

Looks: color (default), mono, noir, gameboy, dither, invert, film, faded, warm,
cool, cross, vignette. l cycles them; most carry a few options (camfx.OPTIONS)
you tweak on the controls' "look" page: the mono family takes tone/tint/grain,
gameboy its shade count, dither its style (ordered or diffusion), shades and dot
size, and each colour look an "amount". Hidden: the strange looks (camfx.STRANGE)
appear once someone presses up/down on the unlabelled dots at the end of the
"more" page; that persists ("strange" in camera.json), and only then does the ?
page list them.

Preview on a computer (no camera, so a generated sample scene is shown):
    tools/cp0-preview apps/camera "wait:1 e up up right up wait:1 esc l space wait:2"
"""
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0cam
import camera as C
import orient

W, H = cp0.W, cp0.H

CHROME_SECS = 2.5                               # strip hides this long after a key
PANEL_SECS = 6.0                                # controls close this long after a key
BAR_H = 26                                      # bottom strip height
PANEL_H = 44                                    # controls strip height
TIMERS = [0, 3, 5, 10]                          # self-timer options (seconds)
HOLD_SECS = 0.35                                # hold space this long -> record video
VIDEO_MAX_SECS = 120                            # auto-stop a clip here (go easy on the card)
LOOK_KEYS = {str(i + 1): name for i, name in enumerate(C.LOOKS[:9])}   # 1..9 -> look
SECRET = "~"                                    # the unlabelled last item on the "more" page
LOOKSEL = "@"                                    # the look picker, first item on the "look" page
WB_SHORT = {"incandescent": "incand", "fluorescent": "fluor"}


# ---------------------------------------------------------------- overlays
def _grid(app):
    """Rule-of-thirds overlay, 1 px white."""
    for i in (1, 2):
        x = W * i // 3
        y = H * i // 3
        app.line(x, 0, x, H - 1, cp0.WHITE)
        app.line(0, y, W - 1, y, cp0.WHITE)


def _strip(app, cam, timer, grid, shots, flash, sound):
    """Bottom strip: status line, key hints below it."""
    y0 = H - BAR_H
    app.rect(0, y0, W, BAR_H, fill=cp0.BLACK)
    app.rect(0, y0, W, BAR_H, color=cp0.DIM)
    if flash and time.time() - flash[1] < 1.6:
        status = flash[0]
    else:
        status = "%s · timer %s · grid %s · %d shot%s%s" % (
            cam.look,
            "off" if timer == 0 else "%ds" % timer,
            "on" if grid else "off",
            shots, "" if shots == 1 else "s",
            "" if sound else " · muted")
    app.text(5, y0 + 3, status, size=11, color=cp0.WHITE)
    app.text(5, y0 + 13, "space photo · v video · l look · e exposure · ? help",
             size=9, color=cp0.DIM)




def manual_note(s):
    """Short text naming whatever is off auto ("" when all auto)."""
    bits = []
    if s["ev"]:
        bits.append(C.fmt_ev(s["ev"]) + " ev")
    if s["shutter"]:
        bits.append(C.fmt_shutter(s["shutter"]))
    if s["iso"]:
        bits.append("iso %d" % s["iso"])
    if s["wb"] != "auto":
        bits.append(WB_SHORT.get(s["wb"], s["wb"]))
    if not C.is_auto(s, C.MORE):
        bits.append("+")
    return " ".join(bits)


def _note(app, cam):
    """The tiny top-right reminder that the camera isn't on full auto, or that
    the real camera isn't delivering (the frame is black then, not a sample)."""
    bad = cam.failed
    if bad:
        bad = bad[:48]
        tw = app.text_width(bad, 11)
        app.rect(0, 0, W, 15, fill=cp0.BLACK)
        app.text(max(2, (W - tw) // 2), 1, bad, size=11, color=cp0.WHITE)
        return
    t = manual_note(cam.settings)
    if not t:
        return
    tw = app.text_width(t, 11)
    app.rect(W - tw - 8, 0, tw + 8, 15, fill=cp0.BLACK)
    app.text(W - tw - 4, 1, t, size=11, color=cp0.WHITE)


MARK_H = 7                                      # down-marker depth from the edge
MARK_HALF = 7                                   # ... and half its base width


def _down_marker(app, orientation):
    """A small arrow on the screen edge that faces the ground, so you can see
    which way is up (the top of the saved photo) at a glance. Only shown once the
    device is turned off native landscape, so normal shooting stays uncluttered;
    at 180 it sits at the top, confirming an upside-down hold."""
    edge = orient.down_edge(orientation)
    h, half = MARK_H, MARK_HALF
    if edge in ("bottom", "top"):               # vertical arrow, centred on x
        cx = W // 2
        app.rect(cx - half - 1, (H - h - 1) if edge == "bottom" else 0,
                 2 * half + 3, h + 1, fill=cp0.BLACK)
        for i in range(h):
            hi = int(round(half * i / float(h - 1)))     # tip at the edge, base inward
            y = (H - 1 - i) if edge == "bottom" else i
            app.line(cx - hi, y, cx + hi, y, cp0.WHITE)
    else:                                       # horizontal arrow, centred on y
        cy = H // 2
        app.rect((W - h - 1) if edge == "right" else 0, cy - half - 1,
                 h + 1, 2 * half + 3, fill=cp0.BLACK)
        for i in range(h):
            hi = int(round(half * i / float(h - 1)))
            x = (W - 1 - i) if edge == "right" else i
            app.line(x, cy - hi, x, cy + hi, cp0.WHITE)


def _histogram(app, img):
    """Luma histogram, top-left: 64 bins on a black plate."""
    if img is None:
        return
    hist = img.convert("L").histogram()
    bins = [sum(hist[i:i + 4]) for i in range(0, 256, 4)]
    top = max(bins) or 1
    x0, y0, bw, bh = 4, 4, 66, 34
    app.rect(x0 - 1, y0 - 1, bw + 2, bh + 2, fill=cp0.BLACK)
    app.rect(x0 - 1, y0 - 1, bw + 2, bh + 2, color=cp0.DIM)
    for i, v in enumerate(bins):
        hgt = int(round(bh * math.sqrt(v / float(top))))   # sqrt so the tails show
        if hgt:
            app.line(x0 + 1 + i, y0 + bh - 1, x0 + 1 + i, y0 + bh - hgt, cp0.WHITE)


def _countdown(app, countdown):
    """Big self-timer number, centred, on a black plate."""
    n = max(1, int(math.ceil(countdown)))
    bw, bh = 56, 64
    bx, by = W // 2 - bw // 2, H // 2 - bh // 2 - 6
    app.rect(bx, by, bw, bh, fill=cp0.BLACK)
    app.rect(bx, by, bw, bh, color=cp0.WHITE)
    app.text(bx, by + 8, str(n), size=46, bold=True, align="center", width=bw)


def _exposing(app, started, expected):
    """A long exposure is running: say so, with a bar."""
    el = time.time() - started
    bw, bh = 180, 40
    bx, by = W // 2 - bw // 2, H // 2 - bh // 2
    app.rect(bx, by, bw, bh, fill=cp0.BLACK)
    app.rect(bx, by, bw, bh, color=cp0.WHITE)
    app.text(bx, by + 5, "exposing %s  %.1fs" % (C.fmt_shutter(expected), el), size=13,
             align="center", width=bw)
    frac = max(0.0, min(1.0, el / max(0.1, expected)))
    app.rect(bx + 10, by + 26, bw - 20, 6, color=cp0.DIM)
    if int((bw - 20) * frac) > 1:
        app.rect(bx + 10, by + 26, int((bw - 20) * frac), 6, fill=cp0.WHITE)


# ---------------------------------------------------------------- controls panel
def value_of(cam, key):
    """(text, is_auto) for one control cell."""
    s = cam.settings
    ch = cam.chosen()
    if key == "ev":
        return C.fmt_ev(s["ev"]), s["ev"] == 0
    if key == "shutter":
        if s["shutter"]:
            return C.fmt_shutter(s["shutter"]), False
        return "auto " + C.fmt_shutter(ch["shutter"]) if ch["shutter"] else "auto", True
    if key == "iso":
        if s["iso"]:
            return str(s["iso"]), False
        return ("auto %d" % ch["iso"]) if ch["iso"] else "auto", True
    if key == "wb":
        if s["wb"] == "auto":
            return ("auto %dK" % ch["kelvin"]) if ch["kelvin"] else "auto", True
        return WB_SHORT.get(s["wb"], s["wb"]), False
    if key in ("red", "blue"):
        if s["wb"] == "custom" and s[key]:
            return "%.2f" % s[key], False
        g = cam.limits.get("gains", (0, 0))[0 if key == "red" else 1]
        return ("auto %.2f" % g) if g else "auto", True
    if key == SECRET:
        return (cam.look if cam.look in C.STRANGE else ""), True
    if key == LOOKSEL:
        return cam.look, False
    if key not in C.DEFAULTS:                        # a look option (tone/tint/grain/shades/amount/...)
        val = cam.opt_value(key)
        default = next((d for n, _c, d in cam.options() if n == key), None)
        txt = ("%d%%" % round(float(val) * 100)) if isinstance(val, float) else str(val)
        return txt, (val == default)
    v = s[key]
    if isinstance(v, float):
        txt = ("%+.1f" % v) if key == "brightness" else ("%.1f" % v)
    else:
        txt = str(v)
    return txt, v == C.DEFAULTS[key]


def page_items(page, cam):
    if page == "look":
        return [LOOKSEL] + [name for name, _choices, _default in cam.options()]
    return list(C.MAIN) if page == "main" else list(C.MORE) + [SECRET]


def _dots(app, x, y, color):
    """Three small dots climbing to the right: the unlabelled item."""
    for i in range(3):
        app.rect(x + i * 4, y - i * 3, 2, 2, fill=color)


def _panel(app, cam, page, sel):
    items = page_items(page, cam)
    y0 = H - PANEL_H
    app.rect(0, y0, W, PANEL_H, fill=cp0.BLACK)
    app.rect(0, y0, W, PANEL_H, color=cp0.DIM)
    ncell = 4
    cw = (W - 8) // ncell
    first = max(0, min(sel - 1, len(items) - ncell)) if len(items) > ncell else 0
    for j, key in enumerate(items[first:first + ncell]):
        i = first + j
        x = 4 + j * cw
        on = i == sel
        if key == SECRET:
            _dots(app, x + 8, y0 + 22, cp0.MID if on else cp0.DIM)
            txt, _ = value_of(cam, key)
            if txt:
                app.text(x + 24, y0 + 13, txt, size=11, color=cp0.DIM)
        else:
            label = "look" if key == LOOKSEL else C.LABELS.get(key, key)
            app.text(x + 4, y0 + 2, label, size=11, color=cp0.WHITE if on else cp0.DIM)
            txt, auto = value_of(cam, key)
            size = 13 if app.text_width(txt, 13, True) <= cw - 8 else 11
            app.text(x + 4, y0 + 14, txt, size=size, bold=on,
                     color=(cp0.WHITE if not auto or on else cp0.MID))
        if on:
            app.rect(x, y0 + 1, cw - 2, 29, color=cp0.WHITE)
    more = "tab " + {"main": "more", "more": "look", "look": "main"}[page]
    if len(items) > ncell:
        more = "%s · %d/%d" % (more, sel + 1, len(items))
    reset = "del default" if page == "look" else "del auto"
    app.text(5, y0 + 31, "left/right pick · up/down set · %s · %s" % (reset, more),
             size=9, color=cp0.DIM)


# ---------------------------------------------------------------- frame
def draw(app, cam, ui):
    app.clear()
    try:
        app.image(cam.preview(), 0, 0)          # live frame fills the screen
    except Exception:  # noqa: BLE001  a bad frame must not kill the UI
        app.rect(0, 0, W, H, fill=cp0.BLACK)
    if ui["grid"]:
        _grid(app)
    if ui["hist"]:
        _histogram(app, cam._last)
    if cam.autorotate and cam.orientation:      # device turned: show where down is
        _down_marker(app, cam.orientation)
    if ui["rec"] is not None:                   # recording: own, uncluttered overlay
        cp0cam.rec_overlay(app, ui["rec"], "let go to stop")
        return
    _note(app, cam)
    if ui["countdown"] is not None:
        _countdown(app, ui["countdown"])
    snap = cam.snapping
    if snap and snap[1] >= 0.5:
        _exposing(app, snap[0], cam.settings["shutter"] or snap[1])
    if ui["panel"]:
        _panel(app, cam, ui["panel"], ui["sel"][ui["panel"]])
    elif ui["chrome"]:
        flash = ui["flash"]
        if snap:
            flash = ("taking the photo...", time.time())
        _strip(app, cam, TIMERS[ui["timer"]], ui["grid"], ui["shots"], flash, ui["sound"])


def about(app, cam):
    looks = ("The looks: color (the default), mono, noir, gameboy, dither, invert, "
             "film, faded, warm, cool, cross, vignette. l cycles them. Most have a "
             "few options you tweak on the controls' \"look\" page (e, then tab to "
             "look): the black-and-white looks take tone, tint and grain; gameboy a "
             "shade count; dither its style, shades and dot size; each colour look "
             "an amount.")
    if cam.strange:
        looks += ("\n\nThe strange ones (also under the dots at the end of the more page):\n"
                  + "\n".join("  %-8s %s" % (n, C.LOOK_DESC[n]) for n in C.STRANGE))
    app.message(
        "The live frame fills the screen. The strip at the bottom hides a few "
        "seconds after your last key; any key brings it back.\n\n"
        "e opens the controls. The main page has ev (exposure compensation), "
        "shutter, iso and white balance; tab gives the rest. A value in grey with "
        "\"auto\" is what the camera chose by itself. Shutter and iso are separate: "
        "set only the shutter and iso stays auto (shutter priority), or the other "
        "way round. ev works while either is auto.\n\n"
        "Shutters longer than 1/8 s: the viewfinder stays at 1/8 s and brightens "
        "itself to match, and the photo gets the real shutter, up to about 6 s. "
        "Keep the camera still.\n\n"
        "When something is off auto, a small note sits in the top-right corner. "
        "Everything is remembered between runs.\n\n"
        "Hold space to record video instead of a photo: the clip keeps the look "
        "you see, has no sound, and stops when you let go (or after two minutes). "
        "m mutes the shutter and the beeps; the device volume and Fn mute apply "
        "anyway.\n\n"
        "The camera knows which way is up from the built-in motion sensor, so a "
        "photo held in a portrait grip or upside down still saves the right way "
        "round. A little arrow marks the edge facing the ground whenever you tilt "
        "off level. r turns this off (every shot then saves as plain landscape); "
        "videos are never rotated.\n\n"
        + looks + "\n\n"
        "Photos are saved to ~/Pictures as cam-<date>-<time>.jpg, videos as "
        "vid-<date>-<time>.mp4.",
        title="camera  help",
        keys=[("space", "photo (hold to record video)"), ("v", "start / stop a video"),
              ("l", "next look (shift: previous)"), ("1-9", "jump to a look"),
              ("e", "controls: exposure, colour, look"), ("k", "lock what auto chose"),
              ("a", "everything back to auto"), ("m", "mute the shutter and beeps"),
              ("g", "grid on or off"), ("t", "self-timer: off / 3 / 5 / 10s"),
              ("h", "histogram"), ("r", "auto-rotate photos upright"),
              ("left/right", "controls: pick one"), ("up/down", "controls: change it"),
              ("del", "controls: back to auto / default"), ("tab", "controls: main / more / look page")])


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("camera", fps=12)
    app.esc_quits = False                         # esc closes the controls first
    app.busy("starting the camera...")
    cfg = C.load_config()
    cam = C.Camera(preview_size=(W, H), look=cfg["look"], settings=cfg["settings"])
    cam.strange = cfg["strange"]
    cam.look_opts = cfg["look_opts"]
    cam.autorotate = cfg["autorotate"]
    cam.start()
    ui = {"grid": cfg["grid"], "timer": 0, "shots": 0, "flash": None, "hist": False,
          "panel": None, "sel": {"main": 0, "more": 0, "look": 0}, "countdown": None, "chrome": True,
          "sound": cfg["sound"], "rec": None}
    cd_end = None                                 # self-timer deadline (or None)
    cd_beep = None                                # last whole second we beeped on
    last_key = time.time()
    intro_until = time.time() + 6.0               # hold the key legend up a bit at start
    job = None                                    # background still capture
    rec = None                                    # VideoWriter while recording, else None
    gest = cp0cam.VideoGesture(HOLD_SECS, VIDEO_MAX_SECS)   # tap=photo, hold/v=video

    def save():
        cfg.update(settings=cam.settings, look=cam.look, strange=cam.strange,
                   look_opts=cam.look_opts, grid=ui["grid"], sound=ui["sound"],
                   autorotate=cam.autorotate)
        try:
            C.save_config(cfg)
        except OSError:
            pass

    def flash(text):
        ui["flash"] = (text, time.time())

    def shoot():
        nonlocal job
        if ui["sound"]:
            cp0cam.shutter()
        job = app.background(cam.snap)

    def start_recording():
        nonlocal rec
        if rec is not None:
            return
        if cam.failed:
            flash("no camera")
            return
        w = cp0cam.VideoWriter(C.next_video_path(), (W, H), fps=app.fps).start()
        if w.error:
            flash("video: " + w.error)
            return
        rec = w
        if ui["sound"]:
            cp0cam.rec_start()

    def end_rec():
        nonlocal rec, last_key
        if rec is None:
            return
        dur = rec.seconds
        path = rec.stop()
        if ui["sound"]:
            cp0cam.rec_stop()
        if rec.error:
            flash("video failed: " + rec.error)
        else:
            flash("saved %s · %s" % (os.path.basename(path), cp0cam.fmt_dur(dur)))
        rec = None
        last_key = time.time()

    def secret(d):
        """The dots: first press finds the strange looks; then up/down walks them."""
        if not cam.strange:
            cam.strange = True
            cam.set_look(C.STRANGE[0])
        elif cam.look in C.STRANGE:
            i = C.STRANGE.index(cam.look)
            cam.set_look(C.STRANGE[(i + d) % len(C.STRANGE)])
        else:
            cam.set_look(C.STRANGE[0 if d > 0 else -1])
        save()

    while app.running:
        for k in app.keys(1.0 / app.fps):
            n = k.name
            last_key = time.time()
            if job is not None:                   # taking a photo: keys wait
                continue
            panel = ui["panel"]
            if n == "esc":
                if panel:
                    ui["panel"] = None
                    save()
                else:
                    app.quit()
                continue
            if n in ("?", "help"):
                about(app, cam)
                continue
            if panel:
                items = page_items(panel, cam)
                sel = min(ui["sel"][panel], len(items) - 1)        # the look page's length changes with the look
                ui["sel"][panel] = sel
                key = items[sel]
                if n in ("left", "right"):
                    ui["sel"][panel] = (sel + (1 if n == "right" else -1)) % len(items)
                    continue
                if n in ("up", "down"):
                    d = 1 if n == "up" else -1
                    if panel == "look":
                        cam.cycle_look(d) if key == LOOKSEL else cam.adjust_opt(key, d)
                    elif key == SECRET:
                        secret(d)
                    else:
                        cam.adjust(key, d)
                    continue
                if n == "del":
                    if panel == "look":
                        cam.set_look("color") if key == LOOKSEL else cam.reset_opt(key)
                    elif key != SECRET:
                        cam.set_settings(C.reset(cam.settings, key))
                    continue
                if n == "tab":
                    ui["panel"] = {"main": "more", "more": "look"}.get(panel, "main")
                    continue
                if n == "e":
                    ui["panel"] = None
                    save()
                    continue
            if n == "e":
                ui["panel"] = "main"
            elif n == "a":
                cam.set_settings(C.reset(cam.settings))
                save()
                flash("all auto")
            elif n == "k":
                cam.lock()
                save()
                flash("locked " + manual_note(cam.settings))
            elif n == "l":
                cam.cycle_look(-1 if k.shift else 1)
                save()
            elif n in LOOK_KEYS:
                cam.set_look(LOOK_KEYS[n])
                save()
            elif n == "g":
                ui["grid"] = not ui["grid"]
                save()
            elif n == "t":
                ui["timer"] = (ui["timer"] + 1) % len(TIMERS)
            elif n == "h":
                ui["hist"] = not ui["hist"]
            elif n == "r":
                cam.autorotate = not cam.autorotate
                save()
                flash("auto-rotate on" if cam.autorotate else "auto-rotate off")
            elif n == "m":
                ui["sound"] = not ui["sound"]
                save()
                flash("sound on" if ui["sound"] else "muted")
                if ui["sound"]:
                    cp0cam.rec_start()            # a soft blip so you know it's on
            elif n == "v":
                gest.toggle()                     # v: start / stop a video
            elif n == "space":
                if TIMERS[ui["timer"]] > 0 and cd_end is None:
                    cd_end = time.time() + TIMERS[ui["timer"]]
                    cd_beep = None
                elif cd_end is None and rec is None:
                    gest.shutter()                # tap = photo, hold = video (decided below)

        if job is not None and job.get("done"):
            if job.get("error"):
                flash("photo failed: %s" % job["error"])
            else:
                ui["shots"] += 1
                m = cam.still_meta or {}
                got = ""
                if m.get("ExposureTime"):
                    got = " · %s iso %d" % (C.fmt_shutter(m["ExposureTime"] / 1e6),
                                            round(m.get("AnalogueGain", 1) * m.get("DigitalGain", 1) * 100))
                flash("saved " + os.path.basename(job["result"]) + got)
            last_key = time.time()
            job = None

        # The shared capture gesture decides tap-photo vs hold/toggle-video.
        # app.held() is always False headless, so a preview tap still takes a photo.
        if job is None:
            act = gest.poll(app.held("space"), rec is not None,
                            rec.seconds if rec is not None else 0.0)
            if act == "photo":
                shoot()
            elif act == "start":
                start_recording()
            elif act == "stop":
                end_rec()
        if rec is not None:
            rec.add(cam._last)                     # record what the viewfinder shows
            last_key = time.time()                 # keep the screen awake while recording

        ui["countdown"] = None
        if cd_end is not None:
            remaining = cd_end - time.time()
            if remaining <= 0:
                cd_end = None
                shoot()
            else:
                ui["countdown"] = remaining
                sec = int(math.ceil(remaining))
                if sec != cd_beep:
                    if ui["sound"]:
                        cp0.tone(1000, 30)
                    cd_beep = sec

        ui["rec"] = rec.seconds if rec is not None else None
        idle = time.time() - last_key
        if ui["panel"] and idle > PANEL_SECS and job is None:
            ui["panel"] = None
            save()
        ui["chrome"] = (idle < CHROME_SECS or time.time() < intro_until
                        or ui["countdown"] is not None or job is not None)
        draw(app, cam, ui)
        app.show()

    if rec is not None:                            # quit while recording: finish the clip
        app.busy("saving the video...")
        end_rec()
    if job is not None:                            # quit mid-exposure: let the photo finish
        app.busy("saving the photo...")
        end = time.time() + cam.snap_seconds() + 5
        while not job.get("done") and time.time() < end:
            time.sleep(0.1)
    save()
    cam.close()


if __name__ == "__main__":
    main()
