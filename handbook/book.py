"""The handbook's text: load the chapters from book/ and lay them out as screen lines.

book/<NN-part>/_part.md     part title, one-line subtitle, optional introduction
book/<NN-part>/<NN-slug>.md one chapter; the slug (without NN-) is its id

A chapter file starts with a small header between --- lines:

    title: Sub-GHz remotes
    sub: Garage doors, gates and doorbells
    kit: CC1101 cap
    apps: subghz
    see: modulation, rolling-codes
    facts:
      Band: 315 / 433.92 MHz
      Modulation: OOK

and the body is a small Markdown subset: paragraphs, ## headings, - bullets,
1. numbered steps, > asides, ``` code blocks, ![caption](file.png) figures
(from book/fig/), and inline *italic*, **bold** and `code`. A heading called
"Try it" starts the exercise at the end.
"""
import os
import re

from PIL import Image, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
BOOK = os.path.join(HERE, "book")
FIG = os.path.join(BOOK, "fig")
FONTS = os.path.join(HERE, "fonts")
MONO_DIRS = [os.path.join(HERE, "..", "sdk", "fonts"), os.path.expanduser("~/.local/share/cp0/fonts"),
             "/usr/share/fonts/truetype/dejavu"]

WHITE, MID, DIM, ACCENT = (255, 255, 255), (160, 160, 160), (90, 90, 90), (255, 214, 10)
BODY = (232, 232, 228)
MAX_FIG_H = 124                             # tallest figure that fits under the title bar                      # body text: a touch softer than pure white


# ---------------------------------------------------------------- loading
class Chapter:
    def __init__(self, cid, part, path, meta, body):
        self.id, self.part, self.path, self.body = cid, part, path, body
        self.title = meta.get("title", cid)
        self.sub = meta.get("sub", "")
        self.kit = meta.get("kit", "")
        self.apps = meta.get("apps", "")
        self.see = [s.strip() for s in meta.get("see", "").split(",") if s.strip()]
        self.facts = meta.get("facts", [])
        self.intro = False

    def text(self):
        """Everything searchable, lower-cased."""
        f = " ".join("%s %s" % kv for kv in self.facts)
        return " ".join((self.title, self.sub, self.kit, self.apps, f, self.body)).lower()


class Part:
    def __init__(self, pid, meta):
        self.id = pid
        self.title = meta.get("title", pid)
        self.sub = meta.get("sub", "")
        self.chapters = []


def _front(raw):
    """Split a file into (meta dict, body)."""
    meta, body = {}, raw
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        if end > 0:
            head, body = raw[3:end], raw[end + 4:]
            key = None
            for ln in head.splitlines():
                if not ln.strip():
                    continue
                if ln.startswith((" ", "\t")) and key == "facts":
                    k, _, v = ln.strip().partition(":")
                    meta["facts"].append((k.strip(), v.strip()))
                    continue
                key, _, v = ln.partition(":")
                key = key.strip()
                if key == "facts":
                    meta["facts"] = []
                else:
                    meta[key] = v.strip()
    return meta, body.strip("\n")


def _slug(fname):
    return re.sub(r"^\d+[-_ ]*", "", os.path.splitext(fname)[0])


def load(root=BOOK):
    """Return (parts, chapters_in_reading_order, {id: chapter})."""
    parts, order, index = [], [], {}
    if not os.path.isdir(root):
        return parts, order, index
    for d in sorted(os.listdir(root)):
        pdir = os.path.join(root, d)
        if not os.path.isdir(pdir) or d == "fig":
            continue
        meta, body = {}, ""
        pf = os.path.join(pdir, "_part.md")
        if os.path.exists(pf):
            with open(pf, encoding="utf-8") as f:
                meta, body = _front(f.read())
        part = Part(_slug(d), meta)
        if body.strip():
            meta2 = {"title": "About this part", "sub": part.sub}
            intro = Chapter(part.id + "-intro", part, pf, meta2, body)
            intro.intro = True
            part.chapters.append(intro)
        for fn in sorted(os.listdir(pdir)):
            if not fn.endswith(".md") or fn.startswith("_"):
                continue
            p = os.path.join(pdir, fn)
            with open(p, encoding="utf-8") as f:
                meta, body = _front(f.read())
            ch = Chapter(_slug(fn), part, p, meta, body)
            part.chapters.append(ch)
        if part.chapters:
            parts.append(part)
            for ch in part.chapters:
                order.append(ch)
                index[ch.id] = ch
    return parts, order, index


