"""Input thresholds: 5 V TTL vs a Raspberry Pi GPIO (3.3 V, not 5 V tolerant)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 120)
Y0, Y5 = 104, 8                       # y of 0 V and 5 V
def y(v):
    return Y0 - (Y0 - Y5) * v / 5.0

# volt axis
for v in (0, 0.8, 2.0, 3.3, 5.0):
    d.line([(34, y(v)), (38, y(v))], fill=DIM)
    text(d, (31, y(v)), ("%g V" % v), size=10, color=MID, anchor="rm")
d.line([(38, y(0)), (38, y(5))], fill=DIM)


def bar(x, w, low, high, top, label, over=None):
    # low zone, forbidden zone, high zone
    d.rectangle([x, y(low), x + w, y(0)], outline=MID, fill=(30, 30, 30))
    d.rectangle([x, y(high), x + w, y(low)], outline=DIM, fill=BLACK)
    for yy in range(int(y(high)) + 3, int(y(low)), 4):
        d.line([(x + 2, yy), (x + w - 2, yy)], fill=DIM)
    d.rectangle([x, y(top), x + w, y(high)], outline=WHITE, fill=(70, 70, 70))
    if over is not None:
        d.rectangle([x, y(over), x + w, y(top)], outline=ACCENT, fill=BLACK)
        for k in range(int(y(over)) + 3, int(y(top)), 4):
            d.line([(x + 2, k), (x + w - 2, k)], fill=ACCENT)
    text(d, (x + w // 2, Y0 + 3), label, size=10, color=WHITE, anchor="ma")


bar(50, 34, 0.8, 2.0, 5.0, "TTL in")
bar(130, 34, 0.9, 1.6, 3.3, "Pi in", over=5.0)
text(d, (172, y(4.2)), "above 3.3 V:", size=10, color=ACCENT, anchor="lm")
text(d, (172, y(4.2) + 12), "damage", size=10, color=ACCENT, anchor="lm")
text(d, (172, y(2.5)), "reads 1", size=10, color=WHITE, anchor="lm")
text(d, (172, y(1.25)), "undefined", size=10, color=MID, anchor="lm")
text(d, (172, y(0.45)), "reads 0", size=10, color=MID, anchor="lm")
save(im, "logic-levels-thresholds")
