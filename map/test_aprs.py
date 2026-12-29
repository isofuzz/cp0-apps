#!/usr/bin/env python3
"""Checks for aprs.py. No dongle, no sound device.

    python3 test_aprs.py                 parser + station-store checks
    python3 test_aprs.py synth out.raw   the FRAMES below as 1200 baud AFSK audio
                                         (s16le mono 22050 Hz, i.e. what rtl_fm sends)
    python3 test_aprs.py chain out.txt   check multimon-ng's output for that audio:
        multimon-ng -q -a AFSK1200 -A -t raw out.raw > out.txt

The packets are the examples of the APRS Protocol Reference 1.0.1 (chapters
8-12), with N0CALL as the sender. `synth` builds real AX.25 UI frames (bit
stuffing, CRC-16, NRZI, 1200/2200 Hz tones), so the `chain` check proves the
parser against the lines the real decoder prints. CAPTURED is that output,
copied from the device (multimon-ng 1.3.1, 2026-12-21).
"""
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("CP0_FAKE", "1")
import aprs  # noqa: E402

# Spec ch. 10: destination S32U6T = 33 25.64 N, message "returning", longitude
# offset 0, west; payload bytes (_f = 12 deg (+ offset) 07.74', n"O = 20 kt,
# course 251, j/ = jeep. With offset 0 that is 12 W; S32UVT (offset +100) 112 W.
MICE = '`(_fn"Oj/'
# (source, destination, [digipeaters; * = has repeated], payload)
FRAMES = [
    ("N0CALL-9", "S32U6T", ["WIDE1-1", "WIDE2-1"], MICE + ">hello"),
    ("N0CALL-1", "APRS", ["WIDE2-1"], "!4903.50N/07201.75W-Test 001234"),
    ("N0CALL-7", "APRS", [], "=/5L!!<*e7>7P[walking"),
    ("N0CALL-13", "APRS", ["N0CALL-1*", "WIDE2*"],
     "!4903.50N/07201.75W_220/004g005t077r000p000P000h50b09900wRSW"),
    ("N0CALL", "APRS", [], ">Net Control Center"),
    ("N0CALL-2", "APRS", [], ""),                                   # empty payload
    ("N0CALL-3", "S32UVT", [], "`(_\x1c\x1c\x1c\x1c>/"),            # control bytes: .00', 0 kt
    ("N0CALL-4", "APRS", [], ";LEADER   *092345z4903.50N/07201.75W>088/036"),
    ("N0CALL-5", "APRS", [], "@092345z4903.5 N/07201.7 W>ambiguous"),
    ("N0CALL-6", "APRS", [], "_10090556c220s004g005t077r000p000P000h50b09900wRSW"),
    ("N0CALL-8", "APRS", [], ":WU2Z     :Testing{003"),
]

# multimon-ng's output for `synth`, byte for byte (see the module docstring).
# Note the sixth line: a frame with an empty payload gets no line feed, so the
# next frame follows on the same line; and Mic-E bytes arrive raw (\x1c).
CAPTURED = (
    b'APRS: N0CALL-9>S32U6T,WIDE1-1,WIDE2-1:`(_fn"Oj/>hello\n'
    b'APRS: N0CALL-1>APRS,WIDE2-1:!4903.50N/07201.75W-Test 001234\n'
    b'APRS: N0CALL-7>APRS:=/5L!!<*e7>7P[walking\n'
    b'APRS: N0CALL-13>APRS,N0CALL-1*,WIDE2*:!4903.50N/07201.75W_220/004g005t077r000p000P000h50b09900wRSW\n'
    b'APRS: N0CALL>APRS:>Net Control Center\n'
    b'APRS: N0CALL-2>APRS:APRS: N0CALL-3>S32UVT:`(_\x1c\x1c\x1c\x1c>/\n'
    b'APRS: N0CALL-4>APRS:;LEADER   *092345z4903.50N/07201.75W>088/036\n'
    b'APRS: N0CALL-5>APRS:@092345z4903.5 N/07201.7 W>ambiguous\n'
    b'APRS: N0CALL-6>APRS:_10090556c220s004g005t077r000p000P000h50b09900wRSW\n'
    b'APRS: N0CALL-8>APRS::WU2Z     :Testing{003\n'
)


