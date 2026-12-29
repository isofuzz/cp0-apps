"""The notes app's vault reader: folders, search, recent notes, and a reader
in the handbook's style (Source Serif, a calm column, one accent for links).

Read only, and nothing is kept: every listing and note comes from the vault
when you open it (vaultread.py) and lives in this process's memory while it is
on screen. Your place in a note is remembered until the app quits.

Markdown shown: # headings, paragraphs, - and 1. lists (nested, - [ ] tasks),
> quotes and > [!note] callouts, ``` code, tables, --- rules, **bold**,
*italic*, `code`, ~~strike~~, ==highlight==, [[wikilinks]] and [links](x.md)
(underlined; enter lists the ones on the page and follows the one you pick).
Frontmatter is shown dim at the top. Embeds and images are named, not drawn.
"""
import datetime as dt
import os
import posixpath
import re
import time
import urllib.parse

import cp0
from PIL import Image, ImageDraw, ImageFont

import vaultread

W, H = cp0.W, cp0.H
WHITE, MID, DIM, BLACK, ACCENT = cp0.WHITE, cp0.MID, cp0.DIM, cp0.BLACK, cp0.ACCENT
BODY = (232, 232, 228)                      # the handbook's body colour
LINK = ACCENT
HERE = os.path.dirname(os.path.realpath(__file__))
FONT_DIRS = [os.path.join(HERE, "fonts"), os.path.join(HERE, "..", "handbook", "fonts"),
             os.path.expanduser("~/apps/handbook/fonts")]
MONO_DIRS = [os.path.join(HERE, "..", "sdk", "fonts")] + cp0.FONT_DIRS
X0, TEXT_W = 12, W - 26                     # reading column
Y0 = 30
SIZES = (15, 14, 16)                        # t cycles
MAX_SHOW = 300_000                          # characters laid out (the vault sends up to 512 kB)
FM_LINES = 6                                # frontmatter lines shown

KEYS_BROWSE = [("up/down", "move"), ("left/right", "a page up / down"), ("enter", "open"),
               ("tab", "search the vault"), ("r", "notes changed last"), ("del", "up a folder")]
KEYS_READ = [("up/down", "scroll a line"), ("space", "next page"), ("del", "previous page"),
             ("left/right", "previous / next note"), ("enter", "links on this page: pick one to follow"),
             ("t", "text size"), ("tab", "search the vault"), ("esc", "back")]
ABOUT = ("The whole vault, read only. Folders and notes come from the vault when you open them and "
         "stay in memory only: nothing is saved on the card, and the device can't change a note.\n\n"
         "It needs the mesh. Offline, write notes as usual; they're sent when it's back.")


# ---------------------------------------------------------------- small helpers
def fmt_date(ts, now=None):
    if not ts:
        return ""
    d = dt.datetime.fromtimestamp(ts)
    now = now or dt.datetime.now()
    if d.date() == now.date():
        return d.strftime("%H:%M")
    if d.year == now.year:
        return d.strftime("%b ") + str(d.day)
    return d.strftime("%b %Y")


def fmt_size(n):
    if n < 1000:
        return "%d B" % n
    if n < 1_000_000:
        return "%.1f kB" % (n / 1000)
    return "%.1f MB" % (n / 1_000_000)


def stem(path):
    b = posixpath.basename(path)
    return b[:-3] if b.lower().endswith(".md") else b


def folder_of(path):
    return posixpath.dirname(path)


def fit(app, s, w, size=11):
    if app.text_width(s, size) <= w:
        return s
    while s and app.text_width(s + "…", size) > w:
        s = s[:-1]
    return s + "…"


def fit_left(app, s, w, size=15, bold=True):
    """Cut from the left: '…/Radio/Deep' keeps the end of a path."""
    if app.text_width(s, size, bold) <= w:
        return s
    while s and app.text_width("…" + s, size, bold) > w:
        s = s[1:]
    return "…" + s


def house_list(app, rows, sel, sub=""):
    """The house list with the picked row's subtitle in grey under it (the handbook's)."""
    app.list(rows, sel, y=30, bottom=H - 38, row_h=20, size=14)
    if sub:
        app.text(8, H - 33, fit(app, sub, W - 16, 11), size=11, color=MID)


# ---------------------------------------------------------------- fonts
def _font(names, size, dirs):
    for d in dirs:
        for n in names:
            p = os.path.join(d, n)
            if os.path.exists(p):
                return ImageFont.truetype(p, size)
    return None


