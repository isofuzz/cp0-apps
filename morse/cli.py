#!/usr/bin/env python3
"""morse headless CLI, following the cp0 JSON convention.

Reuses the UI-free engine in apps/morse/morse.py. Prints one JSON object per
run and exits non-zero on failure.

    cp0-morse state                 # mode, wpm, unit ms
    cp0-morse encode --text "sos"   # text -> dot/dash code + timeline
    cp0-morse decode                # decode the canned sample pattern
    cp0-morse selftest              # assertions on encode/decode/timing
    cp0-morse tones --file a.raw --rate 16000   # touch tones in a raw s16 mono file

CP0_HEADLESS=1 is forced; no audio is played and no microphone is opened.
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

import morse as M  # noqa: E402


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # table + encode
    ck("table: S is ...", M.MORSE["S"] == "...")
    ck("table: O is ---", M.MORSE["O"] == "---")
    ck("encode: SOS", M.encode_text("SOS") == "... --- ...")
    ck("encode: lowercases/uppercases the same", M.encode_text("sos") == M.encode_text("SOS"))
    ck("encode: words split by ' / '", M.encode_text("hi mom").count("/") == 1)
    ck("encode: drops unsupported chars", M.encode_text("a~b") == ".- -...")
    ck("encode: all-unsupported is empty", M.encode_text("~~~") == "")

    # unit timing
    ck("unit: 20 wpm is 60 ms", abs(M.unit_ms(20) - 60.0) < 1e-6)
    ck("unit: 5 wpm is 240 ms", abs(M.unit_ms(5) - 240.0) < 1e-6)

    # timeline shape: SOS has 9 tones and the right gaps
    tl = M.timeline("SOS", unit=1.0)
    ons = [d for d in tl if d > 0]
    ck("timeline: SOS has 9 tones", len(ons) == 9)
    ck("timeline: dits are 1 unit, dahs 3", set(ons) == {1, 3})
    ck("timeline: letter gaps are -3", tl.count(-3) == 2)
    ck("timeline: no word gap inside one word", -7 not in tl)
    tl2 = M.timeline("E E", unit=1.0)
    ck("timeline: a space makes a -7 word gap", -7 in tl2)

    # the core: round-trip several things through the signed-duration decoder
    for txt in ("SOS", "HELLO WORLD", "CQ DE K1ABC", "SOS HELLO"):
        u = M.unit_ms(20)
        durs = [d * u for d in M.timeline(txt, unit=1.0)]
        got = M.decode_from_durations(durs, u)
        ck("round-trip: %r" % txt, got == txt)

    # canned sample (what DECODE uses in FAKE mode)
    ck("sample: decodes to SOS HELLO",
       M.decode_from_durations(M.sample_durations(), M.unit_ms(M.DEFAULT_WPM)) == "SOS HELLO")

    # thresholds: a 1-unit tone is a dit, a 3-unit tone a dah
    u = 60.0
    ck("decode: lone dit is E", M.decode_from_durations([1 * u], u) == "E")
    ck("decode: lone dah is T", M.decode_from_durations([3 * u], u) == "T")
    ck("decode: dit+dah with intra gap is A",
       M.decode_from_durations([1 * u, -1 * u, 3 * u], u) == "A")

    # tolerant of sloppy human timing (±30%)
    u = 60.0
    sloppy = []
    for d in M.timeline("SOS", unit=1.0):
        sloppy.append(d * u * (1.25 if d > 0 else 0.8))
    ck("decode: tolerates ±25% sloppy timing",
       M.decode_from_durations(sloppy, u) == "SOS")

    # unknown code -> '?'
    ck("decode: impossible code is '?'",
       M.decode_from_durations([1 * u, -1 * u, 1 * u, -1 * u, 1 * u, -1 * u,
                                1 * u, -1 * u, 1 * u, -1 * u, 1 * u], u) == "?")

    # estimate unit from the shortest tone
    ck("estimate_unit: shortest tone ~ a dit",
       abs(M.estimate_unit([180.0, -60.0, 60.0, 60.0]) - 60.0) < 1e-6)

    # code-string decode (KEY mode path)
    ck("decode_code_string: round-trips", M.decode_code_string(M.encode_text("HI MOM")) == "HI MOM")

    # radio: synthetic CW audio at the SDR's 12 kHz, pushed through the same
    # tap -> adapt -> feed path the dongle's audio takes (needs numpy)
    try:
        rd = M.RadioDecoder(20)
        pcm = M.synth_cw(M.RADIO_SAMPLE, 20, 12000)
        for i in range(0, len(pcm), 2401):          # odd-sized chunks, like a pipe
            rd._tap(pcm[i:i + 2401])
        rd.drain()
        rd.finish()
        ck("radio: 12 kHz CW audio decodes via the mic decoder", rd.text == M.RADIO_SAMPLE)
    except ImportError:
        ck("radio: skipped (no numpy here)", True)

    # touch tones: synthetic keypad audio at the rates the app captures at
    # (mic 16 kHz; radio narrow FM 16 kHz, AM/SSB 12 kHz, broadcast FM 32 kHz)
    try:
        import numpy as np
        import dtmf as T
        every = "1234567890*#ABCD"
        for rate in (16000, 12000, 32000):
            ck("tones: all 16 keys at %d Hz" % rate, T.decode(T.synth(every, rate), rate) == every)
        ck("tones: 40 ms on / 40 ms off", T.decode(T.synth(every, 16000, 40, 40), 16000) == every)
        ck("tones: a repeated key stays separate presses",
           T.decode(T.synth("5551", 16000, 50, 45), 16000) == "5551")
        ck("tones: in noise (3 dB SNR)",
           T.decode(T.synth(every, 16000, noise=2800.0), 16000) == every)
        ck("tones: quiet (amplitude 60 of 32768)",
           T.decode(T.synth(every, 16000, amp=60.0), 16000) == every)
        ck("tones: column 6 dB louder / quieter",
           T.decode(T.synth(every, 16000, twist_db=6), 16000) == every
           and T.decode(T.synth(every, 16000, twist_db=-6), 16000) == every)
        ck("tones: 1.5% off frequency is accepted, 3.5% is not",
           T.decode(T.synth(every, 16000, freq_err=0.015), 16000) == every
           and T.decode(T.synth(every, 16000, freq_err=0.035), 16000) == "")
        ck("tones: a 20 ms blip is not a digit", T.decode(T.synth(every, 16000, 20, 80), 16000) == "")
        hiss = np.random.default_rng(2).normal(0, 3000, 16000 * 30).astype("<i2").tobytes()
        ck("tones: 30 s of noise gives no digits", T.decode(hiss, 16000) == "")
        one = np.frombuffer(T.synth("1", 16000, 500, 0, lead_ms=0), dtype="<i2")[:8000]
        lone = (one * 0 + 4000 * np.sin(2 * np.pi * 697 * np.arange(8000) / 16000.0)).astype("<i2")
        ck("tones: one tone alone is not a digit", T.decode(lone.tobytes(), 16000) == "")
        # the app's path: radio tap -> queue -> feed, odd chunk sizes, sequences
        rt = T.RadioTones()
        rt.in_rate = 16000
        pcm = T.synth("*73 5550199 ", 16000)
        for i in range(0, len(pcm), 2401):
            rt._tap(pcm[i:i + 2401])
            rt.drain()
        rt.finish()
        ck("tones: radio tap path decodes two sequences",
           [d for _, d in rt.history] == ["*73", "5550199"])
        mt = T.MicTones()
        for i in range(0, len(pcm), 320):           # the mic loop's 10 ms reads
            mt.feed(pcm[i:i + 320])
        mt.finish()
        ck("tones: mic path decodes", [d for _, d in mt.history] == ["*73", "5550199"])
    except ImportError:
        ck("tones: skipped (no numpy here)", True)

    ck("headless: mode is sample", M.mode() == "sample")
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-morse")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("state")
    pe = sub.add_parser("encode")
    pe.add_argument("--text", default="SOS")
    sub.add_parser("decode")
    sub.add_parser("selftest")
    pt = sub.add_parser("tones")
    pt.add_argument("--file", required=True, help="raw s16 little-endian mono audio")
    pt.add_argument("--rate", type=int, default=16000)
    a = p.parse_args()
    cmd = a.cmd or "state"
    try:
        if cmd == "state":
            w = M.setting_wpm()
            d = {"ok": True, "mode": M.mode(), "wpm": w, "unit_ms": M.unit_ms(w)}
        elif cmd == "encode":
            w = M.setting_wpm()
            d = {"ok": True, "text": a.text.upper(), "code": M.encode_text(a.text),
                 "wpm": w, "units": M.timeline(a.text, unit=1.0)}
        elif cmd == "decode":
            w = M.setting_wpm()
            durs = M.sample_durations(w)
            d = {"ok": True, "mode": M.mode(), "sample": M.SAMPLE_TEXT,
                 "decoded": M.decode_from_durations(durs, M.unit_ms(w))}
        elif cmd == "selftest":
            d = _selftest()
        elif cmd == "tones":
            import dtmf as T
            with open(a.file, "rb") as f:
                pcm = f.read()
            d = {"ok": True, "rate": a.rate, "seconds": round(len(pcm) / 2.0 / a.rate, 2),
                 "digits": T.decode(pcm, a.rate)}
        else:
            d = {"ok": False, "error": "unknown command"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
