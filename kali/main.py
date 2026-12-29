#!/usr/bin/env python3
"""kali: a guided launcher for the installed command-line security tools.

Instead of a bare root shell, this groups the tools by job and gives each one a
plain-language entry. Pick a category, pick a tool, type the one thing it needs
(usually a target), and it runs and shows the output. `?` on any tool explains
what it is for and shows the exact command it will run, so you learn the tool as
you use it.

  categories  pick a group (recon, web, wireless, passwords, exploits, shell)
  tools       pick a tool; the blurb for the highlighted one shows below
  enter       run it (prompts for a target first if it needs one)
  ?           explain the highlighted tool and show its command
  v           -                         esc  back a level, or quit from the top

The tools are the ones already on the device; this only groups and explains
them. Only use them on your own or authorized systems. With no tools installed
(a computer, cp0-preview) each tool shows a short sample so every screen renders.

Preview:
    tools/cp0-preview apps/kali "down enter wait:1 enter text:192.168.1.1 enter wait:2 esc ? esc esc esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import kali as K

W, H = cp0.W, cp0.H

ABOUT = (
    "kali groups the command-line security tools on this device and explains "
    "each one, so you can use a tool without remembering its flags.\n\n"
    "Pick a category, then a tool. The line below the list is a short note on "
    "the highlighted tool. Press enter to run it; most tools ask for a target "
    "first, such as a host, a domain or a file. Press ? on a tool for a longer "
    "explanation and the exact command it runs.\n\n"
    "The tools themselves are the same ones the other apps use under the hood "
    "(lanscan, capture, passrecover, handshake and so on). For anything not listed, the "
    "shell category points you to a full Kali root shell in Terminal.\n\n"
    "The device also ships the defensive side of all this: detectors and "
    "monitors (attackwatch, clonewatch, floodwatch, lanwatch, usbcheck, skimmer, bugsweep "
    "and more) that catch the very attacks these tools run. Learn both.\n\n"
    + K.ETHICS)


def _footer(app, text):
    ln = app.wrap(text, width=W - 16, size=11)
    app.text(8, H - 32, ln[0] if ln else "", size=11, color=cp0.MID)


def category_screen(app, cats, sel):
    """Top level: choose a category. Returns its index, or None to quit."""
    app.esc_quits = False
    while app.running:
        for k in app.keys(0.5):
            n = k.name
            if n in ("down", "j"):
                sel = (sel + 1) % len(cats)
            elif n in ("up", "k"):
                sel = (sel - 1) % len(cats)
            elif n == "enter":
                return sel
            elif n in ("esc", "del"):
                return None
            elif n in ("?", "help"):
                app.message(ABOUT, title="kali  about")
        if not app.running:
            return None
        app.clear()
        app.title("kali", right="%d/%d" % (sel + 1, len(cats)))
        app.list([(c["cat"], "%d" % len(c["tools"])) for c in cats], sel, y=30,
                 bottom=H - 36)
        _footer(app, cats[sel]["about"])
        app.hint("enter open · ? about · esc quit")
        app.show()
    return None


def explain(app, tool):
    """`?` / reference view: the plain explainer plus the exact command."""
    lines = [tool["explain"], ""]
    if tool.get("ref"):
        lines += ["example command:", K.example_command(tool), "",
                  "open Terminal and run it there (shell category explains how)."]
    else:
        prefill = (tool.get("arg") or {}).get("prefill") or "TARGET"
        lines += ["runs:", K.example_command(tool, prefill)]
    lines += ["", K.ETHICS]
    app.message("\n".join(lines), title=tool["name"])


def run_and_show(app, tool):
    """Prompt for the one argument if needed, run the tool, show its output."""
    if tool.get("ref"):
        explain(app, tool)
        return
    arg = None
    if tool.get("arg"):
        arg = app.input(tool["arg"]["prompt"],
                        default=tool["arg"].get("prefill", ""))
        if arg is None:
            return
        arg = arg.strip()
        if not arg:
            return
    app.busy("running %s ..." % tool["name"])
    job = app.background(K.run_tool, tool, arg)
    spin = 0
    while app.running and not job.get("done"):
        app.keys(0.1)
        app.busy("running %s  %s" % (tool["name"], "|/-\\"[spin % 4]))
        spin += 1
    if not app.running:
        return
    out = job.get("result") or job.get("error") or "(no output)"
    title = tool["name"] + (" · sample" if K.FAKE else "")
    app.message(out, title=title, hint="up/down scroll · esc back")


def tool_screen(app, cat):
    """A category's tools. enter runs the highlighted one, ? explains it."""
    app.esc_quits = False
    tools = cat["tools"]
    sel = 0
    while app.running:
        for k in app.keys(0.5):
            n = k.name
            if n in ("down", "j"):
                sel = (sel + 1) % len(tools)
            elif n in ("up", "k"):
                sel = (sel - 1) % len(tools)
            elif n in ("?", "help"):
                explain(app, tools[sel])
            elif n == "enter":
                run_and_show(app, tools[sel])
            elif n in ("esc", "del", "left"):
                return
        if not app.running:
            return
        app.clear()
        app.title("kali · " + cat["cat"], right="%d/%d" % (sel + 1, len(tools)))
        app.list([t["name"] for t in tools], sel, y=30, bottom=H - 36)
        _footer(app, tools[sel]["blurb"])
        app.hint("enter run · ? explain · esc back")
        app.show()


def main():
    app = cp0.App("kali", fps=12)
    cats = K.categories()
    sel = 0
    while app.running:
        chosen = category_screen(app, cats, sel)
        if chosen is None:
            break
        sel = chosen
        tool_screen(app, cats[sel])
    app.quit()


if __name__ == "__main__":
    main()
