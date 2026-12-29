"""sdr · trains: freight-train telemetry, the End-of-Train (EOT) unit on the last car.

    rtl_fm -M raw -f 457937500 -g 49.6 -s 12500 -   (I/Q, s16)  ->  Decoder (numpy)

The EOT box on the last car ("FRED") reports to the locomotive on 457.9375 MHz;
the locomotive's Head-of-Train unit (HOT) talks back on 452.9375 MHz. Both are
AAR S-9152 links: 1200 bit/s FSK (1200 Hz = 1, 1800 Hz = 0) on narrow FM.

No decoder on the device fits (multimon-ng's 1200/1800 demod, FMSFSK, prints
only German FMS messages, never raw bits), so the demodulator is here, in
numpy: FM discriminator on rtl_fm's 12.5 kHz I/Q, one-bit tone correlators,
then the bits are sliced at PHASES sample phases and every phase is searched
for the sync word. No clock loop runs per sample, which keeps the CM0 idle:
a frame is only 80 bits, far too short for two crystals to drift apart. 12.5
kHz puts the nulls of rtl_fm's boxcar filter on the neighbouring 12.5 kHz
channels (the DPU at 457.925 MHz is one of them).

Frame layout and check code are taken from the open-source decoders, not from
memory, and the self test checks them against their sample bits:

  EOT  PyEOT (Eric Reuter, DEF CON 26, 2018: eot_decoder.py, helpers.py),
       also used as-is by EOTDecode (russinnes) and traintap (trickv):
         sync  10101011100010010  (last 6 preamble bits + 11-bit frame sync)
         data  45 bits: chain 2, battery condition 2, message type 3,
               unit address 17, brake pressure 7 (psig), battery charge 7,
               spare, valve circuit, confirmation, turbine, motion,
               marker battery, marker light (multi-bit fields LSB first)
         check 18 bits: BCH(63,45), generator 1111001101000001111 over the
               reversed data block, XORed with 101011011101110000
  HOT  hot_decoder.py in kellysj/trainbot (credited to ereuter) and
       v2/parser.py in richyliu/eot-tools:
         sync  100011110001000100101001 (24 bits)
         data  30 bits: chain 2, message type 3, unit address 17, command 8
               (0x55 status request, 0xAA emergency)
         check 33 bits, generator 1110011011010111000010110011111011, no XOR

Checked on real traffic (2026-12-21, indoor dipole): 90 s of
457.9375 MHz held 10 frames from 7 rear units, every one passing the BCH check
clean in at least one sampling phase; 4 min of 452.9375 MHz held 9 HOT status
requests from 4 locomotives. Two things learned there:

  * PyEOT's 17-bit sync is the right length. The units here send only '1010'
    after '...0101 00011001' before the frame sync (PyEOT's own recording has
    a plain 1010... preamble), so asking for a longer preamble lost them all.
  * The 'battery charge' field is not a charge: one unit's went 42 -> 56 in a
    minute, others read 0 with the battery OK (also in EOTDecode's sample). It
    is shown only as its raw value.

Garbage never shows: only frames whose BCH check passes exactly are kept, no
bit is "corrected". With the 17-bit sync that leaves about one false frame per
three months of listening to pure noise (sync 2^-17 x check 2^-18).

SAMPLE below holds made-up frames (encoded by trains_test.py); the headless
preview feeds them through the same parser, so what it shows is sample data.
"""
import collections
import shutil
import subprocess
import threading
import time

import numpy as np

import cp0
import rtlsdr

NAME = "trains"
DESC = "freight trains nearby"

W = cp0.W

LINKS = {"eot": 457.9375, "hot": 452.9375}      # MHz
RATE = 12500            # I/Q samples/s out of rtl_fm (nulls on the 12.5 kHz neighbours)
GAIN = 49.6
BAUD = 1200
MARK, SPACE = 1200.0, 1800.0                    # Hz: 1 and 0
PHASES = 5              # bit-sampling phases tried per window
BURST_S = 2.0           # copies of one frame within this many s are one burst
MAX_TRAINS = 200
CHUNK_S = 0.25          # s of I/Q read per decode step

