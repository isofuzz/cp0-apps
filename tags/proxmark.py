"""proxmark.py -- drive a Proxmark3 / Proxmark5 from the nfc app via the pm3 client.

This is the key-recovery backend the PN532Killer can't be: a Proxmark can crack a
hardened MIFARE Classic at the desk with `hf mf autopwn` (fchk -> chk -> darkside ->
nested -> hardnested -> staticnested, all chained by the client), no live reader to
sniff. We shell out to the installed client (`proxmark3 -p <port> -c "<cmds>"`); we do
NOT open the serial port ourselves (the client owns it), so this never races the
killer's pyserial path.

Everything here is a subprocess against the client + a parse of the files it writes:
  * `hf 14a info`      -> UID / ATQA / SAK            (parse_14a_info)
  * `hf mf autopwn`    -> hf-mf-<uid>-dump.{bin,json} + hf-mf-<uid>-key.bin
  * dump .json         -> $.Card.{UID,ATQA,SAK} + $.blocks.<n>   (parse_dump_json)
  * key .bin           -> all KeyA (6B/sector) then all KeyB     (key_map_from_keyfile)

autopwn against a REAL card is the ONE path that can't be verified without hardware;
the parsers and the merge are unit-tested offline (tests/test_proxmark.py).

Source of truth: RfidResearchGroup/proxmark3 -- client/src/proxmark3.c (the -p/-c
flags), client/src/cmdhfmf.c (autopwn + the hf-mf-<uid>-{dump,key} filenames and the
2*6*sectors key.bin layout), client/src/fileutils.c (the $.Card/$.blocks JSON).
"""
import glob
import os
import re
import shutil
import subprocess
import time

# Candidate install locations for the client binary, in order. `make install`
# puts it at /usr/local/bin/proxmark3; a repo build leaves it in client/.
_BIN_CANDIDATES = [
    "proxmark3",
    "/usr/local/bin/proxmark3",
    os.path.expanduser("~/src/proxmark3/client/proxmark3"),
    os.path.expanduser("~/proxmark3/client/proxmark3"),
]

# Where the client may drop hf-mf-*-dump.json / -key.bin. We also pass cwd=<data dir>
# so the primary location is deterministic; these are fallbacks (the client's dump
# path pref defaults to the user dir on some setups).
_DUMP_SEARCH = ["~", "~/.proxmark3", "~/proxmark3"]


def client_bin():
    """Absolute path to the pm3 client binary, or None if not installed."""
    p = shutil.which("proxmark3")
    if p:
        return p
    for c in _BIN_CANDIDATES:
        c = os.path.expanduser(c)
        if os.path.exists(c) and os.access(c, os.X_OK):
            return c
    return None


def available():
    return client_bin() is not None


def version():
    b = client_bin()
    if not b:
        return None
    try:
        r = subprocess.run([b, "--version"], capture_output=True, text=True, timeout=30)
        text = (r.stdout or r.stderr or "")
        for line in text.splitlines():
            if line.strip().startswith("Client:"):   # skip the session-log noise line
                return line.strip()
        return text.strip()
    except Exception as e:  # noqa: BLE001
        return "error: %s" % e


def run(port, commands, timeout=600, cwd=None):
    """Run the client against `port` with a ';'-joined command string, offline-safe.
    Returns (returncode, stdout+stderr). Never raises."""
    b = client_bin()
    if not b:
        return 127, "proxmark3 client not installed"
    cmd = [b, "-p", port, "-c", commands]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "timeout after %ss running: %s" % (timeout, commands)
    except Exception as e:  # noqa: BLE001
        return 1, "%s: %s" % (type(e).__name__, e)


# ---- parsing ---------------------------------------------------------------
_UID_RE = re.compile(r"\bUID\b\s*:?\s*([0-9A-Fa-f ]{6,})")
_ATQA_RE = re.compile(r"\bATQA\b\s*:?\s*([0-9A-Fa-f ]{4,5})")
_SAK_RE = re.compile(r"\bSAK\b\s*:?\s*([0-9A-Fa-f]{2})")


