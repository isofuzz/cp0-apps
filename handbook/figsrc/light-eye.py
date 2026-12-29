"""Luminosity functions: photopic V(lambda) (cones, peak 555 nm) and scotopic
V'(lambda) (rods, peak 507 nm). Gaussian fits, good to a few percent near the peaks."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 116)
x0, x1, y0, y1 = 14, 284, 12, 88           # plot box
L0, L1 = 380, 720                          # nm


def X(nm):
    return x0 + (nm - L0) / (L1 - L0) * (x1 - x0)


def Y(v):
    return y1 - v * (y1 - y0)


def photopic(nm):
    l = nm / 1000.0
    return 1.019 * math.exp(-285.4 * (l - 0.559) ** 2)


def scotopic(nm):
    l = nm / 1000.0
    return 0.992 * math.exp(-321.9 * (l - 0.503) ** 2)


d.line([(x0, y1), (x1, y1)], fill=DIM)
for nm in (400, 500, 600, 700):
    d.line([(X(nm), y1), (X(nm), y1 + 3)], fill=DIM)
    text(d, (X(nm), y1 + 6), "%d nm" % nm, size=10, color=MID, anchor="ma")

sc = [(X(n), Y(scotopic(n))) for n in range(L0, L1 + 1)]
ph = [(X(n), Y(photopic(n))) for n in range(L0, L1 + 1)]
d.line(sc, fill=MID, width=1)
d.line(ph, fill=WHITE, width=2)
d.line([(X(555), Y(1.0)), (X(555), y1)], fill=ACCENT)
text(d, (X(625), Y(0.8)), "day, cones", size=10, color=WHITE)
text(d, (X(625), Y(0.8) + 12), "peak 555 nm", size=10, color=MID)
text(d, (x0, Y(0.8)), "night, rods", size=10, color=MID)
text(d, (x0, Y(0.8) + 12), "peak 507", size=10, color=MID)
save(im, "light-eye")
