"""sdr · world (ft8): which amateur stations around the world reach this receiver.

FT8 is the digital mode most hams use on shortwave now: every 15 s, aligned to
UTC, stations send a 13 s burst of 8 tones carrying 77 bits (a call, a grid
square, a signal report). Thousands of them share 3 kHz above a few fixed
"dial" frequencies, so one listen on 40 or 20 m shows who the ionosphere is
carrying to you right now.

    rtl_sdr -f <dial - 13.4 kHz> -s 240000 -g <gain> -b 32768 -
      -> numpy: shift, two FIR stages to 12 kHz, keep the upper sideband only
      -> one 15 s WAV per UTC slot -> decode_ft8 /dev/stdin (kgoba/ft8_lib)

Why not `rtl_fm -M usb`: its usb demodulator (rtl_fm.c usb_demod) is I + Q,
which does not reject the lower sideband, and it decimates with a boxcar. Here
the band is filtered to dial+0..3.2 kHz with real filters, and the tuner sits
13.4 kHz below the dial so the dongle's DC spike lands outside the audio.
Nothing touches a file: the slot goes to decode_ft8 on a pipe (its load_wav
reads sequentially, so /dev/stdin works). decode_ft8 takes ~0.4 s per slot on
the Zero; it is built by system/sdr/install-ft8.sh (cardputer repo).

decode_ft8 prints one line per decode (demo/decode_ft8.c, commit 9fec6ca):
    "%02d%02d%02d %+05.1f %+4.2f %4.0f ~  %s"   hhmmss, score/2, time s, Hz, text
Its second field is the sync score halved, not an SNR, so the SNR shown here is
measured from the slot audio (snr_db) and was calibrated against WSJT-X's own
reports on ft8_lib's test recordings (see snr_db).

The station is the sender: "CQ [DX] CALL GRID" or "TO CALL report|grid|73".
Distance needs a grid in one of its messages; without one only the country
(from the callsign prefix, PREFIXES) is known. Position: gpsd if it has a fix
(where.py), else the LOCATION setting (cp0.location()), else no distances.

Tested 2026-12-21 (evening, on the device): on ft8_lib's recordings pushed
through Usb as synthetic I/Q (and through a fake real-time rtl_sdr into
Mode's own threads) it decodes what decode_ft8 decodes from the WAV itself.
On the real dongle with the kit's rods indoors it ran 10 slots each on 40 m
and 20 m at gain 40 (21% of one core including decode_ft8) and decoded
nothing: that antenna hears almost nothing below 30 MHz (not even 50 kW AM
on 1070 kHz). It needs the long wire HELP describes; untested with one.

SAMPLE: decode lines in decode_ft8's format from ft8_lib's public test
recordings (test/wav/*.txt), fed through the same parser in the preview.
"""
import collections
import io
import re
import shutil
import subprocess
import threading
import time
import wave

import numpy as np

import cp0
import rtlsdr
import where as WH

NAME = "world (ft8)"
DESC = "hams heard worldwide"

W = cp0.W

# (label, dial MHz), in frequency order: left/right steps through them.
BANDS = (("40 m", 7.074), ("30 m", 10.136), ("20 m", 14.074), ("17 m", 18.100),
         ("15 m", 21.074))
IQ_RATE = 240000
DEC = 20
RATE = IQ_RATE // DEC               # 12 kHz: what decode_ft8 expects
SHIFT = 15000                       # Hz: tuner sits SHIFT - MID below the dial
MID = 1600                          # Hz: middle of the 0..3200 Hz audio kept
SLOT = 15
SLOT_N = SLOT * RATE                # decode_ft8 refuses more than 15 s
GAIN = 40                           # see the module notes on gain
READ = 32768                        # bytes per read: 68 ms of I/Q
MAX_CALLS = 300                     # stations kept per band
MAX_LINES = 12                      # messages kept per station
TOOL = "decode_ft8"