def _clean_hex(s):
    return "".join(c for c in (s or "") if c in "0123456789abcdefABCDEF").upper()


def parse_14a_info(text):
    """Pull {uid, atqa, sak} from `hf 14a info` output. uid is a spaced hex string
    ('04 A2 2B 1C'); atqa/sak are ints. None fields if absent."""
    uid = atqa = sak = None
    m = _UID_RE.search(text or "")
    if m:
        hx = _clean_hex(m.group(1))
        if len(hx) >= 8 and len(hx) % 2 == 0:
            uid = " ".join(hx[i:i + 2] for i in range(0, len(hx), 2))
    m = _ATQA_RE.search(text or "")
    if m:
        hx = _clean_hex(m.group(1))
        if len(hx) >= 4:
            atqa = int(hx[:4], 16)
    m = _SAK_RE.search(text or "")
    if m:
        sak = int(m.group(1), 16)
    return {"uid": uid, "atqa": atqa, "sak": sak}


def parse_dump_json(path):
    """Parse an Iceman MIFARE dump .json -> {uid (spaced hex), atqa, sak,
    blocks [(addr, bytes)]}. Handles the $.Card.{UID,ATQA,SAK} + $.blocks.<n> layout
    (fileutils.c jsfMfc_v2). None on any error."""
    import json
    try:
        with open(path) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    card = d.get("Card", {}) or {}
    uid_hx = _clean_hex(card.get("UID"))
    uid = " ".join(uid_hx[i:i + 2] for i in range(0, len(uid_hx), 2)) if uid_hx else None
    atqa = sak = None
    aq = _clean_hex(card.get("ATQA"))
    if len(aq) >= 4:
        # ATQA bytes are stored in card order; classify() mostly keys on SAK, so the
        # exact byte order only cosmetically affects atqa. Keep as sent.
        atqa = int(aq[:4], 16)
    sk = _clean_hex(card.get("SAK"))
    if sk:
        sak = int(sk[:2], 16)
    blocks = []
    for k, v in sorted((d.get("blocks") or {}).items(), key=lambda kv: int(kv[0])):
        try:
            data = bytes.fromhex(_clean_hex(v))
            if len(data) == 16:
                blocks.append((int(k), data))
        except ValueError:
            pass
    return {"uid": uid, "atqa": atqa, "sak": sak, "blocks": blocks}


def key_map_from_keyfile(path, sectors):
    """Parse hf-mf-<uid>-key.bin -> {(sector,'A'|'B'): keyhex}. Layout (cmdhfmf.c):
    all KeyA (6 bytes * sectors) then all KeyB (6 bytes * sectors). A key of all 00
    or all FF for a sector autopwn never recovered is treated as unknown ONLY if the
    whole file is short; recovered-but-FFFF default keys are legitimately FFFFFFFFFFFF
    so we keep them."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return {}
    ksz = 6
    need = 2 * ksz * sectors
    if len(raw) < need:
        sectors = len(raw) // (2 * ksz)      # tolerate a file sized for fewer sectors
    out = {}
    for s in range(sectors):
        a = raw[ksz * s: ksz * s + ksz]
        b = raw[ksz * sectors + ksz * s: ksz * sectors + ksz * s + ksz]
        if len(a) == ksz and a != b"\x00" * ksz:
            out[(s, "A")] = a.hex().upper()
        if len(b) == ksz and b != b"\x00" * ksz:
            out[(s, "B")] = b.hex().upper()
    return out


def key_map_from_dump(blocks, sectors):
    """Fallback key map from a dump's sector-trailer blocks (keyA = bytes 0-5,
    keyB = bytes 10-15 of each sector's last block). Only for 1K-style 4-block
    sectors; autopwn's key.bin is preferred."""
    by_addr = dict(blocks)
    out = {}
    for s in range(sectors):
        trailer = s * 4 + 3
        d = by_addr.get(trailer)
        if not d or len(d) != 16:
            continue
        a, b = d[0:6], d[10:16]
        if a != b"\x00" * 6:
            out[(s, "A")] = a.hex().upper()
        if b != b"\x00" * 6:
            out[(s, "B")] = b.hex().upper()
    return out


