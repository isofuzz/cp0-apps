"""The same five bits keyed three ways: amplitude (OOK), frequency (FSK), phase (BPSK)."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 122)
bits = "10110"
LX = 36                                  # left label column
X0, X1 = LX, 290
bw = (X1 - X0) / len(bits)
CYC = 3                                  # carrier cycles per bit at the base frequency

# bit labels and dividers
for i, b in enumerate(bits):
    x = X0 + i * bw
    text(d, (x + bw / 2, 2), b, size=12, color=WHITE, bold=True, anchor="ma")
    d.line([(x, 18), (x, 120)], fill=(40, 40, 40))
d.line([(X1, 18), (X1, 120)], fill=(40, 40, 40))


def wave(yc, amp, fn):
    """fn(bit, t_in_bit) -> (amplitude 0..1, cycles per bit, phase offset)."""
    pts = []
    for px in range(int(X0), int(X1) + 1):
        i = min(int((px - X0) / bw), len(bits) - 1)
        t = (px - X0 - i * bw) / bw
        a, cyc, ph = fn(bits[i], t)
        tg = (px - X0) / bw                # global time in bits, keeps phase continuous for FSK
        if cyc is None:
            y = yc
        else:
            phase = 2 * math.pi * (i * CYC + t * cyc) if cyc != CYC else 2 * math.pi * tg * CYC
            y = yc - amp * a * math.sin(phase + ph)
        pts.append((px, y))
    d.line(pts, fill=WHITE, width=1)


rows = [("OOK", 38, lambda b, t: (1, CYC, 0) if b == "1" else (0, None, 0)),
        ("FSK", 70, lambda b, t: (1, CYC * 2, 0) if b == "1" else (1, CYC, 0)),
        ("PSK", 102, lambda b, t: (1, CYC, math.pi / 2) if b == "1" else (1, CYC, -math.pi / 2))]
for name, yc, fn in rows:
    text(d, (2, yc - 7), name, size=11, color=MID)
    wave(yc, 11, fn)
save(im, "modulation-keying")
