#!/usr/bin/env python3
"""camfx.py: the camera app's looks (colour treatments and effects).

Three groups:
  * classic: color (default), mono, noir, gameboy, dither, invert
  * creative: film, faded, warm, cool, cross, vignette
  * strange (hidden until found): tide, ghost, pool, bearing, contour, borrow,
    lone, glyph. They use what this camera has that others don't: time across
    frames (tide, ghost, pool), its own motion sensors (pool = tilt, bearing =
    compass), its last photo (borrow), its tiny screen and font (glyph).

Most looks carry a few tweakable options (see OPTIONS): the classic looks take
tone/tint/grain/shades/dither knobs, and each creative look an "amount". A look
plus its options is a small dict the app stores per look; apply() and Fx.apply()
take it as `opts` and fall back to each option's default when it is None.

Everything is Pillow or small numpy on uint8, so it runs live at preview size
(320x170) on the CM0 and once at full size (1640x1232) on a still. No float
copies of a full-size RGB frame are held: RAM on the device is tight, and there
are no per-pixel Python loops.

The looks with memory keep their history at preview size in an `Fx` object. A
still reuses that history, scaled up, with the full-size frame on top, so the
photo matches what the viewfinder showed. The stateless `apply()` (no Fx)
treats them as a single frame.
"""
import math
import os

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

CLASSIC = ["color", "mono", "noir", "gameboy", "dither", "invert"]
CREATIVE = ["film", "faded", "warm", "cool", "cross", "vignette"]
LOOKS = CLASSIC + CREATIVE
STRANGE = ["tide", "ghost", "pool", "bearing", "contour", "borrow", "lone", "glyph"]
ALL = LOOKS + STRANGE

DESC = {
    "color": "full colour (natural)",
    "mono": "grayscale, tweakable (tone / tint / grain)",
    "noir": "high-contrast black & white (a punchy mono)",
    "gameboy": "chunky few-shade, like a Game Boy Camera",
    "dither": "dithered: ordered or diffusion, to 2-4 shades",
    "invert": "negative (grey, or full colour)",
    "film": "warm colour film with grain",
    "faded": "faded print: lifted blacks, soft colour",
    "warm": "golden-hour warmth",
    "cool": "cool blue cast",
    "cross": "cross-processed: punchy, green-yellow highlights",
    "vignette": "dark corners, a bit more contrast",
    "tide": "rings of time: the centre is now, each ring out is a moment older",
    "ghost": "only what moves leaves a colour ghost; still things turn grey",
    "pool": "tilt it: colour runs and pools toward the low side",
    "bearing": "colours turn with the compass; true only facing north",
    "contour": "a topographic map of the light",
    "borrow": "painted with the colours of your last photo",
    "lone": "one colour survives (the one in the centre when you chose it)",
    "glyph": "drawn in the screen's own letters",
}

# Tweakable options per look. Each entry: (name, choices, default); `choices` is
# a small ordered list the UI steps through with up/down. The creative looks
# share one "amount" (1.0 = the look as designed; lower is subtler, higher pushes
# it). Looks not listed here (color, the strange looks) have no options.
_TONES = ["soft", "normal", "hard"]
_GRAIN = ["off", "fine", "heavy"]
_BW_TINT = ["grey", "sepia", "cool", "green"]
_GB_TINT = ["grey", "green", "amber"]
_AMOUNT = [0.5, 0.75, 1.0, 1.25, 1.5]

OPTIONS = {
    "mono":     [("tone", _TONES, "normal"), ("tint", _BW_TINT, "grey"), ("grain", _GRAIN, "off")],
    "noir":     [("tone", _TONES, "hard"), ("tint", _BW_TINT, "grey"), ("grain", _GRAIN, "off")],
    "gameboy":  [("shades", [2, 3, 4], 4), ("tint", _GB_TINT, "grey"), ("tone", ["normal", "hard"], "normal")],
    "dither":   [("style", ["diffuse", "ordered"], "diffuse"), ("shades", [2, 3, 4], 2),
                 ("dot", [1, 2, 3], 1), ("tint", _GB_TINT, "grey")],
    "invert":   [("mode", ["grey", "colour"], "grey")],
    "film":     [("amount", _AMOUNT, 1.0)],
    "faded":    [("amount", _AMOUNT, 1.0)],
    "warm":     [("amount", _AMOUNT, 1.0)],
    "cool":     [("amount", _AMOUNT, 1.0)],
    "cross":    [("amount", _AMOUNT, 1.0)],
    "vignette": [("amount", _AMOUNT, 1.0)],
}

