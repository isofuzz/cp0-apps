#!/usr/bin/env python3
"""camera.py: UI-free wrapper around the CardputerZero's IMX219 camera (picamera2).

The IMX219 is a small lo-fi sensor, so the app treats it as a toy camera with
real controls. Photos are in colour by default ("color" look); the other looks
live in camfx.py. Only the app's interface is black and white, not the photos.
Stills are saved to ~/Pictures as cam-YYYYMMDD-HHMMSS.jpg.

The sensor is mounted upside down, so the picamera2 config flips it 180 degrees
(hflip + vflip). If libcamera.Transform can't be imported, each frame is rotated
in PIL instead. The viewfinder and the still both use the 1640x1232 binned
sensor mode (full field of view), so the viewfinder frames what the photo gets.

The IMU gives the camera a sense of up: the accelerometer is read each frame and
turned into one of four screen orientations (orient.py). With autorotate on (the
default) a still is rotated to come out upright however the device is held, even
in a portrait grip or upside down. The viewfinder itself never rotates (what you
frame is what fills the screen); only the saved photo does.

Exposure and colour controls (libcamera 0.8 on the device; ranges measured on it
with picam.camera_controls in that mode):
  ExposureTime        39 us .. 5.88 s   -> shutter: auto or 1/4000 .. 4 s, 5.9 s
  AnalogueGain        1 .. 10.66        -> iso: auto or 100 .. 1000 in 1/3 stops
                                           (16 before configure; the list is cut
                                           to what camera_controls reports)
  ExposureValue       -8 .. 8           -> ev: -2 .. +2 in 1/3 stops
  ExposureTimeMode / AnalogueGainMode: shutter and iso are manual independently,
  so a set shutter with auto iso is shutter priority, and the other way round.
  AeMeteringMode (centre/spot/matrix), AeExposureMode (normal/short/long),
  AeFlickerMode + AeFlickerPeriod (off/50/60 Hz), AwbEnable + AwbMode
  (auto/incandescent/tungsten/fluorescent/indoor/daylight/cloudy), ColourGains
  (custom white balance), Brightness, Contrast, Saturation, Sharpness,
  NoiseReductionMode.
A setting is a plain dict (DEFAULTS); controls_for() turns it into libcamera
controls. Long shutters raise FrameDurationLimits. The viewfinder caps its own
shutter at 1/8 s (and raises the gain to match) so it stays live; the still gets
the real shutter.

main.py (the viewfinder), cli.py and the agents app's camera tab import this
module. It never draws to the cp0 GUI. The look and capture code is plain
Pillow/numpy, so it runs headless on a computer without a camera.

Real vs. fake (same pattern as tv.py):
  * On the device (not headless, or CP0_REAL=1) it opens picamera2.
  * Headless without a camera (a computer, cp0-preview, selftest) it serves a
    generated sample scene, and simulates the exposure and colour settings on
    it, so the controls, the looks and saving still work.
Importing or previewing never needs real hardware. If picamera2 is missing or
the sensor won't start, it falls back to the sample scene.
"""
import glob
import json
import math
import os
import sys
import threading
import time

from PIL import Image, ImageDraw, ImageEnhance

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import camfx  # noqa: E402
import orient  # noqa: E402

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

import cp0cam  # noqa: E402  shared camera UX (video recording, shutter sound, paths)
VideoWriter = cp0cam.VideoWriter        # re-exported so cli.py / older imports still find it

PICTURES = os.path.expanduser(os.environ.get("CP0_CAMERA_DIR", "~/Pictures"))
CONF = os.path.expanduser(os.environ.get("CP0_CAMERA_CONF", "~/.config/cp0/camera.json"))
# IMX219 full field-of-view binned mode: fast, and keeps the whole frame.
STILL_SIZE = (1640, 1232)
SENSOR_MODE = {"output_size": (1640, 1232), "bit_depth": 10}
SAMPLE_STILL = (640, 480)
PREVIEW_MAX_US = 125000            # the viewfinder never exposes longer than 1/8 s

# Looks (see camfx.py). LOOKS is what `l` cycles through; STRANGE joins it once found.
LOOKS = camfx.LOOKS
STRANGE = camfx.STRANGE
ALL_LOOKS = camfx.ALL
LOOK_DESC = camfx.DESC
option_specs = camfx.option_specs            # (name, choices, default) list for a look


def clean_look_opts(d):
    """A valid {look: opts} map from anything (unknown looks/options dropped)."""
    out = {}
    if isinstance(d, dict):
        for look, o in d.items():
            if look in ALL_LOOKS and camfx.option_specs(look):
                out[look] = camfx.clean_opts(look, o)
    return out


def apply_look(img, look, opts=None):
    """Apply a named look (with optional `opts`) to a PIL image and return RGB.
    "color" leaves the frame as is; unknown names are treated as "color".
    (Stateless: looks with memory see one frame. Camera.preview() keeps their
    history.)"""
    return camfx.apply(img, look, opts)


