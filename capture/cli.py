#!/usr/bin/env python3
"""recon headless CLI, the cp0 JSON convention (see the cardputer skill tools.md).

Reuses apps/recon/backend.py (list_adapters / scan_managed / list_wordlists / Crack)
with no GUI. Prints one JSON object to stdout and exits non-zero on failure.

    cp0-capture adapters            # Wi-Fi interfaces and capabilities
    cp0-capture scan [--json]       # nearby APs (managed scan, never touches monitor mode)
    cp0-capture wordlists           # wordlists under ~/wordlists
    cp0-capture crack <cap> [--wordlist W] [--bssid B] [--ssid S]

CP0_HEADLESS=1 is forced (no framebuffer); the backend then serves the same safe
FAKE sample data the GUI preview uses. To drive the real radio on the device run
with CP0_HEADLESS=0 (own gear only). `crack` is CPU-only and never transmits.
"""
import argparse
import json
import os
import sys
import time

os.environ.setdefault("CP0_HEADLESS", "1")      # no framebuffer before the backend imports cp0

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):                           # running from the repo checkout
    sys.path.insert(0, _SDK)

import backend  # noqa: E402


def _out(obj):
    print(json.dumps(obj))
    sys.exit(0 if obj.get("ok") else 1)


def _fail(msg):
    _out({"ok": False, "error": str(msg)})


def cmd_adapters(_a):
    _out({"ok": True, "adapters": backend.list_adapters()})


def cmd_scan(_a):
    nets = backend.scan_managed()
    _out({"ok": True, "count": len(nets), "networks": nets})


def cmd_wordlists(_a):
    _out({"ok": True, "wordlists": backend.list_wordlists()})


def _default_wordlist():
    for w in backend.list_wordlists():
        if not w.get("slow"):
            return w["path"]
    return os.path.join(backend.WORDLIST_DIR, "fast.txt")


def cmd_crack(a):
    cap = a.cap
    if os.environ.get("CP0_HEADLESS") != "1" and not os.path.exists(cap):
        _fail("capture file not found: %s" % cap)
    wordlist = a.wordlist or _default_wordlist()
    pmkid = cap.endswith((".pcapng", ".22000", ".hc22000"))
    c = backend.Crack(cap, a.bssid or "", a.ssid or "", wordlist, pmkid=pmkid)
    end = time.time() + a.timeout
    while not c.done and time.time() < end:
        time.sleep(0.3)
    if not c.done:
        c.stop()
        _fail("crack timed out after %ds (status: %s)" % (a.timeout, c.status))
    _out({"ok": c.error is None, "error": c.error, "tool": c.tool,
          "wordlist": os.path.basename(wordlist), "cap": os.path.basename(cap),
          "found": c.found, "exhausted": c.exhausted,
          "elapsed": round(c.elapsed, 1)})


def main():
    p = argparse.ArgumentParser(prog="cp0-capture", description="headless Wi-Fi recon (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("adapters", help="list Wi-Fi interfaces + capabilities")
    sp = sub.add_parser("scan", help="nearby APs (safe managed scan)")
    sp.add_argument("--json", action="store_true", help="accepted; output is always JSON")
    sub.add_parser("wordlists", help="wordlists under ~/wordlists")
    cp = sub.add_parser("crack", help="crack a saved handshake/PMKID with a wordlist (CPU only)")
    cp.add_argument("cap", help="path to a .cap / .pcapng / .hc22000 capture")
    cp.add_argument("--wordlist", help="wordlist path (default: first fast list in ~/wordlists)")
    cp.add_argument("--bssid", help="AP BSSID (needed for the aircrack-ng fallback)")
    cp.add_argument("--ssid", help="AP SSID (label only)")
    cp.add_argument("--timeout", type=int, default=600, help="give up after N seconds (default 600)")

    a = p.parse_args()
    try:
        {"adapters": cmd_adapters, "scan": cmd_scan, "wordlists": cmd_wordlists,
         "crack": cmd_crack}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        _fail("%s: %s" % (type(e).__name__, e))


if __name__ == "__main__":
    main()
