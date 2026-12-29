"""sdr · ships: AIS, the position beacons ships and boats transmit on marine VHF.

    rtl_ais -n -g 40 -P 10110

rtl_ais (Debian package rtl-ais, installed by system/sdr/install-ais.sh) tunes
162.000 MHz, listens to both AIS channels at once (161.975 and 162.025 MHz) and
prints every decoded packet as an NMEA sentence on stderr (-n):

    !AIVDM,1,1,,B,177KQJ5000G?tO`K>RA1wUbN0TKH,0*5C

This module turns those sentences into vessels itself (decode() below): the
6-bit payload, multi-part assembly, and the message types that carry a
position or a name (1/2/3 and 18/19 position reports, 5 and 24 static data,
4 base stations, 21 aids to navigation). Field offsets follow ITU-R M.1371 as
laid out in Eric Raymond's "AIVDM/AIVDO protocol decoding"; the selftest checks
them against messages decoded independently with pyais.

AIS is line of sight from a mast: a few tens of km over open water, much less
on land. Away from the coast or a big river or lake the list stays empty and
that is expected; nothing here invents ships outside the headless preview.
"""
import collections
import os
import shutil
import subprocess
import threading
import time

import cp0
import rtlsdr
import where as WH

NAME = "ships"
DESC = "ais vessel positions"

W = cp0.W

GAIN = 40
MAX_SHIPS = 300
FORGET_S = 30 * 60              # drop a vessel not heard for 30 min
CHANNELS = "161.975 + 162.025 MHz"

HELP = (
    "Ships and many boats broadcast where they are, how fast and which way "
    "they are going, every few seconds, on two marine VHF channels near "
    "162 MHz. That is AIS. Large ships also send their name, type, size and "
    "destination every few minutes.\n\n"
    "Each row is one vessel: its name (or its MMSI number until the name "
    "arrives), what kind of vessel it is, its speed in knots and, with a GPS "
    "fix, how far away it is and in which direction. Closest first when the "
    "distance is known, otherwise most recently heard.\n\n"
    "AIS travels line of sight from the ship's mast: a few tens of km over "
    "water, much less over land. Inland, hearing nothing is normal. An "
    "antenna up high with a clear view of the water makes the biggest "
    "difference.\n\n"
    "Coast stations and navigation buoys show up too, marked as such.")

KEYS = [
    ("up/down", "choose a vessel"),
    ("enter", "everything known about it"),
]

RAW = (
    "rtl_ais -n -g 40\n\n"
    "tunes 162.000 MHz, decodes both AIS\n"
    "channels, and prints NMEA sentences:\n\n"
    "!AIVDM,1,1,,B,177KQJ5000G?tO`K>RA1\n"
    "  wUbN0TKH,0*5C\n\n"
    "the app decodes the 6-bit payload\n"
    "itself (types 1-5, 18, 19, 21, 24).\n\n"
    "run it yourself: gh0st kali")

NAV_STATUS = {
    0: "under way", 1: "at anchor", 2: "not under command",
    3: "restricted manoeuvrability", 4: "constrained by draught", 5: "moored",
    6: "aground", 7: "fishing", 8: "under way sailing", 14: "emergency beacon",
}


def ship_type(n):
    """AIS ship-type number -> a short plain name ('' when unknown)."""
    if n is None:
        return ""
    fixed = {30: "fishing", 31: "towing", 32: "towing", 33: "dredger", 34: "diving",
             35: "military", 36: "sailing", 37: "pleasure", 50: "pilot", 51: "rescue",
             52: "tug", 53: "port tender", 55: "law enforcement", 58: "medical"}
    if n in fixed:
        return fixed[n]
    for lo, name in ((20, "wing in ground"), (40, "high speed"), (60, "passenger"),
                     (70, "cargo"), (80, "tanker"), (90, "other")):
        if lo <= n <= lo + 9:
            return name
    return ""


# ---------------------------------------------------------------- 6-bit payload
def _bits(payload, fill=0):
    out = []
    for ch in payload:
        c = ord(ch) - 48
        if c > 40:
            c -= 8
        if c < 0 or c > 63:
            raise ValueError("bad payload character")
        out.append(format(c, "06b"))
    b = "".join(out)
    return b[:len(b) - fill] if fill else b


def _u(b, start, n):
    s = b[start:start + n]
    return int(s, 2) if len(s) == n else None


def _s(b, start, n):
    v = _u(b, start, n)
    if v is None:
        return None
    return v - (1 << n) if v & (1 << (n - 1)) else v


_SIXBIT = "@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_ !\"#$%&'()*+,-./0123456789:;<=>?"


def _t(b, start, n):
    s = []
    for i in range(start, start + n, 6):
        v = _u(b, i, 6)
        if v is None:
            break
        s.append(_SIXBIT[v])
    return "".join(s).split("@")[0].strip()


