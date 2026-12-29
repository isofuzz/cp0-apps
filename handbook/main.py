#!/usr/bin/env python3
"""handbook: a pocket textbook on radio, networks, hardware and sensors.

Parts -> chapters -> a full-screen reader. Each chapter explains one protocol or
piece of physics and ends with a "Try it" exercise for the Zero's own apps and
peripherals. The text lives in book/ as small Markdown files (see book.py).

Reading position, read marks and text size: ~/.config/cp0/handbook.json.

Preview on a computer:
    tools/cp0-preview apps/handbook down enter enter wait:1 space space esc esc esc
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import book

W, H = cp0.W, cp0.H
WHITE, MID, DIM, BLACK, ACCENT = cp0.WHITE, cp0.MID, cp0.DIM, cp0.BLACK, cp0.ACCENT
STATE = os.path.expanduser("~/.config/cp0/handbook.json")
X0, TEXT_W = 12, W - 26                 # reading column
SIZES = (15, 14, 16)                    # body size choices (t cycles)

KEYS_LIST = [("up/down", "move"), ("enter", "open"), ("tab", "search every chapter")]
KEYS_READ = [
    ("up/down", "scroll a line"),
    ("space", "next page"),
    ("del", "previous page"),
    ("left/right", "previous / next chapter"),
    ("s", "see also: open a related chapter"),
    ("t", "text size"),
    ("tab", "search"),
    ("esc", "back to the chapter list"),
]
ABOUT = ("A short textbook for the Zero. Each part covers one family of things the device can "
         "touch: the radio spectrum, software-defined radio, short-range radio, Wi-Fi, RFID and "
         "contact tags, networks, hardware buses and sensors. Each chapter ends with something to "
         "try with an app or a peripheral.\n\nYour place in every chapter is kept, and chapters "
         "you have read to the end are marked.")


# ---------------------------------------------------------------- state
def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    return clean_state(s)


def clean_state(s):
    """Coerce a loaded state into the shape the reader uses: a damaged or
    hand-edited file (a list, null, wrong field types) falls back field by
    field instead of crashing startup."""
    if not isinstance(s, dict):
        s = {}
    pos = s.get("pos")
    s["pos"] = {k: v for k, v in pos.items()
                if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
                and v >= 0} if isinstance(pos, dict) else {}
    read = s.get("read")
    s["read"] = [c for c in read if isinstance(c, str)] if isinstance(read, list) else []
    if not isinstance(s.get("last"), str):
        s["last"] = ""
    if s.get("size") not in SIZES:
        s["size"] = SIZES[0]
    return s


def save_state(s):
    if os.environ.get("CP0_HEADLESS"):       # test runs must not move the reader's place
        return
    try:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        tmp = STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f)
        os.replace(tmp, STATE)
    except OSError:
        pass


# ---------------------------------------------------------------- drawing helpers
def _short(app, s, w):
    while s and app.text_width(s, 15, True) > w:
        s = s[:-1]
    return s


def put(app, x, y, s, font, color, anchor="la"):
    """Draw text in one of the book's fonts (and let headless tests see it)."""
    app.draw.text((x, y), s, font=font, fill=color, anchor=anchor)
    app._texts.append((int(x), int(y), s))


def house_list(app, rows, sel):
    """The house list (title left, a short mark right), with the selected row's
    subtitle in grey under it, above the hint line."""
    app.list([(t, r) if r else t for t, _, r in rows], sel, y=30, bottom=H - 38, row_h=20, size=14)
    if rows and rows[sel][1]:
        sub = rows[sel][1]
        while sub and app.text_width(sub, 11) > W - 16:
            sub = sub[:-2] + "\u2026" if not sub.endswith("\u2026") else sub[:-2] + "\u2026"
        app.text(8, H - 33, sub, size=11, color=MID)


