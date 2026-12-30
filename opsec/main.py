#!/usr/bin/env python3
"""opsec: what does the Zero itself give away? Audit, one-key fixes, travel mode.

  summary   score ("3 leaks") and every check, worst first: LEAK, CHECK
            (look at this yourself), info, ok
  detail    enter on a check: why it matters in plain words, what was found;
            enter again offers the fix (confirm first)
  t         travel mode: quiet bluetooth, avahi off, every saved Wi-Fi profile
            to a per-network random MAC and no DHCP hostname (confirm first)
  h         home mode: revert exactly what travel mode changed
  s         silent mode: every transmitter off (Wi-Fi, Bluetooth, LoRa); s
            again puts them back (confirm first)
  p         power off, which seals the encrypted folders (confirm first)
  r         re-run the audit        ? what this is        esc back / quit

Prior values are saved to ~/.local/share/opsec/state.json before anything
changes. Never touches tailscale, ssh, the firewall, or the active connection's
link (profile edits apply on the next connect), except silent mode, which is
there to take the Zero off the air.

Preview:
    tools/cp0-preview apps/opsec "wait:1 enter esc t y wait:1 esc h y esc s y esc s y esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import opsec as O

W, H = cp0.W, cp0.H
WHITE, BLACK, GREY = cp0.WHITE, cp0.BLACK, cp0.MID
TOP, LINE_H, BOTTOM = 29, 14, H - 20

ABOUT = (
    "opsec checks what the Zero ITSELF gives away -- over the air and on any "
    "network it joins. A counter-surveillance tool shouldn't be a beacon.\n\n"
    "On the air and on networks it looks at Bluetooth (discoverable, pairable, a name that "
    "says what it is), Wi-Fi scan MACs, every saved Wi-Fi network (real MAC, "
    "hidden SSIDs it probes for everywhere, DHCP sending the hostname), mDNS "
    "(avahi announcing it by name), services listening on the LAN, Meshtastic on "
    "the air, the hostname, and which transmitters are on.\n\n"
    "In someone else's hands: whether your folders are encrypted and closed, and "
    "whether the boot files changed. The system can't be encrypted, so someone "
    "with the card could plant code that steals your passphrase. Open 'boot files' "
    "once and remember them while you trust them; after that, a change shows up "
    "here. Updates change them too. It also says when the agent uses a cloud model.\n\n"
    "LEAK: it's giving something away now. CHECK: look at this yourself. info: "
    "worth knowing, no action needed. ok: quiet.\n\n"
    "SILENT MODE turns Wi-Fi, Bluetooth and the LoRa daemon off, so nothing can "
    "hear or locate the Zero. It drops the network, Tailscale and SSH too. The SDR "
    "and GPS keep working: they only listen. s again puts back what was on. A "
    "restart brings Wi-Fi and LoRa back; press s then to restore the rest.\n\n"
    "A check's page explains it and offers a fix when one is safe. TRAVEL "
    "MODE: Bluetooth hidden + not pairable + a generic name (it stays on, so "
    "trackers/floodwatch/skimmer can still scan), avahi off, every saved Wi-Fi "
    "profile gets its own random MAC per network and stops sending the hostname. "
    "HOME MODE puts back exactly what travel mode changed.\n\n"
    "Wi-Fi profile changes apply the next time it connects; except for silent "
    "mode, opsec never drops the current connection. It never touches Tailscale, "
    "ssh or the firewall. Before changing anything it saves the old values to "
    "~/.local/share/opsec/state.json."
)

KEYS = [("up/down", "pick a check"), ("enter", "explain it, fix it"),
        ("t", "travel mode (go quiet)"), ("h", "home mode (undo travel)"),
        ("s", "silent mode (radios off), or back on"),
        ("p", "power off and seal your folders"), ("r", "rescan")]

MARK = {O.OK: "ok", O.INFO: "info", O.LEAK: "LEAK", O.CHECK: "CHECK"}
ROW_H, ROWS = 17, 7


def trunc(app, s, width, size):
    if app.text_width(s, size) <= width:
        return s
    while s and app.text_width(s + "…", size) > width:
        s = s[:-1]
    return s + "…"


def score_text(checks, travel, silent=False):
    n, m = O.leaks(checks), O.to_check(checks)
    bits = [w for w, on in (("silent", silent), ("travel", travel)) if on]
    if n:
        bits.append("%d leak%s" % (n, "" if n == 1 else "s"))
    if m:
        bits.append("%d to check" % m)
    if not n and not m:
        bits.append("clean")
    return " · ".join(bits)


def draw_mark(app, verdict, right, y, on):
    """ok / info in text, LEAK and CHECK as a reversed pill. Returns its left x."""
    label = MARK[verdict]
    if verdict in (O.LEAK, O.CHECK):
        w = app.text_width(label, 11, True) + 8
        x = right - w
        app.rect(x, y, w, 14, fill=BLACK if on else WHITE)
        app.text(x + 4, y + 1, label, size=11, bold=True, color=WHITE if on else BLACK)
        return x
    w = app.text_width(label, 12)
    col = BLACK if on else (WHITE if verdict == O.INFO else GREY)
    app.text(right - w, y + 1, label, size=12, color=col)
    return right - w


def draw_summary(app, op, checks, sel, top):
    """The checks, worst first. Returns the first row shown."""
    app.clear()
    app.title("opsec", right=score_text(op.checks, op.travel_on, op.silent_on))
    top = max(sel - ROWS + 1, min(top, sel))
    for i, c in enumerate(checks[top:top + ROWS]):
        y = 27 + i * ROW_H
        on = top + i == sel
        if on:
            app.rect(4, y, W - 12, ROW_H - 1, fill=WHITE)
        fg = BLACK if on else WHITE
        app.text(10, y + 1, c["title"], size=13, color=fg)
        mx = draw_mark(app, c["verdict"], W - 14, y + 1, on)
        sx = 122
        app.text(sx, y + 2, trunc(app, c["summary"], mx - sx - 8, 12), size=12,
                 color=BLACK if on else GREY)
    if len(checks) > ROWS:                         # scroll bar
        avail = ROWS * ROW_H
        h = avail * ROWS // len(checks)
        app.rect(W - 3, 27 + (avail - h) * top // (len(checks) - ROWS), 2, h, fill=GREY)
    app.hint("enter · %s · %s · p off · ?" % ("h home" if op.travel_on else "t travel",
                                              "s radios on" if op.silent_on else "s silent"))
    app.show()
    return top


def draw_lines(app, title, right, lines, top, hint):
    """A scrollable page of (text, colour, bold) lines. Returns max scroll."""
    app.clear()
    app.title(title, right=right)
    rows = (BOTTOM - TOP) // LINE_H
    top = max(0, min(top, max(0, len(lines) - rows)))
    for i, (s, col, bold) in enumerate(lines[top:top + rows]):
        if s:
            app.text(8, TOP + i * LINE_H, s, size=12, color=col, bold=bold)
    if len(lines) > rows:                          # scroll bar
        avail = BOTTOM - TOP
        h = max(8, avail * rows // len(lines))
        y = TOP + (avail - h) * top // max(1, len(lines) - rows)
        app.rect(W - 3, y, 2, h, fill=GREY)
    app.hint(hint)
    app.show()
    return max(0, len(lines) - rows)


def wrapped(app, text, color=WHITE, bold=False, indent=""):
    out = []
    width = W - 24 - app.text_width(indent, 12, bold)
    for j, ln in enumerate(app.wrap(text, width, 12, bold)):
        out.append(((indent if j == 0 else " " * len(indent)) + ln, color, bold))
    return out


def detail_lines(app, c):
    why = wrapped(app, c["why"])
    found = [ln for it in c["items"] for ln in wrapped(app, it, GREY, indent="· ")]
    if c["verdict"] == O.CHECK:                     # what to look at comes first
        why, found = [ln[:1] + (WHITE,) + ln[2:] for ln in found], why
    lines = why + ([("", WHITE, False)] + found if found else [])
    if c["fixes"]:
        lines.append(("", WHITE, False))
        for f in c["fixes"]:
            lines += wrapped(app, "fix: " + f["label"], WHITE, True)
    return lines


def confirm_lines(app, heading, changes, note, extra=()):
    lines = wrapped(app, heading, WHITE, True)
    if not changes:
        lines += wrapped(app, "nothing to change: already quiet.", GREY)
    for ch in changes:
        lines += wrapped(app, ch, WHITE, indent="· ")
    for e in extra:
        lines += wrapped(app, e, WHITE, indent="! ")
    if note:
        lines.append(("", WHITE, False))
        lines += wrapped(app, note, GREY)
    return lines


def result_lines(app, results, extra=()):
    lines = []
    for r in results:
        if r["ok"]:
            lines += wrapped(app, r["text"], WHITE, indent="ok  ")
        else:
            lines += wrapped(app, r["text"], WHITE, True, indent="FAIL ")
            lines += wrapped(app, r["err"] or "failed", GREY, indent="     ")
    if not results:
        lines += wrapped(app, "nothing needed changing.", GREY)
    for e in extra:
        lines.append(("", WHITE, False))
        lines += wrapped(app, e, GREY)
    return lines


def run_job(app, text, fn, *args):
    """Run fn off the UI thread behind a busy screen. -> (result, error)."""
    app.busy(text)
    job = app.background(fn, *args)
    while app.running and not job["done"]:
        app.keys(0.1)
    return job.get("result"), job.get("error")


def page(app, title, right, lines, hint, keys=("esc",)):
    """Show a scrollable page until one of `keys` (or esc) is pressed."""
    top, dirty, mx = 0, True, 0
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            if dirty:                               # redraw only after a key
                mx = draw_lines(app, title, right, lines, top, hint)
                dirty = False
            for k in app.keys(0.3):
                if k.name == "up":
                    top, dirty = max(0, top - 1), True
                elif k.name in ("down", "space"):
                    top, dirty = min(mx, top + 1), True
                elif k.name in keys or k.name == "esc":
                    return k.name
    finally:
        app.esc_quits = old
    return "esc"


def confirm(app, title, lines, n):
    k = page(app, title, "%d change%s" % (n, "" if n == 1 else "s"), lines,
             "y apply · n cancel · f/x scroll", keys=("y", "n", "esc"))
    return k == "y"


def main():
    app = cp0.App("opsec", fps=10)
    op = O.Opsec()
    if op.store.err:
        app.message(op.store.err, title="opsec")

    def rescan():
        _, err = run_job(app, "auditing…", op.run_audit)
        if err:
            app.message("audit failed:\n" + err, title="opsec")

    rescan()
    cur, top, dirty = None, 0, True                 # cur: the selected check's id
    while app.running:
        app.esc_quits = True
        if not op.checks:
            app.message("No audit results.", title="opsec")
            break
        checks = O.worst_first(op.checks)
        sel = next((i for i, c in enumerate(checks) if c["id"] == cur), 0)
        if dirty:                                   # redraw only after a key
            top = draw_summary(app, op, checks, sel, top)
            dirty = False
        for k in app.keys(0.3):
            app.esc_quits = False
            dirty = True
            if k.name == "up":
                cur = checks[(sel - 1) % len(checks)]["id"]
            elif k.name == "down":
                cur = checks[(sel + 1) % len(checks)]["id"]
            elif k.name == "r":
                rescan()
            elif k.name in ("?", "help"):
                app.message(ABOUT, title="opsec  about", keys=KEYS)
            elif k.name == "enter":
                cur = checks[sel]["id"]
                show_detail(app, op, checks[sel])
            elif k.name in ("t", "h"):
                if op.travel_on:
                    do_home(app, op)
                elif k.name == "t":
                    do_travel(app, op)
            elif k.name == "s":
                do_silent(app, op)
            elif k.name == "p":
                do_power_off(app, op)
            break                                   # redraw after each key


def show_detail(app, op, c):
    while app.running:
        hint = "enter fix · f/x scroll · esc" if c["fixes"] else "f/x scroll · esc back"
        k = page(app, c["title"], MARK[c["verdict"]], detail_lines(app, c), hint,
                 keys=("enter", "esc"))
        if k != "enter" or not c["fixes"]:
            return
        fixes = c["fixes"]
        if len(fixes) == 1:
            fix = fixes[0]
        else:
            i = app.menu([trunc(app, f["label"], W - 24, 15) for f in fixes],
                         title="fix which?")
            if i is None:
                continue
            fix = fixes[i]
        descs = [O.describe(ch) for ch in fix["changes"]]
        if not confirm(app, "fix?", confirm_lines(app, fix["label"], fix.get("about") or descs,
                                                   fix["note"]),
                       len(descs)):
            continue
        res, err = run_job(app, "applying…", op.apply_fix, fix)
        res = res or [{"ok": False, "err": err or "failed", "text": fix["label"]}]
        show_result(app, res)
        run_job(app, "re-auditing…", op.run_audit)
        c = next((x for x in op.checks if x["id"] == c["id"]), c)


def show_result(app, res, extra=()):
    bad = sum(1 for r in res if not r["ok"])
    page(app, "done" if not bad else "%d failed" % bad,
         "%d ok" % (len(res) - bad), result_lines(app, res, extra), "esc back · f/x scroll")


def do_travel(app, op):
    plan = op.plan_travel()
    hidden = O.hidden_ssids(op.snap)
    extra = ["still probes for hidden '%s' (not changed; see wifi profiles)" % h for h in hidden]
    note = ("Bluetooth stays on for scanning. " + O.ACTIVE_NOTE +
            " Old values are saved first; h (home mode) puts them back.")
    descs = [O.describe(ch) for ch in plan]
    if not confirm(app, "travel mode?", confirm_lines(app, "travel mode changes:", descs,
                                                      note, extra), len(descs)):
        return
    res, err = run_job(app, "going quiet…", op.travel)
    res = res or [{"ok": False, "err": err or "failed", "text": "travel mode"}]
    if not op.travel_on:
        lead = ["travel mode NOT on: nothing was changed."]
    elif all(r.get("ok") for r in res):
        lead = ["travel mode on. Wi-Fi profile changes apply on the next connect."]
    else:
        lead = ["travel mode on, but not everything applied (see above). "
                "h (home mode) puts back what did change."]
    extra = lead + extra
    show_result(app, res, extra)
    run_job(app, "re-auditing…", op.run_audit)


def do_home(app, op):
    descs = [O.describe(ch, reverse=True) for ch in op.plan_home()]
    if not confirm(app, "home mode?", confirm_lines(
            app, "put back what travel mode changed:", descs,
            "Wi-Fi profile changes apply on the next connect."), len(descs)):
        return
    res, err = run_job(app, "restoring…", op.home)
    res = res or [{"ok": False, "err": err or "failed", "text": "home mode"}]
    extra = [] if not op.travel_on else ["some values didn't restore; h tries again."]
    show_result(app, res, extra)
    run_job(app, "re-auditing…", op.run_audit)


def do_silent(app, op):
    """Every transmitter off, or back on. The one thing here that drops the
    network, so it always asks first."""
    going = not op.silent_on
    plan = op.plan_silent() if going else op.plan_unsilent()
    descs = [O.describe(ch, reverse=not going) for ch in plan]
    if going and not plan:
        app.message("Nothing is transmitting: every radio is already off.", title="silent mode")
        return
    head, note = (("silent mode turns off:", "This drops Wi-Fi, Tailscale and SSH until you "
                   "press s again. The SDR and GPS keep working: they only listen.")
                  if going else ("put the radios back:", "Wi-Fi rejoins by itself in a few seconds."))
    if not confirm(app, "silent mode?" if going else "radios on?",
                   confirm_lines(app, head, descs, note), len(descs)):
        return
    res, err = run_job(app, "going silent…" if going else "restoring…",
                       op.silent if going else op.unsilent)
    res = res or [{"ok": False, "err": err or "failed", "text": "silent mode"}]
    if any(not r["ok"] for r in res):
        show_result(app, res, ["not everything took: something may still be transmitting."
                               if going else "some radios didn't come back; s tries again."])
    run_job(app, "re-auditing…", op.run_audit)


def do_power_off(app, op):
    if app.menu(["cancel", "power off now"], title="power off and seal?", selected=0) != 1:
        return
    err = op.power_off()
    if err:
        app.message("couldn't power off: " + err, title="opsec")
    else:
        app.busy("powering off…")


if __name__ == "__main__":
    main()
