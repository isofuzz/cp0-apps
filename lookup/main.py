#!/usr/bin/env python3
"""lookup: this device's network details, and DNS, whois, trace and Shodan lookups.

  menu    pick a lookup: my info, dns, whois, trace, subs,
          exploits or shodan
  my info this device's IP, gateway, DNS servers and listening ports
  pick    shodan only: arrow through your public IP + recent targets instead of
          typing one, or choose "type an address" for the keyboard
  target  for all but my info: the name or host to look up
  result  the answer, scrollable; v shows the raw tool output. On shodan and
          exploits, up/down moves a cursor and enter explains a row.
  ? help  what the lookup does and what the result means

dns, whois and trace contact only the name you enter; my info is local.
shodan contacts only Shodan, never the target. subs asks public sources, never
the domain, and refuses local names. exploits reads a local database.
Without the tools (on a desktop, in preview) sample results are shown.

Preview:
    tools/cp0-preview apps/lookup \
        "down down down down down down enter wait:1 enter wait:2 enter esc esc esc"
"""
import textwrap
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import lookup as L

W, H = cp0.W, cp0.H

ABOUT = (
    "lookup shows this device's network details and looks up names and "
    "hosts, without the terminal.\n\n"
    "my info: your IP, your gateway (the router you reach other networks "
    "through), your DNS servers, and the ports this device listens on.\n\n"
    "dns: turn a name into its IP addresses.\n"
    "whois: a domain's registration (registrar, created, expires).\n"
    "trace: the hops a packet takes to a host.\n"
    "subs: a public domain's subdomains, from certificate logs and other "
    "public sources. Takes about 20 seconds.\n"
    "exploits: published exploits for a product, version or CVE, from a copy "
    "of Exploit-DB on this device. Nothing is sent.\n"
    "shodan: what Shodan's public scan data lists as exposed on an IP or "
    "host (ports, CVEs, hostnames). It asks Shodan, not the target.\n\n"
    "For all but my info, you type the target. To type commands "
    "yourself, use the Kali terminal (gh0st kali).\n\n"
    "Without the tools, sample results are shown. Only look up hosts you own "
    "or are authorized to assess."
)

DEFAULT_TARGET = "example.com"
SAMPLE_IP = "203.0.113.7"   # shown prefilled for shodan only in sample mode


def default_target(action):
    # Prefilling a real address would make enter look up someone else's host.
    if action == "shodan":
        return SAMPLE_IP if L.FAKE else ""
    if action == "exploits":
        return ""
    return DEFAULT_TARGET


CURSOR = ("shodan", "exploits")      # results with a row cursor: enter explains a row


def items_of(action, data):
    """[(line, note)] for a result in CURSOR."""
    return L.exposure_items(data) if action == "shodan" else L.exploit_items(data)


# ---------------------------------------------------------------- result text
def result_lines(action, data):
    """Display lines for a structured result."""
    if data is None:
        return ["(no result)"]
    out = []
    if action in CURSOR:
        return [t for t, _ in items_of(action, data)]
    if action == "my info":
        out.append("ip        %s" % (data.get("ip") or "--"))
        out.append("gateway   %s" % (data.get("gateway") or "--"))
        dns = data.get("dns") or []
        out.append("dns       %s" % (", ".join(dns) if dns else "--"))
        out.append("")
        ports = data.get("ports") or []
        out.append("listening (%d):" % len(ports))
        for p in ports:
            out.append("  %5d/%-3s  %s" % (p["port"], p["proto"], p.get("proc", "?")))
        if not ports:
            out.append("  none")
    elif action == "dns":
        out.append("name   %s" % data.get("name", "?"))
        if data.get("error"):
            out.append("error  %s" % data["error"])
        for ip in data.get("a") or []:
            out.append("A      %s" % ip)
        for ip in data.get("aaaa") or []:
            out.append("AAAA   %s" % ip)
        if not (data.get("a") or data.get("aaaa")) and not data.get("error"):
            out.append("no addresses found")
    elif action == "whois":
        out.append("domain    %s" % data.get("domain", "?"))
        if data.get("error"):
            out.append("error     %s" % data["error"])
        for k in ("registrar", "created", "expires"):
            if data.get(k):
                out.append("%-9s %s" % (k, data[k]))
        for ns in data.get("ns") or []:
            out.append("ns        %s" % ns)
    elif action == "subs":
        out.append("%s: %d found" % (data.get("domain", "?"), data.get("count", 0)))
        if data.get("error"):
            out.append("error  %s" % data["error"])
        out += data.get("subdomains") or []
    elif action == "trace":
        if not data:
            out.append("no route (tool missing or no reply)")
        for hop in data:
            ms = ("%.1f ms" % hop["ms"]) if hop.get("ms") is not None else "*"
            out.append("%2d  %-20s %s" % (hop["n"], hop["host"][:20], ms))
    return out


