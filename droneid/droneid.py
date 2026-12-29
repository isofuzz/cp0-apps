#!/usr/bin/env python3
"""droneid: spot nearby drones that broadcast their Remote ID.

Most consumer drones are now required to transmit a "Remote ID" -- an open,
unencrypted beacon (OpenDroneID / ASTM F3411) that anyone can receive. It
carries the drone's ID, often its position and altitude, and sometimes the
operator's ID. droneid listens for those beacons over Bluetooth and shows you
what is flying around you.

This is the LISTEN side. It is the opposite of the `drone` app, which CONTROLS a
drone -- droneid never transmits, connects, or commands anything. It just reads
the beacons every compliant drone is already shouting.

  idle      what this does, and "space to watch"
  watching  how many drones are in range, each with its ID and signal
  detail    enter on a drone: ID, type, operator ID, position/altitude, and from
            the System message the operator's position, the operating area and
            the EU classification; up/down steps through the drones
  ? help    the idea in plain words, with the ethics line
  v         the raw beacon: every message received, as hex, with its fields

Coverage: Remote ID also rides on Wi-Fi (Beacon vendor tags / NAN), but that
needs a monitor-mode adapter and is NOT wired up yet -- this version reads the
Bluetooth path only, which is what the Zero's built-in radio can hear. The
Wi-Fi path is a documented TODO.

Nothing here draws; main.py and cli.py import it. Headless without CP0_REAL a
sample drone broadcasting a real OpenDroneID message pack stands in.
"""
import os
import sys
import threading
import time

_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import blescan

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

POLL = 0.6
STALE = 20.0        # forget a drone not heard for this long

# OpenDroneID / ASTM F3411 constants.
ODID_UUID_PREFIX = "0000fffa"       # Service Data UUID 0xFFFA (full 128-bit form)
ODID_APP_CODE = 0x0D                 # the AD "application code" that leads ODID data
ODID_CID = 0xFFFA                    # company id some legacy encoders use in mfg data
MSG_LEN = 25

# UA (unmanned aircraft) type, the low nibble of the Basic ID message's 2nd byte.
UA_TYPES = {
    0: "None/Unknown", 1: "Aeroplane", 2: "Multirotor", 3: "Gyroplane",
    4: "Hybrid Lift", 5: "Ornithopter", 6: "Glider", 7: "Kite",
    8: "Free Balloon", 9: "Captive Balloon", 10: "Airship",
    11: "Parachute", 12: "Rocket", 13: "Tethered", 14: "Ground Obstacle",
    15: "Other",
}


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def mode():
    return "sample" if _fake() else "real"


# ---------------------------------------------------------------- ODID parsing
def _s32le(b):
    return int.from_bytes(b, "little", signed=True)


def _u16le(b):
    return int.from_bytes(b, "little", signed=False)


def _ascii(b):
    return b.split(b"\x00")[0].decode("ascii", "replace").strip()


def _alt(b):
    """ODID altitude encoding: uint16 LE, 0.5 m steps from -1000 m; 0 = unknown."""
    v = _u16le(b)
    return round(v / 2.0 - 1000, 1) if v else None


MSG_NAMES = {0: "basic id", 1: "location", 2: "auth", 3: "self id", 4: "system",
             5: "operator id"}
OP_LOC_TYPES = {0: "take-off point", 1: "live gps", 2: "fixed"}
EU_CATEGORY = {1: "open", 2: "specific", 3: "certified"}
ODID_EPOCH = 1546300800              # System timestamps: seconds since 2019-01-01 UTC


def _parse_system(m, out):
    """System message (type 4, ASTM F3411-22a / opendroneid-core-c layout):
    byte 1 = classification type (bits 4-2) | operator location type (bits 1-0),
    2-5 operator lat, 6-9 lon (int32 LE, 1e-7 deg), 10-11 area count, 12 area
    radius (x10 m), 13-14 area ceiling, 15-16 area floor, 17 EU category (high
    nibble) | EU class (low), 18-19 operator altitude, 20-23 timestamp."""
    out["op_loc_type"] = OP_LOC_TYPES.get(m[1] & 0x03, "?")
    lat, lon = _s32le(m[2:6]) / 1e7, _s32le(m[6:10]) / 1e7
    if (lat or lon) and abs(lat) <= 90 and abs(lon) <= 180:
        out["op_lat"], out["op_lon"] = round(lat, 6), round(lon, 6)
    count, radius = _u16le(m[10:12]), m[12] * 10
    if count or radius:
        out["area_count"], out["area_radius"] = count, radius
        for k, b in (("area_ceiling", m[13:15]), ("area_floor", m[15:17])):
            a = _alt(b)
            if a is not None:
                out[k] = a
    if (m[1] >> 2) & 0x07 == 1:                       # EU classification
        cat, cls = m[17] >> 4, m[17] & 0x0F
        out["eu_class"] = "%s%s" % (EU_CATEGORY.get(cat, "undeclared"),
                                    " · class C%d" % (cls - 1) if 1 <= cls <= 7 else "")
    a = _alt(m[18:20])
    if a is not None:
        out["op_alt"] = a
    ts = _u32le(m[20:24])
    if ts:
        out["sys_time"] = ODID_EPOCH + ts


