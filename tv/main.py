#!/usr/bin/env python3
"""tv: an on-screen remote for an Android TV or Google TV.

The Cardputer keyboard is the remote: an arrow key sends DPAD_UP and so on. The
screen lists what each key does, echoes the last key sent and shows whether the
TV is reachable.

  arrows move   enter ok   esc back   h home   space play/pause
  + / - volume  m mute      p power
  n netflix  a max  j jellyfin  g moonlight  s steamlink
  r reconnect   q quit   ? help

Everything goes over adb to the address in TV_ADDR (~/.config/cp0/settings);
see tv.py. Preview with sample state (keys are echoed, nothing is sent):
    tools/cp0-preview apps/tv "wait:1 up up enter wait:1 n"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import tv as T

W, H = cp0.W, cp0.H

# Cardputer key name -> remote action (keycode name in tv.KEYCODES).
KEYMAP = {
    "up": "up", "down": "down", "left": "left", "right": "right",
    "enter": "center", "esc": "back", "b": "back", "del": "back",
    "h": "home", "space": "playpause", "m": "mute", "p": "power",
    "+": "volup", "=": "volup", "-": "voldown", "_": "voldown",
    "[": "prev", "]": "next",
}

STATUS_WORD = {"ready": "ready", "unauthorized": "not approved",
               "offline": "offline", "absent": "not found",
               "no-adb": "no adb", "no-addr": "setup"}


def _status_dot(app, st):
    filled = st == "ready"
    app.rect(W - 92, 5, 8, 8, fill=cp0.WHITE) if filled else app.rect(W - 92, 5, 8, 8, color=cp0.MID)
    app.text(W - 78, 4, STATUS_WORD.get(st, st), size=12,
             color=cp0.WHITE if filled else cp0.MID)


def _legend(app):
    rows_l = [("arrows", "move"), ("enter", "ok"), ("esc", "back"), ("h", "home")]
    rows_r = [("space", "play/pause"), ("+ -", "volume"), ("m", "mute"), ("p", "power")]
    y0, step = 30, 17
    for i, (k, v) in enumerate(rows_l):
        app.text(12, y0 + i * step, k, size=13, color=cp0.WHITE)
        app.text(70, y0 + i * step, v, size=13, color=cp0.MID)
    for i, (k, v) in enumerate(rows_r):
        app.text(168, y0 + i * step, k, size=13, color=cp0.WHITE)
        app.text(214, y0 + i * step, v, size=13, color=cp0.MID)
    app.line(8, 100, W - 8, 100, cp0.DIM)
    short = {"moonlight": "moon", "steamlink": "steam", "jellyfin": "jelly"}
    apps_s = "  ".join("%s %s" % (k, short.get(lbl, lbl)) for (k, lbl, _) in T.APPS)
    app.text(10, 104, apps_s, size=11, color=cp0.MID)


def draw(app, st, flash):
    app.title("tv")
    _status_dot(app, st)
    _legend(app)
    # the last key sent, or a status line
    now = time.time()
    if flash and now - flash[1] < 0.6:
        app.text(0, 124, flash[0], size=26, bold=True, align="center", width=W)
    elif st == "ready":
        app.text(0, 128, "ready: your keys drive the TV", size=13,
                 color=cp0.DIM, align="center", width=W)
    elif st == "unauthorized":
        app.text(0, 122, "approve this device on the TV", size=14, bold=True,
                 align="center", width=W)
        app.text(0, 140, "then press r", size=12, color=cp0.DIM, align="center", width=W)
    elif st == "no-addr":
        app.text(0, 122, "set %s in" % T.ADDR_KEY, size=14, bold=True,
                 align="center", width=W)
        app.text(0, 140, "~/.config/cp0/settings", size=12, color=cp0.DIM,
                 align="center", width=W)
    elif st == "no-adb":
        app.text(0, 128, "adb not installed on the Zero", size=13,
                 color=cp0.MID, align="center", width=W)
    else:
        app.text(0, 122, "TV not reachable", size=14, bold=True, align="center", width=W)
        app.text(0, 140, "press r to reconnect", size=12, color=cp0.DIM, align="center", width=W)
    app.hint("n/a/j/g/s apps · r retry · ? help · q quit")


KEYS = [("arrows", "move"), ("enter", "ok"), ("esc/b/del", "back"),
        ("h", "home"), ("space", "play or pause"), ("+/-", "volume up or down"),
        ("m", "mute"), ("p", "power"), ("[ ]", "previous or next"),
        ("n", "open netflix"), ("a", "open max"), ("j", "open jellyfin"),
        ("g", "open moonlight"), ("s", "open steam link"),
        ("r", "reconnect"), ("q", "quit")]


def about(app):
    app.message(
        "tv turns the Cardputer into a TV remote.\n\n"
        "It talks to an Android TV or Google TV over adb. Set the TV's address "
        "as TV_ADDR in ~/.config/cp0/settings and turn on network debugging on "
        "the TV. No secrets are needed.\n\n"
        "If it says 'not approved', accept the 'Allow debugging?' prompt on the "
        "TV once, then press r.",
        title="tv  about", keys=KEYS)


def main():
    app = cp0.App("tv", fps=20)
    app.esc_quits = False                 # esc is 'back' on the remote
    app.busy("connecting to the TV...")
    st, _ = T.connect()
    flash = None
    need = True
    while app.running:
        if need:
            app.clear()
            draw(app, st, flash)
            app.show()
            need = False
        for k in app.keys(0.1):
            n = k.name
            if n == "q":
                app.running = False
                break
            if n in ("?", "help"):
                about(app)
                need = True
                continue
            if n == "r":
                app.busy("reconnecting...")
                st, _ = T.connect()
                flash = ("reconnect", time.time())
                need = True
                continue
            if n in T.APP_BY_KEY:
                lbl, pkg = T.APP_BY_KEY[n]
                T.launch(pkg)
                flash = (lbl, time.time())
                cp0.tone(1400, 25)
                need = True
                continue
            action = KEYMAP.get(n)
            if action:
                ok, _ = T.press(action)
                flash = (action.replace("playpause", "play/pause"), time.time())
                cp0.tone(1200 if ok else 500, 20)
                need = True
        # clear the echoed key after 0.6 s even without a keypress
        if flash and time.time() - flash[1] >= 0.6:
            flash = None
            need = True


if __name__ == "__main__":
    main()
