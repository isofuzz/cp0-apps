"""sdr · pagers: decode POCSAG and FLEX pager messages.

    rtl_fm -M fm -f <hz> -g 40 -s 22050 -  |  multimon-ng -q -t raw -a POCSAG512
        -a POCSAG1200 -a POCSAG2400 -a FLEX_NEXT -

No channel list is built in. Opening the mode sweeps the two US paging ranges
(152-159 MHz and 929-932 MHz) with rtlsdr.sweep, drops the Zero's own
interference comb (rtlsdr.split_comb) and offers the strongest peaks; the user
picks one or types a frequency. Decoded messages become a newest-first list.

The line formats parse_line() understands are taken from the multimon-ng 1.3.1
source (the version on the device), not from memory:

  pocsag.c        "%s: Address: %7lu  Function: %1hhi  Alpha:   %s"
                  (also "Numeric: %s", "Skyper:  %s", or nothing after the
                  function for a tone-only page)
  demod_flex.c    "FLEX|%04i-%02i-%02i %02i:%02i:%02i|%i/%i/%c/%c|%02i.%03i|%09lld|ALN|%s"
                  "FLEX: <date> <time> %i/%i/%c %02i.%03i [%09lld] NUM <digits>"  (also TON, UNK)
  demod_flex_next.c
                  "FLEX_NEXT|%i/%i|%02i.%03i.%c|%010lld|%c%c|%1d|ALN|%1d.%1d.%c|%s"
                  (also "NUM|<digits>", "TON|...", "BIN|<hex>", "UNK|<hex>")

Checked against real traffic on the device (2026-12-21, a FLEX 3200/4 channel
found by the sweep at 929.6125 MHz): all three FLEX shapes above appeared as
written, and alphanumeric pages decoded to readable text with some characters
wrong. Two things learned there shape this module:

  * multimon-ng's older FLEX demodulator is NOT run. On the same signal it
    printed wrong capcodes for long-address pages (4294948157 where FLEX_NEXT
    gave 8013117) and several times as many garbage lines. FLEX_NEXT alone
    decodes FLEX; parse_line() still understands the old shapes.
  * Tuning has to be right to about 2.5 kHz. In 28 s each, 929.6125 decoded
    8 frames (10 text pages) while 929.6075 and 929.6175 decoded nothing, and
    929.610 gave one garbled frame in 45 s. The sweep's strongest bin and the
    signal's power centre both sat about 4 kHz low, so a candidate is tuned
    to the middle of its hump (hump_centre), and left/right nudge by 2.5 kHz.

Pages with no readable text (binary, tone-only) are counted, not listed.

SAMPLE below holds one line of each shape; the headless preview feeds them
through the same parser, so what it shows is sample data, never a decode.
"""
import collections
import re
import shutil
import subprocess
import threading
import time

import cp0
import rtlsdr

NAME = "pagers"
DESC = "pocsag / flex messages"

W = cp0.W

RANGES = ((152.0, 159.1), (929.0, 932.0))     # MHz: the US VHF and 900 MHz paging ranges
BIN_HZ = 5000
GAIN = 40
# Listening runs at full gain. On the 929.6125 FLEX channel (2026-12-21, indoor
# dipole) gains 20 and 30 decoded nothing in 55 s, and four interleaved 45-55 s
# runs gave 57 text pages at 49.6 against 43 at 40 (letter errors 3-6% on both;
# traffic is bursty, so the difference is suggestive, not proven).
LISTEN_GAIN = 49.6
FRAG_WAIT = 60.0                              # s to wait for the rest of a split FLEX page
DUP_WINDOW = 10.0                             # s: one page sent to several pagers is listed once
RATE = 22050                                  # what multimon-ng wants on stdin (s16 mono)
DEMODS = ("POCSAG512", "POCSAG1200", "POCSAG2400", "FLEX_NEXT")
FINE_MHZ = 0.0025                             # left/right nudge while listening
MAX_PICKS = 8
MAX_MSGS = 200
TUNE_LO, TUNE_HI = 24.0, 1766.0