def _find_dump(data_dir, uid_hex, since, prefix="hf-mf-"):
    """Newest <prefix><uid>-dump.json written since `since`, searching the data dir
    first then the client's default dirs. prefix is 'hf-mf-' (Classic), 'hf-mfu-'
    (Ultralight/NTAG) or 'hf-15-' (ISO15693). Returns (json_path, key_path) or
    (None, None); key_path is only meaningful for the Classic prefix."""
    dirs = [data_dir] + [os.path.expanduser(d) for d in _DUMP_SEARCH]
    pats = []
    if uid_hex:
        pats.append("%s%s-dump.json" % (prefix, uid_hex))
    pats.append("%s*-dump.json" % prefix)
    best, best_t = None, since - 1
    for d in dirs:
        for pat in pats:
            for p in glob.glob(os.path.join(d, pat)):
                try:
                    t = os.path.getmtime(p)
                except OSError:
                    continue
                if t >= since and t > best_t:
                    best, best_t = p, t
        if best:
            break
    if not best:
        return None, None
    key = best.replace("-dump.json", "-key.bin")
    return best, (key if os.path.exists(key) else None)


# ---- high level ------------------------------------------------------------
def read_tag(port, timeout=40):
    """One `hf 14a info` -> {uid, atqa, sak} or None if no tag / no client."""
    rc, out = run(port, "hf 14a info", timeout=timeout)
    info = parse_14a_info(out)
    return info if info.get("uid") else None


def autopwn(port, data_dir, sectors=16, timeout=1200):
    """Run `hf mf autopwn` against the card on `port`, writing dumps into data_dir.
    Returns {uid, atqa, sak, blocks, keymap {(sec,'A'/'B'):hex}, sectors_total, raw}
    or None if nothing was recovered. keymap merges the key.bin (authoritative) with
    the dump trailers (fallback)."""
    try:
        os.makedirs(data_dir, exist_ok=True)
    except OSError:
        pass
    start = time.time()
    rc, out = run(port, "hf mf autopwn", timeout=timeout, cwd=data_dir)
    jpath, kpath = _find_dump(data_dir, None, start)
    if not jpath:
        return None
    parsed = parse_dump_json(jpath) or {}
    uid_hex = _clean_hex(parsed.get("uid"))
    keymap = {}
    if kpath:
        keymap.update(key_map_from_keyfile(kpath, sectors))
    if not keymap:
        keymap = key_map_from_dump(parsed.get("blocks") or [], sectors)
    return {"uid": parsed.get("uid"), "atqa": parsed.get("atqa"), "sak": parsed.get("sak"),
            "blocks": parsed.get("blocks") or [], "keymap": keymap,
            "sectors_total": sectors, "raw": out, "dump_json": jpath, "key_bin": kpath}


# ============================================================ Ultralight / NTAG
# `hf mfu info [-k <pwd>]` prints the subtype, GET_VERSION bytes, the NXP
# signature and (when a password is supplied or recovered) the pwd/pack. `hf mfu
# dump [-k <pwd>] -f <file>` writes hf-mfu-<uid>-dump.{bin,json} (4-byte pages).
# A diversified-password tag (Amiibo / transport / Philips) is handled by the
# client's own `hf mfu pwdgen`, which we try before giving up. Everything here is
# a parse of client text / the dump json -- the live `hf mfu` path needs a real
# UL/NTAG card to confirm (not yet tested against one).
_MFU_TYPE_RE = re.compile(r"TYPE:\s*([^\r\n]+)")
_MFU_VER_RE = re.compile(r"Version[.\s]*([0-9A-Fa-f ]{8,})")
_MFU_SIG_RE = re.compile(r"Signature[.\s]*([0-9A-Fa-f ]{8,})")
_MFU_PWD_RE = re.compile(r"Password[.\s]*([0-9A-Fa-f]{8})\D{0,8}pack[.\s]*([0-9A-Fa-f]{4})", re.I)
_PWDGEN_RE = re.compile(r"\b([0-9A-Fa-f]{8})\b\s+\b([0-9A-Fa-f]{4})\b")