# ---------------------------------------------------------------- blocks
def blocks(body):
    """Body text -> [(kind, payload)]: p h li ol quote code img."""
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
        if s.startswith("```"):
            flush()
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i].rstrip())
                i += 1
            out.append(("code", code))
        elif not s:
            flush()
        elif s.startswith("#"):
            flush()
            out.append(("h", s.lstrip("#").strip()))
        elif s.startswith("![") and "](" in s:
            flush()
            m = re.match(r"!\[(.*?)\]\((.*?)\)", s)
            if m:
                out.append(("img", (m.group(2), m.group(1))))
        elif s.startswith(">"):
            flush()
            q = [s.lstrip(">").strip()]
            while i + 1 < len(lines) and lines[i + 1].strip().startswith(">"):
                i += 1
                q.append(lines[i].strip().lstrip(">").strip())
            out.append(("quote", " ".join(x for x in q if x)))
        elif re.match(r"^[-*] ", s) or re.match(r"^\d+[.)] ", s):
            flush()
            num = re.match(r"^(\d+)[.)] ", s)
            text = s[num.end():] if num else s[2:]
            while i + 1 < len(lines) and lines[i + 1].startswith(("  ", "\t")) and lines[i + 1].strip() \
                    and not re.match(r"^\s*([-*]|\d+[.)]) ", lines[i + 1]):
                i += 1
                text += " " + lines[i].strip()
            out.append(("ol", (num.group(1), text)) if num else ("li", text))
        else:
            para.append(s)
        i += 1
    flush()
    return out


_INLINE = re.compile(r"(\*\*.+?\*\*|\*[^*\s][^*]*?\*|`[^`]+`)")


def runs(text):
    """Inline markup -> [(text, style)] with style r/b/i/m."""
    out = []
    for piece in _INLINE.split(text):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            out.append((piece[2:-2], "b"))
        elif piece.startswith("`") and piece.endswith("`") and len(piece) > 2:
            out.append((piece[1:-1], "m"))
        elif piece.startswith("*") and piece.endswith("*") and len(piece) > 2:
            out.append((piece[1:-1], "i"))
        else:
            out.append((piece, "r"))
    return out


def plain(text):
    return "".join(t for t, _ in runs(text))


# ---------------------------------------------------------------- fonts + layout
class Fonts:
    """The reading fonts at one body size. Keys: r b i (serif), m (mono),
    h (heading), t (chapter title), s (small sans), sb (small sans bold)."""

    def __init__(self, size=15):
        self.size = size
        self._f = {
            "r": self._load("Serif-Regular.ttf", size),
            "b": self._load("Serif-Semibold.ttf", size),
            "i": self._load("Serif-Italic.ttf", size),
            "m": self._mono(size - 2),
            "c": self._mono(12),                 # code blocks: fixed, ~38 columns at any size
            "h": self._load("Sans-Bold.ttf", size),
            "t": self._load("Sans-Bold.ttf", size + 5),
            "s": self._load("Sans-Regular.ttf", 12),
            "sb": self._load("Sans-Bold.ttf", 12),
            "k": self._load("Sans-Regular.ttf", 11),
        }
        self.lh = size + 6                   # body line height
        self._w = {}                         # (text, font key) -> width
        self._measure = Image.new("L", (1, 1))
        from PIL import ImageDraw
        self._d = ImageDraw.Draw(self._measure)

    @staticmethod
    def _load(name, size):
        try:
            return ImageFont.truetype(os.path.join(FONTS, name), size)
        except OSError:
            return Fonts._mono(size)

    @staticmethod
    def _mono(size):
        for d in MONO_DIRS:
            for n in ("JetBrainsMono-Regular.ttf", "DejaVuSansMono.ttf"):
                p = os.path.join(d, n)
                if os.path.exists(p):
                    return ImageFont.truetype(p, size)
        return ImageFont.load_default()

    def __getitem__(self, k):
        return self._f[k]

    def width(self, s, k):
        key = (s, k)
        w = self._w.get(key)
        if w is None:
            w = self._w[key] = self._d.textlength(s, font=self._f[k])
        return w


class Line:
    """One screen line: h px tall, runs [(x, text, font_key, colour)], deco
    is None or 'rule' / 'bar' / 'tbar' (left bars) / 'img'."""
    __slots__ = ("h", "runs", "deco", "img", "plain", "pad")

    def __init__(self, h, runs_=None, deco=None, img=None, pad=0):
        self.h, self.runs, self.deco, self.img, self.pad = h, runs_ or [], deco, img, pad
        self.plain = "".join(r[1] for r in self.runs)


def wrap_runs(fonts, rs, width, color=BODY, x0=0, style_map=None):
    """Greedy word wrap over styled runs. Returns [[(x, text, key, colour)]]."""
    style_map = style_map or {}
    words = []                                  # (text, key, colour, is_space)
    for text, st in rs:
        key = style_map.get(st, st)
        col = color
        for tok in re.split(r"(\s+)", text):
            if tok:
                words.append((" " if tok.isspace() else tok, key, col, tok.isspace()))
    lines, cur, x = [], [], 0.0
    for w, key, col, sp in words:
        ww = fonts.width(w, key)
        if sp:
            if cur:
                cur.append([x, w, key, col])
                x += ww
            continue
        if cur and x + ww > width:
            while cur and cur[-1][1] == " ":
                cur.pop()
            lines.append(cur)
            cur, x = [], 0.0
        while ww > width and len(w) > 1:            # a word wider than the line
            cut = len(w)
            while cut > 1 and fonts.width(w[:cut], key) > width:
                cut -= 1
            lines.append([[0, w[:cut], key, col]])
            w = w[cut:]
            ww = fonts.width(w, key)
        cur.append([x, w, key, col])
        x += ww
    if cur:
        lines.append(cur)
    out = []
    for ln in lines:                            # merge neighbours with the same style
        merged = []
        for x, t, k, c in ln:
            if merged and merged[-1][2] == k and merged[-1][3] == c:
                merged[-1][1] += t
            else:
                merged.append([x, t, k, c])
        out.append([(int(x0 + m[0]), m[1], m[2], m[3]) for m in merged])
    return out


