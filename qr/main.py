#!/usr/bin/env python3
"""qr: turn typed text into a scannable code on the CardputerZero screen.

Type some text and it shows a QR code you can scan with a phone. Tab switches
to a Code39 barcode of the same text, and e edits the text. The app only
displays codes; it doesn't scan them (zbar isn't installed on the device).

The UI is white on black, but phones need dark modules on a light background,
so the code is drawn in black on a white square that doubles as the quiet zone.

  qr        the QR matrix, centred, with the text underneath
  barcode   a Code39 barcode (A-Z 0-9 - . space $ / + %), framed by *

The QR matrix comes from the `qrcode` library (installed on the device; its
get_matrix() needs no PIL). If `qrcode` is missing, the QR screen says so. The
Code39 encoder is plain Python and always works.

render_matrix(text) and the Code39 encoder (code39_elements / char_pattern /
code39_clean) can be imported and tested without cp0 or PIL:
    cd apps/qr && python3 -c "import main; main._selftest()"

Preview on a computer (needs qrcode and PIL):
    tools/cp0-preview apps/qr "text:HELLO enter wait:1 tab wait:1 esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


# ------------------------------------------------------------------ QR (qrcode)
def render_matrix(text):
    """Return the QR as a 2-D list of booleans (True = dark module), quiet zone
    included. Raises ImportError if `qrcode` isn't installed."""
    import qrcode                       # lazy, so the module loads without it
    q = qrcode.QRCode(border=1)         # border=1 => a 1-module quiet zone
    q.add_data(text if text else " ")
    q.make(fit=True)
    return q.get_matrix()


# ------------------------------------------------------------------ Code39 (1-D)
# Each supported character is 9 elements wide, alternating bar/space and starting
# with a bar (indices 0,2,4,6,8 are bars; 1,3,5,7 are spaces). 'n' = narrow,
# 'w' = wide. '*' is the start/stop guard that frames every Code39 symbol.
CODE39 = {
    "0": "nnnwwnwnn", "1": "wnnwnnnnw", "2": "nnwwnnnnw", "3": "wnwwnnnnn",
    "4": "nnnwwnnnw", "5": "wnnwwnnnn", "6": "nnwwwnnnn", "7": "nnnwnnwnw",
    "8": "wnnwnnwnn", "9": "nnwwnnwnn",
    "A": "wnnnnwnnw", "B": "nnwnnwnnw", "C": "wnwnnwnnn", "D": "nnnnwwnnw",
    "E": "wnnnwwnnn", "F": "nnwnwwnnn", "G": "nnnnnwwnw", "H": "wnnnnwwnn",
    "I": "nnwnnwwnn", "J": "nnnnwwwnn", "K": "wnnnnnnww", "L": "nnwnnnnww",
    "M": "wnwnnnnwn", "N": "nnnnwnnww", "O": "wnnnwnnwn", "P": "nnwnwnnwn",
    "Q": "nnnnnnwww", "R": "wnnnnnwwn", "S": "nnwnnnwwn", "T": "nnnnwnwwn",
    "U": "wwnnnnnnw", "V": "nwwnnnnnw", "W": "wwwnnnnnn", "X": "nwnnwnnnw",
    "Y": "wwnnwnnnn", "Z": "nwwnwnnnn",
    "-": "nwnnnnwnw", ".": "wwnnnnwnn", " ": "nwwnnnwnn", "$": "nwnwnwnnn",
    "/": "nwnwnnnwn", "+": "nwnnnwnwn", "%": "nnnwnwnwn", "*": "nwnnwnwnn",
}
_NARROW, _WIDE = 1, 3                   # module-width ratio (1:3)


def char_pattern(c):
    """The 9-element n/w pattern string for one Code39 character (upper-cased).
    Raises KeyError for unsupported characters."""
    return CODE39[c.upper()]


def code39_clean(text):
    """Upper-case `text` and drop anything Code39 can't encode (and the reserved
    '*' guard). Returns the string the barcode will actually carry."""
    return "".join(c for c in text.upper() if c in CODE39 and c != "*")


