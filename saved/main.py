#!/usr/bin/env python3
"""loot: browse everything your other apps saved, in one place.

Read-only. It lists saved results (captures, logs, hashes, baselines, scan
output), shows the text ones, and says which tool opens the rest. It never runs
a tool and never sends anything. The security apps save into ~/.local/share/<app>/
and loot reads only the app names listed in LOOT_APPS (loot.py), so unrelated
app data stays out.

  idle     counts per app, total size, "space to browse"
  list     every item grouped by app, newest first; Tab filters to one app
  detail   one item's size, time and a preview; enter reads the whole file
  ? help   what loot is, and that nothing here is sent anywhere
  d        delete the picked file, after a confirm (never in preview)

Headless or in cp0-preview a built-in sample set renders every screen and
nothing on disk is read or removed. Set CP0_LOOT_EMPTY=1 to see the empty state.

    tools/cp0-preview apps/loot "space wait:1 tab enter ? esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import loot as L

W, H = cp0.W, cp0.H

ABOUT = (
    "loot is one place to browse what your other apps saved: captures, logs, "
    "hash files, baselines and scan results. You don't have to dig through "
    "folders.\n\n"
    "It only reads. It never runs a tool, never scans, and nothing here is "
    "sent anywhere. Everything stays on this device.\n\n"
    "The security apps save into ~/.local/share/<app>/ and loot finds those "
    "folders by itself. Captures from the handshake app are found in "
    "~/apps/handshake/data/.\n\n"
    "Captures can't be shown on this screen, so loot tells you which tool "
    "opens them. Deleting asks first; use it to clear something you're done "
    "with.\n\n"
    "Ethics: loot only holds what you gathered from your own devices and "
    "networks. Keep it that way, and delete what you don't need."
)

KEYS = {
    "idle": [("space", "open the list")],
    "list": [("enter", "open the picked item"), ("tab", "filter to one app"),
             ("d", "delete the picked file (asks first)"), ("up/down", "pick an item")],
    "detail": [("enter", "read a text file in full"),
               ("d", "delete the file (asks first)")],
}


# ---------------------------------------------------------------- screens
def draw_empty(app):
    app.title("saved", right="empty")
    app.text(0, 44, "nothing saved yet", size=17, bold=True, align="center", width=W)
    for i, ln in enumerate(("Security apps drop their results into",
                            "~/.local/share/<app>/",
                            "and they will show up here.")):
        app.text(0, 72 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
    app.hint("? help · esc quit")


def draw_idle(app, items):
    rows, n, total = L.summarize(items)
    app.title("saved", right="%d saved" % n)
    app.text(0, 26, "%d items · %s" % (n, L.human_size(total)), size=14, bold=True,
             align="center", width=W)
    y = 50
    for a, c, s in rows[:5]:
        app.text(24, y, a[:14], size=12)
        app.text(24, y, "%d · %s" % (c, L.human_size(s)), size=12, color=cp0.MID,
                 align="right", width=W - 48)
        y += 15
    if len(rows) > 5:
        app.text(24, y, "+%d more apps" % (len(rows) - 5), size=11, color=cp0.DIM)
    app.text(0, H - 38, "space to browse", size=12, align="center", width=W)
    app.hint("space browse · ? help · esc quit")


def draw_list(app, items, shown, sel, flt):
    app.title("saved" + ((" · " + flt[:12]) if flt else ""),
              right="%d/%d" % (min(sel + 1, len(shown)), len(shown)))
    rows = []
    for i in shown:
        left = i["name"][:26] if flt else ("%s/%s" % (i["app"][:6], i["name"]))[:25]
        rows.append((left, "%s %s" % (i["type"], L.human_size(i["size"]))))
    app.list(rows, sel, y=30, size=13)
    app.hint("enter open · tab app · d del · ? · esc")


def draw_detail(app, it):
    app.title(it["app"][:16], right=it["type"])
    app.text(8, 26, it["name"][:34], size=13, bold=True)
    app.text(8, 43, "%s · %s" % (L.human_size(it["size"]), L.human_time(it["mtime"])),
             size=11, color=cp0.MID)
    app.line(8, 59, W - 8, 59, cp0.DIM)
    if it["text"]:
        lines = L.preview_lines(it, n=5, width=40)
        for i, ln in enumerate(lines or ["(empty)"]):
            app.text(8, 66 + i * 14, ln, size=11,
                     color=cp0.WHITE if lines else cp0.DIM)
        app.hint("enter read all · d del · ? · esc back")
    else:
        app.text(8, 70, "can't be shown here", size=13)
        for i, ln in enumerate(app.wrap(L.note_for(it), width=W - 16, size=11)[:3]):
            app.text(8, 90 + i * 14, ln, size=11, color=cp0.MID)
        app.hint("d del · ? help · esc back")


# ---------------------------------------------------------------- actions
def confirm_delete(app, it):
    """Sample mode only explains itself. Real mode asks first, then deletes."""
    if it.get("sample") or L.FAKE:
        app.message("Preview mode: nothing is deleted. On the device, d asks "
                    "first, then removes the one file you picked.",
                    title="delete")
        return False
    pick = app.menu(["no, keep it", "yes, delete it"],
                    title=("rm " + it["name"])[:22], hint="enter pick · esc cancel")
    if pick != 1:
        return False
    ok, msg = L.delete_item(it)
    app.message(msg, title="delete")
    return ok


def main():
    app = cp0.App("saved", fps=12)
    items = L.load()
    screen = "idle"
    flt = None
    sel = 0

    def shown():
        return L.filter_items(items, flt)

    def delete(it):
        nonlocal items, sel, flt, screen
        if confirm_delete(app, it):
            items = L.load()
            if flt and flt not in L.apps_of(items):
                flt = None
            sel = max(0, min(sel, len(shown()) - 1))
            screen = "list" if items else "idle"

    while app.running:
        app.esc_quits = (screen == "idle")

        for k in app.keys(0.08):
            n = k.name
            if n in ("?", "help"):
                app.message(ABOUT, title="loot  about", keys=KEYS.get(screen))
                continue
            lst = shown()
            if screen == "idle":
                if n == "space" and items:
                    screen = L.next_screen("idle", "browse")
            elif screen == "list":
                if n in ("down", "j") and lst:
                    sel = min(len(lst) - 1, sel + 1)
                elif n in ("up", "k"):
                    sel = max(0, sel - 1)
                elif n == "tab" and items:
                    flt = L.next_filter(items, flt)
                    sel = 0
                elif n == "enter" and lst:
                    screen = L.next_screen("list", "open")
                elif n == "d" and lst:
                    delete(lst[sel])
                elif n in ("esc", "del"):
                    flt, sel = None, 0
                    screen = L.next_screen("list", "back")
            elif screen == "detail":
                it = lst[sel] if lst else None
                if n == "enter" and it and it["text"]:
                    app.message(L.read_text(it) or "(empty)", title=it["name"][:24])
                elif n == "d" and it:
                    delete(it)
                elif n in ("esc", "del", "left"):
                    screen = L.next_screen("detail", "back")

        if not app.running:
            break

        app.clear()
        lst = shown()
        sel = max(0, min(sel, len(lst) - 1))
        if not items:
            draw_empty(app)
        elif screen == "idle":
            draw_idle(app, items)
        elif screen == "list":
            draw_list(app, items, lst, sel, flt)
        elif screen == "detail" and lst:
            draw_detail(app, lst[sel])
        app.show()


if __name__ == "__main__":
    main()