HELP = (
    "Hams all over the world send FT8: short beeps every 15 seconds that "
    "carry a callsign, a map square and a signal report. Shortwave bounces off "
    "the ionosphere, so on a good night this hears Japan, Australia or Europe "
    "with a bit of wire.\n\n"
    "Each row is one station: callsign, country, how far away and which way, "
    "and how strong (dB over the noise; -20 is faint, 0 is loud). Newest "
    "first. Distance shows once the station has sent its map square. The title counts down to the next batch: decodes "
    "arrive every 15 s.\n\n"
    "Bands: 40 m (7.074) is best at night, 20 m (14.074) "
    "by day; 30, 17 and 15 m are there too. It opens on 40 m at night and "
    "20 m in daytime.\n\n"
    "Antenna: the kit's rods are far too short for shortwave. Clamp a 5-10 m "
    "piece of any wire to one arm of the dipole base (rod off), run it out a "
    "window or along the ceiling, away from the Zero and chargers. Longer and "
    "higher hears more. The other arm can stay as it is.\n\n"
    "Receive only. Callsigns are public; what they send is too.")

KEYS = [
    ("up/down", "choose a station"),
    ("enter", "what it sent"),
    ("left/right", "change band"),
]

RAW = (
    "rtl_sdr -f <dial-13.4k> -s 240000\n"
    "  -g 40 -\n"
    "  -> upper sideband, 12 kHz audio\n"
    "  -> decode_ft8 (one 15 s slot)\n\n"
    "decode_ft8 prints one line per message:\n\n"
    "000000 +12.0 +1.04 1291 ~  CQ R7IW LN35\n\n"
    "slot, sync score, time, audio Hz, text. The SNR shown is measured from "
    "the audio, not this score.\n\n"
    "decoder: kgoba/ft8_lib")

# Lines as decode_ft8 prints them, from ft8_lib's test recordings
# (test/wav/websdr_test6 and 191111_110130, European 20/40 m).
SAMPLE = (
    "000000 +12.0 +1.60 1291 ~  CQ R7IW LN35",
    "000000 +10.0 +1.36  681 ~  CQ TA6CQ KN70",
    "000000 +07.0 +1.60  991 ~  OH3NIV ZS6S -03",
    "000000 +10.0 +0.80 1666 ~  CQ DL7ACN JN49",
    "000000 +10.0 +1.20  569 ~  4X5MZ RA6FSD 73",
    "000000 +08.0 +1.12 2103 ~  HA1BL EA2AA -09",
    "000000 +13.0 +1.52 2097 ~  CQ DX R6WA LN32",
)
FAKE_SNR = (-6, -6, -16, -8, -1, 2, -4)         # WSJT-X's SNR for each, from the same .txt files

# ----------------------------------------------------------------- countries
# Callsign prefix -> country, longest prefix wins. "JA-JS" = JA, JB ... JS.
# The ITU blocks for the countries heard most on FT8, not the whole DXCC list.
PREFIXES = """
usa: K N W AA-AK
alaska: KL AL NL WL
hawaii: KH6 KH7 AH6 AH7 NH6 NH7 WH6 WH7
puerto rico: KP3 KP4 NP3 NP4 WP3 WP4
us virgin is: KP2 NP2 WP2
guam: KH2 AH2 NH2 WH2
mariana is: KH0 AH0 NH0 WH0
american samoa: KH8 AH8 NH8 WH8
canada: VA VE VO VY CF-CK CY CZ XJ-XO
mexico: XA-XI 4A-4C 6D-6J
cuba: CL CM CO T4
bahamas: C6
jamaica: 6Y
dominican rep: HI
haiti: HH
guatemala: TG TD
el salvador: YS
honduras: HR HQ
nicaragua: YN
costa rica: TI TE
panama: HP HO
colombia: HK HJ 5J 5K
venezuela: YV YW YY 4M
ecuador: HC HD
peru: OA-OC 4T
bolivia: CP
chile: CA-CE XQ XR 3G
argentina: LO-LW AY AZ L2-L9
uruguay: CV-CX
paraguay: ZP
brazil: PP-PY ZV-ZZ
japan: JA-JS 7J-7N 8J-8N
south korea: HL DS DT 6K-6N
china: B BY BA-BZ
taiwan: BU-BX
philippines: DU-DZ 4D-4I
indonesia: YB-YH 7A-7I 8A-8I PK-PO
malaysia: 9M 9W
singapore: 9V S6
thailand: HS E2
vietnam: 3W XV
india: VU AT-AW 8T-8Y
australia: VK AX VH-VN
new zealand: ZL ZM
new caledonia: FK
fr polynesia: FO
fiji: 3D2
papua new guinea: P2
russia: R UA-UI
ukraine: UR-UZ EM-EO
belarus: EU-EW
kazakhstan: UN-UQ
england: G M 2E
scotland: GM MM 2M
wales: GW MW 2W
n ireland: GI MI 2I
ireland: EI EJ
france: F TM
germany: DA-DR
netherlands: PA-PI
belgium: ON-OT
luxembourg: LX
denmark: OZ OU OV 5P 5Q
norway: LA-LN
sweden: SA-SM 7S 8S
finland: OH OF OG OI
estonia: ES
latvia: YL
lithuania: LY
poland: SN-SR 3Z HF
czechia: OK OL
slovakia: OM
hungary: HA HG
austria: OE
switzerland: HB HE
italy: I
spain: EA-EH AM-AO
canary is: EA8 EB8 EC8 ED8 EE8 EF8 EG8 EH8
portugal: CT CQ CR CS
azores: CU
madeira: CT3
greece: SV-SZ J4
croatia: 9A
slovenia: S5
serbia: YT YU
romania: YO-YR
bulgaria: LZ
turkey: TA-TC YM
cyprus: 5B C4 H2
israel: 4X 4Z
saudi arabia: HZ 7Z 8Z
uae: A6
qatar: A7
kuwait: 9K
south africa: ZR-ZU
kenya: 5Y 5Z
egypt: SU
morocco: CN 5C-5G
iceland: TF
greenland: OX
"""


