#!/usr/bin/env python3
"""handshake headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/handshake/handshake.py (scan, capture, crack).
handshake.py is imported, never modified, and the GUI (main.py) is not run.
Prints one JSON object per run and exits non-zero on failure.

    cp0-handshake state      # mode (real|sample), adapters, tool availability
    cp0-handshake networks   # nearby networks: [{ssid,bssid,chan,sig,clients}]
    cp0-handshake capture    # a full capture run, end to end
    cp0-handshake crack      # a full crack run against the sample capture
    cp0-handshake selftest   # headless assertions on the flow, parsing and samples

CP0_HEADLESS=1 is forced (no framebuffer) and CP0_REAL is deliberately never
set here, so every subcommand, including capture and crack, always serves the
sample data. This CLI never transmits, deauths, or runs hashcat for real; it
only exercises the same code paths the device would use with a radio and
tools present. Only ever capture or crack handshakes on networks you own.
"""
import argparse
import importlib
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import handshake as H  # noqa: E402


def _run_capture():
    nets = H.scan_networks()
    ap = nets[0]
    cap = H.Capture(None, ap, deauth=False)
    end_t = __import__("time").time() + 5
    while not cap.got and __import__("time").time() < end_t:
        cap.poll()
        __import__("time").sleep(0.1)
    return cap


def _run_crack(cap):
    cr = H.Crack(cap.hc_path or "")
    end_t = __import__("time").time() + 5
    while not cr.done and __import__("time").time() < end_t:
        __import__("time").sleep(0.1)
    return cr


def cmd_state(_a):
    ads = H.adapters()
    mon = H.monitor_adapter(ads)
    d = {"ok": True, "mode": H.mode(), "adapters": ads,
         "monitor_adapter": mon["ifname"] if mon else None,
         "tools": {"hcxdumptool": H.have("hcxdumptool"),
                   "hcxpcapngtool": H.have("hcxpcapngtool"),
                   "hashcat": H.have("hashcat")},
         "wordlist": H.WORDLIST}
    return d


def cmd_networks(_a):
    nets = H.scan_networks()
    return {"ok": True, "mode": H.mode(), "count": len(nets), "networks": nets}


def cmd_capture(_a):
    cap = _run_capture()
    return {"ok": cap.error is None, "mode": H.mode(), "error": cap.error,
            "got": cap.got, "kind": cap.kind,
            "out_path": os.path.basename(cap.out_path) if cap.out_path else None,
            "hc_path": os.path.basename(cap.hc_path) if cap.hc_path else None}


def cmd_crack(_a):
    cap = _run_capture()
    if not cap.got:
        return {"ok": False, "error": "no sample capture to crack"}
    cr = _run_crack(cap)
    return {"ok": cr.error is None, "mode": H.mode(), "error": cr.error,
            "done": cr.done, "found": cr.found, "pct": cr.pct,
            "wordlist": os.path.basename(cr.wordlist)}


# ---------------------------------------------------------------- selftest
def _selftest():
    """Headless assertions: the screen-flow model, the FAKE network/capture/
    crack shapes, and the filename helpers. No transmitting, ever."""
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # --- screen-flow model: the states main.py walks
    ck("flow: idle+start->networks", H.next_screen("idle", "start") == "networks")
    ck("flow: networks+pick->confirm", H.next_screen("networks", "pick") == "confirm")
    ck("flow: confirm+go->capturing", H.next_screen("confirm", "go") == "capturing")
    ck("flow: capturing+crack->crack", H.next_screen("capturing", "crack") == "crack")
    ck("flow: crack+back->capturing", H.next_screen("crack", "back") == "capturing")
    ck("flow: networks+back->idle", H.next_screen("networks", "back") == "idle")
    ck("flow: unknown pair unchanged", H.next_screen("networks", "nope") == "networks")

    # --- filenames: deterministic, safe, collision-free per bssid
    ap = {"ssid": "home wifi!!", "bssid": "a1:b2:c3:d4:e5:01"}
    p = H.out_path(ap)
    ck("out_path: ends .pcapng", p.endswith(".pcapng"))
    ck("out_path: bssid colons stripped", "a1b2c3d4e501" in p)
    ck("out_path: ssid sanitised", "!" not in p)

    # --- force the sample path, reload so FAKE re-evaluates
    os.environ["CP0_FAKE"] = "1"
    importlib.reload(H)

    nets = H.scan_networks()
    ck("fake: 3-6 networks", 3 <= len(nets) <= 6)
    ck("fake: network shape", all({"ssid", "bssid", "chan", "sig", "clients"} <= set(n) for n in nets))
    ck("fake: mode is sample", H.mode() == "sample")

    # --- capture: a network with clients yields a handshake, a lone AP a pmkid
    with_clients = next(n for n in nets if n.get("clients"))
    without = next(n for n in nets if not n.get("clients"))
    cap1 = H.Capture(None, with_clients, deauth=False)
    for _ in range(40):
        if cap1.got:
            break
        cap1.poll()
        __import__("time").sleep(0.1)
    ck("capture: got a handshake for a network with clients", cap1.got and cap1.kind == "handshake")
    ck("capture: log captured the hcxdumptool line", any("hcxdumptool" in ln for ln in cap1.log))
    ck("capture: no deauth flag when deauth=False",
       any("disable_deauthentication" in ln for ln in cap1.log))

    cap2 = H.Capture(None, without, deauth=True)
    for _ in range(40):
        if cap2.got:
            break
        cap2.poll()
        __import__("time").sleep(0.1)
    ck("capture: got a pmkid for a clientless network", cap2.got and cap2.kind == "pmkid")
    ck("capture: deauth opted in leaves the flag off",
       not any("disable_deauthentication" in ln for ln in cap2.log))
    ck("capture: wrote an hc path", bool(cap1.hc_path) and os.path.exists(cap1.hc_path))

    # --- crack: hashcat against the sample hash finds the sample password
    cr = H.Crack(cap1.hc_path)
    for _ in range(60):
        if cr.done:
            break
        __import__("time").sleep(0.1)
    ck("crack: finished", cr.done)
    ck("crack: found the sample password", cr.found == H.FAKE_CRACKED)
    ck("crack: pct reached 100", cr.pct == 100.0)
    ck("crack: log has a hashcat line", any("hashcat" in ln for ln in cr.log))

    # --- adapters: shape comes straight from the shared SDK driver
    ads = H.adapters()
    ck("adapters: non-empty", bool(ads))
    ck("adapters: shape", all("ifname" in a and "capable" in a for a in ads))

    for f in (cap1.out_path, cap1.hc_path, cap2.out_path, cap2.hc_path):
        if f:
            try:
                os.remove(f)
            except OSError:
                pass
    os.environ.pop("CP0_FAKE", None)
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-handshake", description="Wi-Fi handshake capture + crack (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sub.add_parser("networks")
    sub.add_parser("capture")
    sub.add_parser("crack")
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            d = cmd_state(a)
        elif a.cmd == "networks":
            d = cmd_networks(a)
        elif a.cmd == "capture":
            d = cmd_capture(a)
        elif a.cmd == "crack":
            d = cmd_crack(a)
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