EOT_SYNC = "10101011100010010"
EOT_GEN = "1111001101000001111"
EOT_KEY = "101011011101110000"
HOT_SYNC = "100011110001000100101001"
HOT_GEN = "1110011011010111000010110011111011"
BATT = {"11": "ok", "10": "low", "01": "very low", "00": "not monitored"}
HOT_CMD = {0x55: "status request", 0xAA: "emergency"}

HELP = (
    "The box on the last car of a freight train, the End-of-Train unit, "
    "watches the brake line and reports to the locomotive about once a "
    "minute on 457.9375 MHz: its unit number, the air pressure (about 90 psi "
    "when charged, near 0 after an emergency stop), whether it is moving and "
    "whether its red marker light is on. The locomotive's Head-of-Train unit "
    "(hot) asks it for a status on 452.9375 MHz.\n\n"
    "Each row is one train, named by its rear unit. Opening one shows everything "
    "decoded with the raw fields; h switches between hearing the rear unit "
    "and the locomotive. Only frames whose check code passes are shown. A "
    "vertical antenna, each arm about 16 cm, hears them best.")

KEYS = [
    ("up/down", "choose a train"),
    ("enter", "everything decoded"),
    ("h", "hear the rear unit (eot) or the locomotive (hot)"),
]

RAW = (
    "rtl_fm -M raw -f 457937500 -g 49.6\n"
    "  -s 12500 -\n\n"
    "the app demodulates the I/Q itself:\n"
    "fm discriminator, 1200/1800 Hz tone\n"
    "correlators, bits at 1200 bit/s, sync\n"
    "10101011100010010, then 45 data bits\n"
    "and an 18-bit BCH check (PyEOT layout).\n\n"
    "hot: 452937500 Hz, sync\n"
    "100011110001000100101001, 30 + 33 bits.\n\n"
    "run it yourself: gh0st kali")

# Made-up frames (unit numbers included), encoded with trains_test.encode_eot /
# encode_hot: (seconds ago, dB above noise, link, data+check bits).
SAMPLE = (
    (1500, 14, "eot", "111100011100110110101000000000000000000101001001101100010010100"),
    (460, 22, "eot", "111100001110011011010100010110100000000101101011101111010000111"),
    (430, 21, "hot", "110000111001101101010010101010010111010011100011001111011010110"),
    (95, 18, "eot", "111100001110011011010100000110100000000101101000001101011001101"),
    (40, 9, "eot", "110100010101100010000010000000100000000101000101100001101110101"),
)


# ================================================================ parser
def _mod(w, n, gen, r):
    """Remainder of the n-bit polynomial w (MSB = x^(n-1)) divided by gen (degree r)."""
    for i in range(n - 1, r - 1, -1):
        if (w >> i) & 1:
            w ^= gen << (i - r)
    return w


class _BCH:
    """The check PyEOT's helpers.checkbits makes: the reversed data block,
    shifted up, divided by the generator; the remainder (XOR key) is the check."""

    def __init__(self, k, gen, key=None):
        self.k, self.gen, self.r = k, int(gen, 2), len(gen) - 1
        self.key = int(key, 2) if key else 0

    def ok(self, data, check):
        w = (int(data[::-1], 2) << self.r) | (int(check, 2) ^ self.key)
        return _mod(w, self.k + self.r, self.gen, self.r) == 0


_EOT = _BCH(45, EOT_GEN, EOT_KEY)
_HOT = _BCH(30, HOT_GEN)


def _le(bits):
    return int(bits[::-1], 2)


def decode_eot(frame):
    """63 bits after the EOT sync -> dict, or None if the check fails."""
    d = frame[:45]
    if not _EOT.ok(d, frame[45:63]):
        return None
    mtype = d[4:7]
    return {
        "link": "eot", "unit": _le(d[7:24]), "psi": _le(d[24:31]),
        "moving": d[42] == "1", "marker": d[44] == "1",
        "batt": BATT[d[2:4][::-1]],
        "arm": ("armed" if d[40] == "1" else "arming") if mtype == "111" else "",
        "data": d, "check": frame[45:63],
        "raw": [("chain", d[0:2]), ("batt cond", d[2:4][::-1]), ("msg type", mtype),
                ("charge", "%d/127" % _le(d[31:38])), ("spare", d[38]),
                ("valve", d[39]), ("confirm", d[40]), ("turbine", d[41]),
                ("motion", d[42]), ("mkr batt", d[43]), ("mkr light", d[44])],
    }


