"""NEC frame: a 9 ms/4.5 ms leader, then 32 bits where the gap length sets 0 vs 1."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 104)
base = 54          # idle line (carrier off)
high = 34          # carrier-on level
x = 6


def burst(w):
    """draw a carrier-on mark of width w px, return new x."""
    global x
    d.rectangle([x, high, x + w, base], outline=WHITE, fill=WHITE)
    x += w


def gap(w):
    global x
    d.line([(x, base), (x + w, base)], fill=DIM)
    x += w


text(d, (6, 2), "NEC frame (carrier on = block)", size=10, color=MID)

# leader: 9 ms mark, 4.5 ms space (drawn to scale-ish, compressed)
burst(26)
d.line([(6, base + 2), (32, base + 2)], fill=ACCENT)
text(d, (6, base + 4), "9ms", size=9, color=ACCENT)
gap(14)
d.line([(32, base + 2), (46, base + 2)], fill=ACCENT)
text(d, (33, base + 4), "4.5ms", size=9, color=ACCENT)

# a few bits: short mark, then short gap = 0 or long gap = 1
bits = [0, 1, 1, 0, 1]
for b in bits:
    burst(4)
    gap(5 if b == 0 else 13)
# trailing mark
burst(4)

text(d, (150, base + 20), "short gap = 0", size=9, color=MID)
text(d, (150, base + 32), "long gap  = 1", size=9, color=MID)
text(d, (6, base + 20), "32 bits: addr, /addr, cmd, /cmd", size=9, color=DIM)

save(im, "infrared-nec")
