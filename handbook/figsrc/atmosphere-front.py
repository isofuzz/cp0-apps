"""A barograph trace (schematic): slow fall ahead of a low, sharp turn as the
cold front passes, steady rise behind it."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 118)
x0, x1, y0, y1 = 34, 286, 10, 92          # plot box

# grid: hPa lines
for i, lab in enumerate(("1016", "1008", "1000")):
    y = y0 + 8 + i * 32
    d.line([(x0, y), (x1, y)], fill=DIM)
    text(d, (x0 - 4, y), lab, size=10, color=MID, anchor="rm")
# day ticks
for i, lab in enumerate(("day 1", "day 2", "day 3")):
    x = x0 + 10 + i * 84
    d.line([(x, y1), (x, y1 + 3)], fill=DIM)
    text(d, (x, y1 + 6), lab, size=10, color=MID)


def p_at(t):
    """pressure (hPa) at t in 0..1 across the plot."""
    tf = 0.55                               # front passage
    if t < tf:
        return 1014 - 16 * (t / tf) ** 1.4
    return 998 + 18 * (1 - math.exp(-(t - tf) / 0.16))


def y_of(p):
    return y0 + 8 + (1016 - p) * 4


pts = []
for k in range(0, 301):
    t = k / 300
    pts.append((x0 + t * (x1 - x0), y_of(p_at(t))))
d.line(pts, fill=WHITE, width=2)

xf = x0 + 0.55 * (x1 - x0)
d.line([(xf, y0), (xf, y1)], fill=ACCENT)
text(d, (xf + 4, y0 + 2), "cold front", size=10, color=ACCENT)
text(d, (x0 + 14, y0 + 52), "falling ahead", size=10, color=MID)
text(d, (xf + 50, y0 + 52), "rising behind", size=10, color=MID)
save(im, "atmosphere-front")
