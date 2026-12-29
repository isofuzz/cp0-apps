#!/usr/bin/env python3
"""cp0-passrecover: the headless JSON CLI for the recover app.

This is the cp0 CLI convention (the template for the other tools): a thin
argparse front end that sets CP0_HEADLESS so nothing touches a framebuffer, sets
CP0_REAL so the backend still does real work on the device (the headless gate is
for the GUI preview, not for the CLI), imports the same backend the GUI uses, and
prints exactly one json object to stdout per run, exiting non-zero on failure.

  cp0-passrecover detect <file>
  cp0-passrecover file <file> [--wordlist fast|rockyou|mega] [--mode N] [--json]
  cp0-passrecover hash <hashfile> [--mode N] [--wordlist ...] [--json]
  cp0-passrecover wordlists

On a desktop the real crackers are absent, so the backend falls back to its fake
flow and the commands still emit valid json (that is the smoke test). On the
device hashcat/john are present, so it cracks for real. For your own gear only.
"""
import argparse
import json
import os
import sys
import time

# headless (no framebuffer) but real work: see the module docstring.
os.environ["CP0_HEADLESS"] = "1"
os.environ.setdefault("CP0_REAL", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
# where cp0 lives: the device site-packages, and (for a dev checkout) the repo SDK dir
for _p in (os.path.expanduser("~/.local/lib/python3.13/site-packages"),
           os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))):
    if os.path.isdir(_p):
        sys.path.append(_p)

import backend as be  # noqa: E402


def emit(obj, ok=None):
    """Print one json object and exit (0 if ok, else 1). ok defaults to obj['ok']."""
    print(json.dumps(obj))
    code = 0 if (obj.get("ok") if ok is None else ok) else 1
    sys.exit(code)


def _run_crack(hash_input, wordlist_name, mode):
    """Shared by `file` and `hash`: start a Crack and block until it finishes,
    returning the result dict (CLI is synchronous, GUI is not)."""
    wl = be.wordlist_path(wordlist_name)
    cr = be.crack(hash_input, wl, mode=mode)
    try:
        while not cr.done:
            time.sleep(0.1)
    except KeyboardInterrupt:
        cr.stop()
        return {"ok": False, "error": "interrupted"}
    res = {"ok": cr.error is None, "wordlist": os.path.basename(wl),
           "tool": cr.tool, "mode": cr.mode,
           "elapsed": round(cr.elapsed, 2)}
    if cr.error:
        res["error"] = cr.error
    elif cr.found is not None:
        res["found"] = True
        res["password"] = cr.found
    else:
        res["found"] = False
    return res


def cmd_detect(a):
    if not be.FAKE and not os.path.exists(a.file):
        emit({"ok": False, "error": "no such file: %s" % a.file})
    t = be.detect(a.file)
    out = {"ok": t != "unknown", "type": t, "file": a.file}
    if t == "unknown":
        out["error"] = "unrecognised file type"
    else:
        out["extractable"] = t in ("zip", "office") or \
            bool(be._find_2john(be._EXTRACTOR.get(t)))
    emit(out)


def cmd_file(a):
    ex = be.extract_hash(a.file)
    if not ex.get("ok"):
        emit(ex)
    res = _run_crack(ex["hash"], a.wordlist, a.mode if a.mode is not None else ex.get("mode"))
    res["type"] = ex.get("type")
    if a.json_hash:
        res["hash"] = ex["hash"]
    emit(res)


def cmd_hash(a):
    try:
        with open(a.hashfile) as f:
            hash_input = f.readline().strip()
    except OSError as ex:
        if be.FAKE:
            hash_input = "$zip2$*0*3*0*deadbeef*1234*0**00112233445566778899*$/zip2$"
        else:
            emit({"ok": False, "error": "%s" % ex})
    res = _run_crack(hash_input, a.wordlist, a.mode)
    if a.json_hash:
        res["hash"] = hash_input
    emit(res)


def cmd_wordlists(a):
    lists = [{"name": w["name"].replace(".txt", ""), "file": w["name"],
              "lines": w.get("lines"), "size": w["size"], "slow": w["slow"]}
             for w in be.list_wordlists()]
    emit({"ok": True, "lists": lists})


def main():
    p = argparse.ArgumentParser(prog="cp0-passrecover",
                                description="recover a forgotten password to a file/hash you own (JSON output)")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("detect", help="identify a protected file's type")
    d.add_argument("file")
    d.set_defaults(fn=cmd_detect)

    f = sub.add_parser("file", help="extract a hash from a file and crack it")
    f.add_argument("file")
    f.add_argument("--wordlist", "-w", default="fast", help="fast|rockyou|mega or a path")
    f.add_argument("--mode", "-m", type=int, default=None, help="override hashcat -m mode")
    f.add_argument("--json", dest="json_hash", action="store_true", help="include the hash in the output")
    f.set_defaults(fn=cmd_file)

    h = sub.add_parser("hash", help="crack a hash file (raw hash or a $...$ hash)")
    h.add_argument("hashfile")
    h.add_argument("--wordlist", "-w", default="fast", help="fast|rockyou|mega or a path")
    h.add_argument("--mode", "-m", type=int, default=None, help="hashcat -m mode (auto for $zip2$/$pkzip2$)")
    h.add_argument("--json", dest="json_hash", action="store_true", help="include the hash in the output")
    h.set_defaults(fn=cmd_hash)

    w = sub.add_parser("wordlists", help="list the installed wordlists")
    w.set_defaults(fn=cmd_wordlists)

    a = p.parse_args()
    try:
        a.fn(a)
    except SystemExit:
        raise
    except Exception as ex:  # noqa: BLE001  the CLI must always emit json
        emit({"ok": False, "error": "%s: %s" % (type(ex).__name__, ex)}, ok=False)
    finally:
        be.restore_all()


if __name__ == "__main__":
    main()
