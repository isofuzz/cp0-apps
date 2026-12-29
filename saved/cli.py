#!/usr/bin/env python3
"""loot headless CLI, following the cp0 JSON convention.

Read-only. Reuses apps/loot/loot.py (discovery and classification); the GUI is
not run. Prints one JSON object per run and exits non-zero on failure.

    cp0-saved state      # mode (real|sample), per-app counts and total size
    cp0-saved list       # every saved item: [{app,type,name,size,mtime,path}]
    cp0-saved selftest   # headless assertions on classify, discover, sample shape

CP0_HEADLESS=1 and CP0_REAL=1 are forced so on the device it reads the real
result folders. Nothing is ever written, run or deleted by this CLI.
"""
import argparse
import importlib
import json
import os
import sys
import tempfile
import time

os.environ.setdefault("CP0_HEADLESS", "1")
os.environ.setdefault("CP0_REAL", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import loot as L  # noqa: E402


def _public(i):
    return {k: i[k] for k in ("app", "type", "name", "size", "mtime", "path")}


def _selftest():
    """Assertions on classification, discovery in a temp home, the sample set,
    delete safety and screen flow. Touches only its own temp dir."""
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # --- classify
    ck("classify: responder log", L.classify("responder-1.log") == ("log", True))
    ck("classify: baseline json", L.classify("baseline.json") == ("baseline", True))
    ck("classify: scan json", L.classify("scan.json") == ("scan", True))
    ck("classify: pcapng is capture, not text", L.classify("a.pcapng") == ("capture", False))
    ck("classify: 22000 is hashes, not text", L.classify("a.22000") == ("hashes", False))
    ck("classify: ntlm txt is hashes", L.classify("x-NTLMv2-1.txt") == ("hashes", True))
    ck("classify: plain txt", L.classify("notes.txt") == ("text", True))
    ck("size: human", L.human_size(512) == "512B" and L.human_size(2048) == "2K"
       and L.human_size(3 * 1024 * 1024) == "3M")
    ck("note: pcapng names a tool", "Wireshark" in L.note_for({"name": "a.pcapng", "type": "capture"}))
    ck("note: 22000 names hashcat", "hashcat" in L.note_for({"name": "a.22000", "type": "hashes"}))

    # --- discovery in a temp home (real code path, no sample)
    with tempfile.TemporaryDirectory() as home:
        share = os.path.join(home, ".local", "share")
        os.makedirs(os.path.join(share, "catch"))
        os.makedirs(os.path.join(share, "apwatch"))
        os.makedirs(os.path.join(share, "icons"))
        os.makedirs(os.path.join(share, "nvim"))
        os.makedirs(os.path.join(home, "apps", "gx", "data"))
        os.makedirs(os.path.join(home, "apps", "handshake", "data"))
        files = {
            os.path.join(share, "catch", "responder-1.log"): b"line one\nline two\n",
            os.path.join(share, "catch", "old.log"): b"older",
            os.path.join(share, "catch", "binary.bin"): b"\x00\x01",
            os.path.join(share, "apwatch", "baseline.json"): b"{}",
            os.path.join(share, "icons", "x.log"): b"not loot",
            os.path.join(share, "nvim", "shada.log"): b"not loot",
            os.path.join(home, "apps", "gx", "data", "y.log"): b"not loot",
            os.path.join(home, "apps", "handshake", "data", "ap.pcapng"): b"\x0a\x0d" * 50,
        }
        for p, b in files.items():
            with open(p, "wb") as f:
                f.write(b)
        old = time.time() - 5000
        os.utime(os.path.join(share, "catch", "old.log"), (old, old))
        items = L.discover(home)
        names = [(i["app"], i["name"]) for i in items]
        ck("discover: finds apps by folder", {"catch", "apwatch", "handshake"} == set(L.apps_of(items)))
        ck("discover: skips xdg junk and unknown ext",
           ("icons", "x.log") not in names and ("catch", "binary.bin") not in names)
        ck("discover: allowlisted app listed", ("catch", "responder-1.log") in names)
        ck("discover: non-allowlisted nvim/gx ignored",
           not {"nvim", "gx"} & set(L.apps_of(items)))
        ck("discover: grouped by app, newest first",
           [n for a, n in names if a == "catch"] == ["responder-1.log", "old.log"])
        ck("discover: capture not viewable", not [i for i in items if i["name"] == "ap.pcapng"][0]["text"])
        log = [i for i in items if i["name"] == "responder-1.log"][0]
        ck("read_text: real file", L.read_text(log).startswith("line one"))
        ck("summarize: totals", L.summarize(items)[1] == 4)
        ck("filter: by app", len(L.filter_items(items, "catch")) == 2)
        ck("next_filter: cycles back to all",
           L.next_filter(items, None) == "apwatch" and L.next_filter(items, "handshake") is None)
        ck("discover: missing home is empty, no crash", L.discover(os.path.join(home, "nope")) == [])
        os.chmod(os.path.join(share, "apwatch"), 0)
        try:
            ck("discover: unreadable dir does not crash", isinstance(L.discover(home), list))
        finally:
            os.chmod(os.path.join(share, "apwatch"), 0o755)
        # delete: exercised only on a temp file, real mode forced
        L.FAKE = False
        try:
            ok, _ = L.delete_item(log, home)
            ck("delete: removes the picked file", ok and not os.path.exists(log["path"]))
            outside = os.path.join(home, "keep.log")
            open(outside, "w").close()
            ok2, _ = L.delete_item({"name": "keep.log", "path": outside}, home)
            ck("delete: refuses outside result folders", (not ok2) and os.path.exists(outside))
        finally:
            L.FAKE = True

    # --- sample set (forced so it never reads the disk)
    os.environ["CP0_FAKE"] = "1"
    importlib.reload(L)
    s = L.load()
    ck("sample: mode is sample", L.mode() == "sample")
    ck("sample: has responder, capture, scan, baseline",
       {"log", "capture", "scan", "baseline"} <= {i["type"] for i in s})
    ck("sample: item shape", all({"app", "type", "name", "size", "mtime", "text"} <= set(i) for i in s))
    ck("sample: text items have text", all(L.read_text(i) for i in s if i["text"]))
    ck("sample: grouped by app", [i["app"] for i in s] == sorted(i["app"] for i in s))
    ck("sample: delete refused", L.delete_item(s[0]) == (False, "preview mode, nothing is deleted"))
    os.environ["CP0_LOOT_EMPTY"] = "1"
    ck("sample: empty hook", L.load() == [])
    os.environ.pop("CP0_LOOT_EMPTY", None)

    # --- flow
    ck("flow: idle+browse->list", L.next_screen("idle", "browse") == "list")
    ck("flow: list+open->detail", L.next_screen("list", "open") == "detail")
    ck("flow: detail+back->list", L.next_screen("detail", "back") == "list")
    ck("flow: list+back->idle", L.next_screen("list", "back") == "idle")

    os.environ.pop("CP0_FAKE", None)
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-saved", description="saved results (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sub.add_parser("list")
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            items = L.load()
            rows, n, total = L.summarize(items)
            d = {"ok": True, "mode": L.mode(), "count": n, "bytes": total,
                 "apps": [{"app": x, "count": c, "bytes": s} for x, c, s in rows]}
        elif a.cmd == "list":
            items = L.load()
            d = {"ok": True, "mode": L.mode(), "count": len(items),
                 "items": [_public(i) for i in items]}
        elif a.cmd == "selftest":
            d = _selftest()
        else:  # pragma: no cover
            d = {"ok": False, "error": "unknown command"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
