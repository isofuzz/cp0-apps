"""cp0widgets: reusable visual components for CardputerZero apps (import cp0widgets).

The house style is black & white with one amber accent: black background, white
marks, grey for rules/hints, amber (ACCENT) for the one thing that matters. These
helpers draw that look so new apps match the stock ones. They come from existing
apps (the wifi radar, the sensors dashboard, the chat log), with a light
instrument-panel flair (oscilloscope graticules, mixing-console tick meters,
segment readouts, status lamps, bracket frames) borrowed from the grammar of ATC
displays and bench gear -- all OPTIONAL: every flair is a default-off keyword, so
existing callers draw exactly as before. Turn it on where it adds life, leave it
off where plain is better (text-heavy and counter-surveillance screens stay sober).

    import cp0, cp0widgets as w
    app = cp0.App("demo")
    while app.running:
        app.keys()
        app.clear(); app.title("demo")
        w.compass(app, 80, 90, 36, 63)
        w.big_number(app, 170, 50, "24.6", unit="C", label="temp")
        app.show()

Every function takes the cp0.App as its first argument and draws onto it with
the App's own primitives (app.text / app.rect / app.line / app.draw), so they
compose freely with your own drawing and with cp0's built-in blocking screens:

    app.menu(items, title)      -> pick an item (index or None)
    app.list(rows, sel)         -> non-blocking scrolling list, call per frame
    app.input(prompt)           -> one line of text (or None)
    app.message(text, title)    -> scrollable read-only page

Preview any widget layout on a computer, without the device:
    tools/cp0-preview apps/<yourapp>        # cp0-preview adds this file to the path
Or render this module's own montage headless:
    CP0_HEADLESS=1 CP0_KEYS="down down down down down esc" python3 cp0widgets.py
"""
import math

from PIL import Image

import cp0

W, H = cp0.W, cp0.H
WHITE, BLACK, DIM, MID, ACCENT = cp0.WHITE, cp0.BLACK, cp0.DIM, cp0.MID, cp0.ACCENT
GOOD, BAD, WARN = cp0.GOOD, cp0.BAD, cp0.WARN

# Two greys below DIM, for the instrument grammar: a graticule you read the trace
# *through*, and the slightly brighter centre axes. Kept here so a theme can tune them.
GRID = (48, 48, 48)
GRID_AXIS = (74, 74, 74)

CARDINALS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


# ---------------------------------------------------------------- text helpers
def ctext(app, cx, cy, s, size=11, color=WHITE, bold=False):
    """Draw text centred on the point (cx, cy)."""
    width = app.text_width(s, size, bold)
    app.text(int(cx - width / 2), int(cy - size / 2), s, size=size, color=color, bold=bold)


