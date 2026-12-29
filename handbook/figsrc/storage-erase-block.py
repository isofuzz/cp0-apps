"""Flash write amplification: changing one page means copying a whole erase block."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 96)
N, CW, CH, X0 = 16, 15, 16, 46


def block(y, label, fill_idx=None, old=False, new_idx=None):
    text(d, (2, y + 3), label, size=10, color=MID)
    for i in range(N):
        x = X0 + i * CW
        if new_idx is not None and i == new_idx:
            d.rectangle([x, y, x + CW - 3, y + CH], fill=ACCENT)
        elif old:
            d.rectangle([x, y, x + CW - 3, y + CH], outline=DIM)
        else:
            d.rectangle([x, y, x + CW - 3, y + CH], fill=(120, 120, 120))


block(8, "block A")
x5 = X0 + 5 * CW
d.rectangle([x5, 8, x5 + CW - 3, 8 + CH], fill=BLACK, outline=ACCENT)
text(d, (X0 + 5 * CW + 6, 27), "one page changes", size=10, color=ACCENT, anchor="ma")
block(44, "block B", new_idx=5)
text(d, (X0, 64), "15 pages copied + 1 new written", size=10, color=WHITE)
text(d, (X0, 80), "then all of block A is erased", size=10, color=MID)
save(im, "storage-erase-block")
