#!/usr/bin/env python3
"""alerts: your ntfy notifications on the CardputerZero.

A newest-first inbox for one ntfy topic. A filled dot marks messages that are
new since you last looked, high-priority ones are bold with a "!", and Enter
opens the full message. m marks everything seen, r refreshes. Read-only.

w opens the weather radio: an offline source. With an RTL-SDR dongle it finds
the local NOAA Weather Radio channel, plays it, and decodes the digital alert
headers (SAME) into this inbox, tagged #weather-radio. wxradio.py holds the
radio, same.py the header parser (self-test: python3 same.py).

ntfy.py holds the reader and token; this file only draws. Set ALERTS_URL (and
optionally ALERTS_TOPIC) in ~/.config/cp0/settings and put an access token in
~/.config/cp0/tokens/ntfy-token. The token is never shown. Without them the app
shows a setup screen.

Preview without a device or server (sample inbox):
    tools/cp0-preview apps/alerts
    tools/cp0-preview apps/alerts "wait:1 down enter wait:1 esc"
    CP0_DEMO_SETUP=1 tools/cp0-preview apps/alerts
    CP0_DEMO_ERROR=1 tools/cp0-preview apps/alerts
    tools/cp0-preview apps/alerts "wait:1 w wait:2 enter wait:2 enter esc esc esc"
    CP0_DEMO_NODONGLE=1 tools/cp0-preview apps/alerts "wait:1 w wait:1 esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import ntfy as nt

try:
    import wxradio as wx
except Exception:  # noqa: BLE001 - the inbox works without the weather radio
    wx = None

W, H = cp0.W, cp0.H
Y0, Y1 = 28, H - 18
ROW = 30

_PRIO = {1: "min", 2: "low", 3: "default", 4: "high", 5: "urgent"}


def _ago(epoch):
    d = int(time.time() - (epoch or 0))
    if d < 60:
        return "%ds" % d
    if d < 3600:
        return "%dm" % (d // 60)
    if d < 86400:
        return "%dh" % (d // 3600)
    return "%dd" % (d // 86400)


def _title(m):
    return m["title"] or (m["message"].split("\n")[0] if m["message"] else "(no text)")


def _body(m):
    if m["title"]:
        return m["message"].replace("\n", "  ")
    rest = m["message"].split("\n")[1:]
    return "  ".join(rest)


def _fit(app, s, avail, size):
    if app.text_width(s, size) <= avail:
        return s
    while s and app.text_width(s + "…", size) > avail:
        s = s[:-1]
    return (s + "…") if s else ""


def inbox(net):
    """The ntfy result with the weather-radio alerts merged in, newest first.
    With none stored it is the ntfy result untouched. When ntfy is not set up
    or unreachable the radio alerts still list, and `net` says what is wrong."""
    try:
        radio = wx.stored() if wx else []
    except Exception:  # noqa: BLE001
        radio = []
    if not radio:
        return net
    seen = nt._seen()
    for m in radio:
        m["new"] = nt.is_new(m, seen) and not m.get("test")   # tests stay quiet
    data = dict(net)
    if net.get("setup"):
        data["net"] = "ntfy not set up"
    elif not net.get("ok"):
        data["net"] = "ntfy offline"
    data["ok"], data["setup"] = True, False
    data["msgs"] = sorted(net.get("msgs", []) + radio, key=lambda m: m["time"], reverse=True)
    data["new"] = sum(1 for m in data["msgs"] if m.get("new"))
    return data


WX_HINT = "  w radio" if wx else ""


# ---------------------------------------------------------------- list
def draw_list(app, data, sel):
    msgs = data.get("msgs", [])
    new = data.get("new", 0)
    right = ("%d new" % new) if new else ("%d" % len(msgs) if msgs else "")
    if data.get("net"):
        right = data["net"] + (" · " + right if new else "")
    app.title("alerts", right=right)

    if data.get("setup") == "url":
        return _center(app, [("setup needed", 17, cp0.WHITE),
                             ("no ntfy server set", 13, cp0.MID),
                             ("set %s in" % nt.URL_KEY, 12, cp0.DIM),
                             ("~/.config/cp0/settings", 12, cp0.DIM)],
                      "esc" + WX_HINT)
    if data.get("setup"):
        return _center(app, [("setup needed", 17, cp0.WHITE),
                             ("no ntfy token on this device", 13, cp0.MID),
                             ("put it in ~/.config/cp0/tokens/ntfy-token", 12, cp0.DIM)],
                      "esc" + WX_HINT)
    if not data.get("ok"):
        return _center(app, [("can't reach ntfy", 15, cp0.WHITE),
                             (data.get("error") or "check the network", 12, cp0.MID)],
                      "r retry  esc" + WX_HINT)
    if not msgs:
        return _center(app, [("all quiet", 17, cp0.WHITE),
                             ("no notifications on '%s'" % data.get("topic", "alerts"), 13, cp0.MID)],
                      "r refresh  esc" + WX_HINT)

    rows = (Y1 - Y0) // ROW
    top = getattr(app, "_top", 0)
    if sel < top:
        top = sel
    if sel >= top + rows:
        top = sel - rows + 1
    top = max(0, min(top, max(0, len(msgs) - rows)))
    app._top = top

    for i in range(top, min(len(msgs), top + rows)):
        m = msgs[i]
        y = Y0 + (i - top) * ROW
        on = i == sel
        if on:
            app.rect(4, y, W - 8, ROW - 2, fill=cp0.WHITE)
        fg = cp0.BLACK if on else cp0.WHITE
        dim = cp0.BLACK if on else cp0.DIM
        hi = m["priority"] >= 4

        if m.get("new"):
            app.rect(8, y + 5, 7, 7, fill=fg)          # new-message dot
        tx = 20
        if hi:                                          # red = urgent (5), amber = high (4)
            bang = cp0.BAD if m["priority"] >= 5 else cp0.WARN
            app.text(tx, y + 2, "!", size=15, bold=True, color=bang)
            tx += 12
        tcol = fg if (hi or m.get("new")) else (cp0.BLACK if on else cp0.MID)
        ago = _ago(m["time"])
        aw = app.text_width(ago, 11)
        title = _fit(app, _title(m), (W - 24) - tx - aw - 8, 14)
        app.text(tx, y + 2, title, size=14, bold=hi, color=tcol)
        app.text(8, y + 3, ago, size=11, color=dim, align="right", width=W - 18)

        body = _body(m)
        if body:
            app.text(20, y + 17, _fit(app, body, W - 32, 11), size=11, color=dim)

    if len(msgs) > rows:
        total = len(msgs) * ROW
        view = Y1 - Y0
        bh = max(6, view * view // total)
        by = Y0 + (view - bh) * top // max(1, len(msgs) - rows)
        app.rect(W - 3, by, 2, bh, fill=cp0.DIM)

    app.hint("enter · m seen · r · w radio · ? · esc" if wx
             else "enter open · m seen · r · ? help · esc")


# ---------------------------------------------------------------- detail
def detail(app, m, scroll=0):
    app.title("alerts", right=_PRIO.get(m["priority"], ""))
    y = 30
    for ln in app.wrap(_title(m), width=W - 16, size=15)[:2]:
        app.text(10, y, ln, size=15, bold=True)
        y += 17

    tags = "  ".join("#" + t for t in (m.get("tags") or []))
    meta = time.strftime("%b %-d  %-I:%M %p", time.localtime(m["time"]))
    app.text(10, y, meta + ("   " + tags if tags else ""), size=11, color=cp0.DIM)
    y += 16
    app.line(8, y, W - 8, y, cp0.DIM)
    y += 4

    body = m["message"] if m["title"] else "\n".join(m["message"].split("\n")[1:])
    lines = app.wrap(body or "(no body)", width=W - 20, size=13)
    avail = (Y1 - y) // 15
    scroll = max(0, min(scroll, max(0, len(lines) - avail)))
    for ln in lines[scroll:scroll + avail]:
        app.text(10, y, ln, size=13, color=cp0.WHITE)
        y += 15

    more = len(lines) > avail
    app.hint(("up/down scroll · esc back" if more else "esc back"))
    return scroll


# ---------------------------------------------------------------- weather radio
WX_TITLE = "alerts · weather radio"
WX_ROW = 17


def draw_wx_no(app, why):
    app.title(WX_TITLE)
    lines = [("can't use the radio", 15, cp0.WHITE)]
    lines += [(ln, 13, cp0.MID) for ln in app.wrap(why, width=W - 40, size=13)[:2]]
    lines.append(("the inbox works without it", 12, cp0.DIM))
    _center(app, lines, "esc back")


def draw_wx_scan(app, radio, sel):
    """The seven channels with their measured level; the strongest is marked."""
    app.title(WX_TITLE, right="measuring" if radio.scanning else "pick a channel")
    lo, hi = wx.rtlsdr.SIG_NARROW
    for i, mhz in enumerate(wx.CHANNELS):
        y = 27 + i * WX_ROW
        on = i == sel
        if on:
            app.rect(4, y, W - 8, WX_ROW - 1, fill=cp0.WHITE)
        fg = cp0.BLACK if on else cp0.WHITE
        dim = cp0.BLACK if on else cp0.MID
        app.text(10, y, "%.3f" % mhz, size=13, bold=(i == radio.best), color=fg)
        db = radio.levels[i]
        bx, bw = 76, 110
        app.rect(bx, y + 5, bw, 6, color=dim)
        if db is not None:
            frac = max(0.0, min(1.0, (db - lo) / (hi - lo)))
            app.rect(bx, y + 5, max(1, int(bw * frac)), 6, fill=fg)
            val = "%.0f dB" % db
        else:
            val = "…" if radio.scanning and i >= radio.scan_i else "none"
        app.text(bx + bw + 8, y + 1, val, size=11, color=dim)
        if i == radio.best:
            app.text(8, y + 1, "no clear station" if radio.weak else "strongest", size=11, color=fg, align="right", width=W - 20)
    app.hint("enter listen · r rescan · esc back")


def draw_wx_mon(app, radio, freq):
    on = radio.freq is not None
    app.title(WX_TITLE, right="on air" if on else "stopped")
    app.text(0, 28, "%.3f" % freq, size=34, bold=True, align="center", width=W)
    if radio.error:
        note = radio.error
    else:
        note = {"on": "listening for alert headers",
                "missing": "no decoder here: listening only",
                "stopped": "decoder stopped: listening only"}.get(radio.decoder, "stopped")
    app.text(0, 72, "MHz · " + note, size=12, color=cp0.MID, align="center", width=W)
    app.line(8, 94, W - 8, 94, cp0.DIM)
    if radio.heard:
        m = radio.heard[0]
        quiet = m.get("test")
        head = _fit(app, ("" if quiet else "! ") + _title(m), W - 20, 15)
        app.text(10, 101, head, size=15, bold=not quiet, color=cp0.MID if quiet else cp0.WHITE)
        sub = "%d heard · saved to the inbox" % len(radio.heard)
        app.text(10, 122, sub, size=11, color=cp0.DIM)
        app.hint("enter open · esc channels")
    else:
        app.text(10, 101, "no alerts heard yet", size=13, color=cp0.MID)
        app.text(10, 120, "a warning starts with a data burst", size=11, color=cp0.DIM)
        app.hint("esc channels")


def _center(app, lines, hint):
    y = 56
    for s, size, col in lines:
        app.text(0, y, s, size=size, color=col, align="center", width=W)
        y += size + 8
    app.hint(hint)


KEYS = {
    "list": [("up/down", "move"), ("enter", "open the message"), ("m", "mark everything seen"),
             ("r", "refresh"), ("w", "weather radio (needs a dongle)")],
    "detail": [("up/down", "scroll a long message")],
    "wxno": [],
    "wxscan": [("up/down", "pick a channel"), ("enter", "listen to it"), ("r", "measure again"),
               ("esc", "stop the radio")],
    "wxmon": [("enter", "open the last alert heard"), ("esc", "back to the channels")],
}


def about(app, view="list"):
    app.message(
        "alerts is an ntfy inbox, newest first. A filled dot marks messages that "
        "are new since you last looked; a bold '!' marks high or urgent "
        "priority.\n\n"
        "w is the weather radio, an alert source that needs no network. With "
        "an RTL-SDR dongle it measures the seven NOAA Weather Radio channels, "
        "marks the strongest, and plays the one you pick. While it plays, the "
        "digital header sent before each warning is decoded into the inbox "
        "with the tag #weather-radio (event, areas, issue and expiry time, "
        "station). Weekly tests are kept but shown dim. It only works while "
        "that screen is open; esc stops it and frees the dongle.\n\n"
        "Read-only: it never publishes. ALERTS_URL and ALERTS_TOPIC in "
        "~/.config/cp0/settings pick the server and topic (default 'alerts'). "
        "The token goes in ~/.config/cp0/tokens/ntfy-token and is never shown.",
        title="alerts  about", keys=KEYS.get(view) or None)


# ---------------------------------------------------------------- main
def run(app, radio):
    app.busy("loading alerts...")
    net = nt.fetch()                 # what ntfy said
    data = inbox(net)                # + weather-radio alerts
    sel = 0
    view = "list"                    # list | detail | wxno | wxscan | wxmon
    back = "list"                    # where detail returns to
    cur = None
    dscroll = 0
    need = True
    wx_why = ""
    wx_sel, wx_moved, wx_freq = 0, False, wx.CHANNELS[-1] if wx else 0.0
    while app.running:
        app.esc_quits = (view == "list")
        msgs = data.get("msgs", [])
        if sel >= len(msgs):
            sel = max(0, len(msgs) - 1)

        if view == "wxscan":         # these two change by themselves
            if radio.best is not None and not wx_moved:
                wx_sel = radio.best
            need = True
        elif view == "wxmon":
            radio.poll()
            need = True

        if need:
            app.clear()
            if view == "list":
                draw_list(app, data, sel)
            elif view == "detail":
                dscroll = detail(app, cur, dscroll)
            elif view == "wxno":
                draw_wx_no(app, wx_why)
            elif view == "wxscan":
                draw_wx_scan(app, radio, wx_sel)
            else:
                draw_wx_mon(app, radio, wx_freq)
            app.show()
            need = False

        for k in app.keys(0.5 if view in ("list", "detail", "wxno") else 0.25):
            need = True
            n = k.name
            if view == "list":
                if n in ("down", "j"):
                    sel = min(len(msgs) - 1, sel + 1) if msgs else 0
                elif n in ("up", "k"):
                    sel = max(0, sel - 1)
                elif n == "enter" and msgs:
                    cur = msgs[sel]
                    dscroll = 0
                    view, back = "detail", "list"
                elif n == "m" and msgs:
                    nt.mark_seen(msgs)
                    net = nt.fetch()
                    data = inbox(net)
                elif n == "r":
                    app.busy("loading alerts...")
                    net = nt.fetch()
                    data = inbox(net)
                elif n == "w" and radio:
                    wx_why = radio.open()          # takes the dongle, or says why not
                    if wx_why:
                        view = "wxno"
                    else:
                        view, wx_moved = "wxscan", False
                        radio.scan()
                elif n in ("?", "help"):
                    about(app, view)
            elif view == "detail":
                if n in ("esc", "del", "left"):
                    view = back
                elif n in ("down", "j"):
                    dscroll += 1
                elif n in ("up", "k"):
                    dscroll = max(0, dscroll - 1)
                elif n in ("?", "help"):
                    about(app, view)
            elif view == "wxno":
                if n in ("esc", "del", "left"):
                    view = "list"
                elif n in ("?", "help"):
                    about(app, view)
            elif view == "wxscan":
                if n in ("esc", "del"):
                    app.busy("stopping the radio...")
                    radio.close()                  # frees the dongle
                    data = inbox(net)
                    view = "list"
                elif n in ("down", "j"):
                    wx_sel, wx_moved = min(len(wx.CHANNELS) - 1, wx_sel + 1), True
                elif n in ("up", "k"):
                    wx_sel, wx_moved = max(0, wx_sel - 1), True
                elif n == "enter":
                    wx_freq = wx.CHANNELS[wx_sel]
                    app.busy("tuning %.3f..." % wx_freq)
                    radio.listen(wx_freq)          # ends a scan still running
                    view = "wxmon"
                elif n == "r":
                    wx_moved = False
                    radio.scan()
                elif n in ("?", "help"):
                    about(app, view)
            else:                                  # wxmon
                if n in ("esc", "del", "left"):
                    radio.stop_listen()
                    view = "wxscan"
                elif n == "enter" and radio.heard:
                    cur = radio.heard[0]
                    dscroll = 0
                    view, back = "detail", "wxmon"
                elif n in ("?", "help"):
                    about(app, view)


def main():
    app = cp0.App("alerts", fps=20)
    radio = None
    try:
        radio = wx.Radio() if wx else None
    except Exception:  # noqa: BLE001
        pass
    try:
        run(app, radio)
    finally:
        if radio:
            radio.close()            # stop rtl_fm + decoder, release the dongle


if __name__ == "__main__":
    main()