def _expand(tok):
    """'JA-JS' -> JA JB ... JS; '4A-4C' -> 4A 4B 4C; anything else as is."""
    a, sep, b = tok.partition("-")
    if not sep or len(a) != len(b) or a[:-1] != b[:-1]:
        return [tok]
    return [a[:-1] + chr(c) for c in range(ord(a[-1]), ord(b[-1]) + 1)]


def _table(text):
    out = {}
    for line in text.strip().splitlines():
        name, _, toks = line.partition(":")
        for t in toks.split():
            for p in _expand(t):
                out[p] = name.strip()
    return out


COUNTRY = _table(PREFIXES)
_SUFFIX = {"P", "M", "MM", "AM", "QRP", "A", "R", "LH"}


def country(call):
    """Country of a callsign from its prefix, or ''. 'KH6/W1AW' and 'W1AW/KH6'
    are counted where the prefix part says; /P, /M, /QRP are ignored."""
    parts = [p for p in call.strip("<>").upper().split("/") if p and p not in _SUFFIX
             and not p.isdigit()]
    if not parts:
        return ""
    base = min(parts, key=len) if len(parts) > 1 else parts[0]
    for n in range(min(4, len(base)), 0, -1):
        c = COUNTRY.get(base[:n])
        if c:
            return c
    return ""


# ----------------------------------------------------------------- messages
_LINE = re.compile(r"^\d{6}\s+[+-]?\d+\.\d\s+([+-]?\d+\.\d+)\s+(\d+)\s+~\s+(.+?)\s*$")
_CALL = re.compile(r"^[A-Z0-9]{1,4}(/[A-Z0-9]{1,8})?$|^[A-Z0-9/]{3,11}$")
_GRID = re.compile(r"^[A-R]{2}[0-9]{2}$")


def parse_line(line):
    """One decode_ft8 line -> {t, hz, text} or None (its 'Error [n] while
    unpacking!' lines, blank lines)."""
    m = _LINE.match(line.strip())
    if not m or m.group(3).startswith("Error ["):
        return None
    return {"t": float(m.group(1)), "hz": int(m.group(2)), "text": m.group(3)}


def _is_call(tok):
    t = tok.strip("<>")
    return (bool(_CALL.match(t)) and any(c.isdigit() for c in t) and any(c.isalpha() for c in t)
            and t not in ("RR73",) and not _GRID.match(t) and t != "...")


