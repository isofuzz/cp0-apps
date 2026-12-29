"""OOK: a carrier keyed on and off, PT2262-style bits (short-long = 0, long-short = 1)."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 92)
bits = "0110"
T = 9                                   # one short unit in px
x0, ytop, ybot = 6, 18, 52
x = x0
segs = []                               # (x_start, x_end, on)
for b in bits:
    on1, off1 = (1, 3) if b == "0" else (3, 1)
    segs += [(x, x + on1 * T, True), (x + on1 * T, x + (on1 + off1) * T, False)]
    x += (on1 + off1) * T
    if b != bits[-1] or True:
        pass
# carrier drawn as a sine inside each on-segment, flat line elsewhere
mid = (ytop + ybot) // 2
for xs, xe, on in segs:
    if on:
        pts = [(xx, mid - (ybot - ytop) / 2 * math.sin((xx - xs) * 1.6)) for xx in range(xs, xe + 1)]
        d.line(pts, fill=WHITE, width=1)
    else:
        d.line([(xs, mid), (xe, mid)], fill=DIM, width=1)
# bit labels and brackets
x = x0
for b in bits:
    w = 4 * T
    d.line([(x + 1, ybot + 8), (x + w - 2, ybot + 8)], fill=DIM)
    text(d, (x + w // 2, ybot + 12), b, size=12, color=WHITE, bold=True, anchor="ma")
    x += w
text(d, (x0, 2), "carrier on = pulse", size=10, color=MID)
text(d, (x + 8, mid - 14), "short + long = 0", size=10, color=MID)
text(d, (x + 8, mid + 2), "long + short = 1", size=10, color=MID)
save(im, "ook")
