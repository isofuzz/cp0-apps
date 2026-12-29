"""Read any PDF (datasheets, manuals, app notes, papers) for the agent, behind `cp0-tool pdf`.

CLI (`cp0-tool datasheet` is the same thing):
  cp0-tool pdf PART                     a part name ("BMI270"): finds its datasheet PDF by search
                                          (maker's site first) and reads that; works with all options
  cp0-tool pdf URL|PATH                 = --toc: title, pages, a map of the sections with pdf
                                          page numbers (datasheet sections first: pinout, absolute
                                          maximum, electrical, I2C/SPI, register map, package...)
  cp0-tool pdf URL|PATH --find "words"  the pages about those words, the matching lines with
                                          the table rows around them (~7 kB); several --find in one
                                          call each get their share; with --pages only those pages
  cp0-tool pdf URL|PATH --pages 12-14   those pages (~7 kB, at most 10)
  --max N                               how much text to print (default 7000 chars)

Library (import pdftools):
  doc = pdftools.load(src)              Doc: .pages [str], .title, .src, .cached; raises PdfError
  pdftools.toc(doc) -> {"title", "pages", "kind": "datasheet"|"document", "sections": [(name, [pages])],
                        "headings": [(number, title, page)]}
  pdftools.find(doc, words, limit) -> {"words", "used" (words searched, maybe synonyms), "hits":
                        [{"page", "text"}], "also": [pages], "cut"}
  pdftools.pages(doc, a, b, limit) -> {"hits": [{"page", "text"}], "cut"}
  pdftools.format_toc / format_find  the CLI's text for those dicts

How: the PDF is downloaded (20 MB cap, 40 s) into ~/tmp/cp0-pdf, `pdftotext -layout` (poppler-utils:
cardputer repo system/pdf/install.sh; ~20 MB RAM, ~5 s for 100 pages on the Zero) turns it into
text, the PDF is deleted and the text kept by URL hash, so follow-ups take ~0.1 s. Cached text older
than 12 h, or past 30 MB in all, is removed on the next run. Page numbers are the PDF's own (1 = first
sheet), which can differ from the numbers printed on the pages. Runs of spaces are squeezed to two,
so table rows stay rows. Scanned PDFs (no text layer) are reported as such; there's no OCR here.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
CACHE = os.environ.get("CP0_PDF_CACHE") or os.path.join(HOME, "tmp/cp0-pdf")
MAX_PDF = 20 << 20
DL_SECS, PDF_SECS = 40, 60
MAX_PAGES = 400
KEEP_SECS, KEEP_BYTES = 12 * 3600, 30 << 20
OUT_MAX = 7000
UA = "Mozilla/5.0 (X11; Linux aarch64) cp0-pdf/1.0"

# Sections people ask a datasheet for, and how their headings usually read.
DATASHEET = [
    ("features", r"features|key features|highlights"),
    ("pinout", r"pin[- ]?outs?|pins|pin (configuration|assignments?|descriptions?|functions?|definitions?|list)s?"
               r"|pin connections?|terminal (configuration|functions)|pin map|pin layout|pin-out and connection"),
    ("absolute maximum ratings", r"absolute maximum"),
    ("recommended operating conditions", r"recommended operating|operating (conditions|range)"),
    ("electrical characteristics", r"(electrical|dc|ac|power supply) (characteristics|specifications|specs)"
                                   r"|specifications?$"),
    ("timing", r"timing (characteristics|requirements|diagrams?|specifications)|switching characteristics"),
    ("power / current", r"(power|current) consumption|supply current|power modes|power management"),
    ("block diagram", r"(functional )?block diagram"),
    ("I2C / SPI / UART interface", r"(i2c|i²c|spi|uart|serial|digital|host) (interface|bus|communication)s?"
                                   r"|digital interfaces|i2c address|slave address"),
    ("register map", r"register (map|summary|overview|descriptions?|list|set)|memory map"),
    ("typical application", r"typical (application|circuit|connection)|application (circuit|information|notes?)"),
    ("layout guidelines", r"layout (guidelines|recommendations|considerations)"),
    ("package / dimensions", r"package (information|dimensions|outline|drawing)|mechanical (data|dimensions|drawing)"
                             r"|outline dimensions|packaging|footprint|land pattern"),
    ("ordering information", r"ordering (information|code)|part number"),
    ("thermal", r"thermal (information|characteristics|resistance)"),
]
# Other kinds of PDF (manuals, papers): shown when found.
GENERAL = [
    ("abstract / summary", r"abstract|summary|overview"),
    ("introduction", r"introduction|getting started|quick start"),
    ("installation / setup", r"installation|setup|set up|configuration"),
    ("usage / operation", r"usage|operation|operating instructions|how to use"),
    ("safety", r"safety|warnings?|precautions"),
    ("troubleshooting", r"troubleshooting|faq|error codes"),
    ("conclusion", r"conclusions?|discussion|results"),
    ("references", r"references|bibliography"),
]
_rx = lambda p: re.compile(r"^\W{0,3}(\d+(\.\d+)*\.?\s+)?(%s)\b" % p, re.I)  # noqa: E731
DATASHEET = [(n, _rx(p)) for n, p in DATASHEET]
GENERAL = [(n, _rx(p)) for n, p in GENERAL]
NUMBERED = re.compile(r"^\s{0,6}(\d{1,2}(\.\d{1,2}){0,2})\.?\s{1,4}([A-Z][A-Za-z0-9 ,/&()²\-–']{2,60})\s*$")
LEADER = re.compile(r"\.{4,}|(\. ){4,}|…{2,}")
# What the user says vs what datasheets print: tried when the words themselves find nothing.
SYNONYMS = {
    "who_am_i": ["chip_id", "chip id", "device id", "device_id", "whoami", "who am i", "part id"],
    "whoami": ["who_am_i", "chip_id", "chip id", "device id"],
    "i2c address": ["slave address", "device address", "i2c address", "7-bit address"],
    "address": ["slave address", "device address"],
    "pinout": ["pin description", "pin configuration", "pin assignment", "pin out", "pin-out"],
    "max voltage": ["absolute maximum", "supply voltage"],
    "current": ["supply current", "current consumption"],
    "temperature range": ["operating temperature", "temperature range"],
    "package": ["package dimensions", "outline", "lga", "qfn"],
}


MAKERS = ("bosch-sensortec.com", "ti.com", "st.com", "espressif.com", "nxp.com", "microchip.com", "analog.com",
          "infineon.com", "semtech.com", "nordicsemi.com", "onsemi.com", "renesas.com", "silabs.com", "tdk.com",
          "invensense.com", "sensirion.com", "ams-osram.com", "ams.com", "vishay.com", "diodes.com", "rohm.com",
          "toshiba.com", "murata.com", "wch-ic.com", "wch.cn", "raspberrypi.com", "m5stack.com", "melexis.com",
          "allegromicro.com", "qorvo.com", "skyworksinc.com", "maxlinear.com", "cypress.com", "winbond.com",
          "macronix.com", "issi.com", "u-blox.com", "quectel.com", "sony-semicon.com", "omnivision.com")


class PdfError(Exception):
    """str() is a one-line reason a model can act on."""


class Doc:
    def __init__(self, src, pages, title="", cached=False):
        self.src, self.pages, self.title, self.cached = src, pages, title, cached

    @property
    def n(self):
        return len(self.pages) - (1 if self.pages and not self.pages[-1].strip() else 0)


def squeeze(line):
    return re.sub(r" {3,}", "  ", line.rstrip())


# ---------------------------------------------------------------- cache + download
def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def _clean_cache():
    try:
        names = os.listdir(CACHE)
    except OSError:
        return
    now, live = time.time(), []
    for name in names:
        p = os.path.join(CACHE, name)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if name.endswith(".part"):
            if now - st.st_mtime > 300:              # a crashed run's leftovers
                _rm(p)
            continue
        if now - st.st_mtime > KEEP_SECS:
            _rm(p)
            continue
        live.append((st.st_mtime, st.st_size, p))
    total = sum(s for _, s, _ in live)
    for _, s, p in sorted(live):                    # oldest first
        if total <= KEEP_BYTES:
            break
        _rm(p)
        total -= s


def _download(url, dst):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/pdf,*/*;q=0.5"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=15) as r:
        n = int(r.headers.get("Content-Length") or 0)
        if n > MAX_PDF:
            raise PdfError("the PDF is %d MB, over the %d MB cap" % (n >> 20, MAX_PDF >> 20))
        got = 0
        with open(dst, "wb") as f:
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                got += len(chunk)
                if got > MAX_PDF:
                    raise PdfError("the PDF is over the %d MB cap" % (MAX_PDF >> 20))
                if time.time() - t0 > DL_SECS:
                    raise PdfError("download took over %d s" % DL_SECS)
                f.write(chunk)
    with open(dst, "rb") as f:
        head = f.read(1024)
    if b"%PDF" not in head:
        raise PdfError("%s is %s, not a PDF; read it with cp0-tool fetch, or find the .pdf link"
                       % (url, "an HTML page" if b"<" in head else "not a PDF"))


def _title(path):
    try:
        r = subprocess.run(["pdfinfo", path], capture_output=True, text=True, timeout=10)
        m = re.search(r"^Title:\s*(.+)$", r.stdout, re.M)
        return m.group(1).strip()[:150] if m else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def find_pdf(part):
    """The datasheet PDF for a part name ("BMI270", "SX1262"): a web search for "<part> datasheet pdf",
    the maker's own PDF first, else any PDF. Remembered 12 h. Returns the URL; raises PdfError."""
    key = os.path.join(CACHE, "part-" + hashlib.sha1(_norm(part).encode()).hexdigest()[:16] + ".url")
    try:
        if time.time() - os.path.getmtime(key) < KEEP_SECS:
            with open(key) as f:
                return f.read().strip()
    except OSError:
        pass
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    import webtools
    try:
        res = webtools.search("%s datasheet pdf" % part, 10)["results"]
    except webtools.WebError as e:
        raise PdfError("couldn't search for the %s datasheet (%s)" % (part, e))
    pdfs = [r["url"] for r in res if r["pdf"]]
    if not pdfs:
        raise PdfError("no PDF for %r in the search results; try cp0-tool search \"%s datasheet\" and pass "
                       "a URL" % (part, part))
    host = lambda u: re.sub(r"^https?://([^/]+).*", r"\1", u).lower()  # noqa: E731
    maker = [u for u in pdfs if any(host(u) == m or host(u).endswith("." + m) for m in MAKERS)]
    url = (maker or pdfs)[0]
    os.makedirs(CACHE, exist_ok=True)
    with open(key, "w") as f:
        f.write(url)
    return url