def sender(text):
    """(callsign, grid or None) of whoever sent this FT8 message, or None.

        CQ K1ABC FN42 / CQ DX K1ABC FN42 / CQ POTA K1ABC FN42
        W9XYZ K1ABC FN42 / W9XYZ K1ABC -12 / R-12 / RRR / RR73 / 73
        W9XYZ RR73; G4ABC <K1ABC> -08         (fox/hound: K1ABC sent it)
    Free text and telemetry carry no sender."""
    t = text.split()
    if len(t) < 2:
        return None
    if ";" in text and len(t) >= 4:
        call, rest = t[3], t[4:]
    elif t[0] == "CQ":
        rest = t[1:]
        if len(rest) >= 2 and not _is_call(rest[0]):
            rest = rest[1:]                         # CQ DX / CQ NA / CQ POTA / CQ 123
        call, rest = rest[0], rest[1:]
    else:
        call, rest = t[1], t[2:]
    if not _is_call(call):
        return None
    if rest and rest[0] == "R" and len(rest) > 1:
        rest = rest[1:]
    grid = rest[0] if rest and _GRID.match(rest[0]) and rest[0] != "RR73" else None
    return call.strip("<>"), grid


def grid_latlon(grid):
    """Centre of a 4-character Maidenhead square."""
    g = grid.upper()
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2 + 1.0
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3]) + 0.5
    return lat, lon


# ----------------------------------------------------------------- dsp
def _lowpass(cut, fs, n):
    m = np.arange(n) - (n - 1) / 2.0
    h = np.sinc(2.0 * cut / fs * m) * np.hamming(n)
    return (h / h.sum()).astype(np.float32)


class Usb:
    """rtl_sdr bytes (u8 I/Q at IQ_RATE, tuned SHIFT - MID Hz below the dial)
    -> float32 upper-sideband audio at RATE, continuous across calls.

    Shift the wanted band (dial+0..3200 Hz) to -1600..+1600, a 241-tap
    low-pass and keep every 20th sample (only the kept ones are computed),
    then a 161-tap complex low-pass at 12 kHz that throws away everything
    outside +-1600 Hz (the lower sideband included), shift back up by 1600 Hz
    and keep the real part. The dongle's DC spike sits at -15 kHz after the
    first shift: the first filter stops it and its alias (-3 kHz) is outside
    the second filter's band."""

    def __init__(self):
        self.h1 = _lowpass(4500, IQ_RATE, 241)          # 241 - 1 = 12 * DEC
        self.h2 = _lowpass(MID, RATE, 161)
        self.mix1 = np.exp(-2j * np.pi * SHIFT * np.arange(16) / IQ_RATE).astype(np.complex64)
        self.mix2 = np.exp(2j * np.pi * MID * np.arange(30) / RATE).astype(np.complex64)
        self.t1 = np.zeros(240, np.complex64)
        self.t2 = np.zeros(160, np.complex64)
        self.n2 = 0
        self.pend = b""
        self.clipped = 0                                # I/Q bytes at 0 or 255
        self.total = 0

    def feed(self, raw):
        raw = self.pend + raw
        k = len(raw) // (2 * 80) * (2 * 80)             # whole periods of both mixers
        raw, self.pend = raw[:k], raw[k:]
        if not k:
            return np.zeros(0, np.float32)
        u8 = np.frombuffer(raw, np.uint8)
        self.clipped += int(np.count_nonzero((u8 == 0) | (u8 == 255)))
        self.total += k
        x = ((u8.astype(np.float32) - 127.5) / 127.5).view(np.complex64)
        x *= np.tile(self.mix1, len(x) // 16)
        buf = np.concatenate((self.t1, x))
        self.t1 = buf[-240:]
        win = np.lib.stride_tricks.sliding_window_view(buf, 241)[::DEC]
        y = (win @ self.h1).astype(np.complex64)
        buf2 = np.concatenate((self.t2, y))
        self.t2 = buf2[-160:]
        z = np.convolve(buf2, self.h2, "valid")
        i = (self.n2 + np.arange(len(z))) % 30
        self.n2 = (self.n2 + len(z)) % 30
        return (z * self.mix2[i]).real.astype(np.float32)


def wav_bytes(audio):
    """15 s of float audio -> a 16-bit mono WAV in memory, levelled so the
    noise sits well inside the 16 bits whatever the gain."""
    rms = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2))) or 1.0
    pcm = np.clip(audio * (3000.0 / rms), -32767, 32767).astype("<i2")
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    return b.getvalue()


# Offset that makes snr_db() match WSJT-X, from ft8_lib's test recordings (the
# .txt beside each .wav is WSJT-X's own decode list). On the quiet ones
# (191111_1101xx, websdr_test9-13: a handful of signals, like this receiver
# hears) snr_db, with this offset, agrees with WSJT-X to within 2 dB per file
# on average (single decodes scatter by 1-6 dB). On crowded 20 m recordings
# (test/wav/20m_busy) it reads 6-20 dB high: neighbouring signals overlap its
# 8 tone bins. Good enough to tell faint from loud.
SNR_CAL = -1.0


