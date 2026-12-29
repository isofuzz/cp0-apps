# SPDX-License-Identifier: GPL-2.0-or-later
# Part of the GPL crapto1/Crypto1 component of the tags app (see LICENSE in this
# directory). Imports the GPL crypto1 cipher, so it is GPL-2.0-or-later, NOT the
# MIT licence of the rest of cp0-apps. Standalone validation script.
import random, subprocess
import crypto1 as C
random.seed(7)
N = 300
recovered = 0
cand_counts = []
for _ in range(N):
    K = random.getrandbits(48)
    cuid = random.getrandbits(32)
    nt_enc = random.getrandbits(32)
    nt = C.decrypt_nt_enc(cuid, nt_enc, K)      # validated cipher: consistent (nt,nt_enc) for K
    out = subprocess.run(["./nested_solver"], input="rec %08x %08x %08x\n" % (cuid, nt, nt_enc),
                         capture_output=True, text=True).stdout.strip().splitlines()
    cands = [l for l in out if not l.startswith("END")]
    cand_counts.append(len(cands))
    if "%012x" % K in cands:
        recovered += 1
print("recovered key in candidate set: %d/%d" % (recovered, N))
print("avg candidates per single nonce: %.0f (min %d, max %d)" % (
    sum(cand_counts)/len(cand_counts), min(cand_counts), max(cand_counts)))
