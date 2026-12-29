"""crack_hw.py -- MIFARE Classic key recovery for the nfc app, using the on-device
crapto1 solver binaries (mfkey64 / mfkey32v2 / staticnested) built from the
proxmark3 `tools/mfc` sources and installed in ~/.local/bin (and the PN532Killer
client's script/bin/).

Why this exists: a HARDENED MIFARE Classic 1K fob (no default keys, 0 sectors
unlocked) does not give up any key to a reader-side attack. Nested / darkside /
hardnested all need ONE known key (or a PRNG weakness) to bootstrap, which such a
card does not give up. The ONE viable on-Zero path is:

    SNIFF a live fob<->reader auth with the PN532Killer in SNIFFER mode, then recover
    that sector's key OFFLINE with mfkey64 from {uid, nt, nr, ar, at}.

Once one key is known, more sniffs (or staticnested for Fudan static-nonce cards)
peel off the rest. All solvers here are OFFLINE and NON-DESTRUCTIVE (no tag writes).

Public surface:
    tool_status()                       -> {"mfkey64": bool, ...}
    selftest()                          -> (ok, key)  # verifies mfkey64 offline
    mfkey64(uid, nt, nr, ar, at)        -> (key_hex|None, raw_output)
    mfkey32v2(uid, nt0,nr0,ar0, nt1,nr1,ar1) -> (key_hex|None, raw)
    parse_killer_sniff(text)            -> [{uid,nt,nr,ar,at}, ...]  # from a sniff log
    sniff_hint()                        -> the physical-step instructions for the UI

Args accept 32-bit ints or hex strings; ints are formatted as 8 hex digits.
"""
import os
import re
import shutil
import subprocess

_SEARCH = ["~/.local/bin", "~/.local/share/pn532killer/script/bin"]


def _bin(name):
    p = shutil.which(name)
    if p:
        return p
    for d in _SEARCH:
        cand = os.path.join(os.path.expanduser(d), name)
        if os.path.exists(cand):
            return cand
    return None


def tool_status():
    return {n: bool(_bin(n)) for n in ("mfkey64", "mfkey32v2", "staticnested", "nonce2key")}


def _fmt(a):
    if isinstance(a, int):
        return "%08X" % (a & 0xFFFFFFFF)
    return str(a)


_KEY_RE = re.compile(r"Found Key:\s*\[?([0-9a-fA-F]{12})\]?")


