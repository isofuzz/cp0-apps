#!/usr/bin/env python3
"""todo: your Vikunja tasks on the CardputerZero, to read and tick off.

One compact line per task: a checkbox, the title and a small tag on the right
(when it's due, or its first label). The selected task opens up to show the
whole title and its details. The list opens on what's due now (overdue and
today), then every project. Tab switches to the dated view (overdue, today,
this week, later); p picks a single project.

Ticking a task (enter or space) checks the box and strikes the title. For a
few seconds it can be taken back (u, or enter again); then the row folds away
and the change syncs in the background. n adds a task.

Every write is noted in a local queue on disk before it is sent, so ticks and
new tasks made offline (or just as the app closes) sync on the next launch or
refresh. The list opens instantly from the last copy and refreshes behind it.

vikunja.py holds the network code, the token and the queue; this file only
draws. Set TODO_URL in ~/.config/cp0/settings and put an API token in
~/.config/cp0/tokens/vikunja-token. Without them the app shows a setup screen.

Speed: FreeType costs ~12 ms a string on the Zero, so rendered strings are
kept (Ink) and only the rows on screen are laid out. The old version wrapped
all ~200 titles every frame: 4 s a key press, ~50 s for one tick animation.

Preview without a device or server (sample tasks):
    tools/cp0-preview apps/todo
    tools/cp0-preview apps/todo "wait:1 down enter wait:1 u wait:1 tab wait:1 esc esc"
    CP0_OFFLINE=1    tools/cp0-preview apps/todo "wait:1 enter wait:5 n text:milk enter wait:1 esc"
    CP0_OFFLINE=1 CP0_DEMO_STALE=1 tools/cp0-preview apps/todo     (offline, saved copy)
    CP0_DEMO_SETUP=1 / CP0_DEMO_EMPTY=1 / CP0_DEMO_ERROR=1 tools/cp0-preview apps/todo
Selftest for the queue and the API body: python3 todo/cli.py selftest
"""
import datetime
import os
import queue
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import vikunja as vk
from PIL import Image, ImageDraw

W, H = cp0.W, cp0.H
WHITE, MID, DIM, BLACK, ACCENT = cp0.WHITE, cp0.MID, cp0.DIM, cp0.BLACK, cp0.ACCENT
INK = (70, 70, 70)                 # quiet text on the white selection bar

Y0, Y1 = 27, H - 17                # content band: below the title, above the hint
ROW, HEAD = 16, 13                 # task row / section header heights
SZ, SMALL = 13, 11                 # title / tag point sizes
LH = 15                            # line height of a wrapped title
BOX_X, BOX = 10, 9                 # checkbox
TX = 25                            # title x
RIGHT = W - 10                     # tags end here (the scrollbar is at W-3)
UNDO_S = 4.0                       # seconds a tick can be taken back
CHECK_S, FOLD_S = 0.16, 0.18       # tick and fold animation lengths
VIEW_PATH = os.path.expanduser("~/.config/cp0/todo-view.json")

KEYS = [("enter/space", "tick it off (again: take it back)"),
        ("u", "undo the last tick"), ("tab", "all / due / project view"),
        ("n", "new task"), ("p", "pick a project"), ("up/down", "move"),
        ("left/right", "page"), ("r", "sync now, retry failed adds"), ("esc", "back to all, then quit")]


# ---------------------------------------------------------------- worker
class Worker:
    """One background thread. Network calls run one at a time, in order, so
    the screen never waits on the server and the queue has a single sender."""

    def __init__(self):
        self.jobs, self.out, self.n = queue.Queue(), queue.Queue(), 0
        self.tags = []
        threading.Thread(target=self._run, daemon=True).start()

    def put(self, tag, fn, *args):
        if tag == "sync" and "sync" in self.tags:      # one pending sync covers all
            return
        self.n += 1
        self.tags.append(tag)
        self.jobs.put((tag, fn, args))

    def _run(self):
        while True:
            tag, fn, args = self.jobs.get()
            try:
                res, err = fn(*args), None
            except Exception as e:  # noqa: BLE001
                res, err = None, e
            self.out.put((tag, res, err))

    def results(self):
        got = []
        while True:
            try:
                got.append(self.out.get_nowait())
            except queue.Empty:
                break
        for tag, _r, _e in got:
            self.n -= 1
            if tag in self.tags:
                self.tags.remove(tag)
        return got

    def busy(self, tag=None):
        return (tag in self.tags) if tag else self.n > 0


