#!/usr/bin/env python3
"""UI-free logic for handshake: capture your own Wi-Fi network's handshake or
PMKID, then crack it with hashcat. main.py (the screens) and cli.py (the JSON
CLI) both import this; neither is imported here.

Joins what `recon` (capture) and `recover` (crack) do into one guided flow:
pick a network, confirm the listen (and, only if you opt in, a deauth), watch
the capture, then crack it with hashcat (mode 22000) against rockyou.

Adapter detection and monitor mode are not reimplemented here: they come from
the shared `wifi_attack` SDK module (apps/sdk/python/wifi_attack.py), the same
driver `recon` uses, so both apps agree on what "a monitor-capable adapter" is
and tear it down the same way. The capture and crack classes below are this
app's own, in the same style as recon/backend.py's Capture/PmkidCapture/Crack,
but they are not imported from there.

Real tools, only ever on the device and only past the confirm screen:
  * capture: hcxdumptool, filtered to one BSSID. Passive by default; with
    deauth opted in on the confirm screen it also sends disassociation frames
    to nudge a connected device into reconnecting.
  * convert: hcxpcapngtool, capture file -> a hashcat 22000 hash.
  * crack: hashcat -m 22000 against /usr/share/wordlists/rockyou.txt.

FAKE gate (same shape as apps/scan/scan.py):
  * On the device (not headless, or CP0_REAL=1), real tools run.
  * Headless with no CP0_REAL (a computer, cp0-preview, selftest, the CLI)
    serves sample data: a sample network list, a sample captured handshake,
    a sample crack run. Nothing is ever capturtured, deauthed or hashcat'd in
    this mode. Force the sample anywhere with CP0_FAKE=1.
Importing or previewing never needs a radio, root, or a tool installed.

Only capture or crack handshakes on networks you own, or are explicitly
allowed to test. The copy in main.py repeats this; nothing here reaches past
the one BSSID you picked and confirmed.
"""
import os
import re
import shutil
import subprocess
import sys
import threading
import time

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

# The shared Wi-Fi driver (adapter detection, monitor mode, managed/monitor
# scan) lives in the SDK so recon and handshake agree on it. Add the repo SDK
# dir so dev and preview on a computer find it; on the device it resolves from
# site-packages.
_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)
import wifi_attack as wa  # noqa: E402

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
WORDLIST = "/usr/share/wordlists/rockyou.txt"
ROCKYOU_LINES = 14_344_392           # real rockyou.txt line count, for the % shown while cracking
CAPTURE_POLL = 3.0                   # seconds between real hcxpcapngtool re-checks


# ---------------------------------------------------------------- fake gate
def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()


# ---------------------------------------------------------------- sample data
# A sample neighborhood so the preview and selftest render end-to-end with no
# radio. Two networks carry clients (a handshake is capturable by watching for
# one to reconnect); two carry none (only a clientless PMKID grab applies).
_FAKE_NETS = [
    {"ssid": "home-wifi", "bssid": "a1:b2:c3:d4:e5:01", "chan": "6", "sig": 88,
     "sec": "wpa2", "clients": [{"mac": "de:ad:be:ef:00:11", "sig": 64}]},
    {"ssid": "home-wifi-iot", "bssid": "a1:b2:c3:d4:e5:0a", "chan": "6", "sig": 70,
     "sec": "wpa2", "clients": [{"mac": "de:ad:be:ef:00:21", "sig": 55}]},
    {"ssid": "garage-ap", "bssid": "a1:b2:c3:d4:e5:0c", "chan": "11", "sig": 52,
     "sec": "wpa2", "clients": []},
    {"ssid": "lab-bench", "bssid": "a1:b2:c3:d4:e5:0d", "chan": "1", "sig": 41,
     "sec": "wpa2", "clients": []},
]

FAKE_CRACKED = "sunshine1"           # a real rockyou.txt line, for the "found" demo


def _sample_nets():
    import copy
    return copy.deepcopy(_FAKE_NETS)


# ---------------------------------------------------------------- screen-flow model
# The app's screen flow as a pure, headless-testable model so main.py and the
# selftest share one source of truth for the transitions.
_FLOW = {
    ("idle", "start"): "networks",
    ("networks", "back"): "idle",
    ("networks", "pick"): "confirm",
    ("confirm", "back"): "networks",
    ("confirm", "go"): "capturing",
    ("capturing", "back"): "confirm",
    ("capturing", "crack"): "crack",
    ("crack", "back"): "capturing",
}


def next_screen(screen, event):
    """Next screen for (screen, event); unchanged screen for an unknown pair."""
    return _FLOW.get((screen, event), screen)


# ---------------------------------------------------------------- environment
def mode():
    """'sample' when serving fake data, 'real' when driving real tools."""
    return "sample" if FAKE else "real"


def have(tool):
    """Is a CLI tool runnable on this box (directly, or via the Kali box)?"""
    return shutil.which(tool) is not None or shutil.which("gh0st") is not None