# ---------------------------------------------------------------- settings
SHUTTERS = [1 / 4000, 1 / 2000, 1 / 1000, 1 / 500, 1 / 250, 1 / 125, 1 / 60, 1 / 30,
            1 / 15, 1 / 8, 1 / 4, 1 / 2, 1.0, 2.0, 4.0, 8.0]
ISOS = [100, 125, 160, 200, 250, 320, 400, 500, 640, 800, 1000, 1250, 1600]
EVS = [round(i / 3.0, 3) for i in range(-6, 7)]
WB_MODES = ["auto", "incandescent", "tungsten", "fluorescent", "indoor", "daylight", "cloudy"]
METERING = ["centre", "spot", "matrix"]
AE_MODES = ["normal", "short", "long"]
FLICKER = {"off": 0, "50hz": 10000, "60hz": 8333}           # -> AeFlickerPeriod (us)
DENOISE = {"auto": None, "off": 0, "fast": 1, "high": 2, "minimal": 3}
SLIDERS = {                                                   # key: (lo, hi, step)
    "brightness": (-0.5, 0.5, 0.1),
    "contrast": (0.5, 2.0, 0.1),
    "saturation": (0.0, 2.0, 0.1),
    "sharpness": (0.0, 4.0, 0.5),
    "red": (0.5, 4.0, 0.05),
    "blue": (0.5, 4.0, 0.05),
}

DEFAULTS = {
    "ev": 0.0,            # exposure compensation (stops), used while anything is auto
    "shutter": 0,         # seconds; 0 = auto
    "iso": 0,             # 100.. ; 0 = auto
    "wb": "auto",         # WB_MODES or "custom" (uses red/blue)
    "red": 0.0,           # custom colour gains; 0 = not set yet
    "blue": 0.0,
    "metering": "centre",
    "aemode": "normal",
    "flicker": "off",
    "brightness": 0.0,
    "contrast": 1.0,
    "saturation": 1.0,
    "sharpness": 1.0,
    "denoise": "auto",
}

# The controls the app shows, page by page. The main page is the four people use.
MAIN = ["ev", "shutter", "iso", "wb"]
MORE = ["metering", "aemode", "flicker", "brightness", "contrast", "saturation",
        "sharpness", "denoise", "red", "blue"]
LABELS = {"ev": "ev", "shutter": "shutter", "iso": "iso", "wb": "wb", "metering": "metering",
          "aemode": "ae mode", "flicker": "flicker", "brightness": "bright", "contrast": "contrast",
          "saturation": "colour", "sharpness": "sharp", "denoise": "denoise",
          "red": "wb red", "blue": "wb blue"}


def clean(settings):
    """A complete, valid settings dict from anything (missing keys -> defaults)."""
    s = dict(DEFAULTS)
    for k, v in (settings or {}).items() if isinstance(settings, dict) else ():
        if k not in DEFAULTS or isinstance(v, bool):
            continue
        if isinstance(DEFAULTS[k], str) == isinstance(v, str) and isinstance(v, (str, int, float)):
            s[k] = v
    if s["wb"] not in WB_MODES + ["custom"]:
        s["wb"] = "auto"
    for k, opts in (("metering", METERING), ("aemode", AE_MODES), ("flicker", list(FLICKER)),
                    ("denoise", list(DENOISE))):
        if s[k] not in opts:
            s[k] = DEFAULTS[k]
    s["ev"] = max(-2.0, min(2.0, float(s["ev"])))
    s["shutter"] = max(0.0, float(s["shutter"]))
    s["iso"] = max(0, int(s["iso"]))
    return s


def is_auto(settings, keys=None):
    """True if every given key (default: all) is at its default."""
    s = clean(settings)
    return all(s[k] == DEFAULTS[k] for k in (keys or DEFAULTS))


def fmt_shutter(sec):
    if sec <= 0:
        return "auto"
    if sec >= 0.95:
        return ("%.1fs" % sec).replace(".0s", "s")
    return "1/%d" % int(round(1.0 / sec))


def fmt_ev(ev):
    if abs(ev) < 0.01:
        return "0"
    thirds = int(round(ev * 3))
    whole, frac = divmod(abs(thirds), 3)
    sign = "+" if ev > 0 else "-"
    if frac == 0:
        return "%s%d" % (sign, whole)
    return "%s%s%d/3" % (sign, ("%d " % whole) if whole else "", frac)


def _step_list(values, cur, d, start=None):
    """Step through a sorted list; 0 (auto) sits before the first value. Leaving
    auto lands on the stop nearest `start` (what auto was using), so the picture
    doesn't jump."""
    if not cur:
        if start:
            return min(values, key=lambda v: abs(math.log(v / float(start))))
        return values[0]
    if d > 0:
        for v in values:
            if v > cur * 1.001:
                return v
        return values[-1]
    for v in reversed(values):
        if v < cur * 0.999:
            return v
    return 0


def _cycle(opts, cur, d):
    i = opts.index(cur) if cur in opts else 0
    return opts[max(0, min(len(opts) - 1, i + d))]


