"""The 802.11 MAC header: a data frame's three common addresses and their roles."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 110)

# a row of header fields, widths roughly to scale (bytes)
fields = [("FC", 2), ("Dur", 2), ("Addr1", 6), ("Addr2", 6),
          ("Addr3", 6), ("Seq", 2)]
x0, y0, h = 6, 20, 24
total = sum(w for _, w in fields)
usable = 282
x = x0
boxes = {}
for name, w in fields:
    bw = usable * w / total
    accent = name.startswith("Addr")
    d.rectangle([x, y0, x + bw, y0 + h], outline=WHITE if accent else DIM, width=1)
    text(d, (x + bw / 2, y0 + h / 2), name, size=9,
         color=WHITE if accent else MID, anchor="mm")
    boxes[name] = (x, x + bw)
    x += bw

text(d, (x0, 6), "header (then payload, then FCS)", size=9, color=MID)

# call-outs for the three addresses
notes = [("Addr1", "receiver"), ("Addr2", "sender"), ("Addr3", "the AP (BSSID)")]
ty = y0 + h + 10
for i, (name, lab) in enumerate(notes):
    xa, xb = boxes[name]
    cx = (xa + xb) / 2
    yy = ty + i * 16
    d.line([(cx, y0 + h), (cx, yy + 4)], fill=DIM)
    text(d, (cx, yy + 5), lab, size=10, color=MID, anchor="ma")
save(im, "wifi-frames-header")
