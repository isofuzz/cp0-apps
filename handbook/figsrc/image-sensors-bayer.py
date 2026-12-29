"""Bayer mosaic: RGGB 2x2 tiles over a pixel grid, one colour per pixel."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 112)
S = 20                      # cell size
x0, y0 = 10, 10
N = 5
cols = {"R": (200, 80, 70), "G": (90, 170, 100), "B": (80, 110, 210)}
# muted fills so the figure stays in the book's grey palette; the letters carry it
for r in range(N):
    for c in range(N):
        ch = ("R", "G")[c % 2] if r % 2 == 0 else ("G", "B")[c % 2]
        fill = tuple(int(v * 0.45) for v in cols[ch])
        x, y = x0 + c * S, y0 + r * S
        d.rectangle([x, y, x + S - 2, y + S - 2], fill=fill)
        text(d, (x + S // 2 - 1, y + S // 2 - 1), ch, size=11, color=WHITE, anchor="mm")
# outline one 2x2 tile
d.rectangle([x0 - 2, y0 - 2, x0 + 2 * S, y0 + 2 * S], outline=ACCENT, width=2)

tx = x0 + N * S + 16
text(d, (tx, 14), "one tile:", size=11, color=WHITE)
text(d, (tx, 28), "2 green, 1 red, 1 blue", size=10, color=MID)
text(d, (tx, 52), "the pattern repeats", size=10, color=MID)
text(d, (tx, 64), "across all 8 million", size=10, color=MID)
text(d, (tx, 76), "pixels", size=10, color=MID)
save(im, "image-sensors-bayer")