def _pos(b, lon_at, lat_at, n_lon=28, n_lat=27):
    lon, lat = _s(b, lon_at, n_lon), _s(b, lat_at, n_lat)
    if lon is None or lat is None:
        return None, None
    lon, lat = lon / 600000.0, lat / 600000.0
    if abs(lon) > 180 or abs(lat) > 90:          # 181 / 91 = not available
        return None, None
    return lat, lon


def _sog(v):
    return None if v is None or v == 1023 else v / 10.0


def _cog(v):
    return None if v is None or v >= 3600 else v / 10.0


def _hdg(v):
    return None if v is None or v == 511 else v


def decode_payload(b):
    """One reassembled bit string -> dict of what it says, or None."""
    mt = _u(b, 0, 6)
    mmsi = _u(b, 8, 30)
    if mt is None or mmsi is None:
        return None
    m = {"type": mt, "mmsi": mmsi}
    if mt in (1, 2, 3):
        m["status"] = _u(b, 38, 4)
        m["speed"] = _sog(_u(b, 50, 10))
        m["lat"], m["lon"] = _pos(b, 61, 89)
        m["course"] = _cog(_u(b, 116, 12))
        m["heading"] = _hdg(_u(b, 128, 9))
    elif mt == 4:
        m["lat"], m["lon"] = _pos(b, 79, 107)
        m["kind"] = "station"
    elif mt == 5:
        m["callsign"] = _t(b, 70, 42)
        m["name"] = _t(b, 112, 120)
        m["shiptype"] = _u(b, 232, 8)
        bow, stern = _u(b, 240, 9), _u(b, 249, 9)
        port, stbd = _u(b, 258, 6), _u(b, 264, 6)
        if bow is not None and stern is not None and bow + stern:
            m["length"] = bow + stern
        if port is not None and stbd is not None and port + stbd:
            m["beam"] = port + stbd
        d = _u(b, 294, 8)
        m["draught"] = d / 10.0 if d else None
        m["dest"] = _t(b, 302, 120)
    elif mt in (18, 19):
        m["speed"] = _sog(_u(b, 46, 10))
        m["lat"], m["lon"] = _pos(b, 57, 85)
        m["course"] = _cog(_u(b, 112, 12))
        m["heading"] = _hdg(_u(b, 124, 9))
        if mt == 19:
            m["name"] = _t(b, 143, 120)
            m["shiptype"] = _u(b, 263, 8)
    elif mt == 21:
        m["name"] = _t(b, 43, 120)
        m["lat"], m["lon"] = _pos(b, 164, 192)
        m["kind"] = "aid"
    elif mt == 24:
        part = _u(b, 38, 2)
        if part == 0:
            m["name"] = _t(b, 40, 120)
        elif part == 1:
            m["shiptype"] = _u(b, 40, 8)
            m["callsign"] = _t(b, 90, 42)
    else:
        return None
    return {k: v for k, v in m.items() if v not in (None, "")}


def _checksum_ok(line):
    if "*" not in line:
        return True
    body, cs = line[1:].rsplit("*", 1)
    x = 0
    for ch in body:
        x ^= ord(ch)
    try:
        return x == int(cs[:2], 16)
    except ValueError:
        return False


class Assembler:
    """Feeds NMEA lines, returns decoded messages once all parts are in."""

    def __init__(self):
        self._parts = {}

    def feed(self, line):
        line = line.strip()
        i = line.find("!AIVD")
        if i < 0:
            return None
        line = line[i:]
        if not _checksum_ok(line):
            return None
        f = line.split("*")[0].split(",")
        if len(f) < 7:
            return None
        try:
            count, num = int(f[1]), int(f[2])
            fill = int(f[6] or 0)
        except ValueError:
            return None
        payload = f[5]
        if count == 1:
            bits = _bits(payload, fill)
        else:
            key = (f[3], f[4], count)
            got = self._parts.setdefault(key, {})
            got[num] = (payload, fill)
            if len(got) < count:
                return None
            del self._parts[key]
            try:
                bits = "".join(_bits(got[k][0], got[k][1] if k == count else 0)
                               for k in range(1, count + 1))
            except KeyError:
                return None
        try:
            return decode_payload(bits)
        except ValueError:
            return None


def decode(lines):
    """Every message in an iterable of NMEA lines (for the selftest and CLI)."""
    a = Assembler()
    return [m for m in (a.feed(x) for x in lines) if m]


