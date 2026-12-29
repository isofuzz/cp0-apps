#!/usr/bin/env python3
"""subghz headless CLI, following the cp0 JSON convention
(see apps/agents/skills/cardputer/tools.md).

Reuses apps/subghz/radio.py (make_radio -> Cc1101Raw / FakeSubGhz) without the
GUI. Prints one JSON object and exits non-zero on failure.

    cp0-signals info                     # radio backend + the ISM presets it scans
    cp0-signals scan                     # RSSI across the ISM bands (passive)
    cp0-signals capture <freq> [--seconds S]   # listen for an OOK burst (RX only)
    cp0-signals list                     # saved captures (name, freq, pulses) you can replay
    cp0-signals analyze <name>           # timing / OOK structure of a saved burst (no radio)
    cp0-signals replay <name> --yes [--freq F]  # TRANSMIT a saved burst back out (own gear only)

freq is a preset code (315 / 433 / 868 / 915) or a frequency in kHz (e.g. 433920).

CP0_HEADLESS=1 is forced (no framebuffer), so the radio uses FakeSubGhz. To
drive the real CC1101 cap on the device, run with CP0_HEADLESS=0 and free the
SPI bus first (`sudo systemctl stop meshtasticd`). info/scan/capture/list/analyze
only receive or read saved data; `replay` TRANSMITS and so needs --yes. Rolling-code
remotes change every press and will not replay -- static-code remotes you own only.
"""
import argparse
import glob
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import radio  # noqa: E402

DATA_DIR = os.path.join(_HERE, "data")


def _out(obj):
    print(json.dumps(obj))
    sys.exit(0 if obj.get("ok") else 1)


def _saved():
    """Saved captures on disk as {name: Capture}, loaded exactly the way the GUI's
    Signals store does (radio.Capture.from_dict on data/<name>.json). Clean reuse
    of the shared serialization; no GUI import."""
    out = {}
    if os.path.isdir(DATA_DIR):
        for p in sorted(glob.glob(os.path.join(DATA_DIR, "*.json"))):
            try:
                with open(p) as fh:
                    out[os.path.basename(p)[:-5]] = radio.Capture.from_dict(json.load(fh))
            except (OSError, ValueError, KeyError):
                pass
    return out


def _resolve_freq(s):
    for code, khz in radio.ISM_PRESETS:
        if s == code:
            return khz
    return int(s)


def cmd_info(_a):
    r = radio.make_radio()
    r.open()
    try:
        presets = [{"code": c, "freq_khz": k, "label": radio.preset_label(k)}
                   for c, k in radio.ISM_PRESETS]
        _out({"ok": bool(r.ok), "backend": type(r).__name__, "error": r.error,
              "presets": presets})
    finally:
        r.close()


def cmd_scan(_a):
    r = radio.make_radio()
    r.open()
    try:
        if not r.ok:
            _out({"ok": False, "error": r.error or "radio not ready"})
        rssi = r.scan(radio.ISM_PRESETS)
        bands = [{"code": c, "freq_khz": k, "rssi_dbm": rssi.get(k)}
                 for c, k in radio.ISM_PRESETS]
        _out({"ok": True, "bands": bands})
    finally:
        r.close()


def cmd_capture(a):
    freq = _resolve_freq(a.freq)
    r = radio.make_radio()
    r.open()
    try:
        if not r.ok:
            _out({"ok": False, "error": r.error or "radio not ready"})
        cap = r.capture(freq, timeout_s=a.seconds)
    finally:
        r.close()
    if cap is None:
        _out({"ok": True, "captured": False, "freq_khz": freq})
    _out({"ok": True, "captured": True, "freq_khz": cap.freq_khz, "preset": cap.preset,
          "pulses": cap.pulses, "total_us": cap.total_us,
          "shortest_us": cap.shortest_us, "longest_us": cap.longest_us,
          "durations": cap.durations})


def cmd_list(_a):
    saved = _saved()
    items = [{"name": n, "freq_khz": c.freq_khz, "preset": c.preset,
              "pulses": c.pulses, "total_us": c.total_us} for n, c in saved.items()]
    _out({"ok": True, "saved": items, "data_dir": DATA_DIR,
          "note": ("analyze one with `cp0-tool signals analyze <name>`; replay (own gear) with "
                   "`cp0-tool signals replay <name> --yes`" if items else
                   "no saved captures yet: capture one in the signals app, then it lists here")})


def cmd_analyze(a):
    cap = _saved().get(a.name)
    if cap is None:
        _out({"ok": False, "error": "no saved capture '%s' (see: cp0-tool signals list)" % a.name})
    durs = cap.durations
    # 2-level OOK split at the midpoint between the shortest and longest edge
    mid = (cap.shortest_us + cap.longest_us) / 2 if durs else 0
    allabs = [abs(d) for d in durs]

    def _avg(xs):
        return round(sum(xs) / len(xs)) if xs else None
    short = _avg([x for x in allabs if x <= mid])
    long = _avg([x for x in allabs if x > mid])
    marks = [d for d in durs if d > 0]
    # a naive OOK symbol read: long mark = 1, short mark = 0 (timing only)
    symbols = "".join("1" if d > mid else "0" for d in marks)
    _out({"ok": True, "name": a.name, "freq_khz": cap.freq_khz, "preset": cap.preset,
          "pulses": cap.pulses, "total_us": cap.total_us,
          "shortest_us": cap.shortest_us, "longest_us": cap.longest_us,
          "mark_count": len(marks), "gap_count": len([d for d in durs if d < 0]),
          "symbol_us": {"short": short, "long": long}, "ook_marks": symbols[:64],
          "note": ("timing/OOK structure only (CC1101 raw). For a named device/protocol "
                   "decode use the SDR app's decode (rtl_433) with an RTL-SDR dongle. "
                   "Rolling-code remotes change every press and won't replay.")})


