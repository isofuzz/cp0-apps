#!/usr/bin/env python3
"""hamexam: a ham-radio licence exam trainer for the CardputerZero.

Study and simulate the official amateur-radio written exams from public-domain
and Crown question banks:

  * US (NCVEC, public domain): Technician, General, Extra.
  * Canada (ISED, Crown copyright, free non-commercial study only): Basic and
    Advanced, in English or French.

Pick an exam (Canada also asks EN/FR), then Study by section, Simulate exam,
Last result or Bookmarks. A question card shows the prompt and options 1-4.
Press 1-4 to answer, N for the next question, M to bookmark, G to open a figure.
Simulate draws a shuffled sitting (largest-remainder proportional sampling, see
exam.py) and grades it with a per-section breakdown. Bookmarks and the last
result are saved in ~/.config/cp0/hamexam.json.

Preview on a computer (no device):
    tools/cp0-preview apps/hamexam
    tools/cp0-preview apps/hamexam wait:1 enter wait:1 enter wait:1 a n b esc esc esc
"""
import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import exam as ex
from PIL import Image

W, H = cp0.W, cp0.H
WHITE, MID, DIM, ACCENT, GOOD, BAD = cp0.WHITE, cp0.MID, cp0.DIM, cp0.ACCENT, cp0.GOOD, cp0.BAD
HERE = os.path.dirname(os.path.abspath(__file__))
FIGDIR = os.path.join(HERE, "data", "figures")
CONFIG = os.path.expanduser("~/.config/cp0/hamexam.json")
VY0, VY1 = 28, 152                      # card content viewport (top/bottom y)

ABOUT = (
    "hamexam studies and simulates the official amateur-radio written exams: "
    "US Technician/General/Extra (NCVEC, public domain) and Canada Basic/"
    "Advanced (ISED, Crown copyright, free non-commercial study only, EN/FR).\n\n"
    "Study by section reveals the answer and plays a tone as soon as you pick "
    "one. Simulate exam draws a shuffled sitting (largest-remainder "
    "proportional sampling) and grades it with a per-section breakdown on "
    "submit. Last result and Bookmarks revisit a saved sitting or a set of "
    "marked questions.\n\n"
    "Bookmarks and the last result are saved in ~/.config/cp0/hamexam.json."
)
KEYS_STUDY = [
    ("1-4", "answer"),
    ("n", "next question"),
    ("m", "bookmark this question"),
    ("g", "open the figure (when one is shown)"),
    ("left/right", "previous/next question"),
]
KEYS_EXAM = [
    ("1-4", "pick an answer"),
    ("n", "next question"),
    ("m", "bookmark this question"),
    ("g", "open the figure (when one is shown)"),
    ("enter", "submit the exam"),
    ("left/right", "previous/next question"),
]
KEYS_REVIEW = [("n", "next question"), ("left/right", "previous/next question")]


# ---------------------------------------------------------------- persistence
def load_state():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    if not isinstance(s, dict):
        s = {}
    if not isinstance(s.get("bookmarks"), dict):
        s["bookmarks"] = {}             # {exam_id: [qid, ...]}
    if not isinstance(s.get("last"), dict):
        s["last"] = {}                  # {exam_id: result-summary}
    return s


def save_state(s):
    try:
        os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
        tmp = CONFIG + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f)
        os.replace(tmp, CONFIG)         # a crash mid-write can't truncate the state
    except OSError:
        pass


# ---------------------------------------------------------------- figures
_full, _thumb = {}, {}


def fig_full(name):
    if name not in _full:
        p = os.path.join(FIGDIR, name)
        _full[name] = Image.open(p).convert("RGB") if os.path.exists(p) else None
    return _full[name]


def fig_thumb(name):
    if name not in _thumb:
        f = fig_full(name)
        if f is None:
            _thumb[name] = None
        else:
            t = f.copy()
            t.thumbnail((150, 56), Image.LANCZOS)
            _thumb[name] = t
    return _thumb[name]


