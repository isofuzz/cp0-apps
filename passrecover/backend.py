#!/usr/bin/env python3
"""recover backend: file-type detection, hash extraction and the hashcat / john
cracking plumbing, all of it UI-free so the GUI (main.py) and the headless CLI
(cli.py) share one implementation.

For your own gear only. This recovers the password to a file or hash you own and
forgot. It never touches anything over a network and it only ever runs the local
crackers against the local wordlists in ~/wordlists.

What the device actually has (checked on hardware):
  * hashcat 6.2.6 with the PoCL CPU backend  -> the main cracker (`-m <mode>`).
  * john 1.9.0 (stock Debian, no jumbo)       -> auto-detects a handful of raw
    formats; used as a fallback when no hashcat mode is known.
  * zip/unzip/openssl/ssh-keygen/gpg present; 7z/rar absent.
  * Debian's john has none of the jumbo `*2john` extractors (zip2john, pdf2john,
    keepass2john, ssh2john, office2john). So:
      - ZIP  -> a small bundled pure-python extractor here (ZipCrypto + WinZip
                AES) produces the hashcat hash directly. No external tool needed.
      - a raw hash (the `hash` flow) -> always works, hashcat -m <mode> or john.
      - pdf / office / keepass / ssh-key / luks / 7z -> detected, and if the
        matching `*2john` ever gets installed we use it; otherwise we report
        "install john-jumbo (the *2john extractors) to enable" rather than fail
        silently.

The FAKE gate: how the preview and the CLI smoke test serve a fake flow
without a device.
  * detect() and the zip hash extractor are pure-python file reads, so they run
    for real everywhere (that is what makes `cp0-passrecover detect <file>` useful on
    a desktop too).
  * the actual crack (shelling out to hashcat / john) is gated on FAKE. FAKE is
    True whenever the real crackers are absent (any desktop), under the preview or
    `cp0-app test` (CP0_HEADLESS with no CP0_REAL), or when CP0_FAKE=1 is forced.
    The CLI sets CP0_REAL=1 so that on the device it cracks for real even though
    it runs headless (no framebuffer); on a desktop the tools are missing so it
    still falls back to the fake flow.
"""
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import zlib

import cp0

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
WORDLIST_DIR = os.path.expanduser("~/wordlists")
# lists big enough that an on-device run on the 4xA53 takes minutes to hours; the
# UI asks you to confirm before starting one of these (fast.txt runs freely).
SLOW_LISTS = ("rockyou", "mega")


def _real_tools():
    return bool(shutil.which("hashcat") or shutil.which("john"))


# FAKE: serve a fake flow instead of shelling out to a real cracker. See the
# module docstring for the full truth table.
if os.environ.get("CP0_FAKE") == "1":
    FAKE = True
else:
    FAKE = (bool(cp0.HEADLESS) and os.environ.get("CP0_REAL") != "1") or not _real_tools()


# ---------------------------------------------------------------- subprocess
_PROCS = []


def _run(args, timeout=20, **kw):
    """Run once, capture text. Returns stdout ('' on any failure). Never raises."""
    try:
        return subprocess.run(args, capture_output=True, text=True,
                              timeout=timeout, **kw).stdout
    except Exception:  # noqa: BLE001
        return ""


def _spawn(args, **kw):
    if args and os.path.basename(args[0]) in cp0.HEAVY:
        args = cp0.capped(args)                  # crackers get a memory ceiling
    p = subprocess.Popen(args, **kw)
    _PROCS.append(p)
    return p


def _kill(p):
    try:
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=0.6)
            except Exception:  # noqa: BLE001
                p.kill()
    except Exception:  # noqa: BLE001
        pass


def kill_all():
    for p in _PROCS:
        _kill(p)
    _PROCS.clear()


def have(tool):
    return bool(shutil.which(tool))


# ---------------------------------------------------------------- detection
# File types we know how to name. Each also maps to how we'd extract a hash.
TYPES = ("zip", "office", "pdf", "keepass", "ssh-key", "luks", "7z", "gpg", "unknown")

# which *2john extractor each type needs (None = we have a bundled extractor or
# the hash is already raw). Used for the honest "install john-jumbo" message.
_EXTRACTOR = {
    "pdf": "pdf2john", "office": "office2john", "keepass": "keepass2john",
    "ssh-key": "ssh2john", "7z": "7z2john", "gpg": "gpg2john",
}

