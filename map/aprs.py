"""aprs.py -- APRS stations heard on 144.390 MHz, for the map app's APRS layer.

APRS is the ham-radio position/telemetry network: 1200 baud AFSK packets
(AX.25 UI frames) on one narrow-FM channel, 144.390 MHz in North America
(144.800 in Europe; set APRS_MHZ in ~/.config/cp0/settings). Receive only.

Receive chain (two processes, started through rtlsdr.spawn):

    rtl_fm -M fm -f 144390000 -g 40 -s 22050 -
      | multimon-ng -q -a AFSK1200 -A -t raw -

multimon-ng's -A mode prints one line per good frame, in TNC2 text form:

    APRS: SRC>DEST,DIGI1,DIGI2*:payload

Format taken from multimon-ng's hdlc.c (aprs_disp_packet): frames with a bad
CRC, or that are not UI frames with PID 0xF0, are dropped before printing; an
SSID is printed as "-n" only when non-zero; a digipeater that has repeated the
frame gets a "*"; the payload bytes are written RAW (so a Mic-E payload may
hold control characters, and a payload with a line feed in it arrives as two
lines: the second one has no "APRS: " prefix and is ignored).
Confirmed on the device 2026-12-21 with multimon-ng 1.3.1 by feeding it AX.25
frames synthesised as AFSK audio (test_aprs.py); the lines it printed are kept
in test_aprs.py as CAPTURED.
NOT yet verified against live traffic: three 165 s listens on 144.390 that day
(indoor dipole) decoded 0 packets; the channel read -17 dB, the
same as its empty neighbours. The chain ran and stopped cleanly each time.

    import aprs
    s = aprs.Stations(); s.start()            # after rtlsdr.claim()
    for st in s.stations(): st["call"], st["lat"], st["lon"] (None = no position),
                            st["last"], st["stale"], st["keep"], st["raw"], ...
    s.stop()

parse(line) decodes one TNC2 line by itself (no hardware): uncompressed,
compressed (base 91) and Mic-E positions, objects and items, weather, status
and messages. A packet it cannot decode still names its sender, so the station
is listed without a position. Checks: `python3 test_aprs.py`.
"""
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time

try:
    import rtlsdr
except Exception:  # noqa: BLE001 - the parser works without the dongle module
    rtlsdr = None

MHZ = 144.390            # North America
RATE = 22050             # audio rate multimon-ng's AFSK1200 demodulator expects
GAIN = 40                # as the SDK's narrow-FM bands
FADE_S = 30 * 60.0       # a station not heard for this long is drawn dim
DROP_S = 2 * 3600.0      # ... and for this long is forgotten, unless kept
TOOLS = ("rtl_fm", "multimon-ng")

_CALL = re.compile(r"^[A-Za-z0-9]{1,9}(-[A-Za-z0-9]{1,2})?$")

# A few of the common symbols (primary table "/" unless noted), in words.
_SYM = {"/>": "car", "/-": "house", "/_": "weather", "/#": "digi", "/k": "truck",
        "/u": "truck", "/v": "van", "/j": "jeep", "/[": "person", "/b": "bike",
        "/<": "motorbike", "/O": "balloon", "/'": "plane", "/^": "plane",
        "/X": "helicopter", "/s": "boat", "/Y": "yacht", "/r": "repeater",
        "/&": "gateway", "/R": "rv", "/U": "bus", "/=": "train", "/y": "house",
        "/;": "camp", "/$": "phone", "/a": "ambulance", "/f": "fire truck",
        "\\_": "weather", "\\#": "digi", "\\&": "gateway", "\\>": "car",
        "\\k": "truck", "\\n": "sign", "\\-": "house"}
_MICE_MSG = {7: "off duty", 6: "en route", 5: "in service", 4: "returning",
             3: "committed", 2: "special", 1: "priority", 0: "EMERGENCY"}


def _b91(s):
    v = 0
    for ch in s:
        d = ord(ch) - 33
        if not 0 <= d <= 90:
            raise ValueError("base91")
        v = v * 91 + d
    return v