def figure_view(app, name):
    im = fig_full(name)
    if im is None:
        return
    vh = VY1 - VY0
    x = max(0, (W - im.width) // 2)
    off, maxoff = 0, max(0, im.height - vh)
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("figure", right=name)
            crop = im.crop((0, off, im.width, min(im.height, off + vh)))
            app.image(crop, x, VY0)
            app.hint("up/down scroll  esc back" if maxoff else "esc back")
            app.show()
            for k in app.keys(0.4):
                if k.name in ("up", "f"):
                    off = max(0, off - 24)
                elif k.name in ("down", "x", "space"):
                    off = min(maxoff, off + 24)
                elif k.name in ("esc", "enter", "del"):
                    return
    finally:
        app.esc_quits = old


# ---------------------------------------------------------------- question card
def card_rows(app, bank, card, reveal):
    """Flatten a card into fixed-height rows so the viewport can never overflow:
    each row is {'h':px} plus either 't' (text) or 'img' (a figure thumbnail)."""
    q = bank[card["index"]]
    rows = []
    if q["fig"]:
        th = fig_thumb(q["fig"])
        if th is not None:
            rows.append({"h": th.height + 6, "img": th})
    for ln in app.wrap(q["q"], W - 24, 12):
        rows.append({"h": 16, "t": ln, "size": 12, "color": WHITE})
    rows.append({"h": 6})               # spacer before options
    opts = ex.displayed_options(bank, card)
    cpos = ex.correct_pos(bank, card)
    for i, o in enumerate(opts):
        letter = "1234"[i]
        color, mark = WHITE, letter + "."
        if reveal:
            if i == cpos:
                color, mark = GOOD, letter + "+"
            elif i == card["selected"]:
                color, mark = BAD, letter + "x"
        elif i == card["selected"]:
            color, mark = ACCENT, letter + ">"
        lines = app.wrap("%s %s" % (mark, o), W - 26, 12)
        for j, ln in enumerate(lines):
            rows.append({"h": 15, "t": ("    " + ln) if j else ln, "size": 12, "color": color})
    return rows


def draw_rows(app, rows, top):
    y, i = VY0, top
    while i < len(rows):
        r = rows[i]
        if y + r["h"] > VY1:
            break
        if "img" in r:
            app.image(r["img"], max(0, (W - r["img"].width) // 2), y + 2)
        elif "t" in r:
            app.text(8, y, r["t"], size=r["size"], color=r["color"])
        y += r["h"]
        i += 1
    if top > 0:                         # scroll chevrons, in the right gutter
        app.text(W - 9, VY0, "^", size=12, color=DIM)
    if i < len(rows):
        app.text(W - 9, VY1 - 14, "v", size=12, color=DIM)
    return i


def browse(app, bank, cards, mode, state, exam_id):
    """Walk a list of cards. mode 'study' reveals the answer on each pick (with a
    tone); mode 'exam' records picks silently and returns on submit.
    Returns 'submit' (exam only) or None (esc)."""
    marks = state["bookmarks"].setdefault(exam_id, [])
    pos, top = 0, 0
    revealed = [False] * len(cards)
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            card = cards[pos]
            qid = bank[card["index"]]["id"]
            reveal = revealed[pos] if mode == "study" else False
            rows = card_rows(app, bank, card, reveal)
            top = max(0, min(top, max(0, len(rows) - 1)))
            app.clear()
            star = "*" if qid in marks else ""
            app.title(qid + star, right="%d/%d" % (pos + 1, len(cards)))
            draw_rows(app, rows, top)
            fig = " G fig" if bank[card["index"]]["fig"] else ""
            if mode == "study":
                app.hint("1-4 answer  N next  M mark" + fig + "  esc back")
            else:
                app.hint("1-4 pick  N next  M mark" + fig + "  ent submit")
            app.show()
            for k in app.keys(0.4):
                nm = k.name
                if nm in "1234" and len(nm) == 1:
                    sel = "1234".index(nm)
                    card["selected"] = sel
                    if mode == "study" and not revealed[pos]:
                        revealed[pos] = True
                        cp0.tone(1200 if ex.is_correct(bank, card) else 320)
                    top = 0
                elif nm in ("n", "right"):
                    pos = (pos + 1) % len(cards)
                    top = 0
                elif nm == "left":
                    pos = (pos - 1) % len(cards)
                    top = 0
                elif nm in ("up", "f"):
                    top = max(0, top - 1)
                elif nm in ("down", "x"):
                    top += 1
                elif nm == "m":
                    if qid in marks:
                        marks.remove(qid)
                    else:
                        marks.append(qid)
                    save_state(state)
                elif nm == "g" and bank[card["index"]]["fig"]:
                    figure_view(app, bank[card["index"]]["fig"])
                elif nm in ("?", "help"):
                    app.message(ABOUT, title="hamexam  about",
                                keys=KEYS_STUDY if mode == "study" else KEYS_EXAM)
                elif nm == "enter" and mode == "exam":
                    done = sum(1 for c in cards if c["selected"] >= 0)
                    pick = app.menu(["Submit (%d/%d answered)" % (done, len(cards)), "Keep working"],
                                    title="Submit exam?")
                    if pick == 0:
                        return "submit"
                elif nm in ("esc", "del"):
                    return None
    finally:
        app.esc_quits = old
    return None


# ---------------------------------------------------------------- results
def result_summary(exam, res, lang):
    passed = res["correct"] >= exam["passing"]
    honours = exam["honours"] is not None and res["correct"] >= exam["honours"]
    pct = round(100 * res["correct"] / res["total"]) if res["total"] else 0
    status = "HONOURS" if honours else ("PASS" if passed else "FAIL")
    return {"exam": exam["id"], "lang": lang, "correct": res["correct"], "total": res["total"],
            "unanswered": res["unanswered"], "pct": pct, "passing": exam["passing"],
            "honours": exam["honours"], "status": status,
            "sections": {s: [v["correct"], v["total"]] for s, v in res["sections"].items()}}


def show_summary(app, summ, bank=None, cards=None):
    """Overall result card + a menu to review answers / see the section breakdown."""
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("result", right=summ["exam"])
            col = GOOD if summ["status"] != "FAIL" else BAD
            app.text(8, 34, summ["status"], size=28, bold=True, color=col)
            app.text(8, 70, "%d / %d   %d%%" % (summ["correct"], summ["total"], summ["pct"]), size=16)
            need = "pass %d" % summ["passing"]
            if summ["honours"]:
                need += "   honours %d" % summ["honours"]
            app.text(8, 92, need, size=12, color=MID)
            if summ["unanswered"]:
                app.text(8, 108, "%d left blank" % summ["unanswered"], size=12, color=MID)
            opts = ["Section breakdown"]
            if bank is not None:
                opts = ["Review answers"] + opts
            app.list(opts, _sel_[0], y=124, bottom=H - 16, row_h=15, size=13)
            app.hint("up/down  enter  esc back")
            app.show()
            for k in app.keys(0.4):
                if k.name in ("up", "f"):
                    _sel_[0] = max(0, _sel_[0] - 1)
                elif k.name in ("down", "x"):
                    _sel_[0] = min(len(opts) - 1, _sel_[0] + 1)
                elif k.name == "enter":
                    choice = opts[_sel_[0]]
                    if choice == "Review answers":
                        _review(app, bank, cards)
                    else:
                        rows = [(s, "%d/%d" % (c, t), GOOD if c == t else (BAD if t and c * 100 < t * 70 else MID))
                                for s, (c, t) in sorted(summ["sections"].items())]
                        _scroll_list(app, "by section", rows)
                elif k.name in ("esc", "del"):
                    return
    finally:
        app.esc_quits = old


_sel_ = [0]


def _review(app, bank, cards):
    """Re-walk the graded sitting with answers revealed."""
    for c in cards:
        c["_rv"] = True
    pos, top = 0, 0
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            card = cards[pos]
            rows = card_rows(app, bank, card, reveal=True)
            top = max(0, min(top, max(0, len(rows) - 1)))
            app.clear()
            ok = ex.is_correct(bank, card)
            tag = "ok" if ok else ("blank" if card["selected"] < 0 else "wrong")
            app.title(bank[card["index"]]["id"], right="%d/%d %s" % (pos + 1, len(cards), tag))
            draw_rows(app, rows, top)
            app.hint("N next  up/down scroll  esc back")
            app.show()
            for k in app.keys(0.4):
                if k.name in ("n", "right"):
                    pos = (pos + 1) % len(cards)
                    top = 0
                elif k.name == "left":
                    pos = (pos - 1) % len(cards)
                    top = 0
                elif k.name in ("up", "f"):
                    top = max(0, top - 1)
                elif k.name in ("down", "x"):
                    top += 1
                elif k.name in ("?", "help"):
                    app.message(ABOUT, title="hamexam  about", keys=KEYS_REVIEW)
                elif k.name in ("esc", "del"):
                    return
    finally:
        app.esc_quits = old


def _scroll_list(app, title, rows):
    sel = 0
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title(title, right="%d" % len(rows))
            app.list(rows, sel)
            app.hint("up/down  esc back")
            app.show()
            for k in app.keys(0.4):
                if k.name in ("up", "f"):
                    sel = max(0, sel - 1)
                elif k.name in ("down", "x"):
                    sel = min(len(rows) - 1, sel + 1)
                elif k.name in ("esc", "enter", "del"):
                    return
    finally:
        app.esc_quits = old


# ---------------------------------------------------------------- top-level flows
def fetch_banks(app):
    """Download the Canadian banks from ISED (Crown copyright, not shipped)."""
    import fetch_canada
    app.busy("downloading from ISED...")
    box = app.background(fetch_canada.fetch)
    while not box["done"]:
        app.keys()
        time.sleep(0.1)
    if box.get("error"):
        app.message("Couldn't download the Canadian banks (%s). They need internet once."
                    % box["error"], title="hamexam")
        return False
    return True


def pick_exam(app):
    labels = [e["label"] + ("" if ex.installed(e["id"]) else " (download)") for e in ex.EXAMS]
    i = app.menu(labels, title="hamexam")
    if i is None:
        return None, None
    exam = ex.EXAMS[i]
    if not ex.installed(exam["id"]):
        if not fetch_banks(app):
            return None, None
    lang = "en"
    if len(exam["langs"]) > 1:
        li = app.menu(["English", "Francais"], title=exam["label"] + " language")
        if li is None:
            return None, None
        lang = exam["langs"][li]
    return exam, lang


def do_study(app, bank, state, exam_id):
    secs = ex.sections(bank)
    keys = list(secs.keys())
    rows = [(k, "%d" % len(secs[k])) for k in keys]
    si = app.menu(rows, title="study: pick section")
    if si is None:
        return
    rng = random.Random()
    cards = [ex.make_card(i, rng) for i in secs[keys[si]]]
    browse(app, bank, cards, "study", state, exam_id)


def do_simulate(app, bank, exam, lang, state):
    rng = random.Random()
    try:
        cards = ex.make_exam(bank, exam["length"], rng)
    except ValueError:
        app.message("This bank has only %d questions; a %s sitting needs %d. Rebuild "
                    "data/ with convert.py to restore the full pool."
                    % (len(bank), exam["label"], exam["length"]), title="simulate exam")
        return
    if browse(app, bank, cards, "exam", state, exam["id"]) != "submit":
        return
    res = ex.grade(bank, cards)
    summ = result_summary(exam, res, lang)
    state["last"][exam["id"]] = summ
    save_state(state)
    _sel_[0] = 0
    show_summary(app, summ, bank, cards)


def do_last(app, exam, state):
    summ = state["last"].get(exam["id"])
    if not summ:
        app.message("No saved result for %s yet. Run 'Simulate exam' first."
                    % exam["label"], title="last result")
        return
    _sel_[0] = 0
    show_summary(app, summ)


def do_bookmarks(app, bank, state, exam_id):
    marks = state["bookmarks"].get(exam_id, [])
    byid = {q["id"]: i for i, q in enumerate(bank)}
    present = [m for m in marks if m in byid]
    if not present:
        app.message("No bookmarks for this exam. Press M on a question to add one.",
                    title="bookmarks")
        return
    rng = random.Random()
    cards = [ex.make_card(byid[m], rng) for m in present]
    browse(app, bank, cards, "study", state, exam_id)


def main():
    app = cp0.App("hamexam")
    state = load_state()
    while app.running:
        exam, lang = pick_exam(app)
        if exam is None:
            break
        try:
            bank = ex.load_bank(exam["id"], lang)
        except OSError:
            app.message("Question bank missing. Run convert.py to build data/.",
                        title=exam["label"])
            continue
        except ValueError as e:
            app.message("Question bank is damaged (%s). Rebuild data/ with convert.py."
                        % e, title=exam["label"])
            continue
        tag = exam["label"] + (" (%s)" % lang.upper() if len(exam["langs"]) > 1 else "")
        while app.running:
            m = app.menu(["Study by section", "Simulate exam", "Last result", "Bookmarks"],
                         title=tag, hint="enter select  esc back")
            if m is None:
                break
            if m == 0:
                do_study(app, bank, state, exam["id"])
            elif m == 1:
                do_simulate(app, bank, exam, lang, state)
            elif m == 2:
                do_last(app, exam, state)
            elif m == 3:
                do_bookmarks(app, bank, state, exam["id"])


if __name__ == "__main__":
    main()
