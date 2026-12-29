"""The Espressif family: chip, core, radios. RISC-V cores in the accent colour."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

rows = [
    ("ESP8266", "1× L106", False, "Wi-Fi 4"),
    ("ESP32", "2× LX6", False, "Wi-Fi 4, BT, BLE"),
    ("ESP32-S2", "1× LX7", False, "Wi-Fi 4"),
    ("ESP32-S3", "2× LX7", False, "Wi-Fi 4, BLE 5"),
    ("ESP32-C3", "1× RISC-V", True, "Wi-Fi 4, BLE 5"),
    ("ESP32-C6", "RISC-V", True, "Wi-Fi 6, BLE 5, 15.4"),
    ("ESP32-H2", "1× RISC-V", True, "BLE 5, 15.4"),
    ("ESP32-C5", "RISC-V", True, "Wi-Fi 6 2.4+5, BLE, 15.4"),
]
pitch = 12.5
top = 16
h = int(top + pitch * len(rows) + 2)
im, d = canvas(294, h)
cols = (2, 66, 132)
for x, head in zip(cols, ("chip", "cores", "radios")):
    text(d, (x, 2), head, size=10, color=MID)
d.line([(0, 14), (293, 14)], fill=DIM)
for i, (chip, core, riscv, radios) in enumerate(rows):
    y = top + pitch * i
    text(d, (cols[0], y), chip, size=10, color=WHITE, bold=True)
    text(d, (cols[1], y), core, size=10, color=ACCENT if riscv else MID)
    text(d, (cols[2], y), radios, size=10, color=MID)
save(im, "esp32-family")