def _dm(s, degd, hemi, pair):
    """'DDMM.mm' / 'DDDMM.mm' + hemisphere -> (signed degrees, ambiguity).
    Ambiguity: digits blanked from the right with spaces (0-4 of them); the
    value returned is then the middle of the range the sender left open."""
    if len(s) != degd + 5 or s[degd + 2] != "." or hemi not in pair:
        raise ValueError("position")
    amb = s.count(" ")
    digits = s[:degd + 2] + s[degd + 3:]
    if amb > 4 or digits.rstrip(" ").count(" ") or not digits.rstrip(" ").isdigit():
        raise ValueError("position")
    deg = int(s[:degd])
    mm = s[degd:]                                     # "MM.mm"
    lo = float(mm.replace(" ", "0"))
    hi = float(("5" if mm[0] == " " else mm[0]) + mm[1:].replace(" ", "9"))
    minutes = (lo + hi) / 2.0 if amb else lo
    if minutes >= 60.0 or deg > (90 if degd == 2 else 180):
        raise ValueError("position")
    v = deg + minutes / 60.0
    return (-v if hemi == pair[1] else v), amb


_WX_W = {"c": 3, "s": 3, "g": 3, "t": 3, "r": 3, "p": 3, "P": 3, "h": 2, "b": 5,
         "L": 3, "l": 3, "#": 3}
_WX_K = {"c": "wind_dir", "s": "wind_mph", "g": "gust_mph", "t": "temp_f",
         "r": "rain_1h", "p": "rain_24h", "P": "rain_day", "h": "hum", "b": "press",
         "L": "lum", "l": "lum"}


def _weather(pkt, s):
    """Weather fields (APRS spec ch. 12): a run of letter + fixed-width number,
    e.g. g005t077r000p000P000h50b09900; dots or spaces mean 'not measured'.
    Whatever follows (the station's software/unit code) is kept as comment."""
    wx = pkt.setdefault("wx", {})
    i = 0
    while i < len(s) and s[i] in _WX_W:
        w = _WX_W[s[i]]
        val = s[i + 1:i + 1 + w]
        if len(val) < w or not re.match(r"^(-?\d+|[. ]+)$", val):
            break
        key = _WX_K.get(s[i])
        if key and val.strip(". "):
            n = int(val)
            if key in ("rain_1h", "rain_24h", "rain_day"):
                n = n / 100.0                          # hundredths of an inch
            elif key == "press":
                n = n / 10.0                           # tenths of a millibar
            elif key == "hum" and n == 0:
                n = 100
            elif key == "lum" and s[i] == "l":
                n += 1000
            wx[key] = n
        i += 1 + w
    pkt["kind"] = "weather"
    pkt["comment"] = _clean(s[i:])


def _clean(s):
    return "".join(ch for ch in s if " " <= ch <= "~").strip()


def _extension(pkt, rest):
    """What follows an uncompressed position: an optional 7-character data
    extension (course/speed, PHG, range), then free text with an optional
    /A=altitude."""
    if pkt["symbol"][1] == "_":                        # weather report: wind first
        m = re.match(r"^(\d{3}|\.{3}| {3})/(\d{3}|\.{3}| {3})", rest)
        if m:
            wx = pkt.setdefault("wx", {})
            if m.group(1).isdigit():
                wx["wind_dir"] = int(m.group(1))
            if m.group(2).isdigit():
                wx["wind_mph"] = int(m.group(2))
            rest = rest[7:]
        _weather(pkt, rest)
        return
    m = re.match(r"^(\d{3})/(\d{3})", rest)
    if m:
        pkt["course"], pkt["speed_kt"] = int(m.group(1)) % 360, float(m.group(2))
        rest = rest[7:]
        if re.match(r"^/\d{3}/\d{3}", rest):           # DF bearing / quality
            rest = rest[8:]
    elif re.match(r"^PHG[0-9][0-9A-Z][0-9][0-9]", rest):
        pkt["phg"] = rest[3:7]
        rest = rest[7:]
    elif re.match(r"^(RNG\d{4}|DFS\d{4})", rest):
        rest = rest[7:]
    _comment(pkt, rest)


def _comment(pkt, rest):
    m = re.search(r"/A=(-\d{5}|\d{6})", rest)
    if m:
        pkt["alt_ft"] = int(m.group(1))
        rest = rest[:m.start()] + rest[m.end():]
    pkt["comment"] = _clean(rest)


