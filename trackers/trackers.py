#!/usr/bin/env python3
"""trackers.py: UI-free logic for the trackers app.

trackers answers one question: is a Bluetooth tracker staying near me? It never
transmits. It listens to the BLE advertisements the adapter already hears (the
scanning itself is btscan.py, a passive BlueZ poller) and, round after round,
keeps a record of every device: when it first showed up, when it was last
heard, in how many rounds, and how strong it was. A device that stays close to
you for minutes while you move around is a candidate for a tracker planted on
you or your bag.

Three pieces live here:

  Sweep     the rolling-window bookkeeping and the FOLLOWING verdict. It takes
            (devices, timestamp) per round, so it is deterministic and testable.
  Movement  did YOU move? Fed (timestamp, bssid set, optional GPS fix) about
            once a minute; pure bookkeeping, no I/O.
  Feeder    where the rounds come from: the real BlueZ scanner (plus an nmcli
            Wi-Fi scan and the LoRa-cap GPS for movement) on a device, or a
            built-in sample when headless without CP0_REAL. The sample never
            touches Bluetooth, Wi-Fi or a serial port.

How a device is judged, over the last WINDOW_S seconds:
  following  present for FOLLOW_S seconds (less for a known tracker type), in
             at least 60% of the rounds since it appeared, signal steady and
             not weak, heard in the latest rounds, AND you moved while it was
             with you (see below).
  watch      heard for a while but not yet enough to call, or it would be
             following but you have not moved.
  passing    everything else (people walking by, fixed beacons).

Movement. Sitting at home next to a neighbour's beacon looks, by time alone,
exactly like being followed. So a "place" fingerprint is taken every
MOVE_SCAN_S: the set of Wi-Fi BSSIDs around you (weak ones left out). How far
you moved between two scans is 1 - Jaccard(place A, place B). Only scans taken
while the device was being heard count (so walking off without it and coming
back is not "moving with it"), and a change has to hold for two scans in a row
(one odd scan is noise). You moved with it when, against the first scan after
it showed up, MOVED_CHURN of the APs changed, or GPS shows MOVED_GPS_M. If no
movement source has anything to say (no Wi-Fi adapter, too few APs, no GPS
fix), movement is "unknown" and the time-only verdict stands, so nothing gets
weaker silently. TRACKERS_NEED_MOVE=0 turns the check off.

Changing addresses. Tags swap their Bluetooth address now and then (some every
15 minutes, a home-made one can do it every minute) so that they can't be told
apart by it. Then one tag looks like a string of short visitors, none of them
there long enough to flag. So when a known tracker type goes quiet and exactly
one new address of the SAME type shows up right after it, about as strong, the
new one takes over the old one's record ("changed address 2x"). If two could be
the match, neither is joined, and an address that stayed under 40 s never is:
else strangers' tags on a busy street would add up to one "follower".

Tyre sensors (TPMS), a second and separate source. Every car broadcasts four
fixed tyre-pressure sensor IDs, so the same ID turning up near you again and
again is the same car. With an RTL-SDR dongle and the user's say-so (it takes
the dongle), TpmsWatch keeps a record per (model, id) from rtl_433 and judges
it the same way as above, adapted to a sensor that only speaks about once a
minute: packets closer together than TPMS_SEP_S are ONE sighting, a car needs
TPMS_FOLLOW_N separate sightings, and the place (the same Wi-Fi/GPS
fingerprints as above) must have changed between them. Its rows have the same
shape as the Bluetooth ones, so the screens and the CLI list both together.

main.py and cli.py both import this module.
"""
import bisect
import math
import os
import random
import sys
import threading
import time

_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.append(_SDK)

import btscan
import wifiscan

try:
    import rtlsdr          # optional: the RTL-SDR dongle, for tyre sensors only
except Exception:  # noqa: BLE001 - no SDK module: the tyre source is just unavailable
    rtlsdr = None

try:
    import cp0
except Exception:  # noqa: BLE001 - importable without the toolkit
    cp0 = None

# ---------------------------------------------------------------- tuning
WINDOW_S = 15 * 60       # rolling window the verdict looks at
FOLLOW_S = 300           # unknown device: this long in the window to count
KNOWN_FOLLOW_S = 240     # a known tracker type needs a little less
WATCH_S = 90             # long enough to be worth a mention
MIN_RATIO = 0.6          # share of rounds (since it appeared) it was heard in
WATCH_RATIO = 0.35
MAX_STD = 11.0           # dBm; a steady signal. Fixed beacons flicker more as you move
WEAK_DBM = -80           # average below this is far, likely fixed or a neighbour's
NEAR_DBM = -65
GONE_S = 180             # not heard for this long: no longer listed
ROUND_S = 3.0            # real scanner: one round every few seconds

HANDOFF_GAP_S = 30       # a tag's new address must show up this soon after the old one
HANDOFF_STAY_S = 40      # how long an address must have stayed: a passer-by's hasn't
HANDOFF_RECENT = 5       # compare its strength with this many of the last readings
HANDOFF_DB = 14.0        # ...and be within this of them

SAMPLE_ROUND_S = 15      # sample time: one round is 15 s of pretend time
SAMPLE_TICK = 0.15       # real seconds between sample rounds (so ~100x fast)

# movement (did you move while the device was with you?)
MOVE_SCAN_S = 50         # real: one nmcli Wi-Fi scan this often (a scan takes ~5 s)
MOVE_MIN_DBM = -80       # weaker APs flicker in and out between scans: left out
MOVE_MIN_APS = 3         # a place with fewer strong APs than this says nothing
MOVED_CHURN = 0.6        # this share of the APs changed: you are somewhere else
MOVED_GPS_M = 150        # or GPS says you went this far (fix jitter is ~10-50 m)
HEARD_TOL_S = 20         # a scan counts for a device heard within this of it
MOVE_STATUS_S = FOLLOW_S # the movement chip looks back this far
GPS_FRESH_S = 30         # a GPS fix older than this is not used
SAMPLE_SCAN_EVERY = 3    # sample: one Wi-Fi scan every 3 rounds (45 s)