def layout(ch, fonts, width, position="", see_titles=None, next_title=""):
    """Lay a chapter out into a list of Lines, width px wide (x from 0)."""
    L = []
    lh = fonts.lh

    def para(text, color=BODY, x0=0, w=None, deco=None, key_map=None):
        for r in wrap_runs(fonts, runs(text), (w or width) - x0, color, x0, key_map):
            L.append(Line(lh, r, deco))

    def gap(h):
        L.append(Line(h))

    # opener
    if position:
        L.append(Line(16, [(0, position, "k", MID)]))
    for r in wrap_runs(fonts, [(ch.title, "t")], width):
        L.append(Line(fonts.size + 10, r))
    if ch.sub:
        for r in wrap_runs(fonts, [(ch.sub, "i")], width, MID):
            L.append(Line(lh, r))
    if ch.facts:
        gap(6)
        kw = min(96, max(fonts.width(k, "k") for k, _ in ch.facts) + 10)
        for k, v in ch.facts:
            rows = wrap_runs(fonts, [(v, "s")], width - kw - 8, WHITE, 8 + kw)
            for j, r in enumerate(rows):
                lead = [(8, k, "k", MID)] if j == 0 else []
                L.append(Line(16, lead + r, "bar"))
    gap(10)

    in_try = False
    for kind, val in blocks(ch.body):
        deco = "tbar" if in_try else None
        if kind == "h":
            if val.strip().lower().rstrip(".:") in ("try it", "try this"):
                in_try = True
                gap(8)
                L.append(Line(9, deco="rule"))
                L.append(Line(lh + 2, [(0, "Try it", "h", ACCENT)]))
                needs = []
                if ch.kit:
                    needs.append(("needs", ch.kit))
                if ch.apps:
                    needs.append(("apps", ch.apps))
                for k, v in needs:
                    rows = wrap_runs(fonts, [(v, "s")], width - 48, MID, 48)
                    for j, r in enumerate(rows):
                        L.append(Line(16, ([(0, k, "k", DIM)] if j == 0 else []) + r))
                if needs:
                    gap(6)
                continue
            gap(8)
            for r in wrap_runs(fonts, [(val, "h")], width, WHITE):
                L.append(Line(lh + 1, r, deco))
            gap(2)
        elif kind == "p":
            para(val, deco=deco)
            gap(7)
        elif kind in ("li", "ol"):
            mark, text = ("•", val) if kind == "li" else (val[0] + ".", val[1])
            rows = wrap_runs(fonts, runs(text), width - 16, BODY, 16)
            for j, r in enumerate(rows):
                lead = [(2, mark, "r" if kind == "li" else "s", MID)] if j == 0 else []
                L.append(Line(lh, lead + r, deco))
            gap(3)
        elif kind == "quote":
            rows = wrap_runs(fonts, runs(val), width - 12, MID, 12,
                             {"r": "i", "i": "r"})
            for r in rows:
                L.append(Line(lh, r, "qbar"))
            gap(8)
        elif kind == "code":
            mw = fonts.width("M", "c") or 7
            cols = max(10, int((width - 8) // mw))
            for src in val:
                src = src or " "
                while src:
                    L.append(Line(15, [(8, src[:cols], "c", (200, 220, 200))], "code"))
                    src = src[cols:]
            gap(8)
        elif kind == "img":
            fn, cap = val
            try:
                im = Image.open(os.path.join(FIG, fn)).convert("RGB")
                if im.width > width:
                    im = im.resize((width, im.height * width // im.width))
                if im.height > MAX_FIG_H:                  # must fit one page
                    im = im.resize((im.width * MAX_FIG_H // im.height, MAX_FIG_H))
                L.append(Line(im.height + 4, deco="img", img=im))
            except OSError:
                L.append(Line(lh, [(0, "[figure %s missing]" % fn, "k", DIM)]))
            if cap:
                for r in wrap_runs(fonts, runs(cap), width, MID, 0, {"r": "k", "i": "k", "b": "k"}):
                    L.append(Line(15, r))
            gap(8)

    # the end
    gap(6)
    L.append(Line(9, deco="rule"))
    if see_titles:
        L.append(Line(18, [(0, "see also", "sb", MID), (70, "s to open", "k", DIM)]))
        for t in see_titles:
            for r in wrap_runs(fonts, [(t, "s")], width - 12, WHITE, 12):
                L.append(Line(17, r))
        gap(4)
    if next_title:
        t = next_title
        while t and fonts.width(t + "\u2026", "s") > width - 80:
            t = t[:-1]
        if t != next_title:
            t = t.rstrip() + "\u2026"
        L.append(Line(18, [(0, "next", "sb", MID), (40, t, "s", WHITE),
                           (width - 30, "right", "k", DIM)]))
    gap(10)
    return L
