#!/usr/bin/env python3
"""badbt: make the Zero type into another computer over Bluetooth.

The wireless sibling of badusb. The Zero's own radio (a Cypress CYW43439;
the controller reports HCI 5.2) can be a Bluetooth LE peripheral, so it shows
up to a computer, phone or tablet as a wireless HID keyboard, with no USB-SW
switching and nothing plugged in. Arm a script, pair the Zero as a Bluetooth keyboard on
the target, and it types that script into whatever already has focus there.

  idle      what this is + the ethics line
  payloads  pick a built-in demo script, or type your own text
  preview   the keystrokes it parsed, so you can read them before arming
  confirm   says plainly what it's about to do; space arms it
  running   advertises, waits for the host to pair, then types; progress; done
  ? help    reachable anywhere; v shows the raw script on the current payload

The only active step is arming in confirm: everything before that is just
reading and parsing text. Ship only benign demo scripts; write riskier ones
yourself if you want them, the device types whatever you hand it.

Only use this against computers you own or are allowed to test. Typing into
someone else's machine without asking is the same as touching their keyboard
without asking.

Headless (no CP0_REAL) everything is a dry run: the preview is real (it's
just the parser), but arming never touches the radio, it only simulates the
typing so the screen has something to show.

Preview with no device:
    tools/cp0-preview apps/badbt "space wait:1 enter space wait:1 esc space wait:1 esc esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import badbt as B

W, H = cp0.W, cp0.H

ABOUT = (
    "badbt turns the Zero into a Bluetooth keyboard that types a script into "
    "another computer, phone or tablet.\n\n"
    "Arm a script here and the Zero starts advertising over Bluetooth LE as a "
    "keyboard named 'cardputer-zero'. On the target, open Bluetooth settings "
    "and pair it like any wireless keyboard. Once it's paired and connected, "
    "the Zero types the script keystroke by keystroke into whatever window "
    "has focus there, exactly as if you had typed it by hand. It cannot "
    "click, see the screen, or read anything back: it only sends keystrokes.\n\n"
    "Bluetooth or USB: badusb types over a cable instead, but needs the USB-SW "
    "switch on the left edge set to Slave and a reboot, which cuts off the USB "
    "ports and Ethernet. Bluetooth needs neither.\n\n"
    "Scripts are Ducky-style: STRING types literal text, ENTER/TAB/ESC and "
    "friends press a named key, GUI/CTRL/ALT/SHIFT combine with the next key "
    "(GUI r, CTRL ALT DEL), and DELAY waits some milliseconds. The built-in "
    "demos only type a hello line, or open an editor or a browser to "
    "example.com. Nothing here harvests passwords, opens a shell, or "
    "downloads anything; write your own script for that kind of thing.\n\n"
    "Ethics: only type into a computer you own or are allowed to test. "
    "Typing into someone else's machine without asking is the same as "
    "touching their keyboard without asking.\n\n"
    "The defender's side is floodwatch, which flags a new Bluetooth keyboard "
    "pairing itself; usbcheck covers the same keystroke-injection trick over a "
    "cable.\n\n"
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

PAYLOAD_CUSTOM = "__custom__"


# ---------------------------------------------------------------- screens
def draw_idle(app, status):
    app.title("badbt", right=status)
    app.text(0, 40, "type over Bluetooth", size=15, bold=True,
             align="center", width=W)
    for i, ln in enumerate(("Arm a script, pair the Zero as a",
                            "Bluetooth keyboard on the target,",
                            "and it types into whatever has focus.")):
        app.text(0, 66 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, H - 38, "space to pick a script", size=12,
             align="center", width=W)
    app.hint("space payloads · ? help · esc quit")


def draw_payloads(app, sel):
    app.title("badbt", right="pick a script")
    rows = [(d["name"], "") for d in B.DEMOS]
    rows.append(("type custom text", ""))
    app.list(rows, sel, y=30)
    items = B.DEMOS + [{"desc": "types exactly the text you enter, nothing else"}]
    desc_line = app.wrap(items[sel]["desc"], width=W - 16, size=11)[0]
    app.text(8, H - 32, desc_line, size=11, color=cp0.DIM)
    app.hint("enter choose · ? help · esc back")


def draw_preview(app, steps, sel, errors):
    app.title("badbt · preview", right="%d step%s" % (len(steps), "" if len(steps) == 1 else "s"))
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
    app.title("badbt · confirm", right="arm")
    lines = ["this will advertise as a Bluetooth", "keyboard and type into whatever",
             "has focus on the computer you", "pair it with. %d step%s to send."
             % (len(steps), "" if len(steps) == 1 else "s")]
    for i, ln in enumerate(lines):
        app.text(0, 30 + i * 14, ln, size=12, align="center", width=W)
    if B.FAKE:
        app.text(0, 96, "headless: this will be simulated,", size=11,
                 color=cp0.WARN, align="center", width=W)
        app.text(0, 110, "nothing is sent to a real device", size=11,
                 color=cp0.WARN, align="center", width=W)
    else:
        label = {"connected": ("paired & connected", cp0.GOOD),
                 "advertising": ("advertising — pair it now", cp0.WARN),
                 "off": ("will advertise when armed", cp0.MID),
                 }.get(status, ("will advertise when armed", cp0.MID))
        app.text(0, 96, label[0], size=12, bold=True, color=label[1],
                 align="center", width=W)
        app.text(0, 112, "pair 'cardputer-zero' as a BT keyboard",
                 size=11, color=cp0.DIM, align="center", width=W)
    app.text(0, H - 38, "only your own computers", size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("space arm and send · esc cancel")


def draw_running(app, prog, done, result, tick):
    app.title("badbt", right="typing" if not done else "done")
    if not done:
        spin = "|/-\\"[(tick // 2) % 4]
        label = prog.get("label") or ""
        waiting = prog.get("done", 0) == 0 and "pair" in label
        app.text(0, 50, "%s %s" % (spin, "waiting" if waiting else "typing"),
                 size=17, bold=True, align="center", width=W)
        total = prog["total"]
        if waiting:
            app.text(0, 88, "pair 'cardputer-zero' on your", size=11,
                     color=cp0.DIM, align="center", width=W)
            app.text(0, 102, "computer as a Bluetooth keyboard", size=11,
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
    app = cp0.App("badbt", fps=12)
    screen = "idle"
    psel = 0                       # payload-list selection
    vsel = 0                       # preview-list selection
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
                return                          # esc: stay on payloads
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
                    app.message(ABOUT, title="badbt  about", keys=KEYS[screen])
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
