#!/usr/bin/env python3
"""catch headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/catch/catch.py (responder driver + parsing).
catch.py is imported, never modified, and the GUI (main.py) is not run. Prints
one JSON object per run and exits non-zero on failure.

    cp0-hashcatch state      # mode (real|sample), interface, whether responder is there
    cp0-hashcatch selftest   # headless assertions on parsing + the sample playback

There is no `cp0-hashcatch listen`: starting responder is an active action and this
CLI never gates it behind a confirm the way the GUI does, so it stays out.
CP0_HEADLESS=1 is forced; with CP0_REAL unset this always plays back the sample
script, never the real tool, so `state` and `selftest` are safe to run anywhere.
Only run the real app on a network you own or are allowed to test.
"""
import argparse
import json
import os
import sys
import time

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import catch as C  # noqa: E402


def _selftest():
    """Headless assertions: line parsing, the capture state machine, the
    screen-flow model, and the sample playback shape. Prints
    {ok, passed, total, checks}. Starts no real responder."""
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # --- line parsing
    p = C.parse_responder_line("[SMB] NTLMv2-SSP Client   : 192.168.1.52")
    ck("line: proto/field/value", p == ("SMB", "NTLMv2-SSP Client", "192.168.1.52"))
    ck("line: not-a-line -> None", C.parse_responder_line("hello there") is None)

    # --- hash-type label from the field name
    ck("hashtype: v2", C.hashtype_from_field("NTLMv2-SSP Hash") == "NetNTLMv2")
    ck("hashtype: v1", C.hashtype_from_field("NTLMv1-SSP Hash") == "NetNTLMv1")
    ck("hashtype: unknown field", C.hashtype_from_field("Something else") == "hash")

    # --- poisoned-answer line
    poison = C.parse_poison("[*] [LLMNR] Poisoned answer sent to 192.168.1.52 for name fileserver")
    ck("poison: parsed", poison == {"ip": "192.168.1.52", "name": "fileserver"})
    ck("poison: detector", C.is_poison_line("[*] [LLMNR] Poisoned answer sent to 1.2.3.4 for name x"))
    ck("poison: non-poison line", not C.is_poison_line("[SMB] NTLMv2-SSP Client   : 1.2.3.4"))

    # --- feed_line across the three lines of one capture (the stateful parse)
    pending = {}
    r1 = C.feed_line(pending, "[SMB] NTLMv2-SSP Client   : 192.168.1.52")
    r2 = C.feed_line(pending, "[SMB] NTLMv2-SSP Username : CORP\\jsmith")
    r3 = C.feed_line(pending, "[SMB] NTLMv2-SSP Hash     : jsmith::CORP:aaaa:bbbb:cccc")
    ck("feed_line: client/username -> no capture yet", r1 is None and r2 is None)
    ck("feed_line: hash line completes it", r3 is not None)
    ck("feed_line: account parsed", r3 and r3.get("account") == "jsmith")
    ck("feed_line: domain parsed", r3 and r3.get("domain") == "CORP")
    ck("feed_line: hash type set", r3 and r3.get("hashtype") == "NetNTLMv2")
    ck("feed_line: never carries the hash text itself", r3 is not None and
       all(v != "jsmith::CORP:aaaa:bbbb:cccc" for v in r3.values()))
    ck("feed_line: pending cleared after completion", "SMB" not in pending)

    # --- a username with no domain still gets an account
    pending2 = {}
    C.feed_line(pending2, "[HTTP] NTLM Hash Client   : 10.0.0.5")
    C.feed_line(pending2, "[HTTP] NTLM Hash Username : guest")
    r4 = C.feed_line(pending2, "[HTTP] NTLM Hash          : guest::WORKGROUP:aaaa:bbbb:cccc")
    ck("feed_line: bare username (no backslash)", r4 and r4.get("account") == "guest")

    # --- a Hash line with no prior Client is ignored, not a crash
    ck("feed_line: orphan hash line -> None", C.feed_line({}, "[SMB] NTLMv2-SSP Hash : x::y:z") is None)

    # --- screen-flow model: the states main.py walks
    ck("flow: idle+start->confirm", C.next_screen("idle", "start") == "confirm")
    ck("flow: confirm+confirm->listening", C.next_screen("confirm", "confirm") == "listening")
    ck("flow: confirm+cancel->idle", C.next_screen("confirm", "cancel") == "idle")
    ck("flow: listening+open->detail", C.next_screen("listening", "open") == "detail")
    ck("flow: detail+back->listening", C.next_screen("detail", "back") == "listening")
    ck("flow: listening+stop->idle", C.next_screen("listening", "stop") == "idle")
    ck("flow: unknown pair -> unchanged", C.next_screen("listening", "nope") == "listening")

    # --- the sample playback drives the Listener the same way the real thing would
    os.environ["CP0_FAKE"] = "1"
    import importlib
    importlib.reload(C)
    L = C.Listener()
    L.start("wlan0")
    t0 = time.time()
    while time.time() - t0 < 6.0 and len(L.status()["captures"]) < 2:
        time.sleep(0.2)
    st = L.status()
    L.stop()
    ck("sample: at least one capture", len(st["captures"]) >= 1)
    ck("sample: capture shape", all({"proto", "ip", "account", "hashtype"} <= set(c)
       for c in st["captures"]))
    ck("sample: at least one poisoned answer counted", st["answers"] >= 1)
    ck("sample: raw output captured", bool(st["raw"]))
    ck("sample: log file written", st["log_path"] and os.path.exists(st["log_path"]))
    ck("sample: mode is sample", C.mode() == "sample")
    try:
        if st["log_path"]:
            os.remove(st["log_path"])
    except OSError:
        pass
    os.environ.pop("CP0_FAKE", None)

    # --- crack hint: plain, points at the log, never prints the hash
    hint = "\n".join(C.crack_hint({"hashtype": "NetNTLMv2"}, "/tmp/responder-wlan0.log"))
    ck("crack hint: names hashcat mode", "5600" in hint)
    ck("crack hint: names the log file", "responder-wlan0.log" in hint)

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-hashcatch", description="LLMNR/NBT-NS/mDNS hash capture (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            d = {"ok": True, "mode": C.mode(), "iface": C.iface(),
                 "responder_installed": C.have("responder")}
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