_FS = getattr(Image, "FLOYDSTEINBERG", 3)                     # Pillow's Floyd-Steinberg flag


def option_specs(look):
    """The (name, choices, default) list for a look, or [] if it has none."""
    return OPTIONS.get(look, [])


def default_opts(look):
    """A fresh opts dict for a look, every option at its default."""
    return {name: default for name, _choices, default in OPTIONS.get(look, [])}


def clean_opts(look, opts):
    """A complete, valid opts dict for a look from anything (unknown names and
    out-of-range values fall back to the default)."""
    out = default_opts(look)
    if isinstance(opts, dict):
        for name, choices, _default in OPTIONS.get(look, []):
            v = opts.get(name)
            if not isinstance(v, bool) and v in choices:
                out[name] = v
    return out


def _amt(opts):
    """The creative "amount" from an opts dict (1.0 if absent/bad)."""
    try:
        v = float((opts or {}).get("amount", 1.0))
    except (TypeError, ValueError):
        return 1.0
    return v if 0.0 < v <= 3.0 else 1.0


def _curve(fn):
    """A 256-entry lookup table from fn(0..1) -> 0..1."""
    return [max(0, min(255, int(round(255 * fn(i / 255.0))))) for i in range(256)]


def _lut3(r, g, b):
    return r + g + b                                # Image.point wants R+G+B tables


_S = _curve(lambda v: 0.5 - 0.5 * math.cos(math.pi * v))           # S-curve
LUT = {
    "film": _lut3(_curve(lambda v: 0.04 + 0.94 * v ** 0.95),
                  _curve(lambda v: 0.03 + 0.92 * v),
                  _curve(lambda v: 0.06 + 0.82 * v)),
    "faded": _lut3(_curve(lambda v: 0.14 + 0.80 * v),
                   _curve(lambda v: 0.12 + 0.80 * v),
                   _curve(lambda v: 0.16 + 0.74 * v)),
    "warm": _lut3(_curve(lambda v: min(1, v * 1.10 + 0.02)),
                  _curve(lambda v: v * 1.02),
                  _curve(lambda v: v * 0.86)),
    "cool": _lut3(_curve(lambda v: v * 0.88),
                  _curve(lambda v: v * 0.98 + 0.01),
                  _curve(lambda v: min(1, v * 1.10 + 0.03))),
    "cross": _lut3([int(0.7 * s + 0.3 * i) for i, s in enumerate(_S)],
                   _curve(lambda v: min(1, v * 1.08)),
                   _curve(lambda v: 0.18 + 0.62 * v)),
}

_vig_cache = {}


def _vignette_mask(size, strength=0.55):
    """An L mask, 255 in the middle falling off to the corners. Built tiny and
    scaled up, so it's cheap at any size (cached per size)."""
    key = (size, strength)
    if key not in _vig_cache:
        w, h = 64, 48
        y, x = np.mgrid[0:h, 0:w].astype(np.float32)
        d = np.sqrt(((x - (w - 1) / 2) / (w / 2)) ** 2 + ((y - (h - 1) / 2) / (h / 2)) ** 2) / 1.414
        m = np.clip(1.0 - strength * d ** 2.2, 0, 1) * 255
        if len(_vig_cache) > 4:
            _vig_cache.clear()
        _vig_cache[key] = Image.fromarray(m.astype(np.uint8), "L").resize(size, Image.BILINEAR)
    return _vig_cache[key]


def _darken_corners(img, strength=0.55):
    m = _vignette_mask(img.size, strength)
    return ImageChops.multiply(img, Image.merge("RGB", (m, m, m)))


