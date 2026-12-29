"""LoRa chirps on a frequency/time plot: two plain up-chirps (preamble), then two
data symbols that start part-way up the band and wrap around at the top edge."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 112)
x0, top, bot = 22, 16, 76          # plot area: frequency runs bottom (low) to top (high)
S = 60                             # one symbol in px
span = bot - top

# band edges and axis
d.line([(x0, top), (x0 + 4 * S + 4, top)], fill=DIM)
d.line([(x0, bot), (x0 + 4 * S + 4, bot)], fill=DIM)
d.line([(x0 - 4, bot + 2), (x0 - 4, top - 2)], fill=MID)
text(d, (x0 - 8, top - 2), "f", size=11, color=MID, anchor="ra")
text(d, (x0 + 4 * S + 6, bot - 6), "t", size=11, color=MID)


def chirp(xs, offset, color):
    """One symbol: a line rising across the band, starting `offset` (0..1) up and wrapping."""
    wrap_x = xs + (1 - offset) * S
    d.line([(xs, bot - offset * span), (wrap_x, top)], fill=color, width=2)
    if offset > 0:
        d.line([(wrap_x, top), (wrap_x, bot)], fill=DIM)          # the jump back to the bottom
        d.line([(wrap_x, bot), (xs + S, bot - offset * span)], fill=color, width=2)


chirp(x0, 0.0, MID)
chirp(x0 + S, 0.0, MID)
chirp(x0 + 2 * S, 0.5, WHITE)
chirp(x0 + 3 * S, 0.25, WHITE)
for i in range(1, 4):
    d.line([(x0 + i * S, bot + 3), (x0 + i * S, bot + 7)], fill=DIM)

# start-point markers on the data symbols
for k, off in ((2, 0.5), (3, 0.25)):
    cx, cy = x0 + k * S, bot - off * span
    d.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], outline=ACCENT, width=2)

text(d, (x0 + S, bot + 10), "preamble", size=10, color=MID, anchor="ma")
text(d, (x0 + 3 * S, bot + 10), "data symbols", size=10, color=WHITE, anchor="ma")
text(d, (x0 + 3 * S, bot + 23), "start point = value", size=10, color=ACCENT, anchor="ma")
text(d, (x0 + S, bot + 23), "plain up-chirps", size=10, color=DIM, anchor="ma")
save(im, "lora-chirp")
