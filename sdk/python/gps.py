#!/usr/bin/env python3
"""gps.py: a small background GPS reader: gpsd, a USB GPS, or the LoRa cap's UART.

A daemon thread keeps the latest fix, so a UI can read `.fix` every frame
without blocking. Nothing here draws. Where the fix comes from, first that works:

  1. gpsd on 127.0.0.1:2947 (?WATCH json) when it answers and holds a receiver.
     gpsd owns that port then, so we never race it for the device.
  2. a USB GPS that serialdev recognises (u-blox VK-162/172 and friends, a
     PL2303 puck), at its table baud, then 9600/4800/38400/115200 until NMEA
     shows up. Bare CP210x/CH340 bridges are skipped: opening one resets an
     ESP32 mesh node. Put those on gpsd or set GPS_PORT.
  3. the Cap LoRa-1262's GPS on /dev/ttyS0 at 115200, unless gpsd holds it.
  With nothing found it looks again every few seconds (a puck plugged in later).

Overrides: GPS_PORT (env CP0_GPS_PORT or ~/.config/cp0/settings) pins one port,
GPS_BAUD its baud. Gps(port=...) does the same; Gps(source="gpsd"|"serial")
limits the search. Only GGA/RMC NMEA and gpsd TPV/SKY are parsed.

FAKE gate (same as the radios): headless with no CP0_REAL serves one sample fix
so the chat header and 'send location' render in a preview without hardware.

    f = Gps(); f.start()
    ... f.fix -> {"lat","lon","sats","alt","quality","time"} or None ...
    ... f.source -> "gpsd" | "/dev/ttyACM0" | "/dev/ttyS0" | "" ...
    f.stop()

Untested on hardware: USB pucks and the gpsd path (built against gpsd's JSON
docs and fake sockets). The ttyS0 NMEA path is the one used before.

    python3 gps.py selftest      # source order + parsers, no hardware
"""
import json
import os
import socket
import threading
import time

try:
    import cp0
    _HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

try:
    import serialdev
except Exception:  # noqa: BLE001
    serialdev = None

GPSD_ADDR = ("127.0.0.1", 2947)
GPSD_WATCH = b'?WATCH={"enable":true,"json":true};\n'
CAP_PORT, CAP_BAUD = "/dev/ttyS0", 115200     # the Cap LoRa-1262's GPS
USB_BAUDS = (9600, 4800, 38400, 115200)        # tried after the table's own baud
PROBE_S = 3.0                                   # silence per baud before giving up on it
LOST_S = 10.0                                   # silence that drops a working port
RETRY_S = 5.0                                   # look again after nothing worked

PORT = os.environ.get("CP0_GPS_PORT", CAP_PORT)   # kept for old callers
BAUD = CAP_BAUD


def _setting(name):
    if cp0 is not None:
        try:
            return cp0.setting(name)
        except Exception:  # noqa: BLE001
            pass
    return os.environ.get("CP0_" + name)


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return _HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()

_FAKE_FIX = {"lat": 40.74128, "lon": -73.98902, "sats": 9, "alt": 17.0,
             "quality": 1, "time": "sample"}


# ---------------------------------------------------------------- NMEA parsing
def _checksum_ok(line):
    """NMEA line '$....*HH': the XOR of everything between $ and * equals HH."""
    if "*" not in line or not line.startswith("$"):
        return True                       # tolerate sources without a checksum
    body, _, cs = line[1:].partition("*")
    try:
        want = int(cs[:2], 16)
    except ValueError:
        return False
    got = 0
    for ch in body:
        got ^= ord(ch)
    return got == want


def _dm_to_deg(dm, hemi):
    """'ddmm.mmmm' / 'dddmm.mmmm' + hemisphere -> signed decimal degrees."""
    if not dm or "." not in dm:
        return None
    dot = dm.index(".")
    deg = int(dm[:dot - 2] or "0")
    minutes = float(dm[dot - 2:])
    val = deg + minutes / 60.0
    return -val if hemi in ("S", "W") else val


def parse_gga(fields):
    """$--GGA,time,lat,N,lon,E,qual,sats,hdop,alt,M,... -> dict or None."""
    if len(fields) < 10:
        return None
    try:
        qual = int(fields[6] or 0)
    except ValueError:
        qual = 0
    if qual == 0:                         # no fix
        return None
    lat = _dm_to_deg(fields[2], fields[3])
    lon = _dm_to_deg(fields[4], fields[5])
    if lat is None or lon is None:
        return None
    try:
        sats = int(fields[7] or 0)
    except ValueError:
        sats = 0
    try:
        alt = float(fields[9]) if fields[9] else None
    except ValueError:
        alt = None
    return {"lat": lat, "lon": lon, "sats": sats, "alt": alt,
            "quality": qual, "time": _hhmmss(fields[1])}


