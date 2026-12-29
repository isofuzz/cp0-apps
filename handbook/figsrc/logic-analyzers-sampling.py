"""The same clock seen at two sample rates: enough samples, and too few."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fig import *  # noqa: F401,F403

im, d = canvas(294, 116)
X0, X1 = 70, 290
P = 20.0                                    # clock period, px


def sig(x):
    return 1 if ((x - X0) % P) < P / 2 else 0


def trace(y, levels, color, width=1):
    hi, lo = y, y + 14
    prev = None
    for x, v in levels:
        yy = hi if v else lo
        if prev is not None and prev[1] != v:
            d.line([(x, hi), (x, lo)], fill=color, width=width)
        if prev is not None:
            d.line([(prev[0], hi if prev[1] else lo), (x, hi if prev[1] else lo)], fill=color, width=width)
        prev = (x, v)


rows = [("signal", 8, None), ("8 per cycle", 40, 2.5), ("1.3 per cycle", 82, 15.0)]
for label, y, step in rows:
    text(d, (4, y + 2), label, size=10, color=WHITE if step is None else MID)
    if step is None:
        trace(y, [(x, sig(x)) for x in range(X0, X1 + 1)], WHITE)
        continue
    # sample points on the true signal
    xs = []
    x = X0 + 1.0
    while x <= X1:
        xs.append(x)
        x += step
    for x in xs:
        d.ellipse([x - 1.5, y - 8 - 1.5, x + 1.5, y - 8 + 1.5], fill=ACCENT if step > 5 else MID)
    # reconstruction: hold each sample until the next
    lv = []
    for i, x in enumerate(xs):
        v = sig(x)
        nx = xs[i + 1] if i + 1 < len(xs) else X1
        lv += [(int(x), v), (int(nx), v)]
    trace(y, lv, WHITE if step < 5 else ACCENT)
text(d, (X0, 104), "too few samples: a wrong, slower clock", size=10, color=ACCENT)
save(im, "logic-analyzers-sampling")
