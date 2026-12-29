# SPDX-License-Identifier: GPL-2.0-or-later
# Part of the GPL crapto1/Crypto1 component of the tags app (see LICENSE in this
# directory). Imports the GPL crypto1 cipher, so it is GPL-2.0-or-later, NOT the
# MIT licence of the rest of cp0-apps. Standalone validation script.
"""Generate random Crypto1 vectors, run them through the compiled C reference
and the Python port, assert every line matches."""
import random, subprocess, sys
import crypto1 as P

random.seed(1234)
lines = []
expect = []  # (label, python_result_str)

def r48():
    return random.getrandbits(48)
def r32():
    return random.getrandbits(32)

N = 4000
for _ in range(N):
    kind = random.randrange(5)
    if kind == 0:
        x, n = r32(), random.randrange(0, 65)
        lines.append("succ %08x %x" % (x, n))
        expect.append(("succ", "%08x" % P.prng_successor(x, n)))
    elif kind == 1:
        x = r32() if random.random() > 0.1 else random.choice([0, r32() & 0xFFFF0000])
        lines.append("weak %08x" % x)
        expect.append(("weak", "%d" % (1 if P.is_weak_prng_nonce(x) else 0)))
    elif kind == 2:
        key, inp, enc = r48(), r32(), random.randrange(2)
        c = P.Crypto1(key); out = c.word(inp, enc)
        lines.append("word %012x %08x %x" % (key, inp, enc))
        expect.append(("word", "%08x %08x %08x" % (out, c.odd, c.even)))
    elif kind == 3:
        key, pre, preenc, inp, fb = r48(), r32(), random.randrange(2), r32(), random.randrange(2)
        c = P.Crypto1(key); c.word(pre, preenc); out = c.rollback_word(inp, fb)
        lines.append("roll %012x %08x %x %08x %x" % (key, pre, preenc, inp, fb))
        expect.append(("roll", "%08x %08x %08x" % (out, c.odd, c.even)))
    else:
        cuid, ntenc, key = r32(), r32(), r48()
        lines.append("ntenc %08x %08x %012x" % (cuid, ntenc, key))
        expect.append(("ntenc", "%08x" % P.decrypt_nt_enc(cuid, ntenc, key)))

proc = subprocess.run(["./c1_ref"], input="\n".join(lines) + "\n",
                      capture_output=True, text=True)
got = proc.stdout.strip().split("\n")
if len(got) != len(expect):
    sys.exit("line count mismatch: C=%d py=%d\nstderr=%s" % (len(got), len(expect), proc.stderr))

bad = 0
by_kind = {}
for i, ((label, exp), g) in enumerate(zip(expect, got)):
    by_kind.setdefault(label, 0)
    if exp.strip() != g.strip():
        bad += 1
        if bad <= 10:
            print("MISMATCH [%s] line %d\n  in : %s\n  py : %s\n  C  : %s" % (label, i, lines[i], exp, g))
    else:
        by_kind[label] += 1

print("\n%d vectors, %d matched, %d mismatched" % (N, N - bad, bad))
print("per-op OK:", by_kind)
sys.exit(1 if bad else 0)
