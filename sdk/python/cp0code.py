"""cp0code: a shared code viewer and a simple line editor.

Used wherever an app wants to show or lightly edit source on the device -- the
flasher (the agent's sketch) and the code app (a project's files). Deliberately
simple: the viewer scrolls (line numbers, long lines pan sideways); the editor
works one line at a time (pick a line, edit it in place, add or delete lines),
which is what the 46-key board does well. No syntax colouring -- clarity over
cleverness, and easy to open-source. UI-free logic (load/save) is split out so
it can be tested headless.
"""
import os

import cp0

W, H = cp0.W, cp0.H
GUT = 34                                   # line-number gutter (px)
Y0 = 26
SIZE = 11
ROW = SIZE + 3
PAN = 8                                     # chars to pan on left/right


def load_lines(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().split("\n")
    except FileNotFoundError:
        return [""]


def save_lines(path, lines):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def view(app, text, title="code"):
    """Read-only viewer. `text` is a string, or a path to read if it's a file."""
    if isinstance(text, str) and "\n" not in text and os.path.isfile(text):
        with open(text, encoding="utf-8", errors="replace") as f:
            text = f.read()
    _browse(app, (text or "").split("\n"), title, editable=False)


def edit(app, path, title=None):
    """Edit a file one line at a time. Returns True if it changed on disk."""
    before = load_lines(path)
    after = _browse(app, list(before), title or os.path.basename(path), editable=True)
    if after != before:
        save_lines(path, after)
        return True
    return False


def _vis_rows():
    return max(1, (H - Y0 - 16) // ROW)


def _browse(app, lines, title, editable):
    sel, top, col = 0, 0, 0
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            if not lines:
                lines = [""]
            sel = max(0, min(sel, len(lines) - 1))
            vis = _vis_rows()
            top = sel if sel < top else (sel - vis + 1 if sel >= top + vis else top)
            top = max(0, min(top, max(0, len(lines) - vis)))
            app.clear()
            app.title(title, right=("%d/%d" % (sel + 1, len(lines)) if editable
                                    else "%d lines" % len(lines)))
            y = Y0
            for i in range(top, min(top + vis, len(lines))):
                if editable and i == sel:
                    app.rect(2, y - 1, W - 4, ROW, cp0.MID, fill=cp0.MID)
                app.text(GUT - 6, y, str(i + 1), size=SIZE, color=cp0.DIM, align="right", width=GUT - 10)
                app.text(GUT, y, lines[i][col:] if col else lines[i], size=SIZE, color=cp0.WHITE)
                y += ROW
            app.hint("enter edit  a add  del delete  esc save" if editable
                     else "up/down scroll  left/right pan  esc back")
            app.show()
            for k in app.keys(0.3):
                n = k.name
                sel = max(0, min(sel, len(lines) - 1))      # several queued keys: stay on a real line
                if n == "esc":
                    return lines
                if n == "down":
                    sel += 1
                elif n == "up":
                    sel = max(0, sel - 1)
                elif n == "right":
                    col += PAN
                elif n == "left":
                    col = max(0, col - PAN)
                elif editable and n == "enter":
                    s = app.input("edit line %d" % (sel + 1), lines[sel])
                    if s is not None:
                        lines[sel] = s
                elif editable and k.ch == "a":
                    s = app.input("new line after %d" % (sel + 1), "")
                    if s is not None:
                        lines.insert(sel + 1, s)
                        sel += 1
                elif editable and n == "del":
                    if len(lines) > 1:
                        lines.pop(sel)
                    else:
                        lines[0] = ""
    finally:
        app.esc_quits = old
    return lines