def cmd_replay(a):
    if not a.yes:
        _out({"ok": False, "error": "refused: replay TRANSMITS on sub-GHz. Only replay a signal "
              "from a remote you OWN (rolling codes won't work); then re-run with --yes."})
    cap = _saved().get(a.name)
    if cap is None:
        _out({"ok": False, "error": "no saved capture '%s' (see: cp0-tool signals list)" % a.name})
    freq = _resolve_freq(a.freq) if a.freq else cap.freq_khz
    r = radio.make_radio()
    r.open()
    try:
        if not r.ok:
            _out({"ok": False, "error": r.error or "radio not ready",
                  "note": "plug the CC1101 cap, free the SPI bus "
                          "(sudo systemctl stop meshtasticd), run on the device (CP0_HEADLESS=0)"})
        r.transmit(freq, cap.durations)
    finally:
        r.close()
    _out({"ok": True, "transmitted": True, "name": a.name, "freq_khz": freq,
          "pulses": cap.pulses, "backend": type(r).__name__,
          "note": "sent the saved OOK burst once on the CC1101 (own gear only)"})


def cmd_selftest(_a):
    """Headless assertions on the preset mapping, the Capture value object, freq
    resolution and the fake RX backend (the parts the GUI and replay rely on)."""
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # --- presets: label + code (known bands vs a raw kHz fallback)
    ck("preset label", radio.preset_label(433920) == "433.92 MHz")
    ck("preset code known", radio.preset_code(433920) == "433" and radio.preset_code(315000) == "315")
    ck("preset code fallback", radio.preset_code(900000) == "900")
    ck("resolve preset code", _resolve_freq("433") == 433920)
    ck("resolve raw khz", _resolve_freq("433920") == 433920)

    # --- Capture value object: pulse math + dict round-trip
    cap = radio.Capture(433920, [380, -1180, 1180, -380], "OOK")
    ck("pulse count", cap.pulses == 4)
    ck("total_us", cap.total_us == 3120)
    ck("shortest_us", cap.shortest_us == 380)
    ck("longest_us", cap.longest_us == 1180)
    rt = radio.Capture.from_dict(cap.to_dict(name="door"))
    ck("dict round-trip", rt.freq_khz == 433920 and rt.durations == cap.durations and rt.preset == "OOK")
    ck("to_dict carries name", radio.Capture(315000, []).to_dict(name="x")["name"] == "x")
    ck("empty capture degrades", radio.Capture(433920, []).shortest_us == 0)

    # --- fake RX backend: scan ranks 433.92 strongest, capture yields a burst
    r = radio.make_radio()
    r.open()
    try:
        ck("fake radio ready", r.ok)
        rssi = r.scan(radio.ISM_PRESETS)
        ck("scan covers all bands", set(rssi) == {k for _c, k in radio.ISM_PRESETS})
        ck("433.92 strongest", max(rssi, key=rssi.get) == 433920)
        got = r.capture(433920, timeout_s=1.0)
        ck("capture yields pulses", got is not None and got.pulses > 0)
    finally:
        r.close()

    passed = sum(1 for c in checks if c["ok"])
    _out({"ok": passed == len(checks), "passed": passed,
          "total": len(checks), "checks": checks})


def main():
    p = argparse.ArgumentParser(prog="cp0-signals", description="headless sub-GHz CC1101 (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info", help="radio backend + ISM presets")
    sub.add_parser("scan", help="RSSI across the ISM bands (passive)")
    sub.add_parser("selftest", help="headless assertions (fake radio)")
    cp = sub.add_parser("capture", help="listen for an OOK burst (RX only)")
    cp.add_argument("freq", help="preset code (315/433/868/915) or kHz (e.g. 433920)")
    cp.add_argument("--seconds", type=float, default=4.0, help="listen window (default 4s)")
    sub.add_parser("list", help="saved captures you can analyze or replay")
    ap = sub.add_parser("analyze", help="timing / OOK structure of a saved burst (no radio)")
    ap.add_argument("name", help="a saved capture name (see: list)")
    rp = sub.add_parser("replay", help="TRANSMIT a saved burst (--yes; own gear only)")
    rp.add_argument("name", help="a saved capture name (see: list)")
    rp.add_argument("--freq", default=None, help="override freq: preset code or kHz")
    rp.add_argument("--yes", action="store_true")
    a = p.parse_args()
    try:
        {"info": cmd_info, "scan": cmd_scan, "capture": cmd_capture,
         "list": cmd_list, "analyze": cmd_analyze, "replay": cmd_replay,
         "selftest": cmd_selftest}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