# Headless sample: a small harbour scene near where.FAKE_FIX (Elliott Bay,
# Seattle). Line 1 is the classic type-1 example from the AIVDM documentation
# (MMSI 477553000, moored at 47.58283 -122.34583); the rest are invented
# vessels encoded with pyais, so the preview runs the real decoder. SAMPLE
# never reaches the screen on a device.
SAMPLE = (
    '!AIVDM,1,1,,B,177KQJ5000G?tO`K>RA1wUbN0TKH,0*5C',
    '!AIVDM,2,1,0,A,55N7KvP00001L@gCG;51DLEB1A84@E8000000016?0N<<0000E50@kk@@000,0*68',
    '!AIVDM,2,2,0,A,00000000000,2*24',
    '!AIVDM,1,1,,B,15N7KvPP1hG?lc`K?18<Caj1P000,0*73',
    '!AIVDM,1,1,,A,15M@Os0P2bG?dE@K?fm:?881P000,0*11',
    '!AIVDM,2,1,3,B,55M@Os000001MUS;;3LP588u:0hTpd000000000t7PN::0000<PTQCADU3kP,0*3C',
    '!AIVDM,2,2,3,B,00000000000,2*24',
    '!AIVDM,1,1,,A,B52Lfr@0?Ekr3d6l3WQnkwP00000,0*02',
    '!AIVDM,1,1,,B,H52Lfr@lU=A84h00000000000000,0*53',
    '!AIVDM,1,1,,A,H52LfrDT0000000G46qqii000000,0*54',
    '!AIVDM,1,1,,B,E>k`s@@cRab@87TW:@64ST:0000;Wi7<=`er000000000000000000000000,4*5D',
)


def have_tool():
    return bool(shutil.which("rtl_ais") or os.path.exists("/usr/bin/rtl_ais"))


