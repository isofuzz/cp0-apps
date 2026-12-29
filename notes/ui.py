"""The notes app's screen: a type picker and a calm editor, in the house style.

cp0-notes runs this when it is started with no arguments (from the launcher).
The keys are the ones the old line-based terminal UI had:

  home     i / d / l (the type keys in types.json) write that kind of note,
           r reads the vault (reader.py: folders, search, recent; read only,
           nothing kept on the card), s sends the outbox now,
           q / esc / ctrl c / ctrl d quit.
  title    enter goes on to the text; empty means the time (log) or a timestamp.
  text     a line with just "." saves, so does ctrl d; a line with just "!x"
           throws the note away, so does ctrl c.

What is new: arrows move the cursor anywhere, text wraps softly, and Esc goes
back to the list keeping a draft. Drafts (one per note type) live in the
outbox's .drafts/ folder, which sync never ships and the agent's cloud turns
can't see. They are written every few seconds while you type and whenever you
leave the editor, so neither Esc nor a quit loses anything. Pressing the type's
key again continues its draft.

Dictation: tab in the editor records and tab again writes the words in at the
cursor; tab on the home list starts a voice note of the picked type. The mic
streams to the voice server through the shared voiceapi module; the audio
stays in memory and is never written anywhere.

Only the visible lines are laid out; each paragraph's wrap and each word's
width are cached, so a long note stays quick on the Zero.
"""
import datetime as dt
import functools
import json
import os
import re
import threading
import time

import cp0
from PIL import Image, ImageDraw, ImageFont

W, H = cp0.W, cp0.H
WHITE, MID, DIM, BLACK, ACCENT = cp0.WHITE, cp0.MID, cp0.DIM, cp0.BLACK, cp0.ACCENT
HERE = os.path.dirname(os.path.realpath(__file__))
FONT_DIRS = [os.path.join(HERE, "fonts"), os.path.join(HERE, "..", "handbook", "fonts"),
             os.path.expanduser("~/apps/handbook/fonts")]
MONO_DIRS = [os.path.join(HERE, "..", "sdk", "fonts")] + cp0.FONT_DIRS

X0, TEXT_W = 12, W - 26                 # writing column (the handbook's)
Y0 = 31                                 # first line, under the title rule
BODY, HEAD = 15, 17                     # point sizes: text, title line
LH, HLH = 21, 24                        # line heights
AUTOSAVE = 3.0                          # s between draft writes while typing
FLASH = 6.0                             # s a "saved" line stays on the home screen
SHIFT_DIGITS = dict(zip("1234567890", "!@#$%^&*()"))
MAX_TAKE = 120                          # s of dictation in one go (voiceapi's max_secs)
RED = cp0.BAD
TOKEN = re.compile(r"\S+\s*|\s+")


# ---------------------------------------------------------------- fonts
def _font(names, size, dirs):
    for d in dirs:
        for n in names:
            p = os.path.join(d, n)
            if os.path.exists(p):
                return ImageFont.truetype(p, size)
    return None


class Fonts:
    """Source Serif for writing (the handbook's), JetBrains Mono if it's missing.
    Widths are cached per word: typing re-wraps one paragraph from cached widths."""

    def __init__(self):
        mono = lambda s: _font(["JetBrainsMono-Regular.ttf", "DejaVuSansMono.ttf"], s, MONO_DIRS) \
            or ImageFont.load_default()
        self.f = {"b": _font(["Serif-Regular.ttf"], BODY, FONT_DIRS) or mono(BODY - 1),
                  "h": _font(["Serif-Semibold.ttf"], HEAD, FONT_DIRS) or mono(HEAD - 2)}
        self._w = {}

    def width(self, s, k):
        key = (s, k)
        w = self._w.get(key)
        if w is None:
            if len(self._w) > 6000:
                self._w.clear()
            w = self._w[key] = self.f[k].getlength(s)
        return w


@functools.lru_cache(maxsize=1024)
def _words(s):
    return len(s.split())


# ---------------------------------------------------------------- drafts
def drafts_dir(nb):
    return os.path.join(nb.OUTBOX, ".drafts")


def _draft_path(nb, ntype):
    return os.path.join(drafts_dir(nb), re.sub(r"[^a-z0-9_-]", "_", ntype["name"].lower()) + ".json")


