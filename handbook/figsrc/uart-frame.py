"""One 8N1 UART frame: the letter A (0x41), least significant bit first."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 90)
HI, LO = 22, 48
T = 22                                  # px per bit
x0 = 20
bits = [1, 0, 0, 0, 0, 0, 1, 0]         # 0x41, LSB first
levels = [(1, "idle")] + [(0, "start")] + [(b, str(i)) for i, b in enumerate(bits)] + [(1, "stop"), (1, "idle")]
x = x0 - T // 2 - 4
prev = None
for k, (lv, lab) in enumerate(levels):
    w = T if lab not in ("idle",) else T // 2 + 4
    yy = HI if lv else LO
    subject = lab not in ("idle",)
    col = WHITE if subject else MID
    if prev is not None and prev != yy:
        d.line([(x, HI), (x, LO)], fill=WHITE)
    d.line([(x, yy), (x + w, yy)], fill=col, width=2 if subject else 1)
    if subject:
        d.line([(x, LO + 6), (x, LO + 10)], fill=DIM)
        c = ACCENT if lab in ("start", "stop") else WHITE
        if lab in ("start", "stop"):
            text(d, (x + w // 2, LO + 12), lab, size=10, color=ACCENT, anchor="ma")
        else:
            text(d, (x + w // 2, LO + 12), str(lv), size=11, color=WHITE, bold=True, anchor="ma")
            text(d, (x + w // 2, 4), "d" + lab, size=10, color=DIM, anchor="ma")
    prev = yy
    x += w
d.line([(x - T // 2 - 4, LO + 6), (x - T // 2 - 4, LO + 10)], fill=DIM)
text(d, (MAXW // 2, 76), "A = 0x41, sent low bit first", size=10, color=MID, anchor="ma")
save(im, "uart-frame")
