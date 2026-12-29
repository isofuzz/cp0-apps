"""Bus map of the CardputerZero: which bus from the RP3A0 reaches which part."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

rows = [
    ("I2C1", "keys, codec, clock, gauge, IMU, IOE"),
    ("SPI0", "screen, cap radio, NFC cap"),
    ("USB", "hub: USB-A, USB-C, EXT, Ethernet"),
    ("SDIO", "Wi-Fi + Bluetooth chip"),
    ("SD", "microSD card (boot)"),
    ("CSI", "camera, IMX219"),
    ("I2S", "codec: speaker, mic, jack"),
    ("UART", "Grove or EXT pins"),
    ("GPIO", "IR LED, IR receiver"),
]
pitch = 12.4
top = 4
h = int(top * 2 + pitch * len(rows))
im, d = canvas(294, h)

bx0, bx1 = 2, 50
d.rectangle([bx0, top, bx1, h - top - 1], outline=WHITE, width=1)
text(d, ((bx0 + bx1) / 2, h / 2 - 7), "RP3A0", size=11, color=WHITE, bold=True, anchor="mm")
text(d, ((bx0 + bx1) / 2, h / 2 + 7), "4× A53", size=10, color=MID, anchor="mm")

for i, (bus, what) in enumerate(rows):
    y = top + pitch * i + pitch / 2
    d.line([(bx1, y), (bx1 + 10, y)], fill=MID)
    text(d, (bx1 + 13, y), bus, size=10, color=WHITE, bold=True, anchor="lm")
    text(d, (bx1 + 48, y), what, size=10, color=MID, anchor="lm")

save(im, "inside-the-zero-buses")