def load_draft(nb, ntype):
    try:
        with open(_draft_path(nb, ntype), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def save_draft(nb, ntype, data):
    path = _draft_path(nb, ntype)
    for _ in range(2):                  # sync may prune an empty .drafts/ in between
        try:
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            nb._write(path, json.dumps(data, ensure_ascii=False))
            return True
        except OSError:
            continue
    return False


def drop_draft(nb, ntype):
    try:
        os.remove(_draft_path(nb, ntype))
    except OSError:
        pass


def draft_words(d):
    return _words(d.get("body", "")) if d else 0


# ---------------------------------------------------------------- drawing helpers
class Lines:
    """Rendered text rows, kept: FreeType is most of a frame's cost on the Zero,
    and typing changes only the cursor's row."""

    def __init__(self, F):
        self.F, self._m = F, {}

    def put(self, app, x, base, s, k, color):
        key = (s, k)
        m = self._m.get(key)
        if m is None:
            if len(self._m) > 300:
                self._m.clear()
            font = self.F.f[k]
            asc, desc = font.getmetrics()
            im = Image.new("L", (max(1, int(font.getlength(s)) + 4), asc + desc + 2), 0)
            ImageDraw.Draw(im).text((0, asc), s, font=font, fill=255, anchor="ls")
            m = self._m[key] = (im, asc)
        im, asc = m
        app.img.paste(color, (int(x), int(base) - asc), im)
        app._texts.append((int(x), int(base), s))


def fit(app, s, w, size=11):
    if app.text_width(s, size) <= w:
        return s
    while s and app.text_width(s + "…", size) > w:
        s = s[:-1]
    return s + "…"


# ---------------------------------------------------------------- dictation
def voice():
    """The shared voiceapi module, or None when it isn't installed."""
    try:
        import voiceapi
        return voiceapi
    except ImportError:
        return None


# What Whisper makes up from silence or noise at the end of a take (the agent
# app drops the same sentences).
HALLUCINATED = re.compile(r"www\.|\bsubscribe\b|thanks? (you )?for watching|subtitles? by|"
                          r"transcri(bed|ption) by|amara\.org", re.I)


def unhallucinate(text):
    keep = [p for p in re.split(r"(?<=[.?!])\s+", (text or "").strip()) if not HALLUCINATED.search(p)]
    return " ".join(keep).strip()


def why(err):
    """A VoiceError's text -> a few words for the screen."""
    e = (err or "").lower()
    if "isn't set up" in e or "no voice token" in e:
        return "voice isn't set up on this device"
    if any(w in e for w in ("connect", "timed out", "timeout", "max retries", "resolution", "unreachable")):
        return "couldn't reach the voice server"
    if "no transcript" in e:
        return "the voice server didn't answer"
    if "401" in e or "403" in e:
        return "the voice server refused the token"
    return "couldn't write it down (%s)" % (err or "?")[:40]


class Dictation:
    """One take: the mic streams to the voice server from a thread while the
    screen keeps drawing. The audio lives only in voiceapi's memory."""

    def __init__(self, va):
        self.va = va
        self.ev = threading.Event()
        self.level, self.started = 0.0, None
        self.t0, self.t_stop, self.t_done = time.time(), None, None
        self.text = self.err = None
        self.done = self.cancelled = False
        threading.Thread(target=self._wake, daemon=True).start()
        threading.Thread(target=self._run, daemon=True).start()

    def _wake(self):                            # bring the GPU engine up while you talk
        try:
            self.va.wake()
        except Exception:  # noqa: BLE001
            pass

    def _start(self):
        self.started = time.time()

    def _level(self, lv):
        self.level = lv

    def _run(self):
        try:
            self.text, _ = self.va.transcribe_stream(stop=self.ev.is_set, on_level=self._level,
                                                     on_start=self._start, max_secs=MAX_TAKE)
        except Exception as e:  # noqa: BLE001  (VoiceError, or the mic failing)
            self.err = str(e) or type(e).__name__
        finally:
            self.t_done = time.time()
            self.done = True

    def stop(self):
        if self.t_stop is None:
            self.t_stop = time.time()
        self.ev.set()

    def cancel(self):
        self.cancelled = True
        self.stop()

    def secs(self):
        return (self.t_stop or time.time()) - (self.started or time.time())

    def wait(self, timeout):
        t = time.time() + timeout
        while not self.done and time.time() < t:
            time.sleep(0.05)
        return self.done


# ---------------------------------------------------------------- the editor
class Editor:
    """Blocks of text: the title line (when the type asks for one), then one
    block per paragraph of the body. The cursor is (block, column)."""

    def __init__(self, app, F, ntype, draft=None):
        self.app, self.F, self.t = app, F, ntype
        self.lines = Lines(F)
        self.titled = ntype.get("prompt") in ("title", "heading")
        self.first = 1 if self.titled else 0
        d = draft or {}
        body = d.get("body", "").split("\n")
        self.blocks = ([d.get("label", "")] if self.titled else []) + body
        b = d.get("block", self.first if (d and not self.titled) else 0)
        self.b = max(0, min(b, len(self.blocks) - 1))
        self.c = max(0, min(d.get("col", len(self.blocks[self.b])), len(self.blocks[self.b])))
        self.goal = None                    # x the cursor keeps when moving up/down
        self.top = (0, 0)                   # first visible (block, row)
        self._wrap = {}
        self.dirty, self.saved_at = False, time.time()

    # -- layout
    def kind(self, i):
        return "h" if self.titled and i == 0 else "b"

    def rows(self, i):
        """Start index of each screen row of block i."""
        s, k = self.blocks[i], self.kind(i)
        key = (s, k)
        r = self._wrap.get(key)
        if r is None:
            if len(self._wrap) > 2000:
                self._wrap.clear()
            r = self._wrap[key] = self._lay(s, k)
        return r

    def _lay(self, s, k):
        starts, x, w = [0], 0.0, self.F.width
        for m in TOKEN.finditer(s):
            tok = m.group()
            word = tok.rstrip()
            ww = w(word, k) if word else 0
            if x > 0 and x + ww > TEXT_W:
                starts.append(m.start())
                x = 0.0
            if ww > TEXT_W:                         # a word longer than the line
                for j, ch in enumerate(word):
                    cw = w(ch, k)
                    if x > 0 and x + cw > TEXT_W:
                        starts.append(m.start() + j)
                        x = 0.0
                    x += cw
                x += w(tok[len(word):], k)
            else:
                x += w(tok, k)
        return starts

    def row_of(self, i, col):
        r = self.rows(i)
        n = 0
        while n + 1 < len(r) and r[n + 1] <= col:
            n += 1
        return n

    def row_h(self, i, r):
        if self.titled and i == 0:
            return HLH + (6 if r == len(self.rows(0)) - 1 else 0)
        return LH

    def next_row(self, i, r):
        if r + 1 < len(self.rows(i)):
            return i, r + 1
        return (i + 1, 0) if i + 1 < len(self.blocks) else None

    def prev_row(self, i, r):
        if r > 0:
            return i, r - 1
        return (i - 1, len(self.rows(i - 1)) - 1) if i > 0 else None

    def follow(self, bottom):
        """Scroll so the cursor's row is on screen with a line of context above
        and below it (walks only the visible rows)."""
        cur = (self.b, self.row_of(self.b, self.c))
        i, r = self.top
        if i >= len(self.blocks) or r >= len(self.rows(i)):    # an edit shortened it
            self.top = cur
        if cur <= self.top:
            self.top = self.prev_row(*cur) or cur
            return
        nxt = self.next_row(*cur)
        h, at = self.row_h(*cur) + (self.row_h(*nxt) if nxt else 0), cur
        while True:
            p = self.prev_row(*at)
            if p is None or h + self.row_h(*p) > bottom - Y0:
                break
            h += self.row_h(*p)
            at = p
        if self.top < at:
            self.top = at

    # -- facts
    def label(self):
        return self.blocks[0] if self.titled else ""

    def body(self):
        return "\n".join(self.blocks[self.first:])

    def words(self):
        return sum(_words(s) for s in self.blocks[self.first:])

    def empty(self):
        return not self.label().strip() and not self.body().strip()

    def draft(self):
        return {"type": self.t["name"], "label": self.label(), "body": self.body(),
                "block": self.b, "col": self.c, "saved": time.strftime("%Y-%m-%dT%H:%M:%S")}

    # -- editing
    def x_of(self, i, col):
        r = self.rows(i)[self.row_of(i, col)]
        return self.F.f[self.kind(i)].getlength(self.blocks[i][r:col])

    def col_at(self, i, row, x):
        r = self.rows(i)
        a = r[row]
        b = r[row + 1] if row + 1 < len(r) else len(self.blocks[i])
        if row + 1 < len(r):
            b -= 1                                  # the space that ends a wrapped row
        s, f = self.blocks[i], self.F.f[self.kind(i)]
        lo, hi = a, max(a, b)                       # first column past x (widths only grow)
        while lo < hi:
            mid = (lo + hi) // 2
            if f.getlength(s[a:mid]) > x:
                hi = mid
            else:
                lo = mid + 1
        if lo > a and (lo > b or abs(f.getlength(s[a:lo - 1]) - x) <= abs(f.getlength(s[a:lo]) - x)):
            lo -= 1
        return min(lo, max(a, b))

    def move_v(self, d):
        if self.goal is None:
            self.goal = self.x_of(self.b, self.c)
        row = self.row_of(self.b, self.c)
        to = self.prev_row(self.b, row) if d < 0 else self.next_row(self.b, row)
        if to is None:
            self.c = 0 if d < 0 else len(self.blocks[self.b])
            return
        self.b = to[0]
        self.c = self.col_at(to[0], to[1], self.goal)

    def insert(self, s):
        t = self.blocks[self.b]
        self.blocks[self.b] = t[:self.c] + s + t[self.c:]
        self.c += len(s)

    def insert_spoken(self, text):
        """Put dictated text in at the cursor, joined to the paragraph: a space
        where it meets other words, a capital only where a sentence starts."""
        text = " ".join((text or "").split())
        if not text:
            return False
        t = self.blocks[self.b]
        before, after = t[:self.c], t[self.c:]
        if self.titled and self.b == 0:
            text = text.rstrip(".")
        prev = before.rstrip()
        w = text.split(" ", 1)[0]
        if prev and not prev.endswith((".", "!", "?", ":")):
            if w == "A" or (len(w) > 1 and w[1:].islower() and not w.startswith("I'")):
                text = text[0].lower() + text[1:]      # mid-sentence: "and then" not "And then"
        else:
            text = text[0].upper() + text[1:]
        if before and not before[-1].isspace():
            text = " " + text
        if after and not after[0].isspace() and after[0] not in ".,;:!?)":
            text += " "
        self.insert(text)
        self.dirty = True
        return True

    def to_end(self, new_para=False):
        """Cursor to the end of the text (a fresh paragraph if asked and the
        last one has words), skipping an empty title."""
        if self.titled and len(self.blocks) == 1:
            self.blocks.append("")
        self.b = len(self.blocks) - 1
        if new_para and self.b >= self.first and self.blocks[self.b].strip():
            self.blocks.append("")
            self.b += 1
        self.c = len(self.blocks[self.b])

    def newline(self):
        """Enter. Returns 'save' / 'cancel' for the sentinel lines, else None."""
        if self.titled and self.b == 0:             # the title is one line: on to the text
            if len(self.blocks) == 1:
                self.blocks.append("")
            self.b, self.c = 1, 0
            return None
        line = self.blocks[self.b].strip()
        if line in (".", "!x"):
            del self.blocks[self.b]
            if len(self.blocks) <= self.first:
                self.blocks.append("")
            self.b = min(self.b, len(self.blocks) - 1)
            self.c = len(self.blocks[self.b])
            return "save" if line == "." else "cancel"
        t = self.blocks[self.b]
        self.blocks[self.b:self.b + 1] = [t[:self.c], t[self.c:]]
        self.b, self.c = self.b + 1, 0
        return None

    def backspace(self):
        if self.c > 0:
            t = self.blocks[self.b]
            self.blocks[self.b] = t[:self.c - 1] + t[self.c:]
            self.c -= 1
        elif self.b > self.first:                   # join with the paragraph above
            prev = self.blocks[self.b - 1]
            self.blocks[self.b - 1] = prev + self.blocks[self.b]
            del self.blocks[self.b]
            self.b, self.c = self.b - 1, len(prev)
        elif self.titled and self.b == 1:           # at the text's start: back into the title
            self.b, self.c = 0, len(self.blocks[0])

    def delete(self):
        t = self.blocks[self.b]
        if self.c < len(t):
            self.blocks[self.b] = t[:self.c] + t[self.c + 1:]
        elif self.b + 1 < len(self.blocks) and self.b >= self.first:
            self.blocks[self.b] = t + self.blocks[self.b + 1]
            del self.blocks[self.b + 1]

    def key(self, k):
        """One key press. Returns 'save', 'cancel', 'back', 'help' or None."""
        n = k.name
        if k.ctrl and n == "d":
            return "save"
        if k.ctrl and n == "c":
            return "cancel"
        if n == "esc":
            return "back"
        if n == "help":
            return "help"
        if k.ctrl or k.alt:
            return None
        if n not in ("up", "down", "pageup", "pagedown"):
            self.goal = None
        if n == "enter":
            self.dirty = True
            return self.newline()
        if n == "up":
            self.move_v(-1)
        elif n == "down":
            self.move_v(1)
        elif n in ("pageup", "pagedown"):
            for _ in range(5):
                self.move_v(-1 if n == "pageup" else 1)
        elif n == "left":
            if self.c > 0:
                self.c -= 1
            elif self.b > 0:
                self.b -= 1
                self.c = len(self.blocks[self.b])
        elif n == "right":
            if self.c < len(self.blocks[self.b]):
                self.c += 1
            elif self.b + 1 < len(self.blocks):
                self.b, self.c = self.b + 1, 0
        elif n == "home":
            self.c = 0
        elif n == "end":
            self.c = len(self.blocks[self.b])
        elif n == "del":
            self.backspace()
            self.dirty = True
        elif n == "delete":
            self.delete()
            self.dirty = True
        else:
            ch = SHIFT_DIGITS.get(n, k.ch) if k.shift and n in SHIFT_DIGITS else k.ch
            if ch and ch.isprintable():
                self.insert(ch)
                self.dirty = True
        return None

    # -- drawing
    def head(self):
        name = self.t["name"]
        if self.t.get("mode") == "append-section":
            return name + " · today"
        return "new " + name

    def placeholder(self):
        if self.t.get("prompt") == "heading":
            return "heading, or enter for %s" % dt.datetime.now().strftime("%H:%M")
        return "title"

    def draw(self, hint, rec=None, phantom=""):
        """rec: the Dictation running (a red dot and a level meter in the title
        bar); phantom: a dim line shown at the cursor ("listening...")."""
        app, F = self.app, self.F
        bottom = H - 19 if hint else H - 3
        self.follow(bottom - (LH if phantom else 0))
        app.clear()
        n = self.words()
        if rec is not None:
            app.title(self.head())
            self.draw_rec(rec)
        else:
            app.title(self.head(), right="%d word%s" % (n, "" if n == 1 else "s") if n else "")
        y, at = Y0, self.top
        cur_row = self.row_of(self.b, self.c)
        if self.top > (0, 0):                       # more above
            app.text(W - 10, Y0 - 4, "\u2191", size=11, color=DIM)
        while at is not None:
            i, r = at
            h = self.row_h(i, r)
            if y + h > bottom + 2 and at != self.top:
                app.text(W - 10, bottom - 12, "\u2193", size=11, color=DIM)
                break
            s, k = self.blocks[i], self.kind(i)
            starts = self.rows(i)
            a = starts[r]
            e = starts[r + 1] if r + 1 < len(starts) else len(s)
            font = F.f[k]
            base = y + (HLH if k == "h" else LH) - 6
            if k == "h" and not s:
                if not phantom or i != self.b:
                    self.lines.put(app, X0, base, self.placeholder(), "b", DIM)
            elif s:
                self.lines.put(app, X0, base, s[a:e].rstrip() if r + 1 < len(starts) else s[a:e], k, WHITE)
            if i == self.b and r == cur_row:
                cx = X0 + int(font.getlength(s[a:self.c]))
                asc, desc = font.getmetrics()
                app.rect(cx, base - asc + 2, 2, asc + desc - 3, fill=RED if rec is not None else ACCENT)
                if phantom:
                    if X0 + TEXT_W - (cx + 8) >= F.width(phantom, "b"):
                        self.lines.put(app, cx + 8, base, phantom, "b", DIM)
                    else:                           # no room on the row: a line of its own
                        y += h
                        h = LH
                        self.lines.put(app, X0, y + LH - 6, phantom, "b", DIM)
            y += h
            at = self.next_row(i, r)
        if hint:
            app.hint(hint)

    def draw_rec(self, rec):
        """Title bar, right: a red dot (dim until the mic delivers), a level
        meter, the take's length."""
        app = self.app
        secs = int(rec.secs())
        tw = app.text(8, 6, "%d:%02d" % (secs // 60, secs % 60), size=12, color=MID, align="right", width=W - 16)
        mx = W - 8 - tw - 8 - 36
        live = rec.started and rec.t_stop is None
        app.rect(mx, 11, 36, 6, DIM)
        lw = int(34 * rec.level) if live else 0
        if lw >= 1:                                 # PIL on the Zero rejects empty boxes
            app.rect(mx + 1, 12, lw, 4, fill=WHITE)
        app.draw.ellipse((mx - 14, 10, mx - 6, 18), fill=RED if live else DIM)


# ---------------------------------------------------------------- the app
class Notes:
    def __init__(self, app, cfg, nb):
        self.app, self.cfg, self.nb = app, cfg, nb
        self.types = cfg["types"]
        used = {t["key"] for t in self.types}
        self.read_key = next((k for k in "rbv" if k not in used), "")
        self._reader = None
        self.F = Fonts()
        self.sel = 0
        self.flash = ("", 0.0)
        self.sending = None                         # time 's' was pressed, until the sync reports
        self._st, self._st_at = None, 0.0

    # -- sync status
    def status(self, force=False):
        now = time.time()
        if force or self._st is None or now - self._st_at > 1.5:
            self._st, self._st_at = self.nb.status(), now
        return self._st

    def sync_word(self):
        st = self.status()
        if self.sending:
            return "sending…"
        n, res = st["pending"], st.get("result", "never")
        bad = {"offline": "offline", "error": "send error"}.get(res, "")
        if n:
            s = "%d queued" % n + (" · " + bad if bad else "")
        else:
            s = {"ok": "all sent"}.get(res, bad)
        if st.get("rejected"):
            s += (" · " if s else "") + "%d refused" % st["rejected"]
        return s

    def send_now(self, quiet=False):
        """'s': ask the sync service (it holds the drop key; the sandboxed app
        can't), or sync right here when there is no service (over ssh, say)."""
        before = self.status(force=True).get("last_attempt")
        self.sending = (time.time(), before, quiet)
        if not self.nb.kick_sync():
            self.sending = None
            key = os.path.expanduser(self.nb.setting("NOTES_DROP_KEY", "~/.ssh/cp0_notes_drop"))
            if quiet:                               # it stays queued for the timer
                return
            if not os.path.exists(key):             # a sandbox hides ~/.ssh
                self.say("can't send from here; the timer will")
                return
            self.sending = (time.time(), before, quiet)
            self.app.busy("sending…")
            self.nb.sync(quiet=True)

    def check_sending(self):
        if not self.sending:
            return
        t0, before, quiet = self.sending
        st = self.status(force=True)
        if st.get("last_attempt") != before or time.time() - t0 > 60:
            self.sending = None
            if quiet:
                return
            res = st.get("result")
            if res == "ok":
                msg = st.get("message") or "nothing to send"
            elif res == "offline":
                msg = "offline · kept, sends later"
            else:
                msg = st.get("message") or "send error"
            self.say(msg)

    def say(self, msg):
        self.flash = (msg, time.time())

    # -- home
    def reload(self):
        self.drafts = {t["name"]: load_draft(self.nb, t) for t in self.types}

    def where(self, t):
        if t.get("mode") == "append-section":
            return "adds to today's %s, %s" % (t["name"], os.path.basename(self.nb.log_target(t)))
        return "a new note in %s" % t["folder"]

    def home_frame(self):
        """What the home screen shows, as a value: redraw only when it changes."""
        rows = [(t["name"], ("draft   " if self.drafts.get(t["name"]) else "") + t["key"],
                 MID if self.drafts.get(t["name"]) else DIM) for t in self.types]
        rows.append(("read", self.read_key, DIM))
        sub = ""
        if self.sel == len(self.types):
            sub = "the whole vault, read only"
        elif self.types:
            t = self.types[self.sel]
            d = self.drafts.get(t["name"])
            sub = self.where(t)
            if d:
                lab = (d.get("label") or "").strip()
                n = draft_words(d)
                words = "%d word%s" % (n, "" if n == 1 else "s")
                room = W - 20 - self.app.text_width("continue \u201c\u201d \u00b7 " + words, 12)
                sub = ("continue \u201c%s\u201d \u00b7 %s" % (fit(self.app, lab, room, 12), words) if lab
                       else "continue the draft \u00b7 " + words)
        msg, at = self.flash
        msg = msg if msg and time.time() - at < FLASH else ""
        return tuple(rows), self.sel, sub, msg, self.sync_word()

    def draw_home(self, frame):
        app = self.app
        rows, sel, sub, msg, sync = frame
        app.clear()
        app.title("notes", right=sync)
        bottom = min(32 + len(rows) * 22, H - 48)
        app.list(list(rows), sel, y=32, bottom=bottom, row_h=22, size=15)
        if sub:
            app.text(10, bottom + 4, fit(app, sub, W - 20, 12), size=12, color=MID)
        if msg:
            app.text(10, H - 34, fit(app, msg, W - 20, 12), size=12, color=WHITE)
        if sel == len(self.types):
            app.hint("enter browse \u00b7 tab search \u00b7 s send \u00b7 ? help")
        else:
            app.hint("enter write \u00b7 tab speak \u00b7 s send \u00b7 ? help")
        app.show()

    def home(self):
        app = self.app
        app.esc_quits = False                       # esc is ours; holding it still quits
        keys = {t["key"]: t for t in self.types}
        self.reload()
        last = None
        while app.running:
            self.check_sending()
            self.sel = max(0, min(self.sel, len(self.types)))     # the last row is read
            frame = self.home_frame()
            if frame != last:
                self.draw_home(frame)
                last = frame
            for k in app.keys(0.5 if self.sending else 1.0, raw=True):
                n, plain = k.name, not (k.ctrl or k.alt)
                if n == "esc" or (plain and n == "q") or (k.ctrl and n in ("c", "d")):
                    app.quit()
                    return
                if plain and n == "s":
                    self.send_now()
                    continue
                if plain and n in keys:
                    self.write(keys[n])
                    last = None
                    break
                if plain and n == self.read_key:
                    self.read()
                    last = None
                    break
                if plain:
                    n = cp0.LETTER_ARROWS.get(n, n)
                rows = len(self.types) + 1
                on_read = self.sel == len(self.types)
                if n == "up":
                    self.sel = (self.sel - 1) % rows
                elif n == "down":
                    self.sel = (self.sel + 1) % rows
                elif n == "enter" and on_read:
                    self.read()
                    last = None
                    break
                elif n == "tab" and plain and on_read:
                    self.read(search=True)
                    last = None
                    break
                elif n == "enter" and self.types:
                    self.write(self.types[self.sel])
                    last = None
                    break
                elif n == "tab" and plain and self.types:
                    self.write(self.types[self.sel], voice_now=True)
                    last = None
                    break
                elif n in ("?", "help"):
                    self.help_home()
                    last = None

    def help_home(self):
        keys = []
        for t in self.types:
            if t.get("mode") == "append-section":
                keys.append((t["key"], "add to today's " + t["name"]))
            else:
                keys.append((t["key"], "new %s, lands in %s" % (t["name"], t["folder"])))
        if self.read_key:
            keys.append((self.read_key, "read the vault: folders, search, recent"))
        keys += [("up/down", "move"), ("enter", "write the one picked"),
                 ("tab", "a voice note of the one picked: speak, tab again writes it down; "
                         "on read, search the vault"),
                 ("s", "send now"), ("q", "quit")]
        self.app.message(
            "A note goes into the outbox on this device and is sent to the vault when the mesh "
            "is up, a moment after you save, or when you press s. The title bar says how many "
            "are queued.\n\n"
            "A half-written note is kept as a draft; its key carries on with it.\n\n"
            "Dictation streams your voice to your own voice server and writes the words down. "
            "The audio is kept in memory only and never saved.\n\n"
            "Read opens the whole vault, read only: folders, search and the notes changed last. "
            "Each note is fetched when you open it and kept in memory only, never on the card, "
            "so reading needs the mesh.",
            title="notes", keys=keys)

    def help_editor(self):
        self.app.message(
            "You can move anywhere in the note and change it. It's kept as a draft every few "
            "seconds and when you leave, so Esc and quitting lose nothing.\n\n"
            "Punctuation is on Sym; Shift and a digit types ! @ # and the rest.\n\n"
            "Dictation: the red dot means the mic is live. Up to %d minutes a take; the audio "
            "goes to your voice server and is never saved." % (MAX_TAKE // 60),
            title="writing",
            keys=[("tab", "dictate: speak, tab again writes it in at the cursor; esc throws "
                          "the take away"),
                  ("enter", "new line; after the title, on to the text"),
                  (". enter", "a line with only a dot saves the note"),
                  ("ctrl d", "save"),
                  ("!x enter", "a line with only !x throws the note away"),
                  ("ctrl c", "throw it away"),
                  ("arrows", "move the cursor (fn f/x/z/c)"),
                  ("fn k/n", "start / end of the line"),
                  ("del", "delete back; fn del deletes forward"),
                  ("esc", "back to the list, keeping the draft")])

    # -- reading
    def read(self, search=False):
        """The vault reader (reader.py), read only, nothing kept on the card."""
        import reader
        if self._reader is None:
            self._reader = reader.Reader(self.app)
        old = self.app.esc_quits
        try:
            if search:
                self._reader.search()
            else:
                self._reader.browse("")
        finally:
            self.app.esc_quits = old
        self.sel = len(self.types)
        self.reload()

    # -- writing
    def write(self, t, voice_now=False, ed=None):
        """The editor for type t (its draft, if any). voice_now: dictate at once,
        at the end of the text (a voice note from the home list). ed: carry on in
        an open editor (when its text couldn't be written anywhere)."""
        app, nb = self.app, self.nb
        self.sel = self.types.index(t)
        ed = ed or Editor(app, self.F, t, load_draft(nb, t))
        show_hint, last, result, kept = True, None, None, False
        self.ed_flash = ("", 0.0)
        dic = None
        if voice_now:
            ed.to_end(new_para=True)
            dic = self.dictate()
        try:
            while app.running and result is None:
                if dic is not None and dic.done:
                    self.dictated(ed, dic)
                    dic = None
                now = time.time()
                fmsg = self.ed_flash[0] if now - self.ed_flash[1] < 4 else ""
                phantom = ""
                if dic is not None:
                    if dic.t_stop is not None:
                        hint, phantom = "esc throws the take away", "writing it down\u2026"
                    elif dic.started:
                        hint, phantom = "tab writes it down \u00b7 esc throws it away", "listening\u2026"
                    else:
                        hint = "tab stop \u00b7 esc throw away"
                elif fmsg:
                    hint = fmsg
                elif ed.titled and ed.b == 0:
                    hint = "enter next \u00b7 tab dictate \u00b7 fn h help" if show_hint else ""
                else:
                    hint = ". line saves \u00b7 tab dictate \u00b7 esc keeps draft" if show_hint else ""
                frame = (tuple(ed.blocks), ed.b, ed.c, hint, phantom,
                         (int(dic.secs()), round(dic.level * 12), bool(dic.started)) if dic else None)
                if frame != last:
                    ed.draw(hint, rec=dic, phantom=phantom)
                    app.show()
                    last = frame
                for k in app.keys(0.1 if dic is not None or fmsg else 1.0, raw=True):
                    if dic is not None:             # a take is running: only its keys
                        if k.name == "tab":
                            dic.stop()
                        elif k.name == "esc":
                            dic.cancel()
                            dic = None
                            self.ed_say("take thrown away")
                        continue
                    if k.name not in ("help", "shift", "ctrl", "alt"):
                        show_hint = False
                    if k.name == "tab" and not (k.ctrl or k.alt):
                        dic = self.dictate()
                        continue
                    r = ed.key(k)
                    if r == "help":
                        self.help_editor()
                        last = None
                    elif r:
                        result = r
                        break
                if ed.dirty and time.time() - ed.saved_at > AUTOSAVE:
                    if not self.keep(ed) and not ed.empty():
                        self.ed_say("couldn't keep the draft (card full?)")
        finally:
            if dic is not None and not dic.cancelled:   # quitting mid-take: keep what was said
                dic.stop()
                if dic.wait(8):
                    self.dictated(ed, dic)
            if result != "cancel":                  # esc, a long esc, SIGTERM, or about to save
                kept = self.keep(ed)
                if result == "back" and kept:
                    self.say("draft kept")
        if result == "back" and not kept and not ed.empty() and app.running:
            # the draft couldn't be written: don't walk away from the only copy
            if self.unsaved_choice("couldn't keep the draft") == 0:
                return self.write(t, ed=ed)
        if result == "save":
            if ed.empty():
                self.say("nothing to save")
            else:
                try:
                    rel = nb.write_note(self.cfg, t, ed.label(), ed.body())
                except OSError as e:                # the draft stays (if it could be kept)
                    if not kept and app.running and self.unsaved_choice(
                            "couldn't save: %s" % (e.strerror or e)) == 0:
                        return self.write(t, ed=ed)
                    self.say("couldn't save: %s" % (e.strerror or e))
                else:
                    drop_draft(nb, t)
                    self.send_now(quiet=True)
                    self.say("saved \u00b7 " + (rel[:-3] if rel.endswith(".md") else rel))
        elif result == "cancel":
            drop_draft(nb, t)
            self.say("cancelled")
        self.reload()

    def ed_say(self, msg):
        self.ed_flash = (msg, time.time())

    def unsaved_choice(self, why):
        """Neither the note nor its draft could be written. 0 = back to the text."""
        pick = self.app.menu(["back to the note", "leave it (the text is lost)"],
                             title=why[:30], hint="nothing was written to the card")
        return 1 if pick == 1 else 0                # esc goes back, never loses text

    def dictate(self):
        """Start a take, or say why not. Returns the Dictation or None."""
        va = voice()
        if va is None or not va.usable():
            self.ed_say("voice isn't set up (VOICE_URL setting)")
            return None
        return Dictation(va)

    def dictated(self, ed, dic):
        """A take has come back: write it in at the cursor and keep the draft."""
        if dic.cancelled:
            return
        if dic.err is not None:
            self.ed_say(why(dic.err))
            return
        text = unhallucinate(dic.text)
        if not text:
            self.ed_say("no sound from the mic" if not dic.started else "no speech heard")
            return
        ed.insert_spoken(text)
        self.keep(ed)
        if dic.t_stop is None:                      # it stopped itself at the limit
            self.ed_say("%d min is the most at once; tab goes on" % (MAX_TAKE // 60))

    def keep(self, ed):
        """Write the draft (or forget it, if the note is empty). True if kept.
        dirty only clears once the write worked; saved_at always moves on, so a
        failing card is retried every AUTOSAVE seconds, not every frame."""
        ed.saved_at = time.time()
        if ed.empty():
            drop_draft(self.nb, ed.t)
            ed.dirty = False
            return False
        ok = save_draft(self.nb, ed.t, ed.draft())
        if ok:
            ed.dirty = False
        return ok


def run(cfg, nb):
    """nb: the cp0-notes module (write_note, status, sync, kick_sync, OUTBOX ...)."""
    app = cp0.App("notes", fps=10)
    Notes(app, cfg, nb).home()
