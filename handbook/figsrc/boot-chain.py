"""Raspberry Pi boot chain (pre-Pi 4): the GPU runs the first three stages, then the Arm cores."""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 112)

# two lanes: GPU on top, Arm below
text(d, (2, 14), "GPU", size=10, color=MID)
text(d, (2, 76), "Arm", size=10, color=MID)
d.line([(28, 46), (290, 46)], fill=DIM)


def box(x, y, w, label, col=WHITE):
    d.rectangle([x, y, x + w, y + 22], outline=col)
    text(d, (x + w / 2, y + 11), label, size=10, color=col, anchor="mm")


def arrow(x1, y1, x2, y2, col=MID):
    d.line([(x1, y1), (x2, y2)], fill=col)
    a = math.atan2(y2 - y1, x2 - x1)
    for s in (-0.5, 0.5):
        d.line([(x2, y2), (x2 - 5 * math.cos(a + s), y2 - 5 * math.sin(a + s))], fill=col)


box(30, 8, 40, "ROM", MID)
arrow(71, 19, 80, 19)
box(81, 8, 78, "bootcode.bin")
arrow(160, 19, 169, 19)
box(170, 8, 62, "start.elf")
text(d, (201, 34), "config.txt  .dtb", size=10, color=MID, anchor="mt")

arrow(201, 46, 120, 68, ACCENT)
text(d, (214, 52), "releases Arm", size=10, color=ACCENT)

box(62, 70, 74, "kernel8.img")
arrow(137, 81, 154, 81)
box(155, 70, 62, "systemd")
text(d, (99, 96), "cmdline.txt", size=10, color=MID, anchor="mt")
text(d, (186, 96), "PID 1", size=10, color=MID, anchor="mt")
save(im, "boot-chain")
