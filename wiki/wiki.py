#!/usr/bin/env python3
"""UI-free offline ZIM reader for the wiki app.

Reads Kiwix ZIM files. The terminal app (cp0-wiki) imports this module, which
does no drawing:

  list_zims()            the ZIM "books" installed on the device
  search(query, zim_id)  hits (title and id) for a query
  article(id)            the article as plain text, HTML stripped

Backends, best first, picked automatically:
  libzim  the Python binding. Reads .zim files directly and has full-text search.
  kiwix   runs kiwix-search and `zimdump show` from kiwix-tools and zim-tools.
  sample  a few bundled articles in ./sample/*.html.

The sample backend is used when no readable ZIM is installed (on a desktop, in
preview, in the selftest) or when CP0_FAKE=1 is set. The samples are real HTML
and go through the same strip_html() as ZIM articles, so the selftest covers
the real parsing code.

ZIMs are read from ~/kiwix/*.zim and /data/kiwix/*.zim (override with
CP0_WIKI_DIRS, colon-separated). Article ids are opaque strings
"<zim_id>\\x1f<entry_path>".
"""
import glob
import os
import re
import shutil
import subprocess
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.realpath(__file__))
SAMPLE_DIR = os.path.join(HERE, "sample")
SAMPLE_ID = "sample"
SEP = "\x1f"  # ASCII unit separator; never appears in a ZIM entry path

ZIM_DIRS = [os.path.expanduser(d) for d in
            (os.environ.get("CP0_WIKI_DIRS") or "~/kiwix:/data/kiwix").split(":") if d]


# ================================================================ HTML -> text

class _Stripper(HTMLParser):
    """Article HTML to plain text. Block tags become line breaks, headings get a
    blank line, list items get '- ', and script and style content is dropped.
    The <title> is kept separately."""
    _SKIP = {"script", "style", "noscript", "svg"}
    _HEAD = {"h1", "h2", "h3", "h4", "h5", "h6"}
    _BLOCK = {"p", "div", "br", "ul", "ol", "tr", "table", "blockquote",
              "section", "article", "header", "footer", "hr", "pre",
              "figure", "figcaption", "dl", "dt", "dd"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self._skip = 0
        self._in_title = False
        self.title = ""

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in self._HEAD:
            self.out.append("\n\n")
        elif tag in self._BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag == "title":
            self._in_title = False
        elif tag in self._HEAD:
            self.out.append("\n")
        elif tag in self._BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._skip:
            return
        self.out.append(data)


def strip_html(html):
    """HTML (or plain text) to plain text. Use strip_html_title() to also get
    the <title>."""
    return _strip(html)[0]


def strip_html_title(html):
    """Returns (text, title)."""
    return _strip(html)


def _strip(html):
    if not html:
        return "", ""
    if "<" not in html:  # already plain text
        return html.strip(), ""
    p = _Stripper()
    try:
        p.feed(html)
        p.close()
    except Exception:  # noqa: BLE001  (a malformed page shouldn't crash the reader)
        pass
    text = "".join(p.out)
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in text.split("\n")]
    out, blank = [], 0
    for ln in lines:
        if ln:
            blank = 0
            out.append(ln)
        else:
            blank += 1
            if blank == 1:
                out.append("")
    return "\n".join(out).strip(), p.title.strip()


# ================================================================ backend pick

def _have_libzim():
    try:
        import libzim.reader  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _have_kiwix():
    return bool(shutil.which("kiwix-search") and shutil.which("zimdump"))


def _real_zim_paths():
    paths = []
    for d in ZIM_DIRS:
        try:
            paths += glob.glob(os.path.join(d, "*.zim"))
        except Exception:  # noqa: BLE001
            pass
    return sorted(set(paths))


_READABLE = {}      # (path, mtime, size, backend) -> bool, so each file is opened once


