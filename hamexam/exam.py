#!/usr/bin/env python3
"""Exam logic for hamexam, with no UI dependency.

Ported from HamExamUSZero/src/exam.cpp (make_exam / make_cards / grade). It
doesn't import cp0, so the self-test runs on any computer:

    python3 apps/hamexam/exam.py

A *bank* is the list of question dicts loaded from data/<file>.json, each
{id, section, q, options[4], answer_index, fig}. A *sitting* is a list of
cards; a card pins one question's index plus a fixed option order (the
per-sitting shuffle) and the selected displayed option (-1 = blank).
"""
import json
import os
import random

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

# id, label, country, exam length, pass mark, honours mark (or None), languages.
# US Technician/General: 35 Q, pass 26 (74%). Extra: 50 Q, pass 37 (74%).
# CA Basic: 100 Q, Advanced: 50 Q. 70% to pass, 80% for honours.
EXAMS = [
    {"id": "us_technician", "label": "US Technician", "country": "us",
     "length": 35, "passing": 26, "honours": None, "langs": ["en"]},
    {"id": "us_general", "label": "US General", "country": "us",
     "length": 35, "passing": 26, "honours": None, "langs": ["en"]},
    {"id": "us_extra", "label": "US Extra", "country": "us",
     "length": 50, "passing": 37, "honours": None, "langs": ["en"]},
    {"id": "ca_basic", "label": "CA Basic", "country": "ca",
     "length": 100, "passing": 70, "honours": 80, "langs": ["en", "fr"]},
    {"id": "ca_advanced", "label": "CA Advanced", "country": "ca",
     "length": 50, "passing": 35, "honours": 40, "langs": ["en", "fr"]},
]
EXAM_BY_ID = {e["id"]: e for e in EXAMS}


def bank_file(exam_id, lang="en"):
    e = EXAM_BY_ID[exam_id]
    return "%s_%s.json" % (exam_id, lang) if e["country"] == "ca" else "%s.json" % exam_id


def installed(exam_id):
    """True when the exam's bank is on the device. The Canadian banks are fetched
    on first use (fetch_canada.py): Crown copyright, so they don't ship."""
    e = EXAM_BY_ID[exam_id]
    return all(os.path.exists(os.path.join(DATA, bank_file(exam_id, l))) for l in e["langs"])


def validate_bank(bank):
    """Raise ValueError unless `bank` is a non-empty list of well-formed
    questions (what the study/exam screens index into)."""
    if not isinstance(bank, list) or not bank:
        raise ValueError("not a list of questions")
    for i, q in enumerate(bank):
        if not isinstance(q, dict):
            raise ValueError("question %d is not an object" % i)
        opts = q.get("options")
        if not (isinstance(q.get("id"), str) and isinstance(q.get("section"), str)
                and isinstance(q.get("q"), str) and isinstance(opts, list) and opts
                and isinstance(q.get("answer_index"), int)
                and 0 <= q["answer_index"] < len(opts)):
            raise ValueError("question %d (%s) is malformed" % (i, q.get("id", "?")))
        q.setdefault("fig", "")
    return bank


def load_bank(exam_id, lang="en"):
    """Load a question bank (list of dicts). Raises OSError if the file is
    missing and ValueError if it's truncated or malformed."""
    with open(os.path.join(DATA, bank_file(exam_id, lang)), encoding="utf-8") as f:
        return validate_bank(json.load(f))


def sections(bank):
    """Ordered {section: [bank indices]} in first-seen order (sampling order)."""
    out = {}
    for i, q in enumerate(bank):
        out.setdefault(q["section"], []).append(i)
    return out


def make_exam(bank, length, rng):
    """Largest-remainder proportional sample of `length` question indices across
    sections, then wrap each in a card with a shuffled option order.

    Mirrors exam.cpp: floor quota per section, leftover seats handed to the
    largest remainders (stable), pools shuffled, indices drawn row by row."""
    total = len(bank)
    if total < length:
        raise ValueError("bank too small (%d) for a %d-question exam" % (total, length))
    secs = sections(bank)
    quotas = []
    assigned = 0
    for pool in secs.values():
        weight = length * len(pool)
        count = weight // total
        quotas.append({"pool": list(pool), "count": count, "remainder": weight % total})
        assigned += count
    # stable sort by remainder desc, hand each leftover seat to the next largest
    order = sorted(range(len(quotas)), key=lambda i: -quotas[i]["remainder"])
    quotas = [quotas[i] for i in order]
    for i in range(length - assigned):
        quotas[i]["count"] += 1
    for q in quotas:
        rng.shuffle(q["pool"])
    indices = []
    row = 0
    while len(indices) < length:
        for q in quotas:
            if row < q["count"]:
                indices.append(q["pool"][row])
        row += 1
    return [make_card(i, rng) for i in indices]


