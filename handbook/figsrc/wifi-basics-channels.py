"""2.4 GHz: thirteen channels 5 MHz apart, each 20 MHz wide, so only 1/6/11 don't overlap."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 104)

# x axis: channel centres 1..13, 5 MHz apart. Map channel -> px.
left, right = 14, 286
base = 78                               # baseline y
chans = list(range(1, 14))
# channel 1 centre 2412, spacing 5 MHz -> use channel number directly
def cx(ch):
    return left + (ch - 1) * (right - left) / 12.0

# faint hump for every channel, bright for 1/6/11
halfw = (cx(3) - cx(1))                 # 20 MHz ~ 4 channels wide half-span approx
def hump(ch, color, h):
    c = cx(ch)
    pts = []
    for px in range(int(c - halfw), int(c + halfw) + 1):
        t = (px - c) / halfw
        y = base - h * max(0.0, 1 - t * t)
        pts.append((px, y))
    d.line(pts, fill=color, width=1)

for ch in chans:
    if ch not in (1, 6, 11):
        hump(ch, DIM, 20)
for ch in (1, 6, 11):
    hump(ch, WHITE, 34)

# baseline + channel ticks and numbers
d.line([(left, base), (right, base)], fill=MID)
for ch in chans:
    c = cx(ch)
    big = ch in (1, 6, 11)
    d.line([(c, base), (c, base + 3)], fill=WHITE if big else DIM)
    if big or ch in (3, 8, 13):
        text(d, (c, base + 5), str(ch), size=9,
             color=WHITE if big else MID, anchor="ma")

text(d, (left, 6), "2.4 GHz, channels 1-13", size=10, color=MID)
text(d, (cx(1), base - 44), "1", size=11, color=ACCENT, bold=True, anchor="ma")
text(d, (cx(6), base - 44), "6", size=11, color=ACCENT, bold=True, anchor="ma")
text(d, (cx(11), base - 44), "11", size=11, color=ACCENT, bold=True, anchor="ma")
save(im, "wifi-basics-channels")
