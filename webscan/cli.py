#!/usr/bin/env python3
"""webscan headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/webscan/webscan.py. Prints one JSON object per
run and exits non-zero on failure.

    cp0-webscan state              # mode (real|sample), which tools are present
    cp0-webscan scan <host|url>    # run the scan and print the graded findings
    cp0-webscan known <host|url> [--set quick|full|all]  # nuclei: known issues
    cp0-webscan crawl <host|url> [--depth 1..3]        # katana: the site's links
    cp0-webscan xss <url> [--param NAME]               # dalfox: XSS in a parameter
    cp0-webscan hidden <host|url>                     # gobuster: unlinked pages (~4 min)
    cp0-webscan probe <host|url>                      # httpx: what answers there
    cp0-webscan selftest           # assertions on parsing, grading and the gate

`scan` contacts the target, so it only runs when you pass --yes (the CLI's
version of the confirm screen) and CP0_REAL=1. Without CP0_REAL it uses sample
output and sends nothing. Only test a site you own or may test. `known`,
`crawl`, `hidden`, `xss` and `probe` work the same way. They need extra tools
(gobuster, and nuclei, katana, dalfox and httpx in ~/.local/bin; `state` says
which are present), and nuclei needs its templates (`nuclei -ut`).
`known --set all` is a long job (20 minutes or more).
"""
import argparse
import json
import os
import sys
import tempfile

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import webscan as S  # noqa: E402

