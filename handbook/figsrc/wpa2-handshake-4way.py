"""The WPA2 four-way handshake: four messages between client and access point."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 134)

lx, rx = 40, 250
top = 20
# two vertical lifelines
d.line([(lx, top), (lx, 128)], fill=DIM)
d.line([(rx, top), (rx, 128)], fill=DIM)
text(d, (lx, 6), "client", size=10, color=WHITE, anchor="ma")
text(d, (rx, 6), "AP", size=10, color=WHITE, anchor="ma")

msgs = [
    (1, "right", "ANonce"),
    (2, "left", "SNonce + MIC"),
    (3, "right", "GTK + install"),
    (4, "left", "ack"),
]
y = top + 16
for n, direction, label in msgs:
    if direction == "right":
        xa, xb = lx, rx
    else:
        xa, xb = rx, lx
    d.line([(xa, y), (xb, y)], fill=WHITE, width=1)
    # arrowhead
    dx = 5 if xb > xa else -5
    d.line([(xb, y), (xb - dx, y - 3)], fill=WHITE)
    d.line([(xb, y), (xb - dx, y + 3)], fill=WHITE)
    text(d, ((lx + rx) / 2, y - 11), label, size=9, color=MID, anchor="ma")
    text(d, (lx - 6, y), str(n), size=9, color=ACCENT, anchor="rm")
    y += 26
save(im, "wpa2-handshake-4way")