HELP = (
    "Pagers still carry hospital, fire and utility messages, sent in the clear "
    "as POCSAG or FLEX. This mode decodes them with multimon-ng.\n\n"
    "Opening it sweeps the two US paging ranges, 152 to 159 MHz and 929 to "
    "932 MHz, and lists the strongest signals it found (the Zero's own "
    "interference is left out). Pick one with enter, or choose 'type a "
    "frequency'. Sweeping again keeps the strongest reading of each "
    "channel, which helps because pager transmitters are only on air in "
    "bursts.\n\n"
    "Then it listens. Each row is one message: the time, the pager's address "
    "(capcode) and the text. A strong signal is not always a "
    "pager; if nothing decodes after a few minutes, try the next one.\n\n"
    "The frequency nudges by 2.5 kHz. The sweep only places a "
    "signal to within a few kHz, and a pager decodes cleanly only when "
    "tuned to its centre, so if the text is garbled try a step either "
    "way.\n\n"
    "Long pages arrive in pieces and are joined into one row; a row starting "
    "or ending with … lost a piece. A page sent to several pagers is listed "
    "once. Pages that carry no readable text (tone-only, binary, and coded "
    "pages from secure messaging apps) are counted in the title as 'other' "
    "instead of listed. With a weak signal "
    "some letters come out wrong; that is reception, not the sender.\n\n"
    "Receive only. Pager traffic can hold private details: listening is "
    "legal in most places, passing the contents on may not be.")

KEYS = [
    ("up/down", "choose a channel or message"),
    ("enter", "listen to the channel, read a message"),
    ("space", "sweep again (channel list)"),
    ("s", "back to the sweep (listening)"),
    ("t", "type a frequency"),
    ("left/right", "nudge 2.5 kHz (listening)"),
]

RAW = (
    "rtl_fm -M fm -f <hz> -g 40 -s 22050 -\n"
    "  | multimon-ng -q -t raw -a POCSAG512\n"
    "    -a POCSAG1200 -a POCSAG2400\n"
    "    -a FLEX_NEXT -\n\n"
    "rtl_fm demodulates narrow FM to 22050 Hz audio; multimon-ng prints one "
    "line per page:\n\n"
    "POCSAG1200: Address: 1234567  Function: 3  Alpha:   text\n"
    "FLEX_NEXT|1600/2|05.023.A|0000123456|LS|5|ALN|3.0.K|text\n\n"
    "the sweep is rtl_power over 152-159 and 929-932 MHz in 5 kHz bins.\n\n"
    "run it yourself: gh0st kali")

# One line of every shape multimon-ng 1.3.1 prints (see the module docstring).
# The capcodes and texts are made up for the preview.
SAMPLE = (
    "POCSAG1200: Address: 1234567  Function: 3  Alpha:   sample page: call the front desk<NUL>",
    "POCSAG512: Address:  204811  Function: 0  Numeric: 555-0142",
    "FLEX|2026-01-01 12:00:00|1600/2/K/A|05.023|000123456|ALN|sample flex page, unit 12 to bay 3",
    "FLEX_NEXT|1600/2|05.031.A|0000456789|LS|5|ALN|3.0.K|sample flex page two: line check at 14:00",
    "FLEX: 2026-01-01 12:00:02 1600/2/A 05.024 [000345678] NUM 5550199",
    "POCSAG2400: Address:   88120  Function: 2 ",
)

_POCSAG = re.compile(r"^(POCSAG\d+): Address:\s*(\d+|-)\s+Function:\s*(\d|-)\s*"
                     r"(?:(Alpha|Numeric|Skyper):\s*(.*))?$")
_FLEX_OLD = re.compile(r"^FLEX: \S+ \S+ (\S+) \S+ \[(\d+)\] (NUM|TON|UNK)\s?(.*)$")
_CTRL = re.compile(r"<(NUL|SOH|STX|ETX|EOT|ENQ|ACK|BEL|BS|HT|LF|VT|FF|CR|SO|SI|DLE|DC[1-4]|NAK|"
                   r"SYN|ETB|CAN|EM|SUB|ESC|FS|GS|RS|US|DEL)>")
