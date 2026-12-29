"""A classical CAN data frame (11-bit identifier), field by field."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 88)
x0, y0, h = 4, 22, 24
cells = [("", "1", 6), ("ID", "11", 52), ("ctl", "7", 30), ("data", "0–64", 74),
         ("CRC", "16", 50), ("ACK", "2", 24), ("EOF", "7", 34)]
x = x0
spans = {}
for lab, bits, w in cells:
    sub = lab in ("ID",)
    d.rectangle([x, y0, x + w, y0 + h], fill=(70, 70, 70) if sub else (35, 35, 35),
                outline=WHITE if sub else MID)
    if lab:
        text(d, (x + w // 2, y0 + h // 2), lab, size=11, color=WHITE, anchor="mm")
    text(d, (x + w // 2, y0 - 4), bits, size=10, color=DIM, anchor="md")
    spans[lab or "sof"] = (x, x + w)
    x += w
# SOF label
text(d, (x0, y0 + h + 4), "SOF", size=10, color=MID)
# arbitration bracket: SOF + ID + RTR (first bit of ctl)
a0, a1 = spans["sof"][0], spans["ID"][1] + 5
d.line([(a0, y0 + h + 20), (a1, y0 + h + 20)], fill=ACCENT)
d.line([(a0, y0 + h + 16), (a0, y0 + h + 20)], fill=ACCENT)
d.line([(a1, y0 + h + 16), (a1, y0 + h + 20)], fill=ACCENT)
text(d, (a0, y0 + h + 24), "arbitration", size=10, color=ACCENT)
text(d, (288, y0 + h + 4), "ctl = RTR, IDE, r0, DLC", size=10, color=MID, anchor="ra")
text(d, (288, y0 + h + 24), "stuff bits not shown", size=10, color=DIM, anchor="ra")
save(im, "can-bus-frame")
