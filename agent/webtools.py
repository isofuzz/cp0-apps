"""Web search and page reading for the agent, behind `cp0-tool search` / `cp0-tool fetch`.

Library (import webtools): search(query, n=5) -> dict, fetch(url, limit=7000, find="") -> dict,
both raise WebError with a one-line reason. CLI:

  cp0-tool search [-n N] QUERY...      top N (default 5) results: title, url, snippet (5 s cap)
  cp0-tool fetch [--max N] [--find WORDS] URL
                                       the page as plain text, ~7 kB max (8 s cap, no JS).
                                       --find keeps only the paragraphs with those words.

Search goes to a SearXNG instance with its JSON API enabled (SEARXNG_URL in
~/.config/cp0/settings or env CP0_SEARXNG_URL; default a SearXNG on this machine).
Plain HTTP to a trusted host skips the 1-2 s TLS handshake the Zero needs.
Queries that look like local identifiers (MACs, private or mesh IPs, *.vault /
*.mesh names) are refused: they'd leak scan results to search engines.

Output is plain text, short on purpose (the model reads every byte); a failure
prints one line starting with "error:" and exits 1. Stdlib only, so it starts
fast and stays small on the Zero.
"""
import gzip
import html
import json
import os
import re
import signal
import sys
import threading
import time
import zlib
from html.parser import HTMLParser
from urllib.parse import urlencode, urlparse

HOME = os.path.expanduser("~")
DEFAULT_SEARCH = "http://localhost:8080"     # SearXNG's default port; set SEARXNG_URL for yours
SEARCH_SECS, FETCH_SECS = 5, 8
FETCH_MAX = 7000                    # chars of page text handed to the model
FETCH_BYTES = 2 << 20               # read at most this much of a page
UA = "Mozilla/5.0 (X11; Linux aarch64) cp0-fetch/1.0"

LOCAL_ID = re.compile(
    r"\b([0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b"                       # MAC
    r"|\b(10|127)\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"
    r"|\b192\.168\.\d{1,3}\.\d{1,3}\b"
    r"|\b172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"
    r"|\b100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"
    r"|\b[\w-]+\.(vault|mesh|lan|local|home\.arpa)\b", re.I)


def setting(name, default=""):
    """A cp0 setting (env CP0_NAME, ~/.config/cp0/settings, settings.d/); see cp0conf."""
    try:
        import cp0conf
    except ImportError:                     # SDK not installed: env only
        return os.environ.get("CP0_" + name) or default
    return cp0conf.setting(name, default)

class Deadline(Exception):
    pass


class WebError(Exception):
    """A search or fetch that didn't work; str() is a one-line reason a model can act on."""
    pdf_url = None


def _deadline(secs):
    """A hard wall-clock cap (SIGALRM) when called from the main thread; in other
    threads only the socket timeouts apply. Returns whether it armed one."""
    if threading.current_thread() is not threading.main_thread():
        return False

    def boom(*_):
        raise Deadline()
    signal.signal(signal.SIGALRM, boom)
    signal.setitimer(signal.ITIMER_REAL, secs)
    return True


def _disarm(armed):
    if armed:
        signal.setitimer(signal.ITIMER_REAL, 0)


def fail(msg):
    print("error: " + msg)
    return 1


def _open(url, accept, timeout):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept,
                                               "Accept-Encoding": "gzip, deflate",
                                               "Accept-Language": "en-US,en;q=0.8"})
    return urllib.request.urlopen(req, timeout=timeout)


def _body(r):
    raw = r.read(FETCH_BYTES + 1)
    enc = (r.headers.get("Content-Encoding") or "").lower()
    if enc == "gzip":
        raw = gzip.decompress(raw)
    elif enc == "deflate":
        raw = zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw[:FETCH_BYTES]


def _clip(s, n):
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n - 1].rsplit(" ", 1)[0] + "…"


# ---------------------------------------------------------------- search
def search(query, n=5):
    """Library call: {"query", "answers": [str], "results": [{"title", "url", "snippet", "date", "pdf"}],
    "ms"}. Raises WebError (refused local identifier, timeout, no results...)."""
    q = " ".join((query or "").split())
    if not q:
        raise WebError("empty query")
    if LOCAL_ID.search(q):
        raise WebError("that query has a local identifier (MAC, private IP or local hostname); "
                       "don't send scan results to a search engine, answer from the scan")
    base = setting("SEARXNG_URL", DEFAULT_SEARCH).rstrip("/")
    url = (base if base.endswith("/search") else base + "/search") + "?" + urlencode(
        {"q": q, "format": "json", "safesearch": 1})
    t0 = time.time()
    armed = _deadline(SEARCH_SECS)
    try:
        raw = _body(_open(url, "application/json", SEARCH_SECS))
        d = json.loads(raw.decode("utf-8", "replace"))
    except Deadline:
        raise WebError("search timed out after %d s; try once more or answer without it" % SEARCH_SECS)
    except WebError:
        raise
    except Exception as e:  # noqa: BLE001
        raise WebError("search failed (%s: %s)" % (type(e).__name__, _clip(str(e), 120)))
    finally:
        _disarm(armed)
    answers = []
    for a in (d.get("answers") or [])[:2]:
        a = a if isinstance(a, str) else (a.get("answer") or "")
        if a.strip():
            answers.append(_clip(a, 300))
    for b in (d.get("infoboxes") or [])[:1]:
        if b.get("content"):
            answers.append("%s: %s" % (b.get("infobox", ""), _clip(b["content"], 400)))
    results, seen = [], set()
    for x in d.get("results") or []:
        u = x.get("url") or ""
        if not u or u in seen:
            continue
        seen.add(u)
        results.append({"title": _clip(x.get("title"), 100), "url": u, "snippet": _clip(x.get("content"), 220),
                        "date": (x.get("publishedDate") or "")[:10],
                        "pdf": urlparse(u).path.lower().endswith(".pdf")})
        if len(results) >= n:
            break
    if not results and not answers:
        raise WebError("no results for %r (%d ms)" % (q, (time.time() - t0) * 1000))
    return {"query": q, "answers": answers, "results": results, "ms": int((time.time() - t0) * 1000)}