def parse_mfu_info(text):
    """Pull {type, version, signature, pwd, pack} from `hf mfu info`. version/
    signature are spaced-hex strings; pwd/pack hex strings or None. type is the
    client's subtype string (e.g. 'NTAG 215 504bytes (NT2H1511G0DU)')."""
    out = {"type": None, "version": None, "signature": None, "pwd": None, "pack": None}
    m = _MFU_TYPE_RE.search(text or "")
    if m:
        out["type"] = m.group(1).strip()
    m = _MFU_VER_RE.search(text or "")
    if m:
        hx = _clean_hex(m.group(1))
        if len(hx) >= 16:
            out["version"] = " ".join(hx[i:i + 2] for i in range(0, 16, 2))
    m = _MFU_SIG_RE.search(text or "")
    if m:
        hx = _clean_hex(m.group(1))
        if len(hx) >= 8:
            out["signature"] = " ".join(hx[i:i + 2] for i in range(0, len(hx), 2))
    m = _MFU_PWD_RE.search(text or "")
    if m:
        out["pwd"], out["pack"] = m.group(1).upper(), m.group(2).upper()
    return out


def parse_pwdgen(text):
    """Pull candidate (pwd, pack) pairs from `hf mfu pwdgen` output (the 'algo pwd
    pack' table). Returns [(pwd, pack), ...], uppercased, deduped in order."""
    out, seen = [], set()
    for m in _PWDGEN_RE.finditer(text or ""):
        pwd, pack = m.group(1).upper(), m.group(2).upper()
        if pwd not in seen and pwd not in ("00000000", "FFFFFFFF"):
            out.append((pwd, pack)); seen.add(pwd)
    return out


def parse_generic_dump(path):
    """Parse any Iceman dump .json (Classic / UL / NTAG / 15693) into
    {uid (spaced hex), card (raw Card dict), blocks [(addr, bytes)]}. Unlike
    parse_dump_json it does NOT force 16-byte blocks, so 4-byte UL/NTAG pages and
    ISO15693 blocks survive. None on error."""
    import json
    try:
        with open(path) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    card = d.get("Card", {}) or {}
    uid_hx = _clean_hex(card.get("UID"))
    uid = " ".join(uid_hx[i:i + 2] for i in range(0, len(uid_hx), 2)) if uid_hx else None
    blocks = []
    for k, v in sorted((d.get("blocks") or {}).items(), key=lambda kv: int(kv[0])):
        try:
            data = bytes.fromhex(_clean_hex(v))
            if data:
                blocks.append((int(k), data))
        except ValueError:
            pass
    return {"uid": uid, "card": card, "blocks": blocks}


# GET_VERSION storage-size byte ([6]) -> (subtype, total pages incl. config).
# producttype byte ([2]): 0x03 = Ultralight EV1, 0x04 = NTAG. Covers the common
# access/amiibo parts; unknown codes fall through to a generic label.
_NTAG_BY_STORAGE = {0x0F: ("NTAG213", 45, 144), 0x11: ("NTAG215", 135, 504),
                    0x13: ("NTAG216", 231, 888)}
_ULEV1_BY_STORAGE = {0x0B: ("Ultralight EV1 (48B)", 20, 48),
                     0x0E: ("Ultralight EV1 (128B)", 41, 128)}


def ntag_type_from_version(version):
    """Map an 8-byte GET_VERSION response -> (subtype_name, total_pages, bytes).
    `version` is bytes or a spaced/packed hex string. Returns None if it isn't a
    recognisable UL-EV1/NTAG GET_VERSION."""
    if isinstance(version, str):
        try:
            version = bytes.fromhex(_clean_hex(version))
        except ValueError:
            return None
    if not version or len(version) < 7:
        return None
    producttype, storage = version[2], version[6]
    if producttype == 0x04 and storage in _NTAG_BY_STORAGE:
        return _NTAG_BY_STORAGE[storage]
    if producttype == 0x03 and storage in _ULEV1_BY_STORAGE:
        return _ULEV1_BY_STORAGE[storage]
    return None


