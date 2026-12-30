#!/usr/bin/env python3
"""webscan: a plain-language security read of a web server you own.

Pick a host and a check, confirm, and webscan runs it. The full check runs
whatweb, sslscan, nikto and nmap and ranks what they found in plain words with
an A-F grade. The others run one tool each: httpx, nuclei, katana,
gobuster or dalfox.

  idle      what this does, the ethics line, "space to enter a target"
  target    type a host or address (validated)
  pick      choose the check (webscan.CHECKS)
  confirm   names the tools and says they send real requests. The only step
            that contacts the target, and only after space.
  scanning  progress across the four tools
  results   ranked findings: !! fix now, ! check, . minor. enter explains one
  list      what a one-tool check found. enter explains; on a crawled page with
            parameters, t takes it to the script injection check
  grade     tab flips to the A-F report card
  ? help    concept and ethics, anywhere.  v  raw tool output

Only test a site you own or are allowed to test. With no tools or no network
(headless, desktop preview) sample output for a made-up host renders every
screen and nothing is sent.

Preview:
    tools/cp0-preview apps/webscan "space text:myhost.lan enter enter space wait:3"
"""
import os
import sys
import time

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
    "That is the full check. The others are quicker and run one tool: httpx "
    "(what answers), nuclei (known issues), katana (pages and links), "
    "gobuster (hidden pages: common names nothing links to) and dalfox (script injection, which needs an address with ?name=value).\n\n"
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
    "pick": [("enter", "choose the check"), ("up/down", "pick a check")],
    "confirm": [("space", "start the scan"), ("esc", "back")],
    "list": [("up/down", "pick a row"), ("enter", "explain it"),
             ("t", "test a page that has parameters for script injection"),
             ("v", "raw tool output"), ("space/r", "run another check")],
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


def draw_pick(app, t, sel):
    app.title("webscan", right=t["show"][:22])
    app.list([(name, secs) for _id, name, secs, _tool, _about in S.CHECKS], sel, y=28)
    app.hint("enter choose · ? help · esc back")


def draw_confirm(app, t, check):
    _id, name, secs, tool, about = S.CHECK[check]
    app.title("webscan", right="sample" if S.FAKE else "confirm")
    app.text(8, 26, "scan %s?" % t["show"][:28], size=15, bold=True)
    y = 50
    if check == "scan":
        for tl in S.TOOLS:
            app.text(8, y, tl, size=12)
            app.text(72, y, S.TOOL_BLURB[tl], size=12, color=cp0.MID)
            y += 15
    else:
        app.text(8, y, "%s · %s · about %s" % (name, tool, secs), size=12)
        for i, ln in enumerate(app.wrap(about, width=W - 16, size=12)[:3]):
            app.text(8, y + 17 + i * 15, ln, size=12, color=cp0.MID)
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