_YES = "confirm the target is yours and the scan may contact it"


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    def refuses(fn, *a):
        """True when fn(*a) raises ValueError, as it should for this input."""
        try:
            fn(*a)
            return False
        except ValueError:
            return True

    # --- target validation
    t = S.normalize_target("Shop.Example.com")
    ck("target: bare host -> https:443", t["scheme"] == "https" and t["port"] == 443
       and t["host"] == "shop.example.com")
    t = S.normalize_target("http://10.0.0.5:8080/admin?x=1")
    ck("target: url with port and path", t["port"] == 8080 and t["scheme"] == "http"
       and t["url"] == "http://10.0.0.5:8080/")
    t = S.normalize_target("host.lan:8443")
    ck("target: host:port", t["port"] == 8443 and t["scheme"] == "https")
    for bad in ("", "  ", "-oN /tmp/x", "a b", "host;rm -rf", "x:99999",
                "ftp://host", "u@host", "https://", "ho$t", "$(id)"):
        try:
            S.normalize_target(bad)
            ck("target rejects %r" % bad, False)
        except ValueError:
            ck("target rejects %r" % bad, True)

    # --- parsers on sample text
    t = S.normalize_target("shop.example.test")
    web = S.parse_whatweb(S.sample_output("whatweb", t))
    ck("whatweb: server banner", web["HTTPServer"] == ["Ubuntu Linux", "Apache/2.4.29 (Ubuntu)"])
    ck("whatweb: no HSTS plugin", "Strict-Transport-Security" not in web)
    ck("whatweb: bracket commas kept", "Title" in web and web["PHP"] == ["7.2.24"])
    tls = S.parse_sslscan(S.sample_output("sslscan", t))
    ck("sslscan: TLS1.0 on, 1.1 off", tls["protocols"]["TLSv1.0"] and not tls["protocols"]["TLSv1.1"])
    ck("sslscan: cert days parsed", tls["days_left"] is not None and 15 <= tls["days_left"] <= 21)
    ck("sslscan: not self-signed, no heartbleed", not tls["self_signed"] and not tls["heartbleed"])
    ck("sslscan: empty output -> {}", S.parse_sslscan("connection refused") == {})
    nk = S.parse_nikto(S.sample_output("nikto", t))
    ck("nikto: bookkeeping dropped", nk and all("Target" not in n and "host(s)" not in n for n in nk))
    ck("nikto: finds backup dir", any("/backup/" in n for n in nk))
    ports = S.parse_nmap(S.sample_output("nmap", t))
    ck("nmap: open only", [p["port"] for p in ports] == [21, 22, 80, 443])
    ck("nmap: version kept", ports[0]["version"].startswith("vsftpd"))

    # --- extra tools (nuclei, katana, dalfox): parsers and commands on sample text
    ck("extra: tools apart from the four, each with a timeout",
       not set(S.EXTRA_TOOLS) & set(S.TOOLS) and "httpx" in S.EXTRA_TOOLS
       and set(S.EXTRA_TIMEOUTS) | {"nuclei"} == set(S.EXTRA_TOOLS)
       and set(S.NUCLEI_TIMEOUTS) == set(S.NUCLEI_SETS))
    kn = S.parse_nuclei(S.sample_output("nuclei", t))
    ck("nuclei: sample gives one issue, with its matcher", len(kn) == 1
       and kn[0]["id"] == "http-missing-security-headers"
       and kn[0]["matcher"] == "x-content-type-options")
    ck("nuclei: titled like nikto, matched at the target host",
       kn[0]["title"] == "nuclei: HTTP Missing Security Headers (x-content-type-options)"
       and kn[0]["matched_at"] == "https://shop.example.test")
    ck("nuclei: severity as reported (info), fix points at cwe",
       kn[0]["severity"] == "info" and kn[0]["sev"] == "low"
       and kn[0]["tags"][:2] == ["misconfig", "headers"]
       and kn[0]["reference"] == ["cwe-693"] and "cwe-693" in kn[0]["fix"])
    line = '{"template-id": "t%d", "info": {"name": "n", "severity": "%s", "reference": "https://example.test/r"}}\n'
    sev = S.parse_nuclei("".join(line % (i, s) for i, s in enumerate(
        ("critical", "high", "medium", "low", "info", "unknown", ""))))
    ck("nuclei: critical and high -> high, medium -> med, the rest -> low",
       [f["sev"] for f in sev] == ["high", "high", "med", "low", "low", "low", "low"]
       and "https://example.test/r" in sev[0]["fix"])
    dup = line % (1, "high")
    ck("nuclei: non-JSON lines skipped, repeats counted once",
       len(S.parse_nuclei("nuclei v3.11\n[INF] starting\n{bad\n%s%s" % (dup, dup))) == 1)
    tdir = "http/misconfiguration/http-missing-security-headers.yaml"
    av = S.nuclei_argv(t, "quick")
    ck("nuclei command: -ni always, one -t list, safe tags only",
       "-ni" in av and av[av.index("-etags") + 1] == "intrusive,brute-force,dos,fuzz"
       and av[av.index("-t") + 1] == tdir + ",http/default-logins")
    av = S.nuclei_argv(t, "full")
    tset = av[av.index("-t") + 1].split(",")
    ck("nuclei command: full adds exposures and misconfiguration, -ni still there",
       "-ni" in av and tset == [tdir, "http/default-logins",
                                "http/exposures", "http/misconfiguration"])
    av = S.nuclei_argv(t, "all")
    ck("nuclei command: all is the whole tree's web checks, never dos, -ni still there",
       "-ni" in av and "-t" not in av and av[av.index("-pt") + 1] == "http"
       and av[av.index("-etags") + 1] == "dos")
    ck("nuclei: quick and full cap a hang, all is a long job",
       S.NUCLEI_TIMEOUTS == {"quick": 480, "full": 480, "all": 5400}
       and S.EXTRA_TIMEOUTS["httpx"] == 90)
    ck("nuclei: --set outside quick, full or all refused", refuses(S.nuclei_argv, t, "big"))
    with tempfile.TemporaryDirectory() as tmp:
        ck("nuclei: an installed templates directory passes", S._check_templates(tmp) is None)
        try:
            S._check_templates(os.path.join(tmp, "nope"))
            ck("nuclei: missing templates -> error that names `nuclei -ut`", False)
        except ValueError as e:
            ck("nuclei: missing templates -> error that names `nuclei -ut`", "nuclei -ut" in str(e))
    cr = S.parse_katana(S.sample_output("katana", t))
    ck("katana: sample gives three urls, one with a query",
       cr["total"] == 3 and len(cr["urls"]) == 3 and cr["with_query"] == 1
       and cr["urls"][0] == "https://shop.example.test" and cr["top_paths"]["search"] == 1)
    many = "".join("https://h.example.test/p%d?x=1\n" % i for i in range(12)) \
        + "https://h.example.test/p0?x=1\nnot a url\n"
    cr = S.parse_katana(many, cap=5)
    ck("katana: unique, sorted, capped, ten most common first paths",
       cr["total"] == 12 and len(cr["urls"]) == 5 and cr["with_query"] == 12
       and len(cr["top_paths"]) == 10)
    av = S.katana_argv(t, 2)
    ck("katana command: depth, 3 workers, 10 requests/s, pages only",
       av[av.index("-d") + 1] == "2" and av[av.index("-c") + 1] == "3"
       and av[av.index("-rl") + 1] == "10"
       and "png,gif,css,ico,jpg,jpeg,svg,woff,woff2,mp4,webp" in av)
    smp = S.sample_output("dalfox", S.normalize_url("http://shop.example.test/search?q=1"))
    dl = S.parse_dalfox(smp)
    f0 = dl["findings"][0]
    ck("dalfox: sample gives one vulnerable parameter",
       dl["count"] == 1 and dl["requests"] == 13 and not dl["incomplete"]
       and f0["type"] == "V" and f0["param"] == "q")
    ck("dalfox: the app's shape over dalfox's words",
       f0["sev"] == "high" and f0["title"] == "dalfox: vulnerable in q"
       and f0["payload"].startswith("<svg") and "Escape the value" in f0["fix"])
    words = {"V": "Vulnerable - x", "R": "Reflected - x", "A": "Allowlisted", "I": "Included - x"}
    tl = S.parse_dalfox(json.dumps({"findings": [{"type": k, "param": "p", "type_description": v}
                                                   for k, v in words.items()]}))["findings"]
    ck("dalfox: V -> high, R -> med, A and I -> low",
       [f["sev"] for f in tl] == ["high", "med", "low", "low"]
       and [f["title"] for f in tl][:2] == ["dalfox: vulnerable in p", "dalfox: reflected in p"])
    for bad in ("[ERR] nope", "", "[]", '{"findings": 3}'):
        ck("dalfox: %r is not a report" % bad, refuses(S.parse_dalfox, bad))
    av = S.dalfox_argv("http://shop.example.test/?q=1")
    ck("dalfox command: json, 5 workers, 60 s, --p only when asked",
       av[av.index("-f") + 1] == "json" and av[av.index("--workers") + 1] == "5"
       and av[av.index("--scan-timeout") + 1] == "60" and "--p" not in av
       and av[-1] == "http://shop.example.test/?q=1")
    av = S.dalfox_argv("http://shop.example.test/", "q")
    ck("dalfox command: --p NAME sits before the URL",
       av[av.index("--p") + 1] == "q" and av[-1] == "http://shop.example.test/")
    px = S.parse_httpx(S.sample_output("httpx", t))
    ck("probe: sample read: status, title, server, tech, host, size",
       px["url"] == "https://shop.example.test" and px["status_code"] == 200
       and px["title"] == "cp0 lab" and px["webserver"].startswith("BaseHTTP")
       and px["tech"] == ["Python:3.13.5"] and px["host"] == "shop.example.test"
       and px["content_length"] == 231 and px["failed"] is False)
    ck("probe: no CDN in the sample, so no cdn keys",
       "cdn_name" not in px and "cdn_type" not in px)
    px = S.parse_httpx('noise\n{"url": "https://h", "cdn-name": "cloudflare", "cdn-type": "cloud"}')
    ck("probe: a recognised CDN is kept as cdn_name and cdn_type",
       px["cdn_name"] == "cloudflare" and px["cdn_type"] == "cloud" and px["tech"] == []
       and S.parse_httpx('{"failed": true}')["failed"] is True)
    for bad in ("", "nothing came back", "{bad", "[]"):
        ck("probe: %r means the target did not answer" % bad, refuses(S.parse_httpx, bad))
    av = S.httpx_argv(t)
    ck("httpx command: status, title, server, tech, cdn, json, 5 threads",
       av[av.index("-u") + 1] == "https://shop.example.test/" and "-cdn" in av and "-td" in av
       and av[av.index("-json") + 1] == "-silent" and av[av.index("-t") + 1] == "5"
       and av[av.index("-rl") + 1] == "10")

    # --- xss input: the target checks still apply, and it needs a parameter
    u = S.normalize_url("Shop.Example.test:8080/search?q=1#top")
    ck("xss target: host checked as for scan, path and query kept",
       u["host"] == "shop.example.test" and u["url"] == "https://shop.example.test:8080/search?q=1")
    try:
        S.run_xss("http://shop.example.test/page")
        ck("xss: no parameter -> error that offers ?q=1 or --param", False)
    except ValueError as e:
        ck("xss: no parameter -> error that offers ?q=1 or --param",
           "?q=1" in str(e) and "--param NAME" in str(e))
    for bad in ("-oN /tmp/x", "http://shop.example.test/a b?q=1", "ftp://host/?q=1", "u@host/?q=1"):
        ck("xss target rejects %r" % bad, refuses(S.run_xss, bad))
    ck("xss: --param must be a plain name", refuses(S.run_xss, "http://shop.example.test/?q=1", "a b")
                            and refuses(S.run_xss, "http://shop.example.test/?q=1", "-x"))

    # --- assessor on crafted input
    bad_tls = {"target": t, "ran": {"sslscan": True}, "raw": {"sslscan":
        "SSLv3 enabled\nTLSv1.0 enabled\nTLSv1.2 enabled\n"
        "Accepted  TLSv1.2  112 bits  DES-CBC3-SHA\n"
        "Subject:  a\nIssuer:   a\nNot valid after:  Jan 01 00:00:00 2020 GMT\n"
        "Signature Algorithm: sha1WithRSAEncryption\n"}}
    titles = [f["title"] for f in S.assess(bad_tls)["findings"]]
    ck("assess: SSLv3 flagged", "SSLv3 still enabled" in titles)
    ck("assess: expired cert", "certificate expired" in titles)
    ck("assess: self-signed", "self-signed certificate" in titles)
    ck("assess: sha1", "old certificate signature" in titles)
    ck("assess: weak cipher", "weak ciphers accepted" in titles)
    ck("assess: severe first", S.assess(bad_tls)["findings"][0]["sev"] == "high")
    clean = {"target": t, "ran": {x: True for x in S.TOOLS}, "raw": {
        "whatweb": "https://x/ [200 OK] HTTPServer[nginx], Strict-Transport-Security[max-age=1], X-Frame-Options[DENY]",
        "sslscan": "TLSv1.2 enabled\nTLSv1.3 enabled\nSubject:  a\nIssuer:   b\nSignature Algorithm: sha256WithRSAEncryption\n",
        "nikto": "+ Target IP: 1.2.3.4\n+ 1 host(s) tested", "nmap": "443/tcp open https"}}
    rep = S.assess(clean)
    ck("assess: clean site -> A", rep["grade"] == "A" and not rep["findings"])
    ck("assess: missing tools -> incomplete",
       S.assess({"target": t, "ran": {}, "raw": {}})["grade"] == "?")

    gb = S.parse_gobuster(S.sample_output("gobuster", t) + "\nError: noise\n\x1b[2Knotes (Status: 200)")
    ck("gobuster: path, status, redirect; noise skipped; sorted",
       [(p["path"], p["status"]) for p in gb] == [("/admin", 301), ("/backup", 403),
        ("/index.html", 200), ("/notes", 200), ("/robots.txt", 200)] and gb[0]["to"].endswith("/admin/"))
    av = S.gobuster_argv(t)
    ck("gobuster command: 5 threads, 200 ms apart, no banner",
       av[av.index("-t") + 1] == "5" and av[av.index("--delay") + 1] == "200ms" and "-q" in av)

    # --- the runner: ~/.local/bin is found without PATH, and a run can be stopped
    path, home = os.environ.get("PATH", ""), os.environ.get("HOME", "")
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, ".local/bin"))
        exe = os.path.join(tmp, ".local/bin/cp0-fake-tool")
        with open(exe, "w") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(exe, 0o755)
        os.environ["HOME"] = tmp
        ck("runner: finds ~/.local/bin when PATH misses it",
           S._tool_cmd("cp0-fake-tool", ["-x"]) == [exe, "-x"])
        os.environ["HOME"], os.environ["PATH"] = home, path
    stop = S.new_cancel()
    stop.set()
    slow = [sys.executable, "-uc", "import time; print('early'); time.sleep(20)"]
    ck("runner: cancel stops the tool", S._run(slow, 15, stop)[0] == 130 and not S._RUNNING)
    rc, so, _ = S._run(slow, 1.5)
    ck("runner: a timeout keeps the output so far", rc == 124 and "early" in so)

    # --- sample end-to-end, and the gate: no subprocess may run in sample mode
    os.environ["CP0_FAKE"] = "1"
    import importlib
    importlib.reload(S)

    def boom(*a, **k):
        raise AssertionError("a real tool ran in sample mode")
    S._run = boom
    S.subprocess.run = S.subprocess.Popen = boom
    raw = []
    res = S.run_scan(S.normalize_target("shop.example.test"), None, raw)
    ck("gate: sample mode runs nothing", res["mode"] == "sample" and all(res["ran"].values()))
    ck("raw: commands and output logged", sum(1 for l in raw if l.startswith("$ ")) == 4)
    rep = S.assess(res)
    titles = [f["title"] for f in rep["findings"]]
    ck("sample: has version, TLS1.0, HSTS, cert, nikto, minor",
       {"server reveals version", "TLS 1.0 still enabled", "missing HSTS",
        "certificate expires soon", "no clickjacking guard"} <= set(titles)
       and any(x.startswith("nikto:") for x in titles))
    ck("sample: grade is a letter", rep["grade"] in "ABCDF" and rep["grade"] != "")
    ck("sample: findings ranked by severity",
       [f["sev"] for f in rep["findings"]] == sorted(
           (f["sev"] for f in rep["findings"]), key=lambda s: S._ORDER[s]))
    ck("sample: every finding has detail and fix",
       all(f["detail"] and f["fix"] for f in rep["findings"]))

    # --- extra tools end to end, under the same gate: a subprocess call would be
    # recorded (and answered like a missing tool), never made
    asked = []

    def spy(*a, **k):
        asked.append(a)
        return 127, "", "tool not found"
    S._run = spy
    S.subprocess.run = S.subprocess.Popen = spy
    k = S.run_known(t, "quick")
    ck("known: sample run, counted by severity",
       k["mode"] == "sample" and k["set"] == "quick" and k["target"] == "shop.example.test"
       and k["count"] == 1 and k["sev"] == {"high": 0, "med": 0, "low": 1}
       and k["findings"][0]["title"].startswith("nuclei: "))
    ck("known: --set outside quick, full or all refused", refuses(S.run_known, t, "big"))
    ck("known: all is a set of its own", S.run_known(t, "all")["set"] == "all")
    c = S.run_crawl(t)
    ck("crawl: sample run, depth 2 by default",
       c["mode"] == "sample" and c["depth"] == 2 and c["total"] == 3 and c["with_query"] == 1
       and c["urls"][0] == "https://shop.example.test" and c["target"] == "shop.example.test")
    ck("crawl: depth outside 1 to 3 refused",
       refuses(S.run_crawl, t, 0) and refuses(S.run_crawl, t, 4) and refuses(S.run_crawl, t, "2"))
    x = S.run_xss("http://shop.example.test/search?q=1")
    ck("xss: sample run on the URL's parameter",
       x["mode"] == "sample" and x["count"] == 1 and x["param"] == ""
       and x["target"] == "http://shop.example.test/search?q=1" and x["findings"][0]["param"] == "q")
    ck("xss: --param scans a URL with no query",
       S.run_xss("http://shop.example.test/", "q")["findings"][0]["param"] == "q")
    px = S.run_probe(t)
    ck("probe: sample run", px["mode"] == "sample" and px["target"] == "shop.example.test"
       and px["status_code"] == 200 and px["host"] == "shop.example.test")
    xt = S.normalize_url("http://shop.example.test/search?q=1")
    for cid, name, _secs, _tool, _about in S.CHECKS[1:]:
        raw = []
        res = S.run_check(cid, xt if cid == "xss" else t, raw)
        rows = S.check_rows(cid, res)
        ck("screen: %s has rows, notes and raw output" % name,
           rows and all(r["left"] and r["note"] for r in rows) and raw[0].startswith("$ ")
           and all(S.check_summary(cid, res)))
    ck("screen: a crawled page with parameters can go to the xss check",
       [bool(r["url"]) for r in S.check_rows("crawl", S.run_crawl(t))].count(True) == 1)
    ck("gate: the extra tools asked for no subprocess in sample mode", not asked)
    os.environ.pop("CP0_FAKE", None)

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def _gate(t, yes):
    """The --yes gate: the error dict unless the target was confirmed (sample
    mode contacts nothing, so it needs no yes)."""
    if S.FAKE or yes:
        return None
    return {"ok": False, "error": "this contacts %s. Re-run with --yes "
            "if you own it." % t["show"]}


