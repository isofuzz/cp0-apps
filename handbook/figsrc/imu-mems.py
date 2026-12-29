"""MEMS accelerometer: a proof mass on folded springs, comb fingers forming capacitors."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 112)

# anchors (fixed frame) left and right
d.rectangle([8, 38, 20, 74], outline=MID)
d.rectangle([194, 38, 206, 74], outline=MID)
text(d, (6, 80), "anchor", size=10, color=DIM)
text(d, (43, 66), "spring", size=10, color=DIM, anchor="ma")

# proof mass
mx0, mx1, my0, my1 = 66, 148, 42, 70
d.rectangle([mx0, my0, mx1, my1], outline=WHITE, width=2)
text(d, ((mx0 + mx1) // 2, (my0 + my1) // 2), "mass", size=11, color=WHITE, anchor="mm")


def spring(xa, xb, y):
    pts, n = [], 8
    for i in range(n + 1):
        x = xa + (xb - xa) * i / n
        dy = 0 if i in (0, n) else (-6 if i % 2 else 6)
        pts.append((x, y + dy))
    d.line(pts, fill=MID, width=1)


spring(20, mx0, 56)
spring(mx1, 194, 56)

# comb fingers: moving fingers hang off the mass, fixed fingers from the frame
for i in range(5):
    x = mx0 + 8 + i * 17
    d.line([(x, my0), (x, 20)], fill=WHITE, width=2)          # moving, up
    d.line([(x, my1), (x, 92)], fill=WHITE, width=2)          # moving, down
    xf = x + 7
    d.line([(xf, 12), (xf, 34)], fill=DIM, width=2)           # fixed, top
    d.line([(xf, 78), (xf, 100)], fill=DIM, width=2)          # fixed, bottom
d.line([(mx0, 12), (mx1 + 8, 12)], fill=DIM, width=2)
d.line([(mx0, 100), (mx1 + 8, 100)], fill=DIM, width=2)

# acceleration arrow (accent)
ax = 224
d.line([(ax, 56), (ax + 36, 56)], fill=ACCENT, width=2)
d.polygon([(ax + 42, 56), (ax + 34, 51), (ax + 34, 61)], fill=ACCENT)
text(d, (ax + 20, 40), "accel.", size=10, color=MID, anchor="ma")
text(d, (162, 6), "fixed", size=10, color=DIM)
text(d, (162, 94), "fixed", size=10, color=DIM)
save(im, "imu-mems")
