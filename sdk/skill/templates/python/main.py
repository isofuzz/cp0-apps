#!/usr/bin/env python3
"""__LABEL__: a CardputerZero app. See the cp0-app skill for the toolkit (import cp0)."""
import cp0

app = cp0.App("__NAME__")
items = ["first", "second", "third"]
sel = 0
status = "enter: pick  esc: quit"

while app.running:
    for k in app.keys():
        if k.name == "up":              # bare f/x/z/c arrive as arrows too
            sel = (sel - 1) % len(items)
        elif k.name == "down":
            sel = (sel + 1) % len(items)
        elif k.name == "enter":
            status = "picked " + items[sel]

    app.clear()
    app.title("__LABEL__")
    for i, it in enumerate(items):
        y = 34 + i * 22
        if i == sel:
            app.rect(4, y - 2, cp0.W - 8, 21, fill=cp0.WHITE)
        app.text(10, y, it, color=cp0.BLACK if i == sel else cp0.WHITE)
    app.hint(status)
    app.show()
