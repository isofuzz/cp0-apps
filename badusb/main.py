#!/usr/bin/env python3
"""badusb: make the Zero type into a computer over a WIRED USB connection.

The wired sibling of badbt (Bluetooth). The Zero can be a real USB keyboard
because of its physical Host/Slave switch: set "USB-SW" (left edge) to Slave
and the CM0's USB routes to the right-side USB-C port, so a computer you plug
it into sees an ordinary USB keyboard. Arm a script and it types that script
into whatever already has focus there.

  idle      what this needs (USB-SW=Slave + right USB-C to the target)
  payloads  pick a built-in demo script, or type your own text
  preview   the keystrokes it parsed, so you can read them before arming
  confirm   says plainly what it's about to do + whether a host is attached
  running   binds the gadget, waits for the host, then types; progress; done
  ? help    reachable anywhere; v shows the raw script on the current payload

The only active step is arming in confirm: everything before that is just
reading and parsing text. Ship only benign demo scripts; write riskier ones
yourself if you want them, the device types whatever you hand it.

The switch only takes effect at boot: flip it, then reboot the Zero (and flip
back + reboot to get the hub again).

Trade-off of Slave mode: the internal USB hub disconnects, so Ethernet, the
USB-A port and the other USB-C go dark while you're in keyboard mode. Onboard
Wi-Fi/Bluetooth are unaffected (they're on the CM0 directly).

Only use this against computers you own or are allowed to test. Typing into
someone else's machine without asking is the same as touching their keyboard
without asking.

Headless (no CP0_REAL) everything is a dry run: the preview is real (it's
just the parser), but arming never touches the gadget, it only simulates the
typing so the screen has something to show.

Preview with no device:
    tools/cp0-preview apps/badusb "space wait:1 enter space wait:1 esc space wait:1 esc esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import badusb as B

W, H = cp0.W, cp0.H

ABOUT = (
    "badusb turns the Zero into a wired USB keyboard that types a script into "
    "whatever computer it's plugged into.\n\n"
    "Set the physical USB-SW switch on the LEFT edge to SLAVE and reboot the "
    "Zero (the switch is only read at boot), then plug the RIGHT-side USB-C "
    "port into the target machine. In Slave mode the Zero's "
    "USB controller talks straight to that port, so the target sees an "
    "ordinary USB keyboard. Arm a script here and the Zero types it, "
    "keystroke by keystroke, into whatever window has focus there, exactly as "
    "if you had typed it by hand. It cannot click, see the screen, or read "
    "anything back: it only sends keystrokes.\n\n"
    "The switch is hardware — this app can't read its position. It can only "
    "tell whether the target has actually enumerated the keyboard (the "
    "'host attached' line on the confirm screen). If it stays 'waiting', "
    "check the switch is on Slave, that you rebooted after flipping it, and "
    "that the RIGHT-side USB-C is in the target.\n\n"
    "Heads up: in Slave mode the internal USB hub disconnects, so Ethernet, "
    "the USB-A port and the other USB-C go dark until you switch back to Host "
    "and reboot again. Wi-Fi and Bluetooth keep working.\n\n"
    "Scripts are Ducky-style: STRING types literal text, ENTER/TAB/ESC and "
    "friends press a named key, GUI/CTRL/ALT/SHIFT combine with the next key "
    "(GUI r, CTRL ALT DEL), and DELAY waits some milliseconds. The built-in "
    "demos only type a hello line, or open an editor or a browser to "
    "example.com. Nothing here harvests passwords, opens a shell, or "
    "downloads anything; write your own script for that kind of thing.\n\n"
    "Ethics: only plug this into a computer you own or are allowed to test. "
    "Typing into someone else's machine without asking is the same as "
    "touching their keyboard without asking.\n\n"
    "The defender's side is usbcheck, which flags a new USB keyboard appearing "
    "out of nowhere, the tell that a device like this just plugged in.\n\n"
    "Headless (or a desktop preview) every screen still renders and arming "
    "only simulates the typing."
)


KEYS = {
    "idle": [("space", "pick a script")],
    "payloads": [("up/down", "pick a script"), ("enter", "choose it")],
    "preview": [("up/down", "scroll the steps"), ("space", "confirm"), ("v", "raw script")],
    "confirm": [("space", "arm it and send")],
    "running": [("space", "a new script"), ("esc", "back to idle")],
}


# ---------------------------------------------------------------- screens
def draw_idle(app, status):
    app.title("badusb", right=status)
    app.text(0, 40, "type over wired USB", size=15, bold=True,
             align="center", width=W)
    for i, ln in enumerate(("Set USB-SW (left edge) to Slave, reboot,",
                            "plug the RIGHT USB-C into the target,",
                            "and it types into whatever has focus.")):
        app.text(0, 66 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, H - 38, "space to pick a script", size=12,
             align="center", width=W)
    app.hint("space payloads · ? help · esc quit")


def draw_payloads(app, sel):
    app.title("badusb", right="pick a script")
    rows = [(d["name"], "") for d in B.DEMOS]
    rows.append(("type custom text", ""))
    app.list(rows, sel, y=30)
    items = B.DEMOS + [{"desc": "types exactly the text you enter, nothing else"}]
    desc_line = app.wrap(items[sel]["desc"], width=W - 16, size=11)[0]
    app.text(8, H - 32, desc_line, size=11, color=cp0.DIM)
    app.hint("enter choose · ? help · esc back")


def draw_preview(app, steps, sel, errors):
    app.title("badusb · preview", right="%d step%s" % (len(steps), "" if len(steps) == 1 else "s"))
    if not steps:
        app.text(0, 78, "empty script", size=15, color=cp0.MID, align="center", width=W)
        app.hint("esc back")
        return
    rows = []
    for s in steps:
        col = cp0.BAD if s["kind"] == "error" else cp0.WHITE
        rows.append((s["label"], "", col))
    app.list(rows, sel, y=30)
    if errors:
        app.text(8, H - 30, "%d line%s won't send, shown in red" %
                 (errors, "" if errors == 1 else "s"), size=11, color=cp0.BAD)
    app.hint("space confirm · v raw script · esc back")


def draw_confirm(app, steps, status, sel):
    app.title("badusb · confirm", right="arm")
    lines = ["this will act as a USB keyboard", "and type into whatever has",
             "focus on the computer it's", "plugged into. %d step%s to send."
             % (len(steps), "" if len(steps) == 1 else "s")]
    for i, ln in enumerate(lines):
        app.text(0, 30 + i * 14, ln, size=12, align="center", width=W)
    if B.FAKE:
        app.text(0, 96, "headless: this will be simulated,", size=11,
                 color=cp0.WARN, align="center", width=W)
        app.text(0, 110, "nothing is sent to a real device", size=11,
                 color=cp0.WARN, align="center", width=W)
    else:
        label = {"connected": ("host attached — ready", cp0.GOOD),
                 "waiting": ("waiting for host", cp0.WARN),
                 "no-udc": ("no USB gadget available", cp0.BAD),
                 }.get(status, ("waiting for host", cp0.WARN))
        app.text(0, 96, label[0], size=12, bold=True, color=label[1],
                 align="center", width=W)
        if status != "connected":
            app.text(0, 112, "USB-SW=Slave + right USB-C to target",
                     size=11, color=cp0.DIM, align="center", width=W)
    app.text(0, H - 38, "only your own computers", size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("space arm and send · esc cancel")


def draw_running(app, prog, done, result, tick):
    app.title("badusb", right="typing" if not done else "done")
    if not done:
        spin = "|/-\\"[(tick // 2) % 4]
        label = prog.get("label") or ""
        waiting = prog.get("done", 0) == 0 and ("USB-SW" in label or "host" in label)
        app.text(0, 50, "%s %s" % (spin, "waiting" if waiting else "typing"),
                 size=17, bold=True, align="center", width=W)
        total = prog["total"]
        if waiting:
            app.text(0, 88, "set USB-SW to Slave, reboot, plug the", size=11,
                     color=cp0.DIM, align="center", width=W)
            app.text(0, 102, "right USB-C into the target", size=11,
                     color=cp0.DIM, align="center", width=W)
        elif total:
            w.meter(app, 44, 86, W - 88, prog["done"] / max(1, total))
            app.text(0, 100, "%d of %d" % (prog["done"], total), size=11,
                     color=cp0.DIM, align="center", width=W)
            if prog["label"]:
                app.text(0, 114, prog["label"][:40], size=11, color=cp0.DIM,
                         align="center", width=W)
        app.hint("please wait")
        return
    if result and result.get("error"):
        app.text(0, 64, "stopped", size=18, bold=True, color=cp0.BAD,
                 align="center", width=W)
        for i, ln in enumerate(app.wrap(result["error"], width=W - 24, size=11)[:4]):
            app.text(12, 90 + i * 13, ln, size=11, color=cp0.DIM)
        app.hint("esc back")
        return
    typed = (result or {}).get("typed", 0)
    tag = "simulated" if (result or {}).get("simulated") else "sent"
    app.text(0, 70, "done", size=22, bold=True, color=cp0.GOOD, align="center", width=W)
    app.text(0, 98, "%s %d keystroke%s" % (tag, typed, "" if typed == 1 else "s"),
             size=13, color=cp0.MID, align="center", width=W)
    app.hint("space new script · esc idle")


# ---------------------------------------------------------------- overlays
def show_raw(app, script):
    app.message(script or "no script yet.", title="raw script")


# ---------------------------------------------------------------- main
def _progress(prog):
    def cb(done, total, label):
        prog["done"], prog["total"], prog["label"] = done, total, label
    return cb


def main():
    app = cp0.App("badusb", fps=12)
    screen = "idle"
    psel = 0
    vsel = 0
    script = ""
    steps = []
    job = None
    running_done = False
    result = None
    raw_log = []
    prog = {"done": 0, "total": 0, "label": ""}
    tick = 0

    def status_chip():
        return B.backend_status()

    def pick_payload():
        nonlocal screen, script, steps, vsel
        if psel < len(B.DEMOS):
            script = B.DEMOS[psel]["script"]
        else:
            text = app.input("type the text to send:")
            if text is None:
                return
            script = B.custom_script(text)
        steps = B.parse_script(script)
        vsel = 0
        screen = "preview"

    def start_run():
        nonlocal job, raw_log, prog, running_done, result
        raw_log = []
        prog = {"done": 0, "total": 0, "label": ""}
        running_done = False
        result = None
        job = app.background(B.run_payload, steps, _progress(prog), raw_log)
        return "running"

    try:
        while app.running:
            app.esc_quits = (screen == "idle")

            if screen == "running" and job is not None and job.get("done"):
                result = {"error": job["error"]} if "error" in job else job.get("result")
                running_done = True
                job = None

            for k in app.keys(0.08):
                n = k.name
                if n in ("?", "help"):
                    app.message(ABOUT, title="badusb  about", keys=KEYS[screen])
                    continue
                if n == "v" and screen in ("preview", "running") and script:
                    show_raw(app, script)
                    continue

                if screen == "idle":
                    if n == "space":
                        psel = 0
                        screen = "payloads"
                elif screen == "payloads":
                    items_n = len(B.DEMOS) + 1
                    if n in ("down", "j"):
                        psel = min(items_n - 1, psel + 1)
                    elif n in ("up", "k"):
                        psel = max(0, psel - 1)
                    elif n == "enter":
                        pick_payload()
                    elif n in ("esc", "del"):
                        screen = "idle"
                elif screen == "preview":
                    if n in ("down", "j") and steps:
                        vsel = min(len(steps) - 1, vsel + 1)
                    elif n in ("up", "k"):
                        vsel = max(0, vsel - 1)
                    elif n == "space" and steps:
                        screen = "confirm"
                    elif n in ("esc", "del"):
                        screen = "payloads"
                elif screen == "confirm":
                    if n == "space":
                        screen = start_run()
                    elif n in ("esc", "del"):
                        screen = "preview"
                elif screen == "running":
                    if running_done and n == "space":
                        psel = 0
                        screen = "payloads"
                    elif running_done and n in ("esc", "del"):
                        screen = "idle"

            if not app.running:
                break
            tick += 1

            app.clear()
            if screen == "idle":
                draw_idle(app, status_chip())
            elif screen == "payloads":
                draw_payloads(app, psel)
            elif screen == "preview":
                draw_preview(app, steps, vsel, sum(1 for s in steps if s["kind"] == "error"))
            elif screen == "confirm":
                draw_confirm(app, steps, status_chip(), 0)
            elif screen == "running":
                draw_running(app, prog, running_done, result, tick)
            app.show()
    finally:
        B.backend_stop()


if __name__ == "__main__":
    main()