def step(settings, key, d, limits=None):
    """Settings with `key` moved one step (d = +1 / -1). Pure function.
    shutter and iso leave auto at the stop nearest what auto chose
    (limits["chosen"], from Camera.chosen()); left past the lowest stop is auto
    again. limits (Camera.limits) also trims the shutter list to what the sensor
    can do."""
    s = clean(settings)
    lim = limits or {}
    chosen = lim.get("chosen") or {}
    if key == "ev":
        s["ev"] = max(-2.0, min(2.0, round((round(s["ev"] * 3) + d) / 3.0, 3)))
    elif key == "shutter":
        s["shutter"] = _step_list(shutter_stops(lim.get("shutter_max")), s["shutter"], d, chosen.get("shutter"))
    elif key == "iso":
        top = lim.get("iso_max", ISOS[-1])
        s["iso"] = _step_list([i for i in ISOS if i <= top] or ISOS[:1], s["iso"], d, chosen.get("iso"))
    elif key == "wb":
        opts = WB_MODES + (["custom"] if s["red"] and s["blue"] else [])
        s["wb"] = _cycle(opts, s["wb"], d)
    elif key == "metering":
        s["metering"] = _cycle(METERING, s["metering"], d)
    elif key == "aemode":
        s["aemode"] = _cycle(AE_MODES, s["aemode"], d)
    elif key == "flicker":
        s["flicker"] = _cycle(list(FLICKER), s["flicker"], d)
    elif key == "denoise":
        s["denoise"] = _cycle(list(DENOISE), s["denoise"], d)
    elif key in SLIDERS:
        lo, hi, st = SLIDERS[key]
        cur = s[key]
        if key in ("red", "blue"):
            if not cur:                                       # start from what auto chose
                cur = lim.get("gains", (1.6, 1.6))[0 if key == "red" else 1]
            s["wb"] = "custom"
            other = "blue" if key == "red" else "red"
            if not s[other]:
                s[other] = round(lim.get("gains", (1.6, 1.6))[0 if other == "red" else 1], 2)
        s[key] = round(max(lo, min(hi, cur + d * st)), 2)
    return s


def reset(settings, key=None):
    """Back to auto: one key, or everything (key=None)."""
    s = clean(settings)
    if key is None:
        return dict(DEFAULTS)
    if key in ("red", "blue"):
        s["red"] = s["blue"] = 0.0
        if s["wb"] == "custom":
            s["wb"] = "auto"
    elif key in DEFAULTS:
        s[key] = DEFAULTS[key]
    return s


def shutter_stops(shutter_max=None):
    """The shutter list, trimmed to the sensor's longest exposure (which is
    added as the last stop if it falls between two)."""
    top = shutter_max or SHUTTERS[-1]
    out = [v for v in SHUTTERS if v <= top * 1.001]
    if out and top > out[-1] * 1.2:
        out.append(round(top, 2))
    return out


def controls_for(settings, still=False, has=None):
    """libcamera controls for a settings dict. still=False caps the shutter at
    PREVIEW_MAX_US (raising a manual gain to keep the brightness) so the
    viewfinder stays live. has: the control names the camera supports (older
    libcamera without ExposureTimeMode falls back to AeEnable)."""
    s = clean(settings)
    c = {}
    exp = int(s["shutter"] * 1e6) if s["shutter"] else 0
    boost = 1.0
    if exp and not still and exp > PREVIEW_MAX_US:
        boost, exp = exp / float(PREVIEW_MAX_US), PREVIEW_MAX_US
    if exp:
        c["ExposureTimeMode"] = 1
        c["ExposureTime"] = exp
        c["FrameDurationLimits"] = (100, 1000000000) if still else (100, max(83333, exp + 2000))
    else:
        c["ExposureTimeMode"] = 0
        c["FrameDurationLimits"] = (100, 1000000000) if still else (100, 83333)
    if s["iso"]:
        c["AnalogueGainMode"] = 1
        c["AnalogueGain"] = min(16.0, s["iso"] / 100.0 * boost)
    else:
        c["AnalogueGainMode"] = 0
    if has is not None and "ExposureTimeMode" not in has:
        c.pop("ExposureTimeMode")
        c.pop("AnalogueGainMode")
        c["AeEnable"] = not (exp and s["iso"])
    c["ExposureValue"] = float(s["ev"])
    c["AeMeteringMode"] = METERING.index(s["metering"])
    c["AeExposureMode"] = AE_MODES.index(s["aemode"])
    per = FLICKER[s["flicker"]]
    c["AeFlickerMode"] = 1 if per else 0
    if per:
        c["AeFlickerPeriod"] = per
    if s["wb"] == "custom" and s["red"] and s["blue"]:
        c["AwbEnable"] = False
        c["ColourGains"] = (float(s["red"]), float(s["blue"]))
    else:
        c["AwbEnable"] = True
        c["AwbMode"] = WB_MODES.index(s["wb"]) if s["wb"] in WB_MODES else 0
    c["Brightness"] = float(s["brightness"])
    c["Contrast"] = float(s["contrast"])
    c["Saturation"] = float(s["saturation"])
    c["Sharpness"] = float(s["sharpness"])
    nr = DENOISE[s["denoise"]]
    c["NoiseReductionMode"] = nr if nr is not None else (2 if still else 3)   # picamera2's defaults
    return c