def _position(pkt, body):
    """A position in either form (spec ch. 8 and 9), then its trailer."""
    if not body:
        raise ValueError("empty")
    if body[0].isdigit():                              # DDMM.mmN/DDDMM.mmW$
        if len(body) < 19:
            raise ValueError("short")
        lat, amb = _dm(body[0:7], 2, body[7], "NS")
        lon, _ = _dm(body[9:17], 3, body[17], "EW")
        pkt["symbol"] = body[8] + body[18]
        pkt["lat"], pkt["lon"], pkt["amb"] = lat, lon, amb
        _extension(pkt, body[19:])
        return
    if len(body) < 13 or not re.match(r"^[/\\A-Za-j]", body):
        raise ValueError("not a position")
    lat = 90.0 - _b91(body[1:5]) / 380926.0
    lon = -180.0 + _b91(body[5:9]) / 190463.0
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise ValueError("range")
    pkt["symbol"] = body[0] + body[9]
    pkt["lat"], pkt["lon"], pkt["amb"] = lat, lon, 0
    c, s, t = body[10], body[11], ord(body[12]) - 33
    if c != " ":
        cv, sv = ord(c) - 33, ord(s) - 33
        if (t & 0x18) == 0x10:                         # GGA source: cs is altitude
            pkt["alt_ft"] = int(1.002 ** (cv * 91 + sv))
        elif c == "{":
            pass                                       # radio range, not shown
        elif 0 <= cv <= 89 and sv >= 0:
            pkt["course"], pkt["speed_kt"] = (cv * 4) % 360, 1.08 ** sv - 1.0
    if pkt["symbol"][1] == "_":
        if "course" in pkt:                            # for weather cs is the wind
            pkt["wx"] = {"wind_dir": pkt.pop("course"),
                         "wind_mph": int(round(pkt.pop("speed_kt") * 1.15078))}
        _weather(pkt, body[13:])
    else:
        _comment(pkt, body[13:])


def _mice(pkt, info):
    """Mic-E (spec ch. 10): latitude, N/S, the longitude offset and W/E are
    packed into the six characters of the DESTINATION callsign; longitude,
    speed and course are six bytes (value + 28) at the start of the payload."""
    dest = pkt["dest"].split("-")[0]
    if len(dest) != 6 or len(info) < 9:
        raise ValueError("mic-e")
    digits, bits, custom = "", 0, False
    for i, ch in enumerate(dest):
        if "0" <= ch <= "9":
            d, b = ch, 0
        elif "A" <= ch <= "J" and i < 3:
            d, b, custom = chr(ord(ch) - 17), 1, True
        elif ch == "K" and i < 3:
            d, b, custom = " ", 1, True
        elif ch == "L":
            d, b = " ", 0
        elif "P" <= ch <= "Y":
            d, b = chr(ord(ch) - 32), 1
        elif ch == "Z":
            d, b = " ", 1
        else:
            raise ValueError("mic-e dest")
        digits += d
        if i < 3:
            bits = bits * 2 + b
    lat, amb = _dm(digits[:4] + "." + digits[4:], 2, "N" if dest[3] >= "P" else "S", "NS")
    d = ord(info[1]) - 28 + (100 if dest[4] >= "P" else 0)
    if 180 <= d <= 189:
        d -= 80
    elif 190 <= d <= 199:
        d -= 190
    m = ord(info[2]) - 28
    if m >= 60:
        m -= 60
    h = ord(info[3]) - 28
    if not (0 <= d <= 179 and 0 <= m < 60 and 0 <= h < 100):
        raise ValueError("mic-e lon")
    lon = d + (m + h / 100.0) / 60.0
    sp, dc, se = ord(info[4]) - 28, ord(info[5]) - 28, ord(info[6]) - 28
    if min(sp, dc, se) < 0:
        raise ValueError("mic-e speed")
    speed = sp * 10 + dc // 10
    course = (dc % 10) * 100 + se
    if speed >= 800:
        speed -= 800
    if course >= 400:
        course -= 400
    pkt["lat"], pkt["lon"], pkt["amb"] = lat, (-lon if dest[5] >= "P" else lon), amb
    pkt["symbol"] = info[8] + info[7]
    pkt["speed_kt"], pkt["course"] = float(speed), course % 360
    pkt["kind"] = "mic-e"
    pkt["mice"] = "custom %d" % bits if custom else _MICE_MSG[bits]
    rest = info[9:]
    m = re.match(r"^([>\]`'])?([!-{]{3})\}", rest)     # altitude: metres + 10000, base 91
    if m:
        pkt["alt_ft"] = int(round((_b91(m.group(2)) - 10000) * 3.28084))
        rest = rest[m.end():]
    elif rest[:1] in (">", "]", "`", "'"):             # radio-type byte
        rest = rest[1:]
    pkt["comment"] = _clean(rest)


