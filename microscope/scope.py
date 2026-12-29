#!/usr/bin/env python3
"""scope.py: the UI-free part of the microscope app.

  View          digital zoom + pan over a source frame, and the mapping between
                source pixels and screen pixels (so the caliper and the scale
                bar stay right at any zoom)
  sharpness()   a focus score (variance of the Laplacian) for the focus meter
  Calibration   pixels per millimetre, remembered per camera and resolution
  nice_bar()    a round scale-bar length that fits the panel
  sample_frame()  a synthetic SOIC-8 close-up for previews and self-tests

main.py draws; cli.py tests. Nothing here touches the camera (that is the
shared uvc module in the SDK).
"""
import datetime as dt
import json
import math
import os

from PIL import Image, ImageDraw, ImageFilter, ImageFont

PICTURES = os.path.expanduser(os.environ.get("MICROSCOPE_DIR", "~/Pictures"))
CONFIG = os.path.expanduser(os.environ.get("MICROSCOPE_CONFIG",
                                           "~/.config/microscope/settings.json"))
ZOOMS = [1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0]

# Known sizes to calibrate against: (mm, what it is)
REFERENCES = [
    (3.81, "SOIC pin 1 to 4"),
    (1.27, "SOIC pitch"),
    (2.54, "0.1 in header pitch"),
    (0.65, "TSSOP pitch"),
    (0.5, "fine pitch"),
    (1.0, "ruler"),
    (10.0, "ruler"),
]

SAMPLE_PX_PER_MM = 40.0     # the sample frame's scale at 640 px wide


# ---------------------------------------------------------------- view math
class View:
    """Zoom + pan over a src_w x src_h frame, fitted into a box on screen."""

    def __init__(self, src_w, src_h, box=(0, 0, 228, 170)):
        self.src_w, self.src_h = src_w, src_h
        self.box = box
        self.zi = 0                       # index into ZOOMS
        self.cx, self.cy = src_w / 2.0, src_h / 2.0

    @property
    def zoom(self):
        return ZOOMS[self.zi]

    def resize_src(self, w, h):
        if (w, h) != (self.src_w, self.src_h):
            fx, fy = w / float(self.src_w), h / float(self.src_h)
            self.cx, self.cy = self.cx * fx, self.cy * fy
            self.src_w, self.src_h = w, h
        self._clamp()

    def zoom_in(self):
        self.zi = min(len(ZOOMS) - 1, self.zi + 1)
        self._clamp()

    def zoom_out(self):
        self.zi = max(0, self.zi - 1)
        self._clamp()

    def reset(self):
        self.zi = 0
        self.cx, self.cy = self.src_w / 2.0, self.src_h / 2.0

    def crop(self):
        """(x0, y0, x1, y1) of the visible part of the source, in source px."""
        cw, ch = self.src_w / self.zoom, self.src_h / self.zoom
        x0, y0 = self.cx - cw / 2, self.cy - ch / 2
        return (x0, y0, x0 + cw, y0 + ch)

    def _clamp(self):
        cw, ch = self.src_w / self.zoom, self.src_h / self.zoom
        self.cx = min(max(self.cx, cw / 2), self.src_w - cw / 2)
        self.cy = min(max(self.cy, ch / 2), self.src_h - ch / 2)

    def pan(self, dx, dy):
        """Move by a fraction of the visible width/height (dx, dy in -1..1)."""
        x0, y0, x1, y1 = self.crop()
        self.cx += dx * (x1 - x0)
        self.cy += dy * (y1 - y0)
        self._clamp()

    def fit(self):
        """(scale, dx, dy, disp_w, disp_h): screen px per source px, and where
        the picture sits inside the box."""
        bx, by, bw, bh = self.box
        x0, y0, x1, y1 = self.crop()
        cw, ch = x1 - x0, y1 - y0
        s = min(bw / cw, bh / ch)
        dw, dh = int(round(cw * s)), int(round(ch * s))
        return s, bx + (bw - dw) // 2, by + (bh - dh) // 2, dw, dh

    def to_screen(self, px, py):
        s, dx, dy, _, _ = self.fit()
        x0, y0, _, _ = self.crop()
        return dx + (px - x0) * s, dy + (py - y0) * s

    def render(self, frame):
        """The visible part of `frame`, scaled to fit the box (PIL image)."""
        _, _, _, dw, dh = self.fit()
        x0, y0, x1, y1 = self.crop()
        box = tuple(int(round(v)) for v in (x0, y0, x1, y1))
        part = frame.crop(box)
        rs = Image.NEAREST if self.zoom >= 4 else Image.BILINEAR
        return part.resize((max(1, dw), max(1, dh)), rs)