_KIND = {"ALN": "alpha", "NUM": "numeric", "TON": "tone", "BIN": "binary", "UNK": "binary",
         "Alpha": "alpha", "Numeric": "numeric", "Skyper": "alpha"}


def _clean(text):
    """multimon-ng spells control characters as <NUL>, <CR>... (POCSAG) or prints
    them raw (FLEX): make them spaces."""
    text = _CTRL.sub(" ", text)
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def parse_line(line):
    """One multimon-ng output line -> {proto, addr, kind, text} or None.
    kind is alpha / numeric / tone / binary."""
    line = line.rstrip("\r\n")
    m = _POCSAG.match(line)
    if m:
        proto, addr, _func, kind, text = m.groups()
        if addr == "-":
            return None                         # a fragment with no address
        if kind is None:
            return {"proto": proto, "addr": addr, "kind": "tone", "text": ""}
        return {"proto": proto, "addr": addr, "kind": _KIND[kind], "text": _clean(text)}
    if line.startswith("FLEX_NEXT|"):
        p = line.split("|", 6)
        if len(p) < 7:
            return None
        kind, _, rest = p[6].partition("|")
        frag = "3.0.K"
        if kind == "ALN":
            frag, _, rest = rest.partition("|")            # "3.0.K": piece number (3 = first),
                                                           # more-follows bit, K whole / F more / C last
            rest = re.sub(r"^(\d{10}\|)+", "", rest)      # capcodes of a group page
            rest = re.sub(r"\\[rnt]", " ", rest)           # FLEX_NEXT spells CR/LF/TAB as \r \n \t
            rest = rest.replace("%%", "%")                # ...and doubles every percent sign
        if kind not in _KIND or not p[3].isdigit():
            return None
        raw = _CTRL.sub(" ", rest)
        return {"proto": "FLEX " + p[1], "addr": str(int(p[3])), "kind": _KIND[kind],
                "text": _clean(rest), "frag": frag,
                "raw": "".join(c if c.isprintable() else " " for c in raw)}
    if line.startswith("FLEX|"):
        p = line.split("|", 6)
        if len(p) < 7 or p[5] != "ALN":
            return None
        cap = p[4].split()[0] if p[4].split() else ""
        if not cap.isdigit():
            return None
        return {"proto": "FLEX " + "/".join(p[2].split("/")[:2]), "addr": str(int(cap)),
                "kind": "alpha", "text": _clean(p[6])}
    m = _FLEX_OLD.match(line)
    if m:
        mode, cap, kind, text = m.groups()
        return {"proto": "FLEX " + "/".join(mode.split("/")[:2]), "addr": str(int(cap)),
                "kind": _KIND[kind], "text": _clean(text)}
    return None


# US 900 MHz paging channels sit on a 25 kHz raster offset by 12.5 kHz
# (929.0125, 929.0375 ... 929.9875 and 931.0125 ... 931.9875). 930-931 is
# narrowband PCS with other spacing, so it is left alone. On 2026-12-21 the
# user sat on 929.6100 (hump_centre's pick) and got garbled text; 929.6125,
# the raster channel, is where the same transmitter decodes cleanly.
RASTER_RANGES = ((929.0, 930.0), (931.0, 932.0))


def snap_channel(mhz):
    """mhz moved to the nearest 900 MHz paging channel centre, when it is in
    one of the raster ranges and within 10 kHz of a channel; else unchanged."""
    for lo, hi in RASTER_RANGES:
        if lo <= mhz < hi:
            ch = lo + 0.0125 + round((mhz - lo - 0.0125) / 0.025) * 0.025
            if abs(ch - mhz) <= 0.010:
                return round(ch, 4)
    return mhz


_B64 = re.compile(r"[A-Za-z0-9+/=]{24,}")
_SEQ = re.compile(r"\s*\[\d{2}\]$")


