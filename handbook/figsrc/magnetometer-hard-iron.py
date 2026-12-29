"""Hard-iron offset: x/y readings of a magnetometer turned flat trace a circle
whose centre is shifted away from the origin by the device's own field."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 128)
ox, oy = 74, 70                        # origin of the x/y plot
r = 30
cx, cy = ox + 52, oy - 22              # shifted centre (the offset)

# axes
d.line([(ox - 50, oy), (ox + 110, oy)], fill=DIM)
d.line([(ox, oy + 50), (ox, oy - 64)], fill=DIM)
text(d, (ox + 112, oy - 6), "x", size=10, color=MID)
text(d, (ox + 4, oy - 66), "y", size=10, color=MID)

# ideal circle around the origin (dotted)
for k in range(0, 360, 12):
    a = math.radians(k)
    d.point((ox + r * math.cos(a), oy + r * math.sin(a)), fill=MID)
    d.point((ox + r * math.cos(a) + 1, oy + r * math.sin(a)), fill=MID)

# measured circle (white dots, as samples)
for k in range(0, 360, 15):
    a = math.radians(k)
    x, y = cx + r * math.cos(a), cy + r * math.sin(a)
    d.ellipse([x - 1.5, y - 1.5, x + 1.5, y + 1.5], fill=WHITE)

# offset arrow
d.line([(ox, oy), (cx, cy)], fill=ACCENT, width=2)
ang = math.atan2(cy - oy, cx - ox)
tip = (cx, cy)
b1 = (cx - 7 * math.cos(ang) + 4 * math.sin(ang), cy - 7 * math.sin(ang) - 4 * math.cos(ang))
b2 = (cx - 7 * math.cos(ang) - 4 * math.sin(ang), cy - 7 * math.sin(ang) + 4 * math.cos(ang))
d.polygon([tip, b1, b2], fill=ACCENT)

tx = 196
text(d, (tx, 14), "measured", size=10, color=WHITE)
text(d, (tx, 26), "(device turned", size=10, color=MID)
text(d, (tx, 38), "flat, 360°)", size=10, color=MID)
text(d, (tx, 60), "offset", size=10, color=ACCENT)
text(d, (tx, 72), "= hard iron", size=10, color=MID)
text(d, (tx, 94), "dotted: Earth's", size=10, color=MID)
text(d, (tx, 106), "field alone", size=10, color=MID)
save(im, "magnetometer-hard-iron")