def make_card(index, rng):
    order = [0, 1, 2, 3]
    rng.shuffle(order)                 # displayed option p shows options[order[p]]
    return {"index": index, "order": order, "selected": -1}


def correct_pos(bank, card):
    """Displayed position (0-3) of the correct option for this card."""
    return card["order"].index(bank[card["index"]]["answer_index"])


def is_correct(bank, card):
    return card["selected"] >= 0 and card["selected"] == correct_pos(bank, card)


def displayed_options(bank, card):
    """The 4 option strings in this card's shuffled display order."""
    opts = bank[card["index"]]["options"]
    return [opts[j] for j in card["order"]]


def grade(bank, cards):
    """Score a sitting. Blanks (selected < 0) count as wrong (unanswered).
    Returns {correct, total, unanswered, sections:{sec:{correct,total}}}."""
    res = {"correct": 0, "total": len(cards), "unanswered": 0, "sections": {}}
    for card in cards:
        sec = bank[card["index"]]["section"]
        s = res["sections"].setdefault(sec, {"correct": 0, "total": 0})
        s["total"] += 1
        if card["selected"] < 0:
            res["unanswered"] += 1
        elif is_correct(bank, card):
            s["correct"] += 1
            res["correct"] += 1
    return res


# ------------------------------------------------------------------ self-test
def _selftest():
    import io
    import sys

    # 1. uneven synthetic bank: largest-remainder sampling is exact and proportional
    synth = []
    for s, n in [("A", 50), ("B", 30), ("C", 20)]:      # 100 total
        for k in range(n):
            synth.append({"id": "%s%02d" % (s, k), "section": s,
                          "q": "q", "options": ["w", "x", "y", "z"],
                          "answer_index": k % 4, "fig": ""})
    rng = random.Random(12345)
    cards = make_exam(synth, 10, rng)
    assert len(cards) == 10, len(cards)
    by_sec = {}
    for c in cards:
        by_sec[synth[c["index"]]["section"]] = by_sec.get(synth[c["index"]]["section"], 0) + 1
    assert by_sec == {"A": 5, "B": 3, "C": 2}, by_sec        # 50/30/20 of 10
    # no question drawn twice
    assert len({c["index"] for c in cards}) == 10

    # 2. grading: all-correct, all-wrong, blanks
    for c in cards:
        c["selected"] = correct_pos(synth, c)
    assert grade(synth, cards)["correct"] == 10
    for c in cards:
        c["selected"] = (correct_pos(synth, c) + 1) % 4
    g = grade(synth, cards)
    assert g["correct"] == 0 and g["unanswered"] == 0
    for c in cards:
        c["selected"] = -1
    g = grade(synth, cards)
    assert g["correct"] == 0 and g["unanswered"] == 10

    # 3. determinism: same seed -> same paper
    a = make_exam(synth, 10, random.Random(7))
    b = make_exam(synth, 10, random.Random(7))
    assert [c["index"] for c in a] == [c["index"] for c in b]
    assert [c["order"] for c in a] == [c["order"] for c in b]

    # 4. malformed / undersized banks are rejected with ValueError
    for bad in ([], {"a": 1}, [{"id": "x"}], [dict(synth[0], answer_index=9)]):
        try:
            validate_bank(bad)
            raise AssertionError("accepted a bad bank: %r" % (bad,))
        except ValueError:
            pass
    try:
        make_exam(synth[:5], 10, random.Random(1))
        raise AssertionError("undersized bank accepted")
    except ValueError:
        pass

    # 5. against the real banks, if present
    results = []
    for e in EXAMS:
        lang = e["langs"][0]
        try:
            bank = load_bank(e["id"], lang)
        except OSError:
            results.append("%s: bank missing (run convert.py)" % e["id"])
            continue
        cards = make_exam(bank, e["length"], random.Random(2026))
        assert len(cards) == e["length"], e["id"]
        assert len({c["index"] for c in cards}) == e["length"], "dup in %s" % e["id"]
        for c in cards:
            c["selected"] = correct_pos(bank, c)
        full = grade(bank, cards)
        assert full["correct"] == e["length"]
        results.append("%-13s %4d bank -> %3d-Q sitting, all-correct grade %d/%d (pass %d)"
                        % (e["id"], len(bank), e["length"], full["correct"],
                           full["total"], e["passing"]))
    return results


if __name__ == "__main__":
    rows = _selftest()
    print("exam.py self-test: OK")
    for r in rows:
        print("  " + r)