def cli_search(argv):
    n = 5
    if argv[:1] == ["-n"] and len(argv) > 1 and argv[1].isdigit():
        n, argv = max(1, min(10, int(argv[1]))), argv[2:]
    if not " ".join(argv).strip():
        return fail('usage: cp0-tool search [-n N] "query"')
    try:
        d = search(" ".join(argv), n)
    except WebError as e:
        return fail(str(e))
    out = ["answer: " + a for a in d["answers"]]
    for i, x in enumerate(d["results"], 1):
        out.append("%d. %s%s\n   %s%s\n   %s" % (i, x["title"], " (%s)" % x["date"] if x["date"] else "", x["url"],
                                              "  [PDF: cp0-tool pdf URL]" if x["pdf"] else "", x["snippet"]))
    print("\n".join(out))
    print("(%d ms; read a page with: cp0-tool fetch URL, a PDF with: cp0-tool pdf URL)" % d["ms"])
    return 0


# ---------------------------------------------------------------- fetch
SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "nav", "footer", "aside", "form",
        "button", "select", "head", "canvas", "math"}
BLOCK = {"p", "div", "section", "article", "main", "br", "tr", "table", "ul", "ol", "dl", "dd", "dt",
         "blockquote", "pre", "figure", "figcaption", "hr", "li", "h1", "h2", "h3", "h4", "h5", "h6",
         "header", "td", "th"}