# ---------------------------------------------------------------- dates and tags
def _date(s):
    try:
        return datetime.date.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def due_days(t, today):
    d = _date(t.get("due"))
    return (d - today).days if d else None


def tag_for(t, today):
    """The small tag at the right of a row: (text, colour)."""
    if t.get("failed"):
        return "failed", ACCENT
    if t.get("pending"):
        return "to sync", DIM
    n = due_days(t, today)
    if n is not None:
        d = _date(t["due"])
        if n < 0:
            return "%dd late" % -n, ACCENT
        if n == 0:
            return "today", WHITE
        if n == 1:
            return "tmrw", MID
        if n < 7:
            return d.strftime("%a").lower(), MID
        if n < 300:
            return d.strftime("%b %-d").lower(), MID
        return d.strftime("%Y-%m"), MID
    labs = t.get("labels") or []
    if labs:
        lab = labs[0] if len(labs[0]) <= 8 else labs[0][:7] + "…"
        return "@" + lab, DIM
    return "", DIM


def meta_for(t, today, show_project=True):
    """The detail line under the selected task."""
    parts = []
    if show_project and t.get("project"):
        parts.append(t["project"].lower())
    n = due_days(t, today)
    if n is not None:
        d = _date(t["due"])
        if n < -1:
            parts.append("%d days overdue" % -n)
        elif n == -1:
            parts.append("due yesterday")
        elif n == 0:
            parts.append("due today")
        elif n == 1:
            parts.append("due tomorrow")
        else:
            parts.append("due " + d.strftime("%a %b %-d").lower())
    if t.get("repeat"):
        parts.append("repeats")
    for lab in (t.get("labels") or [])[:2]:
        parts.append("@" + lab)
    if t.get("note"):
        parts.append("has a note")
    if t.get("failed"):
        parts.append(t["failed"] + ": r retries, tick discards")
    elif t.get("pending"):
        parts.append("waiting to sync")
    return " · ".join(parts)


class Ink:
    """The app, with text drawing cached. FreeType costs about 10 ms a string on
    the Zero and a frame redraws the same few dozen strings, so each string is
    rendered once into a mask and pasted after that. Widths and cut-to-fit
    titles are cached too. Everything else goes straight to the cp0.App.
    Headless runs draw through cp0 as usual, so its layout checks still apply."""

    def __init__(self, app):
        self.app, self._m, self._w, self._fit = app, {}, {}, {}

    def __getattr__(self, name):
        return getattr(self.app, name)

    def text_width(self, s, size=15, bold=False):
        k = (s, size, bold)
        v = self._w.get(k)
        if v is None:
            if len(self._w) > 4000:
                self._w.clear()
            v = self._w[k] = self.app.text_width(s, size, bold)
        return v

    def text(self, x, y, s, size=15, color=WHITE, bold=False, align="left", width=None):
        s = str(s)
        if cp0.HEADLESS:
            return self.app.text(x, y, s, size=size, color=color, bold=bold, align=align, width=width)
        w = self.text_width(s, size, bold)
        if align != "left":
            box = width if width is not None else W - x
            x = x + (box - w) // 2 if align == "center" else x + box - w
        self.app.img.paste(color, (int(x), int(y)), self.mask(s, size, bold))
        self.app._texts.append((int(x), int(y), s))
        return w

    def mask(self, s, size=15, bold=False):
        k = (s, size, bold)
        m = self._m.get(k)
        if m is None:
            if len(self._m) > 400:
                self._m.clear()
            f = self.app.font(size, bold)
            b = f.getbbox(s)
            m = Image.new("L", (max(1, b[2]), max(1, b[3])), 0)
            ImageDraw.Draw(m).text((0, 0), s, font=f, fill=255)
            self._m[k] = m
        return m

    def warm(self, s, size=15, bold=False):
        """Render s ahead of time (when idle). True if that took any work."""
        if cp0.HEADLESS or (s, size, bold) in self._m:
            return False
        self.mask(s, size, bold)
        return True

    def hint(self, s):
        self.text(8, H - 16, s, size=11, color=DIM)

    def fit(self, s, w, size=SZ):
        k = (s, w, size)
        v = self._fit.get(k)
        if v is None:
            if len(self._fit) > 2000:
                self._fit.clear()
            v = self._fit[k] = fit(self, s, w, size)
        return v