def tnc2(src, dest, path, info):
    return "APRS: " + src + ">" + ",".join([dest] + path) + ":" + info


# ---------------------------------------------------------------- AFSK synth
def _addr(call, last):
    h = call.endswith("*")
    name, _, ssid = call.rstrip("*").partition("-")
    b = bytes((ord(c) << 1) for c in name.ljust(6))
    return b + bytes([0x60 | (int(ssid or 0) << 1) | (0x80 if h else 0) | (1 if last else 0)])


def _crc(data):
    crc = 0xFFFF                                        # CRC-16-CCITT (X.25), reflected
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


def ax25(src, dest, path, info):
    calls = [dest, src] + list(path)
    body = b"".join(_addr(c, i == len(calls) - 1) for i, c in enumerate(calls))
    body += b"\x03\xf0" + info.encode("latin-1")        # UI frame, no layer 3
    return body + struct.pack("<H", _crc(body))


def _bits(frame, lead=40, tail=4):
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    out, ones = flag * lead, 0
    for byte in frame:
        for i in range(8):                              # least significant bit first
            bit = (byte >> i) & 1
            out.append(bit)
            ones = ones + 1 if bit else 0
            if ones == 5:                               # bit stuffing
                out.append(0)
                ones = 0
    return out + flag * tail


def afsk(frames, rate=22050, baud=1200, gap=0.4):
    """s16le mono samples: NRZI (0 = change tone, 1 = keep), mark 1200 Hz,
    space 2200 Hz, continuous phase."""
    pcm, phase, t = [], 0.0, 0.0
    for fr in frames:
        pcm += [0] * int(gap * rate)
        tone, t = 1200.0, 0.0
        for bit in _bits(fr):
            if bit == 0:
                tone = 2200.0 if tone == 1200.0 else 1200.0
            t += rate / float(baud)
            while t >= 1.0:
                phase += 2.0 * math.pi * tone / rate
                pcm.append(int(12000 * math.sin(phase)))
                t -= 1.0
    pcm += [0] * int(gap * rate)
    return struct.pack("<%dh" % len(pcm), *pcm)


# ---------------------------------------------------------------- checks
FAILS = []


def ok(cond, what):
    if not cond:
        FAILS.append(what)
        print("FAIL " + what)


def near(a, b, tol=0.0002):
    return a is not None and abs(a - b) <= tol