# ---------------------------------------------------------------- focus
def sharpness(img, max_w=200):
    """Focus score: variance of the Laplacian of a small grey copy. Higher =
    sharper. Only meaningful compared with itself while you turn the wheel."""
    import numpy as np
    g = img.convert("L")
    if g.width > max_w:
        g = g.resize((max_w, max(1, int(g.height * max_w / g.width))), Image.BILINEAR)
    a = np.asarray(g, dtype=np.float32)
    if a.shape[0] < 3 or a.shape[1] < 3:
        return 0.0
    lap = (4 * a[1:-1, 1:-1] - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:])
    return float(lap.var())


class FocusMeter:
    """Score relative to the best seen lately, so the bar reads 'how close to
    the sharpest you've had'. The peak decays slowly so it follows a new
    subject instead of sticking forever."""

    def __init__(self, decay=0.995):
        self.peak = 0.0
        self.score = 0.0
        self.decay = decay

    def update(self, score):
        self.score = score
        self.peak = max(score, self.peak * self.decay)
        return self.frac()

    def frac(self):
        return 0.0 if self.peak <= 0 else min(1.0, self.score / self.peak)

    def reset(self):
        self.peak = self.score = 0.0


# ---------------------------------------------------------------- settings
def load_settings(path=None):
    try:
        with open(path or CONFIG) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(d, path=None):
    path = path or CONFIG
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


def _ckey(dev_key, w, h):
    return "%s|%dx%d" % (dev_key, w, h)


