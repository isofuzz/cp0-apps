#!/usr/bin/env python3
"""Passive Wi-Fi deauth / disassoc attack detector.

"Deauthentication" and "disassociation" frames tell a device: you're off the
network now. A handful happen normally (roaming, a congested band). A flood of
them is an attack: a deauth or jamming tool kicking devices off Wi-Fi, often to
force a handshake capture, push people onto an evil-twin, or to disrupt.

sentry listens in monitor mode on the Wi-Fi adapter and raises a threat level when
the deauth rate spikes, showing which networks are being hit. It is passive: it only
listens, and never sends a deauth itself.

Nothing here draws; main.py imports it. Headless (FAKE) or with the explicit
SENTRY_DEMO=1 setting, calm air with the occasional simulated attack burst
streams in so every screen renders. On the device with no adapter or tshark the
source is "unavailable" (never simulated), and if the capture dies it is
"failed": status()["source"] says which, and only "live" may sound the alarm.
"""
import collections
import os
import subprocess
import sys
import threading
import time

# The shared USB Wi-Fi adapter driver (mt7612u, any common chipset) is the
# single source of truth for monitor mode and the warm-up, shared by every Wi-Fi app. Ships to site-packages with the SDK;
# add the repo SDK dir too so a dev checkout / preview finds it.
_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)
import mt7612u as mt

_DN = subprocess.DEVNULL
HOP_CHANNELS = (1, 6, 11)              # fallback; the real list is per adapter
HOP_5GHZ = True                         # hop 5 GHz too when the adapter handles it
WIN = 3.0                               # rolling window (s) for the rate
ELEVATED, ATTACK = 4, 15                # deauths-in-window thresholds

# shared driver primitives: one source of truth in mt7612u
_sudo = mt._sudo
_kill_captures = mt.kill_captures
find_iface = mt.find_iface

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def _demo():
    """Explicit demo mode (setting SENTRY_DEMO=1): simulated data on purpose."""
    try:
        v = cp0.setting("SENTRY_DEMO", "0")
    except Exception:  # noqa: BLE001
        v = os.environ.get("CP0_SENTRY_DEMO", "0")
    return str(v).strip().lower() in ("1", "yes", "true", "on")


def level_of(rate):
    """Threat level name for a deauth-in-window count."""
    if rate >= ATTACK:
        return "ATTACK"
    if rate >= ELEVATED:
        return "ELEVATED"
    return "CLEAR"


class Watcher:
    def __init__(self, fake=None, demo=None):
        from shutil import which
        # Simulated data only when FAKE (preview/headless) or explicit demo.
        self.fake = bool(_fake() if fake is None else fake) or \
            bool(_demo() if demo is None else demo)
        self.iface = None if self.fake else find_iface()
        self.why = ""                            # why there's no live data
        if not self.fake:
            if not self.iface:
                self.why = "no monitor-mode Wi-Fi adapter (plug in the Alfa)"
            elif not which("tshark"):
                self.why = "tshark is not installed"
        self.failed = ""                         # the live capture died
        self.total = 0
        self._events = collections.deque()      # timestamps in the window
        self._recent = collections.deque()       # (t, bssid) for windowed targets
        self._lock = threading.Lock()
        self._stop = False
        self._proc = None
        self.channels = HOP_CHANNELS

    @property
    def source(self):
        """live | sample | unavailable | failed."""
        if self.fake:
            return "sample"
        if self.why:
            return "unavailable"
        if self.failed:
            return "failed"
        return "live"

    def monitor_up(self):
        if self.source == "live":
            mt.monitor_up(self.iface)

    def _warm(self):
        """Confirm RX is really flowing before capturing (and re-kick the
        mt76x2u cold-RX glitch); one source of truth in mt7612u.warm."""
        return bool(self.fake) or mt.warm(self.iface)

    def start(self):
        self._stop = False
        if self.fake:
            threading.Thread(target=self._fake_loop, daemon=True).start()
            return
        if self.why:                             # unavailable: nothing to run
            return
        self.channels = mt.scan_channels(self.iface, five=HOP_5GHZ) or HOP_CHANNELS
        self._warm()
        # deauth (0x0c) or disassoc (0x0a) management frames
        try:
            self._proc = subprocess.Popen(
                ["sudo", "-n", "tshark", "-i", self.iface, "-l", "-n",
                 "-Y", "wlan.fc.type_subtype==0x0c || wlan.fc.type_subtype==0x0a",
                 "-T", "fields", "-e", "wlan.bssid", "-e", "wlan.sa", "-e", "wlan.da"],
                stdout=subprocess.PIPE, stderr=_DN, text=True)
        except OSError as e:
            self.failed = "could not start tshark: %s" % e
            return
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._hopper, daemon=True).start()

    def _hopper(self):
        ci = 0
        while not self._stop:
            _sudo("iw", "dev", self.iface, "set", "channel",
                  str(self.channels[ci % len(self.channels)]))
            ci += 1
            time.sleep(2.5)

    def _reader(self):
        proc = self._proc
        try:
            for line in proc.stdout:
                if self._stop:
                    break
                p = line.rstrip("\n").split("\t")
                bssid = (p[0] if p and p[0] else (p[1] if len(p) > 1 else "")).lower()
                self._hit(bssid)
        except Exception as e:  # noqa: BLE001
            if not self._stop:
                self.failed = "capture read error: %s" % e
            return
        if not self._stop:
            # tshark exited on its own (adapter unplugged, sudo refused...):
            # say so instead of drifting to a quiet "CLEAR"
            rc = proc.poll()
            self.failed = "capture stopped%s" % ("" if rc is None else " (exit %s)" % rc)

    def _hit(self, bssid):
        now = time.time()
        with self._lock:
            self.total += 1
            self._events.append(now)
            if bssid:
                self._recent.append((now, bssid))

    def _fake_loop(self):
        import random
        aps = ["10:da:43:b6:ee:70", "3c:37:86:db:17:fc", "2c:ea:dc:96:16:8f"]
        while not self._stop:
            phase = time.time() % 18.0
            if phase < 4.0:                       # ~4 s attack burst every 18 s
                for _ in range(random.randint(2, 5)):
                    self._hit(random.choice(aps[:1]))   # one AP getting hammered
                time.sleep(0.2)
            else:
                if random.random() < 0.25:        # the odd normal deauth
                    self._hit(random.choice(aps))
                time.sleep(0.4)

    def _prune(self, now):
        while self._events and now - self._events[0] > WIN:
            self._events.popleft()
        while self._recent and now - self._recent[0][0] > WIN:
            self._recent.popleft()

    def status(self):
        now = time.time()
        with self._lock:
            self._prune(now)
            rate = len(self._events)
            win_targets = collections.Counter(b for _, b in self._recent)
            top = win_targets.most_common(3)
            return {"rate": rate, "level": level_of(rate), "total": self.total,
                    "per_sec": rate / WIN, "top": top, "source": self.source,
                    "why": self.why or self.failed}

    def stop(self):
        self._stop = True
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        self._proc = None
        if not self.fake and not self.why:
            _kill_captures()


if __name__ == "__main__":          # headless self-check (runs fake)
    w = Watcher(fake=True); w.start()
    for _ in range(6):
        time.sleep(1)
        s = w.status()
        print("level=%-8s rate=%2d/win total=%d top=%s"
              % (s["level"], s["rate"], s["total"], s["top"][:1]))
    w.stop()