def check_lines(lines):
    """The FRAMES, as parsed from TNC2 lines, decode to the spec's values."""
    p = [aprs.parse(ln) for ln in lines]
    by = {x["src"]: x for x in p if x}
    ok(len(by) == len(FRAMES), "every line parses (%d of %d)" % (len(by), len(FRAMES)))

    m = by.get("N0CALL-9", {})                          # Mic-E, spec ch. 10
    ok(near(m.get("lat"), 33 + 25.64 / 60) and near(m.get("lon"), -(12 + 7.74 / 60)), "mic-e position")
    ok(m.get("speed_kt") == 20 and m.get("course") == 251, "mic-e 20 kt / 251")
    ok(m.get("symbol") == "/j" and m.get("mice") == "returning", "mic-e symbol + message")
    ok(m.get("comment") == "hello" and m.get("path") == ["WIDE1-1", "WIDE2-1"], "mic-e comment + path")

    u = by.get("N0CALL-1", {})                          # uncompressed, ch. 8
    ok(near(u.get("lat"), 49 + 3.5 / 60) and near(u.get("lon"), -(72 + 1.75 / 60)), "plain position")
    ok(u.get("symbol") == "/-" and u.get("comment") == "Test 001234" and u.get("amb") == 0, "plain comment")

    c = by.get("N0CALL-7", {})                          # compressed, ch. 9
    ok(near(c.get("lat"), 49.5, 0.001) and near(c.get("lon"), -72.75, 0.001), "compressed position")
    ok(c.get("course") == 88 and abs(c.get("speed_kt", 0) - 36.2) < 0.1, "compressed 88 deg / 36.2 kt")
    ok(c.get("symbol") == "/>" and c.get("comment") == "walking", "compressed symbol + comment")

    w = by.get("N0CALL-13", {})                         # weather with position, ch. 12
    wx = w.get("wx") or {}
    ok(near(w.get("lat"), 49 + 3.5 / 60) and w.get("kind") == "weather", "weather position")
    ok(wx == {"wind_dir": 220, "wind_mph": 4, "gust_mph": 5, "temp_f": 77, "rain_1h": 0.0,
              "rain_24h": 0.0, "rain_day": 0.0, "hum": 50, "press": 990.0}, "weather fields %r" % wx)
    ok(w.get("path") == ["N0CALL-1*", "WIDE2*"], "repeated flags %r" % w.get("path"))

    s = by.get("N0CALL", {})
    ok(s.get("kind") == "status" and s.get("status") == "Net Control Center" and s.get("lat") is None,
       "status, no position")
    e = by.get("N0CALL-2", {})
    ok(e.get("kind") == "other" and e.get("lat") is None, "empty payload")

    b = by.get("N0CALL-3", {})                          # Mic-E with control bytes
    ok(near(b.get("lat"), 33 + 25.64 / 60) and near(b.get("lon"), -(112 + 7.0 / 60)), "mic-e raw bytes")
    ok(b.get("speed_kt") == 0 and b.get("symbol") == "/>", "mic-e raw bytes speed/symbol")

    o = by.get("N0CALL-4", {})                          # object, ch. 11
    ok(o.get("name") == "LEADER" and o.get("kind") == "object" and near(o.get("lat"), 49 + 3.5 / 60),
       "object name + position")
    ok(o.get("course") == 88 and o.get("speed_kt") == 36, "object course/speed")

    a = by.get("N0CALL-5", {})                          # ambiguity 1, with timestamp
    ok(a.get("amb") == 1 and near(a.get("lat"), 49 + 3.545 / 60, 0.001)
       and near(a.get("lon"), -(72 + 1.745 / 60), 0.001), "ambiguity 1")

    n = by.get("N0CALL-6", {})                          # positionless weather
    ok(n.get("lat") is None and (n.get("wx") or {}).get("temp_f") == 77
       and (n.get("wx") or {}).get("wind_dir") == 220, "positionless weather")
    t = by.get("N0CALL-8", {})
    ok(t.get("kind") == "message" and t.get("to") == "WU2Z" and t.get("text") == "Testing", "message")


