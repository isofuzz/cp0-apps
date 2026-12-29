#!/usr/bin/env python3
"""implant headless CLI (cp0 JSON convention).

    cp0-tunnel state      # mode, whether a target is configured, ports, ssh binary
    cp0-tunnel argv       # the reverse-tunnel command shape (sample target, key hidden)
    cp0-tunnel selftest   # argv-build, tunnel and recon assertions, all in sample mode

Forces CP0_HEADLESS=1 and CP0_FAKE=1 so it never opens a tunnel, runs ssh, or
scans. It never prints a configured target host or any secret. Prints one JSON
object and exits non-zero on failure.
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

import implant as I  # noqa: E402

_SAMPLE_CFG = {"target": "user@host", "ssh_port": "22", "remote_port": "2222",
               "local_port": "22", "key": None}


def cmd_state():
    cfg = I.config()
    base = I.ssh_argv(_SAMPLE_CFG)[0]
    return {"ok": True, "mode": I.mode(), "configured": I.configured(cfg),
            "ssh": base, "ports": {"ssh": cfg["ssh_port"],
                                   "remote": cfg["remote_port"],
                                   "local": cfg["local_port"]}}


def cmd_argv():
    # A readable shape with a placeholder target; never the real one, never a key.
    return {"ok": True, "argv": I.ssh_argv(_SAMPLE_CFG),
            "reach": I.reach_hint(_SAMPLE_CFG)}


def cmd_selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # config shape
    cfg = I.config()
    for key in ("target", "ssh_port", "remote_port", "local_port", "key"):
        ck("config: has %s" % key, key in cfg)
    ck("config: no target by default", not I.configured(cfg))
    ck("configured: true with a target",
       I.configured({"target": "me@box"}))

    # argv shape and injection safety (target is one argv element, never shelled)
    argv = I.ssh_argv(_SAMPLE_CFG)
    ck("argv: is a list", isinstance(argv, list) and len(argv) > 3)
    ck("argv: non-interactive (-N)", "-N" in argv)
    ck("argv: reverse forward present",
       "2222:localhost:22" in argv and argv[argv.index("-R") + 1] == "2222:localhost:22")
    ck("argv: uses ssh port", argv[argv.index("-p") + 1] == "22")
    ck("argv: target is the last element", argv[-1] == "user@host")
    nasty = "me@host; rm -rf / #"
    an = I.ssh_argv(dict(_SAMPLE_CFG, target=nasty))
    ck("argv: nasty target stays one element", an[-1] == nasty and an.count(nasty) == 1)
    withkey = I.ssh_argv(dict(_SAMPLE_CFG, key="~/k"))
    ck("argv: key adds -i", "-i" in withkey)
    ck("reach: names the remote port", "2222" in I.reach_hint(_SAMPLE_CFG))

    # tunnel in sample mode: no target errors, a target comes up, no real process
    t0 = I.Tunnel({"target": None})
    t0.start()
    ck("tunnel: unset target errors", t0.state == "error" and t0._proc is None)
    t1 = I.Tunnel(_SAMPLE_CFG)
    t1.start()
    ck("tunnel: sample comes up", t1.state == "up")
    ck("tunnel: no real process", t1._proc is None)
    ck("tunnel: log mentions the target", any("user@host" in ln for ln in t1.log()))
    t1.stop()
    ck("tunnel: stop returns to idle", t1.state == "idle")

    # recon in sample mode: output, nothing saved, nothing scanned
    text, path = I.recon_sweep()
    ck("recon: sample output", bool(text) and "arp-scan" in text)
    ck("recon: nothing saved in sample", path is None)

    ck("mode is sample", I.mode() == "sample")

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "state"
    fn = {"state": cmd_state, "argv": cmd_argv, "selftest": cmd_selftest}.get(cmd)
    if fn is None:
        print(json.dumps({"ok": False, "error": "unknown command: %s" % cmd}))
        return 2
    out = fn()
    print(json.dumps(out))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
