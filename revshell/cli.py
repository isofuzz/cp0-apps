#!/usr/bin/env python3
"""shell headless CLI (cp0 JSON convention).

    cp0-revshell state                 # mode, default LHOST/LPORT
    cp0-revshell payloads [host port]   # the reverse-shell one-liners (dry, built only)
    cp0-revshell selftest               # payload build + sample-session assertions

Forces CP0_HEADLESS=1 and CP0_FAKE=1 so it never binds a port or runs a
listener. Prints one JSON object and exits non-zero on failure.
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

import shell as S  # noqa: E402


def cmd_state():
    return {"ok": True, "mode": S.mode(), "lhost": S.local_ip(),
            "lport": S.DEFAULT_PORT}


def cmd_payloads():
    host = sys.argv[2] if len(sys.argv) > 2 else S.local_ip()
    port = sys.argv[3] if len(sys.argv) > 3 else S.DEFAULT_PORT
    return {"ok": True, "lhost": host, "lport": port,
            "payloads": [{"name": n, "command": c} for n, c in S.payloads(host, port)]}


def cmd_selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    pl = S.payloads("10.1.2.3", 1337)
    ck("payloads built", len(pl) >= 5)
    for name, cmd in pl:
        ck("%s: host filled" % name, "10.1.2.3" in cmd)
        ck("%s: port filled" % name, "1337" in cmd)
        ck("%s: no leftover placeholder" % name,
           "{lhost}" not in cmd and "{lport}" not in cmd)

    lis = S.Listener(1337)
    lis.start()
    ck("sample: no real socket", lis._sock is None)
    ck("sample: shows connected", lis.connected)
    before = len(lis.lines())
    lis.send("id")
    after = lis.lines()
    ck("sample: command echoed", any(l == "$ id" for l in after))
    ck("sample: reply returned", len(after) > before + 1)
    lis.stop()
    ck("mode is sample", S.mode() == "sample")

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "state"
    fn = {"state": cmd_state, "payloads": cmd_payloads,
          "selftest": cmd_selftest}.get(cmd)
    if fn is None:
        print(json.dumps({"ok": False, "error": "unknown command: %s" % cmd}))
        return 2
    out = fn()
    print(json.dumps(out))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
