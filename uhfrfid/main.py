#!/usr/bin/env python3
"""uhfrfid: a UHF RFID tool for the MTools UHF Expansion cap (the UCM601 module,
EPC Gen2 / ISO 18000-6C). Reader + pentest/redteam toolkit + shop-inventory
utility, in the cp0 house style. Modes:

  inventory  radar (RSSI as distance) + a selectable table of unique EPCs with
             read counts and last RSSI. Space scans, Tab switches view.
  detail     select a tag -> read its EPC / TID / User memory banks (TID is the
             clone-resistance check), set it as the hunt/filter target, or (in
             advanced mode) clone its EPC, lock a bank, or kill it.
  hunt       proximity finder: lock onto one EPC and home in on it with a big
             RSSI meter and a geiger-style click rate that rises as you close in.
  menu (m)   advanced mode, EPC-prefix filter, RF power, CSV export, session
             stats, about.

All hardware I/O (the A0 command protocol, ported from MTools' own drivers) is in
backend.py behind one reader class with a FAKE fallback, so every screen previews
off-device. Writes / lock / kill are gated behind advanced mode AND an on-screen
confirmation; kill also needs a typed confirmation (it is irreversible and its
opcode is unverified -- see backend.py).

Preview (no device):
    tools/cp0-preview apps/uhf wait:1 space wait:3 tab wait:1 enter wait:1 r wait:2 esc esc
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # find backend.py

import cp0
import cp0widgets as w
import backend
from backend import BANK_EPC, BANK_TID, BANK_USER

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

ABOUT = (
    "uhfrfid reads passive UHF RFID tags (EPC Gen2 / ISO 18000-6C, the 860-960 MHz "
    "labels on pallets, retail, library and asset tags) through the MTools UHF "
    "Expansion cap.\n\n"
    "inventory: each tag answers with its 96-bit EPC and an RSSI. "
    "The radar plots tags by signal (nearer = stronger); the table lists unique "
    "EPCs with read counts.\n\n"
    "detail: read a tag's EPC / TID / User memory. The TID is factory-locked and "
    "unique, so a clone with a matching EPC but a different TID is detectable.\n\n"
    "hunt: lock onto one tag and physically find it -- the meter fills and the "
    "clicks speed up as you get closer.\n\n"
    "advanced mode unlocks writing (clone an EPC), locking a bank, and killing a "
    "tag. These change or destroy tags and always confirm first.\n\n"
    "ethics: read, write or kill only tags and systems you own or are authorised "
    "to test, and use only the frequencies and power your region permits.\n\n"
    "the defender's side: a tag's TID is factory-locked and unique, so a cloned "
    "EPC on a different chip is detectable. A system that checks the TID, not "
    "just the EPC, resists the clone this app can make.")


KEYS = {
    "inventory": [("space", "start or stop scanning"),
                  ("tab", "switch radar and table"),
                  ("up/down", "move the cursor (table)"),
                  ("enter", "open the tag (table)"),
                  ("m", "menu"),
                  ("del", "clear the tag list")],
    "detail": [("r", "read EPC, TID and user memory"),
               ("h", "hunt this tag"),
               ("t", "track only this EPC"),
               ("w", "clone the EPC (advanced mode)"),
               ("l", "lock a bank (advanced mode)"),
               ("k", "kill the tag (advanced mode)")],
}


def show_help(app, screen):
    old, app.esc_quits = app.esc_quits, False
    try:
        app.message(ABOUT, title="uhfrfid", keys=KEYS[screen])
    finally:
        app.esc_quits = old


# ---------------------------------------------------------------- helpers
def compact_epc(app, epc, max_w, size=11):
    if app.text_width(epc, size) <= max_w:
        return epc
    cw = max(1, app.text_width("0", size))
    avail = (max_w - app.text_width("..", size)) // cw
    if avail <= 2:
        return epc[:2] + ".."
    head = (avail + 1) // 2
    return epc[:head] + ".." + epc[len(epc) - (avail - head):]


def toast(app, msg, secs=0.9):
    app.clear()
    app.title("uhfrfid")
    app.text(0, 78, msg, size=14, align="center", width=cp0.W)
    app.show()
    end = time.time() + secs
    while app.running and time.time() < end:
        app.keys(0.1)


def confirm(app, question, lines, danger=False, phrase=None):
    """A yes/no gate for state-changing actions. With `phrase`, the user must
    type it exactly (irreversible ops). Returns True to proceed."""
    if phrase:
        typed = app.input("type %s to confirm" % phrase, default="")
        return typed == phrase
    app.esc_quits = False
    try:
        while app.running:
            app.clear()
            app.title("confirm", right="DANGER" if danger else "")
            app.text(0, 32, question, size=15, bold=True, align="center", width=cp0.W,
                     color=cp0.BAD if danger else cp0.WHITE)
            y = 60
            for ln in lines:
                app.text(0, y, ln, size=12, color=cp0.MID, align="center", width=cp0.W)
                y += 17
            app.hint("enter yes  esc no")
            app.show()
            for k in app.keys(0.3):
                if k.name == "enter":
                    return True
                if k.name in ("esc", "del"):
                    return False
    finally:
        app.esc_quits = True
    return False


# ---------------------------------------------------------------- inventory views
def draw_radar(app, rdr, table, sweep, rate):
    points = [{"strength": backend.rssi_strength(t["rssi"]),
               "bearing": backend.epc_bearing(t["epc"]), "filled": True}
              for t in table.rows()]
    w.radar(app, points, cx=72, cy=96, r=50, sweep=sweep if rdr.scanning else None)
    w.big_number(app, 158, 54, str(table.unique()), label="unique tags")
    app.text(158, 104, "reads %d" % table.total_reads, size=11, color=cp0.MID)
    app.text(158, 120, "%d/s  +%d new" % (rate, table.new_since()), size=11, color=cp0.DIM)


def draw_table(app, table, sel):
    rows = []
    for t in table.rows():
        rssi = "--" if t["rssi"] is None else ("%d" % t["rssi"])
        rows.append((compact_epc(app, t["epc"], 150), "x%d  %s" % (t["count"], rssi)))
    if not rows:
        app.text(0, 80, "no tags yet  -  space to scan", size=13, color=cp0.MID,
                 align="center", width=cp0.W)
        return
    app.list(rows, min(sel, len(rows) - 1), y=44, row_h=18)


# ---------------------------------------------------------------- hunt (proximity)
def screen_hunt(app, rdr, epc):
    """Lock onto one EPC and home in: a big RSSI meter + a geiger click rate that
    rises as you close in. Sets the hw EPC filter so only the target answers."""
    rdr.select(epc)
    rdr.start()
    smooth = None
    last_hit = 0.0
    last_beep = 0.0
    app.esc_quits = False
    try:
        while app.running:
            for k in app.keys(0.05):
                if k.name in ("esc", "del"):
                    return
            now = time.time()
            for e, rssi in rdr.drain():
                if e == epc and rssi is not None:
                    smooth = rssi if smooth is None else smooth * 0.6 + rssi * 0.4
                    last_hit = now
            live = smooth is not None and (now - last_hit) < 1.5
            prox = backend.rssi_strength(smooth) if smooth is not None else 0.0
            if live:                                    # geiger: faster + higher when near
                interval = 0.8 - 0.74 * prox
                if now - last_beep >= interval:
                    last_beep = now
                    cp0.tone(int(600 + 1900 * prox), 14)
            app.clear()
            app.title("hunt", right=rdr.status)
            app.text(0, 27, compact_epc(app, epc, cp0.W - 16, 12), size=12,
                     color=cp0.MID, align="center", width=cp0.W)
            if live:
                app.text(0, 46, "%d" % round(smooth), size=40, bold=True,
                         align="center", width=cp0.W)
                app.text(0, 92, "dBm", size=12, color=cp0.MID, align="center", width=cp0.W)
                hot = "hotter" if prox > 0.66 else ("warmer" if prox > 0.33 else "cold")
                app.text(0, 108, "%s  %d%%" % (hot, int(prox * 100)), size=12,
                         color=cp0.ACCENT if prox > 0.66 else cp0.MID,
                         align="center", width=cp0.W)
                w.meter(app, 24, 128, cp0.W - 48, prox)
            else:
                app.text(0, 70, "no signal", size=16, color=cp0.MID,
                         align="center", width=cp0.W)
                app.text(0, 96, "sweep the antenna to find the tag", size=11,
                         color=cp0.DIM, align="center", width=cp0.W)
            app.hint("esc stop hunt")
            app.show()
    finally:
        rdr.stop()
        rdr.clear_filter()


# ---------------------------------------------------------------- tag detail
BANK_READS = [("EPC", BANK_EPC, 8), ("TID", BANK_TID, 6), ("User", BANK_USER, 4)]


def read_banks(app, rdr, epc):
    """Read EPC / TID / User and return {name: hex-or-'err: ...'}."""
    out = {}
    rdr.select(epc)
    for name, bank, words in BANK_READS:
        app.busy("reading %s..." % name)
        r = rdr.read_bank(bank, word_count=words, epc=epc)
        out[name] = r["data"] if r.get("ok") else ("err: " + r.get("err", "?"))
    return out


def clone_flow(app, rdr, rec):
    new = app.input("write EPC (hex, whole words)", default=rec["epc"])
    if not new:
        return "cancelled"
    new = new.strip().upper()
    if not backend.valid_epc(new) or len(new) % 4:
        return "invalid EPC"
    if not confirm(app, "write this EPC?", ["onto the tag in the field:", new,
                   "this overwrites the tag's EPC.", "authorized tags only."], danger=True):
        return "cancelled"
    st = rdr.write_epc(new, old_epc=rec["epc"])
    return "ok" if st == 0x10 else "fail: " + backend.tag_error(st)


def lock_flow(app, rdr, rec):
    if not confirm(app, "lock the EPC bank?", ["uid " + compact_epc(app, rec["epc"], 200),
                   "locks EPC against rewrite.", "needs the tag access key.",
                   "authorized tags only."], danger=True):
        return "cancelled"
    st = rdr.lock_bank(BANK_EPC, lock=True, epc=rec["epc"])
    return "ok" if st == 0x10 else "fail: " + backend.tag_error(st)


def kill_flow(app, rdr, rec):
    if not confirm(app, "KILL this tag?", ["uid " + compact_epc(app, rec["epc"], 200),
                   "PERMANENT: the tag dies forever.", "opcode is UNVERIFIED on this cap.",
                   "authorized tags only."], danger=True):
        return "cancelled"
    if not confirm(app, "", [], phrase="KILL"):
        return "cancelled"
    st = rdr.kill(backend.ZERO_KEY, epc=rec["epc"])
    return "killed" if st == 0x10 else "fail: " + backend.tag_error(st)


def screen_detail(app, rdr, rec, state):
    epc = rec["epc"]
    banks = {}
    msg = ""
    app.esc_quits = False
    try:
        while app.running:
            app.clear()
            app.title("tag", right="ADV" if state["advanced"] else rdr.status)
            app.text(8, 28, "epc", size=11, color=cp0.DIM)
            for i, ln in enumerate(app.wrap(epc, width=cp0.W - 54, size=13)[:2]):
                app.text(44, 27 + i * 15, ln, size=13, bold=True)
            y = 60
            app.text(8, y, "reads %d   rssi %s" % (
                rec["count"], "--" if rec["rssi"] is None else rec["rssi"]),
                size=11, color=cp0.MID)
            y = 76
            if banks:
                for name, _, _ in BANK_READS:
                    val = banks.get(name, "")
                    app.text(8, y, name, size=11, color=cp0.DIM)
                    app.text(44, y, compact_epc(app, val, cp0.W - 54, 11), size=11,
                             color=cp0.WHITE if not val.startswith("err") else cp0.BAD)
                    y += 14
                tid = banks.get("TID", "")
                if tid and not tid.startswith("err"):
                    app.text(8, y, "TID present -> clone-resistant", size=10, color=cp0.DIM)
            else:
                app.text(8, y, "r reads EPC / TID / User banks", size=11, color=cp0.MID)
            if msg:
                app.text(0, 138, msg, size=11, color=cp0.ACCENT, align="center", width=cp0.W)
            if state["advanced"]:
                app.hint("r read h hunt t trgt w clone l lock k kill")
            else:
                app.hint("r read  h hunt  t target  esc back")
            app.show()
            for k in app.keys(0.3):
                if k.name == "r":
                    banks = read_banks(app, rdr, epc)
                    app.esc_quits = False
                    msg = ""
                elif k.name == "h":
                    screen_hunt(app, rdr, epc)
                    app.esc_quits = False
                elif k.name == "t":
                    state["prefix"] = epc
                    msg = "tracking this EPC"
                elif k.name == "w" and state["advanced"]:
                    msg = clone_flow(app, rdr, rec)
                    app.esc_quits = False
                elif k.name == "l" and state["advanced"]:
                    msg = lock_flow(app, rdr, rec)
                    app.esc_quits = False
                elif k.name == "k" and state["advanced"]:
                    msg = kill_flow(app, rdr, rec)
                    app.esc_quits = False
                elif k.name in ("?", "help"):
                    show_help(app, "detail")
                    app.esc_quits = False
                elif k.name in ("esc", "del"):
                    return
    finally:
        app.esc_quits = True
        rdr.clear_filter()


# ---------------------------------------------------------------- menu / tools
def export_csv(app, table):
    if table.unique() == 0:
        toast(app, "no tags to export")
        return
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        path = os.path.join(DATA_DIR, "inventory_%d.csv" % int(time.time()))
        with open(path, "w") as f:
            f.write(table.csv())
        toast(app, "%d tags -> data/%s" % (table.unique(), os.path.basename(path)), 1.4)
    except OSError as e:
        toast(app, "export failed: %s" % e, 1.4)


def stats_screen(app, table):
    app.esc_quits = False
    try:
        app.message("session inventory\n\n"
                    "unique tags: %d\n"
                    "total reads: %d\n"
                    "new since mark: %d\n\n"
                    "menu > mark resets 'new since'." % (
                        table.unique(), table.total_reads, table.new_since()),
                    title="stats")
    finally:
        app.esc_quits = True


def power_menu(app, rdr):
    opts = [26, 20, 15, 10, 5]
    i = app.menu(["%d dBm" % p for p in opts], title="rf power")
    if i is not None:
        ok = rdr.set_power(opts[i])
        toast(app, "power %d dBm %s" % (opts[i], "set" if ok else "(no ack)"))


def filter_menu(app, state):
    pfx = app.input("track only EPCs starting with (hex)", default=state["prefix"])
    if pfx is not None:
        state["prefix"] = pfx.strip().upper()
        toast(app, "filter: " + (state["prefix"] or "off"))


def tools_menu(app, rdr, table, state):
    pfx = state["prefix"]
    pfx_lbl = (pfx[:12] + "..") if len(pfx) > 14 else (pfx or "off")
    items = [
        "advanced mode: " + ("ON" if state["advanced"] else "off"),
        "epc filter: " + pfx_lbl,
        "rf power",
        "export csv",
        "mark (reset new-since)",
        "session stats",
        "about",
    ]
    i = app.menu(items, title="uhfrfid menu")
    if i == 0:
        state["advanced"] = not state["advanced"]
        toast(app, "advanced mode " + ("ON" if state["advanced"] else "off"))
    elif i == 1:
        filter_menu(app, state)
    elif i == 2:
        power_menu(app, rdr)
    elif i == 3:
        export_csv(app, table)
    elif i == 4:
        table.mark()
        toast(app, "marked")
    elif i == 5:
        stats_screen(app, table)
    elif i == 6:
        show_help(app, "inventory")
        app.esc_quits = True


# ---------------------------------------------------------------- home
def main():
    app = cp0.App("uhfrfid", fps=10)
    rdr = backend.UhfReader()
    rdr.open()
    table = backend.TagTable()
    state = {"advanced": False, "prefix": ""}
    view = "radar"
    sel = 0
    sweep = 0
    rate = 0
    need_draw = True
    win_start, win_reads = time.time(), 0
    try:
        while app.running:
            for k in app.keys(0.1):
                if k.name == "space":
                    rdr.toggle()
                    need_draw = True
                elif k.name == "tab":
                    view = "table" if view == "radar" else "radar"
                    need_draw = True
                elif k.name == "down":
                    sel = min(max(0, table.unique() - 1), sel + 1)
                    need_draw = True
                elif k.name == "up":
                    sel = max(0, sel - 1)
                    need_draw = True
                elif k.name == "enter" and view == "table" and table.unique():
                    screen_detail(app, rdr, table.rows()[min(sel, table.unique() - 1)], state)
                    need_draw = True
                elif k.name == "m":
                    tools_menu(app, rdr, table, state)
                    need_draw = True
                elif k.name in ("?", "help"):
                    show_help(app, "inventory")
                    need_draw = True
                elif k.name == "del":
                    table.clear()
                    sel = 0
                    win_reads = 0
                    need_draw = True

            for epc, rssi in rdr.drain():
                if state["prefix"] and not epc.startswith(state["prefix"]):
                    continue
                if table.update(epc, rssi):
                    cp0.tone(2200, 25)                 # chirp on a new unique tag
                need_draw = True

            now = time.time()
            if now - win_start >= 1.0:
                rate = int((table.total_reads - win_reads) / (now - win_start))
                win_reads = table.total_reads
                win_start = now
                if rdr.scanning:
                    need_draw = True
            if rdr.scanning and view == "radar":
                sweep = (sweep + 12) % 360
                need_draw = True

            if need_draw:
                need_draw = False
                app.clear()
                right = "ADV" if state["advanced"] else rdr.status
                app.title("uhfrfid", right=right)
                w.chips(app, [("scan", rdr.scanning),
                              ("module", rdr.connected and not rdr.fake),
                              ("fake", rdr.fake),
                              ("filter", bool(state["prefix"]))])
                if view == "radar":
                    draw_radar(app, rdr, table, sweep, rate)
                    app.hint("space scan  tab table  m menu  del clear")
                else:
                    draw_table(app, table, sel)
                    app.hint("f/x pick  enter open  tab radar  m menu")
                app.show()
    finally:
        rdr.close()


if __name__ == "__main__":
    main()