class Fonts:
    """Reading fonts at one body size. r b i: serif; m: inline code; c: code
    blocks; h, h1: headings; t: the note's title; s, sb, k: small sans."""

    def __init__(self, size=15):
        self.size = size
        mono = lambda s: _font(["JetBrainsMono-Regular.ttf", "DejaVuSansMono.ttf"], s, MONO_DIRS) \
            or ImageFont.load_default()
        serif = lambda n, s: _font([n], s, FONT_DIRS) or mono(s - 1)
        self._f = {"r": serif("Serif-Regular.ttf", size), "b": serif("Serif-Semibold.ttf", size),
                   "i": serif("Serif-Italic.ttf", size), "m": mono(size - 2), "c": mono(12),
                   "h": serif("Sans-Bold.ttf", size), "h1": serif("Sans-Bold.ttf", size + 2),
                   "t": serif("Sans-Bold.ttf", size + 5), "s": serif("Sans-Regular.ttf", 12),
                   "sb": serif("Sans-Bold.ttf", 12), "k": serif("Sans-Regular.ttf", 11)}
        self.lh = size + 6
        self._w = {}
        self._d = ImageDraw.Draw(Image.new("L", (1, 1)))

    def __getitem__(self, k):
        return self._f[k]

    def width(self, s, k):
        key = (s, k)
        w = self._w.get(key)
        if w is None:
            if len(self._w) > 8000:
                self._w.clear()
            w = self._w[key] = self._d.textlength(s, font=self._f[k])
        return w


# ---------------------------------------------------------------- markdown
def split_front(text):
    """(frontmatter lines, body)."""
    if text.startswith("---\n") or text.startswith("---\r\n"):
        end = text.find("\n---", 3)
        if end != -1:
            after = text[end + 4:]
            if not after or after[0] in "\r\n":
                return [ln for ln in text[4:end].splitlines() if ln.strip()], after.lstrip("\r\n")
    return [], text


def front_rows(lines):
    """Frontmatter as (key, value) rows: lists folded onto one line."""
    rows, key = [], None
    for ln in lines:
        m = re.match(r"^([A-Za-z0-9_ -]+):\s*(.*)$", ln)
        if m and not ln.startswith((" ", "\t")):
            key = m.group(1).strip()
            rows.append([key, m.group(2).strip().strip("[]").replace('"', "")])
        elif key and ln.strip().startswith("- ") and rows:
            v = ln.strip()[2:].strip().strip('"')
            rows[-1][1] = (rows[-1][1] + ", " + v) if rows[-1][1] else v
    return [(k, v) for k, v in rows]


_LIST = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_TASK = re.compile(r"^\[([ xX])\]\s+(.*)$")


def blocks(body):
    """Body -> [(kind, payload)]: p h rule quote callout code li table."""
    body = re.sub(r"%%.*?%%", "", body, flags=re.S)                 # Obsidian comments
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    out, para = [], []
    lines = body.splitlines()

    def flush():
        if para:
            out.append(("p", " ".join(s.strip() for s in para)))
            para.clear()

    i = 0
    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        fence = re.match(r"^(```+|~~~+)", s)
        if fence:
            flush()
            mark, code = fence.group(1)[:3], []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(mark):
                code.append(lines[i].rstrip().expandtabs(4))
                i += 1
            out.append(("code", code))
        elif not s:
            flush()
        elif re.match(r"^#{1,6}\s", s):
            flush()
            n = len(s) - len(s.lstrip("#"))
            out.append(("h", (n, s[n:].strip().rstrip("#").strip())))
        elif re.match(r"^(\*\s*\*\s*\*[\s*]*|-\s*-\s*-[\s-]*|_\s*_\s*_[\s_]*)$", s):
            flush()
            out.append(("rule", None))
        elif s.startswith(">"):
            flush()
            q = [s[1:].strip()]
            while i + 1 < len(lines) and lines[i + 1].strip().startswith(">"):
                i += 1
                q.append(lines[i].strip()[1:].strip())
            m = re.match(r"^\[!(\w+)\][+-]?\s*(.*)$", q[0])
            if m:
                out.append(("callout", (m.group(1).lower(), m.group(2), [x for x in q[1:]])))
            else:
                out.append(("quote", q))
        elif s.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-+", lines[i + 1]):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.match(r"^:?-+:?$", c) for c in cells if c):
                    rows.append(cells)
                i += 1
            out.append(("table", rows))
            continue
        elif _LIST.match(ln):
            flush()
            m = _LIST.match(ln)
            depth = len(m.group(1).expandtabs(4)) // 2
            mark, text = m.group(2), m.group(3)
            while i + 1 < len(lines) and lines[i + 1].strip() and not _LIST.match(lines[i + 1]) \
                    and lines[i + 1].startswith(("  ", "\t")):
                i += 1
                text += " " + lines[i].strip()
            task = _TASK.match(text)
            if task:
                mark, text = ("[x]" if task.group(1) != " " else "[ ]"), task.group(2)
            elif mark in "-*+":
                mark = "•"
            out.append(("li", (min(depth, 4), mark, text)))
        else:
            para.append(s)
        i += 1
    flush()
    return out


