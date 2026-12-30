#!/usr/bin/env python3
"""kali headless CLI, following the cp0 JSON convention.

    cp0-kali state      # the catalogue and which tool binaries are on PATH
    cp0-kali selftest   # catalogue + command-build + sample-mode assertions

Forces CP0_HEADLESS=1 and CP0_FAKE=1 so nothing runs: run_tool always returns a
sample, never a real tool. Prints one JSON object and exits non-zero on failure.
"""
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")
os.environ["CP0_FAKE"] = "1"

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import kali as K  # noqa: E402


def cmd_state():
    cats = []
    for grp in K.categories():
        cats.append({
            "cat": grp["cat"],
            "about": grp["about"],
            "tools": [{"id": t["id"], "name": t["name"],
                       "present": K.present(t), "ref": bool(t.get("ref"))}
                      for t in grp["tools"]],
        })
    return {"ok": True, "mode": K.mode(), "categories": cats}


def cmd_selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    cats = K.categories()
    ck("has categories", len(cats) >= 1)

    ids = []
    for _, t in K.all_tools():
        ids.append(t["id"])
        for key in ("id", "name", "blurb", "explain", "cmd"):
            ck("%s: has %s" % (t["id"], key), key in t and t[key] != "")
        ck("%s: cmd is a list" % t["id"], isinstance(t["cmd"], list) and t["cmd"])
        if not t.get("ref"):
            ck("%s: sample present" % t["id"], bool(t.get("sample")))
    ck("ids unique", len(ids) == len(set(ids)))

    # command building is injection-safe: a nasty value stays one argv element
    nasty = "; rm -rf / #"
    sample_tool = None
    for _, t in K.all_tools():
        if "{arg}" in t["cmd"]:
            sample_tool = t
            break
    if sample_tool:
        argv = K.build_argv(sample_tool, nasty)
        ck("build: no token splitting", len(argv) == len(sample_tool["cmd"]))
        ck("build: nasty value is one element", nasty in argv)
        ck("build: nothing shelled (no '&&' token)",
           all("&&" not in x for x in argv))

    # user-installed tools run as the user by full path, system ones through sudo
    which, access = K.shutil.which, K.os.access
    K.shutil.which = lambda n: "/usr/bin/nmap" if n == "nmap" else None
    K.os.access = lambda p, m: p == os.path.join(K.USER_BIN, "naabu")
    ck("run: ~/.local/bin tool without sudo, even when PATH misses it",
       K.host_argv(["naabu", "-x"]) == [os.path.join(K.USER_BIN, "naabu"), "-x"])
    ck("run: system tool through sudo", K.host_argv(["nmap", "h"]) == ["sudo", "-n", "nmap", "h"])
    ck("run: missing tool in the kali container", K.host_argv(["zz"]) == K.KALI_PREFIX + ["zz"])
    K.shutil.which, K.os.access = which, access
    for name, ok in (("example.com", True), ("nas.home.arpa", False), ("192.168.1.1", False)):
        try:
            K._public_domain(name)
            ck("subfinder: %s allowed" % name, ok)
        except ValueError:
            ck("subfinder: %s refused" % name, not ok)

    # sample mode never runs a real tool
    for _, t in K.all_tools():
        out = K.run_tool(t, (t.get("arg") or {}).get("prefill", "x"))
        if t.get("ref"):
            ck("%s: ref returns the example command" % t["id"],
               out == K.example_command(t, (t.get("arg") or {}).get("prefill")))
        else:
            ck("%s: sample output returned" % t["id"], bool(out))
    ck("mode is sample", K.mode() == "sample")

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "state"
    fn = {"state": cmd_state, "selftest": cmd_selftest}.get(cmd)
    if fn is None:
        print(json.dumps({"ok": False, "error": "unknown command: %s" % cmd}))
        return 2
    out = fn()
    print(json.dumps(out))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
