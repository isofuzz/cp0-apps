"""First Fresnel zone: the ellipse around a line-of-sight path, and an obstacle cutting into it."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 96)
ax, bx, y = 22, 272, 40                 # antenna tips and the path height
R = 20                                  # zone radius at the midpoint, px
ground = 86

# masts
for x in (ax, bx):
    d.line([(x, y), (x, ground)], fill=MID, width=2)
    d.line([(x - 5, y - 6), (x, y), (x + 5, y - 6)], fill=MID)
d.line([(4, ground), (290, ground)], fill=DIM)

# the zone: r(x) = R * 2*sqrt(t(1-t)) with t along the path
top, bot = [], []
for px in range(ax, bx + 1):
    t = (px - ax) / (bx - ax)
    r = R * 2 * math.sqrt(max(t * (1 - t), 0))
    top.append((px, y - r))
    bot.append((px, y + r))
d.line(top, fill=MID)
d.line(bot, fill=MID)
d.line([(ax, y), (bx, y)], fill=WHITE)              # line of sight

# an obstacle (a roof or a hill) that clears the line but not the zone
hx0, hx1, hpeak = 150, 214, y + 9
d.polygon([(hx0, ground), (hx0 + 10, hpeak), (hx1 - 10, hpeak), (hx1, ground)],
          outline=ACCENT, fill=(60, 50, 0))

text(d, (147, 2), "line of sight is clear", size=10, color=WHITE, anchor="ma")
text(d, (106, y + 26), "first Fresnel zone", size=10, color=MID, anchor="ma")
text(d, (hx1 + 6, ground - 14), "obstacle", size=10, color=ACCENT)
save(im, "propagation-fresnel")
