"""Band chart: the ITU bands from LF to SHF on a log axis, and where the Zero's radios sit."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

W, H = 294, 134
im, d = canvas(W, H)
F0, F1 = 3e4, 3e10                      # LF .. SHF, six decades
X0, X1 = 4, W - 4


def fx(f):
    return X0 + (X1 - X0) * (math.log10(f) - math.log10(F0)) / (math.log10(F1) - math.log10(F0))


# ITU band cells
names = ["LF", "MF", "HF", "VHF", "UHF", "SHF"]
ytop, ycell = 2, 16
for i, n in enumerate(names):
    a, b = fx(F0 * 10 ** i), fx(F0 * 10 ** (i + 1))
    d.rectangle([a, ytop, b, ytop + ycell], outline=DIM)
    text(d, ((a + b) / 2, ytop + 3), n, size=10, color=MID, anchor="ma")
# edge labels under the cells
edges = ["30k", "300k", "3M", "30M", "300M", "3G", "30G"]
for i, e in enumerate(edges):
    x = fx(F0 * 10 ** i)
    anchor = "la" if i == 0 else ("ra" if i == len(edges) - 1 else "ma")
    text(d, (x, ytop + ycell + 2), e, size=10, color=DIM, anchor=anchor)


def bar(y, f_lo, f_hi, label, color, lx=None):
    a, b = fx(f_lo), fx(f_hi)
    d.line([(a, y), (b, y)], fill=color, width=3)
    d.line([(a, y - 3), (a, y + 3)], fill=color)
    d.line([(b, y - 3), (b, y + 3)], fill=color)
    text(d, (lx if lx is not None else a, y - 14), label, size=10, color=color)


bar(50, 0.5e6, 1.766e9, "rtl-sdr  0.5 MHz to 1.77 GHz", WHITE, lx=fx(0.5e6))
bar(74, 1e6, 6e9, "hackrf  1 MHz to 6 GHz", MID, lx=fx(1e6))

# single radios as ticks with labels below, staggered
ticks = [                                # (freq, label, row, anchor)
    (125e3, "125k tags", 0, "ma"),
    (13.56e6, "nfc", 0, "ma"),
    (433.92e6, "sub-ghz", 0, "ra"),
    (915e6, "lora", 1, "ra"),
    (1575.42e6, "gps", 2, "ra"),
    (2.44e9, "2.4 g", 1, "la"),
    (5.5e9, "5 g", 0, "la"),
]
base = 88
for f, label, row, anchor in ticks:
    x = fx(f)
    y = base + 8 + row * 11
    d.line([(x, base), (x, y - 1 if anchor == "ma" else y + 6)], fill=ACCENT)
    dx = {"ra": -3, "la": 3, "ma": 0}[anchor]
    text(d, (x + dx, y), label, size=10, color=ACCENT, anchor=anchor)
d.line([(X0, base), (X1, base)], fill=DIM)
save(im, "waves-and-frequency-bands")