_INLINE = re.compile(
    r"(?P<code>`[^`]+`)"
    r"|(?P<embed>!\[\[[^\]]+\]\])"
    r"|(?P<wiki>\[\[[^\]]+\]\])"
    r"|(?P<img>!\[[^\]]*\]\([^)]*\))"
    r"|(?P<link>\[[^\]]+\]\(<?[^)\s>]+>?(?:\s+\"[^\"]*\")?\))"
    r"|(?P<bold>\*\*\*?[^*]+?\*?\*\*|__[^_]+?__)"
    r"|(?P<ital>\*[^*\s][^*]*?\*|(?<!\w)_[^_\s][^_]*?_(?!\w))"
    r"|(?P<strike>~~[^~]+~~)"
    r"|(?P<hl>==[^=]+==)"
    r"|(?P<url>https?://[^\s)>\]]+)")


def runs(text, links):
    """Inline markup -> [(text, style, link index or None)]; links collects
    (kind, target, label) for each link, kind 'wiki' / 'md' / 'web'."""
    out, pos = [], 0
    for m in _INLINE.finditer(text):
        if m.start() > pos:
            out.append((text[pos:m.start()], "r", None))
        g, s = m.lastgroup, m.group()
        if g == "code":
            out.append((s[1:-1], "m", None))
        elif g == "embed":
            out.append(("[" + s[3:-2].split("|")[0] + "]", "e", None))
        elif g == "img":
            alt = s[2:s.index("]")]
            out.append(("[image%s]" % (" " + alt if alt else ""), "e", None))
        elif g == "wiki":
            inner = s[2:-2]
            target, _, alias = inner.partition("|")
            shown = alias or (target.split("#")[0] if target.split("#")[0] else target.lstrip("#"))
            shown = shown.strip() or target
            links.append(("wiki", target.strip(), shown))
            out.append((shown, "r", len(links) - 1))
        elif g == "link":
            label = s[1:s.index("](")]
            url = s[s.index("](") + 2:-1].strip().split(' "')[0].strip("<>")
            links.append(("web" if re.match(r"^[a-z]+:", url) else "md", url, label))
            out.append((label, "r", len(links) - 1))
        elif g == "url":
            links.append(("web", s, s))
            out.append((s, "r", len(links) - 1))
        elif g == "bold":
            out.append((s.strip("*_"), "b", None))
        elif g == "ital":
            out.append((s[1:-1], "i", None))
        elif g == "strike":
            out.append((s[2:-2], "x", None))
        elif g == "hl":
            out.append((s[2:-2], "b", None))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], "r", None))
    return out


class Line:
    """One screen line, h px tall. runs: [(x, text, font key, colour, link)];
    deco: None, 'rule', 'bar' (frontmatter), 'qbar' (quote), 'cbar' (callout), 'code'."""
    __slots__ = ("h", "runs", "deco", "plain", "links", "anchor")

    def __init__(self, h, runs_=None, deco=None, anchor=None):
        self.h, self.runs, self.deco, self.anchor = h, runs_ or [], deco, anchor
        self.plain = "".join(r[1] for r in self.runs)
        self.links = {r[4] for r in self.runs if r[4] is not None}


STYLE_KEY = {"r": "r", "b": "b", "i": "i", "m": "m", "e": "i", "x": "r"}