def draw_off(app, why):
    app.title("spectrum · ships")
    app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
    app.text(0, 98, "plug in the dongle to hear ships", size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("? help · esc back")


def _fit(app, s, width, size):
    if app.text_width(s, size) <= width:
        return s
    while s and app.text_width(s + "…", size) > width:
        s = s[:-1]
    return s + "…"


class Mode:
    def __init__(self, app):
        self.app = app
        self.ships = {}             # mmsi -> merged info
        self.sel = 0
        self.error = None
        self.tool = have_tool() or rtlsdr.FAKE
        self.heard = 0              # messages decoded this session
        self._lock = threading.Lock()
        self._proc = None
        self._since = 0.0
        self._errtail = collections.deque(maxlen=20)
        self._asm = Assembler()
        self.where = WH.Where()

    # ---- lifecycle
    def start(self):
        self.stop()
        self.ships, self.sel, self.error, self.heard = {}, 0, None, 0
        self._since = time.time()
        self._errtail.clear()
        self._asm = Assembler()
        self.where = WH.Where()
        self.where.start()
        if not self.tool:
            return
        if rtlsdr.FAKE:
            for i, line in enumerate(SAMPLE):
                self._ingest(line, now=time.time() - 40 * (len(SAMPLE) - i))
            return
        cmd = ["rtl_ais", "-n", "-g", str(GAIN)]
        try:
            p = rtlsdr.spawn(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             text=True, errors="replace")
            p._holds_dongle = True          # older SDKs don't list rtl_ais yet
            self._proc = p
            threading.Thread(target=self._read, args=(p,), daemon=True).start()
        except Exception:  # noqa: BLE001
            self._proc = None
            self.error = "stopped"

    def stop(self):
        p, self._proc = self._proc, None
        rtlsdr.kill(p)
        self.where.stop()

    def poll(self):
        p = self._proc
        if p is not None and self.error is None and p.poll() is not None:
            self.error = rtlsdr.classify_error("".join(self._errtail)) or "stopped"
        cut = time.time() - FORGET_S
        with self._lock:
            for k in [k for k, s in self.ships.items() if s["t"] < cut]:
                del self.ships[k]

    def _read(self, p):
        try:
            for line in p.stderr:
                if p is not self._proc:
                    return
                if "!AIVD" in line:
                    self._ingest(line)
                else:
                    self._errtail.append(line)
        except (OSError, ValueError):
            pass

    def _ingest(self, line, now=None):
        m = self._asm.feed(line)
        if not m:
            return
        t = time.time() if now is None else now
        with self._lock:
            s = self.ships.setdefault(m["mmsi"], {"mmsi": m["mmsi"], "msgs": 0, "first": t})
            for k, v in m.items():
                if k != "type":
                    s[k] = v
            s["t"] = t
            s["msgs"] += 1
            if m["type"] in (18, 19, 24) and "kind" not in s:
                s["cls"] = "B"
            elif m["type"] in (1, 2, 3, 5):
                s["cls"] = "A"
            self.heard += 1
            if len(self.ships) > MAX_SHIPS:
                del self.ships[min(self.ships, key=lambda k: self.ships[k]["t"])]

    # ---- views
    def rows(self):
        """Vessels, closest first when we know where we are, else newest."""
        fix = self.where.fix()
        with self._lock:
            ships = [dict(s) for s in self.ships.values()]
        for s in ships:
            s["km"] = (WH.distance_km(fix["lat"], fix["lon"], s["lat"], s["lon"])
                       if fix and "lat" in s else None)
        ships.sort(key=lambda s: (s["km"] is None, s["km"] if s["km"] is not None else -s["t"]))
        return ships, fix

    def key(self, k):
        if k.name in ("esc", "del"):
            return True
        if not self.tool:
            return False
        ships, fix = self.rows()
        if k.name in ("down", "j"):
            self.sel = min(self.sel + 1, max(0, len(ships) - 1))
        elif k.name in ("up", "k"):
            self.sel = max(0, self.sel - 1)
        elif k.name == "enter" and ships:
            self._detail(ships[min(self.sel, len(ships) - 1)], fix)
        return False

    def _detail(self, s, fix):
        lines = []
        kind = {"station": "coast station", "aid": "navigation aid"}.get(s.get("kind"))
        what = kind or ship_type(s.get("shiptype")) or "vessel"
        lines.append("%s · MMSI %d%s" % (what, s["mmsi"],
                                          " · class " + s["cls"] if s.get("cls") and not kind else ""))
        if s.get("callsign"):
            lines.append("call sign " + s["callsign"])
        st = NAV_STATUS.get(s.get("status"))
        mv = []
        if st:
            mv.append(st)
        if s.get("speed") is not None:
            mv.append("%.1f kn" % s["speed"])
        if s.get("course") is not None:
            mv.append("course %03d" % round(s["course"]))
        if mv:
            lines.append(" · ".join(mv))
        if "lat" in s:
            lines.append("%.5f, %.5f" % (s["lat"], s["lon"]))
            a = WH.away(fix, s["lat"], s["lon"])
            if a:
                lines.append(a + " of you")
        size = []
        if s.get("length"):
            size.append("%d m long" % s["length"])
        if s.get("beam"):
            size.append("%d m wide" % s["beam"])
        if s.get("draught"):
            size.append("draught %.1f m" % s["draught"])
        if size:
            lines.append(" · ".join(size))
        if s.get("dest"):
            lines.append("bound for " + s["dest"])
        ago = int(time.time() - s["t"])
        lines.append("last heard %s ago · %d message%s" % (
            ("%ds" % ago) if ago < 120 else ("%d min" % (ago // 60)), s["msgs"],
            "" if s["msgs"] == 1 else "s"))
        self.app.message("\n".join(lines), title=(s.get("name") or str(s["mmsi"]))[:22])

    # ---- drawing
    def draw(self):
        app = self.app
        ships, fix = self.rows()
        n = len(ships)
        app.title("spectrum · ships", right="%d heard" % n)
        if not self.tool:
            app.text(0, 74, "rtl_ais is not installed", size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 98, "it is the receiver: run install-ais.sh", size=11,
                     color=cp0.DIM, align="center", width=W)
            app.hint("? help · esc back")
            return
        if self.error:
            why = {"busy": "the dongle is busy", "absent": "the dongle is gone",
                   "permission": "can't open the dongle",
                   "driver": "wrong dongle driver loaded"}.get(self.error, "the receiver stopped")
            app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
            last = (self._errtail[-1].strip() if self._errtail else "")[:48]
            app.text(0, 98, last or "esc and open ships again", size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint("? help · esc back")
            return
        if not ships:
            secs = int(time.time() - self._since)
            app.text(0, 56, "listening, no ships yet", size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 80, "%s · %d:%02d" % (CHANNELS, secs // 60, secs % 60),
                     size=12, color=cp0.MID, align="center", width=W)
            app.text(0, 102, "AIS reaches tens of km over water,", size=11, color=cp0.DIM,
                     align="center", width=W)
            app.text(0, 116, "far less inland: silence is normal there", size=11,
                     color=cp0.DIM, align="center", width=W)
            app.hint("? help · esc back")
            return
        rows = []
        for s in ships:
            name = s.get("name") or str(s["mmsi"])
            kind = {"station": "station", "aid": "buoy"}.get(s.get("kind")) \
                or ship_type(s.get("shiptype"))
            right = []
            if s.get("speed") is not None and not s.get("kind"):
                right.append("%.0f kn" % s["speed"])
            if s["km"] is not None:
                right.append("%s %s" % (WH.fmt_km(s["km"]), WH.compass(
                    WH.bearing_deg(fix["lat"], fix["lon"], s["lat"], s["lon"]))))
            left = _fit(app, name + ("  " + kind if kind else ""), W - 132, 13)
            rows.append((left, " · ".join(right)))
        app.list(rows, min(self.sel, n - 1), size=13)
        app.hint("enter details · ? help · esc back")