def spectrum(audio):
    """(power in 6.25 Hz bins x half-overlapped 0.16 s frames, noise per bin)
    for snr_db: computed once per slot. Noise is the median bin over
    200-3000 Hz and the whole slot; median / ln 2 = mean for noise."""
    n = 1920
    frames = np.lib.stride_tricks.sliding_window_view(audio, n)[::n // 2]
    p = np.abs(np.fft.rfft(frames * np.hanning(n).astype(np.float32), axis=1)) ** 2
    noise = float(np.median(p[:, int(200 / 6.25):int(3000 / 6.25)])) / np.log(2) or 1e-12
    return p, noise


def snr_db(spec, hz, t):
    """Signal to noise of one decode, in WSJT-X's convention (noise in 2500 Hz):
    the power in its 8 tones (+ a bin either side for window leakage) over the
    12.6 s the signal lasts, less the noise, over the noise in 2500 Hz."""
    p, noise = spec
    hop = 960
    b0 = int(round(hz / 6.25))
    f0 = max(0, int((t - 0.3) * RATE / hop))
    f1 = min(len(p), f0 + int(12.64 * RATE / hop))
    if f1 <= f0 or b0 + 9 > p.shape[1]:
        return None
    band = p[f0:f1, max(0, b0 - 1):b0 + 9]
    sig = float(np.mean(band.sum(axis=1))) - band.shape[1] * noise
    if sig <= 0:
        return -24
    return int(round(10 * np.log10(sig / (noise * 2500 / 6.25)) + SNR_CAL))


def default_band(lon, now=None):
    """Index into BANDS: 20 m in local daytime, 40 m at night. Local solar time
    from the longitude, so the device's own time zone does not matter."""
    if lon is None:                 # no position: the device clock's local hour
        h = time.localtime(now or time.time()).tm_hour
    else:
        h = ((now or time.time()) / 3600.0 + lon / 15.0) % 24
    return 2 if 8 <= h < 17 else 0


def draw_off(app, why):
    app.title("spectrum · world")
    app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
    app.text(0, 98, "plug in the dongle to hear the world", size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("? help · esc back")


def _fit(app, s, width, size):
    while s and app.text_width(s, size) > width:
        s = s[:-1]
    return s


class Mode:
    def __init__(self, app):
        self.app = app
        self.tool = bool(shutil.which(TOOL) or rtlsdr.FAKE)
        self.where = WH.Where()
        self.band = 0
        self.heard = {}                 # band index -> {call: station dict}
        self.sel_call = None
        self.slots = 0                  # slots decoded on this band
        self.error = None
        self._lock = threading.Lock()
        self._sdr = None
        self._reader = None
        self._decoder = None
        self._q = None
        self._since = time.time()
        self._retune_at = None
        self._errtail = collections.deque(maxlen=20)

    # ---- lifecycle
    def start(self):
        self.where.start()
        lat, lon = self._me()
        self.band = default_band(lon)
        if not self.tool:
            return
        if rtlsdr.FAKE:
            now = time.time()
            for i, line in enumerate(SAMPLE):
                d = parse_line(line)
                self._add(d, now - 15 * (len(SAMPLE) - i), FAKE_SNR[i])
            self.slots = len(SAMPLE)
            return
        self._run()

    def stop(self):
        self._stop_rx()
        self.where.stop()

    def _me(self):
        """(lat, lon): gps fix, else LOCATION, else (None, None)."""
        fix = WH.FAKE_FIX if rtlsdr.FAKE else (self.where.fix() or cp0.location())
        return (fix["lat"], fix["lon"]) if fix else (None, None)

    # ---- receiver
    def _run(self):
        self._stop_rx()
        self._retune_at, self.error = None, None
        self._since, self.slots = time.time(), 0
        self._errtail.clear()
        if rtlsdr.FAKE:
            return
        dial = int(round(BANDS[self.band][1] * 1e6))
        cmd = ["rtl_sdr", "-f", str(dial + MID - SHIFT), "-s", str(IQ_RATE), "-g", str(GAIN),
               "-b", str(READ), "-"]
        try:
            p = rtlsdr.spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except Exception:  # noqa: BLE001
            self.error = "stopped"
            return
        self._sdr = p
        self._q = q = collections.deque(maxlen=2)
        self._reader = threading.Thread(target=self._read, args=(p, q, self.band), daemon=True)
        self._reader.start()
        self._decoder = threading.Thread(target=self._decode_loop, args=(p, q, self.band),
                                         daemon=True)
        self._decoder.start()
        threading.Thread(target=self._read_err, args=(p,), daemon=True).start()

    def _stop_rx(self):
        p, self._sdr = self._sdr, None
        rtlsdr.kill(p)

    def _read_err(self, p):
        try:
            for line in p.stderr:
                self._errtail.append(line.decode(errors="replace"))
        except (OSError, ValueError):
            pass

    def _read(self, p, q, band):
        """I/Q -> audio -> whole UTC slots onto q. The time of each sample comes
        from the arrival times: start = min(arrival - samples so far / rate),
        i.e. the read that came in with the least delay."""
        dsp = Usb()
        start = None
        n_iq = 0                        # I/Q samples read
        g0 = 0                          # audio index of buf[0]
        buf = np.zeros(0, np.float32)
        slot = None                     # UTC start of the next slot to cut
        try:
            while p is self._sdr:
                raw = p.stdout.read(READ)
                if not raw:
                    return
                now = time.time()
                n_iq += len(raw) // 2
                s = now - n_iq / float(IQ_RATE)
                start = s if start is None else min(start, s)
                buf = np.concatenate((buf, dsp.feed(raw)))
                if slot is None:
                    slot = (int(start) // SLOT + 1) * SLOT          # first whole slot
                i0 = int(round((slot - start) * RATE)) - g0
                if i0 < 0:                                          # fell behind: skip ahead
                    slot += SLOT * (1 + (-i0) // SLOT_N)
                    continue
                if i0 > 0:                                          # before the slot: not needed
                    i0 = min(i0, len(buf))
                    buf, g0 = buf[i0:], g0 + i0
                if len(buf) >= SLOT_N:
                    q.append((slot, buf[:SLOT_N].copy()))
                    buf, g0 = buf[SLOT_N:], g0 + SLOT_N
                    slot += SLOT
        except (OSError, ValueError):
            pass

    def _decode_loop(self, p, q, band):
        while p is self._sdr:
            if not q:
                time.sleep(0.2)
                continue
            slot, audio = q.popleft()
            try:
                r = subprocess.run([TOOL, "/dev/stdin"], input=wav_bytes(audio),
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20)
            except Exception:  # noqa: BLE001
                continue
            if p is not self._sdr:
                return
            spec = None
            for line in r.stdout.decode(errors="replace").splitlines():
                d = parse_line(line)
                if d:
                    spec = spec or spectrum(audio)
                    self._add(d, slot, snr_db(spec, d["hz"], d["t"]), band)
            self.slots += 1

    def _add(self, d, slot, snr, band=None):
        who = sender(d["text"])
        if who is None:
            return
        call, grid = who
        band = self.band if band is None else band
        with self._lock:
            calls = self.heard.setdefault(band, {})
            st = calls.get(call)
            if st is None:
                st = calls[call] = {"call": call, "country": country(call), "grid": None,
                                    "lines": collections.deque(maxlen=MAX_LINES)}
            if grid:
                st["grid"] = grid
            st["t"], st["snr"] = slot, snr
            st["lines"].append((slot, snr, d["text"]))
            if len(calls) > MAX_CALLS:
                oldest = min(calls.values(), key=lambda s: s["t"])
                del calls[oldest["call"]]

    def _rows(self):
        """Stations on this band, newest first, with distance/bearing filled in."""
        lat, lon = self._me()
        with self._lock:
            sts = sorted(self.heard.get(self.band, {}).values(), key=lambda s: -s["t"])
            sts = [dict(s, lines=list(s["lines"])) for s in sts]
        for s in sts:
            s["km"] = s["brg"] = None
            if s["grid"] and lat is not None:
                g = grid_latlon(s["grid"])
                s["km"] = WH.distance_km(lat, lon, g[0], g[1])
                s["brg"] = WH.compass(WH.bearing_deg(lat, lon, g[0], g[1]))
        return sts

    def poll(self):
        if self._retune_at is not None and time.time() >= self._retune_at:
            self._run()
            return
        p = self._sdr
        if p is not None and self.error is None and p.poll() is not None:
            self.error = rtlsdr.classify_error("".join(self._errtail)) or "stopped"

    # ---- keys
    def key(self, k):
        if k.name in ("esc", "del"):
            return True
        if not self.tool:
            return False
        rows = self._rows()
        calls = [s["call"] for s in rows]
        i = calls.index(self.sel_call) if self.sel_call in calls else 0
        if k.name in ("down", "j") and rows:
            self.sel_call = calls[min(i + 1, len(calls) - 1)]
        elif k.name in ("up", "k") and rows:
            self.sel_call = calls[max(i - 1, 0)]
        elif k.name in ("left", "right", "h", "l"):
            step = 1 if k.name in ("right", "l") else -1
            self.band = (self.band + step) % len(BANDS)
            self.sel_call = None
            self._stop_rx()
            self._since, self.slots = time.time(), 0
            if not rtlsdr.FAKE:
                self._retune_at = time.time() + 0.6       # one restart, not one per press
        elif k.name == "enter" and rows:
            self._detail(rows[i])
        return False

    def _detail(self, s):
        head = s["country"] or "country unknown"
        if s["km"] is not None:
            head += "\n%s %s, grid %s" % (WH.fmt_km(s["km"]), s["brg"], s["grid"])
        else:
            head += "\nno grid sent yet, so no distance"
        lines = ["%s  %+d  %s" % (time.strftime("%H:%M:%S", time.gmtime(t)),
                                  snr if snr is not None else 0, text)
                 for t, snr, text in reversed(s["lines"])]
        self.app.message(head + "\n\nutc  dB  message\n" + "\n".join(lines),
                         title="%s · %s" % (s["call"], BANDS[self.band][0]))

    # ---- drawing
    def draw(self):
        app = self.app
        label, dial = BANDS[self.band]
        left = SLOT - (time.time() % SLOT)
        app.title("spectrum · world", right="%s · %.3f · %02ds" % (label, dial, left))
        if not self.tool:
            app.text(0, 66, "the ft8 decoder is not installed", size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 92, "system/sdr/install-ft8.sh builds it", size=11,
                     color=cp0.DIM, align="center", width=W)
            app.hint("? help · esc back")
            return
        if self.error:
            why = {"busy": "the dongle is busy", "absent": "the dongle is gone",
                   "permission": "can't open the dongle",
                   "driver": "wrong dongle driver loaded"}.get(self.error, "the receiver stopped")
            app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
            app.text(0, 98, "left/right to start again", size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint("l/r band · ? help · esc back")
            return
        rows = self._rows()
        if not rows:
            # the first whole slot starts at the boundary after tuning in
            first = max(1, (int(self._since) // SLOT + 2) * SLOT + 1 - time.time())
            app.text(0, 58, "listening on %s" % label, size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 82, "nothing decoded yet" if self.slots
                     else "first decode in ~%ds" % first, size=12, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 104, "%d slot%s heard · needs a long wire" % (self.slots,
                     "" if self.slots == 1 else "s") if self.slots
                     else "ft8 sends in 15 s slots on utc", size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint("l/r band · ? help · esc back")
            return
        far = max((s for s in rows if s["km"] is not None), key=lambda s: s["km"], default=None)
        line = "%d station%s" % (len(rows), "" if len(rows) == 1 else "s")
        if far:
            line += " · farthest %s (%s)" % (WH.fmt_km(far["km"]), far["country"] or far["call"])
        app.text(8, 28, _fit(app, line, W - 16, 12), size=12, color=cp0.MID)
        calls = [s["call"] for s in rows]
        sel = calls.index(self.sel_call) if self.sel_call in calls else 0
        out = []
        for s in rows:
            right = "%d km %s" % (round(s["km"]), s["brg"]) if s["km"] is not None else ""
            if s["snr"] is not None:
                right += (" · " if right else "") + "%+d" % s["snr"]
            out.append(("%-8s %s" % (s["call"], s["country"][:12]), right))
        app.list(out, sel, y=46, row_h=18, size=13)
        app.hint("enter msgs · l/r band · ? help · esc")