def get_calibration(dev_key, w, h, path=None):
    """Pixels per mm for this camera at this resolution, or None."""
    cal = load_settings(path).get("calibration", {})
    c = cal.get(_ckey(dev_key, w, h)) if isinstance(cal, dict) else None
    try:
        v = float(c["px_per_mm"])
    except (TypeError, KeyError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None             # a corrupt value = none


def set_calibration(dev_key, w, h, px, mm, ref="", path=None):
    """Store px/mm from a measured span of `px` source pixels that is `mm` long."""
    if not (math.isfinite(px) and math.isfinite(mm) and px > 0 and mm > 0):
        raise ValueError("span and length must be finite and positive")
    d = load_settings(path)
    d.setdefault("calibration", {})[_ckey(dev_key, w, h)] = {
        "px_per_mm": px / mm, "ref": ref,
        "at": dt.datetime.now().isoformat(timespec="seconds")}
    save_settings(d, path)
    return px / mm


def clear_calibration(dev_key, w, h, path=None):
    d = load_settings(path)
    d.get("calibration", {}).pop(_ckey(dev_key, w, h), None)
    save_settings(d, path)


def get_pref(name, default=None, path=None):
    return load_settings(path).get("prefs", {}).get(name, default)


def set_pref(name, value, path=None):
    d = load_settings(path)
    d.setdefault("prefs", {})[name] = value
    save_settings(d, path)


_BARS = [0.01, 0.02, 0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 20, 50]


def nice_bar(screen_px_per_mm, max_px=80, min_px=12):
    """(mm, px): the longest round length whose bar fits in max_px."""
    best = None
    for mm in _BARS:
        px = mm * screen_px_per_mm
        if px <= max_px:
            best = (mm, px)
    if best is None or best[1] < min_px:
        return best if best else (_BARS[0], _BARS[0] * screen_px_per_mm)
    return best


def fmt_mm(mm):
    if mm < 1:
        return "%.0f µm" % (mm * 1000) if mm < 0.1 else "%.2f mm" % mm
    return "%.2f mm" % mm if mm < 10 else "%.1f mm" % mm


def fmt_bar(mm):
    if mm < 1:
        return "%g µm" % round(mm * 1000, 3)
    return "%g mm" % mm


def shot_path(now=None, folder=None):
    """A fresh ~/Pictures/scope-YYYYMMDD-HHMMSS.jpg (-2, -3 within one second)."""
    now = now or dt.datetime.now()
    stem = os.path.join(folder or PICTURES, now.strftime("scope-%Y%m%d-%H%M%S"))
    path, n = stem + ".jpg", 2
    while os.path.exists(path):
        path, n = "%s-%d.jpg" % (stem, n), n + 1
    return path


# ---------------------------------------------------------------- sample frame
_SAMPLE = {}


def _font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                                       # old Pillow
        return ImageFont.load_default()


def _base(w=640, h=480):
    """A sharp SOIC-8 on green solder mask, at SAMPLE_PX_PER_MM (640 wide)."""
    k = SAMPLE_PX_PER_MM
    im = Image.new("RGB", (w, h), (22, 78, 44))
    d = ImageDraw.Draw(im)
    # traces + vias
    for i, y in enumerate((40, 95, 385, 440)):
        d.line([(0, y), (130 + 30 * i, y), (170 + 30 * i, y + 40 * (1 if y < 240 else -1))],
               fill=(40, 120, 66), width=10)
    for x, y in ((90, 60), (560, 420), (585, 70), (45, 300)):
        d.ellipse([x - 13, y - 13, x + 13, y + 13], fill=(196, 160, 72))
        d.ellipse([x - 6, y - 6, x + 6, y + 6], fill=(14, 30, 20))
    # SOIC-8: body 4.9 x 3.9 mm, 4 legs per side at 1.27 mm pitch
    cx, cy = w // 2, h // 2
    bw, bh = 4.9 * k, 3.9 * k
    pitch, leg_w, leg_l = 1.27 * k, 0.42 * k, 1.05 * k
    for side in (-1, 1):
        for i in range(4):
            x = cx + (i - 1.5) * pitch
            y0 = cy + side * bh / 2
            y1 = y0 + side * leg_l
            pad = [x - leg_w * 0.9, min(y0, y1) + side * 0.25 * k - 0.2 * k,
                   x + leg_w * 0.9, max(y0, y1) + side * 0.25 * k + 0.2 * k]
            d.rectangle(pad, fill=(178, 178, 170))                   # solder pad
            d.rectangle([x - leg_w / 2, min(y0, y1), x + leg_w / 2, max(y0, y1)],
                        fill=(214, 214, 206), outline=(120, 120, 116))
    d.rectangle([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2],
                fill=(26, 26, 30), outline=(56, 56, 60), width=2)
    d.ellipse([cx - bw / 2 + 14, cy + bh / 2 - 34, cx - bw / 2 + 28, cy + bh / 2 - 20],
              fill=(44, 44, 50))                                     # pin-1 dimple
    f1, f2 = _font(22), _font(16)
    for txt, f, yy in (("W25Q64JV", f1, cy - 30), ("SIQ  2241", f2, cy + 2)):
        tw = d.textlength(txt, font=f)
        d.text((cx - tw / 2, yy), txt, fill=(170, 170, 176), font=f)
    # an 0603 resistor
    d.rectangle([505, 200, 569, 232], fill=(30, 30, 30))
    d.rectangle([497, 200, 513, 232], fill=(200, 200, 194))
    d.rectangle([561, 200, 577, 232], fill=(200, 200, 194))
    d.text((523, 207), "103", fill=(220, 220, 220), font=_font(14))
    return im


def sample_frame(w, h, t=0.0, blur=None, brightness=0):
    """The sample close-up at w x h. Focus drifts with t (so the focus meter
    moves) unless blur is given. brightness: a camera-control value, -64..64."""
    key = (w, h)
    if key not in _SAMPLE:
        bh = max(240, int(round(640.0 * h / w)))            # keep the aspect, 640 wide
        base = _base(640, bh)
        _SAMPLE[key] = base if (w, h) == (640, bh) else base.resize((w, h), Image.BILINEAR)
    im = _SAMPLE[key]
    r = blur if blur is not None else 2.6 * abs(math.sin(t / 3.0))
    if r > 0.2:
        im = im.filter(ImageFilter.GaussianBlur(r * w / 640.0))
    if brightness:
        from PIL import ImageEnhance
        im = ImageEnhance.Brightness(im).enhance(max(0.1, 1 + brightness / 96.0))
    return im