def is_coded(text):
    """A page that is one long base64-looking run (upper, lower and digits, no
    spaces): what secure-messaging pagers receive. Seen on 929.6125 on
    2026-12-21 next to plain-text pages; it cannot be read, so it is counted,
    not listed."""
    return (_B64.fullmatch(text) is not None and any(c.isupper() for c in text)
            and any(c.islower() for c in text) and any(c.isdigit() for c in text))


def hump_centre(lo, step, dbs, mhz, grid=FINE_MHZ):
    """Centre frequency of the signal whose strongest bin is at `mhz`: the
    midpoint between the two edges of its hump, snapped to `grid`.

    Not the strongest bin and not the power-weighted centre: an FSK pager
    signal spends unequal time on its tones (the real FLEX channel this was
    tuned on had its power centre 3.7 kHz below the frequency that decodes),
    but its occupied band is symmetric about the carrier. The edges are where
    the level falls two thirds of the way back to the noise floor."""
    n = len(dbs)
    i = max(0, min(n - 1, int(round((mhz - lo) / step))))
    floor = sorted(dbs)[n // 2]
    edge = floor + (dbs[i] - floor) / 3.0
    reach = max(1, int(round(0.015 / step)))            # a pager channel is under 25 kHz wide
    a = z = i
    while a > 0 and i - a < reach and dbs[a - 1] >= edge:
        a -= 1
    while z + 1 < n and z - i < reach and dbs[z + 1] >= edge:
        z += 1
    return round(round((lo + (a + z) / 2.0 * step) / grid) * grid, 4)


def _fit(app, s, width, size):
    """s, cut with an ellipsis so it is at most `width` pixels wide."""
    if app.text_width(s, size) <= width:
        return s
    s = s[:max(4, int(width / (size * 0.38)))]
    while s and app.text_width(s + "…", size) > width:
        s = s[:-1]
    return s + "…"


def draw_off(app, why):
    """The screen while the dongle is not ours (absent, busy, being checked)."""
    app.title("spectrum · pagers")
    app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
    app.text(0, 98, "plug in the dongle to decode pagers", size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("? help · esc back")


_last_freq = [None]                 # remembered while the app runs


class Mode:
    """States: scan (sweeping) -> pick (candidates) -> listen (decoding)."""

    def __init__(self, app):
        self.app = app
        self.state = "scan"
        self.sel = 0
        self.picks = []             # [(mhz, dB above floor)] strongest first
        self.noise = 0              # peaks left out: the device's own comb
        self.scan_note = ""
        self.freq = None
        self.msgs = []              # newest first
        self.other = 0              # pages with no readable text (binary, tone-only)
        self.error = None           # why the decoder stopped, if it did
        self.tool = bool(shutil.which("multimon-ng")) or rtlsdr.FAKE
        self._hold = {}             # range -> (lo, step, [dB]) peak-held over rescans
        self._lock = threading.Lock()
        self._scan = None
        self._cancel = False
        self._fm = self._mm = None
        self._since = 0.0
        self._retune_at = None      # when to restart the receiver after a nudge
        self._errtail = collections.deque(maxlen=20)
        self._crashes = collections.deque()  # times multimon-ng died under us
        self._parts = {}            # capcode -> (first seen, proto, [raw pieces]) of a split page
        self.restarts = 0

    # ---- lifecycle
    def start(self):
        if not self.tool:
            self.state = "notool"
            return
        self._start_scan()

    def stop(self):
        self._cancel = True
        q = rtlsdr.sweep.proc
        if q is not None:
            try:
                q.terminate()                    # sweep() reaps it and frees the dongle
            except Exception:  # noqa: BLE001
                pass
        if self._scan is not None:
            self._scan.join(timeout=rtlsdr.CLOSE_GRACE + 3.0)
            self._scan = None
        self._stop_listen()

    def poll(self):
        if self.state == "scan" and self._scan is not None and not self._scan.is_alive():
            self._scan = None
            self.state, self.sel = "pick", 0
        if self.state == "listen" and self._retune_at is not None and time.time() >= self._retune_at:
            self._run()             # the keys went quiet: one restart, not one per press
        if self._parts:
            now = time.time()
            for addr, (t, proto, pieces) in list(self._parts.items()):
                if now - t > FRAG_WAIT and self._parts.pop(addr, None):   # the rest never came
                    self._add({"proto": proto, "addr": addr, "kind": "alpha", "t": t,
                               "text": _clean("".join(pieces)) + " …"})
        if (self.state == "listen" and self.error is None and not rtlsdr.FAKE
                and self._retune_at is None and self._fm is not None):
            fm_dead = self._fm.poll() is not None
            mm_dead = self._mm is not None and self._mm.poll() is not None
            if mm_dead and not rtlsdr.classify_error("".join(self._errtail)):
                # multimon-ng 1.3.1's FLEX_NEXT decoder segfaults now and then on
                # garbled frames (seen 2026-12-21: exit -11 after 76 pages, rtl_fm
                # then quit on the broken pipe). The dongle is fine: start again,
                # after the settle gap, unless it keeps happening.
                now = time.time()
                self._crashes.append(now)
                while self._crashes and now - self._crashes[0] > 120:
                    self._crashes.popleft()
                if len(self._crashes) <= 4:
                    self.restarts += 1
                    self._retune_at = now + 2.0
                    return
                self.error = "crashing"
            elif fm_dead:
                self.error = rtlsdr.classify_error("".join(self._errtail)) or "stopped"

    # ---- sweep
    def _start_scan(self):
        self._stop_listen()
        self.state, self._cancel = "scan", False
        self._scan = threading.Thread(target=self._do_scan, daemon=True)
        self._scan.start()

    def _do_scan(self):
        found, noise, failed = [], 0, 0
        for lo, hi in RANGES:
            if self._cancel:
                return
            res = rtlsdr.sweep(lo, hi, BIN_HZ, GAIN)
            if self._cancel:
                return
            if res is None:
                failed += 1
            else:
                old = self._hold.get((lo, hi))
                if old and len(old[2]) == len(res[2]):       # keep each bin's strongest
                    res = (res[0], res[1], [max(a, b) for a, b in zip(old[2], res[2])])
                self._hold[(lo, hi)] = res
            held = self._hold.get((lo, hi))
            if held is None:
                continue
            peaks = rtlsdr.find_peaks(held[0], held[1], held[2], min_above=10.0, min_sep=0.02)
            peaks = [(snap_channel(hump_centre(held[0], held[1], held[2], f)), db)
                     for f, db in peaks]
            peaks = [p for p in peaks if lo <= p[0] <= hi]
            sig, comb = rtlsdr.split_comb(peaks, 1.5 * held[1])
            found += sig
            noise += len(comb)
        found.sort(key=lambda p: -p[1])
        self.picks, self.noise = found[:MAX_PICKS], noise
        self.scan_note = "the sweep failed: is the dongle still plugged in?" if failed == len(RANGES) else ""

    # ---- decode
    def _listen(self, mhz):
        self._stop_listen()
        self.freq = _last_freq[0] = round(mhz, 4)
        self.msgs, self.sel, self.other = [], 0, 0
        self.state, self._since = "listen", time.time()
        if rtlsdr.FAKE:
            for i, line in enumerate(SAMPLE):
                self._ingest(line, now=time.time() - 70 * (len(SAMPLE) - i))
        self._run()

    def _run(self):
        """(Re)start the receiver on self.freq; the message list is kept."""
        self._stop_listen()
        self._retune_at, self.error = None, None
        self._errtail.clear()
        if rtlsdr.FAKE:
            return
        cmd, _rate = rtlsdr.fm_cmd({"mode": "fm", "gain": LISTEN_GAIN, "rate": RATE}, self.freq)
        mm = ["multimon-ng", "-q", "-t", "raw"]
        for d in DEMODS:
            mm += ["-a", d]
        try:
            self._fm = rtlsdr.spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self._mm = rtlsdr.spawn(mm + ["-"], stdin=self._fm.stdout, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, errors="replace")
            self._fm.stdout.close()              # multimon-ng holds the only read end now
            threading.Thread(target=self._read, args=(self._mm,), daemon=True).start()
            threading.Thread(target=self._read_err, args=(self._fm,), daemon=True).start()
        except Exception:  # noqa: BLE001
            self._stop_listen()
            self.error = "stopped"

    def _stop_listen(self):
        fm, mm = self._fm, self._mm
        self._fm = self._mm = None
        rtlsdr.kill(fm)                          # the dongle first, and cleanly
        rtlsdr.kill(mm)

    def _read(self, p):
        try:
            for line in p.stdout:
                if p is not self._mm:
                    return
                self._ingest(line)
        except (OSError, ValueError):
            pass

    def _read_err(self, p):
        try:
            for line in p.stderr:
                self._errtail.append(line.decode(errors="replace"))
        except (OSError, ValueError):
            pass

    def _ingest(self, line, now=None):
        m = parse_line(line)
        if m is None:
            return
        m["t"] = time.time() if now is None else now
        frag = m.pop("frag", "3.0.K")
        raw = m.pop("raw", None)
        if m["kind"] == "alpha" and frag[-1:] in ("F", "C") and raw is not None:
            # FLEX splits long pages into pieces sent frames apart, cut mid-word:
            # F pieces wait for the closing C piece of the same capcode.
            t, proto, pieces = self._parts.pop(m["addr"], None) or (
                m["t"], m["proto"], [] if frag[:1] == "3" else ["… "])   # began mid-page
            pieces.append(raw)
            if frag[-1:] == "F":
                self._parts[m["addr"]] = (t, proto, pieces)
                return
            m["t"] = t
            m["text"] = _clean("".join(pieces))
        self._add(m)

    def _add(self, m):
        if m["kind"] in ("binary", "tone") or not m["text"] or is_coded(m["text"]):
            self.other += 1
            return
        key = _SEQ.sub("", m["text"])           # carriers number each page [NN]
        with self._lock:
            for old in self.msgs[:10]:
                if abs(m["t"] - old["t"]) >= DUP_WINDOW:
                    continue
                same_page = (old["addr"] == m["addr"] and old["text"] == m["text"]
                             and old["proto"][:4] == m["proto"][:4])   # FLEX + FLEX_NEXT twice
                if same_page or _SEQ.sub("", old["text"]) == key:     # one page, many pagers
                    return
            self.msgs.insert(0, m)
            del self.msgs[MAX_MSGS:]
            if self.sel > 0:
                self.sel = min(self.sel + 1, len(self.msgs) - 1)   # stay on the same message

    # ---- keys
    def _type(self):
        txt = self.app.input("pager frequency in MHz",
                             default="%g" % _last_freq[0] if _last_freq[0] else "")
        if not txt:
            return
        try:
            want = float(txt)
        except ValueError:
            return
        if not TUNE_LO <= want <= TUNE_HI:
            self.app.message("%g MHz is outside the dongle's range\n(%g to %g MHz)."
                             % (want, TUNE_LO, TUNE_HI), title="pagers")
            return
        self._listen(want)

    def key(self, k):
        """Handle one key. True = leave the mode (back to the sdr menu)."""
        back = k.name in ("esc", "del")
        if self.state in ("scan", "notool"):
            return back
        if self.state == "pick":
            n = len(self.picks) + 1                         # + "type a frequency"
            if back:
                return True
            if k.name in ("down", "j"):
                self.sel = (self.sel + 1) % n
            elif k.name in ("up", "k"):
                self.sel = (self.sel - 1) % n
            elif k.name == "enter":
                if self.sel < len(self.picks):
                    self._listen(self.picks[self.sel][0])
                else:
                    self._type()
            elif k.name == "t":
                self._type()
            elif k.name in ("space", " "):
                self._start_scan()
            return False
        if back or k.name == "s":                           # listen -> back to the sweep list
            self._stop_listen()
            if k.name == "s" or not self._hold:
                self._start_scan()
            else:
                self.state, self.sel = "pick", 0
        elif k.name in ("down", "j"):
            self.sel = min(self.sel + 1, max(0, len(self.msgs) - 1))
        elif k.name in ("up", "k"):
            self.sel = max(0, self.sel - 1)
        elif k.name in ("left", "right", "h", "l"):
            step = FINE_MHZ if k.name in ("right", "l") else -FINE_MHZ
            self.freq = _last_freq[0] = round(max(TUNE_LO, min(TUNE_HI, self.freq + step)), 4)
            self._since = time.time()
            self._retune_at = time.time() + 0.6
        elif k.name == "t":
            self._type()
        elif k.name == "enter" and self.msgs:
            self._detail(self.msgs[min(self.sel, len(self.msgs) - 1)])
        return False

    def _detail(self, m):
        self.app.message("%s\n\naddress %s · %s · %s\n%s on %.4f MHz" % (
            m["text"], m["addr"], m["kind"], m["proto"],
            time.strftime("%H:%M:%S", time.localtime(m["t"])), self.freq),
            title="pager " + m["addr"])

    # ---- drawing
    def draw(self):
        app = self.app
        if self.state == "notool":
            app.title("spectrum · pagers")
            app.text(0, 74, "multimon-ng is not installed", size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 98, "it is the pager decoder: apt install multimon-ng", size=11,
                     color=cp0.DIM, align="center", width=W)
            app.hint("? help · esc back")
        elif self.state == "scan":
            app.title("spectrum · pagers", right="sweeping")
            app.text(0, 74, "looking for pager signals...", size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 98, "152-159 and 929-932 MHz", size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint("? help · esc back")
        elif self.state == "pick":
            k = len(self.picks)
            right = "%d signal%s" % (k, "" if k == 1 else "s") if k else "nothing stands out"
            if self.noise:
                right += " · %d noise" % self.noise
            app.title("spectrum · pagers", right=right)
            rows = [("%.4f MHz" % f, "+%d dB" % db) for f, db in self.picks]
            rows.append(("type a frequency", self.scan_note and "sweep failed"))
            app.list(rows, min(self.sel, len(rows) - 1))
            app.hint("enter listen · space sweep again · esc")
        else:
            self._draw_listen()

    def _draw_listen(self):
        app = self.app
        with self._lock:
            msgs = list(self.msgs)
        n = len(msgs)
        right = "%.4f · %d msg%s" % (self.freq, n, "" if n == 1 else "s")
        if self.other and n:
            right += " · %d other" % self.other
        room = W - 16 - app.text_width("sdr · pagers", 15, bold=True) - 10
        for cand in (right, "%.4f · %d · %d other" % (self.freq, n, self.other),
                     "%.4f · %d" % (self.freq, n), "%.4f" % self.freq):
            right = cand
            if app.text_width(cand, 12) <= room:
                break
        app.title("spectrum · pagers", right=right)
        if self.error:
            why = {"busy": "the dongle is busy", "absent": "the dongle is gone",
                   "permission": "can't open the dongle",
                   "driver": "wrong dongle driver loaded",
                   "crashing": "the decoder keeps crashing"}.get(self.error, "the receiver stopped")
            app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
            app.text(0, 98, "try a 2.5 khz nudge, or s to sweep again" if self.error == "crashing"
                     else "s sweeps again", size=11, color=cp0.DIM, align="center", width=W)
            app.hint("s sweep · t type · ? help · esc back")
            return
        if not msgs:
            secs = int(time.time() - self._since)
            app.text(0, 66, "listening, nothing decoded yet", size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 92, "%.4f MHz · %d:%02d" % (self.freq, secs // 60, secs % 60), size=12,
                     color=cp0.MID, align="center", width=W)
            app.text(0, 112, "%d page%s without text so far" % (self.other, "" if self.other == 1 else "s")
                     if self.other else "pocsag 512/1200/2400 and flex", size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint("l/r tune · s sweep · t type · esc back")
            return
        rows = []
        for m in msgs:
            rows.append(_fit(app, "%s %s %s" % (time.strftime("%H:%M", time.localtime(m["t"])),
                                               m["addr"], m["text"]), W - 26, 13))
        app.list(rows, min(self.sel, n - 1), size=13)
        app.hint("enter read · l/r tune · s sweep · esc")
