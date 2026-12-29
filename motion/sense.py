"""wraith backend: Wi-Fi amplitude motion sensing on the Alfa MT7612U.

This is not CSI; the MT7612U exposes no subcarrier data (see docs/wifi-csi.md).
The Alfa goes into monitor mode, locks onto one strong fixed AP, and tshark
streams the per-chain RSSI of that AP's beacons. In a still room the signal is
steady. A body moving near the link path changes the multipath and the
per-chain RSSI fluctuates. metrics() reports:
  score    short-window RSSI variability (motion intensity)
  balance  difference in fluctuation between the two antennas, a rough
           left/right lean (amplitude only, not a bearing)
  level    mean signal in dBm
  rate     frames per second

The interface is found by its mt76x2 driver (find_iface), so no interface name
is hardcoded. Needs passwordless sudo for `iw`, `ip` and `tshark` (Gh0st OS
has it). With no adapter plugged in, a fake generator runs so every screen
still renders and animates.
"""
import collections
import os
import statistics
import subprocess
import sys
import threading
import time

# mt7612u (shared by the Wi-Fi apps) handles monitor mode and the cold-RX
# re-kick. It ships to site-packages with the SDK; the repo SDK dir is added so
# a development checkout and the previewer find it too.
_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)
import mt7612u as mt

WIN = 3.0                         # rolling window (s)
SCAN_CHANNELS = (1, 6, 11)        # 2.4 GHz; 5 GHz monitor is flaky on mt76x2u
_DN = subprocess.DEVNULL

# shared driver primitives from mt7612u
_sudo = mt._sudo
_kill_captures = mt.kill_captures
find_iface = mt.find_iface


