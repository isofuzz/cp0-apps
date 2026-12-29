#!/usr/bin/env python3
"""attackwatch: is someone attacking the Wi-Fi around you?

sentry watches passively, in monitor mode on the Wi-Fi adapter, for deauth and
disassoc frames: the "you're disconnected" messages a jamming or deauth tool
floods to knock devices off a network. A few are normal; a flood is an attack.
sentry raises a threat level, names the network being hit, and beeps on an attack.

  CLEAR     the air is quiet, normal background only
  ELEVATED  more deauths than usual, worth a look
  ATTACK    a deauth flood, something is knocking devices off Wi-Fi

It only listens, and never sends a deauth itself. m mutes the alarm. With no
USB Wi-Fi adapter (any monitor-capable chipset, see sdk/python/mt7612u.py) it
says so ("unavailable"); simulated bursts only appear in the headless preview or
with the SENTRY_DEMO=1 setting, and never sound the alarm.

Preview:
    tools/cp0-preview apps/sentry "wait:4 ? esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import sentry as S

W, H = cp0.W, cp0.H

ABOUT = (
    "attackwatch tells you if someone is attacking the Wi-Fi nearby.\n\n"
    "To talk to Wi-Fi, devices can send deauthentication and disassociation "
    "frames: 'you're disconnected now'. Normally only a few drift by "
    "(a phone roaming, a busy channel). A deauth or jamming tool spams them "
    "to kick everyone off a network, to disrupt it, or to force devices to "
    "reconnect so their handshake can be grabbed, or to push them onto a fake "
    "look-alike network. attackwatch counts them and raises the alarm on a flood.\n\n"
    "Levels: CLEAR is normal. ELEVATED means more than usual, so glance around. "
    "ATTACK means a real flood; the screen names the network being hit. On your "
    "own network, an ATTACK means someone is actively disrupting it. Change the "
    "channel or band, and note that a deauth attack often comes just before a "
    "password-capture attempt.\n\n"
    "attackwatch only listens; it never sends a deauth. It's a smoke detector for the "
    "air, not a weapon."
)

LVL_COL = {"CLEAR": cp0.GOOD, "ELEVATED": cp0.WARN, "ATTACK": cp0.BAD}


def draw_unavailable(app, st):
    app.clear()
    failed = st["source"] == "failed"
    app.title("attackwatch", right="failed" if failed else "no adapter")
    app.text(0, 40, "capture failed" if failed else "unavailable", size=22, bold=True,
             color=cp0.WARN, align="center", width=W)
    for i, ln in enumerate(app.wrap(st.get("why") or "", size=12)[:3]):
        app.text(0, 80 + i * 16, ln, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, 130, "not watching: no alarm will sound", size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("? help · esc")
    app.show()


def draw(app, st, muted):
    if st["source"] in ("unavailable", "failed"):
        draw_unavailable(app, st)
        return
    app.clear()
    lvl = st["level"]
    col = LVL_COL[lvl]
    sample = st["source"] == "sample"
    app.title("attackwatch", right=("SAMPLE · %d" if sample else "%d total") % st["total"])
    app.text(0, 28, lvl, size=30, bold=True, color=col, align="center", width=W)
    app.text(0, 64, "%.1f deauths/s" % st["per_sec"], size=13, color=cp0.MID,
             align="center", width=W)
    # intensity meter
    frac = min(1.0, st["rate"] / float(S.ATTACK * 1.5))
    app.rect(44, 84, W - 88, 10, color=cp0.DIM)
    if frac > 0:
        app.rect(44, 84, max(2, int((W - 88) * frac)), 10, fill=col)
    # who's being hit
    y = 106
    if st["top"] and st["rate"] > 0:
        app.text(8, y, "targeted", size=11, color=cp0.DIM)
        y += 15
        for bssid, c in st["top"][:2]:
            app.text(14, y, bssid or "(unknown)", size=12)
            app.text(8, y, "×%d" % c, size=12, color=col, align="right", width=W - 16)
            y += 16
    else:
        app.text(0, y + 4, "air is quiet", size=13, color=cp0.DIM,
                 align="center", width=W)
    hint = "m unmute · ? help · esc" if muted else "m mute · ? help · esc"
    app.hint(hint)
    app.show()


def main():
    app = cp0.App("attackwatch", fps=8)
    app.busy("waking the adapter…")
    watch = S.Watcher()
    watch.start()
    muted = False
    last_beep = 0.0
    try:
        while app.running:
            for k in app.keys(0.1):
                if k.name in ("?", "help"):
                    app.esc_quits = False
                    try:
                        app.message(ABOUT, title="attackwatch  about", keys=[("m", "mute / unmute the alarm")])
                    finally:
                        app.esc_quits = True
                elif k.name == "m":
                    muted = not muted
            if not app.running:
                break

            st = watch.status()
            # alarm only on a real (live) attack, never on simulated data
            if st["level"] == "ATTACK" and not muted and st["source"] == "live":
                now = time.time()
                if now - last_beep > 0.7:
                    cp0.tone(freq=1040, ms=90, volume=0.4)
                    last_beep = now
            draw(app, st, muted)
    finally:
        watch.stop()


if __name__ == "__main__":
    main()
