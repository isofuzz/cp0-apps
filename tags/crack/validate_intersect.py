# SPDX-License-Identifier: GPL-2.0-or-later
# Part of the GPL crapto1/Crypto1 component of the tags app (see LICENSE in this
# directory). Imports the GPL crypto1 cipher, so it is GPL-2.0-or-later, NOT the
# MIT licence of the rest of cp0-apps. Standalone validation script.
import random, subprocess
import crypto1 as C

def candidates(cuid, nt, nt_enc):
    out = subprocess.run(["./nested_solver"], input="rec %08x %08x %08x\n" % (cuid, nt, nt_enc),
                         capture_output=True, text=True).stdout.split()
    return set(x for x in out if len(x) == 12)

random.seed(11)
for trial in range(5):
    K = random.getrandbits(48)
    cuid = random.getrandbits(32)
    inter = None
    for i in range(6):
        nt_enc = random.getrandbits(32)
        nt = C.decrypt_nt_enc(cuid, nt_enc, K)
        cset_i = candidates(cuid, nt, nt_enc)
        inter = cset if (inter is None and (cset:=cset_i)) else (inter & cset_i)
        n = len(inter)
        tag = "<-- unique, key=%012x %s" % (K, "OK" if ("%012x"%K in inter) else "MISMATCH") if n == 1 else ""
        print("  key %012x  after %d nonces: %6d candidates %s" % (K, i+1, n, tag))
        if n == 1:
            break
    print()