def draw_running(app, t, check, secs, tick):
    _id, name, about_secs, tool, _about = S.CHECK[check]
    app.title("webscan", right="running")
    app.text(0, 44, "%s %s" % ("|/-\\"[(tick // 2) % 4], name), size=15, bold=True,
             align="center", width=W)
    app.text(0, 68, t["show"][:36], size=12, color=cp0.MID, align="center", width=W)
    app.text(0, 96, "%s · %d s" % (tool, secs), size=12, align="center", width=W)
    app.text(0, 114, "usually about %s" % about_secs, size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("esc cancel")


def draw_list(app, check, res, rows, sel):
    count, empty = S.check_summary(check, res)
    app.title(S.CHECK[check][1], right=count)
    if not rows:
        app.text(0, 74, empty, size=14, color=cp0.MID, align="center", width=W)
        app.hint("space another check · v raw · ? · esc")
        return
    app.list([(r["left"], r["right"]) if r["right"] else r["left"] for r in rows], sel, y=30)
    app.hint("enter explain · t test page · v raw · ?" if rows[sel]["url"]
             else "enter explain · space again · v raw · ?")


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
def ask_xss_url(app, t):
    """The script injection check needs a whole address with ?name=value. ->
    a target, or None if the user backs out."""
    text = t["url"]
    while app.running:
        if S.urlsplit(t["url"]).query:
            return t
        text = app.input("page to test, like /search?q=1", text)
        if text is None:
            return None
        try:
            t = S.normalize_url(text)
            if not S.urlsplit(t["url"]).query:
                raise ValueError("it needs a parameter, like ?q=1")
        except ValueError as e:
            app.message("%s\n\nExample: https://shop.example.com/search?q=1\n\n"
                        "'pages and links' finds addresses like that on your site." % e,
                        title="check the address")
    return None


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
    check = "scan"
    psel = 0
    res, rows = None, []
    started = 0.0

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

        if screen == "running" and job is not None and job.get("done"):
            if job.get("error"):
                app.message(job["error"].split(": ", 1)[-1], title=S.CHECK[check][1])
                screen = "pick"
            else:
                res = job["result"]
                rows, sel = S.check_rows(check, res), 0
                screen = "list"
            job = None

        for k in app.keys(0.08):
            n = k.name
            if n in ("?", "help"):
                app.message(ABOUT, title="webscan  about", keys=KEYS[screen])
                continue
            if n == "v" and screen in ("results", "grade", "list"):
                show_raw(app, raw)
                continue

            if screen == "idle":
                if n == "space":
                    t = ask_target(app, last)
                    if t is not None:
                        last = t["show"]
                        target = t
                        screen = "pick"
            elif screen == "pick":
                if n in ("down", "j"):
                    psel = (psel + 1) % len(S.CHECKS)
                elif n in ("up", "k"):
                    psel = (psel - 1) % len(S.CHECKS)
                elif n == "enter":
                    check = S.CHECKS[psel][0]
                    t = ask_xss_url(app, target) if check == "xss" else target
                    if t is not None:
                        target = t
                        screen = "confirm"
                elif n in ("esc", "del"):
                    screen = "idle"
            elif screen == "confirm":
                if n == "space":
                    # The only place a real request can start: after the confirm.
                    raw = []
                    prog = {"done": 0, "tool": ""}
                    cancel = S.new_cancel()
                    if check == "scan":
                        job = app.background(S.run_scan, target, progress, raw, cancel)
                        screen = "scanning"
                    else:
                        started = time.monotonic()
                        job = app.background(S.run_check, check, target, raw, cancel)
                        screen = "running"
                elif n in ("esc", "del"):
                    screen = "pick"
            elif screen == "list":
                if n in ("down", "j") and rows:
                    sel = min(len(rows) - 1, sel + 1)
                elif n in ("up", "k"):
                    sel = max(0, sel - 1)
                elif n == "enter" and rows:
                    app.message(rows[sel]["note"], title=S.CHECK[check][1])
                elif n == "t" and rows and rows[sel]["url"]:
                    try:
                        target = S.normalize_url(rows[sel]["url"])
                        check = "xss"
                        screen = "confirm"
                    except ValueError as e:
                        app.message(str(e), title="check the address")
                elif n in ("space", "r", "esc", "del"):
                    screen = "pick"
            elif screen in ("scanning", "running"):
                if n in ("esc", "del"):
                    if cancel is not None:
                        cancel.set()            # also stops the tool that is running
                    job = None
                    screen = "pick"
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
            draw_confirm(app, target, check)
        elif screen == "pick":
            draw_pick(app, target, psel)
        elif screen == "running":
            draw_running(app, target, check, time.monotonic() - started, tick)
        elif screen == "list":
            draw_list(app, check, res, rows, sel)
        elif screen == "scanning":
            draw_scanning(app, target, prog, tick)
        elif screen == "results":
            draw_results(app, rep, sel)
        elif screen == "grade":
            draw_grade(app, rep)
        app.show()
    if cancel is not None:
        cancel.set()
    S.stop_all()


if __name__ == "__main__":
    main()