def load(src):
    """A Doc for a URL, a local file or a part name (looked up with find_pdf), through the cache.
    Raises PdfError."""
    src = (src or "").strip()
    if not re.match(r"https?://", src) and not os.path.exists(os.path.expanduser(src)):
        if "/" in src or src.lower().endswith(".pdf") or not re.match(r"^[\w .+-]{2,60}$", src):
            raise PdfError("no such file %s (give a URL, a file or a part name like BMI270)" % src)
        src = find_pdf(src)
    is_url = bool(re.match(r"https?://", src))
    if is_url:
        key = hashlib.sha1(src.encode()).hexdigest()[:16]
    else:
        path = os.path.expanduser(src)
        if not os.path.isfile(path):
            raise PdfError("no such file %s" % src)
        st = os.stat(path)
        key = hashlib.sha1(("%s|%d|%d" % (os.path.realpath(path), st.st_size, st.st_mtime)).encode()).hexdigest()[:16]
    os.makedirs(CACHE, exist_ok=True)
    _clean_cache()
    txt, meta = os.path.join(CACHE, key + ".txt"), os.path.join(CACHE, key + ".json")
    if os.path.exists(txt):
        os.utime(txt)
        title = ""
        try:
            with open(meta) as f:
                title = json.load(f).get("title", "")
            os.utime(meta)
        except (OSError, ValueError):
            pass
        with open(txt, encoding="utf-8", errors="replace") as f:
            return Doc(src, f.read().split("\f"), title, cached=True)
    if not shutil.which("pdftotext"):
        raise PdfError("pdftotext isn't installed (cardputer repo: system/pdf/install.sh)")
    pdf = None
    if is_url:
        pdf = os.path.join(CACHE, key + ".pdf.part")
        try:
            _download(src, pdf)
        except PdfError:
            _rm(pdf)
            raise
        except Exception as e:  # noqa: BLE001
            _rm(pdf)
            code = getattr(e, "code", None)
            raise PdfError("couldn't download %s (%s)" % (src, ("HTTP %s" % code) if code else
                                                         "%s: %s" % (type(e).__name__, str(e)[:100])))
        path = pdf
    try:
        title = _title(path)
        r = subprocess.run(["nice", "-n", "10", "pdftotext", "-layout", "-enc", "UTF-8", "-l", str(MAX_PAGES),
                            path, txt + ".part"], capture_output=True, text=True, timeout=PDF_SECS)
        if r.returncode != 0:
            raise PdfError("pdftotext couldn't read it (%s)" % (r.stderr.strip().splitlines() or ["?"])[-1][:120])
        os.replace(txt + ".part", txt)
        with open(meta, "w") as f:
            json.dump({"src": src, "title": title}, f)
    except subprocess.TimeoutExpired:
        raise PdfError("pdftotext took over %d s" % PDF_SECS)
    finally:
        _rm(txt + ".part")
        if pdf:
            _rm(pdf)
    with open(txt, encoding="utf-8", errors="replace") as f:
        return Doc(src, f.read().split("\f"), title)


