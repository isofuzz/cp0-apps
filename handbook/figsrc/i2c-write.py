"""An I2C write of one byte: who drives SDA in each part of the transfer."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 92)
U = 13                                   # px per bit
x0, y0, h = 17, 24, 26
cells = [("S", 1, "c"), ("address", 7, "c"), ("W", 1, "c"), ("A", 1, "t"),
         ("data", 8, "c"), ("A", 1, "t"), ("P", 1, "c")]
x = x0
for lab, n, who in cells:
    w = n * U
    if who == "t":
        d.rectangle([x, y0, x + w, y0 + h], fill=ACCENT, outline=BLACK)
        text(d, (x + w // 2, y0 + h // 2), lab, size=11, color=BLACK, bold=True, anchor="mm")
    else:
        d.rectangle([x, y0, x + w, y0 + h], fill=(40, 40, 40), outline=MID)
        text(d, (x + w // 2, y0 + h // 2), lab, size=11, color=WHITE, anchor="mm")
    if n > 1:
        text(d, (x + w // 2, y0 - 4), "%d bits" % n, size=10, color=DIM, anchor="md")
    x += w
text(d, (x0, y0 + h + 10), "S, P: start and stop  W: write (0)", size=10, color=MID)
d.rectangle([x0, y0 + h + 28, x0 + 9, y0 + h + 37], fill=ACCENT)
text(d, (x0 + 14, y0 + h + 26), "target pulls SDA low to acknowledge", size=10, color=MID)
save(im, "i2c-write")