def code39_elements(text):
    """Encode `text` as a Code39 symbol. Returns (clean, elements) where `clean`
    is the carried string and `elements` is a list of (is_bar, width_units):
    each of the *clean* chars framed by the '*' guards, joined by a one-unit
    narrow inter-character gap. Needs neither cp0 nor qrcode."""
    clean = code39_clean(text)
    seq = "*" + clean + "*"
    elems = []
    for i, ch in enumerate(seq):
        pat = CODE39[ch]
        for j, wn in enumerate(pat):
            width = _WIDE if wn == "w" else _NARROW
            elems.append((j % 2 == 0, width))      # even index = bar
        if i != len(seq) - 1:
            elems.append((False, _NARROW))         # inter-character gap
    return clean, elems


CODE39_UNITS_PER_CHAR = 16             # 3 wide (3) + 6 narrow (1) + 1 gap


def code39_max_chars(width_px):
    """How many characters fit in width_px at one pixel per narrow module (the
    smallest a scanner can read): every char plus the two * guards."""
    return max(0, (width_px + 1) // CODE39_UNITS_PER_CHAR - 2)


def code39_fits(text, width_px):
    _clean, elems = code39_elements(text)
    return sum(u for _, u in elems) <= width_px


def qr_fits(matrix, height_px, width_px):
    """True if every module gets at least one pixel."""
    return len(matrix) <= min(height_px, width_px)


def _too_big(app, cp0, what, detail):
    W = cp0.W
    app.text(0, 64, "too long for this screen", size=15, color=cp0.WARN, align="center", width=W)
    for i, ln in enumerate(app.wrap(detail, width=W - 16, size=11)[:3]):
        app.text(8, 88 + i * 14, ln, size=11, color=cp0.DIM)
    app.hint("e edit · tab %s · ? · esc quit" % what)


# ------------------------------------------------------------------ UI (needs cp0)
def _draw_qr(app, cp0, text):
    W, H = cp0.W, cp0.H
    app.title("qr", right="QR")
    try:
        m = render_matrix(text)
    except ImportError:
        app.text(0, 70, "qrcode lib not installed", size=15, color=cp0.MID,
                 align="center", width=W)
        app.text(0, 92, "tab for the barcode instead", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("tab barcode · e edit · ? · esc quit")
        return
    except Exception as e:                          # noqa: BLE001
        app.text(0, 70, "qr error", size=15, color=cp0.MID, align="center", width=W)
        for i, ln in enumerate(app.wrap(str(e), width=W - 16, size=11)[:3]):
            app.text(8, 92 + i * 13, ln, size=11, color=cp0.DIM)
        app.hint("e edit · ? · esc quit")
        return
    n = len(m)
    top_y, bot_y = 26, H - 34                        # leave room for text + hint
    avail_h, avail_w = bot_y - top_y, W
    if not qr_fits(m, avail_h, avail_w):             # it would be cut off, unscannable
        _too_big(app, cp0, "barcode", "%d characters need a %dx%d QR; the screen fits %d "
                 "modules. Shorten the text." % (len(text), n, n, min(avail_h, avail_w)))
        return
    mod = max(1, min(avail_h // n, avail_w // n))
    size = mod * n
    ox = (W - size) // 2
    oy = top_y + (avail_h - size) // 2
    app.rect(ox, oy, size, size, fill=cp0.WHITE)     # white quiet-zone backdrop
    for r, row in enumerate(m):
        for c, val in enumerate(row):
            if val:                                  # dark module -> black on white
                app.rect(ox + c * mod, oy + r * mod, mod, mod, fill=cp0.BLACK)
    app.text(0, H - 30, text[:40] if text else "(empty)", size=11, color=cp0.MID,
             align="center", width=W)
    app.hint("tab barcode · e edit · ? · esc quit")


def _draw_barcode(app, cp0, text):
    W, H = cp0.W, cp0.H
    app.title("qr", right="barcode")
    clean, elems = code39_elements(text)
    total = sum(u for _, u in elems)
    avail_w = W - 16
    if total > avail_w:                              # clipped bars don't scan
        _too_big(app, cp0, "QR", "a Code39 barcode here holds at most %d characters; "
                 "this is %d. Shorten it or use the QR code." % (code39_max_chars(avail_w), len(clean)))
        return
    mod = max(1, avail_w // total)
    bw = mod * total
    ox = (W - bw) // 2
    top, h = 44, 72
    app.rect(ox - 4, top - 4, bw + 8, h + 8, fill=cp0.WHITE)   # white backdrop
    x = ox
    for is_bar, u in elems:
        if is_bar:
            app.rect(x, top, u * mod, h, fill=cp0.BLACK)
        x += u * mod
    label = "*%s*" % clean if clean else "(nothing encodable)"
    app.text(0, top + h + 10, label[:40], size=11, color=cp0.MID,
             align="center", width=W)
    app.hint("tab QR · e edit · ? · esc quit")


ABOUT = ("qr turns the text you type into a code on the screen. The QR code is "
         "for a phone camera; the barcode is Code39, which only holds capital "
         "letters, digits and - . space $ / + %, so anything else is dropped.\n\n"
         "It only displays codes; it can't scan them. The code is drawn black on "
         "white because phones need dark modules on a light background.")
KEYS = [("tab", "switch between QR and barcode"), ("e", "edit the text (enter too)")]


def main():
    import cp0                                        # needs PIL, so import here
    app = cp0.App("qr", fps=12)
    text = app.input("text to encode", default="HELLO")
    if text is None:
        return
    mode = "qr"
    need_draw = True
    while app.running:
        for k in app.keys(0.1):
            if k.name in ("?", "help"):
                app.esc_quits = False
                app.message(ABOUT, title="qr  about", keys=KEYS)
                app.esc_quits = True
                need_draw = True
            elif k.name == "tab":
                mode = "barcode" if mode == "qr" else "qr"
                need_draw = True
            elif k.name in ("e", "enter"):
                t = app.input("text to encode", default=text)
                if t is not None:
                    text = t
                need_draw = True
        if not app.running:
            break
        if need_draw:
            app.clear()
            if mode == "qr":
                _draw_qr(app, cp0, text)
            else:
                _draw_barcode(app, cp0, text)
            app.show()
            need_draw = False


# ------------------------------------------------------------------ self-test
def _selftest():
    """Check the encoders without cp0 or PIL. The QR check is skipped when
    `qrcode` can't be imported."""
    # Code39
    assert char_pattern("A") == "wnnnnwnnw", char_pattern("A")
    assert char_pattern("*") == "nwnnwnwnn"
    assert code39_clean("hello world!") == "HELLO WORLD", code39_clean("hello world!")
    clean, elems = code39_elements("A")
    assert clean == "A"
    assert len(elems) == 3 * 9 + 2, len(elems)       # *,A,* = 27 elements + 2 gaps
    assert elems[0] == (True, 1)                      # '*' starts with a narrow bar
    assert all(isinstance(b, bool) and u in (1, 3) for b, u in elems)
    mx = code39_max_chars(304)
    assert code39_fits("A" * mx, 304) and not code39_fits("A" * (mx + 1), 304), mx
    assert qr_fits([[0] * 25] * 25, 110, 320) and not qr_fits([[0] * 121] * 121, 110, 320)

    # QR (optional)
    try:
        import qrcode  # noqa: F401
    except ImportError:
        print("selftest: Code39 OK; qrcode not importable, QR check skipped")
        return
    m = render_matrix("HELLO")
    assert m, "empty matrix"
    assert len(m) == len(m[0]), "QR not square"
    assert all(len(r) == len(m) for r in m), "ragged QR matrix"
    print("selftest: Code39 OK; QR OK (%dx%d matrix)" % (len(m), len(m)))


if __name__ == "__main__":
    main()