# ---------------------------------------------------------------- views
TOC_LINE = re.compile(r"^\s*(\d+(\.\d+)*|[A-Z]|\d+-\d+)\.?\s+\S.{2,90}?\s\d{1,3}\s*$")


def _is_toc_page(page):
    """A contents / list-of-tables page: dot leaders, or many "1.2 Title  14" lines."""
    if len(LEADER.findall(page)) >= 5:
        return True
    return sum(1 for ln in page.splitlines() if TOC_LINE.match(ln)) >= 10


def toc(doc):
    pages = doc.pages
    first = [squeeze(ln.strip()) for ln in (pages[0] if pages else "").splitlines() if ln.strip()][:3]
    title = doc.title if doc.title and len(doc.title) > 3 else " / ".join(first)
    out = {"title": title[:200], "pages": doc.n, "kind": "document", "sections": [], "headings": [],
           "scanned": sum(len(p.strip()) for p in pages) < 100 * max(1, min(doc.n, 3))}
    if out["scanned"]:
        return out
    found, seen = {}, set()
    for i, page in enumerate(pages, 1):
        if _is_toc_page(page):
            continue
        for ln in page.splitlines():
            s = ln.strip()
            if not s or len(s) > 80 or LEADER.search(s):
                continue
            for name, rx in DATASHEET + GENERAL:
                if rx.match(s):
                    lst = found.setdefault(name, [])
                    if i not in lst and len(lst) < 4:
                        lst.append(i)
            m = NUMBERED.match(ln)
            if m and len(out["headings"]) < 80:
                t = " ".join(m.group(3).split())
                k = (m.group(1), t.lower())
                if k not in seen and not re.search(r"\d{3,}|  ", t):
                    seen.add(k)
                    out["headings"].append((m.group(1), t, i))
    ds = [n for n, _ in DATASHEET if n in found]
    out["kind"] = "datasheet" if len(ds) >= 3 else "document"
    order = ([n for n, _ in DATASHEET] + [n for n, _ in GENERAL]) if out["kind"] == "datasheet" else \
        ([n for n, _ in GENERAL] + [n for n, _ in DATASHEET])
    out["sections"] = [(n, found[n]) for n in order if n in found]
    return out