def parse(line):
    """One TNC2 line ('APRS: ' prefix optional) -> packet dict, or None when it
    is not a packet at all. Never raises. Keys always present: name (the
    station or object this is about), src, dest, path, info, raw, kind, lat,
    lon (None when the packet carries no position). Others when decoded: amb,
    symbol, course, speed_kt, alt_ft, comment, wx, status, to, text, mice,
    killed."""
    s = line.rstrip("\r\n")
    if s.startswith("APRS: "):
        s = s[6:]
    head, sep, info = s.partition(":")
    src, gt, rest = head.partition(">")
    if not sep or not gt or not _CALL.match(src):
        return None
    hops = rest.split(",")
    if not _CALL.match(hops[0]):
        return None
    if info[:1] == "}":                                # third-party: the packet inside
        inner = parse(info[1:])
        if inner:
            inner["raw"] = s
            return inner
    pkt = {"name": src.upper(), "src": src.upper(), "dest": hops[0], "path": hops[1:],
           "info": info, "raw": s, "kind": "other", "lat": None, "lon": None}
    try:
        _decode(pkt, info)
    except (ValueError, IndexError, KeyError, OverflowError):
        pkt["lat"] = pkt["lon"] = None                 # undecodable: sender only
        pkt["kind"] = "other"
    return pkt


def _decode(pkt, info):
    t = info[:1]
    if t in ("!", "="):
        if info.startswith("!!"):                      # raw Ultimeter weather
            return
        pkt["kind"] = "position"
        _position(pkt, info[1:])
    elif t in ("/", "@"):
        pkt["kind"] = "position"
        _position(pkt, info[8:])
    elif t == ";":                                     # object: ;NAME_____*DDHHMMz<pos>
        if len(info) < 18 or info[10] not in "*_":
            raise ValueError("object")
        pkt["name"] = info[1:10].strip() or pkt["src"]
        pkt["killed"] = info[10] == "_"
        _position(pkt, info[18:])
        pkt["kind"] = "object"
    elif t == ")":                                     # item: )NAME!<pos>
        m = re.match(r"^\)([^!_]{3,9})([!_])", info)
        if not m:
            raise ValueError("item")
        pkt["name"] = m.group(1).strip() or pkt["src"]
        pkt["killed"] = m.group(2) == "_"
        _position(pkt, info[m.end():])
        pkt["kind"] = "item"
    elif t in ("`", "'"):
        _mice(pkt, info)
    elif t == ">":
        pkt["kind"] = "status"
        pkt["status"] = _clean(re.sub(r"^\d{6}z", "", info[1:]))
    elif t == ":":
        if len(info) >= 11 and info[10] == ":":
            pkt["kind"] = "message"
            pkt["to"] = info[1:10].strip()
            pkt["text"] = _clean(re.sub(r"\{[^{]{0,5}$", "", info[11:]))
    elif t == "_":
        _weather(pkt, info[9:])
    elif t == "T":
        pkt["kind"] = "telemetry"
    elif t == "$":
        pkt["kind"] = "nmea"
    elif t == "<":
        pkt["kind"] = "capabilities"
    elif t == "?":
        pkt["kind"] = "query"


# ---------------------------------------------------------------- wording
def symbol_word(st):
    return _SYM.get(st.get("symbol") or "", "")


