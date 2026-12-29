#!/usr/bin/env python3
"""microscope: a bench viewer for a USB microscope (any UVC camera).

For reading chip markings before you clip onto a SOIC-8, checking solder
joints, and following traces. The picture fills the left of the screen; the
panel on the right shows zoom, a focus meter, the scale and measurements.

  space   save a photo (live: full resolution; frozen: the frozen frame) --
          hold it to record video of the magnified view
  v       start / stop a video
  enter   freeze / unfreeze the picture
  i / o   zoom in / out        1  back to 1x
  arrows  pan while zoomed (Fn+f/z/x/c, or bare f/z/x/c)
  m       measure: a caliper with two ends (tab switches end, n fine steps)
  k       calibrate the ruler against a known size (e.g. SOIC pin pitch)
  g       centre crosshair
  s       camera controls (brightness, contrast, ... whatever the camera has)
  r       live resolution      d  choose the camera (when more than one)
  ?       help                 esc  leave a mode / quit

The capture keys match the camera app: tap space for a photo, hold space (or v)
for video. Photos go to ~/Pictures as scope-YYYYMMDD-HHMMSS.jpg, videos as
scope-<date>-<time>.mp4 (the magnified view, no sound). The shutter and record
ticks follow the device volume and the Fn mute key.

Preview without a camera (a sample SOIC-8 close-up stands in):
    tools/cp0-preview apps/microscope "wait:2 i i m wait:1"
"""
import math
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.append(_SDK)                 # fallback until the SDK is installed

import cp0
import cp0cam
import uvc
import scope as S

W, H = cp0.W, cp0.H
BOX = (0, 0, 228, H)                      # picture area
PX = 234                                  # panel x
PW = W - PX - 4                           # panel width
TOAST_S = 2.5
HOLD_SECS = 0.35                          # hold space this long -> record video
VIDEO_MAX_SECS = 120                      # auto-stop a clip here (go easy on the card)

HELP = (
    "A viewer for a USB microscope, or any USB camera.\n\n"
    "Focus: turn the microscope's focus wheel until the focus bar is full. The bar "
    "compares with the sharpest picture you've had in the last few seconds, so "
    "sweep past the sharp point once and come back to it.\n\n"
    "Measure: a caliper with two ends; the bright end is the one that moves. "
    "With a calibration it reads in mm, otherwise in pixels.\n\n"
    "Calibrate: stretch the caliper over something of known size, press "
    "enter and pick the length. Spanning pin 1 to pin 4 of a SOIC (3.81 mm) is "
    "more accurate than one pitch. The scale holds only at the same height and "
    "zoom ring setting, so calibrate again after changing either. It is saved "
    "per camera and resolution.\n\n"
    "Saving: tap space. Live, it takes a full-resolution photo (the view pauses "
    "for a second); frozen, it saves exactly the frozen frame. Hold space, or "
    "press v, to record video of the magnified view (no sound) until you let go "
    "or press v again. Photos go to ~/Pictures as scope-<date>-<time>.jpg, "
    "videos as scope-<date>-<time>.mp4.\n\n"
    "The camera's own controls are brightness, contrast, LED and so on, when "
    "it has them. A smaller live resolution is smoother."
)

KEYS = [("space", "photo (hold to record video)"), ("v", "start / stop a video"),
        ("enter", "freeze / unfreeze"), ("i/o", "zoom in / out"),
        ("1", "back to 1x"), ("arrows", "pan"), ("g", "crosshair"),
        ("m", "measure with the caliper"), ("k", "calibrate the caliper"),
        ("s", "the camera's controls"), ("r", "live resolution"), ("d", "pick a camera")]
CALIPER_KEYS = [("arrows", "move the bright end"), ("tab", "switch ends"),
                ("n", "toggle fine steps"), ("enter", "calibrate (k mode only)"),
                ("i/o", "zoom in / out"), ("esc", "leave the caliper")]


