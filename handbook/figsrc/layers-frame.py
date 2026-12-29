"""The Ethernet II frame: preamble, two MACs, EtherType, payload, FCS (not to scale)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 92)

# (label, bytes, width px, shown to software?)
fields = [("preamble", "8", 50, False), ("dst MAC", "6", 48, True),
          ("src MAC", "6", 48, True), ("type", "2", 32, True),
          ("payload", "46–1500", 78, True), ("FCS", "4", 30, False)]
x0, y0, h = 4, 26, 24
x = x0
spans = []
for name, size, w, seen in fields:
    col = WHITE if seen else DIM
    d.rectangle([x, y0, x + w, y0 + h], outline=col, width=1)
    text(d, (x + w / 2, y0 + h / 2), name, size=10, color=col if seen else MID, anchor="mm")
    text(d, (x + w / 2, y0 + h + 5), size, size=10, color=MID, anchor="ma")
    spans.append((x, x + w))
    x += w

# bracket over the part a capture tool shows
xa, xb = spans[1][0], spans[4][1]
d.line([(xa, 18), (xa, 22)], fill=MID)
d.line([(xb, 18), (xb, 22)], fill=MID)
d.line([(xa, 18), (xb, 18)], fill=MID)
text(d, ((xa + xb) / 2, 4), "what the OS and tcpdump see", size=10, color=WHITE, anchor="ma")

text(d, (x0, 74), "bytes; grey parts are removed by the card", size=10, color=MID)
save(im, "layers-frame")