# Common static Ultralight/NTAG passwords tried before giving up (the PWD_AUTH
# default FFFFFFFF, plus a few well-known ones). Diversified passwords come from
# `hf mfu pwdgen`, not this list.
MFU_DEFAULT_PWDS = ["FFFFFFFF", "00000000", "12345678", "11111111"]


def mfu_info(port, pwd=None, timeout=40):
    """`hf mfu info [-k <pwd>]` -> parse_mfu_info dict (+ 'raw'). None if no tag."""
    cmds = "hf mfu info" + (" -k %s" % pwd if pwd else "")
    rc, out = run(port, cmds, timeout=timeout)
    info = parse_mfu_info(out)
    info["raw"] = out
    return info if (info.get("type") or "UID" in out) else None


def mfu_pwd_candidates(port, timeout=40):
    """Ask the client for diversified-password guesses (`hf mfu pwdgen`).
    Returns [(pwd, pack), ...]; empty if the client has none."""
    rc, out = run(port, "hf mfu pwdgen", timeout=timeout)
    return parse_pwdgen(out)


def mfu_dump(port, data_dir, pwd=None, try_defaults=True, timeout=120):
    """Dump an Ultralight/NTAG with `hf mfu dump`. Tries (in order) the given pwd,
    then the static defaults, then the client's pwdgen guesses, stopping at the
    first that yields pages. Returns {uid, type, version, signature, pwd, pack,
    pages [(n, bytes)], raw} or None. Needs a real UL/NTAG card to confirm live."""
    try:
        os.makedirs(data_dir, exist_ok=True)
    except OSError:
        pass
    info = mfu_info(port, pwd=pwd) or {}
    pwds = []
    if pwd:
        pwds.append(pwd)
    if try_defaults:
        pwds += [p for p in MFU_DEFAULT_PWDS if p != pwd]
        pwds += [p for p, _ in mfu_pwd_candidates(port)]
    pwds.append(None)                                   # last: plain, no auth
    seen = set()
    for p in pwds:
        if p in seen:
            continue
        seen.add(p)
        start = time.time()
        cmds = "hf mfu dump" + (" -k %s" % p if p else "")
        run(port, cmds, timeout=timeout, cwd=data_dir)
        jpath, _ = _find_dump(data_dir, None, start, prefix="hf-mfu-")
        parsed = parse_generic_dump(jpath) if jpath else None
        if parsed and parsed.get("blocks"):
            card = parsed.get("card") or {}
            ver = info.get("version") or (" ".join("%02X" % b for b in
                  bytes.fromhex(_clean_hex(card.get("Version")))) if card.get("Version") else None)
            return {"uid": parsed.get("uid"), "type": info.get("type"),
                    "version": ver, "signature": info.get("signature"),
                    "pwd": p if p else info.get("pwd"), "pack": info.get("pack"),
                    "pages": parsed["blocks"], "dump_json": jpath, "raw": info.get("raw")}
    return None


# ================================================================== LF 125 kHz
# `lf search` (Iceman client) ends with "Valid <format> ID found!" and prints the
# id on a line of its own: "EM 410x ID 0F0368568B" for EM4100, "raw: 2006ec0c86"
# for HID Prox and most others. Untested against a real Proxmark: shapes from
# the Iceman client source / docs.
_LF_VALID_RE = re.compile(r"Valid\s+(.+?)\s+ID found", re.I)
_LF_EM_RE = re.compile(r"EM\s?410x\s+ID\s+([0-9A-Fa-f]{10})\b")
_LF_RAW_RE = re.compile(r"\braw:\s*([0-9A-Fa-f]{6,})")


def parse_lf_search(text):
    """`lf search` output -> {fmt, id} or None when no LF tag was found."""
    m = _LF_VALID_RE.search(text or "")
    if not m:
        return None
    fmt = m.group(1).strip()
    em = _LF_EM_RE.search(text)
    raw = em or _LF_RAW_RE.search(text)
    hx = _clean_hex(raw.group(1)) if raw else ""
    return {"fmt": fmt + " (125 kHz)",
            "id": " ".join(hx[i:i + 2] for i in range(0, len(hx), 2)) or "?"}