def _run_key(binname, args, timeout=120):
    b = _bin(binname)
    if not b:
        return None, "%s not installed" % binname
    try:
        r = subprocess.run([b] + [_fmt(a) for a in args],
                           capture_output=True, text=True, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return None, "%s: %s" % (type(e).__name__, e)
    m = _KEY_RE.search(r.stdout or "")
    return (m.group(1).upper() if m else None), (r.stdout or r.stderr or "")


def mfkey64(uid, nt, nr, ar, at):
    """Recover one sector key from a single sniffed auth {uid, nt, nr, ar, at}."""
    return _run_key("mfkey64", [uid, nt, nr, ar, at])


def mfkey32v2(uid, nt0, nr0, ar0, nt1, nr1, ar1):
    """Recover a key from two reader auths against the same sector (mfkey32v2)."""
    return _run_key("mfkey32v2", [uid, nt0, nr0, ar0, nt1, nr1, ar1])


def selftest():
    """Verify the mfkey64 build offline with the proxmark3 documented vector.
    Expected key FFFFFFFFFFFF. Lets the app prove the cracker works with no tag."""
    key, _out = mfkey64("9C599B32", "82A4166C", "A1E458CE", "6EEA41E0", "5CADF439")
    return key == "FFFFFFFFFFFF", key


# A sniff log from the PN532Killer (hf sniff) lists auth exchanges; pull the
# {uid, nt, nr, ar, at} tuples so each can be fed to mfkey64. Format varies by
# firmware, so this is tolerant: it looks for the labelled hex fields.
_FIELD = r"(?:%s)\D{0,3}([0-9a-fA-F]{8})"


def parse_killer_sniff(text):
    out = []
    # Block-wise: split on UID markers, pull nt/nr/ar/at per block.
    for block in re.split(r"(?i)\buid\b", text)[1:]:
        def g(label):
            m = re.search(_FIELD % label, block, re.I)
            return m.group(1).upper() if m else None
        uid = re.match(r"\D{0,3}([0-9a-fA-F]{8})", block)
        rec = {"uid": uid.group(1).upper() if uid else None,
               "nt": g("nt"), "nr": g("nr"), "ar": g("ar"), "at": g("at")}
        if all(rec.values()):
            out.append(rec)
    return out


def sniff_hint():
    return ("Hardened card (no default keys). To recover a key on the Cardputer:\n"
            "1. Set the PN532Killer to SNIFFER mode (physical switch / `hf sniff`).\n"
            "2. Tap the fob on its REAL reader once (door panel) with the killer "
            "between them, or sniff a normal unlock.\n"
            "3. Run crack: the captured {uid,nt,nr,ar,at} is solved offline by "
            "mfkey64 -> sector key. Repeat on other sectors / use that key to nested "
            "the rest.")


# ===================================================================== sniff -> mfkey64
# A sniffed MIFARE Classic auth is the frame sequence:
#   reader: 60|61 <block> <crc16>          (AUTH key A/B for a block)
#   tag:    <nt:4>                          (tag nonce, cleartext)
#   reader: <nr:4><ar:4>                    (reader nonce + answer, encrypted)
#   tag:    <at:4>                          (tag answer, encrypted)
# mfkey64 recovers that sector's key from {uid, nt, nr, ar, at}. The PN532Killer's
# GetSnifferLog wire format is NOT documented in its client and returned no data in
# bench testing (no reader present), so decode_sniff_auths is BEST-EFFORT: it tries a
# length-prefixed frame list first, then a raw opcode scan. VALIDATE against a real
# capture at the reader; the {uid,nt,nr,ar,at}->mfkey64 math below is verified.


def _frames_lenprefixed(raw):
    """Interpret raw as [len][payload]... frames. Returns list of frame bytes."""
    out, i, n = [], 0, len(raw)
    while i < n:
        ln = raw[i]
        if ln == 0 or i + 1 + ln > n:
            break
        out.append(raw[i + 1:i + 1 + ln]); i += 1 + ln
    return out


_REC_WITH_TAG = 24   # cuid,nonce,nr,ar,at (5x u32 LE) + sector(u8) + keytype(u8) + pad(2)
_REC_NO_TAG = 20     # cuid,nonce,nr,ar   (4x u32 LE) + sector(u8) + keytype(u8) + pad(2)


def _le32(b):
    return "%08X" % int.from_bytes(b, "little")


def decode_sniff_auths(raw, default_uid=None):
    """Parse a PN532Killer ReadSniffData (0x20, tag=1) response -> mfkey64 auths.
    Wire format from the NFC-funs 'PN532Killer Command-V0.1' doc, VALIDATED 2026-12-19
    against the doc's own example bytes (-> key 112233445566): the _cmd payload is
    [type][tag] then 24-byte records {cuid,nonce,nr,ar,at : u32 LITTLE-ENDIAN}
    {sector:u8}{keytype:u8}{pad:2}. Empty (all-zero cuid) records are skipped."""
    if not raw or len(raw) < 2 + _REC_WITH_TAG:
        return []
    body = raw[2:]   # drop [type, tag]
    out = []
    for i in range(0, len(body) - _REC_WITH_TAG + 1, _REC_WITH_TAG):
        r = body[i:i + _REC_WITH_TAG]
        if r[0:4] in (b"\x00\x00\x00\x00", b"\xff\xff\xff\xff"):
            continue
        out.append({"uid": _le32(r[0:4]), "nt": _le32(r[4:8]), "nr": _le32(r[8:12]),
                    "ar": _le32(r[12:16]), "at": _le32(r[16:20]),
                    "sector": r[20], "kt": r[21]})
    return out


def crack_sniff(raw, default_uid=None):
    """Decode a sniff-with-tag capture and recover a key per captured auth via
    mfkey64. Returns {(sector,'A'|'B'): key_hex} for sectors the reader touched."""
    found = {}
    for a in decode_sniff_auths(raw):
        uid = a["uid"] or default_uid
        if not uid:
            continue
        key, _ = mfkey64(uid, a["nt"], a["nr"], a["ar"], a["at"])
        if key:
            found[(a["sector"], "A" if a["kt"] == 0x60 else "B")] = key
    return found


def merge_dump(uid, total_sectors, known_map, sniff_map, recovered_source="sniff"):
    """Merge dictionary-known sector keys with recovered keys into one dump dict
    (same shape as the app's saved cards). known_map/sniff_map: {(sector,'A'/'B'):key}.
    recovered_source labels where the sniff_map keys came from ('sniff' for the killer
    sniff/emulate paths, 'proxmark' for `hf mf autopwn`). Reports which sectors are now
    known vs still unknown -- never invents a key."""
    keys = dict(known_map); keys.update(sniff_map)
    sectors = []
    known_cnt = 0
    for s in range(total_sectors):
        a = keys.get((s, "A")); b = keys.get((s, "B"))
        if a or b:
            known_cnt += 1
        sectors.append({"sector": s, "keyA": a, "keyB": b,
                        "known": bool(a or b),
                        "source": (recovered_source if (s, "A") in sniff_map or (s, "B") in sniff_map
                                   else "dict" if a or b else None)})
    return {"uid": uid, "type": "MIFARE Classic",
            "sectors_known": known_cnt, "sectors_total": total_sectors,
            "sectors": sectors}


def _dump_path(data_dir, uid_hex):
    return os.path.join(data_dir, "%s-crack.json" % uid_hex)


def load_known(data_dir, uid_hex):
    """Previously recovered keys from <uid>-crack.json -> {(sector,'A'/'B'): key}.
    Empty dict if the file doesn't exist yet. Lets successive taps accumulate keys."""
    import json
    try:
        with open(_dump_path(data_dir, uid_hex)) as f:
            d = json.load(f)
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for s in d.get("sectors", []):
        if s.get("keyA"):
            out[(s["sector"], "A")] = s["keyA"]
        if s.get("keyB"):
            out[(s["sector"], "B")] = s["keyB"]
    return out


def load_exhausted(data_dir, uid_hex):
    """Sectors a prior full dictionary pass proved carry NO default key (the
    top-level 'dict_exhausted' list in <uid>-crack.json). Returns a set of ints,
    empty if none recorded. Lets dump() skip re-grinding the holdouts."""
    import json
    try:
        with open(_dump_path(data_dir, uid_hex)) as f:
            d = json.load(f)
    except Exception:  # noqa: BLE001
        return set()
    out = set()
    for s in d.get("dict_exhausted", []):
        try:
            out.add(int(s))
        except (TypeError, ValueError):
            pass
    return out


def mark_exhausted(data_dir, uid_hex, total_sectors, sectors):
    """Record `sectors` (ints) as dictionary-exhausted holdouts in <uid>-crack.json,
    preserving the existing recovered-key sectors. A sector that later becomes known
    is dropped from the set. Returns the updated dump dict."""
    import json
    try:
        with open(_dump_path(data_dir, uid_hex)) as f:
            d = json.load(f)
    except Exception:  # noqa: BLE001
        d = merge_dump(uid_hex, total_sectors, {}, {})
    known_secs = {s["sector"] for s in d.get("sectors", []) if s.get("known")}
    ex = (set(int(x) for x in d.get("dict_exhausted", [])) |
          set(int(s) for s in sectors)) - known_secs
    d["dict_exhausted"] = sorted(ex)
    try:
        os.makedirs(data_dir, exist_ok=True)
        with open(_dump_path(data_dir, uid_hex), "w") as f:
            json.dump(d, f)
    except OSError:
        pass
    return d


def save_merged(data_dir, uid_hex, total_sectors, found, recovered_source="sniff"):
    """Merge newly `found` keys with any previously recovered ones, write the merged
    <uid>-crack.json, and return the dump dict. Reused by the GUI sniff/emulate crack
    so state accumulates and the map auto-updates. Only ever stores real keys. Carries
    over the dict_exhausted holdout set, pruning any sector now known."""
    import json
    allkeys = load_known(data_dir, uid_hex)
    allkeys.update(found)
    prev_exhausted = load_exhausted(data_dir, uid_hex)
    dump = merge_dump(uid_hex, total_sectors, {}, allkeys, recovered_source)
    known_secs = {s["sector"] for s in dump["sectors"] if s["known"]}
    ex = sorted(prev_exhausted - known_secs)
    if ex:
        dump["dict_exhausted"] = ex
    try:
        os.makedirs(data_dir, exist_ok=True)
        with open(_dump_path(data_dir, uid_hex), "w") as f:
            json.dump(dump, f)
    except OSError:
        pass
    return dump


def sniff_selftest():
    """Verify sniff->mfkey64->merge->dump using the REAL example record from the
    NFC-funs PN532Killer command doc (sniff-with-tag): must recover 112233445566."""
    import binascii
    # [type=01][tag=01] + the doc's first with-tag 24-byte record (LE fields)
    rec = binascii.unhexlify("2F909E7EBB52C4D9705D714D95C110F8F2E91E2E026000 00".replace(" ", ""))
    raw = b"\x01\x01" + rec
    sniff = crack_sniff(raw)
    ok_key = sniff.get((2, "A")) == "112233445566"
    dump = merge_dump("7E9E902F", 16, {(0, "A"): "FFFFFFFFFFFF"}, sniff)
    ok_merge = dump["sectors_known"] == 2 and dump["sectors"][2]["source"] == "sniff"
    return ok_key and ok_merge, sniff.get((2, "A")), dump["sectors_known"]


# ================================================================ emulate -> mfkey32
# The OTHER reader attack (PN532Killer "sniff WITHOUT tag"): the killer presents the
# fob's UID (sniff-tag), the reader auths the phantom, and the killer logs the reader's
# {nonce,nr,ar} attempts. TWO attempts on one sector feed mfkey32v2 -> that sector's
# key. Same ReadSniffData (0x20, tag=0) retrieval; 20-byte records, u32 LITTLE-ENDIAN:
# {cuid,nonce,nr,ar}{sector}{keytype}{pad2}. VALIDATED against the doc example.


def decode_emulate_auths(raw):
    """Parse a ReadSniffData (0x20, tag=0) response -> reader-auth attempts.
    [type][tag] then 20-byte records {cuid,nonce,nr,ar : u32 LE}{sector}{keytype}{pad2}."""
    if not raw or len(raw) < 2 + _REC_NO_TAG:
        return []
    body = raw[2:]
    out = []
    for i in range(0, len(body) - _REC_NO_TAG + 1, _REC_NO_TAG):
        r = body[i:i + _REC_NO_TAG]
        if r[0:4] in (b"\x00\x00\x00\x00", b"\xff\xff\xff\xff"):
            continue
        out.append({"uid": _le32(r[0:4]), "nt": _le32(r[4:8]), "nr": _le32(r[8:12]),
                    "ar": _le32(r[12:16]), "sector": r[16], "kt": r[17]})
    return out


def crack_emulate(raw, default_uid=None):
    """Group captured reader-auth attempts by sector and recover each key via
    mfkey32v2 (needs TWO attempts to the same sector). -> {(sector,'A'|'B'):key}."""
    by = {}
    for a in decode_emulate_auths(raw):
        by.setdefault((a["sector"], a["kt"]), []).append(a)
    found = {}
    for (sector, kt), lst in by.items():
        if len(lst) < 2:
            continue
        a0, a1 = lst[0], lst[1]
        uid = a0["uid"] or default_uid
        if not uid:
            continue
        key, _ = mfkey32v2(uid, a0["nt"], a0["nr"], a0["ar"], a1["nt"], a1["nr"], a1["ar"])
        if key:
            found[(sector, "A" if kt == 0x60 else "B")] = key
    return found


def emulate_selftest():
    """Verify emulate->mfkey32v2->merge->dump using the REAL example records from the
    NFC-funs command doc (sniff-without-tag): must recover 112233445566."""
    import binascii
    rec0 = binascii.unhexlify("C4805D347AFF906B0B8BB91DC9199DC102600000")
    rec1 = binascii.unhexlify("C4805D34B39D8D130FF38305327F033002600000")
    raw = b"\x01\x00" + rec0 + rec1
    em = crack_emulate(raw)
    ok_key = em.get((2, "A")) == "112233445566"
    dump = merge_dump("345D80C4", 16, {(1, "A"): "FFFFFFFFFFFF"}, em)
    ok_merge = dump["sectors_known"] == 2 and dump["sectors"][2]["source"] == "sniff"
    return ok_key and ok_merge, em.get((2, "A")), dump["sectors_known"]


if __name__ == "__main__":
    import sys
    import json
    a = sys.argv[1:]
    if not a or a[0] == "status":
        print(json.dumps({"ok": True, "tools": tool_status()}))
    elif a[0] == "selftest":
        ok, key = selftest()
        print(json.dumps({"ok": ok, "key": key, "expected": "FFFFFFFFFFFF"}))
    elif a[0] == "sniff-selftest":
        ok, key, known = sniff_selftest()
        print(json.dumps({"ok": ok, "sniff_key": key, "sectors_known": known}))
    elif a[0] == "emulate-selftest":
        ok, key, known = emulate_selftest()
        print(json.dumps({"ok": ok, "emulate_key": key, "sectors_known": known}))
    elif a[0] == "mfkey64" and len(a) == 6:
        key, out = mfkey64(*a[1:])
        print(json.dumps({"ok": key is not None, "key": key}))
    elif a[0] == "mfkey32v2" and len(a) == 8:
        key, out = mfkey32v2(*a[1:])
        print(json.dumps({"ok": key is not None, "key": key}))
    elif a[0] == "sniff-hint":
        print(sniff_hint())
    else:
        print("usage: crack_hw.py {status|selftest|sniff-selftest|"
              "mfkey64 uid nt nr ar at|mfkey32v2 ...|sniff-hint}")
        sys.exit(2)
