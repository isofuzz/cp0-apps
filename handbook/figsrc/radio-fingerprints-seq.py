"""Linking random MACs: the sequence number keeps counting and the IE fingerprint stays the same."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 112)
cols = [(6, "random MAC"), (128, "seq"), (178, "IE fingerprint")]
for x, lab in cols:
    text(d, (x, 4), lab, size=10, color=MID)
d.line([(6, 18), (288, 18)], fill=DIM)

rows = [("7a:1f:c2:90:3e:51", "1530", "a3f0"),
        ("7a:1f:c2:90:3e:51", "1531", "a3f0"),
        ("d6:44:08:b7:12:9c", "1534", "a3f0"),
        ("26:e9:5a:01:c3:7d", "1537", "a3f0")]
y = 24
for mac, seq, fp in rows:
    text(d, (6, y), mac, size=11, color=MID)
    text(d, (128, y), seq, size=11, color=WHITE, bold=True)
    text(d, (178, y), fp, size=11, color=WHITE)
    y += 16
# bracket tying the rows together
x = 226
d.line([(x, 28), (x + 6, 28), (x + 6, 82), (x, 82)], fill=ACCENT)
text(d, (x + 11, 48), "one", size=10, color=ACCENT)
text(d, (x + 11, 60), "device", size=10, color=ACCENT)
text(d, (6, 94), "new address, same counter and same capabilities", size=10, color=MID)
save(im, "radio-fingerprints-seq")
