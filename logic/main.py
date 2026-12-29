#!/usr/bin/env python3
"""logic: pocket logic analyzer for the Bitmagic (fx2lafw), via sigrok-cli.

Capture 8 channels, scroll and zoom the waveform, read edge counts, frequency
and a baud guess per channel, and run sigrok decoders (uart / i2c / spi /
jtag) over the capture. Captures save as .sr, so they open in PulseView.

With the Bitmagic stacked on a Tigard's LA header, the "pins" profile names
the channels for the Tigard mode (sck/copi/cipo/cs ... tx/rx) and the decoders
wire themselves to the right channels. The tigard app's "watch" toggle saves
its captures here too.

All sigrok I/O is in la.py (UI-free, FAKE data when headless). Preview:
    cp0-app test logic enter wait:2 esc esc       (on the device)
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import la

W, H = cp0.W, cp0.H

ABOUT = (
    "logic records 8 digital channels and shows them as a waveform.\n\n"
    "Analyzer: a Bitmagic Basic (or any fx2lafw board) on USB. A Tigard "
    "alone also works as a slow analyzer if there's no Bitmagic.\n\n"
    "Stacked on a Tigard: plug the Bitmagic into the Tigard's 2x7 LA header. "
    "D0-D5 are Tigard's port B (sck/copi/cipo/cs/trst/srst in SPI/JTAG mode, "
    "scl/sda in I2C mode), D6 is Tigard TX and D7 is Tigard RX. Set 'pins' to "
    "the Tigard mode you're in and the decoders use the right channels.\n\n"
    "A trigger waits for that edge first (esc stops waiting). On the waveform "
    "the bottom line measures the picked channel.\n\n"
    "Inputs: check the Bitmagic's voltage range against your target before "
    "clipping on. Captures: ~/apps/logic/data/*.sr (open them in PulseView).")

HOME_KEYS = [("enter", "go: change the setting or capture"),
             ("left/right", "change rate, length, trigger or pins")]
VIEW_KEYS = [("i/o", "zoom in / out"), ("e", "jump to the next edge"),
             ("enter", "decode the picked channel"), ("up/down", "pick a channel"),
             ("left/right", "scroll"), ("a", "show all")]


def ch_name(profile, ch):
    return la.PROFILES[profile][ch]


def trig_label(profile, trig):
    if not trig:
        return "none"
    ch, cond = trig
    return "%s %s" % (ch_name(profile, ch), {"f": "falling", "r": "rising"}[cond])


TRIGGERS = [None] + [(c, e) for c in range(8) for e in ("f", "r")]


# ================================================================ home
def screen_home(app, s):
    app.esc_quits = True
    sel = s.get("home_sel", 0)
    while app.running:
        st = la.detect()
        prof = s["profile"]
        secs = s["length"] / float(s["rate"])
        rows = [
            ("capture", "%s  %s" % (la.fmt_rate(s["rate"]), la.fmt_time(secs))),
            ("rate", la.fmt_rate(s["rate"])),
            ("length", "%s samples" % la.fmt_count(s["length"])),
            ("trigger", trig_label(prof, s["trigger"])),
            ("pins", prof),
            ("saved captures", str(len(la.captures()))),
            ("about", ""),
        ]
        app.clear()
        app.title("logic", right=st.summary())
        chips = [("bitmagic", st.driver == "fx2lafw"), ("tigard", st.tigard)]
        if st.driver == "fx2lafw" and not la.firmware_ok():
            chips.append(("no firmware", False, True))
        w.chips(app, chips)
        app.list(rows, sel, y=46, row_h=17, size=13, bottom=H - 18)
        app.hint("enter go  left/right change  ? help")
        app.show()
        for k in app.keys(0.8):
            n = len(rows)
            if k.name == "down":
                sel = (sel + 1) % n
            elif k.name == "up":
                sel = (sel - 1) % n
            elif k.name in ("?", "help"):
                _msg(app, ABOUT, "logic  about", HOME_KEYS)
            elif k.name in ("enter", "right", "left"):
                step = -1 if k.name == "left" else 1
                if sel == 1:
                    s["rate"] = _cycle(la.RATES, s["rate"], step)
                elif sel == 2:
                    s["length"] = _cycle(la.LENGTHS, s["length"], step)
                elif sel == 3:
                    s["trigger"] = _cycle(TRIGGERS, s["trigger"], step)
                elif sel == 4:
                    s["profile"] = _cycle(la.PROFILE_KEYS, s["profile"], step)
                elif k.name == "enter":
                    s["home_sel"] = sel
                    return ["capture", "capture", None, None, None, "saved", "about"][sel]
    return "quit"


def _cycle(seq, cur, step):
    try:
        i = seq.index(cur)
    except ValueError:
        i = 0
    return seq[(i + step) % len(seq)]


# ================================================================ capture
def screen_capture(app, s):
    st = la.detect()
    if not st.present:
        _msg(app, "No analyzer found.\n\nPlug the Bitmagic into a USB port (or "
             "a Tigard as a fallback) and try again. lsusb should list 1d50:608c.",
             "logic")
        return "home"
    if st.driver == "fx2lafw" and not la.firmware_ok():
        _msg(app, "The Bitmagic needs the fx2lafw firmware on this computer:\n\n"
             "sudo apt install sigrok-firmware-fx2lafw", "logic")
        return "home"
    rate = s["rate"]
    if st.driver == "ftdi-la" and rate > 2_000_000:
        rate = 2_000_000                                # ftdi-la can't go faster
    cap = la.Capture(st.driver, rate, s["length"], trigger=s["trigger"]).start()
    app.esc_quits = False
    try:
        while app.running and not cap.done:
            app.clear()
            app.title("logic", right=st.summary())
            if cap.waiting:
                w.ctext(app, W // 2, 66, "waiting for %s" % trig_label(s["profile"], s["trigger"]),
                        size=15, bold=True)
            else:
                w.ctext(app, W // 2, 66, "recording", size=15, bold=True)
            w.ctext(app, W // 2, 92, "%s  %s samples  %s" % (
                la.fmt_rate(rate), la.fmt_count(s["length"]),
                la.fmt_time(time.time() - cap.started)), size=12, color=cp0.MID)
            app.hint("esc stop")
            app.show()
            for k in app.keys(0.25):
                if k.name in ("esc", "del"):
                    cap.stop()
        cap.join(3)
    finally:
        app.esc_quits = True
    if not app.running:
        cap.stop()
        return "quit"
    if not cap.ok:
        if cap.error != "stopped":
            _msg(app, "Capture failed:\n\n%s" % cap.error, "logic")
        return "home"
    s["last"] = cap.path
    return ("view", cap.path)


# ================================================================ viewer
TOP, ROW, LEFT = 28, 13, 40          # waveform: 8 rows from y=28, labels left


def screen_view(app, s, path):
    app.busy("loading capture...")
    job = app.background(la.load, path)
    while app.running and not job["done"]:
        app.keys(0.1)
    if job.get("error"):
        _msg(app, "Can't read the capture:\n\n%s" % job["error"], "logic")
        return "home"
    tr = job["result"]
    if tr.n == 0:
        _msg(app, "The capture is empty.", "logic")
        return "home"
    cols = W - LEFT - 6
    start, span, ch = 0, tr.n, 0
    info = {}
    app.esc_quits = False
    try:
        need = True
        while app.running:
            if need:
                if ch not in info:
                    info[ch] = la.describe(tr, ch)
                _draw_view(app, s, tr, start, span, cols, ch, info[ch])
                need = False
            for k in app.keys(0.5):
                need = True
                if k.name in ("esc", "del"):
                    return "home"
                if k.name in ("?", "help"):
                    _msg(app, ABOUT, "logic  about", VIEW_KEYS)
                elif k.name == "down":
                    ch = (ch + 1) % 8
                elif k.name == "up":
                    ch = (ch - 1) % 8
                elif k.name == "right":
                    start = min(tr.n - span, start + max(1, span // 4))
                elif k.name == "left":
                    start = max(0, start - max(1, span // 4))
                elif k.name == "i":
                    mid = start + span // 2
                    span = max(cols // 4, span // 2)
                    start = max(0, min(tr.n - span, mid - span // 2))
                elif k.name == "o":
                    mid = start + span // 2
                    span = min(tr.n, span * 2)
                    start = max(0, min(tr.n - span, mid - span // 2))
                elif k.name == "a":
                    start, span = 0, tr.n
                elif k.name == "e":
                    start, span = _next_edge(tr, ch, start, span)
                elif k.name == "enter":
                    screen_decode(app, s, tr, ch)
                    app.esc_quits = False
    finally:
        app.esc_quits = True
    return "quit"


def _next_edge(tr, ch, start, span):
    """Jump so the next edge after the view's middle sits in the middle."""
    b = tr.bits(ch)
    mid = start + span // 2
    nz = la.np.flatnonzero(la.np.diff(b[mid + 1:])) if mid + 1 < tr.n else []
    if len(nz) == 0:
        return start, span
    edge = mid + 1 + int(nz[0])
    return max(0, min(tr.n - span, edge - span // 2)), span


def _draw_view(app, s, tr, start, span, cols, sel, info):
    prof = s["profile"]
    app.clear()
    app.title(os.path.basename(tr.path)[:22] if tr.path else "logic",
              right="%s  %s" % (la.fmt_rate(tr.rate), la.fmt_time(span / tr.rate)))
    ors, ands = la.column_view(tr, start, span, cols)
    d = app.draw
    for ch in range(8):
        y = TOP + ch * ROW
        hi_y, lo_y = y + 2, y + ROW - 3
        on = ch == sel
        if on:
            d.rectangle((2, y, LEFT - 4, y + ROW - 2), fill=cp0.WHITE)
        app.text(4, y - 1, ch_name(prof, ch)[:5], size=11,
                 color=cp0.BLACK if on else cp0.MID)
        col = cp0.WHITE if on else cp0.MID
        hi = ((ors >> ch) & 1).astype(bool)
        lo = ~((ands >> ch) & 1).astype(bool)
        # draw runs of the same state as single lines (fast on the A53)
        x0 = LEFT
        i, n = 0, len(hi)
        while i < n:
            h, l = hi[i], lo[i]
            j = i + 1
            while j < n and hi[j] == h and lo[j] == l:
                j += 1
            xa, xb = x0 + i, x0 + j - 1
            if h and l:                                 # edges inside the column
                for x in range(xa, xb + 1):
                    d.line((x, hi_y, x, lo_y), fill=col)
            elif h:
                d.line((xa, hi_y, xb, hi_y), fill=col)
            else:
                d.line((xa, lo_y, xb, lo_y), fill=col)
            if i > 0 and not (h and l) and (hi[i - 1] != h):  # step between runs
                d.line((xa, hi_y, xa, lo_y), fill=col)
            i = j
    # position bar
    if span < tr.n:
        bx0 = LEFT + int(cols * start / tr.n)
        bw = max(2, int(cols * span / tr.n))
        d.line((LEFT, TOP + 8 * ROW + 1, LEFT + cols, TOP + 8 * ROW + 1), fill=cp0.DIM)
        d.line((bx0, TOP + 8 * ROW + 1, bx0 + bw, TOP + 8 * ROW + 1), fill=cp0.WHITE, width=2)
    app.text(8, TOP + 8 * ROW + 4, "%s  %s" % (ch_name(prof, sel), info), size=11)
    app.hint("i/o zoom  e next edge  enter decode  ? help")
    app.show()


# ================================================================ decode
def screen_decode(app, s, tr, ch):
    prof = s["profile"]
    opts = []                                           # (label, proto, pins)
    for proto, pins in la.DECODERS.get(prof, {}).items():
        names = "/".join(ch_name(prof, c) for c in pins.values())
        opts.append(("%s  (%s)" % (proto, names), proto, pins))
    if not any(o[1] == "uart" and o[2] == {"rx": ch} for o in opts):
        opts.append(("uart on %s" % ch_name(prof, ch), "uart", {"rx": ch}))
    if prof == "plain":
        opts.append(("i2c  pick pins", "i2c", None))
        opts.append(("spi  pick pins", "spi", None))
    i = app.menu([o[0] for o in opts], title="decode")
    if i is None:
        return
    label, proto, pins = opts[i]
    if pins is None:
        pins = _pick_pins(app, prof, ["scl", "sda"] if proto == "i2c"
                          else ["clk", "mosi", "miso", "cs"])
        if pins is None:
            return
    baud = None
    if proto == "uart":
        st = la.channel_stats(tr, pins.get("rx", ch))
        guess = la.guess_baud(st.get("min_pulse"), tr.rate)
        choices = (["auto  (%d)" % guess] if guess else []) + [str(b) for b in la.STD_BAUDS[::-1]]
        j = app.menu(choices, title="baud")
        if j is None:
            return
        baud = guess if (guess and j == 0) else int(choices[j])
    app.busy("decoding %s..." % proto)
    job = app.background(la.decode, tr.path, proto, pins, baud, tr)
    while app.running and not job["done"]:
        app.keys(0.1)
    if job.get("error"):
        _msg(app, "Decode failed:\n\n%s" % job["error"], "decode")
        return
    lines = job["result"] or [("nothing decoded: wrong pins or baud?", False)]
    _save_decode(tr.path, proto, lines)
    _show_lines(app, proto, lines)


def _pick_pins(app, prof, roles):
    pins = {}
    for n, role in enumerate(roles):
        names = ["%s  (d%d)" % (ch_name(prof, c), c) for c in range(8)]
        if role == "cs":
            names.append("none")
        j = app.menu(names, title="%s pin" % role, selected=n)
        if j is None:
            return None
        if j < 8:
            pins[role] = j
    return pins


def _save_decode(path, proto, lines):
    try:
        with open(path[:-3] + "-%s.txt" % proto, "w") as f:
            for t, head in lines:
                f.write(("# %s\n" if head else "%s\n") % t)
    except OSError:
        pass


def _show_lines(app, title, lines):
    entries = [(t, cp0.ACCENT if head else cp0.WHITE) for t, head in lines]
    scroll = 0
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title(title, right="%d lines" % len(lines))
            mx = w.log_view(app, entries, scroll)
            scroll = min(scroll, mx)
            app.hint("up/down scroll  esc back")
            app.show()
            for k in app.keys(0.5):
                if k.name == "up":
                    scroll += 3
                elif k.name == "down":
                    scroll = max(0, scroll - 3)
                elif k.name in ("esc", "del", "enter"):
                    return
    finally:
        app.esc_quits = old


# ================================================================ saved
def screen_saved(app, s):
    caps = la.captures()
    if not caps:
        _msg(app, "No captures yet.", "saved")
        return "home"
    items = ["%s  %s" % (os.path.basename(p)[:-3], _size(sz)) for p, sz, _ in caps]
    i = app.menu(items, title="saved captures")
    if i is None:
        return "home"
    return ("view", caps[i][0])


def _size(n):
    return "%dk" % (n // 1024) if n < 1 << 20 else "%.1fM" % (n / float(1 << 20))


def _msg(app, text, title, keys=None):
    old, app.esc_quits = app.esc_quits, False
    try:
        app.message(text, title=title, keys=keys)
    finally:
        app.esc_quits = old


# ================================================================ main
def _pos_setting(name, default):
    """A positive whole-number setting ("4e6" ok); anything else -> default,
    so a typo can't crash startup or divide by zero."""
    try:
        v = int(float(cp0.setting(name, default)))
    except (TypeError, ValueError, OverflowError):
        return default
    return v if v > 0 else default


def main():
    app = cp0.App("logic")
    st = la.detect()
    s = {"rate": _pos_setting("LOGIC_RATE", 4_000_000),
         "length": min(_pos_setting("LOGIC_SAMPLES", 1_000_000), la.MAX_SAMPLES),
         "trigger": None, "profile": la.default_profile(st), "last": None}
    if la.np is None:
        _msg(app, "numpy is missing:\n\nsudo apt install python3-numpy", "logic")
        return
    nxt = "home"
    while app.running and nxt != "quit":
        if nxt == "home":
            nxt = screen_home(app, s)
        elif nxt == "capture":
            nxt = screen_capture(app, s)
        elif nxt == "saved":
            nxt = screen_saved(app, s)
        elif nxt == "about":
            _msg(app, ABOUT, "logic  about")
            nxt = "home"
        elif isinstance(nxt, tuple) and nxt[0] == "view":
            nxt = screen_view(app, s, nxt[1])
        else:
            nxt = "home"


if __name__ == "__main__":
    main()