def lf_search(port, timeout=40):
    """One `lf search` -> parse_lf_search dict (+ 'raw') or None."""
    rc, out = run(port, "lf search", timeout=timeout)
    info = parse_lf_search(out)
    if info:
        info["raw"] = out
    return info


# ================================================================== ISO15693
_15_UID_RE = re.compile(r"UID[.:\s]*([0-9A-Fa-f ]{8,})")
_15_TYPE_RE = re.compile(r"TYPE[.:\s]*([^\r\n]+)")
_15_DSFID_RE = re.compile(r"DSFID[.:\s]*([0-9A-Fa-f]{2})", re.I)
_15_AFI_RE = re.compile(r"\bAFI[.:\s]*([0-9A-Fa-f]{2})", re.I)


def parse_15_info(text):
    """Pull {uid, type, dsfid, afi} from `hf 15 info` / `hf 15 reader`. uid is a
    spaced-hex string (8-byte ISO15693 UID), type the client's description."""
    out = {"uid": None, "type": None, "dsfid": None, "afi": None}
    m = _15_UID_RE.search(text or "")
    if m:
        hx = _clean_hex(m.group(1))
        if len(hx) >= 16:
            hx = hx[:16]
            out["uid"] = " ".join(hx[i:i + 2] for i in range(0, 16, 2))
    m = _15_TYPE_RE.search(text or "")
    if m:
        out["type"] = m.group(1).strip()
    m = _15_DSFID_RE.search(text or "")
    if m:
        out["dsfid"] = m.group(1).upper()
    m = _15_AFI_RE.search(text or "")
    if m:
        out["afi"] = m.group(1).upper()
    return out


def read_15(port, timeout=40):
    """One `hf 15 reader` -> parse_15_info dict (+ 'raw') or None if no 15693 tag.
    Used as the detect fallback when `hf 14a info` finds nothing."""
    rc, out = run(port, "hf 15 reader", timeout=timeout)
    info = parse_15_info(out)
    if not info.get("uid"):
        rc, out = run(port, "hf 15 info", timeout=timeout)   # retry, fuller probe
        info = parse_15_info(out)
    info["raw"] = out
    return info if info.get("uid") else None


def dump_15(port, data_dir, timeout=120):
    """`hf 15 dump` an ISO15693 tag -> {uid, type, dsfid, afi, blocks [(n,bytes)],
    raw}. None if nothing read. Needs a real 15693/iCode tag to confirm live."""
    try:
        os.makedirs(data_dir, exist_ok=True)
    except OSError:
        pass
    info = read_15(port) or {}
    start = time.time()
    run(port, "hf 15 dump", timeout=timeout, cwd=data_dir)
    jpath, _ = _find_dump(data_dir, None, start, prefix="hf-15-")
    parsed = parse_generic_dump(jpath) if jpath else None
    blocks = parsed["blocks"] if parsed else []
    if not info.get("uid") and not blocks:
        return None
    return {"uid": info.get("uid") or (parsed and parsed.get("uid")),
            "type": info.get("type"), "dsfid": info.get("dsfid"),
            "afi": info.get("afi"), "blocks": blocks,
            "dump_json": jpath, "raw": info.get("raw")}


# ================================================================== DESFire
_DES_UID_RE = re.compile(r"UID[.:\s]*([0-9A-Fa-f ]{10,})")
_DES_FREE_RE = re.compile(r"Free[ _]?mem(?:ory)?[.:\s]*([0-9]+)", re.I)
_DES_AID_RE = re.compile(r"\bAID[.:\s]*([0-9A-Fa-f]{6})", re.I)
_DES_VER_RE = re.compile(r"(?:Major|version)[.:\s]*v?([0-9]+\.[0-9]+)", re.I)


