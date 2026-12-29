#!/usr/bin/env python3
"""cp0cam: shared camera UX for the viewfinder apps.

Backend-agnostic: it never touches a sensor, it just works with PIL frames and
key events, so the IMX219 `camera` app (picamera2) and a UVC app (`uvc.py`, e.g.
`microscope`) and anything else can give their photos and video the same feel.

  shutter() / rec_start() / rec_stop()   the shutter click and record ticks,
                                          through pw-cat so the volume and the Fn
                                          mute key apply (no-op headless)
  VideoWriter(path, size[, fps])          record RGB preview frames to an .mp4,
                                          whatever look is baked into them
  VideoGesture([hold_secs, max_secs])     tap space = photo, hold space or press
                                          the toggle key = video; pure logic, the
                                          app keeps its camera and drawing
  rec_overlay(app, secs)                  the REC bar every app draws the same way
  unique_path(dir, prefix, ext)           dir/<prefix>-YYYYMMDD-HHMMSS.ext, unique
  fmt_dur(secs)                           m:ss

The house control convention, so every camera app matches:
  space  photo (hold to record video)   v  start / stop video   m  mute sounds
"""
import math
import os
import subprocess
import time

try:
    import cp0
    _W = cp0.W
except Exception:  # noqa: BLE001  (cp0 always present in an app, but stay importable)
    cp0 = None
    _W = 320


def _headless():
    return bool(cp0.HEADLESS) if cp0 is not None else os.environ.get("CP0_HEADLESS") == "1"


# ---------------------------------------------------------------- sounds
RATE = 48000


def _pcm(samples):
    """Float samples in -1..1 -> little-endian f32 bytes (clipped)."""
    import numpy as np
    return np.clip(np.asarray(samples, dtype="<f4"), -1.0, 1.0).tobytes()