def parse_rmc(fields):
    """$--RMC,time,status,lat,N,lon,E,... -> dict or None (status must be 'A')."""
    if len(fields) < 7 or fields[2] != "A":
        return None
    lat = _dm_to_deg(fields[3], fields[4])
    lon = _dm_to_deg(fields[5], fields[6])
    if lat is None or lon is None:
        return None
    return {"lat": lat, "lon": lon, "sats": None, "alt": None,
            "quality": 1, "time": _hhmmss(fields[1])}


def _hhmmss(t):
    """NMEA 'hhmmss.ss' -> 'hh:mm:ss' (UTC), or '' if unparsable."""
    if not t or len(t) < 6:
        return ""
    return "%s:%s:%s" % (t[0:2], t[2:4], t[4:6])


def parse_line(line):
    """One NMEA line -> a fix dict (GGA or RMC) or None."""
    line = line.strip()
    if not line.startswith("$") or not _checksum_ok(line):
        return None
    fields = line.split("*")[0].split(",")
    tag = fields[0][3:] if len(fields[0]) >= 6 else fields[0]
    if tag == "GGA":
        return parse_gga(fields)
    if tag == "RMC":
        return parse_rmc(fields)
    return None


# ---------------------------------------------------------------- formatting
def fmt_fix(fix):
    """A fix dict -> a short header string, e.g. '40.7413,-73.9890 9sat'."""
    if not fix:
        return "no fix"
    s = "%.4f,%.4f" % (fix["lat"], fix["lon"])
    if fix.get("sats"):
        s += " %dsat" % fix["sats"]
    return s


def fix_message(fix):
    """A fix dict -> a one-line message body to transmit, or None."""
    if not fix:
        return None
    msg = "my location: %.5f, %.5f" % (fix["lat"], fix["lon"])
    if fix.get("alt") is not None:
        msg += " (%.0fm)" % fix["alt"]
    msg += " maps.google.com/?q=%.5f,%.5f" % (fix["lat"], fix["lon"])
    return msg


# ---------------------------------------------------------------- gpsd
def parse_gpsd(obj, sats=None):
    """One gpsd JSON object -> a fix dict (TPV with mode >= 2) or None. `sats`
    is the latest used-satellite count from SKY."""
    if obj.get("class") != "TPV" or (obj.get("mode") or 0) < 2:
        return None
    if obj.get("lat") is None or obj.get("lon") is None:
        return None
    t = str(obj.get("time") or "")
    return {"lat": obj["lat"], "lon": obj["lon"], "sats": sats,
            "alt": obj.get("altMSL", obj.get("alt")),
            "quality": 2 if obj.get("status") == 2 else 1,
            "time": t[11:19] if len(t) >= 19 else "",
            "track": obj.get("track"), "speed": obj.get("speed")}


def sky_sats(obj):
    """gpsd SKY -> satellites used, or None."""
    if obj.get("uSat") is not None:
        return obj["uSat"]
    sats = obj.get("satellites")
    return sum(1 for x in sats if x.get("used")) if sats else None


def gpsd_open(addr=GPSD_ADDR, timeout=1.5, connect=None):
    """Connect to gpsd and turn on the JSON watch. -> (sock, devices, rest) or
    None when nothing answers. devices: the receiver paths gpsd holds (from its
    DEVICES reply); rest: bytes already read past that reply."""
    connect = connect or socket.create_connection
    try:
        s = connect(addr, timeout=timeout)
    except OSError:
        return None
    try:
        s.settimeout(timeout)
        s.sendall(GPSD_WATCH)
        buf, devices, end = b"", None, time.time() + timeout
        while devices is None and time.time() < end:
            try:
                chunk = s.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf and devices is None:
                ln, buf = buf.split(b"\n", 1)
                try:
                    o = json.loads(ln)
                except ValueError:
                    continue
                if o.get("class") == "DEVICES":
                    devices = [d.get("path") for d in o.get("devices") or [] if d.get("path")]
        return s, (devices or []), buf
    except OSError:
        try:
            s.close()
        except OSError:
            pass
        return None


# ---------------------------------------------------------------- where from
def _same(a, b):
    return os.path.realpath(a) == os.path.realpath(b)