def _noise(img, sigma):
    """Add gaussian grain (C-speed, via Image.effect_noise)."""
    w, h = img.size
    f = 2 if w > 800 else 1                                     # still: 2 px grain, 4x cheaper
    n = Image.effect_noise((w // f, h // f), sigma)
    if f > 1:
        n = n.resize((w, h), Image.NEAREST)
    return ImageChops.add(img, Image.merge("RGB", (n, n, n)), 1.0, -128)


# ---------------------------------------------------------------- stateless looks
# --- the monochrome family (mono / noir / gameboy / dither / invert), tweakable
_TINT_EDGES = {                                                  # colorize(): (black, white)
    "sepia": ((44, 28, 14), (255, 240, 214)),
    "cool":  ((16, 24, 46), (214, 230, 255)),
    "green": ((2, 16, 2), (150, 255, 142)),                      # night-vision cast
    "amber": ((22, 12, 0), (255, 196, 92)),
}
_BAYER4 = (np.array([[0, 8, 2, 10], [12, 4, 14, 6],
                     [3, 11, 1, 9], [15, 7, 13, 5]], np.float32) + 0.5) / 16.0


def _tone(g, tone):
    """Contrast on an L image: soft lifts and flattens, hard is the noir curve,
    normal is left as the plain grayscale (what mono has always been)."""
    if tone == "soft":
        return ImageOps.autocontrast(g, cutoff=2).point(_curve(lambda v: 0.14 + 0.72 * v))
    if tone == "hard":
        return ImageEnhance.Contrast(ImageOps.autocontrast(g, cutoff=2)).enhance(1.7)
    return g


def _tint(g, tint):
    """Colorize an L image; "grey" (or unknown) just promotes it to RGB."""
    edges = _TINT_EDGES.get(tint)
    return ImageOps.colorize(g, edges[0], edges[1]) if edges else g.convert("RGB")


def _grain(img, grain):
    if grain == "fine":
        return _noise(img, 5 if img.width < 800 else 8)
    if grain == "heavy":
        return _noise(img, 10 if img.width < 800 else 16)
    return img


def _mono(img, o):
    g = _tone(img.convert("L"), o.get("tone", "normal"))
    return _grain(_tint(g, o.get("tint", "grey")), o.get("grain", "off"))


def _gameboy(img, o):
    n = max(2, int(o.get("shades", 4)))
    g = ImageOps.autocontrast(img.convert("L"), cutoff=2)
    if o.get("tone") == "hard":
        g = ImageEnhance.Contrast(g).enhance(1.5)
    step = 255 // (n - 1)
    g = g.point(lambda v, n=n, step=step: min(n - 1, v * n // 256) * step)
    return _tint(g, o.get("tint", "grey"))


def _grey_pal(n):
    """A P image whose palette is n evenly spaced greys (for n-level diffusion)."""
    pal = []
    for i in range(n):
        v = i * 255 // (n - 1)
        pal += [v, v, v]
    p = Image.new("P", (1, 1))
    p.putpalette(pal + [0, 0, 0] * (256 - n))
    return p


def _dither(img, o):
    style = o.get("style", "diffuse")
    n = max(2, int(o.get("shades", 2)))
    dot = max(1, int(o.get("dot", 1)))
    g = img.convert("L")
    w, h = g.size
    f = 1 if dot <= 1 else dot * max(1, int(round(_scale(img))))  # dot 1 = full-res; coarser dots match size live and on the still
    if f > 1:
        g = g.resize((max(1, w // f), max(1, h // f)), Image.BOX)
    if style == "ordered":
        a = np.asarray(ImageOps.autocontrast(g, cutoff=2), np.float32) / 255.0   # ordered needs the full range
        gh, gw = a.shape
        thr = np.tile(_BAYER4, (gh // 4 + 1, gw // 4 + 1))[:gh, :gw]
        vn = a * (n - 1)
        lvl = np.clip(np.floor(vn) + (vn - np.floor(vn) > thr), 0, n - 1)
        g = Image.fromarray((lvl * (255.0 / (n - 1))).astype(np.uint8), "L")
    elif n <= 2:
        g = g.convert("1").convert("L")                          # classic 1-bit Floyd-Steinberg (the unchanged default)
    else:
        g = ImageOps.autocontrast(g, cutoff=2).convert("RGB").quantize(palette=_grey_pal(n), dither=_FS).convert("L")
    if f > 1:
        g = g.resize((w, h), Image.NEAREST)
    return _tint(g, o.get("tint", "grey"))


def _invert(img, o):
    if o.get("mode") == "colour":
        return ImageOps.invert(img.convert("RGB"))
    return ImageOps.invert(img.convert("L")).convert("RGB")


def _classic(img, look, opts=None):
    o = opts or default_opts(look)
    if look in ("mono", "noir"):
        return _mono(img, o)
    if look == "gameboy":
        return _gameboy(img, o)
    if look == "dither":
        return _dither(img, o)
    if look == "invert":
        return _invert(img, o)
    return img.convert("RGB")                                    # color


def _creative(img, look, amount=1.0):
    """The colour treatments. Each builds its full effect (amount 1.0 = as
    designed), then one linear blend scales it: below 1.0 fades back toward the
    untouched frame, above 1.0 extrapolates past it (Pillow clamps per pixel), so
    every step of the amount knob changes the picture."""
    base = img.convert("RGB")
    if look == "film":
        eff = ImageEnhance.Color(base).enhance(0.9).point(LUT["film"])
        eff = _noise(eff, 6 if base.width < 800 else 10)
    elif look == "faded":
        eff = ImageEnhance.Color(base).enhance(0.7).point(LUT["faded"])
    elif look in ("warm", "cool"):
        eff = base.point(LUT[look])
    elif look == "cross":
        eff = ImageEnhance.Color(base.point(LUT["cross"])).enhance(1.35)
    elif look == "vignette":
        eff = _darken_corners(ImageEnhance.Contrast(base).enhance(1.12))
    else:
        return base
    return eff if amount == 1.0 else Image.blend(base, eff, amount)


# ---------------------------------------------------------------- strange (stateless parts)
def _scale(img):
    """How much bigger than the 320 px viewfinder this frame is (1 live, ~5 still)."""
    return max(1.0, img.size[0] / 320.0)


# contour: hypsometric paper tints (low -> high) and ink
_TINTS = np.array([(64, 92, 78), (84, 118, 86), (112, 142, 96), (146, 166, 108),
                   (182, 186, 122), (206, 196, 140), (214, 186, 146), (204, 170, 138),
                   (196, 160, 136), (210, 190, 176), (230, 218, 206), (246, 242, 236)], np.uint8)
_INK, _INK_INDEX = (96, 66, 44), (52, 34, 22)


def _contour(img):
    s = _scale(img)
    if s > 1.8:                                                  # still: draw at ~1.6x the viewfinder, scale up (soft lines)
        w, h = img.size
        f = max(1, int(round(s / 1.6)))
        return _contour(img.resize((w // f, h // f), Image.BILINEAR)).resize((w, h), Image.BILINEAR)
    g = img.convert("L").filter(ImageFilter.BoxBlur(max(1, int(round(1.5 * s)))))
    a = np.asarray(ImageOps.autocontrast(g, cutoff=1))           # use every band, even in a dim room
    lv = (a // 22).astype(np.uint8)                              # 0..11 height bands
    edge = np.zeros(lv.shape, bool)
    edge[:, 1:] |= lv[:, 1:] != lv[:, :-1]
    edge[1:, :] |= lv[1:, :] != lv[:-1, :]
    out = _TINTS[np.minimum(lv, len(_TINTS) - 1)]
    idx = edge & (lv % 4 == 0)                                   # every 4th line is an index contour
    k = max(1, int(s))
    if k > 1:                                                    # thicken lines on the big still
        e = Image.fromarray(edge.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(2 * (k // 2) + 1))
        edge = np.asarray(e) > 0
    ie = Image.fromarray(idx.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(2 * k + 1))
    out[edge] = _INK
    out[np.asarray(ie) > 0] = _INK_INDEX
    return Image.fromarray(out)


def _hsv(img):
    return [np.asarray(c) for c in img.convert("RGB").convert("HSV").split()]


def _bearing(img, heading):
    """Rotate every hue by the compass heading (0 = north = true colour) and
    lift saturation a little so the turn is visible."""
    off = int(round((heading or 0.0) / 360.0 * 256)) % 256
    h, s, v = img.convert("RGB").convert("HSV").split()
    h = h.point([(i + off) % 256 for i in range(256)])
    s = s.point([min(255, int(i * 1.3)) for i in range(256)])
    return Image.merge("HSV", (h, s, v)).convert("RGB")


def pick_hue(img):
    """(hue 0..255, saturation floor) of the most colourful part of the frame's
    centre, or None if the centre is grey. The floor keeps a room's overall
    colour cast from passing as the chosen colour."""
    w, h = img.size
    c = img.convert("RGB").crop((w * 2 // 5, h * 2 // 5, w * 3 // 5, h * 3 // 5))
    hh, ss, vv = _hsv(c)
    ok = (ss > 60) & (vv > 30)
    if not ok.any():
        return None
    keep = ok & (ss >= np.percentile(ss[ok], 75))
    ang = hh[keep].astype(np.float32) * (2 * math.pi / 256)
    hue = int(round(math.atan2(np.sin(ang).mean(), np.cos(ang).mean()) / (2 * math.pi) * 256)) % 256
    return hue, int(max(70, 0.6 * float(np.median(ss[keep]))))


def _lone(img, pick):
    img = img.convert("RGB")
    grey = img.convert("L").convert("RGB")
    if pick is None:
        return grey
    hue, floor = pick
    hh, ss, _ = _hsv(img)
    dh = np.abs(((hh.astype(np.int16) - hue + 128) % 256) - 128)
    m = Image.fromarray((((dh < 11) & (ss > floor)) * 255).astype(np.uint8), "L")
    m = m.filter(ImageFilter.BoxBlur(max(1, int(_scale(img)))))
    return Image.composite(ImageEnhance.Color(img).enhance(1.3), grey, m)


def palette_of(img, colors=6):
    """A small P-mode palette image taken from a picture (for borrow)."""
    t = img.convert("RGB")
    t.thumbnail((96, 96))
    return t.quantize(colors=colors)


def _borrow(img, pal):
    if pal is None:
        return img.convert("RGB")
    return img.convert("RGB").quantize(palette=pal, dither=0).convert("RGB")


_FONT_DIRS = [os.path.expanduser("~/.local/share/cp0/fonts"), "/usr/share/fonts/truetype/dejavu",
              os.path.expanduser("~/Library/Fonts")]
_RAMP = " .,:-=+*o#%@"
_tiles = {}


def _glyph_tiles(cw, ch):
    """One L tile per ramp character, drawn in the device's own font."""
    if (cw, ch) not in _tiles:
        font = None
        for d in _FONT_DIRS:
            for n in ("JetBrainsMono-Bold.ttf", "DejaVuSansMono-Bold.ttf"):
                p = os.path.join(d, n)
                if os.path.exists(p):
                    font = ImageFont.truetype(p, max(6, int(ch * 1.05)))
                    break
            if font:
                break
        font = font or ImageFont.load_default()
        tiles = []
        for c in _RAMP:
            t = Image.new("L", (cw, ch), 0)
            if c != " ":
                ImageDraw.Draw(t).text((cw / 2, ch / 2), c, fill=255, font=font, anchor="mm")
            tiles.append(np.asarray(t))
        if len(_tiles) > 3:
            _tiles.clear()
        _tiles[(cw, ch)] = np.stack(tiles)
    return _tiles[(cw, ch)]


def _glyph(img):
    """Each 6x10 cell (at viewfinder scale) becomes a letter whose density is
    its brightness, coloured like the cell. Same letter grid live and on the
    still; the still just draws bigger letters."""
    img = img.convert("RGB")
    s = _scale(img)
    cw, ch = max(4, int(6 * s)), max(6, int(10 * s))
    w, h = img.size
    gw, gh = max(1, w // cw), max(1, h // ch)
    small = np.asarray(ImageOps.autocontrast(img.resize((gw, gh), Image.BOX), cutoff=1))
    s16 = small.astype(np.uint16)
    lum = (s16[..., 0] * 77 + s16[..., 1] * 150 + s16[..., 2] * 29) >> 8
    tiles = _glyph_tiles(cw, ch)
    idx = (lum * (len(_RAMP) - 1) + 127) // 255
    mask = tiles[idx].transpose(0, 2, 1, 3).reshape(gh * ch, gw * cw)
    col = np.minimum(255, s16 * 3 // 2 + 30)
    col = np.repeat(np.repeat(col, ch, 0), cw, 1)
    ink = (col * mask[..., None] // 255).astype(np.uint8)
    out = Image.new("RGB", (w, h))
    out.paste(Image.fromarray(ink), ((w - gw * cw) // 2, (h - gh * ch) // 2))
    return out


def apply(img, look, opts=None):
    """Stateless: apply a named look (with optional `opts`) to a PIL image and
    return RGB. "color" leaves the frame as is; unknown names are treated as
    "color". Temporal glitch looks act on this frame alone (use Fx for the real
    thing)."""
    if look == "color" or look not in ALL:
        return img.convert("RGB")
    if look in CLASSIC:
        return _classic(img, look, clean_opts(look, opts))
    if look in CREATIVE:
        return _creative(img, look, _amt(clean_opts(look, opts)))
    return Fx().apply(img, look, opts=opts)





# ---------------------------------------------------------------- strange (with memory)
class Fx:
    """Looks with memory. Call apply() for every viewfinder frame; call it with
    still=True for the full-size photo (it reuses the viewfinder history and
    does not advance it). The history lives at viewfinder size: tide holds 24
    frames (about 4 MB at 320x170) and only while tide is on.

    `sensor` is an optional callable -> {"pitch", "roll", "heading", "ax", "ay"}
    or None, polled only by pool and bearing."""

    TIDE_FRAMES = 24
    TIDE_RINGS = 12

    def __init__(self, sensor=None):
        self.sensor = sensor
        self.palette = None            # borrow: P image from the last photo
        self.t = 0.0
        self._look = None
        self.reset()

    def reset(self):
        self._buf = None               # tide: (N, h, w, 3) ring buffer
        self._ptr = self._filled = 0
        self._prev = None              # ghost: last luma
        self._acc = None               # ghost / pool: colour memory
        self._alpha = None             # ghost: how strong each ghost still is
        self._weight = None            # pool: where the colour has pooled (L image)
        self._hue = None               # lone: the surviving hue
        self._hue_set = False
        self._own_pal = None           # borrow: scene palette until a photo exists

    def _read(self):
        try:
            return self.sensor() if self.sensor else None
        except Exception:  # noqa: BLE001  a sensor hiccup must not break the frame
            return None

    def apply(self, img, look, still=False, opts=None):
        if not still:
            self.t += 1.0 / 12
        if look != self._look:
            self.reset()
            self._look = look
        img = img.convert("RGB")
        if look not in ALL or look == "color":
            return img
        if look in CLASSIC:
            return _classic(img, look, clean_opts(look, opts))
        if look in CREATIVE:
            return _creative(img, look, _amt(clean_opts(look, opts)))
        if look == "contour":
            return _contour(img)
        if look == "glyph":
            return _glyph(img)
        if look == "bearing":
            s = self._read() or {}
            hd = s.get("heading")
            return _bearing(img, hd if hd is not None else (self.t * 20) % 360)
        if look == "lone":
            if not self._hue_set:
                self._hue, self._hue_set = pick_hue(img), True
            return _lone(img, self._hue)
        if look == "borrow":
            pal = self.palette
            if pal is None:
                if self._own_pal is None:
                    self._own_pal = palette_of(img)
                pal = self._own_pal
            return _borrow(img, pal)
        if look == "tide":
            return self._tide(img, still)
        if look == "ghost":
            return self._ghost(img, still)
        if look == "pool":
            return self._pool(img, still)
        return img

    # tide: the centre is now; each ring outward is an older frame
    _rings_cache = {}

    def _rings(self, w, h):
        key = (w, h)
        if key not in self._rings_cache:
            y, x = np.mgrid[0:h, 0:w].astype(np.float32)
            cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
            d = np.hypot(x - cx, y - cy) / math.hypot(cx, cy)
            d += 0.03 * np.sin(6 * np.arctan2(y - cy, x - cx))   # a slight flower, so rings read as rings
            ring = np.clip((d * self.TIDE_RINGS * 1.1).astype(np.int32), 0, self.TIDE_RINGS - 1)
            yy, xx = np.mgrid[0:h, 0:w].astype(np.int32)
            self._rings_cache.clear()
            self._rings_cache[key] = (ring, yy, xx)
        return self._rings_cache[key]

    def _tide(self, img, still):
        if still:
            if self._buf is None:
                return img
            small = self._tide_frame()
            w, h = img.size
            ring, _, _ = self._rings(small.shape[1], small.shape[0])
            centre = Image.fromarray(((ring == 0) * 255).astype(np.uint8)).resize((w, h), Image.BILINEAR)
            return Image.composite(img, Image.fromarray(small).resize((w, h), Image.BILINEAR), centre)
        a = np.asarray(img)
        if self._buf is None or self._buf.shape[1:3] != a.shape[:2]:
            self._buf = np.empty((self.TIDE_FRAMES,) + a.shape, np.uint8)
            self._ptr = self._filled = 0
        self._buf[self._ptr] = a
        self._ptr = (self._ptr + 1) % self.TIDE_FRAMES
        self._filled = min(self.TIDE_FRAMES, self._filled + 1)
        return Image.fromarray(self._tide_frame())

    def _tide_frame(self):
        n, h, w = self._buf.shape[:3]
        ring, yy, xx = self._rings(w, h)
        step = self.TIDE_FRAMES // self.TIDE_RINGS
        age = np.minimum(ring * step, self._filled - 1)
        slot = (self._ptr - 1 - age) % n
        return self._buf[slot, yy, xx]

    # ghost: moving things leave a colour afterimage; the still world is grey
    def _ghost(self, img, still):
        if still:
            grey = ImageEnhance.Brightness(img.convert("L")).enhance(0.8).convert("RGB")
            if self._acc is None:
                return grey
            size = img.size
            acc = Image.fromarray(self._acc).resize(size, Image.BILINEAR)
            alpha = Image.fromarray(self._alpha).resize(size, Image.BILINEAR)
            return Image.composite(acc, grey, alpha)
        cur = np.asarray(img)
        lum = np.asarray(img.convert("L").filter(ImageFilter.BoxBlur(1)), dtype=np.int16)
        if self._prev is None or self._prev.shape != lum.shape:
            self._prev = lum
            self._acc = cur.copy()
            self._alpha = np.zeros(lum.shape, np.uint8)
        moved = np.abs(lum - self._prev) > 14
        self._prev = lum
        self._acc[moved] = cur[moved]
        self._alpha = np.maximum((self._alpha.astype(np.uint16) * 236 >> 8).astype(np.uint8),
                                 moved.astype(np.uint8) * 255)
        grey = (lum * 13 >> 4).astype(np.uint16)[..., None]
        a = self._alpha.astype(np.uint16)[..., None]
        out = (grey * (255 - a) + self._acc.astype(np.uint16) * a) // 255
        return Image.fromarray(out.astype(np.uint8))

    # pool: colour runs toward the low side and collects there; the high side drains
    # POOL_AXES maps accel (x, y) to screen (right, down). Flip a sign if the
    # colour runs uphill on a device.
    POOL_AXES = (1.0, -1.0)

    def _pool(self, img, still):
        if still:
            if self._acc is None:
                return img
            size = img.size
            acc = Image.fromarray(self._acc).resize(size, Image.BILINEAR)
            wt = self._weight.resize(size, Image.BILINEAR)
            grey = img.convert("L").convert("RGB")
            return Image.composite(Image.blend(img, acc, 0.6), grey, wt)
        cur = np.asarray(img)
        h, w = cur.shape[:2]
        s = self._read() or {}
        gx = s.get("ax")
        gy = s.get("ay")
        if gx is None or gy is None:                            # no IMU: a slow sway
            gx, gy = 3.0 * math.sin(self.t * 0.7), 2.0 * math.cos(self.t * 0.5)
        dx = max(-1.0, min(1.0, gx * self.POOL_AXES[0] / 5.0))     # ~30 degrees of tilt = full flow
        dy = max(-1.0, min(1.0, gy * self.POOL_AXES[1] / 5.0))
        if self._acc is None or self._acc.shape != cur.shape:
            self._acc = cur.copy()
        acc = self._acc
        for c, k in ((0, 6.0), (1, 4.0), (2, 2.0)):              # red runs fastest
            sx, sy = int(round(dx * k)), int(round(dy * k))
            if sx or sy:
                acc[..., c] = np.roll(acc[..., c], (sy, sx), axis=(0, 1))
        self._acc = ((acc.astype(np.uint16) * 3 + cur) >> 2).astype(np.uint8)
        # low side keeps its colour, high side goes grey
        yv = np.linspace(-1, 1, h, dtype=np.float32)[:, None]
        xv = np.linspace(-1, 1, w, dtype=np.float32)[None, :]
        mag = max(0.15, math.hypot(dx, dy))
        ramp = (xv * dx + yv * dy) / mag                        # +1 at the low edge
        wt = np.clip(0.5 + ramp * 0.5 * min(1.0, mag * 2.5) + 0.25 * (1 - min(1.0, mag * 2.5)), 0, 1)
        self._weight = Image.fromarray((wt * 255).astype(np.uint8), "L")
        grey = np.asarray(img.convert("L"), dtype=np.uint16)[..., None]
        wa = (wt * 255).astype(np.uint16)[..., None]
        mix = (cur.astype(np.uint16) * 2 + self._acc.astype(np.uint16) * 3) // 5
        out = (mix * wa + grey * (255 - wa)) // 255
        return Image.fromarray(out.astype(np.uint8))
