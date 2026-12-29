#!/usr/bin/env python3
"""Render a chapter exactly as the reader pages it, as one contact sheet PNG.

    uv run --with pillow python3 handbook/tools/pages.py CHAPTER_ID [OUT.png] [--size 15]

Pages are 320x170 (the Zero's screen), shown at 2x, two per row.
"""
import os
import sys

os.environ["CP0_HEADLESS"] = "1"
os.environ.setdefault("CP0_SHOT", "/tmp/handbook-pages-last.png")
HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
sys.path.insert(0, APP)
sys.path.insert(0, os.path.join(APP, "..", "sdk", "python"))

import cp0  # noqa: E402
cp0.FONT_DIRS.insert(0, os.path.join(APP, "..", "sdk", "fonts"))
import book  # noqa: E402
import main  # noqa: E402
from PIL import Image  # noqa: E402


def pages(cid, size=15):
    app = cp0.App("handbook-pages")
    hb = main.Handbook(app)
    hb.F = book.Fonts(size)
    if cid not in hb.index:
        sys.exit("no chapter %r (ids: %s)" % (cid, ", ".join(c.id for c in hb.order)))
    ch = hb.index[cid]
    L = hb.lines(ch)
    out, top, last = [], 0, hb._last_top(L, cp0.H - 2)
    while True:
        end = hb.draw_page(ch, L, top, cp0.H - 2)
        out.append(app.img.copy())
        if end >= len(L) or top >= last:
            break
        top = min(max(top + 1, end - 1), last)
    app.running = False
    return out


def main_():
    args = [a for a in sys.argv[1:]]
    size = 15
    if "--size" in args:
        i = args.index("--size")
        size = int(args[i + 1])
        del args[i:i + 2]
    if not args:
        sys.exit(__doc__)
    cid = args[0]
    dst = args[1] if len(args) > 1 else "/tmp/handbook-%s.png" % cid
    ims = pages(cid, size)
    cols = 2
    rows = (len(ims) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * 650, rows * 350), (40, 40, 40))
    for i, im in enumerate(ims):
        sheet.paste(im.resize((640, 340), Image.LANCZOS), ((i % cols) * 650, (i // cols) * 350))
    sheet.save(dst)
    print("%d pages -> %s" % (len(ims), dst))


if __name__ == "__main__":
    main_()