def wrap(F, rs, width, color=BODY, x0=0, keymap=None):
    """Greedy word wrap over styled runs -> [[(x, text, key, colour, link)]]."""
    keymap = keymap or {}
    words = []
    for text, st, link in rs:
        key = keymap.get(st, STYLE_KEY.get(st, st))
        col = LINK if link is not None else (DIM if st in ("e", "x") else color)
        for tok in re.split(r"(\s+)", text):
            if tok:
                words.append((" " if tok.isspace() else tok, key, col, link, tok.isspace()))
    lines, cur, x = [], [], 0.0
    for w, key, col, link, sp in words:
        ww = F.width(w, key)
        if sp:
            if cur:
                cur.append([x, w, key, col, link])
                x += ww
            continue
        if cur and x + ww > width:
            while cur and cur[-1][1] == " ":
                cur.pop()
            lines.append(cur)
            cur, x = [], 0.0
        while ww > width and len(w) > 1:                    # a word wider than the line
            cut = len(w)
            while cut > 1 and F.width(w[:cut], key) > width:
                cut -= 1
            lines.append([[0, w[:cut], key, col, link]])
            w = w[cut:]
            ww = F.width(w, key)
        cur.append([x, w, key, col, link])
        x += ww
    if cur:
        lines.append(cur)
    out = []
    for ln in lines:
        merged = []
        for x, t, k, c, li in ln:
            if merged and merged[-1][2:] == [k, c, li]:
                merged[-1][1] += t
            else:
                merged.append([x, t, k, c, li])
        out.append([(int(x0 + m[0]), m[1], m[2], m[3], m[4]) for m in merged])
    return out


