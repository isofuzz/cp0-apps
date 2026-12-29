# GPL crapto1 / Crypto1 component

Everything in this directory is **GPL-2.0-or-later**, not the repo's MIT
licence, because it is derived from the crapto1 / Proxmark3 Crypto1 sources.
Their full licence is in `LICENSE` here. Nothing MIT-licensed imports any of it
in-process; the MIT app reaches it only as a separate subprocess (see
`../crack_hw.py`, which runs the compiled solver binaries).

`nested_solver` recovers a MIFARE Classic sector key from collected nested-auth
nonces. It wraps the crapto1 LFSR solver (from mfoc / Proxmark lineage).

C (compiled to standalone binaries, invoked over `subprocess`):

- `nested_solver.c`: the thin CLI. `rec <uid> <nt> <ntenc>` prints candidate keys.
- `crapto1.c`, `crypto1.c`, `crapto1.h`: vendored crapto1 (Copyright (C) 2008
  bla <blapost@gmail.com>, via nfc-tools/mfoc and the Proxmark3 lineage).
- `crypto1_ref.c`: a reference harness used only to validate the Python port.

Python (GPL, kept in this directory so no MIT file imports it in-process):

- `crypto1.py`: pure-software Crypto1 port, bit-for-bit validated against the C.
- `crack_nested.py`: on-card nested-nonce collection; imports `crypto1`, calls
  the `nested_solver` binary over `subprocess`. Standalone from the MIT app.
- `bench_nested.py`: a standalone on-device bench for the collector.
- `test_crypto1.py`, `validate_nested.py`, `validate_intersect.py`: validation
  scripts (import `crypto1`; run from this directory).

Build (on the device, gcc present): `cc -O2 -o nested_solver nested_solver.c crapto1.c crypto1.c`
The built binaries are gitignored.

Recovery: one nonce yields about 70k candidate keys. Intersecting the candidate
sets of two nonces determines the key uniquely (validated by the scripts here).

If you would rather ship no GPL source at all, build `nested_solver` from the
Proxmark3 crapto1 fetched at build time, the way `tools/build-crack-tools.sh`
already does for the mfkey/staticnested tools, and drop this directory's
`.c`/`.h`/`.py` files. That keeps the runtime attack working (it only needs the
solver binaries) without vendoring GPL code.