class Caliper:
    """Two points in source pixels; one is active."""

    def __init__(self, view, calibrate=False):
        x0, y0, x1, y1 = view.crop()
        cy, w = (y0 + y1) / 2, x1 - x0
        self.p = [[x0 + w * 0.35, cy], [x0 + w * 0.65, cy]]
        self.active = 1
        self.fine = False
        self.calibrate = calibrate

    def span(self):
        (ax, ay), (bx, by) = self.p
        return ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5

    def move(self, view, dx, dy):
        s = view.fit()[0]                         # screen px per source px
        step = (1.0 if self.fine else 4.0) / s
        pt = self.p[self.active]
        pt[0] = min(max(0.0, pt[0] + dx * step), view.src_w - 1)
        pt[1] = min(max(0.0, pt[1] + dy * step), view.src_h - 1)


class Scope:
    """One open camera: device, modes, live stream, view, calibration."""

    def __init__(self, dev):
        self.dev = dev
        self.key = dev["key"]
        self.fmts = uvc.formats(dev["dev"])
        self.still = uvc.still_mode(self.fmts)
        self.live = self._live_pref() or uvc.stream_mode(self.fmts)
        self.stream = None
        self.view = None
        self.error = ""
        self.kind = ""
        self.calib = None

    def _live_pref(self):
        p = S.get_pref("live:" + self.key)
        if p:
            for f in self.fmts:
                if [f["fourcc"], f["w"], f["h"]] == p:
                    return f
        return None

    def _fake_source(self, w, h, t):
        return S.sample_frame(w, h, t, brightness=uvc.fake_control("brightness"))

    def start(self):
        if not self.live:
            self.error, self.kind = "this camera offers no picture format we can read", "format"
            return False
        who = uvc.claim(self.dev["dev"], "microscope")
        if who:
            self.error, self.kind = "in use by %s" % who, "busy"
            return False
        self.stream = uvc.Stream(self.dev["dev"], self.live, fake_source=self._fake_source)
        w, h = self.live["w"], self.live["h"]
        if self.view is None:
            self.view = S.View(w, h, BOX)
        else:
            self.view.resize_src(w, h)
        self.calib = S.get_calibration(self.key, w, h)
        ok = self.stream.start()
        if not ok:
            self.error, self.kind = self.stream.error, self.stream.kind
        return ok

    def stop(self):
        if self.stream:
            self.stream.stop()
            self.stream = None

    def close(self):
        self.stop()
        uvc.release(self.dev["dev"])

    def failed(self):
        """'' while fine, else a one-line reason."""
        if self.error:
            return self.error
        if self.stream and not self.stream.running() and self.stream.error:
            self.error, self.kind = self.stream.error, self.stream.kind
            return self.error
        return ""

    def set_live(self, mode):
        self.stop()
        self.live = mode
        S.set_pref("live:" + self.key, [mode["fourcc"], mode["w"], mode["h"]])
        self.error = self.kind = ""
        return self.start()

    def snapshot(self, frozen=None):
        """Save a photo. Returns (path, error)."""
        path = S.shot_path()
        if frozen is not None:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                frozen.convert("RGB").save(path, "JPEG", quality=92)
            except (OSError, ValueError) as e:          # full card, unwritable folder
                try:
                    os.remove(path)                     # no half-written jpeg left behind
                except OSError:
                    pass
                return None, getattr(e, "strerror", None) or str(e)
            return path, ""
        mode = self.still or self.live
        self.stop()
        fake = S.sample_frame(mode["w"], mode["h"], blur=0) if uvc.FAKE else None
        res = uvc.snapshot(self.dev["dev"], mode, path, fake_image=fake)
        self.start()
        return res


# ---------------------------------------------------------------- drawing
def why_text(kind, err):
    return {
        "busy": ("the camera is in use", "close the other app using it"),
        "permission": ("no permission for the camera", "add your user to the video group"),
        "absent": ("the camera went away", "plug it back in"),
        "format": ("unsupported picture format", "try another resolution (r)"),
    }.get(kind, ("the camera stopped", (err or "")[:44]))


