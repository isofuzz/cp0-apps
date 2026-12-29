#!/usr/bin/env python3
"""Check chapters against WRITING.md: header fields, links, length, code width,
and the common tells of machine-written prose.

    python3 handbook/tools/lint.py [FILE_OR_DIR ...]     (default: the whole book)
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import book  # noqa: E402

WORDS = ["delve", "tapestry", "testament", "pivotal", "crucial", "vital", "underscore", "showcase",
         "foster", "vibrant", "seamless", "robust", "intricate", "nuanced", "multifaceted", "realm",
         "resonate", "elevate", "unlock", "empower", "harness", "leverage", "holistic", "transformative",
         "groundbreaking", "cutting-edge", "innovative", "meticulous", "profound", "interplay",
         "landscape", "journey", "navigate the", "serves as", "stands as", "boasts", "in essence",
         "ultimately", "at its core", "it's worth noting", "it is worth noting", "importantly",
         "in short,", "in summary", "not just", "not only", "isn't about", "fascinating", "remarkable",
         "powerful", "game-chang", "whether you're", "let's", "you'll notice", "in today's",
         "ever-evolving", "a world of", "dive into", "deep dive", "kind of magic", "magic",
         # textbook, not a diary: no ownership or project status
         "not yet owned", "owned", "on order", "ordered", "wishlist", "at the time of writing",
         "untested", "scaffold", "not yet been run", "the user"]
CODE_COLS = 37


def check(path, ids):
    probs = []
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    meta, body = book._front(raw)
    name = os.path.basename(path)
    part = name == "_part.md"
    for k in (("title", "sub") if part else ("title", "sub", "facts")):
        if not meta.get(k):
            probs.append("missing header field: %s" % k)
    if not part:
        if not re.search(r"^##\s*Try it\s*$", body, re.M):
            probs.append("no '## Try it' section")
        for s in [x.strip() for x in meta.get("see", "").split(",") if x.strip()]:
            if s not in ids:
                probs.append("see: unknown chapter id %r" % s)
        n = len(re.findall(r"\w+", body))
        if n < 450 or n > 1500:
            probs.append("length %d words (aim 600-1100)" % n)
        if len(meta.get("sub", "")) > 60:
            probs.append("sub is long (%d chars)" % len(meta.get("sub", "")))
        for k, v in meta.get("facts", []):
            if len(k) > 12:
                probs.append("fact label %r is long (12 chars max)" % k)
            if len(v) > 70:
                probs.append("fact %r value is long (%d chars)" % (k, len(v)))
    low = (body + "\n" + meta.get("kit", "")).lower()
    for w in WORDS:
        for m in re.finditer(r"\b" + re.escape(w), low):
            line = low[:m.start()].count("\n") + 1
            probs.append("line %d: tell word %r" % (line, w))
    for i, ln in enumerate(body.splitlines(), 1):
        if "—" in ln or " – " in ln or " - " in ln:
            probs.append("line %d: dash used as a clause break" % i)
        if re.search(r"\?\s*$", ln) and not ln.strip().startswith(("```", ">")):
            if not ln.lstrip().startswith(("-", "1", "2", "3")):
                probs.append("line %d: rhetorical question?" % i)
        if "!" in re.sub(r"`[^`]*`|!\[", "", ln) and not ln.startswith("    "):
            probs.append("line %d: exclamation mark" % i)
    inc = False
    for i, ln in enumerate(body.splitlines(), 1):
        if ln.strip().startswith("```"):
            inc = not inc
            continue
        if inc and len(ln) > CODE_COLS:
            probs.append("line %d: code line %d chars (max %d; wraps on screen)" % (i, len(ln), CODE_COLS))
    for m in re.finditer(r"!\[.*?\]\((.*?)\)", body):
        if not os.path.exists(os.path.join(book.FIG, m.group(1))):
            probs.append("figure missing: %s" % m.group(1))
    return probs


def main():
    parts, order, index = book.load()
    ids = set(index)
    targets = sys.argv[1:] or [book.BOOK]
    files = []
    for t in targets:
        if os.path.isdir(t):
            for root, _, fns in os.walk(t):
                files += [os.path.join(root, f) for f in sorted(fns) if f.endswith(".md")]
        else:
            files.append(t)
    bad = 0
    for f in sorted(files):
        p = check(f, ids)
        if p:
            bad += 1
            print(os.path.relpath(f, book.BOOK))
            for x in p:
                print("   ", x)
    print("%d files, %d with notes" % (len(files), bad))


if __name__ == "__main__":
    main()
