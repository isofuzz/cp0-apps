"""Guesses per second: the Zero's CPU vs one RTX 4090, fast hash vs slow hash.
Log scale, so each gridline is 1000x. Zero MD5 ~ its measured single-core
OpenSSL MD5 rate (5.8M/s); 4090 from hashcat v6.2.6 benchmarks (Chick3nman),
bcrypt at cost 5."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 128)
# (label, guesses/sec, colour)
bars = [
    ("MD5, Zero", 5.8e6, MID),
    ("MD5, 4090", 164e9, WHITE),
    ("bcrypt, 4090", 184e3, ACCENT),
]
X0, X1 = 92, 288                        # plot area
LO, HI = 1e3, 1e12                      # 10^3 .. 10^12 guesses/s
Y0, H = 22, 26                          # first bar top, bar pitch


def xof(v):
    f = (math.log10(v) - math.log10(LO)) / (math.log10(HI) - math.log10(LO))
    return X0 + f * (X1 - X0)


# gridlines every 1000x
for e in range(3, 13, 3):
    x = xof(10 ** e)
    d.line([(x, 16), (x, Y0 + 3 * H)], fill=(45, 45, 45))
    text(d, (x, Y0 + 3 * H + 1), "10^%d" % e, size=9, color=DIM, anchor="ma")

for i, (lab, v, col) in enumerate(bars):
    y = Y0 + i * H
    text(d, (X0 - 4, y + 4), lab, size=10, color=MID, anchor="ra")
    d.rectangle([X0, y, xof(v), y + 11], fill=col)

text(d, (X0, 4), "guesses per second", size=10, color=MID)
save(im, "passwords-hashes-rates")