def fit(app, s, w, size=SZ):
    """s cut to w pixels with an ellipsis (binary search: titles can be long)."""
    if app.text_width(s, size) <= w:
        return s
    lo, hi = 0, len(s)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if app.text_width(s[:mid].rstrip() + "…", size) <= w:
            lo = mid
        else:
            hi = mid - 1
    return s[:lo].rstrip() + "…"


def ease(x):
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


# ---------------------------------------------------------------- the app
class Todo:
    def __init__(self, app):
        self.app = app
        self.ink = Ink(app)
        self.w = Worker()
        self.data = vk.cached()                      # instant, from disk
        self.view = self._load_view()                # "all" | "due" | "p:<id>"
        self.sel, self.sel_id, self.top = 0, None, 0
        self.staged = {}                             # id -> undo deadline (ticked, not sent)
        self.fx = {}                                 # id -> (kind, start): check / fold
        self.gone = set()                            # ticked and sent this session
        self.flash, self.flash_until = "", 0.0
        self.rows, self.tix, self.dirty = [], [], True
        self._wraps = {}
        self.unsaved = ""                            # a title that failed to save
        self.refresh()

    # ---- state
    def _load_view(self):
        v = vk._load_json(VIEW_PATH, {}).get("view", "all") if os.path.exists(VIEW_PATH) else "all"
        return v if isinstance(v, str) and (v in ("all", "due") or v.startswith("p:")) else "all"

    def _save_view(self):
        if cp0.HEADLESS:
            return
        try:
            vk._save_json(VIEW_PATH, {"view": self.view})
        except OSError:
            pass                                     # only the last view is lost

    def say(self, s, secs=2.5):
        self.flash, self.flash_until = s, time.time() + secs

    def refresh(self, retry_failed=False):
        self.w.put("fetch", vk.fetch, retry_failed)

    def tasks(self):
        if not self.data:
            return []
        return [t for _p, items in self.data["groups"] for t in items
                if t["id"] not in self.gone]

    def projects(self):
        return (self.data or {}).get("projects") or {}

    # ---- rows
    def build(self):
        """Rows for the current view: ("head", text, count) and ("task", t)."""
        today = datetime.date.today()
        tasks = self.tasks()
        rows = []

        def section(name, items):
            if items:
                rows.append(("head", name, len(items)))
                rows.extend(("task", t) for t in items)

        if self.view == "due":
            dated = vk._sort_tasks([t for t in tasks if t.get("due")])
            cut = [(-10 ** 6, "overdue"), (0, "today"), (1, "this week"), (7, "later")]
            for i, (lo, name) in enumerate(cut):
                hi = cut[i + 1][0] if i + 1 < len(cut) else 10 ** 6
                section(name, [t for t in dated if lo <= due_days(t, today) < hi])
        elif self.view.startswith("p:"):
            pid = int(self.view[2:])
            rows.extend(("task", t) for t in vk._sort_tasks(
                [t for t in tasks if t["project_id"] == pid]))
        else:
            now = [t for t in tasks if t.get("due") and due_days(t, today) <= 0]
            section("due now", vk._sort_tasks(now))
            ids = {t["id"] for t in now}
            for proj, items in vk._group([t for t in tasks if t["id"] not in ids]):
                section(proj.lower(), items)
        self.rows = rows
        self.tix = [i for i, r in enumerate(rows) if r[0] == "task"]
        # keep the selection on the same task when the list changes under it
        if self.sel_id is not None:
            for j, i in enumerate(self.tix):
                if rows[i][1]["id"] == self.sel_id:
                    self.sel = j
                    break
        self.sel = max(0, min(self.sel, len(self.tix) - 1))
        self.dirty = False

    def cur(self):
        return self.rows[self.tix[self.sel]][1] if self.tix else None

    def view_name(self):
        if self.view.startswith("p:"):
            return self.projects().get(int(self.view[2:]), "project").lower()
        return self.view

    # ---- geometry
    def title_lines(self, t, width):
        key = (t["title"], width)
        ls = self._wraps.get(key)
        if ls is None:
            ls = self.ink.wrap(t["title"], width=width, size=SZ) or [""]
            if len(ls) > 3:
                ls = ls[:2] + [self.ink.fit(" ".join(ls[2:]), width)]
            if len(self._wraps) > 200:
                self._wraps.clear()
            self._wraps[key] = ls
        return ls

    def height(self, i, now, today):
        r = self.rows[i]
        if r[0] == "head":
            return HEAD
        t = r[1]
        h = ROW
        if self.tix and i == self.tix[self.sel]:
            tag, _c = self.tag(t, today, True)
            tw = self.ink.text_width(tag, SMALL) + 8 if tag else 0
            n = len(self.title_lines(t, RIGHT - TX - tw))
            meta = meta_for(t, today, not self.view.startswith("p:"))
            h = 1 + n * LH + (13 if meta else 0) + 2
            h = max(h, ROW)
        fx = self.fx.get(t["id"])
        if fx and fx[0] == "fold":
            h = int(h * (1 - ease((now - fx[1]) / FOLD_S)))
        return h

    def scroll(self, now, today):
        """Move self.top (a row index) so the selected row is fully on screen.
        Walks only the rows near the screen, never the whole list."""
        if not self.tix:
            self.top = 0
            return
        band = Y1 - Y0
        s = self.tix[self.sel]
        if s <= self.top:                            # show its header too
            self.top = s - 1 if s > 0 and self.rows[s - 1][0] == "head" else s
        else:
            while self.top < s:
                h = sum(self.height(i, now, today) for i in range(self.top, s + 1))
                if h <= band:
                    break
                self.top += 1
        # at the end of the list, pull back so the screen stays full
        while self.top > 0:
            h, i = 0, self.top - 1
            while i < len(self.rows) and h <= band:
                h += self.height(i, now, today)
                i += 1
            if h <= band:
                self.top -= 1
            else:
                break

    # ---- drawing
    def draw(self):
        app, now = self.ink, time.time()
        today = datetime.date.today()
        if self.dirty:
            self.build()
        app.clear()
        self.draw_title()
        if not self.data or (not self.rows and not self.data.get("groups")):
            return self.draw_state()
        if not self.rows:
            return self.draw_empty_view()

        self.scroll(now, today)
        y, i = Y0, self.top
        sel_row = self.tix[self.sel] if self.tix else -1
        while i < len(self.rows):
            h = self.height(i, now, today)
            if y + h > Y1 and h > 0:
                break
            r = self.rows[i]
            if r[0] == "head":
                nxt = self.height(i + 1, now, today) if i + 1 < len(self.rows) else 0
                if y + h + nxt > Y1:                 # no orphan header at the bottom
                    break
                self.draw_head(y, r[1], r[2])
            elif h > 0:
                self.draw_task(y, h, r[1], i == sel_row, now, today)
            y += h
            i += 1

        n = len(self.tix)
        vis = sum(1 for j in self.tix if self.top <= j < i)
        first = sum(1 for j in self.tix if j < self.top)
        self._vis = (first, first + vis)
        if n > vis:                                  # scrollbar, by task
            bh = max(6, (Y1 - Y0) * vis // n)
            by = Y0 + (Y1 - Y0 - bh) * first // max(1, n - vis)
            app.rect(W - 3, by, 2, bh, fill=DIM)
        self.draw_hint()

    def draw_title(self):
        app = self.ink
        app.text(8, 4, "todo", size=15, bold=True)
        x = 8 + app.text_width("todo", 15, True) + 8
        if self.data and (self.data.get("groups") or self.rows):
            app.text(x, 6, app.fit(self.view_name(), 110, 12), size=12, color=MID)
        open_n = sum(1 for r in self.tix if not self.ticked(self.rows[r][1]["id"]))
        bits = []
        pend = (self.data or {}).get("pending", 0)
        failed = (self.data or {}).get("failed", 0)
        if self.w.busy("fetch"):
            bits.append("syncing")
        elif failed:
            bits.append("%d failed" % failed)
        elif pend:
            bits.append("%d to sync" % pend)
        elif self.data and self.data.get("stale"):
            bits.append("offline" if self.data.get("error") else "saved copy")
        elif vk.FAKE:
            bits.append("demo")
        if self.data and self.rows:
            bits.append("%d open" % open_n)
        if bits:
            app.text(8, 6, " · ".join(bits), size=12, color=MID, align="right", width=W - 16)
        app.line(8, 24, W - 8, 24, DIM)

    def draw_head(self, y, name, count):
        app = self.ink
        col = ACCENT if name == "overdue" else MID
        w = app.text_width(name, SMALL)
        app.text(10, y, name, size=SMALL, color=col)
        cs = str(count)
        cw = app.text_width(cs, SMALL)
        app.text(RIGHT - cw, y, cs, size=SMALL, color=DIM)
        app.line(10 + w + 6, y + 7, RIGHT - cw - 6, y + 7, (45, 45, 45))

    def draw_box(self, x, y, checked, on, grow=1.0):
        app = self.ink
        ink = BLACK if on else WHITE
        if not checked:
            app.rect(x, y, BOX, BOX, color=ink if on else MID)
            return
        s = max(3, int(BOX * (0.6 + 0.4 * grow)))
        o = (BOX - s) // 2
        app.rect(x + o, y + o, s, s, fill=ink)
        if grow > 0.5:                                # the tick, in the box's negative
            neg = WHITE if on else BLACK
            app.line(x + 2, y + 4, x + 4, y + 6, neg, width=2)
            app.line(x + 4, y + 6, x + 7, y + 2, neg, width=2)

    def ticked(self, tid):
        return tid in self.staged or self.fx.get(tid, ("",))[0] == "fold"

    def tag(self, t, today, on=False):
        """The row's right-hand tag and its colour; a ticked row offers undo."""
        tag, tcol = tag_for(t, today)
        if on:
            tcol = BLACK if tcol in (WHITE, MID) else (INK if tcol == DIM else (150, 110, 0))
        if self.ticked(t["id"]):
            last = max(self.staged, key=self.staged.get) if self.staged else None
            tag = "u undo" if t["id"] == last else "done"
            tcol = INK if on else DIM
        return tag, tcol

    def compact(self, t, today):
        """The one-line form of a task: (title cut to fit, tag, tag colour)."""
        tag, tcol = self.tag(t, today)
        tw = self.ink.text_width(tag, SMALL) if tag else 0
        return self.ink.fit(t["title"], RIGHT - TX - (tw + 8 if tag else 0)), tag, tcol

    def warm(self):
        """While idle, render the rows just off screen, so scrolling onto them
        doesn't stall (each new string costs ~12 ms of FreeType on the Zero)."""
        if not self.tix or cp0.HEADLESS:
            return
        today = datetime.date.today()
        lo, hi = getattr(self, "_vis", (0, 0))
        work = 0
        for j in list(range(hi, min(len(self.tix), hi + 8))) + list(range(max(0, lo - 8), lo)):
            t = self.rows[self.tix[j]][1]
            title, tag, _c = self.compact(t, today)
            work += self.ink.warm(title, SZ) + (self.ink.warm(tag, SMALL) if tag else 0)
            if work >= 3:
                return

    def draw_task(self, y, h, t, on, now, today):
        app = self.ink
        tid = t["id"]
        ticked = self.ticked(tid)
        fx = self.fx.get(tid)
        if on and h > 1:                             # h hits 1 mid-fold: no 0-high rect
            app.rect(4, y, W - 10, h - 1, fill=WHITE)
        if h < ROW - 4:                              # folding away: just the bar
            return
        fg = BLACK if on else WHITE
        if ticked:
            fg = INK if on else DIM
        tag, tcol = self.tag(t, today, on)
        tw = app.text_width(tag, SMALL) if tag else 0
        avail = RIGHT - TX - (tw + 8 if tag else 0)

        grow = 1.0
        strike = 1.0 if ticked else 0.0
        if fx and fx[0] == "check":
            p = (now - fx[1]) / CHECK_S
            grow, strike = ease(p * 1.6), ease(p)
        self.draw_box(BOX_X, y + 4, ticked, on, grow)

        if on:
            lines = self.title_lines(t, avail)
        else:
            lines = [app.fit(t["title"], avail)]
        ly = y + 1
        for k, ln in enumerate(lines):
            if ly + LH > y + h:
                break
            app.text(TX, ly, ln, size=SZ, color=fg)
            if strike > 0:
                lw = int(app.text_width(ln, SZ) * strike)
                app.line(TX, ly + 8, TX + lw, ly + 8, fg, width=1)
            ly += LH
        if tag:
            app.text(RIGHT - tw, y + 3, tag, size=SMALL, color=tcol)
        if on:
            meta = meta_for(t, today, not self.view.startswith("p:"))
            if meta and ly + 13 <= y + h:
                app.text(TX, ly, app.fit(meta, RIGHT - TX, SMALL), size=SMALL, color=INK)
        if tid in self.staged:                       # the undo window, draining
            left = max(0.0, (self.staged[tid] - now) / UNDO_S)
            bw = int((RIGHT - TX) * left)
            app.line(TX, y + h - 2, TX + bw, y + h - 2, DIM if on else (60, 60, 60))

    def draw_hint(self):
        app = self.ink
        if self.flash and time.time() < self.flash_until:
            app.text(8, H - 16, self.flash, size=11, color=MID)
            return
        t = self.cur()
        if t and t["id"] in self.staged:
            app.hint("u undo  tab view  n new  p project  ?")
        else:
            app.hint("enter tick  tab view  n new  p project  ?")

    def draw_empty_view(self):
        app = self.ink
        msg = {"due": ("nothing has a due date", "tab for every task")}.get(
            self.view, ("all done here", "tab for another view"))
        _center(app, [(msg[0], 15, WHITE), (msg[1], 12, DIM)])
        app.hint("tab view  n new  p project  ?")

    def draw_state(self):
        """Setup / empty / error screens (nothing to list)."""
        app, d = self.ink, self.data
        if self.w.busy("fetch") and d is None:
            app.text(0, 70, "loading tasks...", size=15, color=MID, align="center", width=W)
            return
        if not vk.FAKE and not vk.url_set():
            return _need_url(app)
        if vk.DEMO_SETUP or (not vk.FAKE and not vk.token_present()):
            return _setup(app)
        if d and d.get("ok"):
            return _empty(app)
        return _error(app, (d or {}).get("error"))

    # ---- actions
    def tick(self):
        t = self.cur()
        if not t:
            return
        tid = t["id"]
        if tid in self.staged:
            return self.undo(tid)
        self.staged[tid] = time.time() + UNDO_S
        self.fx[tid] = ("check", time.time())
        cp0.tone(1568, 28, volume=0.12)

    def undo(self, tid=None):
        if tid is None:
            if not self.staged:
                self.say("nothing to undo")
                return
            tid = max(self.staged, key=self.staged.get)       # the latest tick
        self.staged.pop(tid, None)
        self.fx.pop(tid, None)
        self.sel_id = tid
        self.dirty = True
        self.say("kept: " + tid_title(self, tid), 1.5)

    def commit(self, tid):
        """The undo window ran out: note it on disk, fold it away, send it."""
        self.staged.pop(tid, None)
        try:
            pend = vk.queue_done(tid)
        except OSError as e:                         # not on disk: keep it on screen
            self.fx.pop(tid, None)
            self.dirty = True
            self.say("couldn't save the tick: %s" % (e.strerror or e))
            return
        self.fx[tid] = ("fold", time.time())
        if self.data:
            self.data["pending"] = pend
        self.w.put("sync", vk.flush)

    def commit_all(self):
        """On exit: whatever is still in its undo window counts as done."""
        lost = 0
        for tid in list(self.staged):
            try:
                vk.queue_done(tid)
            except OSError:
                lost += 1
        self.staged.clear()
        if lost:
            print("todo: %d tick(s) could not be saved to the queue" % lost, file=sys.stderr)

    def new_task(self):
        projects = self.projects()
        pid = int(self.view[2:]) if self.view.startswith("p:") else (self.data or {}).get("default_project")
        if not pid:
            self.say("no project to add to yet")
            return
        title = ask_title(self.app, "new task in %s" % projects.get(pid, "your inbox").lower(),
                          self.unsaved)
        if not title or not title.strip():
            return
        try:
            holder = vk.queue_new(title, pid)
        except OSError as e:                         # keep the text for the next try
            self.unsaved = title
            self.app.message("Couldn't save the task (%s). Nothing was queued.\n\n"
                             "n brings your text back:\n%s" % (e.strerror or e, title),
                             title="todo")
            return
        self.unsaved = ""
        holder["project"] = projects.get(pid, "")
        if self.data is not None:
            grp = [g for g in self.data["groups"] if g[1] and g[1][0]["project_id"] == pid]
            if grp:
                grp[0][1].insert(0, holder)
            else:
                self.data["groups"].insert(0, (holder["project"], [holder]))
            self.data["pending"] = vk.pending_count()
        self.sel_id, self.dirty = holder["id"], True
        if self.view == "due":
            self.view = "p:%d" % pid                 # so the new task is in sight
        self.w.put("sync", vk.flush)

    def pick_project(self):
        tasks = self.tasks()
        counts = {}
        for t in tasks:
            counts[t["project_id"]] = counts.get(t["project_id"], 0) + 1
        pids = sorted(counts, key=lambda p: (-counts[p], self.projects().get(p, "").lower()))
        items = ["all tasks  (%d)" % len(tasks)] + \
            ["%s  (%d)" % (self.projects().get(p, "other").lower(), counts[p]) for p in pids]
        cur = 0
        if self.view.startswith("p:") and int(self.view[2:]) in pids:
            cur = 1 + pids.index(int(self.view[2:]))
        j = self.app.menu(items, title="project", selected=cur)
        if j is None:
            return
        self.set_view("all" if j == 0 else "p:%d" % pids[j - 1])

    def set_view(self, v):
        if v != self.view:
            self.view, self.sel, self.top, self.dirty = v, 0, 0, True
            self.sel_id = None

    def next_view(self):
        order = ["all", "due"]
        last = getattr(self, "_last_proj", None)
        if self.view.startswith("p:"):
            self._last_proj = self.view
            self.set_view("all")
            return
        if last and self.view == "due":
            order.append(last)
        i = order.index(self.view) if self.view in order else -1
        self.set_view(order[(i + 1) % len(order)])

    # ---- results from the worker
    def take(self, tag, res, err):
        if tag == "fetch":
            if err is not None:
                self.say("sync failed")
                return
            created = res.get("created") or {}
            self._adopt(created)
            if res.get("groups") or not self.data or res.get("ok"):
                self.data = res
            elif self.data:                          # keep what's on screen
                self.data["error"], self.data["stale"] = res.get("error"), True
            self.dirty = True
            if res.get("stale") and res.get("error"):
                self.say("offline: " + res["error"])
        elif tag == "sync":
            if err is not None or not isinstance(res, dict):
                return
            self._adopt(res.get("created") or {})
            if self.data is not None:
                self.data["pending"] = res.get("left", 0)
                was = self.data.get("failed", 0)
                if res.get("failed", 0) != was:
                    self.refresh()                   # show which add was refused
                if res.get("failed", 0) > was:
                    self.say("server refused %d new task(s); r retries" % res["failed"])
                elif res.get("left") == 0 and res.get("synced"):
                    self.say("synced", 1.2)

    def _adopt(self, created):
        """New tasks the server made: swap the placeholder ids for real ones (or,
        if the placeholder was ticked meanwhile, tick the real task too)."""
        for tmp, real in created.items():
            if tmp in self.gone or tmp in self.staged:
                if tmp in self.staged:
                    self.staged[real["id"]] = self.staged.pop(tmp)
                else:
                    try:
                        vk.queue_done(real["id"])
                    except OSError:
                        self.say("couldn't save the tick")
                    self.w.put("sync", vk.flush)
                    self.gone.add(real["id"])
            if self.sel_id == tmp:
                self.sel_id = real["id"]
            for _p, items in (self.data or {}).get("groups", []):
                for t in items:
                    if t["id"] == tmp:
                        t.update({"id": real["id"], "pending": False})
        if created:
            self.dirty = True

    # ---- loop
    def animating(self):
        return bool(self.staged or self.fx)

    def tick_clock(self):
        """Advance animations and expire undo windows."""
        now = time.time()
        for tid, dl in list(self.staged.items()):
            if now >= dl:
                self.commit(tid)
        for tid, (kind, t0) in list(self.fx.items()):
            if kind == "check" and now - t0 >= CHECK_S:
                del self.fx[tid]
            elif kind == "fold" and now - t0 >= FOLD_S:
                del self.fx[tid]
                self.gone.add(tid)
                self.dirty = True

    def run(self):
        app = self.app
        app.esc_quits = False
        need = True
        while app.running:
            for tag, res, err in self.w.results():
                self.take(tag, res, err)
                need = True
            if self.animating() or (self.flash and time.time() < self.flash_until + 0.1):
                self.tick_clock()
                need = True
            if need:
                self.draw()
                app.show()
                need = False
            wait = 0.04 if self.animating() else (0.2 if self.w.busy() else 0.5)
            ks = app.keys(wait)
            if not ks and not self.animating():
                self.warm()
            for k in ks:
                need = True
                n = k.name
                if self.dirty:
                    self.build()
                if n == "esc":
                    if self.view != "all":
                        self.set_view("all")
                    else:
                        app.quit()
                    continue
                if n == "down" and self.tix:
                    self.sel = min(len(self.tix) - 1, self.sel + 1)
                elif n == "up" and self.tix:
                    self.sel = max(0, self.sel - 1)
                elif n in ("right", "pagedown") and self.tix:
                    self.sel = min(len(self.tix) - 1, self.sel + 6)
                elif n in ("left", "pageup") and self.tix:
                    self.sel = max(0, self.sel - 6)
                elif n in ("enter", "space"):
                    self.tick()
                elif n == "u":
                    self.undo()
                elif n == "tab":
                    self.next_view()
                elif n == "n":
                    self.new_task()
                elif n == "p" and self.data:
                    self.pick_project()
                elif n == "r":
                    self.refresh(retry_failed=True)
                elif n in ("?", "help"):
                    about(app)
                if self.dirty:
                    self.build()
                t = self.cur()
                self.sel_id = t["id"] if t else None
        self.commit_all()
        self._save_view()


def tid_title(todo, tid):
    for t in todo.tasks():
        if t["id"] == tid:
            return fit(todo.app, t["title"], W - 70, 11)
    return "task"


def ask_title(app, prompt, default=""):
    """The new task's title. Typed for now; when the notes app's voice
    transcription lands, this is where hold-to-dictate plugs in (same return
    value: the text, or None for cancel)."""
    return app.input(prompt, default=default)


# ---------------------------------------------------------------- states
def _center(app, lines):
    y = 54
    for s, size, col in lines:
        app.text(0, y, s, size=size, color=col, align="center", width=W)
        y += size + 8


def _empty(app):
    _center(app, [
        ("all clear", 17, WHITE),
        ("no open tasks in Vikunja", 13, MID),
        ("n adds one, r refreshes", 12, DIM),
    ])
    app.hint("n new  r refresh  ? keys  esc quit")


def _error(app, err):
    _center(app, [
        ("can't reach Vikunja", 15, WHITE),
        (err or "check the network", 12, MID),
        ("r tries again", 12, DIM),
    ])
    app.hint("r retry  ? keys  esc quit")


def _setup(app):
    _center(app, [
        ("setup needed", 17, WHITE),
        ("no Vikunja token on this device", 13, MID),
        ("put one in ~/.config/cp0/tokens/", 12, DIM),
        ("vikunja-token, then reopen", 12, DIM),
    ])
    app.hint("? help  esc quit")


def _need_url(app):
    _center(app, [
        ("setup needed", 17, WHITE),
        ("no Vikunja server set", 13, MID),
        ("set %s in" % vk.URL_KEY, 12, DIM),
        ("~/.config/cp0/settings", 12, DIM),
    ])
    app.hint("? help  esc quit")


def about(app):
    app.message(
        "Your open Vikunja tasks, one line each. The selected one opens up with "
        "its full title, project, due date and labels.\n\n"
        "Views: all starts with what's due now (overdue and today), then each "
        "project. due lists dated tasks by day. p shows one project; esc goes "
        "back to all.\n\n"
        "A tick waits a few seconds (the line under it drains) so you can take "
        "it back, then it folds away and syncs. Ticks and new tasks are written "
        "to a queue on the device first, so they survive no network and the "
        "app closing; the title shows how many are still to sync. A new task "
        "the server refuses stays in the list marked failed: r retries it, a "
        "tick discards it.\n\n"
        "Setup: TODO_URL in ~/.config/cp0/settings is the server address. The "
        "API token goes in ~/.config/cp0/tokens/vikunja-token and is never shown.",
        title="todo  keys", keys=KEYS)


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("todo", fps=20)
    Todo(app).run()


if __name__ == "__main__":
    main()
