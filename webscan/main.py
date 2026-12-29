#!/usr/bin/env python3
"""webscan: a plain-language security read of a web server you own.

Pick a host, confirm, and webscan runs whatweb, sslscan, nikto and nmap against
it, then ranks what they found in plain words with an A-F grade.

  idle      what this does, the ethics line, "space to enter a target"
  target    type a host or address (validated)
  confirm   names the tools and says they send real requests. The only step
            that contacts the target, and only after space.
  scanning  progress across the four tools
  results   ranked findings: !! fix now, ! check, . minor. enter explains one
  grade     tab flips to the A-F report card
  ? help    concept and ethics, anywhere.  v  raw tool output

Only test a site you own or are allowed to test. With no tools or no network
(headless, desktop preview) sample output for a made-up host renders every
screen and nothing is sent.

Preview:
    tools/cp0-preview apps/webscan "space text:myhost.lan enter space wait:3"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import webscan as S

W, H = cp0.W, cp0.H

ABOUT = (
    "webscan gives a web server you own a plain-language security read.\n\n"
    "It runs four tools against one address. whatweb reads what software the "
    "site says it runs. sslscan checks how its HTTPS is set up: which TLS "
    "versions it allows, which ciphers, and whether the certificate is valid. "
    "nikto looks for known weak spots in the web server. nmap checks which "
    "services answer on the host, such as ftp or a database.\n\n"
    "Results come as a ranked list. '!!' means fix now, '!' means check, '·' "
    "means minor. Opening one explains it and what to do. The A to F grade "
    "only reads what the tools saw. It is a guide, not a verdict.\n\n"
    "A scan only starts after you enter a target and confirm it.\n\n"
    "The scan sends real requests to the target (nikto sends thousands) and "
    "shows up in its logs.\n\n"
    "Ethics: only test sites you own or have written permission to test. "
    "Testing other people's servers can be illegal."
)


KEYS = {
    "idle": [("space", "enter a target")],
    "confirm": [("space", "start the scan"), ("esc", "back")],
    "scanning": [("esc", "cancel the scan")],
    "results": [("up/down", "pick a finding"),
                ("enter", "explain it"),
                ("tab", "show the grade"),
                ("v", "raw tool output"),
                ("space/r", "scan something else")],
    "grade": [("tab", "back to the findings"),
              ("v", "raw tool output")],
}


def target_default():
    return cp0.setting("WEBSCAN_DEFAULT_TARGET", "https://")


# ---------------------------------------------------------------- screens
def draw_idle(app):
    app.title("webscan", right="ready")
    app.text(0, 28, "check a web server", size=17, bold=True,
             align="center", width=W)
    for i, ln in enumerate(("Visits a web address you own and",
                            "reports what software it runs, how",
                            "its HTTPS is set up, and weak spots.")):
        app.text(0, 56 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, 108, "only sites you own or may test", size=11, color=cp0.WARN,
             align="center", width=W)
    app.text(0, H - 38, "space to enter a target", size=12, align="center", width=W)
    app.hint("space target · ? help · esc quit")


def draw_confirm(app, t):
    app.title("webscan", right="sample" if S.FAKE else "confirm")
    app.text(8, 26, "scan %s?" % t["show"][:28], size=15, bold=True)
    y = 50
    for tool in S.TOOLS:
        app.text(8, y, tool, size=12)
        app.text(72, y, S.TOOL_BLURB[tool], size=12, color=cp0.MID)
        y += 15
    if S.FAKE:
        lines = ["sample mode: nothing is sent."]
    else:
        lines = ["This sends real requests to that host.",
                 "Only continue if you own it."]
    for i, ln in enumerate(lines):
        app.text(8, 118 + i * 14, ln, size=11,
                 color=cp0.WARN if not S.FAKE else cp0.DIM)
    app.hint("space scan · esc cancel")


def draw_scanning(app, t, prog, tick):
    app.title("webscan", right="scanning")
    spin = "|/-\\"[(tick // 2) % 4]
    app.text(0, 28, "%s scanning" % spin, size=15, bold=True, align="center", width=W)
    app.text(0, 48, t["show"][:36], size=12, color=cp0.MID, align="center", width=W)
    for i, tool in enumerate(S.TOOLS):
        y = 70 + i * 15
        if i < prog["done"]:
            st, col = "done", cp0.GOOD
        elif i == prog["done"]:
            st, col = "running", cp0.WHITE
        else:
            st, col = "waiting", cp0.DIM
        app.text(60, y, tool, size=12, color=col)
        app.text(60, y, st, size=12, color=col, align="right", width=W - 120)
    w.meter(app, 44, 138, W - 88, prog["done"] / float(len(S.TOOLS)))
    app.hint("esc cancel")


def draw_results(app, rep, sel):
    fs = rep["findings"]
    app.title("webscan", right="grade %s" % rep["grade"])
    if not fs:
        app.text(0, 70, "nothing risky stood out", size=15, bold=True,
                 color=cp0.GOOD, align="center", width=W)
        app.text(0, 94, rep["summary"][:40], size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("tab grade · v raw · ? help · esc")
        return
    rows = [(S.sev_mark(f["sev"]) + f["title"], f["src"]) for f in fs]
    app.list(rows, sel, y=30)
    app.hint("enter explain · tab grade · v raw · ?")


def draw_grade(app, rep):
    g = rep["grade"]
    gcol = cp0.GOOD if g in ("A", "B") else cp0.WARN if g in ("C", "?") else cp0.BAD
    app.title("webscan · grade", right=rep["target"][:20])
    app.text(8, 24, g, size=34, bold=True, color=gcol)
    app.text(46, 30, "%d/100" % rep["score"], size=13, color=cp0.MID)
    for i, ln in enumerate(app.wrap(rep["summary"], width=W - 54, size=11)[:2]):
        app.text(46, 46 + i * 13, ln, size=11, color=cp0.DIM)
    app.line(8, 76, W - 8, 76, cp0.DIM)
    fs = rep["findings"]
    if not fs:
        app.text(0, 108, "clean, nothing to fix", size=15, bold=True,
                 color=cp0.GOOD, align="center", width=W)
    else:
        app.text(8, 82, "fix first", size=11, color=cp0.DIM)
        for i, f in enumerate(fs[:4]):
            app.text(8, 96 + i * 14, S.sev_mark(f["sev"]) + f["title"][:34], size=12)
    app.hint("tab findings · v raw · ? help · esc")


# ---------------------------------------------------------------- overlays
def show_finding(app, f):
    app.message("%s  (%s)\n\n%s\n\nWhat to do: %s" % (
        f["title"], f["src"], f["detail"], f["fix"]), title="finding")


def show_raw(app, raw):
    app.message("\n".join(raw) if raw else "no raw output yet, run a scan first.",
                title="raw output")


# ---------------------------------------------------------------- main
def ask_target(app, start):
    """Prompt until the address validates. None if the user backs out."""
    text = start
    while app.running:
        text = app.input("web address you own (host or https://host)", text)
        if text is None:
            return None
        try:
            return S.normalize_target(text)
        except ValueError as e:
            app.message("%s\n\nExamples: shop.example.com, "
                        "https://10.0.0.5:8443" % e, title="check the address")
    return None


def main():
    app = cp0.App("webscan", fps=12)
    screen = "idle"
    target = None
    rep = None
    sel = 0
    job = None
    cancel = None
    raw = []
    prog = {"done": 0, "tool": ""}
    last = target_default()
    tick = 0

    def progress(done, total, tool):
        prog["done"], prog["tool"] = done, tool

    while app.running:
        app.esc_quits = (screen == "idle")

        if screen == "scanning" and job is not None and job.get("done"):
            result = job.get("result")
            job = None
            if result is not None and not result.get("cancelled"):
                rep = S.assess(result)
                sel = 0
                screen = "results"
            else:
                screen = "idle"

        for k in app.keys(0.08):
            n = k.name
            if n in ("?", "help"):
                app.message(ABOUT, title="webscan  about", keys=KEYS[screen])
                continue
            if n == "v" and screen in ("results", "grade"):
                show_raw(app, raw)
                continue

            if screen == "idle":
                if n == "space":
                    t = ask_target(app, last)
                    if t is not None:
                        last = t["show"]
                        target = t
                        screen = "confirm"
            elif screen == "confirm":
                if n == "space":
                    # The only place a real request can start: after the confirm.
                    raw = []
                    prog = {"done": 0, "tool": ""}
                    cancel = S.new_cancel()
                    job = app.background(S.run_scan, target, progress, raw, cancel)
                    screen = "scanning"
                elif n in ("esc", "del"):
                    screen = "idle"
            elif screen == "scanning":
                if n in ("esc", "del"):
                    if cancel is not None:
                        cancel.set()
                    job = None
                    screen = "idle"
            elif screen == "results":
                fs = rep["findings"] if rep else []
                if n in ("down", "j") and fs:
                    sel = min(len(fs) - 1, sel + 1)
                elif n in ("up", "k"):
                    sel = max(0, sel - 1)
                elif n == "enter" and fs:
                    show_finding(app, fs[sel])
                elif n == "tab" and rep:
                    screen = "grade"
                elif n in ("space", "r"):
                    screen = "idle"
                elif n in ("esc", "del"):
                    screen = "idle"
            elif screen == "grade":
                if n == "tab":
                    screen = "results"
                elif n in ("esc", "del"):
                    screen = "idle"

        if not app.running:
            break
        tick += 1

        app.clear()
        if screen == "idle":
            draw_idle(app)
        elif screen == "confirm":
            draw_confirm(app, target)
        elif screen == "scanning":
            draw_scanning(app, target, prog, tick)
        elif screen == "results":
            draw_results(app, rep, sel)
        elif screen == "grade":
            draw_grade(app, rep)
        app.show()


if __name__ == "__main__":
    main()