def age_text(sec):
    sec = max(0, int(sec))
    if sec < 60:
        return "now"
    if sec < 3600:
        return "%dm" % (sec // 60)
    return "%dh%02d" % (sec // 3600, sec % 3600 // 60)


def wx_text(wx):
    """One line from the weather fields a station sent (only those it sent)."""
    bits = []
    if "temp_f" in wx:
        bits.append("%d F (%d C)" % (wx["temp_f"], round((wx["temp_f"] - 32) / 1.8)))
    if "wind_mph" in wx:
        w = "wind %d mph" % wx["wind_mph"]
        if "wind_dir" in wx:
            w += " from %d" % wx["wind_dir"]
        bits.append(w)
    if "gust_mph" in wx:
        bits.append("gust %d" % wx["gust_mph"])
    if "hum" in wx:
        bits.append("humidity %d%%" % wx["hum"])
    if "press" in wx:
        bits.append("%.1f mb" % wx["press"])
    if wx.get("rain_1h"):
        bits.append("rain %.2f in/h" % wx["rain_1h"])
    elif wx.get("rain_24h"):
        bits.append("rain %.2f in/24h" % wx["rain_24h"])
    return ", ".join(bits)


def describe(st, now=None):
    """The station's last packet as plain lines for the detail screen. Only
    what was decoded is listed; the raw packet is always the last line."""
    now = time.time() if now is None else now
    out = []
    head = "heard %s ago" % age_text(now - st["last"]) if now - st["last"] >= 60 else "heard just now"
    head += ", %d packet%s" % (st["count"], "" if st["count"] == 1 else "s")
    if st.get("keep"):
        head += ", kept"
    out.append(head)
    if st.get("lat") is not None:
        pos = "%.4f, %.4f" % (st["lat"], st["lon"])
        if st.get("amb"):
            pos += " (blurred by sender)"
        if now - (st.get("pos_at") or now) >= 120:
            pos += ", %s old" % age_text(now - st["pos_at"])
        out.append(pos)
    else:
        out.append("no position sent")
    mv = []
    if st.get("speed_kt") is not None:
        mv.append("%d mph" % round(st["speed_kt"] * 1.15078))
        if st.get("course") and st["speed_kt"] >= 1:
            mv.append("heading %d" % st["course"])
    if st.get("alt_ft") is not None:
        mv.append("alt %d ft" % st["alt_ft"])
    if mv:
        out.append(", ".join(mv))
    if st.get("mice"):
        out.append("says: %s" % st["mice"])
    if st.get("wx") and wx_text(st["wx"]):
        out.append(wx_text(st["wx"]))
    if st.get("comment"):
        out.append(st["comment"])
    if st.get("status"):
        out.append("status: %s" % st["status"])
    if st.get("text"):
        out.append("to %s: %s" % (st.get("to") or "?", st["text"]))
    if st.get("src") and st["src"] != st["call"]:
        out.append("%s sent by %s" % (st.get("kind") or "object", st["src"]))
    via = [h.rstrip("*") for h in st.get("path") or [] if h.endswith("*")]
    out.append("relayed by %s" % ", ".join(via) if via else "heard direct (no relay marked)")
    out.append(_clean(st.get("raw") or ""))
    return out


# ---------------------------------------------------------------- encoders
# Used for the FAKE sample stations and by test_aprs.py (round trips, and the
# packets synthesised as audio). Nothing here transmits; the dongle cannot.
def enc_plain(lat, lon, symbol="/>", tail=""):
    def dm(v, degd, pair):
        h = pair[0] if v >= 0 else pair[1]
        v = abs(v)
        d = int(v)
        m = round((v - d) * 60.0, 2)
        if m >= 60.0:
            d, m = d + 1, 0.0
        return "%0*d%05.2f%s" % (degd, d, m, h)
    return "!" + dm(lat, 2, "NS") + symbol[0] + dm(lon, 3, "EW") + symbol[1] + tail


def enc_comp(lat, lon, symbol="/[", course=None, speed_kt=None, tail=""):
    def b91(v, n):
        out = ""
        for _ in range(n):
            out = chr(33 + v % 91) + out
            v //= 91
        return out
    cs = "  !"
    if course is not None and speed_kt is not None:
        cs = chr(33 + (course // 4) % 90) + chr(33 + int(round(math.log(speed_kt + 1.0, 1.08)))) + "G"
    return ("!" + symbol[0] + b91(int(round(380926.0 * (90.0 - lat))), 4)
            + b91(int(round(190463.0 * (180.0 + lon))), 4) + symbol[1] + cs + tail)


def enc_mice(lat, lon, symbol="/>", course=0, speed_kt=0, tail=""):
    """(destination callsign, payload) for a Mic-E position, message 'off duty'."""
    a = abs(lat)
    d = int(a)
    hm = int(round((a - d) * 6000.0))
    if hm >= 6000:
        d, hm = d + 1, 0
    digs = "%02d%04d" % (d, hm)
    lo = abs(lon)
    ld = int(lo)
    lhm = int(round((lo - ld) * 6000.0))
    if lhm >= 6000:
        ld, lhm = ld + 1, 0
    off = 100 <= ld <= 179 or ld <= 9
    hi = [True, True, True, lat >= 0, off, lon < 0]
    dest = "".join(chr(ord(c) + 32) if h else c for c, h in zip(digs, hi))
    if ld <= 9:
        db = ld + 90 + 28
    elif ld >= 110:
        db = ld - 100 + 28
    elif ld >= 100:
        db = ld + 80 - 100 + 28
    else:
        db = ld + 28
    lm, lh = lhm // 100, lhm % 100
    mb = (lm + 60 if lm < 10 else lm) + 28
    sp, co = int(speed_kt), int(course) % 360
    info = "`" + chr(db) + chr(mb) + chr(lh + 28) + chr(sp // 10 + 28) \
        + chr((sp % 10) * 10 + co // 100 + 28) + chr(co % 100 + 28) + symbol[1] + symbol[0] + tail
    return dest, info


# ---------------------------------------------------------------- receiver
class Stations:
    """Stations heard, keyed by callsign (or object name). start() runs the
    receive chain and takes the dongle; stop() frees it; the stations stay.

    stations() returns copies, newest first, each with: call, last, count,
    lat/lon (None = never sent a position), pos_at, stale (not heard for
    FADE_S), keep, kind, raw, path and whatever parse() decoded. A station
    silent for DROP_S is forgotten unless keep(call) marked it; kept stations
    are saved to `store` (a JSON file) and come back next time.

    `near` only places the FAKE sample stations (headless preview)."""

    def __init__(self, near=None, store=None, mhz=MHZ):
        self.lock = threading.Lock()
        self.st = {}
        self.error = None              # why the chain died: busy / absent / ... / stopped
        self.mhz = mhz
        self.store = store
        self.packets = 0               # decoded this session
        self._rtl = self._mm = None
        self._stop = False
        self._err = b""
        if rtlsdr is not None and rtlsdr.FAKE:
            self._fake(near)
        else:
            self._load()

    # -- sample data for the preview (parsed like real lines, nothing spawned)
    def _fake(self, near):
        lat0, lon0 = near if near else (40.74128, -73.98902)
        kx = 111.32 * max(0.05, math.cos(math.radians(lat0)))
        now = time.time()

        def at(north, east):
            return lat0 + north / 110.57, lon0 + east / kx
        dest, info = enc_mice(*at(6.0, -11.0), symbol="/>", course=251, speed_kt=30, tail=">on the road")
        for ago, line in (
                (40, "N0CALL-9>%s,WIDE1-1,WIDE2-1:%s" % (dest, info)),
                (300, "N0CALL-1>APRS,WIDE2-1:" + enc_plain(*at(-17.0, 9.0), symbol="/#",
                                                           tail="PHG5360 sample digipeater")),
                (95, "N0CALL-13>APRS,N0CALL-1*:" + enc_plain(
                    *at(12.0, 19.0), symbol="/_",
                    tail="220/004g009t077r000p000P000h50b09900 sample weather")),
                (50 * 60, "N0CALL-7>APRS:" + enc_comp(*at(-4.0, -23.0), symbol="/[",
                                                      course=88, speed_kt=3.0, tail="walking")),
                (12 * 60, "N0CALL-5>APRS,WIDE1-1:>sample status, no position")):
            self.feed("APRS: " + line, now - ago)

    # -- kept stations survive a restart
    def _load(self):
        try:
            with open(self.store) as f:
                for st in json.load(f):
                    if isinstance(st, dict) and st.get("call") and "last" in st:
                        st["keep"] = True
                        self.st[st["call"]] = st
        except (OSError, ValueError, TypeError):
            pass

    def _save(self):
        if not self.store or (rtlsdr is not None and rtlsdr.FAKE):
            return
        try:
            os.makedirs(os.path.dirname(self.store), exist_ok=True)
            with open(self.store, "w") as f:
                json.dump([s for s in self.st.values() if s.get("keep")], f)
        except (OSError, TypeError, ValueError):
            pass

    def keep(self, call, on=None):
        """Mark (or with on=None toggle) a station as kept. Returns the new state."""
        with self.lock:
            st = self.st.get(call)
            if st is None:
                return False
            st["keep"] = (not st.get("keep")) if on is None else bool(on)
            self._save()
            return st["keep"]

    # -- the receive chain
    def start(self):
        self._stop = False
        self.error = None
        if rtlsdr is None or rtlsdr.FAKE:
            return
        if not shutil.which("multimon-ng") or not shutil.which("rtl_fm"):
            self.error = "missing tools"
            return
        try:
            cmd, _ = rtlsdr.fm_cmd({"mode": "fm", "gain": GAIN, "rate": RATE}, self.mhz)
            self._rtl = rtlsdr.spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self._mm = rtlsdr.spawn(["multimon-ng", "-q", "-a", "AFSK1200", "-A", "-t", "raw", "-"],
                                    stdin=self._rtl.stdout, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
            self._rtl.stdout.close()                   # multimon-ng holds the read end now
            threading.Thread(target=self._drain, args=(self._rtl,), daemon=True).start()
            threading.Thread(target=self._read, args=(self._rtl, self._mm), daemon=True).start()
        except Exception:  # noqa: BLE001
            self.stop()
            self.error = "stopped"

    def alive(self):
        if rtlsdr is None:
            return False
        return rtlsdr.FAKE or (self._mm is not None and self._mm.poll() is None
                               and self._rtl is not None and self._rtl.poll() is None)

    def stop(self):
        """rtl_fm first (it closes the dongle on SIGTERM), then the decoder."""
        self._stop = True
        if rtlsdr is not None:
            rtlsdr.kill(self._rtl)
            rtlsdr.kill(self._mm)
        self._rtl = self._mm = None

    def _drain(self, rtl):
        try:
            for chunk in iter(lambda: rtl.stderr.read1(4096), b""):
                self._err = (self._err + chunk)[-4096:]
        except Exception:  # noqa: BLE001
            pass

    def _read(self, rtl, mm):
        try:
            for raw in mm.stdout:                      # bytes: payloads are not always text
                if self._stop:
                    return
                self.feed(raw.decode("latin-1"))
        except Exception:  # noqa: BLE001
            pass
        if not self._stop:
            time.sleep(0.3)                            # let rtl_fm's last words arrive
            self.error = rtlsdr.classify_error(self._err.decode("latin-1")) or "stopped"

    def feed(self, line, now=None):
        """One line of multimon-ng output. Returns the packet dict, or None for
        anything that is not an 'APRS: ' line."""
        if not line.startswith("APRS: "):
            return None
        i = line.find("APRS: ", 6)
        if i > 0 and line[i - 1] == ":":               # an empty frame prints no line feed,
            self.feed(line[:i], now)                   # so the next one follows on its line
            line = line[i:]
        pkt = parse(line)
        if pkt is None:
            return None
        now = time.time() if now is None else now
        with self.lock:
            self.packets += 1
            if pkt.get("killed"):                      # the sender withdrew this object
                self.st.pop(pkt["name"], None)
                return pkt
            st = self.st.setdefault(pkt["name"], {"call": pkt["name"], "count": 0, "keep": False,
                                                  "lat": None, "lon": None, "pos_at": None})
            st["count"] += 1
            st["last"] = now
            for k in ("src", "dest", "path", "raw", "kind"):
                st[k] = pkt[k]
            if pkt["lat"] is not None:
                st["lat"], st["lon"], st["pos_at"] = pkt["lat"], pkt["lon"], now
                for k in ("amb", "symbol", "course", "speed_kt", "alt_ft", "mice"):
                    st[k] = pkt.get(k)
            for k in ("comment", "wx", "status", "to", "text"):
                if pkt.get(k):
                    st[k] = pkt[k]
            if st["keep"]:
                self._save()
        return pkt

    def stations(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            for call in [c for c, s in self.st.items()
                         if now - s["last"] > DROP_S and not s.get("keep")]:
                del self.st[call]
            items = [dict(s, stale=now - s["last"] > FADE_S) for s in self.st.values()]
        items.sort(key=lambda s: -s["last"])
        return items