def check_parser():
    check_lines([tnc2(*f) for f in FRAMES])
    P = aprs.parse
    # more spec examples
    x = P("N0CALL>APRS:/092345z4903.50N/07201.75W>Test1234")
    ok(near(x["lat"], 49.05833) and x["comment"] == "Test1234", "timestamped position")
    x = P("N0CALL>APRS:=4903.50N/07201.75W#PHG5132")
    ok(x["phg"] == "5132" and x["comment"] == "" and x["symbol"] == "/#", "PHG")
    x = P("N0CALL>APRS:!4903.50N/07201.75W>088/036/A=001234 mobile")
    ok(x["course"] == 88 and x["speed_kt"] == 36 and x["alt_ft"] == 1234 and x["comment"] == "mobile",
       "course/speed + altitude")
    x = P("N0CALL>APRS:!/5L!!<*e7OS]S")                 # ch. 9: altitude 10004 ft
    ok(x["alt_ft"] == 10004 and "course" not in x, "compressed altitude %r" % x.get("alt_ft"))
    x = P("N0CALL>APRS:)AID #2!4903.50N/07201.75WA")
    ok(x["name"] == "AID #2" and x["kind"] == "item" and near(x["lon"], -72.02917), "item")
    x = P("N0CALL>APRS:;LEADER   _092345z4903.50N/07201.75W>")
    ok(x["killed"] is True, "killed object")
    for blank, amb, lat in (("4903.  N", 2, 49 + 3.5 / 60), ("490 .  N", 3, 49 + 5.0 / 60),
                            ("49  .  N", 4, 49.5)):
        x = P("N0CALL>APRS:!%s/07201.75W-" % blank)
        ok(x["amb"] == amb and near(x["lat"], lat, 0.001), "ambiguity %d -> %r" % (amb, x["lat"]))
    x = P("N0CALL>APRS:!4903.50S/07201.75E-")
    ok(x["lat"] < 0 and x["lon"] > 0, "south / east")
    x = P("GATE>APRS,TCPIP:}N0CALL-9>APRS,TCPIP,GATE*:!4903.50N/07201.75W-relayed")
    ok(x["name"] == "N0CALL-9" and x["comment"] == "relayed", "third-party")
    x = P("N0CALL>APRS:!4903.50N/07201.75W_.../...g...t-05r...p...P...h00b.....")
    ok(x["wx"] == {"temp_f": -5, "hum": 100}, "weather with blanks %r" % x.get("wx"))

    # things that must not crash, and must not produce a position
    for junk in ("", "APRS: ", "garbage", "N0CALL>APRS", "N0CALL>APRS:", "N0CALL>APRS:!",
                 "N0CALL>APRS:!4903.50N/07201.75", "N0CALL>APRS:!9903.50N/07201.75W-",
                 "N0CALL>APRS:!4963.50N/07201.75W-", "N0CALL>APRS:!49 3.50N/07201.75W-",
                 "N0CALL>APRS:!4903.50X/07201.75W-", "N0CALL>APRS:=/5L", "N0CALL>APRS:`short",
                 "N0CALL>ABCDEF:`(_fn\"Oj/", "N0CALL>S32U6:`(_fn\"Oj/", "N0CALL>S32U6T:`\x00\x01\x02\x03\x04\x05j/",
                 "N0CALL>APRS:;SHORT", "N0CALL>APRS:)X!", "N0CALL>APRS:_1009", "N0CALL>APRS:T#005,1,2",
                 "N0CALL>APRS:$GPRMC,,V", "N0CALL>APRS:}}}}", "N0CALL>APRS::short",
                 "N0CALL>APRS:@092345z", "N0CALL>APRS:!!0000", "N0 CALL>APRS:!4903.50N/07201.75W-",
                 "N0CALL>APRS:=/\xff\xff\xff\xff\xff\xff\xff\xff>   "):
        try:
            x = P(junk)
            ok(x is None or x["lat"] is None, "junk gave a position: %r" % junk)
            ok(x is None or x["kind"] in ("other", "telemetry", "nmea", "weather"),
               "junk kind %r: %r" % (x and x["kind"], junk))
        except Exception as e:  # noqa: BLE001
            ok(False, "junk raised %s: %r" % (type(e).__name__, junk))

    # encoders round-trip through the parser (they make the FAKE sample data)
    for lat, lon in ((39.0473, -95.6752), (-33.8688, 151.2093), (51.5072, -0.1276),
                     (40.74128, -73.98902), (35.6762, 139.6503), (64.1466, -21.9426),
                     (-1.2921, 36.8219), (21.3069, -105.25), (0.5, -109.99)):
        x = P("N0CALL>APRS:" + aprs.enc_plain(lat, lon))
        ok(near(x["lat"], lat) and near(x["lon"], lon), "plain round trip %s %s" % (lat, lon))
        x = P("N0CALL>APRS:" + aprs.enc_comp(lat, lon, course=120, speed_kt=10.0))
        ok(near(x["lat"], lat) and near(x["lon"], lon) and x["course"] == 120
           and abs(x["speed_kt"] - 10) < 1, "compressed round trip %s %s" % (lat, lon))
        dest, info = aprs.enc_mice(lat, lon, course=273, speed_kt=47)
        x = P("N0CALL>%s:%s" % (dest, info))
        ok(near(x["lat"], lat) and near(x["lon"], lon) and x["course"] == 273
           and x["speed_kt"] == 47, "mic-e round trip %s %s -> %r %r" % (lat, lon, x["lat"], x["lon"]))


