#!/bin/sh
# Build the MIFARE Classic crapto1 solver binaries used by crack_hw.py
# (mfkey64, mfkey32v2, nonce2key, staticnested*) from the proxmark3 tools/mfc
# sources, and install to ~/.local/bin (and the PN532Killer client's script/bin/
# so its own crack commands work). Needs gcc/make/git + internet. Idempotent.
#
# Verified on the CardputerZero (CM0, aarch64) 2026-12-19: mfkey64 recovers the
# proxmark3 example vector -> FFFFFFFFFFFF.
set -e
WORK=/var/tmp/pm3mf
rm -rf "$WORK"
git clone --depth 1 --filter=blob:none --sparse https://github.com/RfidResearchGroup/proxmark3 "$WORK"
cd "$WORK"
git sparse-checkout set tools/mfc common common/crapto1 include
mkdir -p sa
printf '#ifndef UTIL_POSIX_H\n#define UTIL_POSIX_H\n#include <stdint.h>\nstatic inline uint64_t msclock(void){return 0;}\n#endif\n' > sa/util_posix.h
B="-O2 -w -Isa -Iinclude -Icommon -Icommon/crapto1"
C="common/crapto1/crapto1.c common/crapto1/crypto1.c common/bucketsort.c"
BIN="$HOME/.local/bin"; mkdir -p "$BIN"
gcc $B -o "$BIN/mfkey64"   tools/mfc/card_reader/mfkey64.c   $C
gcc $B -o "$BIN/mfkey32v2" tools/mfc/card_reader/mfkey32v2.c $C
gcc $B -o "$BIN/nonce2key" tools/mfc/card_only/nonce2key.c   $C
gcc $B -o "$BIN/staticnested_0nt" tools/mfc/card_only/staticnested_0nt.c $C
gcc $B -o "$BIN/staticnested_1nt" tools/mfc/card_only/staticnested_1nt.c $C
gcc $B -o "$BIN/staticnested_2nt" tools/mfc/card_only/staticnested_2nt.c tools/mfc/card_only/nested_util.c $C
gcc $B -o "$BIN/staticnested_2x1nt_rf08s" tools/mfc/card_only/staticnested_2x1nt_rf08s.c $C
cp "$BIN/staticnested_2x1nt_rf08s" "$BIN/staticnested"
KB="$HOME/.local/share/pn532killer/script/bin"
if [ -d "$HOME/.local/share/pn532killer/script" ]; then
    mkdir -p "$KB"
    cp "$BIN"/mfkey* "$BIN"/staticnested* "$BIN"/nonce2key "$KB"/ 2>/dev/null || true
fi
echo "installed:"; ls "$BIN" | grep -E "mfkey|staticnested|nonce2key"
"$BIN/mfkey64" 9C599B32 82A4166C A1E458CE 6EEA41E0 5CADF439 | grep -i "found key" \
  && echo "mfkey64 self-test PASS (expected FFFFFFFFFFFF)" || echo "mfkey64 self-test FAILED"

# The nested-attack solver MUST be built natively on the device (it ships as
# source only -- crack/nested_solver is gitignored). A stale cross-arch binary
# (e.g. a macOS build) silently makes solve_intersection return nothing, so the
# whole nested attack no-ops. Rebuild it here for THIS architecture.
NFCDIR="$HOME/apps/nfc/crack"
if [ -d "$NFCDIR" ]; then
    gcc -O2 -w -o "$NFCDIR/nested_solver" \
        "$NFCDIR/nested_solver.c" "$NFCDIR/crapto1.c" "$NFCDIR/crypto1.c" \
      && printf 'isect d4dbbc60\na 11223344 55667788\nb 11223344 55667788\ngo\n' \
         | "$NFCDIR/nested_solver" >/dev/null 2>&1 \
      && echo "nested_solver built native ($(file -b "$NFCDIR/nested_solver" | cut -d, -f1-2))" \
      || echo "nested_solver build FAILED"
fi