def decode_hot(frame):
    """63 bits after the HOT sync (+ a parity bit, not checked) -> dict or None."""
    d = frame[:30]
    if not _HOT.ok(d, frame[30:63]):
        return None
    cmd = _le(d[22:30])
    return {
        "link": "hot", "unit": _le(d[5:22]), "data": d, "check": frame[30:63],
        "cmd": HOT_CMD.get(cmd, "command 0x%02x" % cmd),
        "raw": [("chain", d[0:2]), ("msg type", d[2:5]), ("command", "0x%02x" % cmd)],
    }


_LINK = {"eot": (EOT_SYNC, decode_eot), "hot": (HOT_SYNC, decode_hot)}


def parse_bits(bits, link="eot"):
    """[(bit index of the sync, frame dict)] for every valid frame in a '0'/'1' string."""
    sync, dec = _LINK[link]
    need = len(sync) + 63
    out, i = [], bits.find(sync)
    while 0 <= i <= len(bits) - need:
        f = dec(bits[i + len(sync):i + need])
        if f is not None:
            out.append((i, f))
        i = bits.find(sync, i + 1)
    return out


# ================================================================ demodulator
class Decoder:
    """Streaming EOT/HOT demodulator. feed_iq() takes rtl_fm -M raw bytes (s16
    I, Q interleaved); feed_audio() takes FM-demodulated audio (for recordings
    and the self test). Both return newly decoded frames, one per burst, each
    with 't' (s since start) and 'db' (level above the noise floor, or None)."""

    def __init__(self, rate=RATE, link="eot"):
        self.rate, self.link = rate, link
        self.sps = rate / BAUD
        n = np.arange(int(round(self.sps)))
        self._mark = np.exp(2j * np.pi * MARK / rate * n)
        self._space = np.exp(2j * np.pi * SPACE / rate * n)
        self._keep = int(0.35 * rate)            # > one frame (88 bits = 73 ms) of overlap
        self._audio = np.zeros(0, np.float32)
        self._power = np.zeros(0, np.float32)
        self._start = 0                          # absolute sample index of _audio[0]
        self._last = None                        # last I/Q sample (for the discriminator)
        self._floor = collections.deque(maxlen=600)    # 50 ms block powers, last 30 s
        self._seen = collections.deque(maxlen=64)   # (abs sample, link+data) recently decoded
        self._pend = b""

    def feed_iq(self, raw):
        raw = self._pend + raw
        cut = len(raw) - len(raw) % 4
        self._pend = raw[cut:]
        if not cut:
            return []
        v = np.frombuffer(raw[:cut], dtype="<i2").astype(np.float32)
        x = (v[0::2] + 1j * v[1::2]).astype(np.complex64)
        if self._last is not None:
            x = np.concatenate(([self._last], x))
        else:
            x = np.concatenate((x[:1], x))
        self._last = x[-1]
        p = (x[1:].real ** 2 + x[1:].imag ** 2).astype(np.float32)
        for blk in np.array_split(p, max(1, len(p) // int(0.05 * self.rate))):
            if len(blk):
                self._floor.append(float(blk.mean()))
        audio = np.angle(x[1:] * np.conj(x[:-1])).astype(np.float32)
        return self._feed(audio, p)

    def feed_audio(self, audio):
        return self._feed(np.asarray(audio, np.float32), None)

    def _feed(self, audio, power):
        self._audio = np.concatenate((self._audio, audio))
        if power is not None:
            self._power = np.concatenate((self._power, power))
        out = self._scan()
        drop = max(0, len(self._audio) - self._keep)
        self._audio = self._audio[drop:]
        self._power = self._power[drop:] if len(self._power) else self._power
        self._start += drop
        return out

    def _scan(self):
        a = self._audio
        if len(a) < 2 * len(self._mark):
            return []
        a = a - a.mean()
        m = np.abs(np.convolve(a, self._mark)[:len(a)])
        s = np.abs(np.convolve(a, self._space)[:len(a)])
        soft = (m - s) > 0
        sync = _LINK[self.link][0]
        need = (len(sync) + 63) * self.sps
        out = []
        for ph in range(PHASES):
            idx = (ph * self.sps / PHASES + np.arange(0, len(a) / self.sps) * self.sps).astype(int)
            idx = idx[idx < len(a)]
            bits = np.where(soft[idx], b"1"[0], b"0"[0]).astype(np.uint8).tobytes().decode()
            for i, f in parse_bits(bits, self.link):
                at = int(idx[i])
                pos = self._start + at
                key = f["link"] + f["data"]
                if any(abs(pos - p) < BURST_S * self.rate and k == key for p, k in self._seen):
                    continue
                self._seen.append((pos, key))
                f["t"] = pos / self.rate
                f["db"] = self._level(at, int(need))
                out.append(f)
        return out

    def _level(self, at, n):
        if not len(self._power) or not self._floor:
            return None
        seg = self._power[at:at + n]
        floor = float(np.percentile(self._floor, 10))
        if not len(seg) or floor <= 0:
            return None
        return round(10 * np.log10(max(float(seg.mean()), 1e-9) / floor))


# ================================================================ the screen
def draw_off(app, why):
    """The screen while the dongle is not ours (absent, busy, being checked)."""
    app.title("spectrum · trains")
    app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
    app.text(0, 98, "plug in the dongle to hear trains", size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("? help · esc back")


def _fit(app, s, width, size):
    if app.text_width(s, size) <= width:
        return s
    while s and app.text_width(s + "…", size) > width:
        s = s[:-1]
    return s + "…"


def _ago(t):
    s = max(0, int(time.time() - t))
    if s < 60:
        return "now"
    if s < 3600:
        return "%dm" % (s // 60)
    return "%dh" % (s // 3600)


# Kept while the app runs, so leaving the mode for a moment loses no trains.
_trains = {}                    # unit -> record
_link = ["eot"]


class Mode:
    def __init__(self, app):
        self.app = app
        self.sel = 0
        self.error = None
        self.tool = bool(shutil.which("rtl_fm")) or rtlsdr.FAKE
        self._lock = threading.Lock()
        self._proc = None
        self._since = time.time()
        self._retune_at = None
        self._errtail = collections.deque(maxlen=20)

    # ---- lifecycle
    def start(self):
        if not self.tool:
            return
        if rtlsdr.FAKE:
            if not _trains:
                for ago, db, link, bits in SAMPLE:
                    sync = _LINK[link][0]
                    for _i, f in parse_bits(sync + bits, link):
                        f["db"] = db
                        self._ingest(f, time.time() - ago)
            return
        self._run()

    def stop(self):
        p, self._proc = self._proc, None
        rtlsdr.kill(p)

    def _run(self):
        self.stop()
        self.error, self._retune_at = None, None
        self._since = time.time()
        self._errtail.clear()
        if rtlsdr.FAKE:
            return
        cmd, _rate = rtlsdr.fm_cmd({"mode": "raw", "gain": GAIN, "rate": RATE}, LINKS[_link[0]])
        try:
            p = rtlsdr.spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self._proc = p
            threading.Thread(target=self._read, args=(p, Decoder(RATE, _link[0])),
                             daemon=True).start()
            threading.Thread(target=self._read_err, args=(p,), daemon=True).start()
        except Exception:  # noqa: BLE001
            self.stop()
            self.error = "stopped"

    def poll(self):
        if self._retune_at is not None and time.time() >= self._retune_at:
            self._run()
            return
        p = self._proc
        if p is not None and self.error is None and p.poll() is not None:
            self.error = rtlsdr.classify_error("".join(self._errtail)) or "stopped"

    def _read(self, p, dec):
        n = int(RATE * CHUNK_S) * 4
        try:
            while p is self._proc:
                raw = p.stdout.read(n)
                if not raw:
                    return
                for f in dec.feed_iq(raw):
                    self._ingest(f, time.time())
        except (OSError, ValueError):
            pass

    def _read_err(self, p):
        try:
            for line in p.stderr:
                self._errtail.append(line.decode(errors="replace"))
        except (OSError, ValueError):
            pass

    def _ingest(self, f, t):
        with self._lock:
            r = _trains.get(f["unit"])
            if r is None:
                if len(_trains) >= MAX_TRAINS:
                    del _trains[min(_trains, key=lambda u: _trains[u]["t"])]
                r = _trains[f["unit"]] = {"unit": f["unit"], "first": t, "n": 0,
                                          "eot": None, "hot": None}
            r["t"] = max(r.get("t", t), t)
            r["n"] += 1
            r["db"] = f["db"]
            f["at"] = t
            r[f["link"]] = f

    # ---- keys
    def rows(self):
        with self._lock:
            return sorted((dict(r) for r in _trains.values()), key=lambda r: -r["t"])

    def key(self, k):
        if k.name in ("esc", "del"):
            return True
        trains = self.rows()
        if k.name in ("down", "j"):
            self.sel = min(self.sel + 1, max(0, len(trains) - 1))
        elif k.name in ("up", "k"):
            self.sel = max(0, self.sel - 1)
        elif k.name == "enter" and trains:
            self._detail(trains[min(self.sel, len(trains) - 1)])
        elif k.name == "h" and self.tool:
            _link[0] = "hot" if _link[0] == "eot" else "eot"
            self._since = time.time()
            self._retune_at = time.time() + 0.6      # one restart, not one per press
        return False

    def _detail(self, r):
        e, h = r["eot"], r["hot"]
        lines = []
        if e:
            lines.append("brake line %d psi · %s" % (e["psi"], "moving" if e["moving"] else "stopped"))
            lines.append("marker light %s · battery %s" % ("on" if e["marker"] else "off", e["batt"]))
            if e["arm"]:
                lines.append("arm status: " + e["arm"])
        if h:
            lines.append("locomotive sent: %s at %s" % (
                h["cmd"], time.strftime("%H:%M", time.localtime(h["at"]))))
        lines.append("heard %d time%s · %s to %s" % (
            r["n"], "" if r["n"] == 1 else "s", time.strftime("%H:%M", time.localtime(r["first"])),
            time.strftime("%H:%M", time.localtime(r["t"]))))
        if r.get("db") is not None:
            lines.append("signal +%d dB above noise" % r["db"])
        for f in (e, h):
            if not f:
                continue
            lines.append("")
            lines.append("raw %s fields" % f["link"])
            kv = ["%s %s" % p for p in f["raw"]]
            lines += [" · ".join(kv[i:i + 3]) for i in range(0, len(kv), 3)]
            lines.append("data " + f["data"])
            lines.append("bch " + f["check"] + " ok")
        self.app.message("\n".join(lines), title="unit %d" % r["unit"])

    # ---- drawing
    def draw(self):
        app = self.app
        trains = self.rows()
        day = time.strftime("%Y-%m-%d")
        today = sum(1 for r in trains if time.strftime("%Y-%m-%d", time.localtime(r["t"])) == day)
        link = _link[0]
        app.title("spectrum · trains", right="%s · %d today" % (link, today))
        if not self.tool:
            app.text(0, 74, "rtl_fm is not installed", size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 98, "it comes with the rtl-sdr tools", size=11,
                     color=cp0.DIM, align="center", width=W)
            app.hint("? help · esc back")
            return
        if self.error:
            why = {"busy": "the dongle is busy", "absent": "the dongle is gone",
                   "permission": "can't open the dongle",
                   "driver": "wrong dongle driver loaded"}.get(self.error, "the receiver stopped")
            app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
            app.text(0, 98, "h or esc and open trains again", size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint("h eot/hot · ? help · esc back")
            return
        if not trains:
            secs = int(time.time() - self._since)
            app.text(0, 56, "listening, no trains yet", size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 80, "%s %.4f MHz · %d:%02d" % (link, LINKS[link], secs // 60, secs % 60),
                     size=12, color=cp0.MID, align="center", width=W)
            app.text(0, 102, "a passing train reports about once a minute" if link == "eot"
                     else "locomotives ask for a status now and then", size=11,
                     color=cp0.DIM, align="center", width=W)
            app.hint("h eot/hot · ? help · esc back")
            return
        rows = []
        for r in trains:
            e, h = r["eot"], r["hot"]
            if e:
                left = "%d  %d psi  %s" % (r["unit"], e["psi"], "moving" if e["moving"] else "stopped")
            else:
                left = "%d  hot: %s" % (r["unit"], h["cmd"])
            right = ("+%d dB · " % r["db"] if r.get("db") is not None else "") + _ago(r["t"])
            rows.append((_fit(app, left, W - 100, 13), right))
        app.list(rows, min(self.sel, len(rows) - 1), size=13)
        app.hint("enter details · h eot/hot · esc back")