def format_toc(t, src):
    L = ["PDF: %s" % t["title"], "PAGES: %d (%s)" % (t["pages"], t["kind"])]
    if t["scanned"]:
        L.append("NO TEXT: a scanned PDF (images only); it can't be read here. Try another copy.")
        return "\n".join(L)
    L.append("SECTIONS (pdf page numbers):")
    for name, ps in t["sections"]:
        L.append("  %s: %s" % (name, ", ".join("p%d" % p for p in ps)))
    if not t["sections"]:
        L.append("  (no known section headings found)")
    hs = t["headings"]
    if hs:
        top = [h for h in hs if "." not in h[0]]
        use = top if len(hs) > 30 and len(top) >= 3 else hs
        L.append("HEADINGS: " + " | ".join("%s %s p%d" % h for h in use[:40]))
    L.append('NEXT: cp0-tool pdf %s --find "what you need" (e.g. "i2c address", "absolute maximum", '
             '"pinout", a register name)' % src)
    return "\n".join(L)


def _page_lines(page):
    out, blank = [], False
    for ln in page.splitlines():
        s = squeeze(ln)
        if not s.strip():
            if not blank and out:
                out.append("")
            blank = True
            continue
        blank = False
        out.append(s)
    return out


def _norm(s):
    return s.casefold().replace("²", "2").replace("’", "'").replace("‐", "-")