def draw_none(app, tick):
    app.title("microscope", right="no camera")
    app.text(0, 50, "no USB camera found", size=15, bold=True, align="center", width=W)
    app.text(0, 76, "plug in a USB microscope or webcam", size=12, color=cp0.MID,
             align="center", width=W)
    app.text(0, 94, "it opens by itself when it appears", size=12, color=cp0.DIM,
             align="center", width=W)
    app.text(0, 118, "·" * (1 + (tick // 5) % 3), size=15, color=cp0.MID,
             align="center", width=W)
    app.hint("? help · esc quit")


def draw_error(app, sc):
    head, sub = why_text(sc.kind, sc.error)
    app.title("microscope", right=sc.dev["dev"])
    app.text(0, 50, head, size=15, bold=True, align="center", width=W, color=cp0.WARN)
    app.text(0, 76, sub, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, 98, sc.dev["name"][:40], size=11, color=cp0.DIM, align="center", width=W)
    app.hint("enter retry · r size · d camera · esc")


def draw_caliper(app, view, cal):
    (ax, ay), (bx, by) = cal.p
    sa, sb = view.to_screen(ax, ay), view.to_screen(bx, by)
    col = cp0.WARN if cal.calibrate else cp0.ACCENT
    app.line(sa[0], sa[1], sb[0], sb[1], col)
    for i, (x, y) in enumerate((sa, sb)):
        r = 4 if i == cal.active else 2
        app.line(x - r, y, x + r, y, cp0.WHITE if i == cal.active else col)
        app.line(x, y - r, x, y + r, cp0.WHITE if i == cal.active else col)


def draw_crosshair(app, view):
    _, dx, dy, dw, dh = view.fit()
    cx, cy = dx + dw // 2, dy + dh // 2
    app.line(cx - 10, cy, cx - 3, cy, cp0.WHITE)
    app.line(cx + 3, cy, cx + 10, cy, cp0.WHITE)
    app.line(cx, cy - 10, cx, cy - 3, cp0.WHITE)
    app.line(cx, cy + 3, cx, cy + 10, cp0.WHITE)


def draw_panel(app, sc, frozen, meter, cal, toast):
    view = sc.view
    state, col = ("frozen", cp0.ACCENT) if frozen is not None else ("live", cp0.GOOD)
    app.text(PX, 3, state, size=13, bold=True, color=col)
    app.text(PX, 3, "%g×" % view.zoom, size=13, align="right", width=PW)
    # focus
    app.text(PX, 22, "focus", size=11, color=cp0.MID)
    y = 38
    app.rect(PX, y, PW, 7, cp0.DIM)
    f = meter.frac()
    if f > 0:
        app.rect(PX + 1, y + 1, max(1, int((PW - 2) * f)), 5, fill=cp0.GOOD if f > 0.9 else cp0.WHITE)
    # scale
    s = view.fit()[0]
    app.text(PX, 50, "scale", size=11, color=cp0.MID)
    if sc.calib:
        mm, px = S.nice_bar(sc.calib * s, max_px=PW - 4)
        app.text(PX, 50, S.fmt_bar(mm), size=11, align="right", width=PW)
        yb = 68
        app.line(PX, yb, PX + px, yb, cp0.WHITE, 2)
        app.line(PX, yb - 3, PX, yb + 3, cp0.WHITE)
        app.line(PX + px, yb - 3, PX + px, yb + 3, cp0.WHITE)
    else:
        app.text(PX, 64, "k to set", size=11, color=cp0.DIM)
    # mode area
    y = 80
    if cal is not None:
        span = cal.span()
        app.text(PX, y, "calibrate" if cal.calibrate else "measure", size=11,
                 color=cp0.WARN if cal.calibrate else cp0.MID)
        if sc.calib and not cal.calibrate:
            app.text(PX, y + 14, S.fmt_mm(span / sc.calib), size=15, bold=True)
            app.text(PX, y + 32, "%.0f px" % span, size=11, color=cp0.DIM)
        else:
            app.text(PX, y + 14, "%.0f px" % span, size=15, bold=True)
        app.text(PX, H - 44, "tab swap end", size=11, color=cp0.DIM)
        app.text(PX, H - 30, "n fine" + (" · on" if cal.fine else ""), size=11, color=cp0.DIM)
        app.text(PX, H - 16, "enter set" if cal.calibrate else "esc done", size=11,
                 color=cp0.DIM)
        return
    if toast and time.time() < toast[1]:
        app.text(PX, y, toast[0], size=11, color=cp0.GOOD)
        if len(toast) > 2:
            app.text(PX, y + 16, toast[2], size=11, color=cp0.MID)
    app.text(PX, H - 30, "enter save", size=11, color=cp0.DIM)
    app.text(PX, H - 16, "? keys", size=11, color=cp0.DIM)


def draw_controls(app, ctrls, sel):
    app.title("camera controls", right="%d" % len(ctrls) if ctrls else "")
    if not ctrls:
        app.text(0, 70, "this camera has no adjustable controls", size=13, color=cp0.MID,
                 align="center", width=W)
        app.hint("esc back")
        return
    rows = []
    for c in ctrls:
        if c["type"] == "bool":
            v = "on" if c["value"] else "off"
        elif c["type"] == "menu":
            v = str(c.get("menu", {}).get(c["value"], c["value"]))
        else:
            v = str(c["value"])
        rows.append((c["name"].replace("_", " ")[:26], v))
    app.list(rows, sel, y=30, bottom=H - 20, row_h=19, size=13)
    app.hint("arrows pick/change · r default · esc back")


def adjust(c, d):
    """New value for control c after one left/right step (d = -1 / +1)."""
    if c["type"] == "bool":
        return 0 if c["value"] else 1
    if c["type"] == "menu":
        keys = sorted(c.get("menu", {})) or list(range(c["min"], c["max"] + 1))
        i = keys.index(c["value"]) if c["value"] in keys else 0
        return keys[max(0, min(len(keys) - 1, i + d))]
    step = max(c["step"], (c["max"] - c["min"]) // 32 or 1)
    return max(c["min"], min(c["max"], c["value"] + d * step))


def controls_screen(app, sc):
    dev = sc.dev["dev"]
    ctrls = uvc.controls(dev)
    sel = 0
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            for k in app.keys(0.1):
                n = k.name
                if n == "esc":
                    return
                if not ctrls:
                    continue
                if n == "up":
                    sel = max(0, sel - 1)
                elif n == "down":
                    sel = min(len(ctrls) - 1, sel + 1)
                elif n in ("left", "right", "r"):
                    c = ctrls[sel]
                    v = c["default"] if n == "r" else adjust(c, -1 if n == "left" else 1)
                    if v != c["value"] and uvc.set_control(dev, c["name"], v):
                        c["value"] = v
            app.clear()
            draw_controls(app, ctrls, sel)
            app.show()
    finally:
        app.esc_quits = old


def pick_mode(app, sc):
    modes = [f for f in sc.fmts if f["fourcc"] in ("MJPG", "YUYV")]
    if not modes:
        return None
    items = []
    for f in modes:
        tag = " ·now" if f is sc.live else (" ·slow" if f["w"] > uvc.LIVE_MAX_W else "")
        items.append(uvc.mode_label(f) + tag)
    cur = modes.index(sc.live) if sc.live in modes else 0
    i = app.menu(items, title="live resolution", selected=cur)
    return None if i is None else modes[i]


def calibrate_menu(app, sc, span):
    items = ["%g mm · %s" % (mm, what) for mm, what in S.REFERENCES] + ["other length…"]
    if sc.calib:
        items.append("forget this calibration")
    i = app.menu(items, title="%.0f px is how long?" % span)
    if i is None:
        return None
    w, h = sc.live["w"], sc.live["h"]
    if i < len(S.REFERENCES):
        mm, what = S.REFERENCES[i]
    elif i == len(S.REFERENCES):
        s = app.input("length in mm", "")
        try:
            mm, what = float((s or "").replace(",", ".")), "custom"
        except ValueError:
            return "not a number"
        if not (math.isfinite(mm) and mm > 0):
            return "not a length"
    else:
        sc.calib = None
        try:
            S.clear_calibration(sc.key, w, h)
        except OSError:
            return "forgotten (not saved)"
        return "forgotten"
    try:
        sc.calib = S.set_calibration(sc.key, w, h, span, mm, what)
    except ValueError:
        return "not a length"
    except OSError:                                     # can't write the settings file
        sc.calib = span / mm                            # use it now, say it won't stick
        return "calibrated (not saved)"
    return "calibrated"


# ---------------------------------------------------------------- main
def choose_device(devs, want=None):
    for d in devs:
        if want and d["key"] == want:
            return d
    return devs[0] if devs else None


def main():
    app = cp0.App("microscope", fps=12)
    devs = uvc.devices()
    sc = None
    next_scan = 0.0
    frozen = None
    meter = S.FocusMeter()
    cal = None
    cross = False
    toast = None
    tick = 0
    last_seq = -1
    rec = None                                # VideoWriter while recording, else None
    gest = cp0cam.VideoGesture(HOLD_SECS, VIDEO_MAX_SECS)   # tap=photo, hold/v=video

    def open_dev(d):
        nonlocal sc, frozen, cal, last_seq
        if sc:
            sc.close()
        sc, frozen, cal, last_seq = Scope(d), None, None, -1
        meter.reset()
        app.busy("opening %s…" % d["name"][:28])
        sc.start()

    def take_photo():
        nonlocal toast
        if sc is None or sc.failed():
            return
        if frozen is None:
            app.busy("saving full resolution…")
        cp0cam.shutter()
        path, err = sc.snapshot(frozen)
        toast = (("saved", time.time() + TOAST_S, time.strftime("%H:%M:%S"))
                 if path else ("not saved", time.time() + TOAST_S, err[:14]))

    def start_rec():
        nonlocal rec, frozen, toast
        if sc is None or sc.failed() or not sc.stream:
            toast = ("no camera", time.time() + TOAST_S)
            return
        frozen = None                                       # video is always live
        _, _, _, dw, dh = sc.view.fit()
        w = cp0cam.VideoWriter(cp0cam.unique_path(S.PICTURES, "scope", "mp4"),
                               (dw, dh), fps=app.fps).start()
        if w.error:
            toast = ("video", time.time() + TOAST_S, w.error[:14])
            return
        rec = w
        cp0cam.rec_start()

    def stop_rec():
        nonlocal rec, toast
        if rec is None:
            return
        dur = rec.seconds
        rec.stop()
        cp0cam.rec_stop()
        toast = (("saved", time.time() + TOAST_S, cp0cam.fmt_dur(dur)) if not rec.error
                 else ("video failed", time.time() + TOAST_S, rec.error[:14]))
        rec = None

    if devs:
        open_dev(choose_device(devs, S.get_pref("device")))

    try:
        while app.running:
            app.esc_quits = cal is None
            tick += 1
            now = time.time()
            # hot-plug: find a camera, or notice ours left
            if now >= next_scan:
                next_scan = now + 2.0
                devs = uvc.devices()
                if sc is None and devs:
                    open_dev(choose_device(devs, S.get_pref("device")))
                elif sc is not None and not any(d["dev"] == sc.dev["dev"] for d in devs):
                    sc.close()
                    sc = None

            for k in app.keys(0.06):
                n = k.name
                if n in ("?", "help"):
                    old, app.esc_quits = app.esc_quits, False
                    try:
                        app.message(HELP, title="microscope",
                                    keys=CALIPER_KEYS if cal is not None else KEYS)
                    finally:
                        app.esc_quits = old
                    continue
                if sc is None:
                    continue
                if n in ("d", "r", "s"):
                    stop_rec()                          # a clip can't survive a camera/mode switch
                if n == "d" and devs:
                    labels = ["%s  %s" % (d["name"][:28], os.path.basename(d["dev"])) for d in devs]
                    i = app.menu(labels, title="camera")
                    if i is not None:
                        S.set_pref("device", devs[i]["key"])
                        open_dev(devs[i])
                    continue
                if n == "r":
                    m = pick_mode(app, sc)
                    if m is not None and m is not sc.live:
                        app.busy("switching to %s…" % uvc.mode_label(m))
                        frozen, cal = None, None
                        sc.set_live(m)
                        meter.reset()
                    continue
                if sc.failed():
                    if n == "enter":
                        sc.close()
                        open_dev(sc.dev)
                    continue
                if cal is not None:                     # caliper mode
                    if n == "esc":
                        cal = None
                    elif n == "tab":
                        cal.active = 1 - cal.active
                    elif n == "n":
                        cal.fine = not cal.fine
                    elif n in ("up", "down", "left", "right"):
                        dx = {"left": -1, "right": 1}.get(n, 0)
                        dy = {"up": -1, "down": 1}.get(n, 0)
                        cal.move(sc.view, dx, dy)
                    elif n == "enter" and cal.calibrate:
                        if cal.span() < 4:
                            toast = ("too short", now + TOAST_S, "spread the ends")
                        else:
                            msg = calibrate_menu(app, sc, cal.span())
                            if msg:
                                toast = (msg, time.time() + TOAST_S)
                                if msg.startswith(("calibrated", "forgotten")):
                                    cal = None
                    elif n == "i":
                        sc.view.zoom_in()
                    elif n == "o":
                        sc.view.zoom_out()
                    elif n == "space":
                        frozen = None if frozen is not None else sc.stream.latest()[0]
                    continue
                if n == "space":
                    gest.shutter()            # tap = photo, hold = video (decided below)
                elif n == "v":
                    gest.toggle()             # start / stop a video
                elif n == "enter":
                    frozen = None if frozen is not None else (sc.stream.latest()[0] if sc.stream else None)
                elif n == "i":
                    sc.view.zoom_in()
                    meter.reset()
                elif n == "o":
                    sc.view.zoom_out()
                    meter.reset()
                elif n == "1":
                    sc.view.reset()
                    meter.reset()
                elif n in ("up", "down", "left", "right"):
                    dx = {"left": -0.2, "right": 0.2}.get(n, 0)
                    dy = {"up": -0.2, "down": 0.2}.get(n, 0)
                    sc.view.pan(dx, dy)
                elif n == "m":
                    cal = Caliper(sc.view)
                elif n == "k":
                    cal = Caliper(sc.view, calibrate=True)
                elif n == "g":
                    cross = not cross
                elif n == "s":
                    controls_screen(app, sc)
                    meter.reset()

            if not app.running:
                break

            # The shared capture gesture: tap space = photo, hold space or v = video.
            # Skipped in the caliper (its keys are its own); held() is False headless.
            if sc is not None and not sc.failed() and cal is None:
                act = gest.poll(app.held("space"), rec is not None,
                                rec.seconds if rec is not None else 0.0)
                if act == "photo":
                    take_photo()
                elif act == "start":
                    start_rec()
                elif act == "stop":
                    stop_rec()

            app.clear()
            if sc is None:
                draw_none(app, tick)
            elif sc.failed():
                draw_error(app, sc)
            else:
                frame = frozen
                seq = last_seq
                if frame is None and sc.stream:
                    frame, seq = sc.stream.latest()
                if frame is not None:
                    pic = sc.view.render(frame)
                    _, dx, dy, _, _ = sc.view.fit()
                    app.image(pic, dx, dy)
                    if frozen is None and seq != last_seq and tick % 2 == 0:
                        meter.update(S.sharpness(pic))
                    last_seq = seq
                    if rec is not None:
                        rec.add(pic)                    # record the magnified view
                    if cross:
                        draw_crosshair(app, sc.view)
                    if cal is not None:
                        draw_caliper(app, sc.view, cal)
                else:
                    app.text(0, 76, "waiting for the camera…", size=12, color=cp0.MID,
                             align="center", width=BOX[2])
                if rec is not None:
                    cp0cam.rec_overlay(app, rec.seconds, "v to stop")
                else:
                    draw_panel(app, sc, frozen, meter, cal, toast)
            app.show()
    finally:
        if rec is not None:
            stop_rec()
        if sc:
            sc.close()


if __name__ == "__main__":
    main()