def layout(note, F, width=TEXT_W, nxt=""):
    """A note ({path, text, mtime, truncated}) -> (lines, links)."""
    L, links = [], []
    lh = F.lh
    text = note.get("text", "")
    cut = note.get("truncated") or len(text) > MAX_SHOW
    text = text[:MAX_SHOW]
    fm, body = split_front(text)
    bl = blocks(body)
    title = stem(note["path"])
    if bl and bl[0][0] == "h" and bl[0][1][0] == 1:            # the note's own # title
        title = bl[0][1][1]
        bl = bl[1:]

    def gap(h):
        L.append(Line(h))

    def para(rs, color=BODY, x0=0, deco=None, keymap=None, h=None):
        for r in wrap(F, rs, width - x0, color, x0, keymap):
            L.append(Line(h or lh, r, deco))

    for r in wrap(F, [(title, "t", None)], width):
        L.append(Line(F.size + 10, r))
    rows = front_rows(fm)
    if rows:
        gap(4)
        kw = min(84, max(F.width(k, "k") for k, _ in rows[:FM_LINES]) + 10)
        for k, v in rows[:FM_LINES]:
            vr = wrap(F, [(v or "–", "k", None)], width - kw - 8, DIM, 8 + kw)[:2]
            for j, r in enumerate(vr):
                L.append(Line(15, ([(8, k, "k", DIM, None)] if j == 0 else []) + r, "bar"))
        if len(rows) > FM_LINES:
            L.append(Line(15, [(8, "+%d more" % (len(rows) - FM_LINES), "k", DIM, None)], "bar"))
    gap(10)

    for kind, val in bl:
        if kind == "h":
            n, t = val
            gap(8 if n > 2 else 10)
            key = "h1" if n <= 1 else "h"
            for r in wrap(F, [(x[0], key if x[2] is None else "h", x[2]) for x in runs(t, links)], width,
                          WHITE if n <= 3 else MID, 0, {"r": key, "b": key, "i": key}):
                L.append(Line(lh + (3 if n <= 1 else 1), r, anchor=t.casefold()))
            gap(2)
        elif kind == "p":
            para(runs(val, links))
            gap(7)
        elif kind == "li":
            depth, mark, t = val
            ind = 16 + 14 * depth
            rs = wrap(F, runs(t, links), width - ind, DIM if mark == "[x]" else BODY, ind)
            for j, r in enumerate(rs):
                lead = []
                if j == 0:
                    key = "s" if mark[0].isdigit() or mark.startswith("[") else "r"
                    mw = F.width(mark, key)
                    lead = [(int(ind - 4 - mw), mark, key, MID, None)]
                L.append(Line(lh, lead + r))
            gap(3)
        elif kind in ("quote", "callout"):
            if kind == "callout":
                ctype, ctitle, lines_ = val
                head = ctitle or ctype.capitalize()
                for r in wrap(F, [(head, "sb", None)], width - 12, WHITE, 12):
                    L.append(Line(18, r, "cbar"))
            else:
                lines_ = val
            for q in " \n".join(lines_).split("\n\n") if lines_ else []:
                para(runs(q.replace(" \n", " "), links), MID, 12, "cbar" if kind == "callout" else "qbar",
                     {"r": "i", "i": "r"})
            gap(8)
        elif kind == "code":
            mw = F.width("M", "c") or 7
            cols = max(10, int((width - 8) // mw))
            for src in val or [""]:
                src = src or " "
                while src:
                    L.append(Line(15, [(8, src[:cols], "c", (200, 220, 200), None)], "code"))
                    src = src[cols:]
            gap(8)
        elif kind == "table":
            for j, cells in enumerate(val):
                rs = []
                for c in cells:
                    if rs:
                        rs.append(("  ·  ", "x", None))
                    rs.extend((t, "b" if j == 0 else st, li) for t, st, li in runs(c, links))
                for r in wrap(F, rs, width - 8, WHITE if j == 0 else BODY, 8, {"r": "s", "b": "sb", "i": "s"}):
                    L.append(Line(17, r, "code"))
            gap(8)
        elif kind == "rule":
            gap(4)
            L.append(Line(9, deco="rule"))
            gap(4)

    gap(6)
    L.append(Line(9, deco="rule"))
    words = len(body.split())
    end = "%d word%s" % (words, "" if words == 1 else "s")
    if note.get("mtime"):
        end += " · changed " + fmt_date(note["mtime"])
    if cut:
        end += " · cut short: longer than the reader shows"
    for r in wrap(F, [(end, "k", None)], width, DIM):
        L.append(Line(16, r))
    if nxt:
        t = nxt
        while t and F.width(t + "…", "s") > width - 80:
            t = t[:-1]
        if t != nxt:
            t = t.rstrip() + "…"
        L.append(Line(18, [(0, "next", "sb", MID, None), (40, t, "s", WHITE, None),
                           (width - 30, "right", "k", DIM, None)]))
    gap(10)
    return L, links


# ---------------------------------------------------------------- the reader app
class Reader:
    def __init__(self, app, vault=None):
        self.app = app
        self.v = vault or vaultread.open_vault()
        self.size = SIZES[0]
        self.F = Fonts(self.size)
        self.pos = {}                           # path -> top line, until the app quits
        self.flash = ("", 0.0)

    # -- talking to the vault, with a screen while it works
    def fetch(self, label, fn, *args):
        """Run fn in the background with a quiet 'label…' screen. Returns its
        result, or None when you went back: esc while it works, or from the
        screen that says why the vault couldn't answer (it offers a retry)."""
        app = self.app

        def job():
            try:
                return "ok", fn(*args)
            except vaultread.VaultError as e:
                return e.kind, e.msg
        while app.running:
            box = app.background(job)
            t0, drawn = time.time(), False
            while app.running and not box["done"]:
                if not drawn and time.time() - t0 > 0.15:
                    app.clear()
                    app.title("vault")
                    app.text(0, 70, label + "\u2026", size=14, color=MID, align="center", width=W)
                    app.hint("esc back")
                    app.show()
                    drawn = True
                if any(k.name in ("esc", "del") for k in app.keys(0.1)):
                    return None
            if not app.running:
                return None
            kind, val = box["result"] if "result" in box else ("error", box.get("error", "?"))
            if kind == "ok":
                return val
            if not self.trouble(kind, val):
                return None
        return None

    def trouble(self, kind, msg):
        """What went wrong, in words. True: try again."""
        app = self.app
        head = {"offline": "the vault isn't reachable",
                "setup": "reading isn't set up here",
                "refused": "the vault said no"}.get(kind, "something went wrong")
        why = {"offline": "Notes come over the mesh. Check Wi-Fi and Tailscale, then try again.",
               "setup": "Run apps/notes/install.sh from the Mac: it makes the read key and its helper."
               }.get(kind, "")
        while app.running:
            app.clear()
            app.title("vault")
            app.text(10, 46, head, size=15, color=WHITE)
            app.text(10, 70, fit(app, msg, W - 20, 12), size=12, color=MID)
            y = 92
            for ln in app.wrap(why, width=W - 20, size=12)[:3] if why else []:
                app.text(10, y, ln, size=12, color=MID)
                y += 16
            app.hint("enter try again \u00b7 esc back" if kind != "refused" else "esc back")
            app.show()
            for k in app.keys(0.5):
                if k.name == "enter" and kind != "refused":
                    return True
                if k.name in ("esc", "del", "enter"):
                    return False
        return False

    def say(self, msg):
        self.flash = (msg, time.time())

    def flashed(self, secs=3.0):
        msg, at = self.flash
        return msg if msg and time.time() - at < secs else ""

    # -- the folder browser
    def browse(self, folder=""):
        app = self.app
        old, app.esc_quits = app.esc_quits, False
        try:
            data = self.fetch("opening " + (posixpath.basename(folder) or "the vault"), self.v.list, folder)
            if data is None:
                return
            sel = 0
            while app.running:
                items = [("dir", f) for f in data.get("folders", [])] + [("note", n) for n in data.get("notes", [])]
                sel = max(0, min(sel, len(items) - 1))
                rows, sub = [], ""
                for kind, it in items:
                    if kind == "dir":
                        rows.append((it["name"] + "/", str(it.get("n", "")), DIM))
                    else:
                        rows.append((stem(it["name"]), fmt_date(it.get("mtime")), DIM))
                if items:
                    kind, it = items[sel]
                    if kind == "dir":
                        n = it.get("n", 0)
                        sub = "folder · %d inside" % n + (" · changed " + fmt_date(it["mtime"])
                                                                if it.get("mtime") else "")
                    else:
                        sub = "%s · changed %s" % (fmt_size(it.get("size", 0)), fmt_date(it.get("mtime")))
                app.clear()
                nn = len(data.get("notes", []))
                app.title(fit_left(app, folder or "vault", W - 90),
                          right="%d note%s" % (nn, "" if nn == 1 else "s") if nn else "")
                if items:
                    house_list(app, rows, sel, sub)
                else:
                    app.text(10, 60, "nothing here to read", size=13, color=MID)
                fm = self.flashed()
                app.hint(fm or "enter open · tab search · r recent · ? help")
                app.show()
                for k in app.keys(0.5 if fm else 1.0):
                    n = k.name
                    if n == "up" and items:
                        sel = (sel - 1) % len(items)
                    elif n == "down" and items:
                        sel = (sel + 1) % len(items)
                    elif n in ("left", "pageup"):
                        sel = max(0, sel - 5)
                    elif n in ("right", "pagedown"):
                        sel = min(max(0, len(items) - 1), sel + 5)
                    elif n == "enter" and items:
                        kind, it = items[sel]
                        path = posixpath.join(folder, it["name"]) if folder else it["name"]
                        if kind == "dir":
                            self.browse(path)
                        else:
                            seq = [posixpath.join(folder, x["name"]) if folder else x["name"]
                                   for _, x in items if _ == "note"]
                            last = self.read(path, seq=seq)
                            if last in seq:                     # follow the reader around
                                sel = len(data.get("folders", [])) + seq.index(last)
                    elif n == "tab" or n == "/":
                        self.search()
                    elif n == "r" and not (k.ctrl or k.alt):
                        self.recent()
                    elif n in ("?", "help"):
                        app.message(ABOUT, title="read", keys=KEYS_BROWSE)
                    elif n in ("esc", "del"):
                        return
        finally:
            app.esc_quits = old

    # -- lists of notes: recent, search hits
    def note_list(self, title, right, entries, find=None):
        """entries: [(path, right column, subtitle)]. enter reads, left/right walk them."""
        app = self.app
        sel = 0
        seq = [e[0] for e in entries]
        while app.running:
            rows = [(stem(p), r, DIM) for p, r, _ in entries]
            app.clear()
            app.title(title, right=right)
            house_list(app, rows, sel, entries[sel][2] if entries else "")
            app.hint("enter read · esc back")
            app.show()
            for k in app.keys(1.0):
                if k.name == "up":
                    sel = (sel - 1) % len(rows)
                elif k.name == "down":
                    sel = (sel + 1) % len(rows)
                elif k.name in ("left", "pageup"):
                    sel = max(0, sel - 5)
                elif k.name in ("right", "pagedown"):
                    sel = min(len(rows) - 1, sel + 5)
                elif k.name == "enter":
                    last = self.read(seq[sel], seq=seq, find=find)
                    if last in seq:
                        sel = seq.index(last)
                elif k.name in ("?", "help"):
                    app.message("", title=title, keys=[("up/down", "move"), ("enter", "read"),
                                                       ("left/right", "a page up / down")])
                elif k.name in ("esc", "del"):
                    return

    def recent(self):
        data = self.fetch("finding what changed", self.v.recent)
        if data is None:
            return
        notes = data.get("notes", [])
        if not notes:
            self.app.message("The vault has no notes yet.", title="recent")
            return
        self.note_list("recent", "%d notes" % len(notes),
                       [(n["path"], fmt_date(n.get("mtime")), folder_of(n["path"]) or "top of the vault")
                        for n in notes])

    def search(self):
        app = self.app
        q = app.input("search the vault")
        if not q or not q.strip():
            return
        q = " ".join(q.split())[:100]
        data = self.fetch("searching", self.v.search, q)
        if data is None:
            return
        hits = data.get("hits", [])
        if not hits:
            app.message("Nothing in the vault mentions “%s”." % q, title="search")
            return
        n = "%d%s found" % (len(hits), "+" if data.get("more") else "")
        self.note_list("search", n, [(h["path"], folder_of(h["path"]).split("/")[-1],
                                      h.get("line") or folder_of(h["path"]) or "top of the vault")
                                     for h in hits], find=q.split()[0])

    # -- the reader
    def read(self, path, seq=None, find=None, anchor=None):
        """Read path; left/right walk seq. Returns the path open last."""
        app = self.app
        old, app.esc_quits = app.esc_quits, False
        seq = seq or [path]
        show_hint = True
        try:
            while app.running and path:
                note = self.fetch("opening " + stem(path), self.v.read, path)
                if note is None:
                    return path
                i = seq.index(path) if path in seq else -1
                nxt = stem(seq[i + 1]) if 0 <= i < len(seq) - 1 else ""
                L, links = layout(note, self.F, TEXT_W, nxt)
                top = self._start(path, L, find, anchor)
                find = anchor = None
                go = None
                while app.running and go is None:
                    fm = self.flashed()
                    vb = H - 18 if (show_hint or fm) else H - 2
                    end = self.draw_page(path, L, top, vb)
                    if fm:
                        app.hint(fm)
                    elif show_hint:
                        app.hint("space page · enter links · ? keys")
                    app.show()
                    for k in app.keys(0.5 if fm else 1.0):
                        n = k.name
                        if n not in ("?", "help"):
                            show_hint = False
                        if n == "down":
                            top = min(top + 1, self._last_top(L, H - 2))
                        elif n == "up":
                            top = max(0, top - 1)
                        elif n in ("space", "pagedown"):
                            top = min(max(top + 1, end - 1 if end - 1 > top else end), self._last_top(L, H - 2))
                        elif n in ("del", "pageup"):
                            top = self._page_back(L, top, H - 2)
                        elif n == "home":
                            top = 0
                        elif n == "end":
                            top = self._last_top(L, H - 2)
                        elif n == "right":
                            if 0 <= i < len(seq) - 1:
                                go = ("go", seq[i + 1])
                            else:
                                self.say("that's the last one")
                        elif n == "left":
                            if i > 0:
                                go = ("go", seq[i - 1])
                            else:
                                self.say("that's the first one")
                        elif n == "enter":
                            r = self.pick_link(path, L, links, top, end)
                            if r and r[0] == "here":
                                top = self._start(path, L, None, r[1])
                            elif r:
                                self.pos[path] = top
                                self.read(r[0], anchor=r[1])
                        elif n == "t":
                            self.size = SIZES[(SIZES.index(self.size) + 1) % len(SIZES)]
                            frac = top / max(1, len(L))
                            self.F = Fonts(self.size)
                            L, links = layout(note, self.F, TEXT_W, nxt)
                            top = min(int(frac * len(L)), self._last_top(L, H - 2))
                        elif n == "tab" or n == "/":
                            self.pos[path] = top
                            self.search()
                        elif n in ("?", "help"):
                            app.message("", title="reading", keys=KEYS_READ)
                        elif n == "esc":
                            go = ("back",)
                        if go:
                            break
                    self.pos[path] = top
                if go is None or go[0] == "back":
                    return path
                path = go[1]
        finally:
            app.esc_quits = old
        return path

    def _start(self, path, L, find, anchor):
        last = self._last_top(L, H - 2)
        if anchor:
            a = anchor.casefold().strip()
            for i, ln in enumerate(L):
                if ln.anchor and (ln.anchor == a or ln.anchor.startswith(a)):
                    return max(0, min(i, last))
        if find:
            q = find.casefold()
            for i, ln in enumerate(L):
                if q in ln.plain.casefold():
                    return max(0, min(i - 1, last))
        return max(0, min(self.pos.get(path, 0), last))

    @staticmethod
    def _last_top(L, bottom, y0=Y0):
        h, i = 0, len(L)
        while i > 0 and h + L[i - 1].h <= bottom - y0:
            h += L[i - 1].h
            i -= 1
        return i

    @staticmethod
    def _page_back(L, top, bottom, y0=Y0):
        h, i = 0, top
        while i > 0 and h + L[i - 1].h <= bottom - y0:
            h += L[i - 1].h
            i -= 1
        return max(0, i + 1 if i < top - 1 else i)

    def draw_page(self, path, L, top, bottom):
        """Title bar, then the text from line top. Returns the index after the last line drawn."""
        app, F = self.app, self.F
        app.clear()
        total = sum(ln.h for ln in L) or 1
        y, i = Y0, top
        while i < len(L) and (y + L[i].h <= bottom or i == top):
            y += L[i].h
            i += 1
        seen = sum(ln.h for ln in L[:i])
        rest = L[i:]
        pct = "end" if not any(ln.runs or ln.deco for ln in rest) else "%d%%" % (100 * seen // total)
        app.title(fit_left(app, folder_of(path) or "vault", W - 70), right=pct)
        y, i = Y0, top
        while i < len(L) and (y + L[i].h <= bottom or i == top):
            ln = L[i]
            if ln.deco == "bar":
                app.rect(X0, y, 2, ln.h, fill=DIM)
            elif ln.deco == "qbar":
                app.rect(X0, y, 1, ln.h, fill=MID)
            elif ln.deco == "cbar":
                app.rect(X0, y, 2, ln.h, fill=(110, 95, 20))
            elif ln.deco == "code":
                app.rect(X0 + 2, y, 1, ln.h, fill=(70, 90, 70))
            elif ln.deco == "rule":
                app.line(X0, y + 4, X0 + TEXT_W, y + 4, DIM)
            if ln.runs:
                base = y + max(F[r[2]].getmetrics()[0] for r in ln.runs)
                for x, s, key, col, link in ln.runs:
                    put(app, X0 + x, base, s, F[key], col)
                    if link is not None and s.strip():
                        lw = F.width(s.rstrip(), key)
                        app.line(X0 + x, base + 2, X0 + x + int(lw), base + 2, (150, 125, 10))
            y += ln.h
            i += 1
        return i

    # -- links
    def pick_link(self, path, L, links, top, end):
        """enter in the reader: the links on this page (or the note's, if the
        page has none). Returns (path, anchor), ('here', anchor) or None."""
        on_page = []
        for ln in L[top:end]:
            for li in sorted(ln.links):
                if li not in on_page:
                    on_page.append(li)
        pool = on_page or list(range(len(links)))
        if not pool:
            self.say("no links in this note")
            return None
        labels = [links[li][2] + ("  (web)" if links[li][0] == "web" else "") for li in pool]
        j = self.app.menu(labels, title="links on this page" if on_page else "links in this note")
        if j is None:
            return None
        return self.resolve(path, *links[pool[j]][:2])

    def resolve(self, here, kind, target):
        if kind == "web":
            self.say("web links don't open here: " + target[:40])
            return None
        if kind == "wiki":
            name, _, anchor = target.partition("#")
            anchor = anchor.split("^")[0].strip() or None
            name = name.strip()
            if not name:
                return ("here", anchor) if anchor else None
            paths = self.fetch("finding " + name, self.v.find, name)
            if paths is None:
                return None
            if not paths:
                self.say("no note called “%s”" % name[:30])
                return None
            mine = [p for p in paths if folder_of(p) == folder_of(here)]
            return (mine or paths)[0], anchor
        url, _, anchor = urllib.parse.unquote(target).partition("#")
        if not url:
            return ("here", anchor) if anchor else None
        if not url.lower().endswith(".md"):
            url += ".md"
        rel = posixpath.normpath(posixpath.join(folder_of(here), url)) if not url.startswith("/") else url.lstrip("/")
        if rel.startswith("../") or rel == "..":
            self.say("that link points outside the vault")
            return None
        return rel, anchor or None


def put(app, x, base, s, font, color):
    app.draw.text((x, base), s, font=font, fill=color, anchor="ls")
    app._texts.append((int(x), int(base), s))


def run(app):
    """The reader from the notes home list."""
    r = Reader(app)
    r.browse("")
