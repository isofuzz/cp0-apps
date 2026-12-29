#!/usr/bin/env python3
"""webscan headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/webscan/webscan.py. Prints one JSON object per
run and exits non-zero on failure.

    cp0-webscan state              # mode (real|sample), which tools are present
    cp0-webscan scan <host|url>    # run the scan and print the graded findings
    cp0-webscan selftest           # assertions on parsing, grading and the gate

`scan` contacts the target, so it only runs when you pass --yes (the CLI's
version of the confirm screen) and CP0_REAL=1. Without CP0_REAL it uses sample
output and sends nothing. Only test a site you own or may test.
"""
import argparse
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import webscan as S  # noqa: E402


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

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

    # --- sample end-to-end, and the gate: no subprocess may run in sample mode
    os.environ["CP0_FAKE"] = "1"
    import importlib
    importlib.reload(S)

    def boom(*a, **k):
        raise AssertionError("a real tool ran in sample mode")
    S._run = boom
    S.subprocess.run = boom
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
    os.environ.pop("CP0_FAKE", None)

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-webscan", description="web server check (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sc = sub.add_parser("scan")
    sc.add_argument("target")
    sc.add_argument("--yes", action="store_true",
                    help="confirm the target is yours and the scan may contact it")
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            d = {"ok": True, "mode": S.mode(),
                 "tools": {t: S.have(t) for t in S.TOOLS}}
        elif a.cmd == "scan":
            t = S.normalize_target(a.target)
            if not S.FAKE and not a.yes:
                d = {"ok": False, "error": "this contacts %s. Re-run with --yes "
                     "if you own it." % t["show"]}
            else:
                res = S.run_scan(t)
                rep = S.assess(res)
                d = {"ok": True, "mode": res["mode"], "target": t["show"],
                     "ran": res["ran"], "grade": rep["grade"], "score": rep["score"],
                     "summary": rep["summary"], "findings": rep["findings"]}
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