VOID = {"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "embed", "source", "track", "wbr"}


NOISE = re.compile(r"(^|[\s_-])(nav|navbar|navbox|menu|dropdown|sidebar|toc|footer|cookies?|banner|share|"
                   r"social|breadcrumbs?|editsection|references|reflist|related|comments?|"
                   r"advert|ads|promo|popup|modal|subscribe|newsletter|skip|noprint|hatnote|infobox-nav|"
                   r"catlinks|mw-jump-link|vector-header|site-header)($|[\s_-])", re.I)
NOISE_ROLES = {"navigation", "menu", "menubar", "banner", "contentinfo", "search", "complementary", "dialog"}


class Text(HTMLParser):
    """Visible text with paragraph breaks; also the text inside <main>/<article>.
    Menus, sidebars, footers and the like are left out by tag, role and class."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []                               # [(tag, hides, is_main)]
        self.skip = 0
        self.main = 0
        self.title, self._in_title = "", False
        self.all, self.core = [], []

    def _put(self, s):
        if self.skip:
            return
        self.all.append(s)
        if self.main:
            self.core.append(s)

    def handle_starttag(self, tag, attrs):
        if tag == "title" and not self.title:        # the page's own, not an <svg>'s
            self._in_title = True
        if tag == "body":                            # an unclosed <head> mustn't hide the page
            self.stack, self.skip = [], 0
            return
        if tag in VOID:
            if tag in ("br", "hr"):
                self._put("\n")
            return
        a = dict(attrs)
        hides = (tag in SKIP or a.get("role") in NOISE_ROLES
                 or (tag == "sup" and "reference" in (a.get("class") or "")) or a.get("aria-hidden") == "true"
                 or "hidden" in a or bool(NOISE.search("%s %s" % (a.get("class") or "", a.get("id") or ""))))
        is_main = tag in ("main", "article")
        if tag in BLOCK:
            self._put("\n")
        self.stack.append((tag, hides, is_main))
        self.skip += hides
        self.main += is_main
        if tag in ("h1", "h2", "h3", "h4"):
            self._put("# ")
        elif tag == "li":
            self._put("- ")
        elif tag in ("td", "th"):
            self._put(" | ")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in VOID or not any(t == tag for t, _, _ in self.stack):
            return
        while self.stack:                            # close up to the matching tag
            t, hides, is_main = self.stack.pop()
            self.skip -= hides
            self.main -= is_main
            if t == tag:
                break
        if tag in BLOCK:
            self._put("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        self._put(data)


def tidy(text):
    text = re.sub(r"\[(\d+|edit|citation needed)\]", "", text)
    lines, last = [], None
    for ln in text.split("\n"):
        ln = " ".join(ln.split())
        if ln in ("", "-", "#", "|") or ln == last:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        lines.append(ln)
        last = ln
    return "\n".join(lines).strip()


def page_text(raw, ctype):
    charset = None
    m = re.search(r"charset=([\w-]+)", ctype or "", re.I)
    if m:
        charset = m.group(1)
    else:
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", raw[:4096], re.I)
        charset = m.group(1).decode() if m else "utf-8"
    try:
        s = raw.decode(charset, "replace")
    except LookupError:
        s = raw.decode("utf-8", "replace")
    if "html" not in (ctype or "") and not re.match(r"\s*<(!doctype|html)", s[:200], re.I):
        return "", tidy(s)                           # plain text, JSON, markdown...
    p = Text()
    try:
        p.feed(s)
        p.close()
    except Exception:  # noqa: BLE001  (broken markup: keep what we got)
        pass
    core, full = tidy("".join(p.core)), tidy("".join(p.all))
    return html.unescape(" ".join(p.title.split())), (core if len(core) >= 400 else full)


def find_parts(text, words, limit):
    """Only the paragraphs that mention one of the words (and the line before each)."""
    ws = [w.casefold() for w in words.split() if len(w) > 2] or [words.casefold()]
    paras = [p_ for p_ in text.split("\n\n") if p_.strip()]
    keep = []
    for i, p_ in enumerate(paras):
        if any(w in p_.casefold() for w in ws):
            if i and paras[i - 1] not in keep and len(paras[i - 1]) < 200:
                keep.append(paras[i - 1])
            keep.append(p_)
            if sum(len(k) for k in keep) > limit:
                break
    return "\n\n".join(keep)


def fetch(url, limit=FETCH_MAX, find=""):
    """Library call: {"url" (after redirects), "title", "text", "chars" (whole page), "truncated", "ms"}.
    find: keep only the paragraphs with those words. Raises WebError; a PDF raises WebError with
    .pdf_url set (read it with pdftools)."""
    url = (url or "").strip()
    if "://" not in url:
        url = "https://" + url
    if urlparse(url).scheme not in ("http", "https"):
        raise WebError("only http(s) pages")
    t0 = time.time()
    armed = _deadline(FETCH_SECS)
    try:
        r = _open(url, "text/html,text/plain,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5",
                  FETCH_SECS)
        ctype = (r.headers.get("Content-Type") or "").lower()
        final = r.geturl()
        if ctype and not re.search(r"text/|html|xml|json|javascript", ctype):
            r.close()                                # don't download a PDF/image just to drop it
            if "pdf" in ctype:
                e = WebError("%s is a PDF: read it with cp0-tool pdf %s (then --find \"words\")" % (final, final))
                e.pdf_url = final
                raise e
            raise WebError("%s isn't a text page (%s): it can't be read here, don't retry it; use an HTML "
                           "result instead" % (final, ctype.split(";")[0]))
        title, text = page_text(_body(r), ctype)
    except Deadline:
        raise WebError("page took over %d s; try another result" % FETCH_SECS)
    except WebError:
        raise
    except Exception as e:  # noqa: BLE001
        code = getattr(e, "code", None)
        raise WebError("couldn't read %s (%s)" % (url, ("HTTP %s" % code) if code else
                                                  "%s: %s" % (type(e).__name__, _clip(str(e), 100))))
    finally:
        _disarm(armed)
    total = len(text)
    if not text.strip():
        raise WebError("no readable text at %s (needs JavaScript?)" % final)
    if find:
        text = find_parts(text, find, limit) or "(no paragraph mentions %r)" % find
    cut = len(text) > limit
    if cut:
        text = text[:limit].rsplit("\n", 1)[0] if "\n" in text[limit // 2:limit] else text[:limit]
    return {"url": final, "title": title, "text": text, "chars": total, "truncated": cut,
            "ms": int((time.time() - t0) * 1000)}


def cli_fetch(argv):
    limit, words = FETCH_MAX, ""
    while argv and argv[0].startswith("--"):
        a = argv.pop(0)
        if a == "--max" and argv and argv[0].isdigit():
            limit = max(500, min(20000, int(argv.pop(0))))
        elif a == "--find" and argv:
            words = argv.pop(0)
        else:
            return fail("unknown option %s" % a)
    if len(argv) != 1:
        return fail("usage: cp0-tool fetch [--max N] [--find WORDS] URL")
    try:
        d = fetch(argv[0], limit, words)
    except WebError as e:
        return fail(str(e))
    print("%s\n%s\n\n%s\n[%d of %d chars%s; %d ms]" % (
        d["title"] or "(no title)", d["url"], d["text"], len(d["text"]), d["chars"],
        ", cut: add --find WORDS for a part" if d["truncated"] else "", d["ms"]))
    return 0


def main(argv):
    if not argv:
        print(__doc__.strip())
        return 0
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "search":
            return cli_search(rest)
        if cmd == "fetch":
            return cli_fetch(rest)
    except KeyboardInterrupt:
        return 130
    return fail("unknown command %s" % cmd)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