# tyre sensors (TPMS) over the RTL-SDR. US cars transmit on 315 MHz, European
# ones on 433.92 MHz. rtl_433 takes several -f and hops between them every -H
# seconds. UNTESTED on hardware: the hop arguments are from the rtl_433 manual,
# not from a run on the device. While it sits on one band it is deaf on the
# other, and a moving car's sensor speaks about once a minute, so a short hop
# keeps the chance of catching each band even. One entry = no hopping.
TPMS_FREQS = ("315M", "433.92M")
TPMS_HOP_S = 30
TPMS_SEP_S = 180         # packets closer than this to a sighting's start are that sighting
TPMS_FOLLOW_N = 3        # this many separate sightings (so 6+ minutes apart in all)
TPMS_RECENT_S = WINDOW_S  # last heard longer ago than this: no longer an alarm
TPMS_KEEP_S = 2 * 3600   # a car not heard for this long is forgotten
TPMS_PLACE_TOL_S = 100   # a sighting's place = the movement reading within this of it
TPMS_MAX_SIGHTS = 40
KIND_TPMS = "car tyre sensor"

_OFF = ("0", "no", "off", "false")


def tpms_args():
    """The extra rtl_433 arguments for TPMS_FREQS (see the note above: untested)."""
    out = []
    for f in TPMS_FREQS:
        out += ["-f", f]
    if len(TPMS_FREQS) > 1:
        out += ["-H", str(TPMS_HOP_S)]
    return out


def setting(name, default=None):
    """cp0.setting (env CP0_NAME, then ~/.config/cp0/settings), or the env alone."""
    if cp0 is not None and hasattr(cp0, "setting"):
        return cp0.setting(name, default)
    return os.environ.get("CP0_" + name) or default


def need_move_setting():
    """TRACKERS_NEED_MOVE=0 judges on time alone, as before the movement check."""
    return str(setting("TRACKERS_NEED_MOVE", "1")).strip().lower() not in _OFF

# Service UUIDs (16-bit, the part before -0000-1000-8000-00805f9b34fb) that
# tracker makers advertise, in the UUID list or as Service Data. Matching on
# them is a hint, not proof. Samsung's SmartTags send their offline-finding
# state as Service Data under 0xFD5A (what AirGuard and the 2022 SmartTag
# privacy papers match on); Samsung's manufacturer id 0x0075 is on every
# Samsung phone, TV and earbud, so it is not used to call something a tag.
UUID_TILE = ("feed", "fd84")
UUID_SMARTTAG = ("fd5a",)
UUID_CHIPOLO = ("fe65",)

KIND_AIRTAG = "AirTag / Find My"
KIND_TILE = "Tile"
KIND_SMARTTAG = "SmartTag"
KIND_CHIPOLO = "Chipolo"

APPLE, SAMSUNG, TILE_CID = 0x004C, 0x0075, 0x0201


# ---------------------------------------------------------------- identify
def _short_uuids(dev):
    """16-bit forms of the advertised service UUIDs and Service Data UUIDs."""
    out = set()
    for u in list(dev.get("uuids") or []) + list((dev.get("service_data") or {}).keys()):
        u = str(u).lower()
        out.add(u[4:8] if len(u) == 36 and u.endswith("-0000-1000-8000-00805f9b34fb") else u)
    return out


def classify(dev):
    """A device dict -> a tracker kind string, or None when it is not a known
    tracker type. Apple's Find My network advertises manufacturer type 0x12
    ("offline finding"); that covers AirTags and third-party Find My tags."""
    mfg = dev.get("mfg") or {}
    uu = _short_uuids(dev)
    if APPLE in mfg and mfg[APPLE][:1] == b"\x12":
        return KIND_AIRTAG
    if uu & set(UUID_TILE) or TILE_CID in mfg:
        return KIND_TILE
    if uu & set(UUID_SMARTTAG):
        return KIND_SMARTTAG
    if uu & set(UUID_CHIPOLO):
        return KIND_CHIPOLO
    return None


def vendor(dev):
    mfg = dev.get("mfg") or {}
    if not mfg:
        return None
    return btscan.company_name(sorted(mfg)[0]) or None


def _label(dev, kind):
    name = dev.get("name")
    if not name:
        alias = dev.get("alias") or ""
        if alias and alias.replace("-", ":") != dev.get("address"):
            name = alias
    if name:
        return name
    if kind:
        return kind
    ven = vendor(dev)
    if ven:
        return "%s device" % ven
    return "unknown " + (dev.get("address") or "device")[-5:]


def near_far(avg):
    if avg is None:
        return "?"
    if avg >= NEAR_DBM:
        return "near"
    if avg >= WEAK_DBM:
        return "mid"
    return "far"