class Sensor:
    def __init__(self):
        from shutil import which
        self.iface = find_iface()
        self.fake = not (self.iface and which("tshark"))
        self.bssid = None
        self.ssid = None
        self.channel = None
        self.error = None
        self._samples = collections.deque()      # (t, [per-chain dBm])
        self._lock = threading.Lock()
        self._proc = None
        self._threads = []
        self._stop = False

    # -------- lifecycle
    def monitor_up(self):
        if not self.fake:
            mt.monitor_up(self.iface)

    def _rekick(self):
        """Bounce the monitor vif awake (works around the mt76x2u cold-RX glitch)."""
        mt._rekick(self.iface)

    def _sweep(self, window):
        """One channel-hopping beacon capture. Returns the raw tshark field lines."""
        _kill_captures()
        _sudo("iw", "dev", self.iface, "set", "channel", str(SCAN_CHANNELS[0]))
        proc = subprocess.Popen(
            ["sudo", "-n", "tshark", "-i", self.iface, "-l", "-n",
             "-Y", "wlan.fc.type_subtype==0x08",
             "-T", "fields", "-e", "wlan.sa", "-e", "wlan.ssid",
             "-e", "radiotap.dbm_antsignal", "-e", "wlan.ds.current_channel"],
            stdout=subprocess.PIPE, stderr=_DN, text=True)
        lines = []
        th = threading.Thread(target=lambda: lines.extend(proc.stdout), daemon=True)
        th.start()
        deadline = time.time() + window
        ci = 0
        while time.time() < deadline:
            _sudo("iw", "dev", self.iface, "set", "channel",
                  str(SCAN_CHANNELS[ci % len(SCAN_CHANNELS)]))
            ci += 1
            time.sleep(1.3)
        try:
            proc.terminate()
        except Exception:         # noqa: BLE001
            pass
        _kill_captures()
        th.join(timeout=1.0)
        return lines

    def scan_aps(self, window=8.0):
        """Return [(bssid, ssid, level, channel)], best sensing source first.
        A single tshark pays the ~3 s dissector startup once, and channels are
        hopped while it streams beacons (-l flushes per packet). Each AP's
        channel comes from its beacon's DS field, so hop timing doesn't matter.

        A capture with zero frames means the radio didn't deliver (a cold
        mt76x2u bring-up; any inhabited area has beacons), so the vif is
        re-kicked and the sweep repeated. A successful sweep also leaves the
        radio warm for the lock_on stream that follows."""
        if self.fake:
            return [("de:ad:be:ef:00:01", "FAKE-NET", -42, 6)]
        lines = []
        for attempt in range(3):
            lines = self._sweep(window if attempt == 0 else min(window, 4.0))
            if lines:
                break
            self._rekick()
        best = {}                 # bssid -> [bssid, ssid, level, channel, count]
        for line in lines:
            p = line.rstrip("\n").split("\t")
            if len(p) < 3 or not p[0] or not p[2]:
                continue
            try:
                lvl = max(float(x) for x in p[2].split(",") if x)
            except ValueError:
                continue
            try:
                ch = int(p[3]) if len(p) > 3 and p[3] else SCAN_CHANNELS[0]
            except ValueError:
                ch = SCAN_CHANNELS[0]
            cur = best.get(p[0])
            if cur is None:
                best[p[0]] = [p[0], _hex_ssid(p[1]), lvl, ch, 1]
            else:
                cur[4] += 1
                if lvl > cur[2]:
                    cur[2], cur[3] = lvl, ch
        # Best sensing source: a reasonably strong AP (> -65 dBm) with the most
        # frames, since frame rate gives a steadier motion signal than raw dBm.
        # A very strong but quiet AP makes a noisy sensor. If every AP is weak,
        # this falls back to the strongest.
        def key(c):
            return (c[2] > -65, c[4], c[2])
        return [tuple(c[:4]) for c in sorted(best.values(), key=key, reverse=True)]

    def lock_on(self, bssid, ssid, channel):
        self.stop()
        self.bssid, self.ssid, self.channel = bssid, ssid, channel
        self._stop = False
        with self._lock:
            self._samples.clear()
        if self.fake:
            t = threading.Thread(target=self._fake_reader, daemon=True)
        else:
            _sudo("iw", "dev", self.iface, "set", "channel", str(channel))
            # Beacons only (type/subtype 0x08) from the locked AP. They go out at
            # a fixed low rate and TX power on a steady ~10-100 ms cadence. Data
            # frames are rate- and power-adapted and bursty, which shows up as
            # motion that never happened. A clean reference matters more than
            # frame count (see docs/wifi-csi.md and "Et Tu Alexa", NDSS 2020).
            self._proc = subprocess.Popen(
                ["sudo", "-n", "tshark", "-i", self.iface, "-l", "-n",
                 "-Y", "wlan.fc.type_subtype==0x08 && wlan.sa==" + bssid,
                 "-T", "fields", "-e", "frame.time_epoch", "-e", "radiotap.dbm_antsignal"],
                stdout=subprocess.PIPE, stderr=_DN, text=True)
            t = threading.Thread(target=self._reader, daemon=True)
        t.start()
        self._threads.append(t)

    def _reader(self):
        for line in self._proc.stdout:
            if self._stop:
                break
            p = line.rstrip("\n").split("\t")
            if len(p) < 2 or not p[1]:
                continue
            try:
                t = float(p[0])
                chains = [float(x) for x in p[1].split(",") if x]
            except ValueError:
                continue
            if chains:
                self._push(t, chains)

    def _fake_reader(self):
        t = time.time()
        while not self._stop:
            t += 0.08
            import math
            import random
            phase = time.time()
            # motion bursts ~every 6 s for ~2 s
            moving = (phase % 6.0) < 2.0
            # Correlated jitter dominates, with a smaller anti-correlated swing
            # for a faint lean, so the correlation gate and lean maths behave as
            # they would on hardware.
            jitter = (random.gauss(0, 2.4) if moving else random.gauss(0, 0.4))
            swing = (random.gauss(0, 1.0) if moving else 0.0)
            base = -45 + 1.5 * math.sin(phase * 0.6)      # slow drift / "breathing"
            self._push(t, [base + jitter + swing, base + jitter - swing])
            time.sleep(0.08)

    def _push(self, t, chains):
        with self._lock:
            self._samples.append((t, chains))
            while self._samples and t - self._samples[0][0] > WIN:
                self._samples.popleft()

    # -------- readout
    def metrics(self):
        with self._lock:
            samp = list(self._samples)
        if len(samp) < 6:
            return {"ready": False, "rate": len(samp) / WIN, "nsamp": len(samp),
                    "score": 0.0, "balance": 0.0, "level": None, "corr": 0.0}
        nch = min(len(c) for _, c in samp)
        series = [[c[i] for _, c in samp] for i in range(nch)]
        # Use the first difference of each chain. Motion is a fast wobble, while
        # AGC settling, temperature drift and the AP's power control are slow.
        # Differencing removes the slow part, so a still room reads near 0.
        diffs = [[s[k] - s[k - 1] for k in range(1, len(s))] for s in series]
        stds = [statistics.pstdev(d) if len(d) > 1 else 0.0 for d in diffs]
        score = sum(stds) / len(stds) if stds else 0.0
        level = statistics.mean(statistics.mean(c[:nch]) for _, c in samp)
        # balance: which antenna fluctuates more (that one faces the mover),
        # rather than the fixed gain offset between them.
        # corr: whether both chains wobble together. Real motion disturbs the
        # shared multipath on both; single-chain electrical noise does not, so
        # the UI gates on it to reject glitches.
        balance, corr = 0.0, 1.0
        if nch >= 2:
            balance = statistics.pstdev(series[0]) - statistics.pstdev(series[1])
            corr = _pearson(diffs[0], diffs[1])
        return {"ready": True, "rate": len(samp) / WIN, "nsamp": len(samp),
                "score": score, "balance": balance, "level": level,
                "corr": corr, "chains": nch}

    def stop(self):
        self._stop = True
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:     # noqa: BLE001
                pass
        self._proc = None
        if not self.fake:
            _kill_captures()      # reap the dumpcap child tshark leaves behind


def _pearson(a, b):
    """Pearson correlation of two series, in [-1, 1]. Returns 1.0 with fewer
    than 3 samples (nothing to gate on) and 0.0 when either is constant."""
    n = min(len(a), len(b))
    if n < 3:
        return 1.0
    a, b = a[:n], b[:n]
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((x - mb) ** 2 for x in b)
    if va <= 0 or vb <= 0:
        return 0.0
    cov = sum((a[k] - ma) * (b[k] - mb) for k in range(n))
    return cov / (va ** 0.5 * vb ** 0.5)


def _hex_ssid(h):
    if not h:
        return "(hidden)"
    try:
        s = bytes.fromhex(h).decode("utf-8", "replace")
        return s if s.strip() else "(hidden)"
    except ValueError:
        return h