def check_store():
    aprs.rtlsdr = None                                  # a bare store: no FAKE samples
    s = aprs.Stations()
    t0 = 1000000.0
    ok(s.feed("AFSK1200: fm N0CALL to APRS", t0) is None and s.feed("noise", t0) is None, "non-APRS lines ignored")
    s.feed(tnc2(*FRAMES[1]), t0)
    s.feed("APRS: N0CALL-1>APRS:>status later", t0 + 10)
    s.feed(tnc2(*FRAMES[4]), t0 + 20)
    st = {x["call"]: x for x in s.stations(t0 + 30)}
    a = st["N0CALL-1"]
    ok(a["count"] == 2 and near(a["lat"], 49.05833) and a["status"] == "status later"
       and a["pos_at"] == t0, "a status packet keeps the earlier position")
    ok(st["N0CALL"]["lat"] is None, "position-less station is listed")
    ok(not a["stale"] and {x["call"]: x for x in s.stations(t0 + 1900)}["N0CALL-1"]["stale"], "fades after 30 min")
    s.keep("N0CALL", True)
    left = [x["call"] for x in s.stations(t0 + 7300)]
    ok(left == ["N0CALL"], "dropped after 2 h unless kept: %r" % left)
    s.feed("APRS: N0CALL-4>APRS:;LEADER   *092345z4903.50N/07201.75W>", t0)
    ok("LEADER" in s.st, "object is its own station")
    s.feed("APRS: N0CALL-4>APRS:;LEADER   _092345z4903.50N/07201.75W>", t0)
    ok("LEADER" not in s.st, "killed object is removed")
    s.feed("APRS: N0CALL-2>APRS:APRS: N0CALL-1>APRS:>two frames on one line", t0)
    ok(s.st["N0CALL-1"]["status"] == "two frames on one line" and "N0CALL-2" in s.st,
       "frame printed after an empty one (no newline) is still read")
    for x in s.stations(t0):
        ok(isinstance(aprs.describe(x, t0 + 5), list), "describe")


def main(argv):
    if argv[1:2] == ["synth"]:
        data = afsk([ax25(*f) for f in FRAMES])
        with open(argv[2], "wb") as f:
            f.write(data)
        print("%d frames, %.1f s of audio -> %s" % (len(FRAMES), len(data) / 2 / 22050.0, argv[2]))
        return 0
    if argv[1:2] == ["chain"]:
        with open(argv[2], "rb") as f:
            raw = f.read()
        check_chain(raw)
    else:
        check_parser()
        check_store()
        if CAPTURED:
            check_chain(CAPTURED)
    print("%s" % ("FAILED: %d" % len(FAILS) if FAILS else "all checks passed"))
    return 1 if FAILS else 0


def check_chain(raw):
    """multimon-ng output (bytes) for the synthesised FRAMES: read exactly as
    Stations does (split on line feeds only, latin-1), then the same checks."""
    aprs.rtlsdr = None
    s = aprs.Stations()
    for ln in raw.split(b"\n"):
        s.feed(ln.decode("latin-1"), 1000.0)
    ok(s.packets == len(FRAMES), "decoder printed %d of %d frames" % (s.packets, len(FRAMES)))
    by = {st["src"]: "APRS: " + st["raw"] for st in s.st.values()}
    check_lines([by[f[0]] for f in FRAMES if f[0] in by])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
