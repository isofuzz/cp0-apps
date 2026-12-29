"""ads-b: the 112-bit extended squitter (DF17). Field widths are not to scale."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 92)
# (label, px width, bits, what, highlighted)
fields = [("DF", 34, "5", "17", False), ("CA", 30, "3", "", False),
          ("ICAO", 70, "24", "address", True), ("ME", 100, "56", "type + data", True),
          ("PI", 52, "24", "parity", False)]
x, y0, y1 = 4, 22, 46
for name, w, bits, what, hot in fields:
    col = WHITE if hot else MID
    d.rectangle([x, y0, x + w - 2, y1], outline=col, fill=(40, 40, 40))
    text(d, (x + w / 2 - 1, y0 + 6), name, size=11, color=col, bold=hot, anchor="ma")
    text(d, (x + w / 2 - 1, y1 + 4), bits + " bits" if w > 50 else bits, size=10, color=MID, anchor="ma")
    if what:
        text(d, (x + w / 2 - 1, y1 + 20), what, size=10, color=WHITE if hot else MID, anchor="ma")
    x += w
text(d, (4, 2), "an ADS-B frame: 112 bits in 112 µs", size=10, color=MID)
save(im, "ads-b-frame")