def _play(data):
    """Pipe f32 mono PCM to pw-cat, non-blocking. Returns the process or None."""
    if _headless() or not data:
        return None
    try:
        p = subprocess.Popen(
            ["pw-cat", "--playback", "--raw", "--format", "f32", "--rate", str(RATE),
             "--channels", "1", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p.stdin.write(data)
        p.stdin.close()
        return p
    except (OSError, ValueError):                 # no pw-cat, or it died
        return None


def _click(dur, tone, bright, lp):
    """One mechanical click: a short noise burst (one-pole low-passed into a
    clack, not hiss) over a damped low sine 'body'. Fast attack, quick decay."""
    import numpy as np
    n = int(dur * RATE)
    t = np.arange(n) / RATE
    env = np.exp(-t / (dur * 0.26))
    atk = max(1, int(0.0005 * RATE))
    env[:atk] *= np.linspace(0.0, 1.0, atk)
    noise = np.random.uniform(-1.0, 1.0, n)
    y = np.empty(n)                               # one-pole low-pass: lower lp = darker
    acc = 0.0
    for i in range(n):
        acc += lp * (noise[i] - acc)
        y[i] = acc
    body = np.sin(2 * math.pi * tone * t)
    return env * (1.8 * bright * y + 0.5 * body)


def _two(f1, f2, volume):
    """Two short sine notes back to back, ramped so they don't click at the edges."""
    import numpy as np

    def note(f, dur):
        n = int(dur * RATE)
        t = np.arange(n) / RATE
        env = np.ones(n)
        e = max(1, int(0.004 * RATE))
        env[:e] *= np.linspace(0.0, 1.0, e)
        env[-e:] *= np.linspace(1.0, 0.0, e)
        return env * np.sin(2 * math.pi * f * t)

    out = np.concatenate([note(f1, 0.055), note(f2, 0.065)])
    return _pcm(out * volume)


def _shutter_wave(volume):
    import numpy as np
    a = _click(0.030, 320.0, 0.9, 0.5)            # mirror up: brighter snick
    b = _click(0.045, 190.0, 0.7, 0.35)           # shutter close: lower clack
    gap = int(0.055 * RATE)
    n = max(len(a), gap + len(b))
    out = np.zeros(n)
    out[:len(a)] += a
    out[gap:gap + len(b)] += b
    out *= volume / (float(np.max(np.abs(out))) or 1.0)
    return _pcm(out)


def shutter(volume=0.5):
    """The camera shutter: a two-part mechanical click. Best-effort."""
    try:
        return _play(_shutter_wave(volume))
    except Exception:  # noqa: BLE001
        return None


def rec_start(volume=0.32):
    """A short rising blip: recording started."""
    try:
        return _play(_two(520.0, 780.0, volume))
    except Exception:  # noqa: BLE001
        return None


def rec_stop(volume=0.32):
    """A short falling blip: recording stopped."""
    try:
        return _play(_two(660.0, 400.0, volume))
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- paths
def unique_path(dirpath, prefix, ext, ts=None):
    """dir/<prefix>-YYYYMMDD-HHMMSS.ext, with -2, -3 ... on a collision."""
    stamp = time.strftime("%s-%%Y%%m%%d-%%H%%M%%S" % prefix, time.localtime(ts))
    path = os.path.join(dirpath, "%s.%s" % (stamp, ext))
    n = 2
    while os.path.exists(path):
        path = os.path.join(dirpath, "%s-%d.%s" % (stamp, n, ext))
        n += 1
    return path


def fmt_dur(secs):
    secs = int(secs)
    return "%d:%02d" % (secs // 60, secs % 60)


# ---------------------------------------------------------------- video
class VideoWriter:
    """Records a stream of preview frames to an .mp4, look and all.

    The app hands it the processed preview frame (what you see) each loop with
    add(). ffmpeg (libx264, constant fps) does the work; add() writes the frame
    straight to its pipe, duplicating it to fill the wall-clock gap since the
    last call, so the clip runs real-time whatever rate the loop manages and
    there is no worker thread or lock to pay for. ffmpeg throughput is many times
    fps at preview sizes, so the write never stalls the UI. Silent (no audio);
    ffmpeg exists on the device and on a computer alike, so this needs no camera.
    start() reports .error (e.g. no ffmpeg) instead of raising.
    """

    def __init__(self, path, size, fps=12, bitrate="4M"):
        w, h = int(size[0]), int(size[1])
        self.size = (w - w % 2, h - h % 2)        # H.264 wants even dimensions
        self.path = path
        self.fps = max(1, int(fps))
        self.bitrate = bitrate
        self.frames = 0
        self.error = None
        self._proc = None
        self._t0 = None

    def start(self):
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
               "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", "%dx%d" % self.size, "-r", str(self.fps), "-i", "-",
               "-an", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
               "-b:v", self.bitrate, "-pix_fmt", "yuv420p", "-movflags", "+faststart",
               self.path]
        try:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except OSError as e:
            self.error = "no ffmpeg" if isinstance(e, FileNotFoundError) else str(e)[:120]
            return self
        self._t0 = time.time()
        return self

    def add(self, img):
        """Write one preview frame, plus however many copies the elapsed time
        calls for (so a slow loop still yields a real-time clip). A no-op once
        stopped or if start() failed."""
        if img is None or self._proc is None or self.error:
            return
        if img.mode != "RGB":
            img = img.convert("RGB")
        if img.size != self.size:
            from PIL import Image
            img = img.resize(self.size, Image.BILINEAR)
        due = int(round((time.time() - self._t0) * self.fps))
        n = due - self.frames
        if n <= 0:                                # not time for the next frame yet
            return
        n = min(n, self.fps * 2)                  # safety cap after a long stall
        data = img.tobytes()
        try:
            for _ in range(n):
                self._proc.stdin.write(data)
            self.frames += n
        except (BrokenPipeError, OSError) as e:
            self.error = self.error or str(e)[:120]

    @property
    def seconds(self):
        return (time.time() - self._t0) if self._t0 else 0.0

    def stop(self):
        """Finish the file and return its path. Safe to call once."""
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
            except OSError:
                pass
            try:
                self._proc.wait(timeout=12)
            except Exception:  # noqa: BLE001
                self._proc.kill()
            if self._proc.returncode not in (0, None) and not self.error:
                try:
                    self.error = (self._proc.stderr.read() or b"").decode("utf-8", "replace")[:120] \
                        or "ffmpeg exit %s" % self._proc.returncode
                except Exception:  # noqa: BLE001
                    self.error = "ffmpeg exit %s" % self._proc.returncode
            self._proc = None
        if not self.error and self.frames == 0:
            self.error = "no frames"
        return self.path


# ---------------------------------------------------------------- gesture
class VideoGesture:
    """The shared 'tap = photo, hold or toggle = video' control for viewfinder
    apps. Pure logic: the app feeds it key presses and polls it once a frame; it
    answers with the action to take, and the app keeps hold of the camera, the
    sounds and the drawing. The app owns the recording state and passes it in, so
    a start it can't honour (no camera, no ffmpeg) just doesn't happen -- there
    is nothing to retry or unwind.

        g = VideoGesture()
        for k in app.keys(...):
            if k.name == "space": g.shutter()
            elif k.name == "v":   g.toggle()
        act = g.poll(app.held("space"), rec is not None, rec.seconds if rec else 0)
        if act == "photo":  take_photo()
        elif act == "start": rec = VideoWriter(...).start() ...
        elif act == "stop":  rec.stop(); rec = None
    """

    def __init__(self, hold_secs=0.35, max_secs=120):
        self.hold_secs = hold_secs
        self.max_secs = max_secs
        self._pending = None           # when space went down, awaiting tap-vs-hold
        self._toggle = False           # the toggle key was pressed
        self._by_hold = False          # the current recording began from a space hold

    def shutter(self):
        """Space was pressed."""
        if self._pending is None and not self._toggle:
            self._pending = time.time()

    def toggle(self):
        """The video toggle key (v) was pressed."""
        if self._pending is None:
            self._toggle = True

    def poll(self, held, recording, rec_seconds=0.0):
        """Call once a frame. `held` is app.held("space"); `recording` is whether
        the app has a clip running. Returns "photo", "start", "stop", or None."""
        now = time.time()
        if self._toggle:                           # v: start if idle, stop if recording
            self._toggle = False
            self._pending = None
            self._by_hold = False
            return "stop" if recording else "start"
        if recording:
            if (self._by_hold and not held) or rec_seconds >= self.max_secs:
                self._by_hold = False
                return "stop"
            return None
        if self._pending is not None:
            if not held:                           # let go quickly: a tap
                self._pending = None
                return "photo"
            if now - self._pending >= self.hold_secs:
                self._pending = None
                self._by_hold = True
                return "start"
        return None


# ---------------------------------------------------------------- overlay
def rec_overlay(app, secs, hint="v to stop"):
    """The recording banner every camera app draws the same way: a blinking red
    dot, the elapsed time, and a stop hint along the top. `hint` is how this app
    stops (let go, or v)."""
    app.rect(0, 0, _W, 16, fill=cp0.BLACK)
    if int(secs * 2) % 2 == 0:                     # ~2 Hz blink
        app.rect(6, 4, 8, 8, fill=cp0.BAD)
    app.text(20, 1, "REC  " + fmt_dur(secs), size=12, bold=True, color=cp0.WHITE)
    app.text(_W - app.text_width(hint, 10) - 5, 3, hint, size=10, color=cp0.DIM)