# ---------------------------------------------------------------- the book
class Handbook:
    def __init__(self, app):
        self.app = app
        self.parts, self.order, self.index = book.load()
        self.st = load_state()
        if self.st["size"] not in SIZES:
            self.st["size"] = SIZES[0]
        self.F = book.Fonts(self.st["size"])
        self._lay = {}

    # -- helpers
    def read_count(self, part):
        return sum(1 for c in part.chapters if not c.intro and c.id in self.st["read"])

    def position(self, ch):
        p = ch.part
        real = [c for c in p.chapters if not c.intro]
        if ch.intro:
            return "introduction"
        return "chapter %d of %d" % (real.index(ch) + 1, len(real))

    def lines(self, ch):
        key = (ch.id, self.F.size)
        if key not in self._lay:
            see = [self.index[s].title for s in ch.see if s in self.index]
            i = self.order.index(ch)
            nxt = self.order[i + 1].title if i + 1 < len(self.order) else ""
            self._lay[key] = book.layout(ch, self.F, TEXT_W, self.position(ch), see, nxt)
        return self._lay[key]

    # -- screens
    def home(self):
        app, sel, top = self.app, 0, 0
        old, app.esc_quits = app.esc_quits, False
        try:
            while app.running:
                rows, acts = [], []
                last = self.index.get(self.st["last"])
                if last:
                    rows.append(("Continue reading", last.title, ""))
                    acts.append(("open", last))
                for p in self.parts:
                    n = len([c for c in p.chapters if not c.intro])
                    r = self.read_count(p)
                    rows.append((p.title, p.sub, ("%d/%d" % (r, n)) if r else str(n)))
                    acts.append(("part", p))
                sel = max(0, min(sel, len(rows) - 1))
                app.clear()
                total = sum(1 for p in self.parts for c in p.chapters if not c.intro)
                done = sum(1 for p in self.parts for c in p.chapters if not c.intro and c.id in self.st["read"])
                app.title("handbook", right="%d/%d read" % (done, total) if done else "%d chapters" % total)
                if not rows:
                    app.text(8, 60, "No chapters found in book/.", size=13, color=MID)
                house_list(app, rows, sel)
                app.hint("enter open  tab search  ? help  esc quit")
                app.show()
                for k in app.keys(0.5):
                    if k.name == "up":
                        sel = (sel - 1) % max(1, len(rows))
                    elif k.name == "down":
                        sel = (sel + 1) % max(1, len(rows))
                    elif k.name == "enter" and rows:
                        kind, obj = acts[sel]
                        if kind == "open":
                            self.read(obj)
                        else:
                            self.part(obj)
                    elif k.name == "tab":
                        self.search()
                    elif k.name in ("?", "help"):
                        app.message(ABOUT, title="handbook", keys=KEYS_LIST)
                    elif k.name == "esc":
                        return
        finally:
            app.esc_quits = old

    def part(self, p, sel=0):
        app, top = self.app, 0
        while app.running:
            rows = []
            for c in p.chapters:
                mark = "read" if c.id in self.st["read"] else ""
                rows.append((c.title, c.sub, mark))
            app.clear()
            app.title(p.title.lower(), right="%d/%d read" % (self.read_count(p), len([c for c in p.chapters if not c.intro])))
            house_list(app, rows, sel)
            app.hint("enter read  tab search  esc back")
            app.show()
            for k in app.keys(0.5):
                if k.name == "up":
                    sel = (sel - 1) % len(rows)
                elif k.name == "down":
                    sel = (sel + 1) % len(rows)
                elif k.name in ("left", "pageup"):
                    sel = max(0, sel - 4)
                elif k.name in ("right", "pagedown"):
                    sel = min(len(rows) - 1, sel + 4)
                elif k.name == "enter":
                    ch = self.read(p.chapters[sel])
                    if ch is not None and ch.part is p:      # follow the reader around
                        sel = p.chapters.index(ch)
                elif k.name == "tab":
                    self.search()
                elif k.name in ("?", "help"):
                    app.message(ABOUT, title="handbook", keys=KEYS_LIST)
                elif k.name in ("esc", "del"):
                    return

    def read(self, ch, find=None):
        """Read from ch on; left/right walk the whole book. Returns the chapter
        that was open last."""
        app = self.app
        old, app.esc_quits = app.esc_quits, False
        show_hint = True
        try:
            while app.running and ch is not None:
                L = self.lines(ch)
                top = self._start(ch, L, find)
                find = None
                self.st["last"] = ch.id
                nxt = None
                while app.running and nxt is None:
                    vb = H - 18 if show_hint else H - 2
                    end = self.draw_page(ch, L, top, vb)
                    at_end = end >= len(L)
                    if at_end and ch.id not in self.st["read"]:
                        self.st["read"].append(ch.id)
                    if show_hint:
                        app.hint("space page  left/right chapter  ? keys")
                    app.show()
                    for k in app.keys(0.5):
                        if k.name not in ("?", "help"):
                            show_hint = False
                        if k.name == "down":
                            top = min(top + 1, self._last_top(L, H - 2))
                        elif k.name == "up":
                            top = max(0, top - 1)
                        elif k.name in ("space", "pagedown"):
                            top = min(max(top + 1, end - 1 if end - 1 > top else end), self._last_top(L, H - 2))
                        elif k.name in ("del", "pageup"):
                            top = self._page_back(L, top, H - 2)
                        elif k.name == "home":
                            top = 0
                        elif k.name == "end":
                            top = self._last_top(L, H - 2)
                        elif k.name == "right":
                            i = self.order.index(ch)
                            if i + 1 < len(self.order):
                                nxt = ("go", self.order[i + 1])
                        elif k.name == "left":
                            i = self.order.index(ch)
                            if i > 0:
                                nxt = ("go", self.order[i - 1])
                        elif k.name == "s":
                            see = [self.index[s] for s in ch.see if s in self.index]
                            if see:
                                j = app.menu([c.title for c in see], title="see also")
                                if j is not None:
                                    nxt = ("go", see[j])
                        elif k.name == "t":
                            self.st["size"] = SIZES[(SIZES.index(self.st["size"]) + 1) % len(SIZES)]
                            frac = top / max(1, len(L))
                            self.F = book.Fonts(self.st["size"])
                            L = self.lines(ch)
                            top = min(int(frac * len(L)), self._last_top(L, H - 2))
                        elif k.name == "tab":
                            hit = self.search(open_=False)
                            if hit:
                                nxt = ("find",) + hit
                        elif k.name in ("?", "help"):
                            app.message("", title="reading", keys=KEYS_READ)
                        elif k.name == "esc":
                            nxt = ("back",)
                        if nxt:
                            break
                    self.st["pos"][ch.id] = top
                save_state(self.st)
                if nxt is None or nxt[0] == "back":           # None: the app is closing
                    return ch
                if nxt[0] == "find":
                    ch, find = nxt[1], nxt[2]
                else:
                    ch = nxt[1]
        finally:
            app.esc_quits = old
            save_state(self.st)
        return ch

    def _start(self, ch, L, find):
        if find:
            q = find.lower()
            for i, ln in enumerate(L):
                if q in ln.plain.lower():
                    return max(0, min(i - 1, self._last_top(L, H - 2)))
        top = self.st["pos"].get(ch.id, 0)
        if top >= self._last_top(L, H - 2) and ch.id in self.st["read"]:
            top = 0                                  # finished before: start over
        return max(0, min(top, self._last_top(L, H - 2)))

    @staticmethod
    def _last_top(L, bottom, y0=30):
        """Smallest top that still shows the last line, so the end sits at the bottom."""
        h, i = 0, len(L)
        while i > 0 and h + L[i - 1].h <= bottom - y0:
            h += L[i - 1].h
            i -= 1
        return i

    @staticmethod
    def _page_back(L, top, bottom, y0=30):
        h, i = 0, top
        while i > 0 and h + L[i - 1].h <= bottom - y0:
            h += L[i - 1].h
            i -= 1
        return max(0, i + 1 if i < top - 1 else i)

    def draw_page(self, ch, L, top, bottom):
        """House title bar, then the text from line top. Returns the index
        after the last line drawn."""
        app, F = self.app, self.F
        app.clear()
        total = sum(l.h for l in L) or 1
        y, i = 30, top
        while i < len(L) and (y + L[i].h <= bottom or i == top):
            y += L[i].h
            i += 1
        seen = sum(l.h for l in L[:i])
        pct = "end" if i >= len(L) else "%d%%" % (100 * seen // total)
        app.title(_short(app, ch.part.title.lower(), W - 70), right=pct)
        y, i = 30, top
        while i < len(L) and (y + L[i].h <= bottom or i == top):
            ln = L[i]
            if ln.deco in ("bar", "qbar"):
                app.rect(X0, y, 2 if ln.deco == "bar" else 1, ln.h, fill=DIM if ln.deco == "bar" else MID)
            elif ln.deco == "tbar":
                app.rect(X0 - 7, y, 1, ln.h, fill=(110, 95, 20))
            elif ln.deco == "code":
                app.rect(X0 + 2, y, 1, ln.h, fill=(70, 90, 70))
            elif ln.deco == "rule":
                app.line(X0, y + 4, X0 + TEXT_W, y + 4, DIM)
            elif ln.deco == "img":
                app.image(ln.img, X0 + (TEXT_W - ln.img.width) // 2, y + 2)
            if ln.runs:                              # shared baseline for mixed fonts
                base = y + max(F[key].getmetrics()[0] for _, _, key, _ in ln.runs)
                for x, s, key, col in ln.runs:
                    put(app, X0 + x, base, s, F[key], col, "ls")
            y += ln.h
            i += 1
        return i

    def search(self, open_=True):
        """Search titles and text. open_=False returns (chapter, query) instead of opening."""
        app = self.app
        q = app.input("search the handbook")
        if not q or not q.strip():
            return None
        q = q.strip().lower()
        words = q.split()
        hits = []
        for c in self.order:
            t = c.text()
            if all(w in t for w in words):
                score = (0 if q in c.title.lower() else 1, 0 if q in t else 1)
                hits.append((score, c))
        hits.sort(key=lambda h: h[0])
        if not hits:
            app.message("Nothing mentions “%s”." % q, title="search")
            return None
        rows = [(c.title, c.part.title, "") for _, c in hits]
        sel, top = 0, 0
        while app.running:
            app.clear()
            app.title("search", right="%d found" % len(rows))
            house_list(app, rows, sel)
            app.hint("enter open  esc back")
            app.show()
            for k in app.keys(0.5):
                if k.name == "up":
                    sel = (sel - 1) % len(rows)
                elif k.name == "down":
                    sel = (sel + 1) % len(rows)
                elif k.name == "enter":
                    c = hits[sel][1]
                    anchor = q if q in c.text() else words[0]
                    if not open_:
                        return c, anchor
                    self.read(c, find=anchor)
                elif k.name in ("esc", "del"):
                    return None
        return None


def main():
    app = cp0.App("handbook")
    Handbook(app).home()


if __name__ == "__main__":
    main()