def plan(gpsd_devices, usb, explicit=None, explicit_baud=None, source="auto",
         cap_port=CAP_PORT, cap_present=True):
    """Pure: the sources to try, in order: [("gpsd", None, ()) | ("serial", port,
    (baud, ...))]. gpsd_devices: None = gpsd not answering, else the paths it
    holds. usb: serialdev port dicts of kind gps, best first."""
    if explicit:
        if explicit_baud:
            bauds = (explicit_baud,)
        elif _same(explicit, cap_port):
            bauds = (CAP_BAUD,)
        else:
            bauds = USB_BAUDS
        return [("serial", explicit, tuple(bauds))]
    held = list(gpsd_devices or [])
    out = []
    if source in ("auto", "gpsd") and held:
        out.append(("gpsd", None, ()))
    if source == "gpsd":
        return out or ([("gpsd", None, ())] if gpsd_devices is not None else [])
    for p in usb or []:
        if any(_same(p["dev"], h) for h in held):
            continue
        first = p.get("baud") or USB_BAUDS[0]
        out.append(("serial", p["dev"], (first,) + tuple(b for b in USB_BAUDS if b != first)))
    if cap_present and not any(_same(cap_port, h) for h in held):
        out.append(("serial", cap_port, (CAP_BAUD,)))
    if source == "auto" and gpsd_devices is not None and not held:
        out.append(("gpsd", None, ()))           # gpsd up, no receiver yet: wait on it
    return out


# ---------------------------------------------------------------- reader
class Gps:
    """Background reader. .fix is the latest fix dict (or None), .source where
    it comes from, .error why there is none. Start it once; stop it when leaving."""

    def __init__(self, port=None, source="auto", baud=None):
        self.port = port or _setting("GPS_PORT") or None
        try:
            self.baud = int(baud or _setting("GPS_BAUD") or 0) or None
        except ValueError:
            self.baud = None
        self.want = source if source in ("auto", "gpsd", "serial") else "auto"
        self.source = ""
        self.fix = None
        self.error = None
        self._stop = threading.Event()
        self._thread = None
        self._sock = None
        self._last_rx = 0.0

    def start(self):
        if self._thread is not None:
            return
        if FAKE:
            self.fix = dict(_FAKE_FIX)
            self.source = "sample"
            self._last_rx = time.time()
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    # -- I/O hooks (the selftest swaps these for fakes)
    def _gpsd_open(self):
        return gpsd_open()

    def _usb_gps(self):
        if serialdev is None:
            return []
        try:
            return serialdev.find_all("gps")
        except Exception:  # noqa: BLE001
            return []

    def _cap_present(self):
        return os.path.exists(CAP_PORT)

    def _open_serial(self, port, baud):
        import serial  # pyserial; device only
        return serial.Serial(port, baud, timeout=1.0)

    # -- the loop
    def plan_now(self):
        """(steps, gpsd connection or None) for the current state of the device."""
        g = None
        if not self.port and self.want in ("auto", "gpsd"):
            g = self._gpsd_open()
        steps = plan(None if g is None else g[1],
                     [] if (self.port or self.want == "gpsd") else self._usb_gps(),
                     explicit=self.port, explicit_baud=self.baud, source=self.want,
                     cap_present=self._cap_present())
        return steps, g

    def _run(self):
        while not self._stop.is_set():
            steps, g = self.plan_now()
            tried = []
            for kind, port, bauds in steps:
                if self._stop.is_set():
                    break
                if kind == "gpsd":
                    g = g or self._gpsd_open()
                    if g is not None:
                        self._read_gpsd(*g)
                        g = None
                    tried.append("gpsd")
                else:
                    if g is not None:
                        self._close(g[0])
                        g = None
                    self._read_serial(port, bauds)
                    tried.append(os.path.basename(port))
            if g is not None:
                self._close(g[0])
            if self._stop.is_set():
                break
            self.source = ""
            if not steps:
                self.error = "no gps: gpsd off, no USB GPS, no %s" % CAP_PORT
            elif not self.fresh():
                self.error = self.error or "no fix from %s" % ", ".join(tried)
            self._stop.wait(RETRY_S)

    @staticmethod
    def _close(s):
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass

    def _got(self, fix, source):
        self.fix = fix
        self.source = source
        self.error = None
        self._last_rx = time.time()

    def _read_gpsd(self, sock, devices, rest):
        """Stream gpsd until stop or the connection drops."""
        self._sock = sock
        self.source = "gpsd"
        sats, buf = None, rest
        try:
            sock.settimeout(1.0)
            while not self._stop.is_set():
                while b"\n" in buf:
                    ln, buf = buf.split(b"\n", 1)
                    try:
                        o = json.loads(ln)
                    except ValueError:
                        continue
                    if o.get("class") == "SKY":
                        sats = sky_sats(o)
                        if self.fix is not None and sats is not None:
                            self.fix = dict(self.fix, sats=sats)
                    else:
                        fix = parse_gpsd(o, sats)
                        if fix:
                            self._got(fix, "gpsd")
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
        except OSError as e:
            if not self._stop.is_set():
                self.error = "gpsd: %s" % e
        finally:
            self._sock = None
            self._close(sock)

    def _read_serial(self, port, bauds):
        """Read NMEA from `port`, trying each baud until a valid sentence shows
        up within PROBE_S; then keep reading until LOST_S of silence or stop."""
        for baud in bauds:
            if self._stop.is_set():
                return
            try:
                ser = self._open_serial(port, baud)
            except Exception as e:  # noqa: BLE001
                self.error = "%s: %s" % (port, e)
                return                        # absent / busy: other bauds won't help
            try:
                heard, deadline = False, time.time() + PROBE_S
                while not self._stop.is_set() and time.time() < deadline:
                    try:
                        line = ser.readline().decode("ascii", "ignore").strip()
                    except Exception:  # noqa: BLE001
                        break
                    if not (line.startswith("$G") and "," in line and "*" in line
                            and _checksum_ok(line)):
                        continue
                    if not heard:
                        heard = True
                        self.source = port
                    deadline = time.time() + LOST_S
                    fix = parse_line(line)
                    if fix:
                        self._got(fix, port)
                if heard:
                    return                    # it was a GPS and went quiet: re-plan
            finally:
                self._close(ser)

    def fresh(self, max_age=10.0):
        """True if we have a fix heard within max_age seconds."""
        return self.fix is not None and (FAKE or time.time() - self._last_rx < max_age)

    def stop(self):
        self._stop.set()
        s = self._sock
        if s is not None:
            self._close(s)
        t = self._thread
        self._thread = None
        if t is not None:
            t.join(timeout=1.5)


