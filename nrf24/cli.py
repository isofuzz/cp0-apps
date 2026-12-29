#!/usr/bin/env python3
"""jacker headless CLI, following the cp0 JSON convention (see tools.md).

Reuses apps/jacker/nrf.py (make_radio -> NrfRadio / FakeNrf) with no GUI. Prints
one JSON object and exits non-zero on failure.

    cp0-nrf24 scan                     # 2.4GHz channel RPD activity sweep (passive)
    cp0-nrf24 probe                    # radio liveness + the active pin map
    cp0-nrf24 sniff  --yes [--seconds S]           # promiscuous dongle discovery
    cp0-nrf24 inject --yes --addr A --channel C [--vendor V] [--payload P]

scan and probe are passive and safe. sniff and inject reach out to nearby
2.4GHz dongles, so they require --yes and are for your own gear on an isolated
bench only.

CP0_HEADLESS=1 is forced (no framebuffer), so the radio uses FakeNrf. To drive
the real nRF24 cap on the device, run with CP0_HEADLESS=0.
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

import nrf  # noqa: E402


def _out(obj):
    print(json.dumps(obj))
    sys.exit(0 if obj.get("ok") else 1)


def _need_yes(a):
    if not a.yes:
        _out({"ok": False, "error": "refused: this transmits/disrupts 2.4GHz. "
              "own gear on an isolated bench only. re-run with --yes."})


def cmd_scan(_a):
    r = nrf.make_radio()
    r.open()
    try:
        if not r.ok:
            _out({"ok": False, "error": r.error or "radio not ready"})
        acts = r.scan_channels()
        chans = [{"ch": i, "mhz": nrf.ch_to_mhz(i), "activity": round(v, 3)}
                 for i, v in enumerate(acts)]
        busy = [c["ch"] for c in chans if c["activity"] >= 0.5]
        _out({"ok": True, "channels": chans, "busy": busy})
    finally:
        r.close()


def cmd_probe(_a):
    r = nrf.make_radio()
    r.open()
    try:
        pins = [{"name": n, "value": v} for n, v in nrf.config_lines()]
        _out({"ok": bool(r.ok), "backend": type(r).__name__, "error": r.error,
              "linked": getattr(r, "linked", None), "pins": pins})
    finally:
        r.close()


def cmd_sniff(a):
    _need_yes(a)
    r = nrf.make_radio()
    r.open()
    try:
        if not r.ok:
            _out({"ok": False, "error": r.error or "radio not ready"})
        dongles = r.sniff(seconds=a.seconds)
        rows = [{"addr": d.addr_str, "channel": d.channel, "vendor": d.vendor,
                 "rssi": d.rssi, "vulnerable": d.vulnerable} for d in dongles]
        _out({"ok": True, "count": len(rows), "dongles": rows})
    finally:
        r.close()


def cmd_inject(a):
    _need_yes(a)
    addr = bytes(int(x, 16) for x in a.addr.replace(":", " ").split())
    dongle = nrf.Dongle(addr, channel=a.channel, vendor=a.vendor)
    payload = nrf.PAYLOADS.get(a.payload, a.payload)
    r = nrf.make_radio()
    r.open()
    try:
        if not r.ok:
            _out({"ok": False, "error": r.error or "radio not ready"})
        ok, frames = r.inject(dongle, payload)
        _out({"ok": bool(ok), "frames": frames, "addr": dongle.addr_str,
              "channel": dongle.channel, "vendor": dongle.vendor})
    finally:
        r.close()


def main():
    p = argparse.ArgumentParser(prog="cp0-nrf24", description="headless 2.4GHz nRF24 (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan", help="2.4GHz channel RPD activity sweep (passive)")
    sub.add_parser("probe", help="radio liveness + pin map")
    sp = sub.add_parser("sniff", help="promiscuous dongle discovery (--yes)")
    sp.add_argument("--yes", action="store_true")
    sp.add_argument("--seconds", type=float, default=4.0)
    ip = sub.add_parser("inject", help="keystroke injection into a dongle (--yes)")
    ip.add_argument("--yes", action="store_true")
    ip.add_argument("--addr", required=True, help="5-byte ESB address, e.g. E2:4C:A1:07:33")
    ip.add_argument("--channel", type=int, default=0)
    ip.add_argument("--vendor", default="unknown")
    ip.add_argument("--payload", default="test (types 'hi')",
                    help="a PAYLOADS key or a literal string")
    a = p.parse_args()
    try:
        {"scan": cmd_scan, "probe": cmd_probe, "sniff": cmd_sniff,
         "inject": cmd_inject}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
