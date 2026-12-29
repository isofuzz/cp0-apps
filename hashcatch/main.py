#!/usr/bin/env python3
"""catch: collect the login hashes your own devices hand over.

Windows (and some other) devices ask the network a question whenever plain DNS
comes up empty: "who is \\\\fileserver?" over LLMNR, NBT-NS or mDNS. catch
answers "that's me" to every such question on one interface, so the asking
device goes on to log in to it, and in doing so hands over a NetNTLM hash: not
the password, but something a password can be guessed back from later, offline,
with the `recover` / `handshake` apps or plain hashcat.

  idle       what this does, plain words, "space to listen"
  confirm    names exactly what starts (catch answers name lookups on <iface>
             and records hashes). This is the one active step; space starts,
             esc cancels.
  listening  responder's output, tailed, as a live tally: per capture, the
             account and hash type, never the hash itself. v shows the raw
             responder lines underneath.
  detail     enter on a capture: account, host, hash type, and a short note on
             where to crack it offline.
  ? help     the concept + the ethics line, reachable everywhere; esc backs out

Only run this against a network you own or are allowed to test: it answers
other devices' questions, which is an active thing to do on someone else's
network. With no responder, root, or network (headless, or a desktop preview),
a short scripted sample plays back so every screen still renders.

Preview with no responder, root or network:
    tools/cp0-preview apps/catch "space wait:1 space wait:2 v esc enter ? esc esc esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import catch as C

W, H = cp0.W, cp0.H

ABOUT = (
    "catch answers questions other devices ask the network, and keeps the "
    "logins they offer in return.\n\n"
    "When a device can't resolve a name with plain DNS, it asks the whole "
    "local network instead: 'who is \\\\fileserver?' over LLMNR, NBT-NS or "
    "mDNS. catch answers 'that's me' to every such question on one interface. "
    "The asking device then tries to log in to catch as if it were the real "
    "thing, and in doing so hands over a NetNTLM hash: a scrambled stand-in "
    "for its password, not the password itself, but something a password can "
    "be guessed back from offline, later, with the right wordlist.\n\n"
    "The tally shows only what you need to go crack it: which account, which "
    "device, which hash type. The hash text itself stays out of the screen; "
    "it's in the log file on disk, which is what hashcat or the recover / "
    "handshake apps read from.\n\n"
    "Ethics: this answers other devices' questions, so it changes what they "
    "do. Only run it on a network you own or have permission to test.\n\n"
    "The defender's side is lanwatch, which flags the LLMNR and NBT-NS "
    "poisoning this does, a host suddenly answering names that aren't its own."
)


# ---------------------------------------------------------------- idle
def draw_idle(app, ifname):
    app.title("hashcatch", right="ready")
    app.text(0, 36, "catch login hashes", size=17, bold=True,
             align="center", width=W)
    lines = ("Devices shout \"where's \\\\fileserver?\"",
             "when a name lookup fails. catch answers,",
             "and keeps the logins they offer back.")
    for i, ln in enumerate(lines):
        app.text(0, 62 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, H - 38, "space to listen on %s" % (ifname or "no iface"), size=12,
             align="center", width=W)
    app.hint("space listen · ? help · esc quit")


# ---------------------------------------------------------------- confirm
def draw_confirm(app, ifname):
    app.title("hashcatch", right="confirm")
    app.text(0, 30, "start listening?", size=16, bold=True,
             align="center", width=W)
    lines = app.wrap(
        "catch will answer LLMNR, NBT-NS and mDNS name lookups on %s and "
        "record the hashes devices offer. this is active: other devices on "
        "the network will act on what catch tells them." % (ifname or "no iface"),
        width=W - 32, size=12)
    y = 56
    for ln in lines[:5]:
        app.text(16, y, ln, size=12, color=cp0.MID)
        y += 15
    app.text(0, H - 24, "own network only", size=11, color=cp0.WARN,
             align="center", width=W)
    app.hint("space start · esc cancel")


# ---------------------------------------------------------------- listening
def draw_listening(app, st, sel, tick):
    running = st["running"]
    app.title("hashcatch", right=("listening" if running else "stopped"))
    if st["error"]:
        app.text(0, 50, "can't listen", size=15, bold=True, color=cp0.BAD,
                 align="center", width=W)
        for i, ln in enumerate(app.wrap(st["error"], width=W - 32, size=12)[:3]):
            app.text(16, 76 + i * 15, ln, size=12, color=cp0.MID)
        app.hint("esc back")
        return
    caps = st["captures"]
    spin = "|/-\\"[(tick // 2) % 4]
    sub = "%s %s · %d replied · %d caught" % (
        spin if running else "--", st["iface"] or "?", st["answers"], len(caps))
    app.text(8, 28, sub, size=12, color=cp0.MID)
    if not caps:
        app.text(0, 80, "waiting for a device to ask...", size=13, color=cp0.DIM,
                 align="center", width=W)
        app.hint("v raw · ? help · esc stop")
        return
    rows = []
    for c in caps:
        who = c.get("account", "?")
        if c.get("domain"):
            who = "%s\\%s" % (c["domain"], who)
        rows.append(("%s · %s" % (c.get("ip", "?"), who[:13]), c.get("hashtype", "hash")))
    app.list(rows, sel, y=44, size=13)
    app.hint("enter detail · v raw · ? help · esc stop")


# ---------------------------------------------------------------- overlays
def show_detail(app, cap, log_path):
    who = cap.get("account", "?")
    if cap.get("domain"):
        who = "%s\\%s" % (cap["domain"], who)
    lines = [
        "account   %s" % who,
        "host      %s" % cap.get("ip", "?"),
        "protocol  %s" % cap.get("proto", "?"),
        "hash type %s" % cap.get("hashtype", "hash"),
        "",
    ] + C.crack_hint(cap, log_path)
    app.message("\n".join(lines), title="catch · capture")


def show_raw(app, raw):
    app.message("\n".join(raw) if raw else "no output yet.", title="catch · raw")


KEYS = {
    "idle": [("space", "start (confirm first)")],
    "confirm": [("space", "start listening")],
    "listening": [("up/down", "pick a capture"), ("enter", "open it"),
                  ("v", "responder's raw lines")],
}


def show_help(app, screen):
    app.message(ABOUT, title="catch  about", keys=KEYS.get(screen, []))


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("hashcatch", fps=10)
    screen = "idle"
    listener = C.Listener()
    sel = 0
    tick = 0

    try:
        while app.running:
            app.esc_quits = (screen == "idle")

            for k in app.keys(0.1):
                n = k.name
                if n in ("?", "help"):
                    show_help(app, screen)
                    continue
                if n == "v" and screen == "listening":
                    show_raw(app, listener.status()["raw"])
                    continue

                if screen == "idle":
                    if n == "space":
                        screen = C.next_screen("idle", "start")   # -> confirm
                elif screen == "confirm":
                    if n == "space":
                        listener.start(C.iface())
                        sel = 0
                        screen = C.next_screen("confirm", "confirm")  # -> listening
                    elif n in ("esc", "del"):
                        screen = C.next_screen("confirm", "cancel")   # -> idle
                elif screen == "listening":
                    st = listener.status()
                    caps = st["captures"]
                    if n in ("down", "j") and caps:
                        sel = min(len(caps) - 1, sel + 1)
                    elif n in ("up", "k"):
                        sel = max(0, sel - 1)
                    elif n == "enter" and caps:
                        show_detail(app, caps[min(sel, len(caps) - 1)], st["log_path"])
                    elif n in ("esc", "del"):
                        listener.stop()
                        screen = C.next_screen("listening", "stop")   # -> idle

            if not app.running:
                break
            tick += 1

            app.clear()
            if screen == "idle":
                draw_idle(app, C.iface())
            elif screen == "confirm":
                draw_confirm(app, C.iface())
            elif screen == "listening":
                draw_listening(app, listener.status(), sel, tick)
            app.show()
    finally:
        listener.stop()


if __name__ == "__main__":
    main()