# ---------------------------------------------------------------- config file
def load_config(path=None):
    """{"settings": {...}, "look": str, "strange": bool, "grid": bool} from
    ~/.config/cp0/camera.json (defaults if missing or broken)."""
    path = path or CONF
    d = {}
    try:
        with open(path) as f:
            d = json.load(f)
    except Exception:  # noqa: BLE001
        d = {}
    if not isinstance(d, dict):                  # valid JSON but not an object
        d = {}
    strange = bool(d.get("strange"))
    look = d.get("look", "color")
    look_opts = clean_look_opts(d.get("look_opts"))
    if look == "night":                          # retired look -> green-tinted mono with grain
        look = "mono"
        look_opts.setdefault("mono", camfx.clean_opts("mono", {"tone": "soft", "tint": "green", "grain": "heavy"}))
    if not isinstance(look, str) or look not in (ALL_LOOKS if strange else LOOKS):
        look = "color"
    settings = d.get("settings")
    return {"settings": clean(settings if isinstance(settings, dict) else None), "look": look, "strange": strange,
            "look_opts": look_opts, "grid": bool(d.get("grid", True)), "sound": bool(d.get("sound", True)),
            "autorotate": bool(d.get("autorotate", True))}


def save_config(cfg, path=None):
    """Write the config atomically (small file; call on changes, not per frame)."""
    path = path or CONF
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"settings": clean(cfg.get("settings")), "look": cfg.get("look", "color"),
                   "strange": bool(cfg.get("strange")), "look_opts": clean_look_opts(cfg.get("look_opts")),
                   "grid": bool(cfg.get("grid", True)), "sound": bool(cfg.get("sound", True)),
                   "autorotate": bool(cfg.get("autorotate", True))}, f, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------- sample scene
_WEDGE = [(230, 60, 60), (235, 150, 50), (235, 220, 70), (80, 200, 90),
          (70, 170, 230), (120, 90, 220), (225, 225, 225), (30, 30, 30)]


def _to_rgb(arr):
    """picamera2's "RGB888" is named after libcamera's DRM fourcc: the bytes are
    B, G, R in memory, so the numpy array is BGR. Reverse it or red shows as blue."""
    return Image.fromarray(arr[..., 2::-1].copy())