# ---------------------------------------------------------------- instrument grammar
# The shared "flair" primitives: a scope graticule, a bracket frame, stepped-
# motion helpers. Everything else that grew a flair option (meter ticks, seg
# numbers, scope grids, lamps) is built from these. Faint by design: you read the
# content THROUGH them, so they add texture without stealing contrast.
def graticule(app, x, y, w, h, divs=(4, 4), cross=True, dotted=True, box=True):
    """A faint oscilloscope graticule to draw a trace over: `divs` = (cols, rows)
    divisions, a brighter centre `cross`, dotted or solid grid lines, optional
    surrounding `box`. Draw it BEFORE the trace. Colours come from GRID/GRID_AXIS."""
    d = app.draw
    nx, ny = divs
    for i in range(1, nx):
        gx = x + int(i * w / nx)
        if dotted:
            for gy in range(y, y + h, 3):
                d.point((gx, gy), fill=GRID)
        else:
            app.line(gx, y, gx, y + h, color=GRID)
    for j in range(1, ny):
        gy = y + int(j * h / ny)
        if dotted:
            for gx in range(x, x + w, 3):
                d.point((gx, gy), fill=GRID)
        else:
            app.line(x, gy, x + w, gy, color=GRID)
    if cross:
        app.line(x + w // 2, y, x + w // 2, y + h, color=GRID_AXIS)
        app.line(x, y + h // 2, x + w, y + h // 2, color=GRID_AXIS)
    if box:
        app.rect(x, y, w, h, color=GRID_AXIS)


def frame(app, x, y, w, h, label=None, color=None, tick=6, accent=False):
    """An ATC-style bracketed frame: corner ticks instead of a full box, with an
    optional small-caps label at the top edge. Lighter than panel(); groups a
    readout without boxing it in. Returns (inner_x, inner_y) for contents."""
    col = ACCENT if accent else (color or DIM)
    for cx, cy, dx, dy in ((x, y, 1, 1), (x + w, y, -1, 1),
                           (x, y + h, 1, -1), (x + w, y + h, -1, -1)):
        app.line(cx, cy, cx + dx * tick, cy, color=col)
        app.line(cx, cy, cx, cy + dy * tick, color=col)
    if label:
        app.text(x + tick + 3, y - 1, label.upper(), size=10, color=col)
    return x + 4, y + (10 if label else 4)


def step(t, fps=15):
    """Quantize a time/phase to `fps` discrete frames -- TOTEM-style stepped motion
    (animate in snaps, not smooth tweens; reads as a HUD, and it's cheap)."""
    return math.floor(t * fps) / fps


def snap(v):
    """Round to a whole pixel (crisp, whole-pixel parallax)."""
    return int(round(v))


def scanlines(app, x, y, w, h, every=3, color=(16, 16, 16)):
    """Faint CRT scanlines over a region, drawn LAST over content. Use sparingly:
    it trades legibility for mood, and the panel is only 320x170."""
    for gy in range(y, y + h, every):
        app.line(x, gy, x + w - 1, gy, color=color)


# ---------------------------------------------------------------- 7-segment digits
# Which of the seven segments light for each glyph (a=top, b=top-right,
# c=bot-right, d=bottom, e=bot-left, f=top-left, g=middle). Bench/LED look.
_SEGMENTS = {
    "0": "abcdef", "1": "bc", "2": "abged", "3": "abgcd", "4": "fgbc",
    "5": "afgcd", "6": "afgedc", "7": "abc", "8": "abcdefg", "9": "abcdfg",
    "-": "g", " ": "", "A": "abcefg", "b": "fgedc", "C": "afed",
    "d": "bgedc", "E": "afged", "F": "afeg",
}


def _draw_seg(app, x, y, w, h, t, seg, col):
    half = h // 2
    vlen = half - t - t // 2
    if seg == "a":
        app.rect(x + t, y, w - 2 * t, t, fill=col)
    elif seg == "g":
        app.rect(x + t, y + half - t // 2, w - 2 * t, t, fill=col)
    elif seg == "d":
        app.rect(x + t, y + h - t, w - 2 * t, t, fill=col)
    elif seg == "f":
        app.rect(x, y + t, t, vlen, fill=col)
    elif seg == "b":
        app.rect(x + w - t, y + t, t, vlen, fill=col)
    elif seg == "e":
        app.rect(x, y + half + t // 2, t, vlen, fill=col)
    elif seg == "c":
        app.rect(x + w - t, y + half + t // 2, t, vlen, fill=col)


def seg_digits(app, x, y, text, h=34, color=WHITE, ghost=True):
    """Draw `text` as 7-segment glyphs (digits, '-', ' ', '.', ':', hex A-F).
    `ghost` paints the unlit segments very faintly, the classic segment-panel look.
    White by default (an instrument LCD, on-brand greyscale); pass color=ACCENT for
    the amber-LED bench look where one reading deserves to pop. Returns width drawn."""
    t = max(2, h // 9)
    dw = int(h * 0.58)
    half = h // 2
    gap = max(2, t)
    ghost_col = tuple(c // 8 + 7 for c in color) if ghost else None
    cx = x
    for ch in str(text):
        if ch == ".":
            app.rect(cx, y + h - t, t, t, fill=color)
            cx += t + gap
            continue
        if ch == ":":
            app.rect(cx, y + half - 2 * t, t, t, fill=color)
            app.rect(cx, y + half + t, t, t, fill=color)
            cx += t + gap
            continue
        lit = _SEGMENTS.get(ch, _SEGMENTS.get(ch.upper(), ""))
        for s in "abcdefg":
            if s in lit:
                _draw_seg(app, cx, y, dw, h, t, s, color)
            elif ghost_col is not None:
                _draw_seg(app, cx, y, dw, h, t, s, ghost_col)
        cx += dw + gap
    return cx - x - gap


# ---------------------------------------------------------------- big number
def big_number(app, x, y, value, unit=None, label=None, size=34, color=WHITE, seg=False):
    """A large read-out: a bold value, a small unit to its right, a dim caption
    under it. Good for a hero reading (temperature, a count, a frequency).

      value  the number/text to show big (str or number)
      unit   small label drawn to the right of the value (e.g. "C", "MHz")
      label  dim caption under the value (e.g. "temperature")
      seg    draw the value as 7-segment glyphs (greyscale LCD; pass
             color=ACCENT for an amber-LED bench readout)
    Returns the pixel width of the big value."""
    s = str(value)
    if seg:
        vw = seg_digits(app, x, y, s, h=size, color=color)
    else:
        app.text(x, y, s, size=size, color=color, bold=True)
        vw = app.text_width(s, size, bold=True)
    if unit:
        app.text(x + vw + 4, y + size - 18, unit, size=13, color=MID)
    if label:
        app.text(x, y + size + 4, label, size=11, color=DIM)
    return vw


# ---------------------------------------------------------------- meter / bar
def util_color(frac, warn=0.7, bad=0.9):
    """Utilisation fill colour, matching the homelab Grafana dashboards: white
    below `warn`, amber from `warn`, red from `bad`. One shared language so every
    gauge on the device reads the same way."""
    if frac >= bad:
        return BAD
    if frac >= warn:
        return WARN
    return WHITE


def meter(app, x, y, w, frac, label=None, value=None, h=9, color=WHITE,
          ticks=0, accent=False, warn=None, bad=None):
    """A horizontal bar/gauge filled to `frac` (0..1), framed in dim grey.

      label        dim text drawn just above the bar (optional)
      value        text drawn to the right of the bar, e.g. "312 lux" (optional)
      ticks        draw this many evenly-spaced scale ticks below the bar
                   (mixing-console fader look); 0 = none
      accent       fill in amber instead of `color` (the one that matters)
      warn, bad    when either is set, the fill is coloured by util_color()
                   (amber from `warn`, red from `bad`) -- for utilisation gauges
    Clamps frac to 0..1. Returns the bar's right edge x (for placing `value`
    yourself if you don't pass it)."""
    frac = max(0.0, min(1.0, frac))
    if accent:
        fill_col = ACCENT
    elif warn is not None or bad is not None:
        fill_col = util_color(frac, warn if warn is not None else 0.7,
                              bad if bad is not None else 0.9)
    else:
        fill_col = color
    if label:
        app.text(x, y - 13, label, size=11, color=DIM)
    app.rect(x, y, w, h, color=DIM)
    if frac > 0:
        app.rect(x + 1, y + 1, max(1, int((w - 2) * frac)), h - 2, fill=fill_col)
    if ticks and ticks > 0:
        for i in range(ticks + 1):
            tx = x + int(i * (w - 1) / ticks)
            app.line(tx, y + h + 1, tx, y + h + 3, color=DIM)
    if value is not None:
        app.text(x + w + 6, y - 1, str(value), size=11, color=DIM)
    return x + w


# ---------------------------------------------------------------- status dot / panel / field
def dot(app, x, y, on, size=7, off_color=MID, color=WHITE):
    """A square status dot: filled (color, white by default) = good / present,
    hollow = bad / absent. Pass color=GOOD/BAD/WARN/ACCENT to tint the lit state."""
    if on:
        app.rect(x, y, size, size, fill=color)
    else:
        app.rect(x, y, size, size, color=off_color)


def lamp(app, x, y, on, color=ACCENT, r=4, label=None):
    """A round status lamp that 'glows' (a faint outer ring) when lit, or shows a
    hollow dim ring when off -- the console indicator look. color sets the lit hue
    (ACCENT / GOOD / BAD / WARN). Optional label drawn to its right. Returns the x
    after the lamp (+ label)."""
    d = app.draw
    cx, cy = x + r, y + r
    if on:
        glow = tuple(c // 3 + 8 for c in color)
        d.ellipse([cx - r - 2, cy - r - 2, cx + r + 2, cy + r + 2], outline=glow)
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color)
    else:
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=DIM)
    end = x + 2 * r + 2
    if label:
        app.text(end + 4, y + r - 6, label, size=11, color=WHITE if on else MID)
        end += 4 + app.text_width(label, 11)
    return end


def panel(app, x, y, w, h, label=None, on=False, ok=None):
    """An instrument-panel box: 1px border with a tiny UPPERCASE label notched
    into the top edge. on=True selects it (white border, label in reverse video).
    ok=True/False adds a status dot before the label. The label sits ~6 px above
    y, so leave that much room. Returns (inner_x, inner_y) to draw contents at."""
    app.rect(x, y, w, h, color=WHITE if on else DIM)
    if label:
        lx = x + 6
        tw = app.text_width(label, 10)
        dw = 11 if ok is not None else 0
        app.rect(lx - 2, y - 6, tw + dw + 4, 12, fill=WHITE if on else BLACK)
        if ok is not None:
            if on:                                  # inverted: black marks on the white tab
                app.rect(lx, y - 3, 7, 7, color=BLACK, fill=BLACK if ok else None)
            else:
                dot(app, lx, y - 3, ok)
        app.text(lx + dw, y - 7, label, size=10, color=BLACK if on else MID)
    return x + 6, y + 6


def field(app, x, y, w, label, value, size=11, color=WHITE, ok=None, gutter=False):
    """One labelled readout row: dim label left, value right-aligned in w.
    ok=True/False puts a status dot in front of the label; gutter=True keeps
    that column empty when ok is None, so mixed rows line up."""
    lx = x + 12 if gutter else x
    if ok is not None:
        dot(app, x, y + (size - 7) // 2 + 1, ok)
        lx = x + 12
    app.text(lx, y, label, size=size, color=MID)
    app.text(x, y, value, size=size, color=color, align="right", width=w)


# ---------------------------------------------------------------- sparkline
def sparkline(app, pts, x, y, w, h, color=WHITE, grid=False):
    """A tiny line chart of a series, auto-scaled to its own min/max.

      pts   list of numbers (needs >= 2 to draw anything)
      x, y  top-left of the box; the line fills the box height `h` and width `w`
      grid  draw a faint oscilloscope graticule behind the trace
    Flat series draw as a flat line. Nothing is drawn for < 2 points."""
    if grid:
        graticule(app, x, y, w, h)
    if len(pts) < 2:
        return
    lo, hi = min(pts), max(pts)
    rng = (hi - lo) or 1.0
    base = y + h
    step = w / (len(pts) - 1)
    for i in range(len(pts) - 1):
        xa, xb = x + i * step, x + (i + 1) * step
        ya = base - (pts[i] - lo) / rng * h
        yb = base - (pts[i + 1] - lo) / rng * h
        app.line(xa, ya, xb, yb, color=color)


# ---------------------------------------------------------------- compass dial
def compass(app, cx, cy, r, bearing, show_heading=True, color=WHITE):
    """A compass dial with N/E/S/W ticks and a needle pointing to `bearing`
    (degrees, 0 = North, increasing clockwise). With show_heading, the numeric
    heading + cardinal (e.g. "63 NE") is drawn centred below the dial."""
    app.draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=DIM)
    for lab, ang in (("N", 90), ("E", 0), ("S", 270), ("W", 180)):
        lx = cx + (r + 10) * math.cos(math.radians(ang))
        ly = cy - (r + 10) * math.sin(math.radians(ang))
        ctext(app, lx, ly, lab, size=11, color=DIM)
    a = math.radians(90 - bearing)                      # 0=N up, clockwise
    app.line(cx, cy, cx + r * 0.78 * math.cos(a), cy - r * 0.78 * math.sin(a), color=color)
    app.draw.ellipse([cx - 2, cy - 2, cx + 2, cy + 2], fill=color)
    if show_heading:
        card = CARDINALS[int((bearing + 22.5) % 360 // 45)]
        ctext(app, cx, cy + r + 16, "%d %s" % (int(bearing), card), size=11, color=color)


# ---------------------------------------------------------------- radar / polar
def radar(app, points, cx=72, cy=94, r=52, sweep=None, sel=None, rings=3):
    """A polar/radar plot: each point sits at a bearing (angle) and a strength
    (0..1, where 1 is strongest = nearest the centre). Like wifi's network radar.

      points  list of dicts, each:
                {"strength": 0..1, "bearing": deg, "filled": bool}
              filled points draw as a solid dot, hollow ones as an open square
              (the wifi app uses solid = secured, hollow = open).
      sweep   optional sweep-line angle in degrees for a live scope; a fading
              trail is drawn behind it. Advance it yourself each frame.
      sel     optional index into points to ring (selection highlight).
      rings   number of range rings.
    Returns a list of (x, y) screen positions, in case you want to label them."""
    d = app.draw
    for k in range(rings, 0, -1):
        rr = int(r * k / rings)
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=DIM)
    d.line([cx - r, cy, cx + r, cy], fill=DIM)
    d.line([cx, cy - r, cx, cy + r], fill=DIM)
    if sweep is not None:
        for t in range(0, 48, 4):                       # fading trail
            a = math.radians(sweep - t)
            g = max(24, 110 - t * 3)
            d.line([cx, cy, cx + r * math.cos(a), cy - r * math.sin(a)], fill=(g, g, g))
        a = math.radians(sweep)
        d.line([cx, cy, cx + r * math.cos(a), cy - r * math.sin(a)], fill=WHITE)
    spots = []
    for i, p in enumerate(points):
        strength = max(0.0, min(1.0, p.get("strength", 0.0)))
        ang = math.radians(p.get("bearing", 0))
        rad = r * (1 - strength) + 4
        bx = cx + rad * math.cos(ang)
        by = cy - rad * math.sin(ang)
        spots.append((bx, by))
        s = 2 + int(strength * 3)
        if p.get("filled", True):
            d.ellipse([bx - s, by - s, bx + s, by + s], fill=WHITE)
        else:
            d.rectangle([bx - s, by - s, bx + s, by + s], outline=WHITE)
        if sel is not None and i == sel:
            d.ellipse([bx - s - 3, by - s - 3, bx + s + 3, by + s + 3], outline=WHITE)
    return spots


# ---------------------------------------------------------------- chips row
def chips(app, items, x=6, y=27, h=13, gap=5):
    """A row of small pill badges showing what is present or active, e.g. which
    sensors were detected (from the sensors app).

      items  list of (label, present) or (label, present, focused):
               present  True  -> solid white pill, black text
                        False -> hollow dim pill (or white if focused)
               focused  (optional) bolds / brightens the pill
    Returns the x after the last pill (so you can keep drawing)."""
    for item in items:
        label, present = item[0], item[1]
        focused = item[2] if len(item) > 2 else False
        w = app.text_width(label, 11) + 10
        if present:
            app.draw.rounded_rectangle([x, y, x + w, y + h], 3, fill=WHITE)
            app.text(x + 5, y + 1, label, size=11, color=BLACK, bold=focused)
        else:
            col = WHITE if focused else DIM
            app.draw.rounded_rectangle([x, y, x + w, y + h], 3, outline=col)
            app.text(x + 5, y + 1, label, size=11, color=col)
        x += w + gap
    return x


# ---------------------------------------------------------------- log / messages
def log_view(app, entries, scroll=0, x=8, y0=28, y1=H - 18, size=11, gap=3):
    """A scrollable, bottom-anchored log / message list (from the beam/mesh chat).
    Newest entry sits at the bottom; long entries wrap. Draw it every frame.

      entries  list, oldest first. Each is one of:
                 "text"                      white, left-aligned
                 ("text", color)             coloured, left-aligned
                 ("text", color, "right")    right-aligned (e.g. your own lines)
      scroll   lines scrolled up from the bottom (0 = showing the newest).
    Draws a scrollbar when it overflows. Returns max_scroll; clamp your own
    scroll to it: `scroll = min(scroll, log_view(...))`."""
    if not entries:
        app.text(0, (y0 + y1) // 2 - 6, "nothing yet", size=13, color=MID,
                 align="center", width=W)
        return 0
    lines = []                                          # (text, color, align)
    for e in entries:
        if isinstance(e, str):
            text, color, align = e, WHITE, "left"
        else:
            text = e[0]
            color = e[1] if len(e) > 1 else WHITE
            align = e[2] if len(e) > 2 else "left"
        for ln in app.wrap(text, width=W - 20, size=size):
            lines.append((ln, color, align))
        lines.append(("", None, "left"))               # blank gap line
    line_h = size + 2
    total = len(lines)
    scroll = max(0, min(scroll, total - 1))
    y = y1
    i = total - 1 - scroll
    placed = []
    hit_top = False
    while i >= 0:
        ln, color, align = lines[i]
        h = gap if color is None else line_h
        if y - h < y0:
            break
        y -= h
        if color is not None:
            placed.append((y, ln, color, align))
        i -= 1
    else:
        hit_top = True
    for py, ln, color, align in placed:
        if align == "right":
            app.text(x, py, ln, size=size, color=color, align="right", width=W - x - 8)
        else:
            app.text(x + 6, py, ln, size=size, color=color)
    shown = len(placed)
    if total > shown and shown:                         # scrollbar
        avail = y1 - y0
        th = max(10, int(avail * shown / total))
        rng = max(1, total - shown)
        frac = max(0.0, min(1.0, (total - scroll - shown) / rng))
        app.rect(W - 2, y0, 1, avail, fill=DIM)
        app.rect(W - 3, y0 + int((avail - th) * frac), 2, th, fill=WHITE)
    return scroll if hit_top else scroll + 1


# ---------------------------------------------------------------- waterfall / spectrum
# The shared RF visual: a scrolling B/W waterfall (rows = time, x = freq /
# channel) under a live spectrum bar row, with a small axis strip below.
# Intensity is drawn as dither density (an ordered Bayer stipple) rather than
# grey levels, so it stays pure black and white. sdr, subghz and jacker feed it
# their own scan/capture data.
#
# The data side (normalise, scrolling history, peak, the intensity->dither
# mapping) is plain Python with no framebuffer, so it unit-tests headlessly:
#     CP0_HEADLESS=1 python3 cp0widgets.py selftest

# 4x4 Bayer ordered-dither thresholds (0..15) -> the classic crosshatch stipple.
_BAYER4 = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))
SHADES = " ░▒▓█"              # ' ', light, medium, dark, full block


def _clamp01(v):
    if v != v:                                     # NaN
        return 0.0
    return 0.0 if v < 0 else 1.0 if v > 1 else float(v)


def shade_level(v, levels=5):
    """Map an intensity 0..1 to a block-shade index 0..levels-1 (pure/testable)."""
    i = int(_clamp01(v) * levels)
    return levels - 1 if i >= levels else i


def shade_glyph(v):
    """The ' ░▒▓█' block glyph for an intensity 0..1 (terminal-style density)."""
    return SHADES[shade_level(v, len(SHADES))]


def dither_bit(v, px, py):
    """Ordered (Bayer 4x4) dither: 1 if pixel (px,py) is lit for intensity v.
    Waterfall.draw uses the same thresholds."""
    return 1 if _clamp01(v) > (_BAYER4[py & 3][px & 3] + 0.5) / 16.0 else 0


def spectrum_row(app, bins, x, y, w, h, color=WHITE, baseline=True, grid=False):
    """One live spectrum trace: a vertical bar per pixel column, its height the
    magnitude of the bin that column samples. `bins` is a sequence of 0..1
    magnitudes of any length (resampled to `w`). Draws a dim baseline beneath it.
    grid=True lays a faint vertical-division graticule behind it.
    Use it on its own, or let Waterfall draw it as the top row."""
    n = len(bins)
    if n == 0 or w <= 0 or h <= 0:
        return
    if grid:
        graticule(app, x, y, w, h, divs=(6, 2), cross=False)
    if baseline:
        app.line(x, y + h, x + w - 1, y + h, color=DIM)
    for px in range(w):
        v = _clamp01(bins[px * n // w])
        bh = int(v * h)
        if bh > 0:
            app.line(x + px, y + h - bh, x + px, y + h, color=color)


class Waterfall:
    """A scrolling mono spectrum waterfall, the shared RF instrument visual.

    Feed it one frame of magnitude bins per scan/sweep with push(); it keeps one
    row of history per output pixel line (newest at the top by default) and
    draw()s it as an ordered-dither stipple (density = intensity, pure B/W),
    with a live spectrum bar row on top and a freq/peak axis strip below.

        wf = cp0widgets.Waterfall(8, 28, 304, 118, floor=-110, ceil=-30)
        wf.push(scan_dbm)                 # or 0..1 bins when floor/ceil are None
        wf.draw(app, axis=("315", "915"), peak="433.92")

    Size/position are free so it fits beside other panels on the 320x170 screen.
    The bin count is arbitrary and resampled to the width, so a 304-bin sweep, a
    126-channel scan and a 4-band sweep all render through the same widget.

      x, y, w, h  the box it draws in (spans the spectrum row + axis strip)
      newest      "top" (default) or "bottom": which edge new frames enter
      floor, ceil if set, push() treats input as dBm and maps floor..ceil -> 0..1;
                  if None, push() expects values already in 0..1
      spec_h      height of the live spectrum bar row (0 to drop it)
      axis_h      height reserved for the bottom axis label strip
      gap         pixels between the spectrum row and the waterfall body

    After draw(), self.wf_rect / self.spec_rect give the drawn sub-rects and
    col_x(i, n) the x of column i, so callers can overlay cursors and markers."""

    def __init__(self, x, y, w, h, newest="top", floor=None, ceil=None,
                 spec_h=22, axis_h=11, gap=2):
        self.x, self.y, self.w, self.h = int(x), int(y), int(w), int(h)
        self.newest = newest
        self.floor, self.ceil = floor, ceil
        self.spec_h, self.axis_h, self.gap = spec_h, axis_h, gap
        self.history = []            # normalised frames (0..1), oldest first
        self.last = None             # most recent normalised frame
        self.bins = 0
        self.peak_bin = None
        self.peak_val = 0.0
        self._cap = max(1, self.h)   # history rows kept (draw trims to the body)
        self.wf_rect = (self.x, self.y, self.w, self.h)
        self.spec_rect = (self.x, self.y, self.w, 0)

    def _norm(self, bins):
        out = []
        lo, hi = self.floor, self.ceil
        for b in bins:
            if lo is not None:
                b = 0.0 if hi == lo else (b - lo) / float(hi - lo)
            out.append(_clamp01(b))
        return out

    def push(self, bins):
        """Add one frame of bins (dBm if floor/ceil are set, else 0..1). Updates
        the history, the live spectrum row and the peak. An empty frame is a
        no-op (so a failed scan doesn't scroll garbage in)."""
        frame = self._norm(bins)
        if not frame:
            return
        self.bins = len(frame)
        self.last = frame
        pk, pv = 0, frame[0]
        for i, v in enumerate(frame):
            if v > pv:
                pk, pv = i, v
        self.peak_bin, self.peak_val = pk, pv
        self.history.append(frame)
        if len(self.history) > self._cap:
            del self.history[:len(self.history) - self._cap]

    def clear(self):
        self.history = []
        self.last = None
        self.peak_bin = None
        self.peak_val = 0.0

    def peak_frac(self):
        """Peak bin position as a 0..1 fraction across the width (for a marker)."""
        return (self.peak_bin + 0.5) / self.bins if self.bins else 0.0

    def col_x(self, i, n=None):
        """Screen x of column/channel index i (n columns, default self.bins)."""
        n = n or self.bins or 1
        return self.x + int(i * self.w / n)

    def _body(self):
        off = self.spec_h + self.gap if self.spec_h > 0 else 0
        wf_top = self.y + off
        wf_h = self.h - off - self.axis_h
        return wf_top, max(0, wf_h)

    def draw(self, app, spectrum=True, axis=None, peak=None, frame=True):
        """Render the waterfall. spectrum: draw the live bar row on top. axis:
        (left_label, right_label) for the bottom strip. peak: a short centred
        label in that strip (e.g. the peak freq). frame: draw the body border."""
        x, w = self.x, self.w
        wf_top, wf_h = self._body()
        self.wf_rect = (x, wf_top, w, wf_h)
        self.spec_rect = (x, self.y, w, self.spec_h if spectrum else 0)
        if len(self.history) > wf_h:
            del self.history[:len(self.history) - wf_h]
        # --- waterfall body: ordered-dither stipple, white on black ---
        if self.history and wf_h > 0 and w > 0:
            import numpy as np
            A = np.array(self.history, dtype=np.float64)       # (n, bins) oldest first
            n, bins = A.shape
            col = np.clip((np.arange(w) * bins) // w, 0, bins - 1)
            g = A[:, col]                                       # (n, w)
            grid = np.zeros((wf_h, w), dtype=np.float64)
            m = min(wf_h, n)
            if self.newest == "top":
                grid[:m] = g[::-1][:m]                          # newest at the top edge
            else:
                grid[wf_h - m:] = g[n - m:]                     # newest at the bottom edge
            yy, xx = np.indices((wf_h, w))
            bayer = np.array(_BAYER4, dtype=np.float64)
            thresh = (bayer[yy & 3, xx & 3] + 0.5) / 16.0
            lit = (grid > thresh)
            px = np.where(lit, 255, 0).astype(np.uint8)
            app.image(Image.fromarray(np.dstack([px, px, px])), x, wf_top)
        if frame and wf_h > 0:
            app.rect(x - 1, wf_top - 1, w + 2, wf_h + 2, color=DIM)
        if spectrum and self.last is not None and self.spec_h > 0:
            spectrum_row(app, self.last, x, self.y, w, self.spec_h, color=WHITE)
        if axis:
            ya = self.y + self.h - self.axis_h
            left, right = axis
            if left:
                app.text(x, ya, str(left), size=11, color=DIM)
            if right:
                app.text(x, ya, str(right), size=11, color=DIM, align="right", width=w)
            if peak:
                app.text(x, ya, str(peak), size=11, color=MID, align="center", width=w)


# ---------------------------------------------------------------- demo / montage
def _demo_spectrum(t, n=72):
    """A believable sample spectrum frame (0..1) for the montage: a wobbling
    noise floor plus three drifting peaks."""
    out = []
    for k in range(n):
        f = k / float(n)
        v = 0.08 + 0.05 * math.sin(k * 0.4 + t)
        for pos, amp, wid in ((0.2, 0.85, 0.035), (0.55, 0.6, 0.02), (0.82, 0.95, 0.03)):
            p = pos + 0.05 * math.sin(t * 0.7 + pos * 9)
            v += amp * math.exp(-((f - p) ** 2) / (2 * wid * wid))
        out.append(min(1.0, v))
    return out


def selftest():
    """Headless assertions for the waterfall data + dither logic (no framebuffer
    needed for the pure part). Run: CP0_HEADLESS=1 python3 cp0widgets.py selftest"""
    # 7-segment map + stepped-motion helpers (pure, no framebuffer)
    assert _SEGMENTS["8"] == "abcdefg" and _SEGMENTS["1"] == "bc"
    assert set(_SEGMENTS["0"]) == set("abcdef") and _SEGMENTS[" "] == ""
    assert step(0.46, fps=10) == 0.4 and step(0.5, fps=10) == 0.5
    assert snap(3.6) == 4 and snap(3.2) == 3
    # block-shade ramp
    assert shade_level(0) == 0 and shade_level(1) == 4 and shade_level(0.5) == 2
    assert shade_level(-9) == 0 and shade_level(9) == 4
    assert shade_level(float("nan")) == 0
    assert shade_glyph(0) == " " and shade_glyph(1) == "█"
    # ordered dither: 0 never lit, 1 always lit, 0.5 ~ half of the 4x4 cell,
    # and density rises monotonically with intensity
    assert all(dither_bit(0.0, px, py) == 0 for px in range(4) for py in range(4))
    assert all(dither_bit(1.0, px, py) == 1 for px in range(4) for py in range(4))
    assert sum(dither_bit(0.5, px, py) for px in range(4) for py in range(4)) == 8
    dens = [sum(dither_bit(v / 10.0, px, py) for px in range(4) for py in range(4))
            for v in range(11)]
    assert dens == sorted(dens) and dens[0] == 0 and dens[-1] == 16, dens
    # dBm normalisation, peak tracking, peak fraction
    wf = Waterfall(0, 0, 20, 12, floor=-110, ceil=-30)
    wf.push([-110, -30, -70])
    assert wf.last == [0.0, 1.0, 0.5], wf.last
    assert wf.peak_bin == 1 and wf.peak_val == 1.0
    assert abs(wf.peak_frac() - 0.5) < 1e-9
    wf.push([-200, 100, -70])                       # out-of-range clamps, never a no-op crash
    assert wf.last == [0.0, 1.0, 0.5]
    wf.push([])                                     # empty frame is ignored
    assert wf.bins == 3
    # 0..1 mode + bounded scrolling history
    wf2 = Waterfall(0, 0, 10, 8)
    for _ in range(80):
        wf2.push([0.1, 0.9, 0.3, 0.7])
    assert wf2.bins == 4 and wf2.peak_bin == 1
    assert len(wf2.history) <= wf2._cap
    wf2.clear()
    assert wf2.history == [] and wf2.last is None
    # full render smoke test when a (headless) framebuffer-free App is available
    if cp0.HEADLESS:
        app = cp0.App("wf-selftest")
        big = Waterfall(8, 28, 304, 118, floor=-110, ceil=-30)
        for i in range(60):
            big.push([-90 + 55 * math.sin(i * 0.2 + j * 0.3) for j in range(64)])
        app.clear()
        app.title("wf")
        big.draw(app, axis=("88.0", "108.0"), peak="pk 98.7")
        app.hint("esc quit")
        warns = app._lint()
        assert not warns, warns
        assert big.wf_rect[3] > 0 and big.spec_rect[3] > 0
        app.quit()
    print("cp0widgets selftest OK")


def _demo():
    """A montage that exercises every widget. Down/up or Tab cycles screens."""
    app = cp0.App("cp0widgets")
    hist = [24.6]
    for i in range(1, 48):
        hist.append(hist[-1] + math.sin(i / 4.0) * 0.2)
    nets = [{"strength": s, "bearing": b, "filled": f} for s, b, f in
            [(0.92, 20, True), (0.61, 140, True), (0.44, 250, False), (0.3, 320, True)]]
    logs = [("peer1: on the air", WHITE), ("you: copy that", MID, "right"),
            ("peer1: radar looks clean", WHITE), ("you: sending now", MID, "right")]
    wf = Waterfall(8, 28, W - 16, 122, spec_h=34)
    screens = ["waterfall", "readout", "segment", "scope", "lamps", "compass",
               "radar", "chips+meter", "log"]
    i, sweep, t = 0, 0, 0.0

    while app.running:
        for k in app.keys(0.1):
            if k.name in ("down", "x", "tab"):
                i = (i + 1) % len(screens)
            elif k.name in ("up", "f"):
                i = (i - 1) % len(screens)
        sweep = (sweep + 8) % 360
        t += 0.2
        app.clear()
        app.title("cp0widgets", right=screens[i])
        if screens[i] == "waterfall":
            wf.push(_demo_spectrum(t))
            wf.draw(app, axis=("88.0", "108.0"), peak="pk %.1f" % (88 + 20 * wf.peak_frac()))
        elif screens[i] == "readout":
            big_number(app, 10, 40, "%.1f" % hist[-1], unit="C", label="temperature")
            sparkline(app, hist, 150, 44, 150, 34)
            meter(app, 10, 120, 140, 0.62, label="humidity", value="62 %")
        elif screens[i] == "segment":
            big_number(app, 12, 36, "%05.1f" % (88 + 20 * wf.peak_frac()), unit="MHz",
                       label="tuned", seg=True, color=ACCENT)   # amber: one bench readout pops
            meter(app, 12, 120, 200, 0.5 + 0.4 * math.sin(t), label="level",
                  ticks=10, accent=True)
        elif screens[i] == "scope":
            sparkline(app, [math.sin(p / 3.0 + t) for p in range(60)], 12, 34,
                      W - 24, 60, grid=True)
            spectrum_row(app, _demo_spectrum(t), 12, 104, W - 24, 44, grid=True)
        elif screens[i] == "lamps":
            ix, iy = frame(app, 8, 30, W - 16, 60, label="status", accent=True)
            lx = ix + 2
            for lbl, on, col in (("link", True, GOOD), ("tx", int(t) % 2 == 0, ACCENT),
                                 ("fault", False, BAD), ("warn", True, WARN)):
                lx = lamp(app, lx, iy + 18, on, color=col, label=lbl) + 12
            big_number(app, 12, 104, "%03d" % (int(t * 7) % 1000), unit="cps",
                       label="geiger", seg=True, size=34)
        elif screens[i] == "radar":
            radar(app, nets, sweep=sweep, sel=0)
            app.text(140, 40, "4 contacts", size=13, color=MID)
        elif screens[i] == "chips+meter":
            chips(app, [("ENV", True), ("DLight", True, True), ("IMU", True), ("GPS", False)])
            meter(app, 10, 70, 180, 0.35, label="light", value="312 lux")
            meter(app, 10, 110, 180, 0.8, label="battery", value="80 %")
        else:
            log_view(app, logs)
        app.hint("down/up cycle  esc quit")
        app.show()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        selftest()
    else:
        _demo()