_OFFICE_MARKERS = (b"[Content_Types].xml", b"word/", b"xl/", b"ppt/", b"docProps/")


def detect(path):
    """Best-effort file-type sniff from magic bytes / structure. Returns one of
    TYPES. Pure read, runs for real everywhere. A missing real file -> 'unknown'
    (the caller checks existence); the FAKE sample path -> 'zip' for the preview."""
    if FAKE and not os.path.exists(path):
        return "zip"
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return "unknown"
    if head[:4] == b"PK\x03\x04" or head[:4] == b"PK\x05\x06":
        return "office" if _zip_is_office(path) else "zip"
    if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "office"                       # OLE2 (password-protected .doc/.xls)
    if head[:4] == b"%PDF":
        return "pdf"
    if head[:8] == b"\x03\xd9\xa2\x9ag\xfbKT" or head[:4] == b"\x03\xd9\xa2\x9a":
        return "keepass"                      # KDBX magic 9AA2D903 / sig2
    if head.startswith(b"-----BEGIN") and b"PRIVATE KEY" in _head_line(path):
        return "ssh-key"
    if head[:6] == b"LUKS\xba\xbe":
        return "luks"
    if head[:6] == b"7z\xbc\xaf\x27\x1c":
        return "7z"
    if head[:1] in (b"\x85", b"\x99", b"\x95", b"\xc1", b"\x8c"):
        return "gpg"                          # OpenPGP packet tag (best effort)
    return "unknown"


def _head_line(path):
    try:
        with open(path, "rb") as f:
            return f.readline(128)
    except OSError:
        return b""


def _zip_is_office(path):
    """A docx/xlsx/pptx/odf is a zip; tell it apart from a plain protected zip."""
    try:
        for e in _zip_entries(path):
            name = e["name"]
            if name == "[Content_Types].xml" or name.startswith(
                    ("word/", "xl/", "ppt/", "docProps/", "mimetypeapplication")):
                return True
            if name == "mimetype":
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


# ---------------------------------------------------------------- zip parsing
# A minimal central-directory + local-header reader, enough to pull the bits the
# hashcat zip modes need. We read the central directory (authoritative) and then
# the matching local header for the encrypted data offset.
def _zip_entries(path):
    """Yield dicts for each central-directory entry:
        name, flag, method, time, crc, csize, usize, lho (local header offset).
    Central-dir header (PK\\x01\\x02) field offsets: flag@8 method@10 time@12
    date@14 crc@16 csize@20 usize@24 namelen@28 extralen@30 commentlen@32 lho@42."""
    with open(path, "rb") as f:
        data = f.read()
    # find the End Of Central Directory record (scan back for PK\x05\x06)
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0:
        return
    cd_off = struct.unpack_from("<I", data, eocd + 16)[0]
    n = struct.unpack_from("<H", data, eocd + 10)[0]
    p = cd_off
    for _ in range(n):
        if data[p:p + 4] != b"PK\x01\x02":
            break
        (flag, method, dtime, ddate, crc, csize, usize) = struct.unpack_from(
            "<HHHHIII", data, p + 8)
        nlen, elen, clen = struct.unpack_from("<HHH", data, p + 28)
        lho = struct.unpack_from("<I", data, p + 42)[0]
        name = data[p + 46:p + 46 + nlen].decode("utf-8", "replace")
        yield {"name": name, "flag": flag, "method": method, "time": dtime,
               "crc": crc, "csize": csize, "usize": usize, "lho": lho}
        p += 46 + nlen + elen + clen


def _zip_local(path, entry):
    """Return (data_offset, extra_bytes) for an entry's LOCAL header, and its
    local extra field (where the WinZip-AES 0x9901 record lives)."""
    with open(path, "rb") as f:
        f.seek(entry["lho"])
        hdr = f.read(30)
        if hdr[:4] != b"PK\x03\x04":
            return None, b""
        nlen, elen = struct.unpack_from("<HH", hdr, 26)
        f.seek(entry["lho"] + 30 + nlen)
        extra = f.read(elen)
        data_off = entry["lho"] + 30 + nlen + elen
        return data_off, extra


def _read_at(path, off, n):
    with open(path, "rb") as f:
        f.seek(off)
        return f.read(n)