def adapters():
    """Wi-Fi interfaces + capabilities, from the shared SDK driver."""
    return wa.list_adapters()


def monitor_adapter(ads):
    """The first monitor-capable adapter (or None), from the shared SDK driver."""
    return wa.monitor_adapter(ads)


# ---------------------------------------------------------------- network scan
def scan_networks(monif=None):
    """Nearby networks as [{ssid, bssid, chan, sig, sec, clients}]. With a
    monitor adapter the clients list is real (an airodump sweep); without one
    it's a managed scan and clients is always []. FAKE -> the sample list."""
    if FAKE:
        return _sample_nets()
    if monif:
        return wa.scan_monitor(monif)
    return wa.scan_managed()


# ---------------------------------------------------------------- filenames
def safe_name(s):
    return wa.safe_name(s)


def out_path(ap):
    return os.path.join(DATA_DIR, "%s-%s.pcapng" % (safe_name(ap["ssid"]), ap["bssid"].replace(":", "")))


def _hc_path(pcap_path):
    return os.path.splitext(pcap_path)[0] + ".22000"


# ---------------------------------------------------------------- handshake / pmkid capture
class Capture:
    """Listens on the target AP's channel for a handshake or PMKID with
    hcxdumptool, filtered to that one BSSID. Passive by default; `deauth=True`
    (set only from the confirm screen, only if you opt in) lets hcxdumptool
    send its own disassociation frames to speed up a client reconnect.

    For your own network only; the confirm screen is the only place this
    class is ever constructed with FAKE == False, and only after you hit
    space there. Exposes: got, kind ("handshake"/"pmkid"), elapsed, error,
    out_path, hc_path (set once converted). poll() per frame; stop() on exit.
    """

    def __init__(self, monif, ap, deauth=False):
        self.monif = monif
        self.ap = ap
        self.deauth = deauth
        self.bssid = ap["bssid"]
        self.chan = ap["chan"]
        self.ssid = ap["ssid"]
        self.start_t = time.time()
        self.got = False
        self.kind = None
        self.error = None
        self.hc_path = None
        self.last_check = 0.0
        self._p = None
        self._filter = None
        self.out_path = out_path(ap)
        self.log = []                 # command lines, for the `v` raw-output view
        if FAKE:
            deauth_flag = "" if deauth else " --disable_deauthentication"
            self.log.append("$ sudo hcxdumptool -i %s -w %s --filterlist ... "
                             "--filtermode 2 -c %s%s"
                             % (monif or "wlan1mon", os.path.basename(self.out_path),
                                self.chan, deauth_flag))
            return
        if not wa.valid_bssid(self.bssid) or not wa.valid_chan(self.chan):
            self.error = "invalid target"
            return
        if not monif or not shutil.which("hcxdumptool"):
            self.error = "hcxdumptool / monitor adapter missing"
            return
        os.makedirs(DATA_DIR, exist_ok=True)
        self._filter = self.out_path + ".filter"
        with open(self._filter, "w") as f:
            f.write(self.bssid.replace(":", "").lower() + "\n")
        # NEEDS ON-DEVICE VERIFICATION: hcxdumptool's exact flag names move
        # between versions. The intent: lock to the AP's channel, whitelist
        # just its BSSID, and only send deauth/disassoc frames when the user
        # opted in on the confirm screen.
        args = ["sudo", "-n", "hcxdumptool", "-i", monif, "-w", self.out_path,
                "--filterlist", self._filter, "--filtermode", "2",
                "-c", str(int(self.chan))]
        if not deauth:
            args.append("--disable_deauthentication")
        self.log.append("$ " + " ".join(args))
        self._p = wa._spawn(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @property
    def elapsed(self):
        return time.time() - self.start_t

    def poll(self):
        """Update got/kind. Cheap; call per frame. The heavy conversion check
        is throttled to CAPTURE_POLL."""
        if self.error:
            return
        if FAKE:
            if not self.got and self.elapsed > 2.5:
                self.kind = "handshake" if self.ap.get("clients") else "pmkid"
                self._save_fake()
                self.got = True
            return
        now = time.time()
        if self.got or now - self.last_check < CAPTURE_POLL:
            return
        self.last_check = now
        self.kind = self._check()
        self.got = self.kind is not None

    def _check(self):
        """Convert what's captured so far and classify it. NEEDS ON-DEVICE
        VERIFICATION: hcxpcapngtool's hc22000 line prefixes (WPA*01* is a
        PMKID row, WPA*02* is an EAPOL handshake pair) are best-effort."""
        if not shutil.which("hcxpcapngtool") or not os.path.exists(self.out_path):
            return None
        if os.path.getsize(self.out_path) == 0:
            return None
        hc = _hc_path(self.out_path)
        cmd = ["hcxpcapngtool", "-o", hc, self.out_path]
        self.log.append("$ " + " ".join(cmd))
        wa._run(cmd, timeout=20)
        if not os.path.exists(hc) or os.path.getsize(hc) == 0:
            return None
        self.hc_path = hc
        try:
            first = open(hc, errors="replace").readline().strip()
        except OSError:
            return None
        if first.startswith("WPA*01"):
            return "pmkid"
        if first:
            return "handshake"
        return None

    def _save_fake(self):
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(self.out_path, "wb") as f:
                f.write(b"\x0a\x0d\x0d\x0aFAKE capture for preview only\n")
            self.hc_path = _hc_path(self.out_path)
            tag = "WPA*01" if self.kind == "pmkid" else "WPA*02"
            with open(self.hc_path, "w") as f:
                f.write("%s*00*%s*%s***\n" % (tag, self.bssid.replace(":", ""),
                                               self.ssid.encode().hex()))
        except OSError:
            pass

    def stop(self):
        wa._kill(self._p)
        self._p = None
        if self._filter:
            try:
                os.remove(self._filter)
            except OSError:
                pass


# ---------------------------------------------------------------- crack
_PROGRESS_RE = re.compile(r"Progress\.+:\s*(\d+)/(\d+)\s*\((\d+(?:\.\d+)?)%\)")
_SPEED_RE = re.compile(r"Speed\.#\d+\.+:\s*([\d.]+\s*\S?H/s)")


class Crack:
    """Cracks a captured handshake/PMKID hash with hashcat (mode 22000)
    against WORDLIST (rockyou), on the device, in the background so the UI
    stays live (poll() + stop(), like Capture). Only ever runs past the
    confirm + capture steps, on the file this app itself just wrote.

    Exposes: done, found (the password, or None), pct (0..100 of the
    wordlist), speed, status (a short raw line, for `v`), error, elapsed.
    """

    def __init__(self, hc_path, wordlist=WORDLIST):
        self.hc_path = hc_path
        self.wordlist = wordlist
        self.start_t = time.time()
        self.done = False
        self.found = None
        self.pct = 0.0
        self.speed = None
        self.status = "starting..."
        self.error = None
        self.outfile = None
        self._p = None
        self._stopped = False
        self._lock = threading.Lock()
        self.log = ["$ hashcat -m 22000 -a 0 %s %s"
                    % (os.path.basename(hc_path), os.path.basename(wordlist))]
        if FAKE:
            self._start_fake()
        else:
            self._start_real()

    @property
    def elapsed(self):
        return time.time() - self.start_t

    def _set(self, **kw):
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)

    # ---- FAKE: never shells out; a believable progress ramp to a found password
    def _start_fake(self):
        steps = [(2.0, "812.4 kH/s"), (41.0, "798.1 kH/s"), (100.0, "805.0 kH/s")]

        def run():
            for pct, speed in steps:
                if self._stopped:
                    return
                n = int(ROCKYOU_LINES * pct / 100.0)
                status = "Progress: %d/%d (%.1f%%)" % (n, ROCKYOU_LINES, pct)
                self._set(pct=pct, speed=speed, status=status)
                self.log.append(status + "  " + speed)
                time.sleep(0.7)
            self._set(found=FAKE_CRACKED, done=True, pct=100.0)

        threading.Thread(target=run, daemon=True).start()

    # ---- real device path
    def _start_real(self):
        if not shutil.which("hashcat"):
            self.error = "hashcat not installed"
            self.done = True
            return
        if not os.path.exists(self.wordlist):
            self.error = "wordlist missing: %s" % self.wordlist
            self.done = True
            return
        self.outfile = self.hc_path + ".cracked"
        try:
            os.remove(self.outfile)
        except OSError:
            pass
        self._p = wa._spawn(["hashcat", "-m", "22000", "-a", "0", "--potfile-disable",
                             "-o", self.outfile, "--status", "--status-timer", "3",
                             self.hc_path, self.wordlist],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True, bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self._p.stdout:
                s = line.strip()
                m = _PROGRESS_RE.search(s)
                if m:
                    self._set(pct=float(m.group(3)),
                              status="Progress: %s/%s (%s%%)" % (m.group(1), m.group(2), m.group(3)))
                    self.log.append(s)
                m = _SPEED_RE.search(s)
                if m:
                    self._set(speed=m.group(1))
        except Exception:  # noqa: BLE001
            pass
        key = None
        try:                                    # outfile line: <hash...>:<password>
            with open(self.outfile, errors="replace") as f:
                for line in f:
                    line = line.rstrip("\n")
                    if line:
                        key = line.rsplit(":", 1)[-1]
                        break
        except OSError:
            pass
        self._set(found=key, done=True, pct=100.0 if key else self.pct)

    def stop(self):
        self._stopped = True
        wa._kill(self._p)
        self._p = None


# ---------------------------------------------------------------- deauth note (confirm screen copy)
def deauth_note(on):
    return ("will send a few deauth frames to nudge a connected device to "
            "reconnect, which speeds up a handshake" if on else
            "will only listen; it won't transmit anything")