def sample_frame(size, t=0.0):
    """A synthetic colour scene for running without a camera: sky gradient,
    a drifting sun, ground with a few coloured buildings, and a colour wedge
    along the bottom so the mono looks visibly differ from "color". `t` (seconds)
    moves the sun."""
    w, h = size
    img = Image.new("RGB", (w, h), (60, 110, 170))
    d = ImageDraw.Draw(img)
    for y in range(h):                                           # sky gradient
        f = y / max(1, h)
        d.line([(0, y), (w, y)],
               fill=(int(150 - 110 * f), int(195 - 110 * f), int(240 - 70 * f)))
    cx = int(w * (0.3 + 0.4 * (0.5 + 0.5 * math.sin(t * 0.8))))  # sun
    cy, r = int(h * 0.33), max(6, int(h * 0.16))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 238, 150))
    hz = int(h * 0.62)
    d.rectangle([0, hz, w, h], fill=(60, 120, 70))               # green ground
    bw = max(4, int(w * 0.06))
    hues = [(200, 70, 70), (210, 150, 60), (90, 120, 200), (170, 170, 180)]
    for i, bx in enumerate(range(int(w * 0.08), w, max(1, int(w * 0.16)))):
        bh = int(h * (0.12 + 0.05 * (i % 3)))
        d.rectangle([bx, hz - bh, bx + bw, hz], fill=hues[i % len(hues)])
    sw = int(w * 0.6)                                            # colour wedge
    for i, col in enumerate(_WEDGE):
        d.rectangle([i * sw // len(_WEDGE), h - max(6, h // 14),
                     (i + 1) * sw // len(_WEDGE), h], fill=col)
    d.text((4, 2), "SAMPLE", fill=(240, 240, 240))
    return img


# White balance in the sample scene: (red, blue) channel gains, colour temp.
_SAMPLE_WB = {"auto": (1.0, 1.0, 5200), "incandescent": (0.72, 1.45, 2800),
              "tungsten": (0.78, 1.35, 3200), "fluorescent": (0.88, 1.18, 4000),
              "indoor": (0.84, 1.24, 3600), "daylight": (1.0, 1.0, 5500),
              "cloudy": (1.12, 0.88, 6500)}
_SAMPLE_E0 = (1 / 60.0) * 1.0       # what "auto" picks for the sample scene (t * gain)


def _simulate(img, s):
    """Apply the settings to a sample frame like the sensor would, and return
    (image, metadata) with the values auto would have chosen."""
    target = _SAMPLE_E0 * 2 ** s["ev"]
    if s["shutter"] and s["iso"]:
        t, g = s["shutter"], s["iso"] / 100.0
    elif s["shutter"]:
        t = s["shutter"]
        g = max(1.0, min(16.0, target / t))
    elif s["iso"]:
        g = s["iso"] / 100.0
        t = max(1 / 8000.0, min(1 / 12.0, target / g))
    else:
        t, g = 1 / 60.0 * 2 ** max(0, s["ev"]), 2 ** min(0, s["ev"])
        t, g = (t, g) if g >= 1 else (t * g, 1.0)
    f = (t * g) / _SAMPLE_E0
    if abs(f - 1) > 0.02:
        img = ImageEnhance.Brightness(img).enhance(min(8.0, f))
    if s["wb"] == "custom" and s["red"] and s["blue"]:
        rg, bg, k = s["red"] / 1.6, s["blue"] / 1.6, int(5200 * (s["blue"] / s["red"]) ** 0.5)
    else:
        rg, bg, k = _SAMPLE_WB.get(s["wb"], _SAMPLE_WB["auto"])
    if (rg, bg) != (1.0, 1.0):
        r, gch, b = img.split()
        r = r.point([min(255, int(i * rg)) for i in range(256)])
        b = b.point([min(255, int(i * bg)) for i in range(256)])
        img = Image.merge("RGB", (r, gch, b))
    if s["brightness"]:
        img = ImageEnhance.Brightness(img).enhance(1 + s["brightness"])
    if s["contrast"] != 1.0:
        img = ImageEnhance.Contrast(img).enhance(s["contrast"])
    if s["saturation"] != 1.0:
        img = ImageEnhance.Color(img).enhance(s["saturation"])
    if s["sharpness"] != 1.0:
        img = ImageEnhance.Sharpness(img).enhance(s["sharpness"])
    meta = {"ExposureTime": int(t * 1e6), "AnalogueGain": round(g, 3), "DigitalGain": 1.0,
            "ColourTemperature": k, "ColourGains": (round(1.6 * rg, 3), round(1.6 * bg, 3)),
            "AeState": 2, "Lux": 400.0}
    return img, meta


# ---------------------------------------------------------------- paths
def _want_real():
    """Open the real sensor? Never with CP0_FAKE=1; otherwise on the device (not
    headless) or when CP0_REAL=1."""
    if os.environ.get("CP0_FAKE") == "1":
        return False
    return (not HEADLESS) or os.environ.get("CP0_REAL") == "1"


def next_path(ts=None):
    """A unique ~/Pictures/cam-YYYYMMDD-HHMMSS.jpg (suffixes -2, -3 on collision)."""
    return cp0cam.unique_path(PICTURES, "cam", "jpg", ts)


def next_video_path(ts=None):
    """A unique ~/Pictures/vid-YYYYMMDD-HHMMSS.mp4 (same folder as the photos, so
    cp0-sync carries it to Immich too)."""
    return cp0cam.unique_path(PICTURES, "vid", "mp4", ts)


# ---------------------------------------------------------------- camera
class Camera:
    """Preview frames and still capture. Uses the sensor when available and the
    sample scene otherwise, so every method works without hardware.

    Thread use: the app may run snap() in a background thread (a long exposure
    takes seconds). While it runs, preview() returns the last frame instead of
    touching the sensor."""

    def __init__(self, preview_size=(208, 120), look="color", settings=None, sample=False):
        self.preview_size = tuple(preview_size)
        self.look = look if look in ALL_LOOKS else "color"
        self.look_opts = {}                 # {look: opts dict}; set from config, see opts_for()
        self.autorotate = True              # rotate stills upright from the IMU (see orient.py)
        self.settings = clean(settings)
        self.strange = False                # the strange looks join `l` once found
        self.meta = {}                      # last viewfinder metadata (what AE/AWB chose)
        self.still_meta = {}                # metadata of the last still
        self.limits = {"shutter_min": 75e-6, "shutter_max": 5.88, "iso_max": 1600,
                       "gains": (1.6, 1.6)}
        self.snapping = None                # (start time, expected seconds) while a still runs
        self.error = None
        self.frame_ok = True                # False while real frames are failing
        self._sample = bool(sample)         # explicit sample mode (tests, previews)
        self._want = not self._sample and _want_real()   # real expected: never substitute the sample
        self.fx = camfx.Fx(sensor=self._sensor)
        self._picam = None
        self._pv_cfg = None
        self._still_cfg = None
        self._pil_flip = False              # rotate in PIL (no libcamera.Transform)
        self._io = threading.Lock()
        self._last = None                   # last processed preview frame
        self._t0 = time.time()
        self._changed = time.time()
        self._imu = None
        self._imu_val = (0.0, None)
        self._orient = orient.Tracker()     # live screen orientation from the IMU

    @property
    def real(self):
        return self._picam is not None

    @property
    def orientation(self):
        """The current screen orientation (0/90/180/270, device clockwise from
        native landscape), tracked from the IMU. 0 without one."""
        return self._orient.orientation

    def mode(self):
        return "real" if self.real else "sample"

    @property
    def failed(self):
        """A short reason when the real camera was expected but isn't delivering
        (no sensor, or frames failing), else None. The viewfinder goes black and
        snap() raises instead of showing or saving the sample scene."""
        if not self._want:
            return None
        if not self.real:
            return "no camera" + (": " + self.error if self.error else "")
        if not self.frame_ok:
            return "camera error" + (": " + self.error if self.error else "")
        return None

    def start(self):
        """Open the sensor if wanted and possible. Never raises: on failure it
        sets .error and stays in sample mode."""
        self._want = not self._sample and _want_real()
        if not self._want:
            return self
        cam = None
        try:
            from picamera2 import Picamera2
            # Sensor is mounted upside down: flip in the pipeline, or rotate in
            # PIL if libcamera.Transform isn't available.
            tf = None
            try:
                from libcamera import Transform
                tf = Transform(hflip=1, vflip=1)
            except Exception:  # noqa: BLE001
                self._pil_flip = True
            cam = Picamera2()
            pv = {"main": {"size": self.preview_size, "format": "RGB888"}}
            st = {"main": {"size": STILL_SIZE, "format": "RGB888"}}
            if tf is not None:
                pv["transform"] = tf
                st["transform"] = tf
            try:                            # same full-FOV mode as the still
                cfg = cam.create_preview_configuration(sensor=SENSOR_MODE, **pv)
                cam.configure(cfg)
            except Exception:  # noqa: BLE001  (other sensor/driver: let it pick)
                cfg = cam.create_preview_configuration(**pv)
                cam.configure(cfg)
            self._pv_cfg = cfg
            self._still_cfg = cam.create_still_configuration(**st)
            self._picam = cam
            self._read_limits()
            self._pv_cfg["controls"] = self._controls(still=False)
            cam.set_controls(self._pv_cfg["controls"])
            cam.start()
            self._t0 = self._changed = time.time()
        except Exception as e:  # noqa: BLE001  (no camera, no picamera2)
            self.error = ("%s: %s" % (type(e).__name__, e))[:90]
            if cam is not None:
                try:
                    cam.close()
                except Exception:  # noqa: BLE001
                    pass
            self._picam = None
        return self

    def close(self):
        with self._io:
            if self._picam is not None:
                try:
                    self._picam.stop()
                    self._picam.close()
                except Exception:  # noqa: BLE001
                    pass
                self._picam = None

    # ---- settings
    def _read_limits(self):
        cc = self._picam.camera_controls
        if "ExposureTime" in cc:
            lo, hi = cc["ExposureTime"][0], cc["ExposureTime"][1]
            self.limits["shutter_min"] = lo / 1e6
            # the still mode is what counts; it's the same 1640x1232 mode, but
            # never offer more than the frame-duration limit allows either
            fd = cc.get("FrameDurationLimits", (0, hi))[1]
            self.limits["shutter_max"] = min(hi, fd) / 1e6
        if "AnalogueGain" in cc:
            self.limits["iso_max"] = int(cc["AnalogueGain"][1] * 100)

    def _controls(self, still=False, settings=None):
        """controls_for() trimmed to what this camera supports, clamped to its ranges."""
        cc = self._picam.camera_controls if self._picam is not None else None
        c = controls_for(settings or self.settings, still=still, has=cc)
        if cc is None:
            return c
        out = {}
        for k, v in c.items():
            if k not in cc:
                continue
            lo, hi = cc[k][0], cc[k][1]
            if isinstance(v, (int, float)) and not isinstance(v, bool) \
                    and isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
                v = type(v)(max(lo, min(hi, v)))
            out[k] = v
        return out

    def set_settings(self, settings):
        """Apply a settings dict (see DEFAULTS) now. Returns the cleaned dict."""
        self.settings = clean(settings)
        self._changed = time.time()
        if self.real:
            try:
                c = self._controls(still=False)
                self._pv_cfg["controls"] = c
                self._picam.set_controls(c)
            except Exception as e:  # noqa: BLE001
                self.error = ("%s: %s" % (type(e).__name__, e))[:90]
        return self.settings

    def adjust(self, key, d):
        """Move one control a step (see step()) and apply it."""
        return self.set_settings(step(self.settings, key, d, dict(self.limits, chosen=self.chosen())))

    def lock(self):
        """Freeze what auto chose right now: shutter, iso and white balance
        become manual at the current values (AE + AWB lock)."""
        m = self.meta or {}
        s = dict(self.settings)
        if m.get("ExposureTime") and not s["shutter"]:
            s["shutter"] = round(m["ExposureTime"] / 1e6, 6)
        if m.get("AnalogueGain") and not s["iso"]:
            gain = m["AnalogueGain"] * m.get("DigitalGain", 1.0)
            s["iso"] = max(100, min(self.limits["iso_max"], int(round(gain * 100))))
        if m.get("ColourGains") and s["wb"] != "custom":
            s["red"], s["blue"] = [round(float(g), 2) for g in m["ColourGains"]]
            s["wb"] = "custom"
        return self.set_settings(s)

    def chosen(self):
        """What the camera is using now (manual values, or what auto chose):
        {"shutter": s, "iso": int, "kelvin": int, "ev": float}."""
        m = self.meta or {}
        s = self.settings
        sh = m.get("ExposureTime", 0) / 1e6 or s["shutter"]
        gain = m.get("AnalogueGain", 0) * m.get("DigitalGain", 1.0)
        if s["shutter"]:
            sh = s["shutter"]                       # the viewfinder caps it; the still won't
        if s["iso"]:
            gain = s["iso"] / 100.0
        return {"shutter": sh, "iso": int(round(gain * 100)) if gain else 0,
                "kelvin": int(m.get("ColourTemperature", 0)), "ev": s["ev"]}

    # ---- looks
    def available_looks(self):
        return LOOKS + (STRANGE if self.strange else [])

    def cycle_look(self, step=1):
        looks = self.available_looks()
        i = looks.index(self.look) if self.look in looks else 0
        return self.set_look(looks[(i + step) % len(looks)])

    def set_look(self, look):
        if look in ALL_LOOKS:
            self.look = look
            if look == "borrow" and self.fx.palette is None:
                self._load_last_palette()
        return self.look

    # ---- look options (tone/tint/grain/shades/dither/amount, see camfx.OPTIONS)
    def options(self, look=None):
        """The (name, choices, default) list for a look (default: the current one)."""
        return camfx.option_specs(look or self.look)

    def opts_for(self, look=None):
        """A complete, valid opts dict for a look: saved values over defaults."""
        look = look or self.look
        return camfx.clean_opts(look, self.look_opts.get(look))

    def opt_value(self, name, look=None):
        return self.opts_for(look).get(name)

    def adjust_opt(self, name, d, look=None):
        """Step one look option by d (+1/-1), clamped to its choices. Stores it."""
        look = look or self.look
        choices = next((c for n, c, _ in camfx.option_specs(look) if n == name), None)
        if not choices:
            return None
        cur = self.opts_for(look).get(name)
        i = choices.index(cur) if cur in choices else 0
        val = choices[max(0, min(len(choices) - 1, i + d))]
        self.look_opts.setdefault(look, {})[name] = val
        return val

    def reset_opt(self, name, look=None):
        """One look option back to its default."""
        look = look or self.look
        self.look_opts.get(look, {}).pop(name, None)
        return self.opts_for(look).get(name)

    def _load_last_palette(self):
        """borrow uses the newest photo's colours; read it small (JPEG draft)."""
        try:
            files = sorted(glob.glob(os.path.join(PICTURES, "cam-*.jpg")), key=os.path.getmtime)
            if files:
                with Image.open(files[-1]) as im:
                    im.draft("RGB", (160, 120))
                    self.fx.palette = camfx.palette_of(im)
        except Exception:  # noqa: BLE001
            pass

    def _sensor(self):
        """Tilt and heading for the pool and bearing looks (BMI270 + BMM150),
        read at most ~8 times a second. None without an IMU."""
        now = time.time()
        if now - self._imu_val[0] < 0.12:
            return self._imu_val[1]
        val = None
        try:
            if self._imu is None:
                sdk = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
                if os.path.isdir(sdk) and sdk not in sys.path:
                    sys.path.append(sdk)
                import imu_read
                self._imu = imu_read.Imu()
                self._imu.start()
            r = self._imu.read()
            if r:
                val = {"ax": r["accel"]["x"], "ay": r["accel"]["y"], "az": r["accel"]["z"],
                       "pitch": r.get("pitch"), "roll": r.get("roll"), "heading": r.get("heading")}
        except Exception:  # noqa: BLE001
            self._imu = False if self._imu is None else self._imu
            val = None
        self._imu_val = (now, val)
        return val

    def track_orientation(self):
        """Fold the latest IMU reading into the orientation tracker and return
        the current orientation (0/90/180/270). Cheap: it reuses _sensor()'s
        throttled read, so the viewfinder can call it every frame. 0 (native)
        without an IMU, or while the device lies flat."""
        v = self._sensor()
        if v and v.get("az") is not None:
            self._orient.update(v["ax"], v["ay"], v["az"])
        return self._orient.orientation

    # ---- frames
    def _grab(self, size):
        """One unprocessed RGB frame at `size` (preview res); updates .meta."""
        if self.real:
            try:
                req = self._picam.capture_request()
                try:
                    arr = req.make_array("main")
                    self.meta = req.get_metadata()
                finally:
                    req.release()
                if self.meta.get("ColourGains"):
                    self.limits["gains"] = tuple(self.meta["ColourGains"])
                img = _to_rgb(arr)
                if self._pil_flip:
                    img = img.rotate(180)
                self.frame_ok = True
                return img if img.size == tuple(size) else img.resize(size, Image.LANCZOS)
            except Exception as e:  # noqa: BLE001
                self.error = ("%s: %s" % (type(e).__name__, e))[:90]
                self.frame_ok = False
        if self._want:                          # real camera expected: black, not the sample
            self.meta = {}
            return Image.new("RGB", tuple(size), (0, 0, 0))
        img, self.meta = _simulate(sample_frame(size, time.time() - self._t0), self.settings)
        self.limits["gains"] = self.meta["ColourGains"]
        return img

    def preview(self, look=None):
        """A processed preview frame (preview_size) in the current or given look.
        While a still is being taken it returns the last frame."""
        if not self._io.acquire(blocking=False):
            if self._last is not None:
                return self._last
            if self._want:
                return Image.new("RGB", self.preview_size, (0, 0, 0))
            return sample_frame(self.preview_size)
        try:
            raw = self._grab(self.preview_size)
        finally:
            self._io.release()
        self.track_orientation()                # keep the IMU orientation current
        look = look or self.look
        self._last = self.fx.apply(raw, look, opts=self.opts_for(look))
        return self._last

    def snap_seconds(self):
        """About how long the next still takes (for a progress display)."""
        sh = self.settings["shutter"] or (self.meta or {}).get("ExposureTime", 20000) / 1e6
        return sh + (0.4 if self.real else 0.1)

    def _settle(self, timeout=2.5):
        """Before a still: give AE/AWB time to converge after start or a change
        (a still taken right after start came out black)."""
        auto = not (self.settings["shutter"] and self.settings["iso"])
        end = time.time() + timeout
        while time.time() < end:
            fresh = time.time() - self._changed > 0.3 and time.time() - self._t0 > 0.6
            if fresh and (not auto or self.meta.get("AeState", 2) == 2):
                return True
            try:
                self.meta = self._picam.capture_metadata()
            except Exception:  # noqa: BLE001
                return False
        return False

    def _grab_still(self):
        """One unprocessed RGB frame at full still resolution (or the sample, but
        only when no real camera is expected). Raises if the real capture fails."""
        if self._want and not self.real:
            raise RuntimeError(self.failed or "no camera")
        if self.real:
            try:
                self._settle()
                st = dict(self._still_cfg)
                c = self._controls(still=True)
                s = self.settings
                # Shutter priority past the viewfinder cap: the viewfinder ran a
                # shorter shutter with more gain, so pick the gain for the real
                # shutter from what AE settled on.
                if s["shutter"] and not s["iso"] and s["shutter"] * 1e6 > PREVIEW_MAX_US and self.meta:
                    total = self.meta.get("ExposureTime", 0) * self.meta.get("AnalogueGain", 1.0) \
                        * self.meta.get("DigitalGain", 1.0)
                    gain = max(1.0, min(16.0, total / (s["shutter"] * 1e6)))
                    if "AnalogueGainMode" in c:
                        c["AnalogueGainMode"] = 1
                    c["AnalogueGain"] = gain
                st["controls"] = c
                req = self._picam.switch_mode_and_capture_request(st)
                try:
                    arr = req.make_array("main")
                    self.still_meta = req.get_metadata()
                finally:
                    req.release()
                img = _to_rgb(arr)
                del arr
                # back in the viewfinder mode: put its controls back
                self._picam.set_controls(self._controls(still=False))
                return img.rotate(180) if self._pil_flip else img
            except Exception as e:  # noqa: BLE001
                self.error = ("%s: %s" % (type(e).__name__, e))[:90]
                try:                            # get the viewfinder going again
                    self._picam.set_controls(self._controls(still=False))
                except Exception:  # noqa: BLE001
                    pass
                raise RuntimeError("still capture failed: " + self.error) from e
        sh = self.settings["shutter"]
        if sh > 0.25:
            time.sleep(min(sh, 2.0))                     # let the UI show a long exposure
        img, self.still_meta = _simulate(sample_frame(SAMPLE_STILL, time.time() - self._t0), self.settings)
        return img

    def snap(self, look=None, path=None):
        """Capture a still, apply the look, save as JPEG. Returns the saved path.
        Raises when a real capture fails (no sample image is ever saved then)."""
        look = look or self.look
        # which way is up, read fresh at the shutter (the GUI keeps it current via
        # preview(); a bare snap() -- cp0-camera snap -- has no preview loop)
        ori = self.track_orientation() if self.autorotate else 0
        self.snapping = (time.time(), self.snap_seconds())
        try:
            with self._io:
                raw = self._grab_still()
            opts = self.opts_for(look)
            if look == self.look:
                out = self.fx.apply(raw, look, still=True, opts=opts)   # uses the viewfinder's history
            else:
                out = apply_look(raw, look, opts)
            out = orient.rotate_upright(out, ori)          # upright however the device was held
            path = path or next_path()
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            out.save(path, "JPEG", quality=90)
            try:
                self.fx.palette = camfx.palette_of(raw.reduce(8) if raw.width > 400 else raw)
            except Exception:  # noqa: BLE001
                pass
            return path
        finally:
            self.snapping = None
