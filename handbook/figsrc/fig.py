"""Shared drawing kit for the handbook's figures.

Each figsrc/<name>.py draws one figure and saves book/fig/<name>.png. Run them all:
    uv run --with pillow python3 figsrc/build.py
Figures are drawn for the Zero's screen: at most 294 px wide, black background,
grey strokes, white for the thing the figure is about, one accent at most.
"""
import os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "book", "fig")
FONTS = os.path.join(HERE, "..", "fonts")
MAXW = 294

BLACK, WHITE, MID, DIM = (0, 0, 0), (235, 235, 235), (150, 150, 150), (80, 80, 80)
ACCENT = (255, 214, 10)
GREEN = (120, 200, 140)


def font(size=11, bold=False):
    return ImageFont.truetype(os.path.join(FONTS, "Sans-Bold.ttf" if bold else "Sans-Regular.ttf"), size)


def canvas(w, h):
    w = min(w, MAXW)
    im = Image.new("RGB", (w, h), BLACK)
    return im, ImageDraw.Draw(im)


def text(d, xy, s, size=11, color=MID, bold=False, anchor="la"):
    d.text(xy, s, font=font(size, bold), fill=color, anchor=anchor)


def save(im, name):
    os.makedirs(OUT, exist_ok=True)
    im.save(os.path.join(OUT, name + ".png"))
