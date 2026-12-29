#!/usr/bin/env python3
"""Ultrasonic beacon detector for bugsweep: near-silent tones in a room.

Some apps, TV ads, shops and venues play tones at about 17.5-22 kHz, too high
for most adults to hear but easy for a phone's microphone. They are used to
link devices to each other or to log a visit (cross-device tracking: the
SilverPush / Lisnr / Shopkick family). This listens with the Zero's own
microphone and flags narrow tones that stand out from the room's noise.

What the hardware hears (measured on a CardputerZero, ES8389 codec): capture
runs at 48 kHz through PipeWire, so the ceiling is 24 kHz. Tones played from
the Zero's own speaker at 15-23 kHz came back 65-80 dB over the noise floor,
and a tone 74 dB quieter was still 9 dB clear. The analysis band is
16-23.5 kHz (the top 0.5 kHz is the anti-alias roll-off).

How it works:
  * pw-record (or arecord) streams 16-bit mono at 48 kHz; only while the
    ultrasonic screen is open. Nothing is recorded to disk.
  * 4096-point Hann FFT every 2048 samples (11.7 Hz bins, ~23 frames/s).
  * Each bin keeps its own noise floor: a slow average of its power (a few
    seconds), frozen under a detected tone so a beacon can't raise its own
    floor. Noise alone clears it by 12 dB about once in 10^7 bins.
  * A peak DETECT_DB over both its bin floor and the band median is a tone.
    Tones within MATCH_HZ are one track; a track that has been on for
    MIN_ON_S in total is a HIT (logged once, beeps).
  * Pattern: steady (on the whole time), pulsed (repeats; median period), or
    multi-tone (3+ pitches within 1.5 kHz starting within 2 s: data).

The log (pitch, level, time, pattern) is appended to <data>/ultrasonic.jsonl
when a hit ends. Pitches you have identified (a charger whine) go in
<data>/ultrasonic-ignore.json.

Headless without CP0_REAL, a synthetic room (a pulsed 18.6 kHz beacon, a weak
steady 21 kHz tone and a multi-tone burst) runs through the same analyzer.
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time

import numpy as np

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

RATE = 48000
N = 4096                    # FFT size: 11.7 Hz bins
HOP = 2048                  # 50 % overlap: ~23 frames/s
F_LO, F_HI = 16000.0, 23500.0
BEACON_LO, BEACON_HI = 17500.0, 22000.0     # where tracking beacons usually sit
DETECT_DB = 12.0            # tone must clear its bin floor and the band median by this
MATCH_HZ = 40.0             # peaks this close are the same tone
MIN_ON_S = 0.25             # on-time before a track counts as a hit
FORGET_S = 8.0              # a track silent this long is closed (and logged)
WARMUP_FRAMES = 12          # ~0.5 s to learn the floor before detecting
MULTI_SPAN_HZ = 1500.0
MULTI_WINDOW_S = 2.0
IGNORE_HZ = 50.0

FRAME_S = HOP / float(RATE)
_WIN = np.hanning(N).astype(np.float32)
_WSUM = float(_WIN.sum())
_FREQS = np.fft.rfftfreq(N, 1.0 / RATE)
_BAND = np.where((_FREQS >= F_LO) & (_FREQS <= F_HI))[0]
BAND_FREQS = _FREQS[_BAND]
BIN_HZ = RATE / float(N)


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def data_dir():
    d = os.environ.get("BUGSWEEP_DATA")
    if not d:
        d = (os.path.join(tempfile.gettempdir(), "bugsweep-sample") if _fake()
             else os.path.expanduser("~/.local/share/bugsweep"))
    return d


def log_path():
    return os.path.join(data_dir(), "ultrasonic.jsonl")


def ignore_path():
    return os.path.join(data_dir(), "ultrasonic-ignore.json")


def load_ignored():
    try:
        with open(ignore_path()) as f:
            return [float(x) for x in json.load(f)]
    except (OSError, ValueError, TypeError):
        return []


def save_ignored(freqs):
    """Write the ignore list atomically. Returns True on success, False if the
    disk refused (never raises)."""
    try:
        os.makedirs(data_dir(), exist_ok=True)
        tmp = ignore_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(sorted(round(float(x), 1) for x in freqs), f)
        os.replace(tmp, ignore_path())
        return True
    except OSError:
        return False


def load_log(limit=200):
    """The hit log, newest first. A truncated/garbled line (power cut mid-write)
    is skipped instead of hiding the whole history."""
    rows = []
    try:
        with open(log_path(), errors="replace") as f:
            for ln in f:
                if not ln.strip():
                    continue
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    rows.append(r)
    except OSError:
        return []
    return rows[-limit:][::-1]


def fmt_khz(hz):
    return "%.2f" % (hz / 1000.0)


def fmt_dur(s):
    s = int(round(s))
    return "%d:%02d" % (s // 60, s % 60)


def capture_cmd():
    """The raw s16 mono 48 kHz capture command, or None. pw-cat/pw-record need
    --raw for stdin/stdout; without it they try to parse a sound file."""
    if shutil.which("pw-record"):
        return ["pw-record", "--raw", "--format", "s16", "--rate", str(RATE),
                "--channels", "1", "-"]
    if shutil.which("arecord"):
        return ["arecord", "-q", "-f", "S16_LE", "-r", str(RATE), "-c", "1",
                "-t", "raw", "-"]
    return None


def tool_name():
    if _fake():
        return "sample"
    c = capture_cmd()
    return c[0] if c else None


# ---------------------------------------------------------------- analyzer
class Track:
    __slots__ = ("id", "f", "first", "last_on", "on_s", "on", "starts", "peak",
                 "snr", "hit", "group")

    def __init__(self, tid, f, t, db, snr):
        self.id, self.f, self.first, self.last_on = tid, f, t, t
        self.on_s, self.on, self.starts = 0.0, True, [t]
        self.peak, self.snr, self.hit, self.group = db, snr, False, None

    def pattern(self):
        if self.group:
            return "multi-tone"
        if len(self.starts) >= 3:
            gaps = np.diff(self.starts)
            return "pulsed %.1fs" % float(np.median(gaps))
        span = max(FRAME_S, self.last_on - self.first + FRAME_S)
        if span < 1.0:
            return "tone"
        if len(self.starts) == 1 and self.on_s >= 0.8 * span:
            return "steady"
        return "intermittent"

    def as_hit(self):
        return {"id": self.id, "t": self.first, "freq": round(self.f, 1), "peak_dbfs": round(self.peak, 1),
                "snr": round(self.snr, 1), "on_s": round(self.on_s, 2),
                "span_s": round(self.last_on - self.first + FRAME_S, 2),
                "pulses": len(self.starts), "pattern": self.pattern(),
                "beacon_band": BEACON_LO <= self.f <= BEACON_HI}


class Analyzer:
    """Pure numpy: feed() float samples in [-1, 1] at RATE; read status().
    Same code for the live mic, the synthetic room and the selftest."""

    def __init__(self, ignored=None, on_hit=None):
        self.ignored = list(ignored or [])
        self.on_hit = on_hit
        self.floor = None
        self.frames = 0
        self.t = 0.0                    # stream time (s), from the sample count
        self.spec = np.full(len(_BAND), -140.0, dtype=np.float32)
        self.tracks = {}
        self.closed = []                # finished hits, oldest first
        self._next_id = 1
        self._buf = np.zeros(0, dtype=np.float32)
        self.quiet_until = 0.0          # stream time before which hits are muted

    # -- input
    def feed(self, x):
        self._buf = np.concatenate([self._buf, np.asarray(x, dtype=np.float32)])
        while len(self._buf) >= N:
            self._frame(self._buf[:N])
            self._buf = self._buf[HOP:]

    def feed_s16(self, raw):
        self.feed(np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0)

    # -- one frame
    def _frame(self, x):
        self.frames += 1
        self.t += FRAME_S
        mag = np.abs(np.fft.rfft(x * _WIN))[_BAND]
        db = (20.0 * np.log10(mag * 2.0 / _WSUM + 1e-12)).astype(np.float32)
        self.spec = db
        pw = 10.0 ** (db / 10.0)
        if self.floor is None:
            self._pfloor = pw.copy()
            self.floor = db.copy()
            return
        med = float(np.median(db))
        peaks = []
        if self.frames > WARMUP_FRAMES:
            over = (db - self.floor >= DETECT_DB) & (db - med >= DETECT_DB)
            idx = np.where(over)[0]
            # local maxima, merged so one tone (+ its window skirts) is one peak
            groups = []
            for i in idx:
                if groups and i - groups[-1][-1] <= 3:
                    groups[-1].append(i)
                else:
                    groups.append([i])
            for g in groups:
                k = max(g, key=lambda j: db[j])
                # parabolic interpolation for a sub-bin frequency
                f = float(BAND_FREQS[k])
                if 0 < k < len(db) - 1:
                    a, b, c = db[k - 1], db[k], db[k + 1]
                    den = a - 2 * b + c
                    if den != 0:
                        f += float(0.5 * (a - c) / den) * BIN_HZ
                peaks.append((f, float(db[k]), float(db[k] - self.floor[k]), k))
        # floor: per-bin mean power, ~2 s memory (fast while warming), frozen near tones
        hold = np.zeros(len(db), dtype=bool)
        for _, _, _, k in peaks:
            hold[max(0, k - 4):k + 5] = True
        a = 0.3 if self.frames <= WARMUP_FRAMES else 0.02
        upd = np.where(hold, 0.0, a).astype(np.float32)
        self._pfloor += upd * (pw - self._pfloor)
        self.floor = (10.0 * np.log10(self._pfloor + 1e-24)).astype(np.float32)
        self._track(peaks)

    def _ignored(self, f):
        return any(abs(f - g) <= IGNORE_HZ for g in self.ignored)

    def _track(self, peaks):
        t = self.t
        seen = set()
        for f, db, snr, _ in peaks:
            if self._ignored(f):
                continue
            best = None
            for tr in self.tracks.values():
                if tr.id not in seen and abs(tr.f - f) <= MATCH_HZ:
                    if best is None or abs(tr.f - f) < abs(best.f - f):
                        best = tr
            if best is None:
                best = Track(self._next_id, f, t, db, snr)
                self._next_id += 1
                self.tracks[best.id] = best
            else:
                if not best.on:
                    best.starts.append(t)
                best.f = 0.8 * best.f + 0.2 * f
                best.last_on = t
                best.peak = max(best.peak, db)
                best.snr = max(best.snr, snr)
            best.on = True
            best.on_s += FRAME_S
            seen.add(best.id)
        for tr in list(self.tracks.values()):
            if tr.id not in seen:
                tr.on = False
                if t - tr.last_on > FORGET_S:
                    self._close(tr)
            elif not tr.hit and tr.on_s >= MIN_ON_S:
                tr.hit = True
                self._group(tr)
                if self.on_hit and t >= self.quiet_until:
                    self.on_hit(tr.as_hit())

    def _group(self, tr):
        """3+ pitches inside 1.5 kHz that all started within 2 s: data, not a whine."""
        near = [o for o in self.tracks.values()
                if abs(o.f - tr.f) <= MULTI_SPAN_HZ and abs(o.first - tr.first) <= MULTI_WINDOW_S]
        if len(near) >= 3:
            g = min(o.id for o in near)
            for o in near:
                o.group = g

    def _close(self, tr):
        del self.tracks[tr.id]
        if tr.hit:
            self.closed.append(tr.as_hit())

    def close_all(self):
        for tr in list(self.tracks.values()):
            self._close(tr)
        out, self.closed = self.closed, []
        return out

    def drain_closed(self):
        out, self.closed = self.closed, []
        return out

    # -- reading
    def floor_dbfs(self):
        return None if self.floor is None else float(np.median(self.floor))

    def active(self):
        """Hit tracks, sounding now first, then by strength."""
        hs = [tr for tr in self.tracks.values() if tr.hit]
        hs.sort(key=lambda tr: (not tr.on, -tr.snr))
        return hs

    def columns(self, n, span_db=45.0):
        """The band as `n` 0..1 bars (max-hold per column), 0 = 5 dB under the
        median floor, 1 = span_db over it."""
        if self.floor is None:
            return [0.0] * n
        base = float(np.median(self.floor)) - 5.0
        edges = np.linspace(0, len(self.spec), n + 1).astype(int)
        out = []
        for i in range(n):
            seg = self.spec[edges[i]:max(edges[i] + 1, edges[i + 1])]
            out.append(float(np.clip((float(seg.max()) - base) / span_db, 0.0, 1.0)))
        return out


# ---------------------------------------------------------------- synthetic room
def synth(seconds, t0=0.0, seed=1, floor_dbfs=-100.0, beacon=True, steady=True, burst=True):
    """A room at RATE: white noise plus the sample beacons. t0 lets a caller
    generate consecutive chunks of one continuous scene."""
    rng = np.random.RandomState(seed + int(t0 * 10))
    n = int(seconds * RATE)
    t = t0 + np.arange(n) / RATE
    # white noise whose per-bin Hann level sits near floor_dbfs
    sigma = 10 ** (floor_dbfs / 20.0) * _WSUM / 2.0 / np.sqrt(np.sum(_WIN ** 2))
    x = rng.normal(0, sigma, n)
    if beacon:          # 18.6 kHz, 0.5 s on every 2 s, from t=2 s
        on = (t >= 2.0) & (((t - 2.0) % 2.0) < 0.5)
        x += on * 10 ** (-70 / 20.0) * np.sin(2 * np.pi * 18600.0 * t)
    if steady:          # weak steady 21 kHz from t=5 s
        x += (t >= 5.0) * 10 ** (-80 / 20.0) * np.sin(2 * np.pi * 21000.0 * t)
    if burst:           # three pitches 19.2/19.5/19.8 kHz, 0.6 s each, every 12 s from t=8
        ph = (t - 8.0) % 12.0
        live = t >= 8.0
        for i, f in enumerate((19200.0, 19500.0, 19800.0)):
            on = live & (ph >= i * 0.2) & (ph < i * 0.2 + 0.6)
            x += on * 10 ** (-72 / 20.0) * np.sin(2 * np.pi * f * t)
    return x.astype(np.float32)


# ---------------------------------------------------------------- live listener
class Listener:
    """Owns the mic only between start() and stop(). Reads raw s16 from the
    capture tool in a thread and feeds the Analyzer; FAKE paces the synthetic
    room in real time instead. Hits are queued for the UI (beep/flash) and
    finished hits are appended to the log file."""

    def __init__(self):
        self.fake = _fake()
        self.ignored = load_ignored()
        self.an = Analyzer(self.ignored, on_hit=self._hit)
        self.err = ""
        self.started = time.time()
        self._rows = {}                 # track id -> hit row, this session
        self._new = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._proc = None
        self._thread = None

    def start(self):
        if self.fake:
            self._thread = threading.Thread(target=self._fake_loop, daemon=True)
        else:
            cmd = capture_cmd()
            if not cmd:
                self.err = "no pw-record or arecord on this device"
                return self
            try:
                self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                              stderr=subprocess.DEVNULL)
            except OSError as e:
                self.err = "microphone failed to start: %s" % e
                return self
            self._thread = threading.Thread(target=self._mic_loop, daemon=True)
        self._thread.start()
        return self

    def _mic_loop(self):
        while not self._stop.is_set():
            raw = self._proc.stdout.read(HOP * 2)
            if not raw:
                if not self._stop.is_set():
                    self.err = "the microphone stream stopped"
                break
            with self._lock:
                self.an.feed_s16(raw)
                self._persist()

    def _fake_loop(self):
        t0 = 0.0
        step = 0.1
        while not self._stop.is_set():
            chunk = synth(step, t0=t0)
            with self._lock:
                self.an.feed(chunk)
                self._persist()
            t0 += step
            self._stop.wait(step)

    def _hit(self, h):
        h = dict(h, wall=time.time(), live=True)
        self._new.append(h)
        self._rows[h["id"]] = h

    def _persist(self):
        done = self.an.drain_closed()
        for r in done:
            if r["id"] in self._rows:
                self._rows[r["id"]].update(r, live=False)
        if done and not self.fake:
            self._append(done)

    def _session_hits(self):
        """This session's hits, newest first, live ones refreshed."""
        for tr in self.an.tracks.values():
            if tr.hit and tr.id in self._rows:
                self._rows[tr.id].update(tr.as_hit(), live=True, on=tr.on)
        return sorted((dict(r) for r in self._rows.values()),
                      key=lambda r: r["wall"], reverse=True)

    def _append(self, rows):
        try:
            os.makedirs(data_dir(), exist_ok=True)
            now = time.time()
            with open(log_path(), "a") as f:
                for r in rows:
                    r = {k: v for k, v in r.items() if k != "id"}
                    r["wall"] = round(now - (self.an.t - r["t"]), 1)
                    f.write(json.dumps(r) + "\n")
        except OSError:
            pass

    def new_hits(self):
        """Hits that qualified since the last call (for the beep and flash)."""
        with self._lock:
            out, self._new = self._new, []
        return out

    def quiet(self, seconds):
        """Mute hit alerts briefly (while our own beep plays)."""
        with self._lock:
            self.an.quiet_until = self.an.t + seconds

    def ignore(self, freq):
        """Ignore a pitch from now on. Returns False if it couldn't be saved
        (it is still ignored for this session)."""
        with self._lock:
            self.ignored.append(float(freq))
            self.an.ignored = self.ignored
            for tr in list(self.an.tracks.values()):
                if abs(tr.f - freq) <= IGNORE_HZ:
                    del self.an.tracks[tr.id]
            self._rows = {k: r for k, r in self._rows.items()
                          if abs(r["freq"] - freq) > IGNORE_HZ}
            ignored = list(self.ignored)
        return save_ignored(ignored)

    def status(self, cols=0):
        with self._lock:
            an = self.an
            act = [{"freq": tr.f, "snr": tr.snr, "peak": tr.peak, "on": tr.on,
                    "on_s": tr.on_s, "pattern": tr.pattern(),
                    "age": an.t - tr.first} for tr in an.active()]
            return {"err": self.err, "elapsed": time.time() - self.started,
                    "frames": an.frames, "floor": an.floor_dbfs(),
                    "warming": an.frames <= WARMUP_FRAMES,
                    "active": act, "hits": self._session_hits(),
                    "cols": an.columns(cols) if cols else None}

    def stop(self):
        self._stop.set()
        if self._proc:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass
            self._proc = None
        with self._lock:
            done = self.an.close_all()
        if done and not self.fake:
            self._append(done)


def listen_sync(seconds):
    """Run the listener for `seconds` (CLI): returns (status, finished hits)."""
    ls = Listener().start()
    end = time.time() + seconds
    while time.time() < end and not ls.err:
        time.sleep(0.2)
    st = ls.status()
    ls.stop()
    return st, ls