def fmt_dur(sec):
    sec = int(max(0, sec))
    if sec < 60:
        return "%ds" % sec
    return "%dm" % (sec // 60)


def fmt_clock(sec):
    sec = int(max(0, sec))
    return "%d:%02d" % (sec // 60, sec % 60)


def _mean(xs):
    return sum(xs) / float(len(xs)) if xs else None


def _std(xs):
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def trend_of(rssis):
    """'closing' / 'steady' / 'fading' from the first vs last third of readings."""
    if len(rssis) < 6:
        return "too early"
    k = len(rssis) // 3
    d = _mean(rssis[-k:]) - _mean(rssis[:k])
    if d > 6:
        return "closing"
    if d < -6:
        return "fading"
    return "steady"


LEVEL_ORDER = {"following": 0, "watch": 1, "passing": 2}


# ---------------------------------------------------------------- movement
def jaccard(a, b):
    """|A & B| / |A | B|. Two empty places count as the same place."""
    a, b = set(a), set(b)
    if not a and not b:
        return 1.0
    return len(a & b) / float(len(a | b))


def churn(a, b):
    """Share of the access points that changed between two places, 0..1."""
    return 1.0 - jaccard(a, b)


def place_of(aps, min_dbm=MOVE_MIN_DBM):
    """wifiscan aps -> a place fingerprint: the frozenset of BSSIDs at least
    min_dbm strong. Weak APs come and go from scan to scan while you sit still."""
    return frozenset(str(ap["bssid"]).lower() for ap in aps
                     if ap.get("bssid") and (ap.get("signal") is None
                                             or ap["signal"] >= min_dbm))


def _latlon(fix):
    if not fix:
        return None
    if isinstance(fix, dict):
        if fix.get("lat") is None or fix.get("lon") is None:
            return None
        return (float(fix["lat"]), float(fix["lon"]))
    return (float(fix[0]), float(fix[1]))


def meters(a, b):
    """Great-circle distance in metres between two (lat, lon) pairs."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((la2 - la1) / 2) ** 2
         + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2)
    return 2 * 6371000.0 * math.asin(min(1.0, math.sqrt(h)))


def _sustained(ds):
    """The largest change that held for two readings in a row. One scan that
    misses half the APs (it happens) is not a move."""
    best = 0.0
    for x, y in zip(ds, ds[1:]):
        best = max(best, min(x, y))
    return best


def _near_any(t, heard, tol):
    """True if some time in the sorted list `heard` is within tol of t."""
    i = bisect.bisect_left(heard, t - tol)
    return i < len(heard) and heard[i] <= t + tol


class Movement:
    """Where you have been, as Wi-Fi place fingerprints and GPS fixes.
    add(t, place, fix) about once a minute; since(t0, now) any time. Pure
    bookkeeping (no scanning here), so it is deterministic and testable."""

    def __init__(self):
        self._lock = threading.Lock()
        self.samples = []         # (t, frozenset place or None, (lat, lon) or None)
        self.note = ""            # why a source is missing, for the screens

    def add(self, t, place=None, fix=None):
        """place: a set of BSSIDs (see place_of), None when there was no scan.
        fix: a gps.py fix dict or (lat, lon), None when there was none."""
        ll = _latlon(fix)
        if place is None and ll is None:
            return
        with self._lock:
            self.samples.append((t, None if place is None else frozenset(place), ll))
            self.samples = [s for s in self.samples if t - s[0] <= WINDOW_S]

    def sources(self):
        """Which movement sources have produced anything: subset of wi-fi, gps."""
        with self._lock:
            out = []
            if any(p is not None for _, p, _ in self.samples):
                out.append("wi-fi")
            if any(f is not None for _, _, f in self.samples):
                out.append("gps")
            return out

    def since(self, t0, now, heard=None):
        """Did you move between t0 and now? heard (sorted timestamps) limits it
        to scans taken while a device was being heard. Returns a dict:
          state   'moved', 'still' or 'unknown' (no source has a say)
          churn   share of APs changed (sustained, 0..1) or None
          meters  GPS distance (sustained) or None
          scans, fixes  how many readings it was judged on"""
        with self._lock:
            ss = [s for s in self.samples if t0 <= s[0] <= now]
        if heard is not None:
            ss = [s for s in ss if _near_any(s[0], heard, HEARD_TOL_S)]
        places = [p for _, p, _ in ss if p is not None]
        fixes = [f for _, _, f in ss if f is not None]
        out = {"state": "unknown", "churn": None, "meters": None,
               "scans": len(places), "fixes": len(fixes)}
        say = False
        if len(places) >= 2 and max(len(p) for p in places) >= MOVE_MIN_APS:
            out["churn"] = _sustained([churn(places[0], p) for p in places[1:]])
            say = True
        if len(fixes) >= 2:
            out["meters"] = _sustained([meters(fixes[0], f) for f in fixes[1:]])
            say = True
        if (out["churn"] or 0) >= MOVED_CHURN or (out["meters"] or 0) >= MOVED_GPS_M:
            out["state"] = "moved"
        elif say:
            out["state"] = "still"
        return out

    def near(self, t, tol):
        """(place or None, (lat, lon) or None) of the reading closest to t and
        within tol of it, or None. For pinning a sighting to a place."""
        with self._lock:
            ss = [s for s in self.samples if abs(s[0] - t) <= tol]
        if not ss:
            return None
        s = min(ss, key=lambda x: abs(x[0] - t))
        return (s[1], s[2])

    def status(self, now):
        """Movement over the last MOVE_STATUS_S, for the status chip."""
        return self.since(now - MOVE_STATUS_S, now)


def move_text(mv):
    """A movement dict (Movement.since) -> one short line of evidence."""
    ev = []
    if mv.get("churn") is not None:
        ev.append("%d%% of wi-fi changed" % round(mv["churn"] * 100))
    if mv.get("meters") is not None:
        ev.append("%d m gps" % round(mv["meters"]))
    if mv["state"] == "moved":
        return "you moved: " + " · ".join(ev)
    if mv["state"] == "still":
        return "you stayed put: " + " · ".join(ev)
    if (mv.get("scans") or 0) >= 2:
        return "movement: unknown, too few wi-fi aps"
    if mv.get("scans") or mv.get("fixes"):
        return "movement: unknown, not enough scans yet"
    return "movement: unknown, no wi-fi or gps"


CHIP = {"moved": "you: moved", "still": "you: still", "unknown": "movement: unknown"}


# ---------------------------------------------------------------- the sweep
class Sweep:
    """Rolling per-device record. feed() once per scan round; report() any time."""

    def __init__(self, need_move=None):
        self._lock = threading.Lock()
        self.recs = {}            # address -> record
        self.rounds = []          # timestamps of every round, within the window
        self.started = None
        self.mine = set()         # addresses the user marked as their own
        self.motion = Movement()  # fed by the Feeder (or a test)
        self.need_move = need_move_setting() if need_move is None else bool(need_move)

    def feed(self, devs, now):
        with self._lock:
            if self.started is None:
                self.started = now
            self.rounds.append(now)
            self.rounds = [t for t in self.rounds if now - t <= WINDOW_S]
            self._handoffs(devs, now)
            for d in devs:
                addr = d.get("address")
                if not addr:
                    continue
                rssi = d.get("rssi_raw", d.get("rssi"))
                r = self.recs.get(addr)
                if r is None:
                    r = {"address": addr, "first": now, "seen": [], "total": 0}
                    self.recs[addr] = r
                r["last"] = now
                r["total"] += 1
                r.setdefault("since", now)              # when it took its present address
                r["seen"].append((now, rssi))
                for k in ("name", "alias", "mfg", "uuids", "addr_type", "service_data"):
                    r[k] = d.get(k)
                r["raw_mfg"] = {c: bytes(v).hex() for c, v in (d.get("mfg") or {}).items()}
                r["raw_svc"] = {u: bytes(v).hex() for u, v in (d.get("service_data") or {}).items()}
            for addr in list(self.recs):
                r = self.recs[addr]
                r["seen"] = [(t, s) for t, s in r["seen"] if now - t <= WINDOW_S]
                if now - r["last"] > WINDOW_S:
                    del self.recs[addr]
                elif (r["last"] == now and not r.get("moved_ev")
                      and now - r["first"] >= WATCH_S):
                    self._motion(r, now)                # remember a move as it happens

    def _handoffs(self, devs, now):
        """Join a tag's new address to the record of the address it dropped (see
        the module notes). Needs a one-to-one match, or nothing is joined."""
        here = {d.get("address") for d in devs}
        fresh, quiet = {}, {}
        for d in devs:
            a = d.get("address")
            if a and a not in self.recs:
                kind = classify(d)
                if kind:
                    fresh.setdefault(kind, []).append(d)
        if not fresh:
            return
        for a, r in self.recs.items():
            if (a not in here and now - r["last"] <= HANDOFF_GAP_S
                    and r["last"] - r["since"] >= HANDOFF_STAY_S):
                quiet.setdefault(classify(r), []).append(r)
        for kind, new in fresh.items():
            old = quiet.get(kind, [])
            if len(new) != 1 or len(old) != 1:
                continue
            d, r = new[0], old[0]
            rssi = d.get("rssi_raw", d.get("rssi"))
            was = _mean([s for _, s in r["seen"][-HANDOFF_RECENT:] if s is not None])
            if rssi is None or was is None or abs(rssi - was) > HANDOFF_DB:
                continue
            del self.recs[r["address"]]
            r["was"] = (r.get("was") or []) + [r["address"]]
            r["address"], r["since"] = d["address"], now
            self.recs[r["address"]] = r
            if r["was"][-1] in self.mine:                    # still yours after the swap
                self.mine.add(r["address"])

    def current(self, addr):
        """The address a tag uses now, given one it used before."""
        with self._lock:
            if addr not in self.recs:
                for a, r in self.recs.items():
                    if addr in (r.get("was") or ()):
                        return a
        return addr

    def signal(self, addr, now):
        """For the finder: {rssi, age, hist, trend, best} of one device, or None.
        rssi leans on the newest readings, so the meter follows you."""
        with self._lock:
            r = self.recs.get(addr)
            seen = [(t, s) for t, s in r["seen"] if s is not None] if r else []
        if not seen:
            return None
        hist = [s for _, s in seen[-40:]]
        level, trail = hist[0], []
        for s in hist:
            level += 0.5 * (s - level)
            trail.append(level)
        d = trail[-1] - _mean(trail[-6:-2]) if len(trail) >= 6 else 0.0
        return {"rssi": trail[-1], "age": now - seen[-1][0], "hist": trail, "best": max(trail),
                "trend": "warmer" if d >= 2 else "colder" if d <= -2 else "steady"}

    def _motion(self, r, now):
        """Movement while r was heard. Once you have moved together it sticks
        for as long as the record lives, so a follower that sat down with you
        (or whose walk slid out of the window) stays flagged."""
        t0 = max(r["first"], now - WINDOW_S)
        mv = self.motion.since(t0, now, heard=[t for t, _ in r["seen"] if now - t <= WINDOW_S])
        if mv["state"] == "moved":
            r["moved_ev"] = mv
        elif r.get("moved_ev"):
            mv = r["moved_ev"]
        return mv

    def mark_mine(self, addr, on=True):
        with self._lock:
            (self.mine.add if on else self.mine.discard)(addr)

    def elapsed(self, now):
        return 0 if self.started is None else now - self.started

    def _eval(self, r, now):
        kind = classify(r)
        win = [(t, s) for t, s in r["seen"] if now - t <= WINDOW_S]
        t0 = max(r["first"], now - WINDOW_S)
        possible = max(1, sum(1 for t in self.rounds if t >= t0))
        ratio = min(1.0, len(win) / float(possible))
        rssis = [s for _, s in win if s is not None]
        avg = _mean(rssis)
        std = _std(rssis)
        span = r["last"] - r["first"]
        gap = now - r["last"]
        recent = self.rounds[-3:]
        present = bool(recent) and r["last"] >= recent[0]
        need = KNOWN_FOLLOW_S if kind else FOLLOW_S
        mine = r["address"] in self.mine
        strong = avg is not None and avg >= WEAK_DBM
        mv = self._motion(r, now)                      # did you move while it was with you?
        level, why, capped = "passing", "", False
        if mine:
            why = "marked as yours"
        elif not present:
            why = "no longer heard"
        elif span >= need and ratio >= MIN_RATIO and strong and std <= MAX_STD:
            if self.need_move and mv["state"] == "still":
                level, capped = "watch", True
                why = "with you %s, but you haven't moved" % fmt_dur(span)
            else:
                level = "following"
                why = "close, steady, and with you for %s" % fmt_dur(span)
        elif span >= WATCH_S and ratio >= WATCH_RATIO and (avg is None or avg >= WEAK_DBM - 6):
            level = "watch"
            why = "around for %s, not enough to call yet" % fmt_dur(span)
        elif avg is not None and avg < WEAK_DBM:
            why = "weak signal, probably fixed or a neighbour's"
        elif span < WATCH_S:
            why = "only just showed up"
        else:
            why = "comes and goes"
        return {
            "address": r["address"], "label": _label(r, kind), "kind": kind,
            "vendor": vendor(r), "level": level, "why": why, "span": span,
            "ratio": ratio, "avg": avg, "std": std, "rounds": r["total"],
            "trend": trend_of(rssis), "dist": near_far(avg), "present": present,
            "gap": gap, "mine": mine, "uuids": list(r.get("uuids") or []),
            "mfg": r.get("raw_mfg") or {}, "svc": r.get("raw_svc") or {},
            "addr_type": r.get("addr_type"),
            "first": r["first"], "last": r["last"],
            "move": mv, "capped": capped, "was": list(r.get("was") or []),
        }

    def report(self, now):
        """Devices heard recently, most persistent first (following, then watch)."""
        with self._lock:
            rows = [self._eval(r, now) for r in self.recs.values()
                    if now - r["last"] <= GONE_S]
        rows.sort(key=lambda x: (LEVEL_ORDER[x["level"]], x["mine"],
                                 -(x["span"] * x["ratio"])))
        return rows

    def get(self, addr, now):
        with self._lock:
            r = self.recs.get(addr)
            return self._eval(r, now) if r else None

    def following(self, now):
        return [d for d in self.report(now) if d["level"] == "following"]

    def raw_text(self, now):
        st = self.motion.status(now)
        src = ", ".join(self.motion.sources()) or "none"
        lines = ["movement %s (%s)%s%s" % (
                     st["state"], src, "" if self.need_move else ", check off",
                     "; " + self.motion.note if self.motion.note else ""),
                 "addr  span  n  ratio avg  std", ""]
        for d in self.report(now):
            lines.append("%s %s %s" % (d["address"], d["level"], d["label"]))
            lines.append("  span %s rounds %d ratio %.2f avg %s std %.1f %s" % (
                fmt_dur(d["span"]), d["rounds"], d["ratio"],
                "--" if d["avg"] is None else "%.0f" % d["avg"], d["std"], d["trend"]))
            lines.append("  " + move_text(d["move"]))
            if d.get("was"):
                lines.append("  earlier addresses: " + " ".join(d["was"]))
            for cid, hx in sorted(d["mfg"].items()):         # full payload; message() wraps it
                lines.append("  mfg 0x%04X %s" % (cid, bytes.fromhex(hx).hex(" ")))
            for u, hx in sorted(d.get("svc", {}).items()):
                lines.append("  svc %s %s" % (u[4:8] if len(u) == 36 else u, bytes.fromhex(hx).hex(" ")))
            for u in d["uuids"]:
                lines.append("  uuid %s" % u)
        if len(lines) == 3:
            lines.append("(nothing heard yet)")
        return "\n".join(lines)


# ---------------------------------------------------------------- tyre sensors
def is_tpms(o):
    """True if an rtl_433 JSON packet is a tyre-pressure sensor: the model name
    says TPMS, or it carries a tyre pressure (pressure_kPa / pressure_PSI;
    weather stations report pressure_hPa, which does not count). The
    type == "TPMS" test is from memory of rtl_433's output, not seen here."""
    if not isinstance(o, dict):
        return False
    return ("tpms" in str(o.get("model", "")).lower()
            or str(o.get("type", "")).upper() == "TPMS"
            or "pressure_kPa" in o or "pressure_PSI" in o)


def tpms_key(o):
    """The stable identity of a sensor, as the row 'address': tpms:model:id."""
    return "tpms:%s:%s" % (o.get("model", "unknown"), o.get("id", ""))


def _tpms_reading(o):
    bits = []
    if "pressure_PSI" in o:
        bits.append("%.0f psi" % o["pressure_PSI"])
    elif "pressure_kPa" in o:
        bits.append("%.0f kPa" % o["pressure_kPa"])
    if "temperature_C" in o:
        bits.append("%.0fC" % o["temperature_C"])
    return " ".join(bits)


def _tpms_label(model, sid):
    m = str(model)
    for cut in ("-TPMS", "TPMS-", "TPMS"):
        m = m.replace(cut, "")
    sid = str(sid)
    return ("tyre %s %s" % (m.strip("-"), sid[2:] if sid.startswith("0x") else sid)).strip()


class TpmsWatch:
    """Per-car-tyre-sensor record, judged like Sweep judges Bluetooth devices.
    feed(packet, now) for every rtl_433 packet (non-TPMS ones are ignored);
    report(now) gives rows of the same shape as Sweep.report, plus
    src='tpms', sightings and reading. Pure bookkeeping, no radio here."""

    def __init__(self, motion=None, need_move=None):
        self._lock = threading.Lock()
        self.recs = {}            # tpms_key -> record
        self.mine = set()
        self.motion = motion if motion is not None else Movement()
        self.need_move = need_move_setting() if need_move is None else bool(need_move)

    def feed(self, o, now):
        if not is_tpms(o):
            return False
        key = tpms_key(o)
        with self._lock:
            r = self.recs.get(key)
            if r is None:
                r = {"address": key, "model": str(o.get("model", "unknown")),
                     "id": str(o.get("id", "")), "first": now, "sights": [], "total": 0}
                self.recs[key] = r
            r["last"] = now
            r["total"] += 1
            r["reading"] = _tpms_reading(o)
            s = r["sights"]
            if not s or now - s[-1]["t"] >= TPMS_SEP_S:
                s.append({"t": now, "n": 1, "where": None})   # a new, separate sighting
                if len(s) > TPMS_MAX_SIGHTS:
                    del s[1]                                # keep the first: it is the reference
            else:
                s[-1]["n"] += 1                             # same burst, same sighting
            self._pin(r)
            for k in [k for k, x in self.recs.items() if now - x["last"] > TPMS_KEEP_S]:
                del self.recs[k]
        return True

    def _pin(self, r):
        """Pin each sighting to the movement reading taken around it. Done as
        soon as one exists, because Movement forgets readings after WINDOW_S
        and a car can come back hours later."""
        for sg in r["sights"]:
            if sg["where"] is None:
                sg["where"] = self.motion.near(sg["t"], TPMS_PLACE_TOL_S)

    def _motion(self, r):
        """Did the place change between this sensor's sightings? Same dict as
        Movement.since. Each later sighting is compared with the first one that
        has a place; the sightings are minutes apart, so there is no
        two-in-a-row rule here as there is for the once-a-minute scans."""
        self._pin(r)
        wh = [sg["where"] for sg in r["sights"] if sg["where"] is not None]
        places = [p for p, _ in wh if p is not None]
        fixes = [f for _, f in wh if f is not None]
        out = {"state": "unknown", "churn": None, "meters": None,
               "scans": len(places), "fixes": len(fixes)}
        say = False
        if len(places) >= 2 and max(len(p) for p in places) >= MOVE_MIN_APS:
            out["churn"] = max(churn(places[0], p) for p in places[1:])
            say = True
        if len(fixes) >= 2:
            out["meters"] = max(meters(fixes[0], f) for f in fixes[1:])
            say = True
        if (out["churn"] or 0) >= MOVED_CHURN or (out["meters"] or 0) >= MOVED_GPS_M:
            out["state"] = "moved"
        elif say:
            out["state"] = "still"
        return out

    def mark_mine(self, addr, on=True):
        with self._lock:
            (self.mine.add if on else self.mine.discard)(addr)

    def _eval(self, r, now):
        n = len(r["sights"])
        span = r["last"] - r["first"]
        gap = now - r["last"]
        mine = r["address"] in self.mine
        mv = self._motion(r)
        level, why, capped = "passing", "", False
        if mine:
            why = "marked as yours"
        elif n >= TPMS_FOLLOW_N and gap > TPMS_RECENT_S:
            level = "watch"
            why = "near you %d times, last %s ago" % (n, fmt_dur(gap))
        elif n >= TPMS_FOLLOW_N:
            if self.need_move and mv["state"] == "still":
                level, capped = "watch", True
                why = "near you %d times, all in one place" % n
            else:
                level = "following"
                why = "the same car near you %d times over %s" % (n, fmt_dur(span))
        elif n >= 2:
            level = "watch"
            why = "near you twice, not enough to call yet"
        else:
            why = "heard once: a passing or parked car"
        return {
            "address": r["address"], "label": _tpms_label(r["model"], r["id"]),
            "kind": KIND_TPMS, "vendor": None, "level": level, "why": why, "span": span,
            "ratio": 1.0, "avg": None, "std": 0.0, "rounds": r["total"],
            "trend": "", "dist": "x%d" % n, "present": gap <= GONE_S,
            "gap": gap, "mine": mine, "uuids": [], "mfg": {}, "addr_type": None,
            "first": r["first"], "last": r["last"], "move": mv, "capped": capped,
            "src": "tpms", "sightings": n, "reading": r.get("reading", ""),
            "model": r["model"], "id": r["id"],
        }

    def report(self, now):
        """Sensors heard lately, plus every one seen more than once."""
        with self._lock:
            rows = [self._eval(r, now) for r in self.recs.values()
                    if now - r["last"] <= GONE_S or len(r["sights"]) >= 2]
        return rows

    def get(self, addr, now):
        with self._lock:
            r = self.recs.get(addr)
            return self._eval(r, now) if r else None

    def raw_text(self, now):
        lines = []
        for d in sorted(self.report(now), key=lambda x: -x["sightings"]):
            lines.append("%s %s" % (d["address"], d["level"]))
            lines.append("  sightings %d packets %d span %s last %s ago %s" % (
                d["sightings"], d["rounds"], fmt_dur(d["span"]), fmt_dur(d["gap"]),
                d["reading"]))
            lines.append("  " + move_text(d["move"]))
        return "\n".join(lines)


# ---------------------------------------------------------------- sample data
# A deterministic pretend walk, one round at a time. Round i is i * 15 s of
# pretend time. You walk for the first SAMPLE_ARRIVE rounds (the Wi-Fi around
# you keeps changing), then sit down in a cafe (the Wi-Fi stays put). It holds:
# an AirTag-style tag that shows up at round 4 and walks with you (the
# follower), a SmartTag that sits in the cafe and is close and steady from the
# moment you arrive (following by time, capped at watch because you have not
# moved since), a weak fixed beacon that is always there, a Tile that comes and
# goes at the edge of range, and a stream of people walking past.
def _hex_addr(rnd, first=0xD2):
    return ":".join("%02X" % (first if k == 0 else rnd.randrange(256)) for k in range(6))


_FOLLOWER_ADDR = "D2:4F:91:0A:7C:3E"
_BEACON_ADDR = "E0:2B:5C:11:90:AD"
_TILE_ADDR = "F6:18:C3:7D:42:09"
_CAFE_TAG_ADDR = "C4:7A:2E:5B:10:D8"
_FINDMY = bytes([0x12, 0x19, 0x10]) + bytes(range(1, 23))
_N_PASSERS = 8
SAMPLE_ARRIVE = 14       # sample: you walk until this round, then sit still


def sample_scan(i):
    """The Wi-Fi a scan in round i would see, as wifiscan ap dicts. While you
    walk, the strong APs slide along the street (a new set every couple of
    rounds); in the cafe they stay, one sometimes missing from a scan. Each
    scan also holds a weak AP or two that a fingerprint leaves out."""
    r = random.Random(i * 4253 + 17)
    if i < SAMPLE_ARRIVE:
        step = i // 2
        ids = list(range(step * 3, step * 3 + 7))
    else:
        ids = list(range(200, 209))
        if r.random() < 0.35:
            ids.pop(r.randrange(len(ids)))
    aps = [{"bssid": "02:5a:%02x:%02x:7c:01" % (n >> 8, n & 255),
            "signal": float(-50 - r.randrange(26))} for n in ids]
    for k in range(r.randrange(1, 3)):
        aps.append({"bssid": "06:77:%02x:%02x:00:%02x" % (i & 255, k, r.randrange(256)),
                    "signal": -88.0})
    return aps


def _dev(addr, rssi, **kw):
    d = {"address": addr, "name": None, "alias": addr.replace(":", "-"),
         "addr_type": "random", "rssi_raw": rssi, "rssi": float(rssi),
         "mfg": {}, "uuids": [], "txpower": None}
    d.update(kw)
    return d


def sample_round(i):
    out = []
    r = random.Random(i * 7919 + 1)
    if i >= 4 and r.random() > 0.07:
        base = -72 + min(14, (i - 4) * 0.35)           # slowly closer
        out.append(_dev(_FOLLOWER_ADDR, int(base + r.uniform(-3, 3)), mfg={APPLE: _FINDMY}))
    if r.random() > 0.2:
        out.append(_dev(_BEACON_ADDR, int(-88 + r.uniform(-4, 3)),
                        mfg={APPLE: bytes([0x02, 0x15]) + bytes(21)}))
    if i >= 12 and r.random() < 0.42:
        out.append(_dev(_TILE_ADDR, int(-76 + r.uniform(-4, 4)), uuids=[
            "0000feed-0000-1000-8000-00805f9b34fb"]))
    if i > SAMPLE_ARRIVE and r.random() > 0.05:
        out.append(_dev(_CAFE_TAG_ADDR, int(-67 + r.uniform(-3, 3)), service_data={
            "0000fd5a-0000-1000-8000-00805f9b34fb": bytes.fromhex(
                "4209a1c3d27e5b0f8812e46b9d03aa7c51e0")}, mfg={SAMSUNG: b"\x42\x09"}))
    for j in range(_N_PASSERS):
        start, length = 2 + j * 6, 3 + (j % 4)
        if start <= i < start + length:
            pr = random.Random(j * 31 + 5)
            addr = _hex_addr(pr, 0x40 + j)
            rr = random.Random(i * 101 + j)
            name = "Pixel 7" if j == 3 else None
            out.append(_dev(addr, int(-58 - 20 * pr.random() + rr.uniform(-5, 5)),
                            name=name, alias=name or addr.replace(":", "-"),
                            mfg={APPLE: b"\x10\x05\x01"} if j % 2 else {}))
    return out


# Sample tyre sensors, on the same pretend walk. The car that follows you is
# whatever TPMS device rtlsdr.Sensors' own FAKE data holds (a Schrader); it is
# heard in a two-round burst every 14 rounds (3.5 pretend minutes), first while
# you walk and then again at the cafe, so it is flagged at its third sighting.
# A Toyota parked at the cafe is heard just as often but only there (capped at
# watch), and now and then a passing car is heard once. The Toyota/Ford packet
# fields are written from memory of rtl_433's TPMS output, not captured.
_TPMS_FALLBACK = {"model": "Schrader-TPMS", "id": "0x4a1c33", "pressure_PSI": 32.0,
                  "temperature_C": 24.0}
_TPMS_PARKED = {"model": "Toyota", "type": "TPMS", "id": "f81a2c3d",
                "pressure_PSI": 33.5, "temperature_C": 21.0}


def sample_tpms(i, heard=None):
    """The rtl_433 packets of sample round i. heard = the packets the FAKE
    rtlsdr.Sensors holds (a weather station among them, which TpmsWatch must
    ignore); the first TPMS one is the follower."""
    heard = list(heard or [_TPMS_FALLBACK])
    out = []
    if i >= 3 and (i - 3) % 14 in (0, 1):
        out += heard                                   # follower + the non-TPMS noise
    if i > SAMPLE_ARRIVE and (i - 16) % 13 == 0:
        out.append(dict(_TPMS_PARKED))
    if i % 7 == 2:
        r = random.Random(i * 613 + 7)
        o = {"model": "Ford", "type": "TPMS", "id": "%08x" % r.randrange(1 << 32),
             "pressure_PSI": round(30 + r.random() * 6, 1)}
        out += [o, dict(o)]                            # a burst: still one sighting
    return out


# ---------------------------------------------------------------- the feeder
def real_allowed():
    """True only on a device that opted in. Headless without CP0_REAL (the
    preview, tests) always uses the sample and never loads dbus."""
    return not btscan.FAKE


class Feeder:
    """Owns the Sweep and the thread that feeds it. mode is 'sample' (FAKE /
    preview only), 'real', or 'unavailable' (real was wanted but Bluetooth
    failed: nothing is fed, never simulated); note carries the reason."""

    def __init__(self):
        self.sweep = Sweep()
        self.mode = "sample"
        self.note = ""
        self._scanner = None
        self._stop = threading.Event()
        self._thread = None
        self._mstop = None        # movement scanner (real mode only)
        self._mthread = None
        self._i = 0
        self._t0 = 0.0
        self.tpms = TpmsWatch(self.sweep.motion, self.sweep.need_move)
        self.tpms_on = False      # the tyre-sensor source (RTL-SDR), opt-in
        self.tpms_note = ""       # why it is off, when it was asked for
        self._sensors = None      # rtlsdr.Sensors while it runs (real only)
        self._tpms_fake = None    # sample: the packets FAKE rtlsdr.Sensors holds

    def now(self):
        if self.mode == "sample":
            return self._i * SAMPLE_ROUND_S
        return time.time()

    @property
    def live(self):
        """True when rows come from the real radio (only then may it alarm)."""
        return self.mode == "real"

    def start(self):
        if self._thread is not None:
            return
        self.sweep = Sweep()
        self.tpms = TpmsWatch(self.sweep.motion, self.sweep.need_move)
        self._i = 0
        self.mode, self.note = "sample", ""
        if real_allowed():
            sc = btscan.Scanner()
            sc.start()
            if sc.fake:
                # a real Bluetooth failure is reported, never papered over
                # with simulated followers
                self.note = (sc.error or "no bluetooth adapter")[:60]
                sc.stop()
                self.mode = "unavailable"
                return
            else:
                self._scanner, self.mode = sc, "real"
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if self.mode == "real":
            # its own stop event: an nmcli scan can outlast stop(), and a
            # restart must not wake the old thread up again
            self._mstop = threading.Event()
            self._mthread = threading.Thread(target=self._move_run,
                                             args=(self.sweep.motion, self._mstop),
                                             daemon=True)
            self._mthread.start()

    def _sample_round(self):
        self._i += 1
        t = self._i * SAMPLE_ROUND_S
        if self._i % SAMPLE_SCAN_EVERY == 1:
            self.sweep.motion.add(t, place_of(sample_scan(self._i)))
        self.sweep.feed(sample_round(self._i), t)
        if self.tpms_on and self._tpms_fake is not None:
            for o in sample_tpms(self._i, self._tpms_fake):
                self.tpms.feed(o, t)

    def _run(self):
        while not self._stop.is_set():
            if self.mode == "sample":
                self._sample_round()
                self._stop.wait(SAMPLE_TICK)
            else:
                self._scanner.take_new()               # drain; we do not chirp on new
                heard = [d for d in self._scanner.snapshot() if d.get("heard")]
                self.sweep.feed(heard, time.time())
                self._stop.wait(ROUND_S)

    @staticmethod
    def _move_run(motion, stop):
        """Real mode only: a Wi-Fi place scan (nmcli, no root, sandbox-safe)
        every MOVE_SCAN_S, plus the latest GPS fix when a LoRa cap has one."""
        try:
            iface = wifiscan.find_iface(setting("TRACKERS_IFACE", "auto"))
        except Exception:  # noqa: BLE001
            iface = None
        g = None
        if str(setting("TRACKERS_GPS", "1")).strip().lower() not in _OFF:
            try:
                import gps as gpsmod                    # SDK gps.py (gpsd, USB GPS, LoRa cap)
                g = gpsmod.Gps()
                g.start()
            except Exception:  # noqa: BLE001
                g = None
        try:
            while not stop.is_set():
                place, notes = None, []
                if iface:
                    aps, err, _ = wifiscan.run_scan(iface)
                    if err:
                        notes.append("wi-fi: " + err[:40])
                    elif aps:                           # an empty list is a failed scan
                        place = place_of(aps)
                else:
                    notes.append("no wi-fi adapter")
                fix = g.fix if (g is not None and g.fresh(GPS_FRESH_S)) else None
                if g is None or (fix is None and g.error):
                    notes.append("no gps")
                if not stop.is_set():
                    motion.add(time.time(), place, fix)
                    motion.note = ", ".join(notes)
                stop.wait(MOVE_SCAN_S)
        finally:
            if g is not None:
                g.stop()

    def step(self, n=1):
        """Sample only: advance n rounds synchronously (for tests and the CLI)."""
        if self.mode != "sample":
            return
        for _ in range(n):
            self._sample_round()

    # -- tyre sensors: opt-in, takes the RTL-SDR dongle, gives it back on stop
    def tpms_start(self):
        """Turn the tyre-sensor source on. True if it is now on; else
        tpms_note says why not. Never opens a dongle that is absent or busy."""
        if self.tpms_on:
            return True
        self.tpms_note = ""
        if rtlsdr is None:
            self.tpms_note = "tyres: no sdr module"
        elif rtlsdr.FAKE:
            if self.mode != "sample":
                self.tpms_note = "tyres: sdr is in sample mode"
            else:
                sn = rtlsdr.Sensors()                   # FAKE: sample devices, nothing spawned
                self._tpms_fake = [dict(d["raw"]) for d in sn.devices()]
                self._tpms_fake.sort(key=lambda o: not is_tpms(o))   # follower first
                self.tpms_on = True
        elif self.mode != "real":
            # sample rounds run on pretend time; real packets must not mix in
            self.tpms_note = "tyres need a live sweep"
        else:
            st = rtlsdr.status()                        # never opens the dongle
            if not st["usable"]:
                self.tpms_note = ("tyres: no rtl-sdr dongle" if not st["present"] else
                                  "tyres: dongle busy (%s)" % st["busy_by"] if st["busy"] else
                                  "tyres: " + (st["hint"] or "sdr unavailable"))
            else:
                who = rtlsdr.claim("trackers")
                if who:
                    self.tpms_note = "tyres: dongle busy (%s)" % who
                else:
                    watch = self.tpms
                    sn = rtlsdr.Sensors(extra=tpms_args(),
                                        on_packet=lambda o: watch.feed(o, time.time()))
                    sn.start()
                    if getattr(sn, "_proc", True) is None:   # rtl_433 would not start
                        rtlsdr.kill_all()
                        rtlsdr.release()
                        self.tpms_note = "tyres: rtl_433 did not start"
                    else:
                        self._sensors, self.tpms_on = sn, True
        return self.tpms_on

    def tpms_stop(self):
        """Turn it off: stop rtl_433 and release the dongle. Safe to call twice."""
        sn, self._sensors = self._sensors, None
        was, self.tpms_on = self.tpms_on, False
        self._tpms_fake = None
        if rtlsdr is not None and (sn is not None or was):
            if sn is not None:
                sn.stop()
            rtlsdr.kill_all()
            rtlsdr.release()

    def tpms_toggle(self):
        if self.tpms_on:
            self.tpms_stop()
            return False
        return self.tpms_start()

    def _tpms_check(self):
        """rtl_433 died (unplugged, busy, wrong driver): give the dongle back."""
        sn = self._sensors
        if sn is not None and sn.error:
            err = sn.error
            self.tpms_stop()
            self.tpms_note = "tyres stopped: " + {
                "busy": "dongle busy", "absent": "dongle gone",
                "permission": "can't open dongle", "driver": "wrong sdr driver",
            }.get(err, "rtl_433 quit")

    def get(self, addr, now):
        src = self.tpms if str(addr).startswith("tpms:") else self.sweep
        return src.get(addr, now)

    def current(self, addr):
        return addr if str(addr).startswith("tpms:") else self.sweep.current(addr)

    def signal(self, addr):
        """None for a tyre sensor: it speaks too rarely to walk towards."""
        return None if str(addr).startswith("tpms:") else self.sweep.signal(addr, self.now())

    def mark_mine(self, addr, on=True):
        src = self.tpms if str(addr).startswith("tpms:") else self.sweep
        src.mark_mine(addr, on)

    def raw_text(self, now):
        out = self.sweep.raw_text(now)
        tp = self.tpms.raw_text(now)
        if self.tpms_on or tp:
            out += "\n\ntyre sensors (%s)%s\n%s" % (
                "on, rtl_433 " + " ".join(tpms_args()) if self.tpms_on else "off",
                "; " + self.tpms_note if self.tpms_note else "",
                tp or "(none heard yet)")
        return out

    def stop(self):
        self.tpms_stop()
        self._stop.set()
        t, self._thread = self._thread, None
        if t is not None:
            t.join(timeout=1.5)
        ms, self._mstop = self._mstop, None
        if ms is not None:
            ms.set()
        mt, self._mthread = self._mthread, None
        if mt is not None:
            mt.join(timeout=0.5)                       # a scan in flight finishes on its own
        if self._scanner is not None:
            self._scanner.stop()
            self._scanner = None

    def report(self):
        """Bluetooth devices and (when that source was on) tyre sensors, as one
        list: following first, then watch, most persistent first."""
        self._tpms_check()
        now = self.now()
        rows = self.sweep.report(now) + self.tpms.report(now)
        rows.sort(key=lambda x: (LEVEL_ORDER[x["level"]], x["mine"],
                                 -(x["span"] * x["ratio"])))
        return rows

    def following(self):
        return [d for d in self.report() if d["level"] == "following"]


# ---------------------------------------------------------------- advice text
def _tpms_advice(d):
    n = d["sightings"]
    if d["level"] == "following":
        return ("The same tyre sensor was near you %d separate times over %s, in "
                "different places. Every car has four of these with fixed IDs, so "
                "this is one car that keeps turning up where you are. If it is "
                "your own car, or the bus you are on, press m. Otherwise look at "
                "the cars around you now and again at your next stop, and note "
                "which one is there both times. This is a reason to look, not "
                "proof: a neighbour on the same commute does this too."
                % (n, fmt_dur(d["span"])))
    if d.get("capped"):
        return ("Heard %d separate times, but always in the same place, so it is "
                "most likely a car parked near you or your own. If it shows up "
                "again somewhere else, it will be flagged." % n)
    if d["mine"]:
        return "You marked this as yours, so it is ignored."
    if d["level"] == "watch" and n >= TPMS_FOLLOW_N:
        return ("This car was near you %d times but has not been heard for %s."
                % (n, fmt_dur(d["gap"])))
    if d["level"] == "watch":
        return ("Heard twice, a few minutes apart. One more sighting in a "
                "different place and it will be flagged.")
    return ("Heard once. Cars driving past and parked cars do this all the "
            "time; only one that keeps coming back matters.")


def meter_frac(rssi):
    """dBm -> 0..1 for the finder: -95 is barely there, -35 is touching it."""
    return max(0.0, min(1.0, (rssi + 95) / 60.0))


def advice(d):
    """Plain what-to-do text for a device row (from Sweep.report)."""
    if d.get("src") == "tpms":
        return _tpms_advice(d)
    if d["level"] == "following":
        out = ("Something has stayed close to you for %s. Check where you have been "
               "carrying things: the lining and pockets of your bag, a jacket, "
               "under the seats and in the wheel arches of your car. "
               "A tag is small, often the size of a coin. "
               "Press l to find it: the meter rises as you get closer. "
               % fmt_dur(d["span"]))
        if d["kind"]:
            out += ("Its own app can make it chirp: AirTags beep from an iPhone "
                    "via Find My, Android phones can scan for unknown trackers, "
                    "and Tile and SmartTag have a ring option in their apps. ")
        out += ("Stop and move somewhere else. If the signal stays equally "
                "strong, it is on you.")
        return out
    if d.get("capped"):
        return ("Close and steady for %s, but you have not moved in that time, so "
                "it may be a neighbour's device, a fixed beacon or your own. Walk "
                "somewhere else for a few minutes. If it keeps up with you, it "
                "will be flagged." % fmt_dur(d["span"]))
    if d["level"] == "watch":
        return ("Heard on and off for %s. Keep walking. If it is still there in a "
                "few minutes it will be flagged." % fmt_dur(d["span"]))
    if d["mine"]:
        return "You marked this as yours, so it is ignored."
    if d["dist"] == "far":
        return "Weak and far away. Usually a shop beacon, a neighbour's device or a passer-by."
    return "Seen briefly. Most devices around you are passing phones and watches."