STOP = {"the", "and", "for", "out", "of", "in", "on", "to", "a", "an", "is", "id", "with", "what", "which", "how"}


def _search(pages, terms):
    """[(rank, -score, page)] best first, for pages mentioning the terms. rank 0: a phrase (or the
    one word) is there, 1: all the words, 2: some. A phrase in a short, heading-like line counts most."""
    words = sorted({w for t in terms for w in re.findall(r"[\w.+-]+", _norm(t)) if len(w) > 1 and w not in STOP})
    phrases = [_norm(t).strip() for t in terms if _norm(t).strip()]
    scored = []
    for i, page in enumerate(pages, 1):
        if _is_toc_page(page):
            continue
        low = _norm(page)
        ph = sum(low.count(p_) * (3 if k == 0 else 1) for k, p_ in enumerate(phrases))   # the user's own words first
        head = sum(1 for ln in low.splitlines() if len(ln.strip()) <= 60 and any(p_ in ln for p_ in phrases))
        sc = 30 * head + 10 * ph + sum(min(low.count(w), 10) for w in words)
        if sc:
            rank = 0 if ph else (1 if all(w in low for w in words) else 2)
            scored.append((rank, -sc, i))
    scored.sort()
    return scored, words


def find(doc, words, limit=OUT_MAX):
    pages = doc.pages
    key = _norm(words).strip()
    syn = SYNONYMS.get(key) or [x for k, v in SYNONYMS.items() if k in key for x in v]
    used = [words] + [x for x in syn if _norm(x) != key]           # the datasheet's own words too
    scored, ws = _search(pages, used)
    if not scored:
        return {"words": words, "used": used, "missing": True, "hits": [], "also": [], "cut": False}
    best = scored[0][0]
    pick = [i for r, _, i in scored if r == best][:3] if best < 2 else [i for _, _, i in scored[:2]]  # best first
    top = _top_lines(pages, [t[2] for t in scored[:15]], used, ws)
    chunks = []
    for i in pick:
        lines = _page_lines(pages[i - 1])
        hits = [k for k, ln in enumerate(lines) if any(w in _norm(ln) for w in ws)]
        keep = set()
        for k in hits:
            keep.update(range(max(0, k - 3), min(len(lines), k + 14)))     # a table runs on below its title
        body, last = [], -2
        for k in sorted(keep):
            if k != last + 1 and body:
                body.append("  ...")
            body.append(lines[k])
            last = k
        chunks.append({"page": i, "text": "\n".join(body).strip("\n")})
    hits, size, cut = [], 0, False
    per = max(1200, limit // max(1, len(chunks)))
    for c in chunks:
        t = c["text"]
        if len(t) > per:
            t, cut = t[:per].rsplit("\n", 1)[0] + "\n  [... page cut: --pages %d for all of it]" % c["page"], True
        if size + len(t) > limit:
            cut = True
            break
        hits.append({"page": c["page"], "text": t})
        size += len(t)
    also = sorted(i for _, _, i in scored if i not in pick)[:10]
    missing = not any(key in _norm(p_) for p_ in pages)
    return {"words": words, "used": used, "missing": missing, "top": top, "hits": hits, "also": also, "cut": cut}


def _top_lines(pages, cand, terms, ws, n=6):
    """The lines that best match, from any of the candidate pages: [(page, line)]. A line with the
    user's own phrase beats one with a synonym, which beats one with all the words."""
    phrases = [_norm(t).strip() for t in terms]
    out = []
    for i in cand:
        for ln in pages[i - 1].splitlines():
            low = _norm(ln)
            w = 0
            if phrases and phrases[0] in low:
                w = 3
            elif any(p_ in low for p_ in phrases[1:]):
                w = 2
            elif ws and all(x in low for x in ws):
                w = 1
            if w:
                out.append((-w, i, " ".join(ln.split())[:170]))
    out.sort(key=lambda t: (t[0], t[1]))
    if out and out[0][0] <= -2:                      # phrase lines exist: drop the word-only ones
        out = [t for t in out if t[0] <= -2]
    seen, res = set(), []
    for _, i, ln in out:
        if ln not in seen:
            seen.add(ln)
            res.append((i, ln))
        if len(res) >= n:
            break
    return res


def pages(doc, a, b=None, limit=OUT_MAX):
    b = b or a
    if a < 1 or a > len(doc.pages):
        raise PdfError("page %d isn't there (the PDF has %d)" % (a, doc.n))
    hits, size, cut = [], 0, False
    for i in range(a, min(b, len(doc.pages), a + 9) + 1):
        t = "\n".join(_page_lines(doc.pages[i - 1])).strip("\n")
        if size + len(t) > limit:
            t = t[:max(0, limit - size)].rsplit("\n", 1)[0]
            cut = True
        if t:
            hits.append({"page": i, "text": t})
        size += len(t)
        if cut:
            break
    return {"hits": hits, "cut": cut or b > a + 9}


def format_find(d, src):
    if not d.get("hits"):
        return ('NOT FOUND: no page mentions "%s". Try the datasheet\'s own words (e.g. "chip id" for '
                'who-am-i, "slave address" for I2C address), or: cp0-tool pdf %s --toc' % (d.get("words"), src))
    L = []
    if d.get("missing"):
        L.append('("%s" isn\'t in this PDF; these pages have: %s)' % (d["words"], ", ".join(d["used"][1:6])))
    if d.get("top"):
        L.append("TOP MATCHES (page: line):")
        L += ["  p%d: %s" % t for t in d["top"]]
    for h in d["hits"]:
        L.append("=== page %d ===" % h["page"])
        L.append(h["text"])
    if d.get("also"):
        L.append("ALSO ON: " + ", ".join("p%d" % p for p in d["also"]))
    if d.get("cut"):
        L.append("(cut; --pages N shows a whole page)")
    L.append("ANSWER with the values exactly as printed above and their page numbers (e.g. \"p14\"). Don't --find the same thing again with other words "
             "unless nothing above answers it.")
    return "\n".join(L)


# ---------------------------------------------------------------- cli
def fail(msg):
    print("error: " + msg)
    return 1


def main(argv):
    finds, spec, limit, src, toc_ = [], None, OUT_MAX, None, False
    argv = list(argv)
    while argv:
        a = argv.pop(0)
        if a == "--toc":
            toc_ = True
        elif a == "--find" and argv:
            finds.append(argv.pop(0))
        elif a == "--pages" and argv:
            spec = argv.pop(0)
        elif a == "--max" and argv and argv[0].isdigit():
            limit = max(1000, min(20000, int(argv.pop(0))))
        elif a in ("-h", "--help"):
            print(__doc__.strip())
            return 0
        elif a.startswith("--"):
            return fail("unknown option %s" % a)
        elif src is None:
            src = a
        else:
            return fail("one URL or file at a time (quote --find words)")
    if not src:
        return fail('usage: cp0-tool pdf URL|PATH [--toc | --find "words" ... | --pages A-B]')
    t0 = time.time()
    a_ = b_ = None
    if spec:
        m = re.match(r"^p?(\d+)(?:-p?(\d+))?$", spec)
        if not m:
            return fail("--pages wants A or A-B, e.g. 12-14")
        a_, b_ = int(m.group(1)), int(m.group(2) or m.group(1))
    try:
        doc = load(src)
        out = []
        if toc_ or not (finds or spec):
            out.append(format_toc(toc(doc), src))
        if finds:
            view = doc
            if spec:                                 # --find inside those pages only
                view = Doc(doc.src, [p_ if a_ <= i <= b_ else "" for i, p_ in enumerate(doc.pages, 1)],
                           doc.title, doc.cached)
            for w in finds:
                if len(finds) > 1:
                    out.append("##### --find %s" % w)
                out.append(format_find(find(view, w, limit // len(finds)), src))
        elif spec:
            d = pages(doc, a_, b_, limit)
            out.append("\n".join("=== page %d ===\n%s" % (h["page"], h["text"]) for h in d["hits"]) +
                       ("\n(cut: ask for fewer pages)" if d["cut"] else ""))
    except PdfError as e:
        return fail(str(e))
    if doc.src != src:
        out.insert(0, "FROM: %s (the %s datasheet found by search; reuse this name or URL)" % (doc.src, src))
    print("\n".join(out))
    print("[%s, %d ms]" % ("cached" if doc.cached else "read", (time.time() - t0) * 1000))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