def _aes_params(extra):
    """Parse the WinZip-AES 0x9901 extra record -> (strength, real_method) or
    None. strength: 1=AES-128, 2=AES-192, 3=AES-256."""
    i = 0
    while i + 4 <= len(extra):
        hid, hsz = struct.unpack_from("<HH", extra, i)
        body = extra[i + 4:i + 4 + hsz]
        if hid == 0x9901 and len(body) >= 7:
            strength = body[4]
            real_method = struct.unpack_from("<H", body, 5)[0]
            return strength, real_method
        i += 4 + hsz
    return None


_AES_SALT_LEN = {1: 8, 2: 12, 3: 16}


def _hexs(b):
    return b.hex()


def zip_hash(path):
    """Build the hashcat hash string for the first encrypted entry in a zip.
    Returns (hash_string, hashcat_mode) or raises ValueError with a reason.
    Handles WinZip AES (mode 13600, $zip2$) and legacy ZipCrypto ($pkzip2$,
    17210 stored / 17200 compressed)."""
    enc = None
    for e in _zip_entries(path):
        if e["flag"] & 0x1:                   # bit 0 = encrypted
            enc = e
            break
    if enc is None:
        raise ValueError("no encrypted entry in this zip (nothing to recover)")

    if enc["method"] == 99:                   # WinZip AES
        return _zip_hash_aes(path, enc)
    return _zip_hash_pkzip(path, enc)


def _zip_hash_aes(path, e):
    data_off, extra = _zip_local(path, e)
    ap = _aes_params(extra)
    if not ap:
        raise ValueError("AES zip but no 0x9901 record")
    strength, _real = ap
    slen = _AES_SALT_LEN.get(strength)
    if not slen:
        raise ValueError("unknown AES strength %d" % strength)
    blob = _read_at(path, data_off, e["csize"])
    salt = blob[:slen]
    pw_verify = blob[slen:slen + 2]
    auth = blob[-10:]
    cdata = blob[slen + 2:-10]
    # $zip2$*type*enc*magic*salt*verify*complen*data*auth*$/zip2$
    h = "$zip2$*0*%d*0*%s*%s*%d*%s*%s*$/zip2$" % (
        strength, _hexs(salt), _hexs(pw_verify), len(cdata), _hexs(cdata), _hexs(auth))
    return h, 13600


# ZipCrypto / legacy PKWARE. hashcat $pkzip2$ single-file, full-data encoding
# (data_type_enum = 2, so hashcat does a true inflate + CRC32 verify):
#   $pkzip2$ H*CS*DTE*MT*CL*UL*CR*OF*OX*CT*DL*c1*c2*DATA *$/pkzip2$
#   H=1 (one file), CS=1 (1-byte check), DTE=2 (full data), MT=0,
#   CL=compressed len (incl the 12-byte crypto header), UL=uncompressed len,
#   CR=crc32, OF=local-header offset, OX=data offset, CT=compression type
#   (0 stored / 8 deflate), DL=bytes of DATA included (=CL here), c1=high word of
#   CRC32 (its high byte is the quick-check for a normal zip), c2=the DOS mod time
#   (its high byte is the quick-check for a streaming/data-descriptor zip),
#   DATA=the whole encrypted blob in hex (starts with the 12-byte header).
# Mode: 17210 if stored (method 0), else 17200 (deflate). hashcat's MAX_DATA for
# these single-file modes is 320 KiB; past that it needs the offline multi-file
# modes, so we refuse rather than emit a hash hashcat will reject.
_PKZIP_MAX = 320 * 1024