def _u32le(b):
    return int.from_bytes(b, "little", signed=False)


def _parse_message(m, out):
    """Parse one 25-byte ODID message into out. Covers Basic ID (0), Location (1),
    Self ID (3), System (4) and Operator ID (5); Auth (2) is kept raw only. Every
    message's bytes go into out["msgs"][name] as spaced hex for the raw view."""
    if len(m) < 2:
        return
    mtype = m[0] >> 4
    if mtype in MSG_NAMES and len(m) >= MSG_LEN:
        out.setdefault("msgs", {})[MSG_NAMES[mtype]] = m.hex(" ").upper()
    if mtype == 0 and len(m) >= 22:                 # Basic ID
        out["ua_type"] = UA_TYPES.get(m[1] & 0x0F, "?")
        uasid = _ascii(m[2:22])
        if uasid:
            out["id"] = uasid
    elif mtype == 1 and len(m) >= 24:               # Location / Vector
        mult = m[1] & 0x01
        ew = (m[1] >> 1) & 0x01
        out["heading"] = m[2] + (180 if ew else 0)
        sp = m[3]
        out["speed"] = round(sp * 0.25 if mult == 0 else (255 * 0.25 + sp * 0.75), 1)
        lat = _s32le(m[5:9]) / 1e7
        lon = _s32le(m[9:13]) / 1e7
        if lat or lon:
            out["lat"] = round(lat, 6)
            out["lon"] = round(lon, 6)
        galt = _u16le(m[15:17])
        if galt:
            out["alt"] = round(galt / 2.0 - 1000, 1)
    elif mtype == 3 and len(m) >= 25:               # Self ID: a free-text description
        desc = _ascii(m[2:25])
        if desc:
            out["self_id"] = desc
    elif mtype == 4 and len(m) >= 24:               # System
        _parse_system(m, out)
    elif mtype == 5 and len(m) >= 22:               # Operator ID
        opid = _ascii(m[2:22])
        if opid:
            out["operator_id"] = opid


def parse_odid(data):
    """A Service Data (UUID 0xFFFA) value, or a manufacturer-data payload, ->
    a dict of the fields we could read, or None if it is not ODID. Handles both a
    single legacy message and a BT5 message pack. Pure."""
    b = bytes(data or b"")
    if len(b) >= 2 and b[0] == ODID_APP_CODE:       # app code + message counter
        b = b[2:]
    if not b:
        return None
    out = {}
    if (b[0] >> 4) == 0xF:                           # message pack
        size = b[1] if len(b) > 1 else MSG_LEN
        nmsg = b[2] if len(b) > 2 else 0
        off = 3
        for _ in range(nmsg):
            _parse_message(b[off:off + size], out)
            off += size
    else:
        _parse_message(b[:MSG_LEN], out)
    return out or None


def drone_from_device(d):
    """A blescan device dict -> an accumulated drone dict, or None if it carries
    no Remote ID. Looks in Service Data for UUID 0xFFFA and in manufacturer data
    with the ODID company id."""
    payloads = []
    for uuid, val in (d.get("service_data") or {}).items():
        if uuid.startswith(ODID_UUID_PREFIX) or uuid == "fffa":
            payloads.append(val)
    for cid, val in (d.get("mfg") or {}).items():
        if int(cid) == ODID_CID:
            payloads.append(val)
    found = {}
    for p in payloads:
        r = parse_odid(p)
        if r:
            msgs = dict(found.get("msgs", {}), **r.pop("msgs", {}))
            found.update(r)
            if msgs:
                found["msgs"] = msgs
    if not found:
        return None
    found["address"] = d.get("address", "")
    found["rssi"] = d.get("rssi")
    return found


# ---------------------------------------------------------------- sample data
def _mk_message(mtype, body):
    m = bytearray(MSG_LEN)
    m[0] = (mtype & 0x0F) << 4
    m[1:1 + len(body)] = body
    return bytes(m)


