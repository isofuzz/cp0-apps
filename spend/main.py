#!/usr/bin/env python3
"""spend: what you spent this week, from a Sure budget, on the CardputerZero.

Shows the total spent in large type, a per-day sparkline and the recent
ledger. Enter on a row opens the full transaction; w and m switch between this
week and this month. Read-only: nothing in Sure is changed.

sure.py holds the API client and key; this file only draws. Set SPEND_URL in
~/.config/cp0/settings and put an API key in ~/.config/cp0/tokens/sure-key. The key
is never shown. Without them the app shows a setup screen.

Preview without a device or server (sample week):
    tools/cp0-preview apps/spend
    tools/cp0-preview apps/spend "wait:1 m wait:1 down down enter wait:1 esc"
    CP0_DEMO_SETUP=1 tools/cp0-preview apps/spend
    CP0_DEMO_ERROR=1 tools/cp0-preview apps/spend
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as wd
import sure as su

W, H = cp0.W, cp0.H
Y0, Y1 = 88, H - 18                 # ledger area, below the total
ROW = 15


def _m(cents):
    return "$%s" % format(cents / 100.0, ",.2f")


def _fit(app, s, avail, size):
    if app.text_width(s, size) <= avail:
        return s
    while s and app.text_width(s + "…", size) > avail:
        s = s[:-1]
    return (s + "…") if s else ""


# ---------------------------------------------------------------- overview
def overview(app, data, sel):
    app.title("spend", right=data.get("label", ""))

    if data.get("setup") == "url":
        return _need_url(app)
    if data.get("setup"):
        return _setup(app)
    if not data.get("ok"):
        return _error(app, data.get("error"))

    spent = data["spent"]
    wd.big_number(app, 10, 28, _m(spent), label="spent  %d txns" % data["count"])

    daily = data.get("daily") or []
    if len(daily) >= 2:
        app.text(214, 28, "daily", size=11, color=cp0.DIM)
        wd.sparkline(app, [c / 100.0 for c in daily], 214, 42, 96, 24, color=cp0.WHITE, grid=True)
    inc = data.get("income") or 0
    if inc:
        app.text(214, 70, "in  +" + _m(inc), size=11, color=cp0.DIM, align="right", width=W - 220)

    app.line(8, 84, W - 8, 84, cp0.DIM)

    txns = data["txns"]
    if not txns:
        app.text(0, 112, "no transactions this period", size=13, color=cp0.MID,
                 align="center", width=W)
        app.hint("w week · m month · r refresh · esc")
        return

    rows = (Y1 - Y0) // ROW
    top = getattr(app, "_top", 0)
    if sel < top:
        top = sel
    if sel >= top + rows:
        top = sel - rows + 1
    top = max(0, min(top, max(0, len(txns) - rows)))
    app._top = top

    for i in range(top, min(len(txns), top + rows)):
        t = txns[i]
        y = Y0 + (i - top) * ROW
        on = i == sel
        if on:
            app.rect(4, y, W - 8, ROW - 1, fill=cp0.WHITE)
        income = t["kind"] == "income"
        amt = ("+" + _m(t["cents"])) if income else _m(t["cents"])
        aw = app.text_width(amt, 13)
        fg = cp0.BLACK if on else cp0.WHITE
        ac = cp0.BLACK if on else (cp0.DIM if income else cp0.WHITE)
        name = _fit(app, t["name"], (W - 24) - aw - 8, 13)
        app.text(10, y + 1, name, size=13, color=fg)
        app.text(10, y + 1, amt, size=13, color=ac, align="right", width=W - 20)

    if len(txns) > rows:
        total = len(txns) * ROW
        view = Y1 - Y0
        bh = max(6, view * view // total)
        by = Y0 + (view - bh) * top // max(1, len(txns) - rows)
        app.rect(W - 3, by, 2, bh, fill=cp0.DIM)

    app.hint("enter detail · w week · m month · r · esc")


# ---------------------------------------------------------------- detail
def detail(app, t):
    app.title("spend", right=t.get("date", ""))
    income = t["kind"] == "income"
    lines = app.wrap(t["name"], width=W - 20, size=15)[:2]
    y = 30
    for ln in lines:
        app.text(10, y, ln, size=15, bold=True)
        y += 17
    amt = ("+" + _m(t["cents"])) if income else _m(t["cents"])
    wd.big_number(app, 10, y + 2, amt, size=32, color=cp0.MID if income else cp0.WHITE)
    app.text(10, y + 6, "in" if income else "out", size=11, color=cp0.DIM,
             align="right", width=W - 16)
    yy = y + 44
    _kv(app, yy, "category", t.get("category") or "--"); yy += 18
    _kv(app, yy, "account", t.get("account") or "--"); yy += 18
    if t.get("notes"):
        note = _fit(app, t["notes"], W - 90, 13)
        _kv(app, yy, "note", note)
    app.hint("esc back")


def _kv(app, y, k, v):
    app.text(10, y, k, size=12, color=cp0.MID)
    app.text(84, y, v, size=13, color=cp0.WHITE)


# ---------------------------------------------------------------- states
def _setup(app):
    for s, yy, sz, c in [("setup needed", 54, 17, cp0.WHITE),
                         ("no Sure key on this device", 78, 13, cp0.MID),
                         ("put it in ~/.config/cp0/tokens/sure-key", 98, 12, cp0.DIM)]:
        app.text(0, yy, s, size=sz, color=c, align="center", width=W)
    app.hint("esc")


def _need_url(app):
    for s, yy, sz, c in [("setup needed", 54, 17, cp0.WHITE),
                         ("no Sure server set", 78, 13, cp0.MID),
                         ("set %s in" % su.URL_KEY, 98, 12, cp0.DIM),
                         ("~/.config/cp0/settings", 116, 12, cp0.DIM)]:
        app.text(0, yy, s, size=sz, color=c, align="center", width=W)
    app.hint("esc")


def _error(app, err):
    for s, yy, sz, c in [("can't reach Sure", 60, 15, cp0.WHITE),
                         (err or "check the network", 84, 12, cp0.MID)]:
        app.text(0, yy, s, size=sz, color=c, align="center", width=W)
    app.hint("r retry · esc")


def about(app, keys=None):
    app.message(
        "spend shows money going out of your Sure budget: the total for the "
        "period, a per-day trend and the recent ledger.\n\n"
        "The total counts expenses only. Transfers between your own accounts are "
        "left out, and income is listed separately as dim +amounts.\n\n"
        "Read-only: nothing in Sure is changed. SPEND_URL in "
        "~/.config/cp0/settings is the server address. The API key goes in "
        "~/.config/cp0/tokens/sure-key and is never shown.",
        title="spend  about", keys=keys)


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("spend", fps=20)
    app.busy("loading spending...")
    period = "week"
    data = su.summary(period)
    sel = 0
    view = "list"
    cur = None
    need = True
    while app.running:
        app.esc_quits = (view == "list")
        txns = data.get("txns", [])
        if sel >= len(txns):
            sel = max(0, len(txns) - 1)

        if need:
            app.clear()
            if view == "list":
                overview(app, data, sel)
            else:
                detail(app, cur)
            app.show()
            need = False

        for k in app.keys(0.5):
            need = True
            n = k.name
            if view == "list":
                if n in ("down", "j"):
                    sel = min(len(txns) - 1, sel + 1) if txns else 0
                elif n in ("up", "k"):
                    sel = max(0, sel - 1)
                elif n == "enter" and txns:
                    cur = txns[sel]
                    view = "detail"
                elif n in ("w", "m"):
                    period = "week" if n == "w" else "month"
                    app.busy("loading spending...")
                    data = su.summary(period)
                    sel = 0
                    app._top = 0
                elif n == "r":
                    app.busy("loading spending...")
                    data = su.summary(period)
                elif n in ("?", "help"):
                    about(app, [("up/down", "move"), ("enter", "open a transaction"),
                                ("w", "this week"), ("m", "this month"),
                                ("r", "refresh")])
            else:
                if n in ("esc", "del", "left"):
                    view = "list"
                elif n in ("?", "help"):
                    about(app)


if __name__ == "__main__":
    main()
