"""MIFARE Classic 1K memory: 16 sectors of 4 blocks, with sector 0 opened up."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 140)

# left: the 16-sector stack, 4 blocks per row
x0, y0 = 8, 18
cellw, cellh = 9, 5
text(d, (x0, 2), "16 sectors × 4 blocks", size=10, color=MID)
for s in range(16):
    y = y0 + s * (cellh + 2)
    for b in range(4):
        x = x0 + b * (cellw + 2)
        col = (ACCENT if b == 3 else WHITE) if s == 0 else DIM
        d.rectangle([x, y, x + cellw, y + cellh], outline=col)
# pointer from sector 0 to the blow-up
d.line([(x0 + 4 * (cellw + 2) + 2, y0 + 2), (128, y0 + 2)], fill=MID)

# right: sector 0 blown up into its 4 blocks, label left, contents right
bx, by = 132, 16
bw, bh = 156, 24
rows = [
    ("block 0", "UID + maker data", WHITE),
    ("block 1", "data", WHITE),
    ("block 2", "data", WHITE),
    ("trailer", "key A, access, key B", ACCENT),
]
for i, (lbl, desc, col) in enumerate(rows):
    y = by + i * (bh + 4)
    d.rectangle([bx, y, bx + bw, y + bh], outline=col)
    text(d, (bx + 5, y + 5), lbl, size=10, color=col, bold=True)
    text(d, (bx + 56, y + 6), desc, size=10, color=MID)
text(d, (bx, 127), "sector 0, each block 16 bytes", size=10, color=DIM)

save(im, "mifare-classic-layout")
