#!/usr/bin/env python3
"""tunnel: reach this device with a reverse SSH tunnel when the network
blocks incoming connections.

Normally you SSH *to* a machine, which means the machine has to accept an
incoming connection. Many networks (firewalls, NAT, captive wifi) block all
incoming connections but still allow outgoing ones, so you cannot reach the
device the usual way. A reverse SSH tunnel flips the direction: the device dials
*out* to a server you control (`ssh -R`), and that one outbound connection
carries a tunnel back the other way. The server opens a port that forwards
anything arriving there back to this device's own SSH, so from the server you
run `ssh -p <port> localhost` and land on this device.

(Like a phone: you can't call someone whose phone blocks incoming calls, but if
they call you, you can still talk. Here the device is calling you.)

  idle      the target and what this is; space starts, t sets the target
  confirm   names exactly what the tunnel does before any connection is made
  tunnel    live state (connecting / up / retrying) and the log; s stops it
  recon     one arp-scan of the local network, saved for the saved app
  ? help    a plain-language explainer, how to reach the device, the ethics line

Nothing connects on its own. The target is unset until you give one (t here, or
IMPLANT_SSH_TARGET in ~/.config/cp0/settings), and the confirm screen is the
only step that opens the tunnel. With no network (a computer, cp0-preview) a
sample session stands in and no ssh runs and no scan is sent. Only deploy this
on networks you own or are authorized to test.

Preview:
    tools/cp0-preview apps/implant "t wait:1 enter wait:1 space wait:2 esc r space wait:2 esc esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import implant as I

W, H = cp0.W, cp0.H

ABOUT = (
    "WHAT IT DOES\n"
    "tunnel lets you reach this device even when the network it sits on will "
    "not let anything connect IN to it.\n\n"
    "THE PROBLEM\n"
    "Normally you SSH to a machine: you connect TO it, so it has to accept an "
    "incoming connection. Many networks (firewalls, NAT, captive wifi) block "
    "all incoming connections but still allow outgoing ones. On a network like "
    "that, you cannot reach the device the usual way.\n\n"
    "REVERSE SSH\n"
    "This flips the direction. Instead of you dialling in, the device dials OUT "
    "to a server you control (ssh -R). That one outbound connection carries a "
    "tunnel back the other way, so traffic can flow IN to the device through "
    "the connection the device itself opened.\n\n"
    "Like a phone: you cannot call someone whose phone blocks incoming calls, "
    "but if they call you, you can still talk. tunnel is the device calling "
    "you so you can talk back.\n\n"
    "HOW TO USE IT\n"
    "The device opens a port on your server. Anything that connects to that "
    "port there is forwarded back to this device's SSH, so on your server you "
    "run `ssh -p <port> localhost` and land here.\n\n"
    "Nothing connects on its own. Set the target (your server, as user@host) "
    "with t, or IMPLANT_SSH_TARGET in settings to keep it. The confirm screen "
    "spells out exactly what happens before the tunnel opens, and it reaches "
    "only the server you named, nowhere else.\n\n"
    "recon runs one arp-scan of the local network and saves it where the saved "
    "app can read it, so a dropped device can inventory what is around it.\n\n"
    "THE DEFENDER'S SIDE\n"
    "A tunnel like this is an unexpected outbound connection leaving the "
    "network. Watch for it with lanwatch or traffic, which is how a defender "
    "spots a dropped implant phoning home.\n\n"
    + I.ETHICS)


# ---------------------------------------------------------------- idle
def draw_idle(app, cfg):
    app.title("tunnel", right=I.mode())
    app.text(0, 34, "phone home", size=17, bold=True, align="center", width=W)
    tgt = cfg.get("target")
    if tgt:
        app.text(0, 60, "target", size=11, color=cp0.DIM, align="center", width=W)
        app.text(0, 74, tgt[:34], size=13, align="center", width=W)
        for i, ln in enumerate(("a reverse tunnel out to your server,",
                                "so you can reach this device from",
                                "behind a firewall that blocks inbound")):
            app.text(0, 96 + i * 13, ln, size=11, color=cp0.MID, align="center", width=W)
        app.hint("space tunnel · t target · r recon · ?")
    else:
        for i, ln in enumerate(("no target set", "",
                                "Set your server with t (user@host),",
                                "or IMPLANT_SSH_TARGET in settings.")):
            app.text(0, 60 + i * 14, ln, size=12, color=cp0.MID, align="center", width=W)
        app.hint("t target · r recon · ? help · esc quit")


# ---------------------------------------------------------------- confirm
def draw_confirm(app, cfg):
    app.title("confirm", right=(cfg["target"] or "")[:14])
    lines = ["open a reverse SSH tunnel out to",
             (cfg["target"] or "")[:38],
             "",
             "it opens port %s on your server and" % cfg["remote_port"],
             "forwards it back to this device's",
             "ssh on port %s." % cfg["local_port"],
             "a server you own or are authorised to use."]
    y = 24
    for ln in lines:
        app.text(0, y, ln, size=12, align="center", width=W)
        y += 13
    app.text(0, H - 48, I.reach_hint(cfg), size=11, color=cp0.MID,
             align="center", width=W)
    app.hint("space start · esc cancel")


# ---------------------------------------------------------------- tunnel
_LABEL = {"up": "tunnel up", "connecting": "connecting", "retrying": "retrying",
          "error": "error", "idle": "idle"}


def draw_tunnel(app, tun, cfg, tick):
    st = tun.state
    app.title("tunnel", right=st)
    color = (cp0.GOOD if st == "up" else cp0.BAD if st == "error" else cp0.WARN)
    spin = "|/-\\"[(tick // 2) % 4]
    label = _LABEL.get(st, st)
    if st in ("connecting", "retrying"):
        label = "%s %s" % (spin, label)
    app.text(8, 26, label, size=15, bold=True, color=color)
    if tun.note:
        for i, ln in enumerate(app.wrap(tun.note, width=W - 16, size=11)[:2]):
            app.text(8, 46 + i * 13, ln, size=11, color=cp0.MID)
    app.line(8, 76, W - 8, 76, cp0.DIM)
    w.log_view(app, tun.log(), y0=82, y1=H - 30)
    if st == "up":
        app.text(0, H - 26, I.reach_hint(cfg), size=10, color=cp0.DIM,
                 align="center", width=W)
    app.hint("s stop · esc back")


# ---------------------------------------------------------------- recon
def draw_reconfirm(app):
    app.title("confirm", right="recon")
    for i, ln in enumerate(("scan the local network with arp-scan",
                            "and save the result for the saved app.",
                            "",
                            "one pass, nothing is changed.")):
        app.text(0, 40 + i * 15, ln, size=12, align="center", width=W)
    app.hint("space scan · esc cancel")


def run_recon(app):
    app.busy("scanning the local network ...")
    job = app.background(I.recon_sweep)
    spin = 0
    while app.running and not job.get("done"):
        app.keys(0.1)
        app.busy("scanning  %s" % "|/-\\"[spin % 4])
        spin += 1
    if not app.running:
        return
    res = job.get("result")
    if isinstance(res, tuple):
        text, path = res
    else:
        text, path = (job.get("error") or "(no output)"), None
    if path:
        text = text + "\n\nsaved: %s" % path
    elif I.FAKE:
        text = text + "\n\n(sample: nothing scanned or saved)"
    app.message(text, title="recon" + (" · sample" if I.FAKE else ""),
                hint="up/down scroll · esc back")


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("tunnel", fps=12)
    cfg = I.config()
    screen = "idle"
    tun = None
    tick = 0

    try:
        while app.running:
            app.esc_quits = (screen == "idle")

            for k in app.keys(0.1):
                n = k.name
                if n in ("?", "help"):
                    app.message(ABOUT, title="tunnel  about")
                    continue

                if screen == "idle":
                    if n == "t":
                        v = app.input("your server (user@host)",
                                      default=cfg.get("target") or "")
                        if v is not None and v.strip():
                            cfg["target"] = v.strip()
                    elif n == "r":
                        screen = "reconfirm"
                    elif n == "space":
                        if I.configured(cfg):
                            screen = "confirm"
                        else:
                            app.message("Set a target first: press t and enter "
                                        "your server as user@host.", title="tunnel")

                elif screen == "confirm":
                    if n == "space":
                        tun = I.Tunnel(cfg)
                        tun.start()
                        screen = "tunnel"
                    elif n in ("esc", "del"):
                        screen = "idle"

                elif screen == "tunnel":
                    if n in ("s", "esc", "del"):
                        if tun:
                            tun.stop()
                        tun = None
                        screen = "idle"

                elif screen == "reconfirm":
                    if n == "space":
                        run_recon(app)
                        screen = "idle"
                    elif n in ("esc", "del"):
                        screen = "idle"

            if not app.running:
                break
            tick += 1

            app.clear()
            if screen == "idle":
                draw_idle(app, cfg)
            elif screen == "confirm":
                draw_confirm(app, cfg)
            elif screen == "tunnel":
                draw_tunnel(app, tun, cfg, tick)
            elif screen == "reconfirm":
                draw_reconfirm(app)
            app.show()
    finally:
        if tun:
            tun.stop()


if __name__ == "__main__":
    main()
