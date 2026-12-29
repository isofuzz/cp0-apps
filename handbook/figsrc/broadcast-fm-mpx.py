"""broadcast-fm: the FM stereo multiplex baseband, 0-60 kHz."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 112)
x0, x1, base, top = 10, 284, 80, 22
kmax = 60.0


def X(khz):
    return x0 + (x1 - x0) * khz / kmax


d.line([(x0, base), (x1, base)], fill=DIM)
for k in (0, 15, 19, 38, 57):
    d.line([(X(k), base), (X(k), base + 3)], fill=DIM)
    text(d, (X(k), base + 6), str(k), size=10, color=MID, anchor="ma")

# L+R, 0-15 kHz
d.rectangle([X(0.05), top + 8, X(15), base], outline=WHITE, fill=(40, 40, 40))
text(d, (X(7.5), top + 26), "L+R", size=11, color=WHITE, bold=True, anchor="ma")
# pilot
d.line([(X(19), top + 30), (X(19), base)], fill=WHITE, width=2)
text(d, (X(19), top + 16), "pilot", size=10, color=MID, anchor="ma")
# L-R sidebands around a suppressed 38 kHz carrier
d.rectangle([X(23), top + 22, X(37.4), base], outline=WHITE, fill=(40, 40, 40))
d.rectangle([X(38.6), top + 22, X(53), base], outline=WHITE, fill=(40, 40, 40))
for y in range(top + 6, base, 4):
    d.line([(X(38), y), (X(38), y + 1)], fill=DIM)
text(d, (X(30.2), top + 36), "L−R", size=11, color=WHITE, bold=True, anchor="ma")
text(d, (X(45.8), top + 36), "L−R", size=11, color=WHITE, bold=True, anchor="ma")
# RDS
d.rectangle([X(55.6), base - 14, X(58.4), base], outline=ACCENT, fill=ACCENT)
text(d, (X(57), base - 28), "RDS", size=10, color=ACCENT, bold=True, anchor="ma")
text(d, (x0, 2), "after the FM demodulator, 0–60 kHz", size=10, color=MID)
save(im, "broadcast-fm-mpx")
