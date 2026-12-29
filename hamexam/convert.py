#!/usr/bin/env python3
"""Build the hamexam question banks in apps/hamexam/data/ from the upstream sources.

Run it on a computer with Pillow installed:

    python3 apps/hamexam/convert.py SRC_DIR

SRC_DIR is a checkout that contains HamExamUSZero/ and HamExamCanZero/. The
script writes one JSON file per exam:

    us_technician, us_general, us_extra,
    ca_basic_en, ca_basic_fr, ca_advanced_en, ca_advanced_fr

Each is a list of {id, section, q, options:[4 strings], answer_index:int, fig:str}.

The US pools (public domain, NCVEC) keep their original answer order. The
Canadian banks (Crown copyright, free non-commercial study) list the correct
answer first, so each question's options are shuffled with a permutation seeded
by the question id. EN and FR share the permutation, so their options line up.

US figures are scaled to at most 300 px on the long side and copied into
data/figures/. SOURCES.md and the Apache-2.0 licence are copied alongside.
"""
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
FIGS = os.path.join(DATA, "figures")
MAX_FIG = 300  # px, long side


def us_bank(path):
    """NCVEC pool JSON -> unified rows. section = the question group (id[:3])."""
    rows = json.load(open(path, encoding="utf-8"))
    out = []
    for q in rows:
        ans = q["answers"]
        assert len(ans) == 4, q["id"]
        idx = int(q["correct"])
        assert 0 <= idx < 4, q["id"]
        out.append({
            "id": q["id"],
            "section": q["id"][:3],
            "q": q["question"],
            "options": ans,
            "answer_index": idx,
            "fig": (q.get("figure") or ""),
        })
    return out


def ca_rows(path):
    """ISED ';'-delimited bank -> list of (id, [en], [fr]) with correct first.

    11 columns: id, EN{q, correct, inc1..3}, FR{q, correct, inc1..3}."""
    lines = open(path, encoding="utf-8").read().splitlines()
    out = []
    for line in lines[1:]:
        if not line.strip():
            continue
        c = line.split(";")
        assert len(c) == 11, (path, len(c), c[0])
        qid = c[0].strip()
        en = {"q": c[1], "opts": [c[2], c[3], c[4], c[5]]}  # c[2] correct
        fr = {"q": c[6], "opts": [c[7], c[8], c[9], c[10]]}  # c[7] correct
        out.append((qid, en, fr))
    return out


def ca_bank(rows, lang):
    """Shuffle each question's 4 options with a per-id permutation (shared by EN
    and FR) so the correct answer is not always first. section is the 3-level
    subsection, e.g. B-001-001."""
    out = []
    for qid, en, fr in rows:
        perm = [0, 1, 2, 3]
        random.Random(qid).shuffle(perm)       # same permutation for EN and FR
        src = en if lang == "en" else fr
        options = [src["opts"][p] for p in perm]
        answer_index = perm.index(0)           # 0 was the correct option
        out.append({
            "id": qid,
            "section": "-".join(qid.split("-")[:3]),
            "q": src["q"],
            "options": options,
            "answer_index": answer_index,
            "fig": "",
        })
    return out


def copy_figures(src_fig_dir):
    from PIL import Image
    n = 0
    for name in sorted(os.listdir(src_fig_dir)):
        if not name.lower().endswith(".png"):
            continue
        im = Image.open(os.path.join(src_fig_dir, name)).convert("RGB")
        im.thumbnail((MAX_FIG, MAX_FIG), Image.LANCZOS)
        im.save(os.path.join(FIGS, name))
        n += 1
    return n


def write(name, rows):
    """Write a bank atomically: temp file, read back + validate, then replace,
    so an interrupted run never leaves a truncated bank that looks installed."""
    from exam import validate_bank
    path = os.path.join(DATA, name + ".json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    try:
        with open(tmp, encoding="utf-8") as f:
            validate_bank(json.load(f))
    except Exception:
        os.remove(tmp)
        raise
    os.replace(tmp, path)
    return len(rows)


def main():
    if len(sys.argv) != 2:
        sys.stderr.write("usage: convert.py SRC_DIR  (contains HamExamUSZero/ and HamExamCanZero/)\n")
        sys.exit(2)
    src = sys.argv[1]
    us = os.path.join(src, "HamExamUSZero", "data")
    ca = os.path.join(src, "HamExamCanZero", "data", "raw")
    os.makedirs(FIGS, exist_ok=True)

    counts = {}
    counts["us_technician"] = write("us_technician", us_bank(os.path.join(us, "technician-2026-2030.json")))
    counts["us_general"] = write("us_general", us_bank(os.path.join(us, "general-2023-2027.json")))
    counts["us_extra"] = write("us_extra", us_bank(os.path.join(us, "extra-2024-2028.json")))

    basic = ca_rows(os.path.join(ca, "basic", "amat_basic_quest_delim.txt"))
    adv = ca_rows(os.path.join(ca, "advanced", "amat_adv_quest_delim.txt"))
    counts["ca_basic_en"] = write("ca_basic_en", ca_bank(basic, "en"))
    counts["ca_basic_fr"] = write("ca_basic_fr", ca_bank(basic, "fr"))
    counts["ca_advanced_en"] = write("ca_advanced_en", ca_bank(adv, "en"))
    counts["ca_advanced_fr"] = write("ca_advanced_fr", ca_bank(adv, "fr"))

    nfig = copy_figures(os.path.join(us, "figures"))

    # provenance and licence
    src_sources = []
    for rel in [("HamExamUSZero", "data"), ("HamExamCanZero", "data")]:
        p = os.path.join(src, *rel, "SOURCES.md")
        if os.path.exists(p):
            src_sources.append(open(p, encoding="utf-8").read())
    open(os.path.join(DATA, "SOURCES.md"), "w", encoding="utf-8").write(
        "# Question pools and figures\n\n"
        "Rebuilt by `apps/hamexam/convert.py` from the reference clones below.\n\n"
        "---\n\n## United States\n\n" + (src_sources[0] if len(src_sources) > 0 else "") +
        "\n\n---\n\n## Canada\n\n" + (src_sources[1] if len(src_sources) > 1 else "") + "\n")
    lic = os.path.join(src, "HamExamUSZero", "data", "Apache-2.0.txt")
    if os.path.exists(lic):
        open(os.path.join(DATA, "Apache-2.0.txt"), "w", encoding="utf-8").write(
            open(lic, encoding="utf-8").read())

    print("banks written to", DATA)
    for k, v in counts.items():
        print("  %-16s %5d questions" % (k, v))
    print("  figures          %5d png (<=%dpx)" % (nfig, MAX_FIG))


if __name__ == "__main__":
    main()