def _sample_service_data():
    """Build a genuine OpenDroneID BLE Service Data value for a multirotor at a
    known spot, as a 4-message pack (Basic ID, Location, System, Operator ID).
    The parser round-trips this, so the sample exercises the real decode path."""
    basic = bytearray(24)
    basic[0] = (1 << 4) | 2                           # ID type 1 (serial), UA type 2
    sid = b"1581F4A7B9C2D3E4F5A6"[:20]
    basic[1:1 + len(sid)] = sid
    loc = bytearray(24)
    loc[0] = 0x00                                      # flags: speed mult 0, E segment
    loc[1] = 90                                        # track direction
    loc[2] = 40                                        # speed 40*0.25 = 10 m/s
    loc[3] = 0
    loc[4:8] = (377749000).to_bytes(4, "little", signed=True)   # lat 37.7749
    loc[8:12] = (-1224194000 & 0xFFFFFFFF).to_bytes(4, "little")  # lon -122.4194
    loc[14:16] = (2200).to_bytes(2, "little")         # geodetic alt (100+1000)*2
    oid = bytearray(24)
    opid = b"FA3DTA9KV7XM234"[:20]
    oid[1:1 + len(opid)] = opid
    sysm = bytearray(24)                               # body = message bytes 1..24
    sysm[0] = (1 << 2) | 0                             # EU classification, take-off point
    sysm[1:5] = (377739000).to_bytes(4, "little", signed=True)    # operator 37.7739
    sysm[5:9] = (-1224184000 & 0xFFFFFFFF).to_bytes(4, "little")  # -122.4184
    sysm[9:11] = (1).to_bytes(2, "little")             # one aircraft
    sysm[11] = 50                                      # radius 500 m
    sysm[12:14] = (2240).to_bytes(2, "little")         # ceiling 120 m
    sysm[14:16] = (2000).to_bytes(2, "little")         # floor 0 m
    sysm[16] = (1 << 4) | 2                            # open category, class C1
    sysm[17:19] = (2000).to_bytes(2, "little")         # operator at 0 m
    sysm[19:23] = (250000000).to_bytes(4, "little")    # a timestamp in late 2026
    pack = bytes([0xF0, MSG_LEN, 4]) + _mk_message(0, basic) + _mk_message(1, loc) \
        + _mk_message(4, sysm) + _mk_message(5, oid)
    return bytes([ODID_APP_CODE, 0x00]) + pack        # app code + counter + pack


def sample_devices():
    """One drone broadcasting Remote ID, plus an ordinary phone (ignored)."""
    return [
        {"address": "D1:0E:CA:FE:00:01", "addr_type": "random", "rssi": -58,
         "name": "", "mfg": {}, "uuids": [],
         "service_data": {ODID_UUID_PREFIX + "-0000-1000-8000-00805f9b34fb":
                          _sample_service_data()}},
        {"address": "3C:5C:C4:A1:22:0B", "addr_type": "public", "rssi": -61,
         "name": "Pixel 7", "mfg": {0x00E0: b"\x01\x0a"}, "uuids": [],
         "service_data": {}},
    ]


# ---------------------------------------------------------------- watcher
class Watcher:
    """Reads BLE adverts on a thread, accumulates each drone's Remote ID fields
    across beacons, and exposes status() to the GUI."""

    def __init__(self):
        self.fake = _fake()
        self.scanner = None
        self.err = ""
        self.drones = {}           # address -> accumulated drone dict
        self.scans, self.last = 0, 0.0
        self._lock = threading.Lock()
        self._stop = False
        self._wake = threading.Event()

    def start(self):
        self._stop = False
        if not self.fake:
            self.scanner = blescan.Scanner()
            if not self.scanner.start():
                self.err = self.scanner.error or "no BlueZ adapter"
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self._stop:
            now = time.time()
            devs = sample_devices() if self.fake else (
                self.scanner.snapshot() if self.scanner else [])
            if self.scanner is not None:
                self.err = self.scanner.error or ""
            with self._lock:
                for d in devs:
                    dr = drone_from_device(d)
                    if not dr:
                        continue
                    addr = dr["address"]
                    acc = self.drones.get(addr, {})
                    msgs = dict(acc.get("msgs", {}), **dr.pop("msgs", {}))
                    acc.update({k: v for k, v in dr.items() if v is not None})
                    acc["msgs"] = msgs
                    acc["last_seen"] = now
                    self.drones[addr] = acc
                for addr in list(self.drones):
                    if now - self.drones[addr].get("last_seen", now) > STALE:
                        del self.drones[addr]
                self.scans += 1
                self.last = now
            self._wake.wait(POLL)
            self._wake.clear()

    def status(self):
        with self._lock:
            drones = sorted(self.drones.values(),
                            key=lambda x: (x.get("rssi") is None, -(x.get("rssi") or -999)))
            return {"drones": drones, "err": self.err, "scans": self.scans,
                    "count": len(drones), "mode": mode()}

    def stop(self):
        self._stop = True
        self._wake.set()
        if self.scanner is not None:
            self.scanner.stop()


if __name__ == "__main__":
    for d in sample_devices():
        dr = drone_from_device(d)
        if dr:
            print("DRONE", dr)
