"""BLE's 40 channels across 2.4 GHz, with the three advertising channels
(37, 38, 39) sitting outside Wi-Fi channels 1, 6 and 11."""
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


# Wi-Fi 1/6/11: 22 MHz wide humps
for ch, c in ((1, 2412), (6, 2437), (11, 2462)):
    a, b = fx(c - 11), fx(c + 11)
    d.rounded_rectangle([a, 22, b, base], radius=6, outline=DIM, fill=(28, 28, 28))
    text(d, ((a + b) / 2, 26), "Wi-Fi %d" % ch, size=10, color=MID, anchor="ma")

# BLE channels: 2402 + 2k MHz, k = 0..39 (RF channel index)
adv = {0: "37", 12: "38", 39: "39"}
for k in range(40):
    x = fx(2402 + 2 * k)
    if k in adv:
        d.line([(x, base - 46), (x, base)], fill=ACCENT, width=2)
        text(d, (x, base - 60), adv[k], size=10, color=ACCENT, anchor="ma", bold=True)
    else:
        d.line([(x, base - 12), (x, base)], fill=WHITE)
d.line([(x0, base), (x1, base)], fill=MID)
for f, anc in ((2400, "la"), (2440, "ma"), (2480, "ma")):
    text(d, (fx(f), base + 4), str(f), size=10, color=MID, anchor=anc)
text(d, (x1, base + 18), "MHz", size=10, color=DIM, anchor="ra")
text(d, (x0, base + 18), "37 data channels, 3 advertising", size=10, color=WHITE)
save(im, "ble-channels")
