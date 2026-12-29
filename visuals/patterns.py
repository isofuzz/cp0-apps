"""patterns: the visuals the screen app paints onto the HDMI canvas.

Each pattern is a small function draw(surface, ctx) that paints one frame. They
are deliberately simple and data-driven so they're easy to read, tweak and add
to -- the knobs live in PALETTES and the PATTERNS list at the top of this file,
and the live state (time, reactive level, tilt) arrives in `ctx`.

Keep them cheap: vector draws over per-pixel Python. The one per-pixel effect
(plasma) is computed at low resolution with numpy and scaled up, so it stays
light enough for the CM0 even at 1080p.
"""
import math

import pygame

try:
    import numpy as _np
except Exception:  # noqa: BLE001
    _np = None


# ------- palettes: named lists of (r,g,b) stops, cycled through -------------
PALETTES = {
    "neon":   [(255, 0, 160), (0, 220, 255), (150, 60, 255)],
    "sunset": [(255, 94, 58), (255, 170, 40), (120, 40, 140)],
    "matrix": [(0, 255, 90), (0, 140, 60), (10, 40, 20)],
    "ice":    [(120, 200, 255), (60, 110, 230), (220, 240, 255)],
    "fire":   [(255, 230, 80), (255, 120, 0), (180, 20, 10)],
}
PALETTE_ORDER = list(PALETTES)


def _lerp(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)


def ramp(palette, x):
    """A colour from the palette at position x in [0,1] (wraps)."""
    x = x % 1.0
    n = len(palette)
    i = x * n
    a = palette[int(i) % n]
    b = palette[(int(i) + 1) % n]
    r, g, bb = _lerp(a, b, i - int(i))
    return (int(max(0, min(255, r))), int(max(0, min(255, g))), int(max(0, min(255, bb))))


class Ctx:
    """What a pattern gets each frame: size, time, reactive level (0..1,
    e.g. audio/beat), tilt (tx,ty in -1..1 from the IMU) and the palette."""

    def __init__(self, w, h, t, level, tilt, palette):
        self.w, self.h, self.t = w, h, t
        self.level = level
        self.tilt = tilt
        self.palette = palette


# --------------------------------------------------------------- patterns
def bars(surface, c):
    """Vertical bars that pulse -- an audio-visualiser look."""
    surface.fill((6, 6, 14))
    n = 24
    bw = c.w / n
    for i in range(n):
        phase = i / n
        amp = 0.15 + 0.85 * (0.5 + 0.5 * math.sin(c.t * 3 + phase * 9)) * (0.4 + c.level)
        bh = min(c.h, amp * c.h)
        col = ramp(c.palette, phase + c.t * 0.05)
        x = i * bw + c.tilt[0] * 20
        pygame.draw.rect(surface, col, (x + 2, c.h - bh, bw - 4, bh))


def rings(surface, c):
    """Concentric rings breathing from the centre."""
    surface.fill((4, 4, 10))
    cx, cy = c.w / 2 + c.tilt[0] * 60, c.h / 2 + c.tilt[1] * 60
    maxr = math.hypot(c.w, c.h) / 2
    step = 34
    pulse = 1 + 0.5 * c.level
    r = (c.t * 60) % step
    k = 0
    while r < maxr:
        col = ramp(c.palette, k * 0.12 - c.t * 0.1)
        pygame.draw.circle(surface, col, (int(cx), int(cy)), int(r * pulse), 3)
        r += step
        k += 1


def grid(surface, c):
    """A synthwave perspective grid scrolling toward a tilting horizon."""
    surface.fill((10, 2, 24))
    horizon = c.h * (0.45 + c.tilt[1] * 0.1)
    col = ramp(c.palette, 0.1)
    glow = ramp(c.palette, 0.5)
    pygame.draw.rect(surface, (col[0] // 4, col[1] // 4, col[2] // 6), (0, 0, c.w, int(horizon)))
    # vanishing-point verticals
    vp = c.w / 2 + c.tilt[0] * 120
    for i in range(-10, 11):
        x = c.w / 2 + i * (c.w / 12)
        pygame.draw.line(surface, col, (vp, horizon), (x, c.h), 2)
    # horizontals marching forward
    for j in range(1, 16):
        f = (j + (c.t * 1.5) % 1) / 16.0
        y = horizon + (c.h - horizon) * (f * f)
        pygame.draw.line(surface, glow, (0, y), (c.w, y), 1 + int(2 * c.level))


def orbits(surface, c):
    """Dots swinging around the centre, faster with the level."""
    surface.fill((3, 3, 8))
    cx, cy = c.w / 2, c.h / 2
    n = 90
    for i in range(n):
        a = c.t * (0.6 + c.level * 1.5) + i * (math.pi * 2 / n)
        rad = (0.15 + 0.35 * math.sin(i * 0.3 + c.t)) * min(c.w, c.h)
        x = cx + math.cos(a) * rad + c.tilt[0] * 40
        y = cy + math.sin(a) * rad * 0.6 + c.tilt[1] * 40
        col = ramp(c.palette, i / n + c.t * 0.1)
        pygame.draw.circle(surface, col, (int(x), int(y)), 2 + int(3 * c.level))


def plasma(surface, c):
    """Classic plasma, computed low-res with numpy and scaled up (cheap)."""
    if _np is None:
        return rings(surface, c)
    pw, ph = 160, 90
    xs = _np.linspace(0, math.pi * 4, pw)
    ys = _np.linspace(0, math.pi * 4, ph)
    gx, gy = _np.meshgrid(xs, ys)
    t = c.t
    v = (_np.sin(gx + t) + _np.sin(gy * 0.8 - t * 0.7)
         + _np.sin((gx + gy) * 0.5 + t) + _np.sin(_np.hypot(gx - 6, gy - 4) - t * 1.3))
    v = (v + 4) / 8.0                       # -> 0..1
    v = (v + c.level * 0.3) % 1.0
    pal = c.palette
    # map the 0..1 field onto the palette, vectorised
    idx = (v * len(pal)) % len(pal)
    lo = idx.astype(int)
    fr = (idx - lo)[..., None]
    arr = _np.array(pal, dtype=float)
    a = arr[lo % len(pal)]
    b = arr[(lo + 1) % len(pal)]
    rgb = (a + (b - a) * fr).astype("uint8")           # ph x pw x 3
    small = pygame.image.frombuffer(_np.transpose(rgb, (1, 0, 2)).copy(), (pw, ph), "RGB")
    surface.blit(pygame.transform.scale(small, (c.w, c.h)), (0, 0))


# name -> function, and the order the app cycles through. Add a pattern here.
PATTERNS = [
    ("plasma", plasma),
    ("grid", grid),
    ("bars", bars),
    ("rings", rings),
    ("orbits", orbits),
]
PATTERN_NAMES = [n for n, _ in PATTERNS]


def by_name(name):
    for n, fn in PATTERNS:
        if n == name:
            return fn
    return PATTERNS[0][1]