# ---------------------------------------------------------------- selftest
def _nmea(body):
    cs = 0
    for ch in body:
        cs ^= ord(ch)
    return "$%s*%02X" % (body, cs)


class _FakeSock:
    """Plays back canned gpsd lines; records what was sent."""

    def __init__(self, lines):
        self.data = b"".join(json.dumps(x).encode() + b"\n" for x in lines)
        self.sent = b""
        self.closed = False

    def settimeout(self, t):
        pass

    def sendall(self, b):
        self.sent += b

    def recv(self, n):
        chunk, self.data = self.data[:n], self.data[n:]
        return chunk

    def close(self):
        self.closed = True


class _FakeSerial:
    def __init__(self, lines):
        self.lines = [ln.encode() + b"\r\n" for ln in lines]

    def readline(self):
        if self.lines:
            return self.lines.pop(0)
        time.sleep(0.01)
        return b""

    def close(self):
        pass


def selftest():
    global PROBE_S, LOST_S
    ok = True

    def ck(name, cond):
        nonlocal ok
        print("%s  %s" % ("ok  " if cond else "FAIL", name))
        ok = ok and bool(cond)

    puck = {"dev": "/dev/ttyACM1", "baud": 9600, "kind": "gps"}
    pl = {"dev": "/dev/ttyUSB3", "baud": 4800, "kind": "generic-usb-serial", "maybe": True}
    S = lambda steps: [(k, p) for k, p, _ in steps]          # noqa: E731

    # source order
    ck("gpsd with a receiver comes first",
       S(plan(["/dev/ttyS0"], [puck]))[0] == ("gpsd", None))
    ck("gpsd holding ttyS0: never open ttyS0 ourselves",
       ("serial", CAP_PORT) not in S(plan(["/dev/ttyS0"], [puck])))
    ck("gpsd holding the puck: skip it",
       ("serial", "/dev/ttyACM1") not in S(plan(["/dev/ttyACM1"], [puck])))
    ck("gpsd down: puck, then ttyS0",
       S(plan(None, [puck])) == [("serial", "/dev/ttyACM1"), ("serial", CAP_PORT)])
    ck("puck starts at its table baud", plan(None, [pl])[0][2][0] == 4800)
    ck("ttyS0 at 115200", plan(None, [])[-1][2] == (115200,))
    ck("gpsd up but empty: serial first, gpsd last",
       S(plan([], [puck])) == [("serial", "/dev/ttyACM1"), ("serial", CAP_PORT), ("gpsd", None)])
    ck("no cap, no gpsd, no puck: nothing", plan(None, [], cap_present=False) == [])
    ck("explicit port wins over all", S(plan(["/dev/ttyS0"], [puck], explicit="/dev/ttyUSB9"))
       == [("serial", "/dev/ttyUSB9")])
    ck("explicit ttyS0 at 115200", plan(None, [], explicit="/dev/ttyS0")[0][2] == (115200,))
    ck("explicit baud kept", plan(None, [], explicit="/dev/ttyUSB9", explicit_baud=4800)[0][2] == (4800,))
    ck("source=serial never lists gpsd",
       all(k != "gpsd" for k, _ in S(plan([], [puck], source="serial"))))
    ck("source=gpsd with gpsd down: nothing", plan(None, [puck], source="gpsd") == [])

    # parsers
    gga = _nmea("GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,")
    f = parse_line(gga)
    ck("NMEA GGA", f and abs(f["lat"] - 48.1173) < 1e-3 and f["sats"] == 8)
    ck("bad checksum dropped", parse_line(gga[:-2] + "00") is None)
    tpv = {"class": "TPV", "mode": 3, "lat": 51.5, "lon": -0.12, "altMSL": 20.0,
           "time": "2026-12-26T10:11:12.000Z", "speed": 1.5, "track": 90.0}
    f = parse_gpsd(tpv, sats=7)
    ck("gpsd TPV", f and f["lat"] == 51.5 and f["alt"] == 20.0 and f["time"] == "10:11:12"
       and f["sats"] == 7)
    ck("gpsd TPV mode 1 = no fix", parse_gpsd(dict(tpv, mode=1)) is None)
    ck("gpsd SKY uSat", sky_sats({"class": "SKY", "uSat": 5}) == 5)
    ck("gpsd SKY used count", sky_sats({"satellites": [{"used": True}, {"used": False}]}) == 1)

    # gpsd handshake over a fake socket
    lines = [{"class": "VERSION", "release": "3.25"},
             {"class": "DEVICES", "devices": [{"path": "/dev/ttyS0"}]},
             {"class": "WATCH", "enable": True}, {"class": "SKY", "uSat": 6}, tpv]
    sock = _FakeSock(lines)
    g = gpsd_open(connect=lambda addr, timeout: sock)
    ck("gpsd_open sends WATCH", sock.sent == GPSD_WATCH)
    ck("gpsd_open reads DEVICES", g and g[1] == ["/dev/ttyS0"])

    def refused(addr, timeout):
        raise ConnectionRefusedError(111, "refused")
    ck("gpsd down -> None", gpsd_open(connect=refused) is None)

    # the reader end to end, fakes for every I/O hook
    class T(Gps):
        def __init__(self, gpsd_lines=None, usb=(), serial_lines=None, **kw):
            super().__init__(**kw)
            self.gl, self.usb, self.sl, self.opened = gpsd_lines, list(usb), serial_lines or {}, []

        def _gpsd_open(self):
            if self.gl is None:
                return None
            return gpsd_open(connect=lambda a, timeout: _FakeSock(self.gl))

        def _usb_gps(self):
            return self.usb

        def _cap_present(self):
            return True

        def _open_serial(self, port, baud):
            self.opened.append((port, baud))
            if (port, baud) not in self.sl:
                if port not in [p for p, _ in self.sl]:
                    raise OSError("no such port")
                return _FakeSerial(["garbage"])
            return _FakeSerial(self.sl[(port, baud)])

    PROBE_S, LOST_S = 0.1, 0.1
    t = T(gpsd_lines=lines)
    steps, conn = t.plan_now()
    t._read_gpsd(*conn)
    ck("reader: fix from gpsd", t.fix and t.fix["lat"] == 51.5 and t.fix["sats"] == 6)
    ck("reader: source gpsd", t.source == "gpsd")
    t = T(usb=[pl], serial_lines={("/dev/ttyUSB3", 9600): [gga]})
    steps, conn = t.plan_now()
    ck("reader: gpsd down -> puck first", steps[0][1] == "/dev/ttyUSB3" and conn is None)
    t._read_serial(steps[0][1], steps[0][2])
    ck("reader: auto-baud 4800 -> 9600", t.opened[:2] == [("/dev/ttyUSB3", 4800), ("/dev/ttyUSB3", 9600)])
    ck("reader: fix from puck", t.fix and t.source == "/dev/ttyUSB3")
    PROBE_S, LOST_S = 3.0, 10.0
    print("gps selftest %s" % ("OK" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        raise SystemExit(selftest())
    g = Gps()
    if not FAKE:
        steps, conn = g.plan_now()
        if conn:
            g._close(conn[0])
        print("plan:", steps)
    g.start()
    for _ in range(20):
        time.sleep(0.5)
        if g.fix:
            break
    print(g.source or "-", fmt_fix(g.fix), g.error or "")
    g.stop()