def parse_mfdes_info(text):
    """Pull {uid, free_mem, applications [aid,...], version} from `hf mfdes info`.
    Identify-only: DESFire data needs per-app keys this app cannot recover."""
    out = {"uid": None, "free_mem": None, "applications": [], "version": None}
    m = _DES_UID_RE.search(text or "")
    if m:
        hx = _clean_hex(m.group(1))
        if len(hx) >= 14:
            out["uid"] = " ".join(hx[i:i + 2] for i in range(0, len(hx), 2))
    m = _DES_FREE_RE.search(text or "")
    if m:
        out["free_mem"] = int(m.group(1))
    seen = set()
    for am in _DES_AID_RE.finditer(text or ""):
        aid = am.group(1).upper()
        if aid not in seen and aid != "000000":
            out["applications"].append(aid); seen.add(aid)
    m = _DES_VER_RE.search(text or "")
    if m:
        out["version"] = m.group(1)
    return out


def mfdes_info(port, timeout=60):
    """`hf mfdes info` -> parse_mfdes_info dict (+ 'raw'). None if no DESFire tag.
    Needs a real DESFire/JCOP card to confirm live."""
    rc, out = run(port, "hf mfdes info", timeout=timeout)
    info = parse_mfdes_info(out)
    info["raw"] = out
    return info if info.get("uid") else None


# ============================================================ emulate / clone
def is_magic(port, timeout=30):
    """True if the card on `port` is a gen1a 'magic' MIFARE Classic (writable
    block 0), detected from the `hf 14a info` magic-capability line. Used to
    decide whether a clone can be written with `hf mf cload`."""
    rc, out = run(port, "hf 14a info", timeout=timeout)
    t = (out or "").lower()
    return "magic capabilities" in t and ("gen 1a" in t or "gen1a" in t)


def sim_start(port, dump_json, size="1k", uid=None):
    """Load a recovered dump into the Proxmark's emulator memory and start
    simulating it as a MIFARE Classic. `hf mf eload` then `hf mf sim` -- sim
    blocks until the client is stopped, so this returns the live subprocess
    (Popen); the caller terminates it to stop emulation. None if no client.
    Needs a real Proxmark to confirm live."""
    b = client_bin()
    if not b or not dump_json:
        return None
    base = dump_json[:-10] if dump_json.endswith("-dump.json") else dump_json
    flag = {"mini": "--mini", "1k": "--1k", "2k": "--2k", "4k": "--4k"}.get(str(size).lower(), "--1k")
    cmds = "hf mf eload -f %s; hf mf sim %s%s" % (base, flag, (" -u %s" % uid.replace(" ", "")) if uid else "")
    try:
        return subprocess.Popen([b, "-p", port, "-c", cmds],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except Exception:  # noqa: BLE001
        return None


def clone_magic(port, dump_json, timeout=120):
    """Write a recovered dump to a gen1a magic card with `hf mf cload`.
    Returns (ok, output). Needs a real Proxmark + magic card to confirm live."""
    if not dump_json:
        return False, "no dump file"
    rc, out = run(port, "hf mf cload -f %s" % dump_json, timeout=timeout)
    ok = rc == 0 and ("copying" in (out or "").lower() or "wrote" in (out or "").lower()
                      or "ok" in (out or "").lower())
    return ok, out


if __name__ == "__main__":
    import json
    import sys
    a = sys.argv[1:]
    if not a or a[0] == "status":
        print(json.dumps({"ok": available(), "bin": client_bin(), "version": version()}))
    elif a[0] == "read" and len(a) >= 2:
        print(json.dumps({"ok": True, "tag": read_tag(a[1])}))
    elif a[0] == "autopwn" and len(a) >= 3:
        r = autopwn(a[1], a[2])
        print(json.dumps({"ok": r is not None,
                          "uid": r and r["uid"],
                          "keys": r and {"%d%s" % (s, kt): v for (s, kt), v in r["keymap"].items()}}))
    elif a[0] == "mfu" and len(a) >= 2:
        print(json.dumps({"ok": True, "info": mfu_info(a[1])}))
    elif a[0] == "iso15" and len(a) >= 2:
        print(json.dumps({"ok": True, "tag": read_15(a[1])}))
    elif a[0] == "desfire" and len(a) >= 2:
        print(json.dumps({"ok": True, "info": mfdes_info(a[1])}))
    else:
        print("usage: proxmark.py {status | read <port> | autopwn <port> <data_dir> |"
              " mfu <port> | iso15 <port> | desfire <port>}")
        sys.exit(2)
