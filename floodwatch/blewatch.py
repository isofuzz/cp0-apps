#!/usr/bin/env python3
"""blewatch: is something flooding the air with Bluetooth adverts?

Some BLE attacks and annoyances work by spamming advertisements: a Flipper Zero
or a phone app blasting hundreds of fake "pairing" pop-ups, or a swarm of
beacons. The tell is a burst of MANY DISTINCT addresses appearing in a few
seconds -- usually random addresses, because the spammer rotates its MAC on
every packet so each pop-up looks like a new device.

blewatch listens (passively, via BlueZ) and, over a rolling ~10-second window,
counts how many NEW addresses it has heard and how many of those are random:

  CLEAR    normal background chatter
  SUSPECT  an elevated rate of new addresses
  ALERT    a flood of new random addresses -- the BLE-spam signature; it beeps

It only listens: it turns the adapter's discovery on and reads what BlueZ hears.
It never connects, pairs, or transmits. Flood threshold: BLEWATCH_MIN (new random
addresses per window; default 20). BLEWATCH_RSSI is an optional signal floor in
dBm -- raise it toward -50 to count only nearby spammers (default -100, off).

Nothing here draws; main.py and cli.py import it. Headless without CP0_REAL a
sample flood stands in so every screen renders with no radio.
"""
import os
import random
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

WINDOW = 10.0              # seconds: the rolling count window
POLL = 0.6                 # seconds between reads
LEVELS = ("CLEAR", "SUSPECT", "ALERT")
DEFAULT_MIN = 20           # new random addresses per window for ALERT
DEFAULT_RSSI = -100        # dBm floor; -100 counts essentially everything (off)


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def mode():
    return "sample" if _fake() else "real"


def setting_min():
    raw = cp0.setting("BLEWATCH_MIN", DEFAULT_MIN) if cp0 is not None \
        else os.environ.get("CP0_BLEWATCH_MIN", DEFAULT_MIN)
    try:
        return max(4, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_MIN


def setting_rssi():
    """The signal floor in dBm. Raise it toward -50 to only count nearby
    spammers (a far-off busy room no longer trips the alarm); the default -100
    counts everything."""
    raw = cp0.setting("BLEWATCH_RSSI", DEFAULT_RSSI) if cp0 is not None \
        else os.environ.get("CP0_BLEWATCH_RSSI", DEFAULT_RSSI)
    try:
        return max(-100, min(0, int(raw)))
    except (TypeError, ValueError):
        return DEFAULT_RSSI


# ---------------------------------------------------------------- detection
def analyze(events, present, min_flood=DEFAULT_MIN, rssi_floor=None):
    """Judge one window. events = [{ts, addr, type, rssi, name}, ...] first seen
    in the window; present = devices currently in range. Returns (level, stats).
    rssi_floor (dBm), if set, drops adverts weaker than it before counting -- an
    advert with unknown rssi is always kept. Pure: no clock, no I/O -- the caller
    passes an already-windowed event list."""
    if rssi_floor is not None:
        events = [e for e in events
                  if e.get("rssi") is None or e["rssi"] >= rssi_floor]
    new_total = len(events)
    new_random = sum(1 for e in events if e.get("type") == "random")
    suspect = max(3, min_flood // 2)
    if new_random >= min_flood:
        level = "ALERT"
    elif new_random >= suspect or new_total >= min_flood:
        level = "SUSPECT"
    else:
        level = "CLEAR"
    return level, {"new_total": new_total, "new_random": new_random,
                   "present": present, "min": min_flood, "rssi_floor": rssi_floor}


# ---------------------------------------------------------------- sample data
def sample_flood(n_random=24, n_public=3):
    """A crafted spam flood: lots of fresh random addresses plus a few steady
    public devices, all first-seen 'now' (ts filled by the caller)."""
    ev = []
    for _ in range(n_random):
        a = ":".join("%02X" % random.randint(0, 255) for _ in range(6))
        ev.append({"addr": a, "type": "random", "rssi": random.randint(-90, -45),
                   "name": None})
    for i in range(n_public):
        ev.append({"addr": "3C:5C:C4:A1:22:%02X" % i, "type": "public",
                   "rssi": -60 - i, "name": ("Pixel 7", "JBL Flip 5", "Watch")[i]})
    return ev


# ---------------------------------------------------------------- watcher
class Watcher:
    """Reads BLE adverts on a thread, keeps a rolling window of first-sightings,
    and exposes status() to the GUI (mirrors apwatch/pineap)."""

    def __init__(self):
        self.fake = _fake()
        self.min = setting_min()
        self.rssi_floor = setting_rssi()
        self.scanner = None
        self.err = ""
        self.level, self.stats = "CLEAR", {"new_total": 0, "new_random": 0,
                                           "present": 0, "min": self.min,
                                           "rssi_floor": self.rssi_floor}
        self.events = []           # first-sightings within the window
        self.recent = []           # the most recent new devices, for the UI
        self.scans, self.last = 0, 0.0
        self._first = {}           # addr -> LAST seen ts (log each addr once while present)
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

    def _observe(self, now):
        """Return (new_events, present_count) for this tick."""
        if self.fake:
            # emulate a live spam flood: a fresh burst of random addresses each
            # tick, plus a steady few. Keeps the alarm lit for the preview.
            batch = sample_flood(n_random=max(3, self.min // 3 + 2), n_public=2)
            present = len(self._first) + len(batch)
            fresh = []
            for e in batch:
                self._first.setdefault(e["addr"], now)
                fresh.append(dict(e, ts=now))
            return fresh, present
        if self.scanner is None:
            return [], 0
        snap = self.scanner.snapshot()
        fresh = []
        for d in snap:
            a = d["address"]
            if a not in self._first:
                fresh.append({"ts": now, "addr": a,
                              "type": d.get("addr_type") or "?",
                              "rssi": d.get("rssi"), "name": d.get("name")})
            # keep it alive while it's still heard; it only expires after an
            # absence, so a device that stays nearby never re-counts as new
            self._first[a] = d.get("last_seen") or now
        self.err = self.scanner.error or ""
        return fresh, len(snap)

    def _loop(self):
        while not self._stop:
            now = time.time()
            fresh, present = self._observe(now)
            with self._lock:
                self.events.extend(fresh)
                self.events = [e for e in self.events if now - e["ts"] <= WINDOW]
                # forget addresses absent for a while, so they can re-count later
                self._first = {a: t for a, t in self._first.items()
                               if now - t <= WINDOW * 3}
                self.level, self.stats = analyze(self.events, present, self.min,
                                                 self.rssi_floor)
                self.recent = sorted(self.events, key=lambda e: -e["ts"])[:12]
                self.scans += 1
                self.last = now
            self._wake.wait(POLL)
            self._wake.clear()

    def status(self):
        with self._lock:
            return {"level": self.level, "stats": dict(self.stats), "err": self.err,
                    "recent": list(self.recent), "scans": self.scans,
                    "min": self.min, "rssi_floor": self.rssi_floor, "mode": mode()}

    def stop(self):
        self._stop = True
        self._wake.set()
        if self.scanner is not None:
            self.scanner.stop()


if __name__ == "__main__":
    now = time.time()
    ev = [dict(e, ts=now) for e in sample_flood()]
    lvl, st = analyze(ev, present=30, min_flood=20)
    print(lvl, st)
