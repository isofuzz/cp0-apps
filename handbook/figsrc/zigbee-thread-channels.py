"""IEEE 802.15.4 channels 11-26 at 2.4 GHz against Wi-Fi 1, 6 and 11; the
channels in the gaps (15, 20, 25, 26) are marked."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 104)
F0, F1 = 2400, 2484
x0, x1 = 10, 284
base = 70


def fx(mhz):
    return x0 + (mhz - F0) * (x1 - x0) / (F1 - F0)


for ch, c in ((1, 2412), (6, 2437), (11, 2462)):
    a, b = fx(c - 11), fx(c + 11)
    d.rounded_rectangle([a, 22, b, base], radius=6, outline=DIM, fill=(28, 28, 28))
    text(d, ((a + b) / 2, 26), "Wi-Fi %d" % ch, size=10, color=MID, anchor="ma")

clear = {15, 20, 25, 26}
for k in range(11, 27):
    c = 2405 + 5 * (k - 11)
    a, b = fx(c - 1), fx(c + 1)            # about 2 MHz wide
    col = ACCENT if k in clear else WHITE
    h = 30 if k in clear else 14
    d.rectangle([a, base - h, b, base], fill=col)
    if k in clear:
        text(d, ((a + b) / 2, base - h - 13), str(k), size=10, color=ACCENT, anchor="ma", bold=True)
d.line([(x0, base), (x1, base)], fill=MID)
for f, anc in ((2400, "la"), (2440, "ma"), (2480, "ma")):
    text(d, (fx(f), base + 4), str(f), size=10, color=MID, anchor=anc)
text(d, (x1, base + 18), "MHz", size=10, color=DIM, anchor="ra")
text(d, (x0, base + 18), "channels 11–26, 5 MHz apart", size=10, color=WHITE)
save(im, "zigbee-thread-channels")