def main():
    p = argparse.ArgumentParser(prog="cp0-webscan", description="web server check (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sc = sub.add_parser("scan")
    sc.add_argument("target")
    sc.add_argument("--yes", action="store_true", help=_YES)
    kn = sub.add_parser("known")
    kn.add_argument("target")
    kn.add_argument("--set", default="quick",
                    help="quick (default, about 40 s), full (takes minutes; run as "
                         "cp0-tool --timeout 420 webscan known ...) or all (a long "
                         "job, 20 minutes or more; cp0-tool --timeout 5400)")
    kn.add_argument("--yes", action="store_true", help=_YES)
    cr = sub.add_parser("crawl")
    cr.add_argument("target")
    cr.add_argument("--depth", type=int, default=2,
                    help="how deep to follow links, 1 to 3 (default 2)")
    cr.add_argument("--yes", action="store_true", help=_YES)
    xs = sub.add_parser("xss")
    xs.add_argument("url")
    xs.add_argument("--param",
                    help="test only this parameter; needed when the URL has no ?query")
    xs.add_argument("--yes", action="store_true", help=_YES)
    hd = sub.add_parser("hidden", help="takes minutes: cp0-tool --timeout 900 webscan hidden ...")
    hd.add_argument("target")
    hd.add_argument("--yes", action="store_true", help=_YES)
    pb = sub.add_parser("probe")
    pb.add_argument("target")
    pb.add_argument("--yes", action="store_true", help=_YES)
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            d = {"ok": True, "mode": S.mode(),
                 "tools": {t: S.have(t) for t in S.TOOLS},
                 "extra_tools": {t: S.have(t) for t in S.EXTRA_TOOLS}}
        elif a.cmd == "scan":
            t = S.normalize_target(a.target)
            d = _gate(t, a.yes)
            if d is None:
                res = S.run_scan(t)
                rep = S.assess(res)
                d = {"ok": True, "mode": res["mode"], "target": t["show"],
                     "ran": res["ran"], "grade": rep["grade"], "score": rep["score"],
                     "summary": rep["summary"], "findings": rep["findings"]}
        elif a.cmd == "known":
            t = S.normalize_target(a.target)
            d = _gate(t, a.yes)
            if d is None:
                d = dict(S.run_known(t, a.set), ok=True)
        elif a.cmd == "crawl":
            t = S.normalize_target(a.target)
            d = _gate(t, a.yes)
            if d is None:
                d = dict(S.run_crawl(t, a.depth), ok=True)
        elif a.cmd == "xss":
            t = S.normalize_url(a.url)
            d = _gate(t, a.yes)
            if d is None:
                d = dict(S.run_xss(a.url, a.param), ok=True)
        elif a.cmd == "hidden":
            t = S.normalize_target(a.target)
            d = _gate(t, a.yes)
            if d is None:
                d = dict(S.run_hidden(t), ok=True)
        elif a.cmd == "probe":
            t = S.normalize_target(a.target)
            d = _gate(t, a.yes)
            if d is None:
                d = dict(S.run_probe(t), ok=True)
        elif a.cmd == "selftest":
            d = _selftest()
        else:  # pragma: no cover
            d = {"ok": False, "error": "unknown command"}
    except ValueError as e:
        d = {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
