#!/usr/bin/env python3
"""shell: catch a reverse shell from a machine you are authorized to test.

Three steps, shown on the home screen: build a payload, run it on the test
machine, and catch the connection back here. The home screen shows the callback
address (this device's IP and port); you can change either.

  p payload   the reverse-shell one-liners, filled with your address
  l listen    bind the port and wait for the shell, then send commands
  h / o       change the callback host / port
  ?           what this is, and the ethics line

The payloads are the standard ones from any pentest reference. The listener
binds a port on this device and waits; it starts nothing on its own. With no
network (a computer, cp0-preview) a sample session stands in so every screen
renders. Only use this on systems you own or are authorized to test.

Preview:
    tools/cp0-preview apps/shell "p wait:1 enter esc l wait:1 space wait:2 c text:id enter wait:1 esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import shell as S

W, H = cp0.W, cp0.H
LOOT_DIR = os.path.expanduser("~/.local/share/shell")

ABOUT = (
    "revshell catches a reverse shell: a connection a test machine makes back to "
    "this device, giving you a command prompt on it.\n\n"
    "How it goes: you build a short command (a payload) that holds this device's "
    "address. You run that command on the machine you are testing. It connects "
    "back here, and this app lets you type commands and read what comes back.\n\n"
    "Pick the payload that fits the target (bash, python, powershell and so "
    "on). Change the callback host and port if the defaults are wrong for your "
    "network.\n\n"
    "This device only listens; it never reaches out to the target. The shell is "
    "line-based here: type a command, read the reply. For a full interactive "
    "session use the Terminal.\n\n"
    "The defender's side: a reverse shell is an outbound connection from the "
    "target to you. Watch for that callback with lanwatch or sniff, and that is "
    "how a real network would catch this.\n\n" + S.ETHICS)

KEYS = [("p", "build a payload"), ("l", "bind the port and wait for the connection"),
        ("h", "change the callback host"), ("o", "change the port")]


def _save_loot(name, text):
    """Keep a payload where the loot app can find it. Headless does nothing."""
    if S.FAKE:
        return None
    try:
        os.makedirs(LOOT_DIR, exist_ok=True)
        path = os.path.join(LOOT_DIR, "payload-%s.txt" % name.replace(" ", "_"))
        with open(path, "w") as fh:
            fh.write(text + "\n")
        return path
    except OSError:
        return None


def payloads_screen(app, lhost, lport):
    app.esc_quits = False
    items = S.payloads(lhost, lport)
    sel = 0
    while app.running:
        for k in app.keys(0.5):
            n = k.name
            if n in ("down", "j"):
                sel = (sel + 1) % len(items)
            elif n in ("up", "k"):
                sel = (sel - 1) % len(items)
            elif n == "enter":
                name, payload = items[sel]
                app.message(payload + "\n\n" + S.ETHICS, title=name,
                            hint="s save · esc back")
            elif n == "s":
                name, payload = items[sel]
                p = _save_loot(name, payload)
                app.message(("saved to %s" % p) if p else "saved (sample: not written)",
                            title="saved", hint="esc back")
            elif n in ("esc", "del", "left"):
                return
        if not app.running:
            return
        app.clear()
        app.title("revshell · payloads", right="%d/%d" % (sel + 1, len(items)))
        app.list([nm for nm, _ in items], sel, y=30, bottom=H - 34)
        foot = app.wrap(items[sel][1], width=W - 16, size=11)
        app.text(8, H - 30, foot[0] if foot else "", size=11, color=cp0.MID)
        app.hint("enter view · s save · esc back")
        app.show()


def listen_screen(app, lhost, lport):
    app.esc_quits = False
    if not app.authorize("Bind a port on this device and catch a reverse shell "
                         "from the machine you are testing.",
                         pair="lanwatch or sniff (they spot the callback)"):
        return
    # confirm
    while app.running:
        app.clear()
        app.title("revshell · listen")
        app.text(0, 40, "wait for a shell", size=17, bold=True, align="center", width=W)
        for i, ln in enumerate(("bind port %s on this device" % lport,
                                "and wait for the target to",
                                "connect back to %s" % lhost)):
            app.text(0, 70 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
        app.hint("space start · esc cancel")
        app.show()
        k = next((x for x in app.keys(0.5)), None)
        if not k:
            continue
        if k.name == "space":
            break
        if k.name in ("esc", "del"):
            return

    lis = S.Listener(int(lport) if str(lport).isdigit() else S.DEFAULT_PORT)
    try:
        lis.start()
    except OSError as e:
        app.message("could not bind port %s: %s" % (lport, e), title="listen",
                    hint="esc back")
        return
    scroll = 0
    try:
        while app.running:
            lis.poll()
            for k in app.keys(0.2):
                n = k.name
                if n == "c" and lis.connected:
                    cmd = app.input("command to run", default="")
                    if cmd:
                        lis.send(cmd)
                        scroll = max(0, len(lis.lines()) - 8)
                elif n in ("up", "f"):
                    scroll = max(0, scroll - 1)
                elif n in ("down", "x"):
                    scroll += 1
                elif n in ("esc", "del"):
                    return
            if not app.running:
                return
            app.clear()
            if not lis.connected:
                app.title("revshell · listen", right="waiting")
                spin = "|/-\\"[int(time.time() * 4) % 4]
                app.text(0, 70, "%s waiting on :%s" % (spin, lport), size=16,
                         bold=True, align="center", width=W)
                app.text(0, 100, "run a payload on the target", size=11,
                         color=cp0.DIM, align="center", width=W)
                app.hint("esc cancel")
            else:
                app.title("revshell · %s" % lis.peer, right="live")
                w.log_view(app, lis.lines(), scroll=scroll, y0=28, y1=H - 18)
                app.hint("c command · up/down scroll · esc stop")
            app.show()
    finally:
        lis.stop()


def main():
    app = cp0.App("revshell", fps=12, letter_arrows=False)
    lhost = cp0.setting("SHELL_LHOST", S.local_ip())
    lport = cp0.setting("SHELL_LPORT", str(S.DEFAULT_PORT))
    while app.running:
        app.esc_quits = True
        for k in app.keys(0.5):
            n = k.name
            if n == "p":
                payloads_screen(app, lhost, lport)
            elif n == "l":
                listen_screen(app, lhost, lport)
            elif n == "h":
                v = app.input("callback host (LHOST)", default=lhost)
                if v and v.strip():
                    lhost = v.strip()
            elif n == "o":
                v = app.input("callback port (LPORT)", default=str(lport))
                if v and v.strip().isdigit():
                    lport = v.strip()
            elif n in ("?", "help"):
                app.message(ABOUT, title="revshell  about", keys=KEYS)
        if not app.running:
            break
        app.clear()
        app.title("revshell", right="%s:%s" % (lhost, lport))
        app.text(0, 40, "catch a reverse shell", size=17, bold=True,
                 align="center", width=W)
        for i, ln in enumerate(("1 build a payload (p)",
                                "2 run it on the target",
                                "3 catch it here on %s:%s" % (lhost, lport))):
            app.text(20, 72 + i * 16, ln, size=12, color=cp0.MID)
        app.hint("p payload · l listen · h/o addr · ?")
        app.show()


if __name__ == "__main__":
    main()