def _readable(path, be):
    """True if `path` is a ZIM this backend can open. libzim really opens it;
    for kiwix (no cheap probe) a readable file has to do."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    key = (path, st.st_mtime, st.st_size, be)
    if key not in _READABLE:
        ok = os.access(path, os.R_OK)
        if ok and be == "libzim":
            try:
                import libzim.reader
                libzim.reader.Archive(path)
            except Exception:  # noqa: BLE001  (corrupt, truncated, wrong format)
                ok = False
        _READABLE[key] = ok
    return _READABLE[key]


def _usable_zim_paths(be):
    return [p for p in _real_zim_paths() if _readable(p, be)]


def backend_name():
    """Which backend will serve requests right now. Installed archives that
    can't be opened don't count, so if none opens the sample book is used."""
    if os.environ.get("CP0_FAKE") == "1":
        return SAMPLE_ID
    if _real_zim_paths():
        if _have_libzim() and _usable_zim_paths("libzim"):
            return "libzim"
        if _have_kiwix() and _usable_zim_paths("kiwix"):
            return "kiwix"
    return SAMPLE_ID


def status():
    """Short summary for the menu header and the JSON CLI."""
    be = backend_name()
    zims = list_zims()
    return {"backend": be, "zims": len(zims),
            "libzim": _have_libzim(), "kiwix": _have_kiwix(),
            "dirs": ZIM_DIRS, "sample": be == SAMPLE_ID}


# ================================================================ zim listing

def _zim_slug(path):
    return os.path.basename(path)[:-4] if path.endswith(".zim") else os.path.basename(path)


def list_zims():
    """[{id, name, title, path, articles}] for each installed ZIM, or the
    bundled sample book when none is readable."""
    be = backend_name()
    if be == SAMPLE_ID:
        return [{"id": SAMPLE_ID, "name": "survival-sample",
                 "title": "Survival & first aid (sample)", "path": SAMPLE_DIR,
                 "articles": len(_sample_files())}]
    out = []
    for p in _usable_zim_paths(be):
        slug = _zim_slug(p)
        title, count = slug, None
        if be == "libzim":
            try:
                import libzim.reader
                arc = libzim.reader.Archive(p)
                try:
                    title = arc.get_metadata("Title").decode("utf-8", "replace") or slug
                except Exception:  # noqa: BLE001
                    pass
                count = arc.article_count
            except Exception:  # noqa: BLE001  (it opened a moment ago; now it doesn't)
                continue
        out.append({"id": slug, "name": slug, "title": title,
                    "path": p, "articles": count})
    return out


def _zim_path(zim_id):
    if zim_id in (None, SAMPLE_ID):
        return SAMPLE_DIR if backend_name() == SAMPLE_ID else None
    for p in _usable_zim_paths(backend_name()):
        if _zim_slug(p) == zim_id:
            return p
    return None


# ================================================================ search

def search(query, zim_id=None, limit=60):
    """[{id, title, zim, snippet}] for `query`. zim_id=None searches every
    installed ZIM (or the sample set); a slug limits it to one book."""
    query = (query or "").strip()
    if not query:
        return []
    be = backend_name()
    if be == SAMPLE_ID:
        return _sample_search(query, limit)
    hits = []
    targets = [z for z in list_zims() if zim_id in (None, z["id"])]
    for z in targets:
        try:
            if be == "libzim":
                hits += _libzim_search(z, query, limit - len(hits))
            else:
                hits += _kiwix_search(z, query, limit - len(hits))
        except Exception:  # noqa: BLE001  (skip a book that fails to search)
            pass
        if len(hits) >= limit:
            break
    return hits[:limit]


def _zim_hits(s, limit):
    """Paths from a libzim search. Handles python-libzim 1.x (camelCase) and
    3.x+ (snake_case, where results may be objects with .path)."""
    est = getattr(s, "get_estimated_matches", None) or s.getEstimatedMatches
    res = getattr(s, "get_results", None) or s.getResults
    n = min(limit, est())
    return [getattr(r, "path", r) for r in res(0, max(0, n))]


def _libzim_search(z, query, limit):
    import libzim.reader
    arc = libzim.reader.Archive(z["path"])
    paths = []
    try:
        from libzim.search import Query, Searcher
        if getattr(arc, "has_fulltext_index", False):
            paths = _zim_hits(Searcher(arc).search(Query().set_query(query)), limit)
    except Exception:  # noqa: BLE001
        paths = []
    if not paths:  # no full-text index, so use title suggestions
        try:
            from libzim.suggestion import SuggestionSearcher
            paths = _zim_hits(SuggestionSearcher(arc).suggest(query), limit)
        except Exception:  # noqa: BLE001
            paths = []
    out = []
    for path in paths:
        title = path
        try:
            title = arc.get_entry_by_path(path).title or path
        except Exception:  # noqa: BLE001
            pass
        out.append({"id": z["id"] + SEP + path, "title": title,
                    "zim": z["id"], "snippet": ""})
    return out


def _kiwix_search(z, query, limit):
    r = subprocess.run(["kiwix-search", z["path"], query],
                       capture_output=True, text=True, timeout=20)
    out = []
    for line in r.stdout.splitlines():
        path = line.strip()
        if not path:
            continue
        title = path.split("/")[-1].replace("_", " ")
        out.append({"id": z["id"] + SEP + path, "title": title,
                    "zim": z["id"], "snippet": ""})
        if len(out) >= limit:
            break
    return out


# ================================================================ article

def article(entry_id):
    """The article for an id, as plain text. If it can't be read, returns a
    short error message in parentheses instead of raising."""
    if not entry_id:
        return ""
    zim_id, _, path = entry_id.partition(SEP)
    if not path:  # tolerate a bare sample slug
        zim_id, path = SAMPLE_ID, entry_id
    be = backend_name()
    if zim_id == SAMPLE_ID or be == SAMPLE_ID:
        return _sample_article(path)
    try:
        if be == "libzim":
            return _libzim_article(zim_id, path)
        return _kiwix_article(zim_id, path)
    except Exception as e:  # noqa: BLE001
        return "(could not read article: %s: %s)" % (type(e).__name__, e)


def _libzim_article(zim_id, path):
    import libzim.reader
    p = _zim_path(zim_id)
    if not p:
        return "(zim not found: %s)" % zim_id
    arc = libzim.reader.Archive(p)
    entry = arc.get_entry_by_path(path)
    item = entry.get_item()
    raw = bytes(item.content)
    html = raw.decode("utf-8", "replace")
    text, title = strip_html_title(html)
    head = title or (entry.title or "")
    return ((head + "\n\n") if head and not text.startswith(head) else "") + text


def _kiwix_article(zim_id, path):
    p = _zim_path(zim_id)
    if not p:
        return "(zim not found: %s)" % zim_id
    r = subprocess.run(["zimdump", "show", "--url", path, p],
                       capture_output=True, text=True, timeout=20)
    if r.returncode != 0 and not r.stdout:
        return "(zimdump: %s)" % (r.stderr.strip()[:80] or "no output")
    return strip_html(r.stdout)


# ================================================================ sample set

def _sample_files():
    try:
        return sorted(glob.glob(os.path.join(SAMPLE_DIR, "*.html")))
    except Exception:  # noqa: BLE001
        return []


def _sample_read(slug):
    path = os.path.join(SAMPLE_DIR, slug + ".html")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def _sample_article(path):
    slug = os.path.splitext(os.path.basename(path))[0]
    html = _sample_read(slug)
    if html is None:
        return "(no such article: %s)" % slug
    text, title = strip_html_title(html)
    return ((title + "\n\n") if title and not text.startswith(title) else "") + text


def _sample_search(query, limit):
    q = query.lower()
    hits = []
    for f in _sample_files():
        slug = os.path.splitext(os.path.basename(f))[0]
        html = open(f, encoding="utf-8", errors="replace").read()
        text, title = strip_html_title(html)
        hay = (title + "\n" + text).lower()
        if q in hay or q in slug.lower():
            # snippet around the first match
            i = text.lower().find(q)
            snip = ""
            if i >= 0:
                s = max(0, i - 20)
                snip = re.sub(r"\s+", " ", text[s:s + 70]).strip()
            hits.append({"id": SAMPLE_ID + SEP + slug,
                         "title": title or slug.replace("-", " "),
                         "zim": SAMPLE_ID, "snippet": snip})
        if len(hits) >= limit:
            break
    return hits