# ---------------------------------------------------------------- screens
def draw_menu(app, sel):
    app.title("lookup", right="network")
    rows = [("my info", "this device"),
            ("dns", "name -> IP"),
            ("whois", "domain info"),
            ("trace", "route to host"),
            ("subs", "a domain's subdomains"),
            ("exploits", "published, offline"),
            ("shodan", "exposure, public data")]
    app.list(rows, sel, y=30)
    app.hint("enter run · ? help · esc quit")


def draw_pick(app, cand, psel, loading):
    app.title("shodan", right="pick")
    if loading or cand is None:
        app.text(0, 70, "finding your public ip...", size=14, color=cp0.MID,
                 align="center", width=W)
        app.hint("esc back")
        return
    rows = [(label, (tgt or "type it in")) for label, tgt in cand]
    app.list(rows, psel, y=30)
    app.hint("enter pick · ? help · esc back")


def draw_target(app, action, text, tick):
    app.title(action, right="target")
    app.text(8, 40, "look up what?", size=13, color=cp0.MID)
    caret = "_" if (tick // 4) % 2 == 0 else " "
    app.rect(8, 60, W - 16, 24, color=cp0.DIM)
    app.text(14, 66, (text + caret)[:36], size=15)
    first = L.HELP[action].split(". ")[0].rstrip(".") + "."
    for i, ln in enumerate(textwrap.wrap(first, 44)[:3]):
        app.text(8, 96 + i * 14, ln, size=11, color=cp0.DIM)
    app.hint("type · enter run · esc back")


def draw_result(app, action, data, scroll, busy, cur=0):
    app.title(action, right="working" if busy else "result")
    if busy:
        app.text(0, 80, "looking up...", size=15, color=cp0.MID, align="center", width=W)
        app.hint("esc cancel")
        return
    lines = result_lines(action, data)
    top = 28
    row_h = 14
    per = (H - top - 20) // row_h
    view = lines[scroll:scroll + per]
    y = top
    for i, ln in enumerate(view):
        if action in CURSOR and scroll + i == cur:
            app.text(8, y, (">" + ln)[:46], size=12, color=cp0.ACCENT)
        else:
            app.text(8, y, (" " + ln if action in CURSOR else ln)[:46], size=12)
        y += row_h
    more = len(lines) > scroll + per
    hint = "v raw · ? · esc back"
    if action in CURSOR:
        hint = "enter note · v raw · esc back"
    if scroll or more:
        hint = ("up/dn scroll · " if (scroll or more) else "") + hint
    app.hint(hint)


# ---------------------------------------------------------------- overlays
def help_keys(action, screen):
    if screen == "menu":
        return [("enter", "open the highlighted lookup")]
    if screen == "pick":
        return [("enter", "look up the highlighted address")]
    if screen == "target":
        return [("enter", "run the lookup"), ("del", "delete a character")]
    keys = [("v", "show the raw output"), ("up/down", "scroll")]
    if action in CURSOR:
        keys.insert(0, ("enter", "explain the highlighted row"))
    return keys


def show_help(app, action, screen="menu"):
    app.message(L.HELP.get(action, ABOUT) if action else ABOUT,
                title="%s" % (action or "lookup  about"),
                keys=help_keys(action, screen))


def show_raw(app, action, target):
    app.message(L.raw(action, target) or "(no raw output)", title="raw output")


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("lookup", fps=12)
    screen = "menu"
    sel = 0
    action = None
    target = DEFAULT_TARGET
    data = None
    job = None
    scroll = 0
    cur = 0
    tick = 0
    cand = None
    cand_job = None
    psel = 0

    def start_pick():
        nonlocal cand, cand_job, psel
        cand, psel = None, 0
        cand_job = app.background(L.shodan_candidates)

    while app.running:
        app.esc_quits = (screen == "menu")

        if screen == "result" and job is not None and job.get("done"):
            data = job.get("result")
            job = None
        if screen == "pick" and cand_job is not None and cand_job.get("done"):
            cand = cand_job.get("result") or [("type an address", None)]
            cand_job = None
            psel = min(psel, max(0, len(cand) - 1))

        # The target screen takes typed text, so f/x/z/c stay letters there.
        for k in app.keys(0.08, raw=(screen == "target")):
            n = k.name
            if n in ("?", "help"):
                show_help(app, action if screen != "menu" else None, screen)
                continue
            if n == "v" and screen == "result" and job is None:
                show_raw(app, action, target)
                continue

            if screen == "menu":
                if n in ("down", "x", "j"):
                    sel = min(len(L.ACTIONS) - 1, sel + 1)
                elif n in ("up", "f", "k"):
                    sel = max(0, sel - 1)
                elif n == "enter":
                    action = L.ACTIONS[sel]
                    if action == "shodan":
                        start_pick()
                        screen = L.next_screen("menu", "pick_list")
                    elif action in L.NEEDS_TARGET:
                        target = default_target(action)
                        screen = L.next_screen("menu", "pick_target")
                    else:
                        scroll = 0
                        data = None
                        job = app.background(L.run, action)
                        screen = L.next_screen("menu", "pick_info")
            elif screen == "pick":
                rows = cand or []
                if n in ("esc", "del", "left"):
                    screen = L.next_screen("pick", "back")
                elif rows:
                    if n in ("down", "x", "j"):
                        psel = min(len(rows) - 1, psel + 1)
                    elif n in ("up", "f", "k"):
                        psel = max(0, psel - 1)
                    elif n == "enter":
                        _label, tgt = rows[psel]
                        if tgt is None:                 # "type an address"
                            target = ""
                            screen = L.next_screen("pick", "type")
                        else:
                            target = tgt
                            scroll = cur = 0
                            data = None
                            L.remember_target(target)
                            job = app.background(L.run, "shodan", target)
                            screen = L.next_screen("pick", "run")
            elif screen == "target":
                back = "pick" if action == "shodan" else L.next_screen("target", "back")
                if n in ("esc", "del") and not target:
                    screen = back
                elif n == "esc":
                    screen = back
                elif n == "enter" and L.valid_input(action, target):
                    if action == "subs":        # refuse local names before anything is sent
                        try:
                            L.public_domain(target)
                        except ValueError as e:
                            app.message(str(e), title="check the domain")
                            continue
                    scroll = cur = 0
                    data = None
                    if action == "shodan":
                        L.remember_target(target)
                    job = app.background(L.run, action, target)
                    screen = L.next_screen("target", "run")
                elif n in ("backspace", "del"):
                    target = target[:-1]
                elif k.ch and k.ch.isprintable() and (
                        k.ch != " " or (action == "exploits" and target)):
                    if len(target) < 48:
                        target += k.ch
            elif screen == "result":
                items = items_of(action, data) if action in CURSOR and data else []
                if n in ("esc", "del", "left"):
                    screen = L.next_screen("result", "back")
                    scroll = cur = 0
                elif items:
                    # shodan: a cursor over the rows; enter explains a port or CVE
                    per = (H - 28 - 20) // 14
                    if n in ("down", "x", "j"):
                        cur = min(len(items) - 1, cur + 1)
                    elif n in ("up", "f", "k"):
                        cur = max(0, cur - 1)
                    elif n == "enter" and job is None and items[cur][1]:
                        app.message(items[cur][1], title=action + "  note")
                    scroll = min(max(scroll, cur - per + 1), cur)
                elif n in ("down", "x", "j"):
                    scroll += 1
                elif n in ("up", "f", "k"):
                    scroll = max(0, scroll - 1)

        if not app.running:
            break

        if screen == "result" and data is not None:
            maxrows = max(0, len(result_lines(action, data)) - 1)
            scroll = min(scroll, maxrows)
        tick += 1

        app.clear()
        if screen == "menu":
            draw_menu(app, sel)
        elif screen == "pick":
            draw_pick(app, cand, psel, cand_job is not None)
        elif screen == "target":
            draw_target(app, action, target, tick)
        elif screen == "result":
            draw_result(app, action, data, scroll, job is not None, cur)
        app.show()


if __name__ == "__main__":
    main()
