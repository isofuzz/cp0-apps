"""TLS 1.3 full handshake: one round trip, everything after ServerHello encrypted."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 124)
XC, XS = 22, 272                       # client and server lifelines
text(d, (XC, 1), "client", size=11, color=WHITE, bold=True, anchor="ma")
text(d, (XS, 1), "server", size=11, color=WHITE, bold=True, anchor="ma")
d.line([(XC, 16), (XC, 108)], fill=DIM)
d.line([(XS, 16), (XS, 108)], fill=DIM)


def msg(y, label, right, color):
    """Label on its own row, arrow 13 px below it, sloping down 5 px."""
    text(d, ((XC + XS) // 2, y), label, size=10, color=color, anchor="ma")
    ya = y + 13
    xa, xb = (XC + 3, XS - 3) if right else (XS - 3, XC + 3)
    d.line([(xa, ya), (xb, ya + 5)], fill=color, width=1)
    s = -1 if right else 1
    d.polygon([(xb, ya + 5), (xb + 6 * s, ya + 2), (xb + 6 * s, ya + 8)], fill=color)


msg(15, "ClientHello: key share, SNI", True, MID)
msg(38, "ServerHello: key share", False, MID)
msg(61, "Certificate, Verify, Finished", False, ACCENT)
msg(84, "Finished, then app data", True, ACCENT)
text(d, ((XC + XS) // 2, 111), "yellow: encrypted", size=10, color=DIM, anchor="ma")
save(im, "tls-handshake")