def _zip_hash_pkzip(path, e):
    data_off = _zip_local(path, e)[0]
    blob = _read_at(path, data_off, e["csize"])
    if len(blob) < 12:
        raise ValueError("ZipCrypto entry too short")
    if len(blob) > _PKZIP_MAX:
        raise ValueError("entry is %d KiB, past hashcat's 320 KiB single-file "
                         "limit. crack it offline with zip2john + -m 17225"
                         % (len(blob) // 1024))
    mode = 17210 if e["method"] == 0 else 17200
    c1 = (e["crc"] >> 16) & 0xffff
    c2 = e.get("time", 0) & 0xffff
    h = "$pkzip2$1*1*2*0*%x*%x*%08x*%x*%x*%d*%x*%04x*%04x*%s*$/pkzip2$" % (
        e["csize"], e["usize"], e["crc"], e["lho"], data_off, e["method"],
        len(blob), c1, c2, _hexs(blob))
    return h, mode


# ---------------------------------------------------------------- extract
def extract_hash(path):
    """Turn a protected file into a crackable hash. Returns a dict:
        {"ok": True, "hash": "<hashcat hash>", "type": "zip", "mode": 13600}
      or {"ok": False, "error": "..."}.
    ZIP is handled by the bundled extractor. Other known types use their
    `*2john` extractor if it happens to be installed, else report what to do."""
    if FAKE and not os.path.exists(path):
        return {"ok": True, "type": "zip", "mode": 13600,
                "hash": "$zip2$*0*3*0*c0ffee1234567890*4a17*48*"
                        "d34db33fcafef00ddecafbad0000111122223333444455556666777788"
                        "889999aabbccddeeff00*0123456789abcdef0011*$/zip2$"}
    if not os.path.exists(path):
        return {"ok": False, "error": "no such file: %s" % path}
    t = detect(path)
    if t in ("zip", "office"):
        try:
            h, mode = zip_hash(path)
            return {"ok": True, "type": t, "mode": mode, "hash": h}
        except ValueError as ex:
            # an office file that is a plain (unprotected) zip, or a format we
            # can't bundle -> fall through to the *2john advice if one applies
            if t == "office":
                return _extractor_hash(path, t)
            return {"ok": False, "type": t, "error": str(ex)}
    if t == "unknown":
        return {"ok": False, "type": t,
                "error": "unrecognised file type. if it is a raw hash, use the "
                         "`hash` flow with --mode"}
    return _extractor_hash(path, t)


def _extractor_hash(path, t):
    """Use the matching `*2john` if present, else explain how to enable it."""
    tool = _EXTRACTOR.get(t)
    found = _find_2john(tool) if tool else None
    if not found:
        return {"ok": False, "type": t,
                "error": "%s needs the '%s' extractor (not in Debian's john). "
                         "Install john-jumbo (the *2john tools) to enable %s here."
                         % (t, tool or "*2john", t)}
    out = _run([found[0], *found[1:], path] if isinstance(found, tuple) else [found, path],
               timeout=60)
    line = next((l for l in out.splitlines() if "$" in l or ":" in l), "").strip()
    if not line:
        return {"ok": False, "type": t, "error": "%s produced no hash" % tool}
    # *2john lines are usually "name:$hash$..."; keep from the first '$' or ':'
    h = line.split(":", 1)[1] if ":" in line and "$" in line.split(":", 1)[1] else line
    return {"ok": True, "type": t, "mode": None, "hash": h}


def _find_2john(tool):
    """Locate a *2john extractor by a few common names / dirs, or None."""
    if not tool:
        return None
    for cand in (tool, tool + ".py", tool + ".pl"):
        p = shutil.which(cand)
        if p:
            return p if cand == tool else (cand.endswith(".py") and
                                           ("python3", p) or ("perl", p))
    for d in ("/usr/sbin", "/usr/bin", "/usr/share/john", "/usr/local/bin"):
        for cand in (tool, tool + ".py", tool + ".pl"):
            p = os.path.join(d, cand)
            if os.path.exists(p):
                if p.endswith(".py"):
                    return ("python3", p)
                if p.endswith(".pl"):
                    return ("perl", p)
                return p
    return None


# ---------------------------------------------------------------- mode mapping
# hashcat -m for a hash we recognise by its prefix (so the `hash` flow can
# auto-pick a mode for the common structured hashes). Raw hex hashes have no
# prefix, so you supply --mode, or we fall back to john's auto-detect.
def hashcat_mode(h):
    h = (h or "").strip()
    if h.startswith("$zip2$"):
        return 13600
    if h.startswith("$pkzip2$"):
        # "*8*" compression-method field: 0 = stored -> 17210, else 17200
        parts = h.split("*")
        try:
            return 17210 if parts[8] == "0" else 17200
        except IndexError:
            return 17200
    prefixes = {
        "$1$": 500, "$2": 3200, "$5$": 7400, "$6$": 1800, "$y$": 1800,
        "$apr1$": 1600, "$P$": 400, "$H$": 400, "$7z$": 11600, "$gpg$": 17010,
        "$office$": 9600, "$oldoffice$": 9700, "$krb5": 13100, "$sshng$": 22921,
        "$keepass$": 13400, "$pdf$": None, "$RAR3$": 12500,
    }
    for pre, m in prefixes.items():
        if h.startswith(pre):
            return m
    return None


# ---------------------------------------------------------------- wordlists
def _human_count(n):
    if n >= 1_000_000:
        return "%.1fM lines" % (n / 1e6)
    if n >= 1_000:
        return "%dk lines" % (n // 1000)
    return "%d lines" % n


def _human_bytes(b):
    for unit in ("B", "K", "M", "G"):
        if b < 1024:
            return "%.0f%s" % (b, unit)
        b /= 1024.0
    return "%.1fT" % b


def _wordlist_size(path):
    try:
        b = os.path.getsize(path)
    except OSError:
        return "?"
    if b > 80 * 1024 * 1024:               # mega-class: don't scan, just size it
        return _human_bytes(b)
    out = _run(["wc", "-l", path], timeout=10).split()
    if out and out[0].isdigit():
        return _human_count(int(out[0]))
    return _human_bytes(b)


def list_wordlists():
    """The wordlists under ~/wordlists/*.txt. Each dict: name, path, size, slow.
    FAKE serves the three installed lists so the picker / CLI preview."""
    if FAKE:
        d = WORDLIST_DIR
        return [
            {"name": "fast.txt", "path": os.path.join(d, "fast.txt"),
             "size": "100k lines", "slow": False, "lines": 100000},
            {"name": "rockyou.txt", "path": os.path.join(d, "rockyou.txt"),
             "size": "14.3M lines", "slow": True, "lines": 14344391},
            {"name": "mega.txt", "path": os.path.join(d, "mega.txt"),
             "size": "280M", "slow": True, "lines": None},
        ]
    try:
        names = sorted(os.listdir(WORDLIST_DIR))
    except OSError:
        return []
    out = []
    for n in names:
        if not n.endswith(".txt"):
            continue
        path = os.path.join(WORDLIST_DIR, n)
        if not os.path.isfile(path):
            continue
        out.append({"name": n, "path": path, "size": _wordlist_size(path),
                    "slow": any(k in n.lower() for k in SLOW_LISTS), "lines": None})
    return out


def wordlist_path(name):
    """Map a wordlist name ('fast', 'fast.txt', or a path) to a full path."""
    if not name:
        name = "fast"
    if os.path.sep in name or os.path.exists(name):
        return os.path.abspath(os.path.expanduser(name))
    base = name if name.endswith(".txt") else name + ".txt"
    return os.path.join(WORDLIST_DIR, base)


# ---------------------------------------------------------------- crack
class Crack:
    """Run a real crack of a hash against a wordlist, on the device, in the
    background so the UI stays live (read .done / .found / .status / .error like
    the wifi app's Crack). `hash_input` is a hash string or a path to a file of
    hashes. Prefers hashcat -m <mode> (auto from the hash prefix, or explicit);
    falls back to john's auto-detect when no mode is known. For your own gear only.

    Exposes: done, found (password or None), status (progress line), error, tool,
    mode, elapsed, and `exhausted` (ran the whole list with no hit)."""

    def __init__(self, hash_input, wordlist, mode=None):
        self.wordlist = wordlist
        self.wl_name = os.path.basename(wordlist) if wordlist else "?"
        self.mode = mode
        self.start_t = time.time()
        self.done = False
        self.found = None
        self.status = "starting..."
        self.tool = None
        self.error = None
        self.outfile = None
        self._p = None
        self._stopped = False
        self._lock = threading.Lock()
        self._hashfile, self._hashstr = self._materialise(hash_input)
        if FAKE:
            self._start_fake()
            return
        self._start_real()

    # a hash string is written to a one-line file under data/; a real path is used
    # as-is. Returns (hashfile_path, hash_string_or_None).
    def _materialise(self, hash_input):
        looks_like_hash = isinstance(hash_input, str) and (
            "$" in hash_input or (len(hash_input) <= 4096 and "\n" not in hash_input
                                  and not os.path.exists(hash_input)))
        if looks_like_hash and not (os.path.sep in hash_input and os.path.exists(hash_input)):
            try:
                os.makedirs(DATA_DIR, exist_ok=True)
                hf = os.path.join(DATA_DIR, "hash-%d.txt" % int(time.time() * 1000))
                with open(hf, "w") as f:
                    f.write(hash_input.strip() + "\n")
                return hf, hash_input.strip()
            except OSError:
                return hash_input, hash_input.strip()
        # a path to an existing hash file
        try:
            with open(hash_input) as f:
                first = f.readline().strip()
        except OSError:
            first = ""
        return hash_input, first

    @property
    def elapsed(self):
        return time.time() - self.start_t

    @property
    def exhausted(self):
        return self.done and self.found is None and self.error is None

    def _set(self, **kw):
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)

    # ---- FAKE: never shells out; a found + a not-found path for the preview
    def _start_fake(self):
        self.tool = "hashcat"
        self.mode = self.mode or hashcat_mode(self._hashstr) or 13600
        found = None if "mega" in self.wl_name.lower() else "hunter2"
        steps = ["Progress...: 2048/100000 (2.0%)",
                 "Progress...: 41000/100000 (41.0%)",
                 "Progress...: 100000/100000 (100%)"]

        def run():
            for st in steps:
                if self._stopped:
                    return
                self._set(status=st)
                time.sleep(0.8)
            self._set(found=found, status="done", done=True)

        threading.Thread(target=run, daemon=True).start()

    # ---- real device paths (gated out of FAKE / preview)
    def _start_real(self):
        if not self.wordlist or not os.path.exists(self.wordlist):
            self._set(error="wordlist not found: %s" % self.wordlist, done=True)
            return
        mode = self.mode if self.mode is not None else hashcat_mode(self._hashstr)
        if mode is not None and shutil.which("hashcat"):
            self._start_hashcat(mode)
        elif shutil.which("john"):
            self._start_john()
        elif shutil.which("hashcat"):
            self._set(error="no hashcat mode for this hash; pass --mode N",
                      done=True)
        else:
            self._set(error="neither hashcat nor john is installed", done=True)

    def _start_hashcat(self, mode):
        self.tool = "hashcat"
        self.mode = mode
        self.outfile = self._hashfile + ".cracked"
        try:
            os.remove(self.outfile)
        except OSError:
            pass
        # PoCL CPU backend on the A53s needs --force; --potfile-disable keeps runs
        # independent; status lines give us a progress read.
        self._p = _spawn(["hashcat", "-m", str(mode), "-a", "0", "--force",
                          "--potfile-disable", "-o", self.outfile,
                          "--status", "--status-timer", "5",
                          self._hashfile, self.wordlist],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, text=True, bufsize=1)
        threading.Thread(target=self._read_hashcat, daemon=True).start()

    def _read_hashcat(self):
        try:
            for line in self._p.stdout:
                s = line.strip()
                if s.startswith("Progress") and "/" in s:
                    self._set(status=s[:58])
                elif s.startswith("Status") and "Cracked" in s:
                    self._set(status="cracked")
                elif "All hashes" in s and "exhausted" in s.lower():
                    self._set(status="exhausted")
        except Exception:  # noqa: BLE001
            pass
        key = None
        try:                                    # outfile line: <hash>:<password>
            with open(self.outfile, errors="replace") as f:
                for line in f:
                    line = line.rstrip("\n")
                    if line:
                        key = line.rsplit(":", 1)[-1]
                        break
        except OSError:
            pass
        self._set(found=key, done=True)

    def _start_john(self):
        self.tool = "john"
        pot = self._hashfile + ".pot"
        try:
            os.remove(pot)
        except OSError:
            pass
        self._pot = pot
        self._p = _spawn(["john", "--wordlist=" + self.wordlist, "--pot=" + pot,
                          self._hashfile],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, text=True, bufsize=1)
        threading.Thread(target=self._read_john, daemon=True).start()

    def _read_john(self):
        try:
            for line in self._p.stdout:
                s = line.strip()
                if s and not s.startswith(("Loaded", "Warning", "Press", "Will run")):
                    self._set(status=s[:58])
        except Exception:  # noqa: BLE001
            pass
        key = None
        out = _run(["john", "--show", "--pot=" + getattr(self, "_pot", ""),
                    self._hashfile], timeout=15)
        for line in out.splitlines():
            if ":" in line and not line.endswith("password hash cracked") \
                    and "password hash" not in line:
                key = line.split(":", 1)[-1] if line.count(":") == 1 else \
                    line.split(":", 2)[1]
                if key:
                    break
        self._set(found=key or None, done=True)

    def stop(self):
        self._stopped = True
        _kill(self._p)
        self._p = None


def crack(hashfile_or_string, wordlist, mode=None):
    """Convenience: build and start a background Crack. The GUI and the CLI both
    read .done / .found / .exhausted / .error / .status off the returned object."""
    return Crack(hashfile_or_string, wordlist, mode=mode)


def restore_all():
    kill_all()


# the crc helper is kept available for a future CRC-verify of a pkzip hit
def _crc32(b):
    return zlib.crc32(b) & 0xffffffff
