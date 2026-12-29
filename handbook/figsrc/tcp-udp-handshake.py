"""TCP three-way handshake: SYN, SYN-ACK, ACK between two time lines."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 124)
xl, xr, ytop, ybot = 34, 260, 20, 116

text(d, (xl, 3), "client", size=10, color=MID, anchor="ma")
text(d, (xr, 3), "server", size=10, color=MID, anchor="ma")
d.line([(xl, ytop), (xl, ybot)], fill=DIM)
d.line([(xr, ytop), (xr, ybot)], fill=DIM)


def arrow(x1, y1, x2, y2, col=WHITE):
    d.line([(x1, y1), (x2, y2)], fill=col, width=1)
    a = math.atan2(y2 - y1, x2 - x1)
    for s in (-0.45, 0.45):
        d.line([(x2, y2), (x2 - 7 * math.cos(a + s), y2 - 7 * math.sin(a + s))], fill=col)


rows = [(xl, xr, 26, "SYN  seq=x"),
        (xr, xl, 56, "SYN+ACK  seq=y ack=x+1"),
        (xl, xr, 86, "ACK  ack=y+1")]
for x1, x2, y, lab in rows:
    arrow(x1, y, x2, y + 18)
    text(d, ((xl + xr) / 2, y - 2), lab, size=10, color=WHITE, anchor="mb")

text(d, ((xl + xr) / 2, ybot - 2), "connection established", size=10, color=MID, anchor="mb")
save(im, "tcp-udp-handshake")
