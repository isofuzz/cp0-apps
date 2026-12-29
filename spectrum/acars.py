"""sdr · aircraft datalink backend for the planes mode: ACARS, the short
text/data messages aircraft and ground stations exchange on VHF, heard two
ways: as plain ACARS (AM, 129-137 MHz, acarsdec) and carried inside VDL Mode 2
(136.6-137 MHz, dumpvdl2), which is where most US airline datalink went. No
screen of its own: Datalink runs one decoder and hands each message (a dict,
tagged src "acars" or "vdl2", with the aircraft's ICAO address when VDL2
gives it) to the planes mode, which joins it to the aircraft heard on ADS-B.

VDL2 part (dumpvdl2 2.7.0 + libacars 2.2.3, built on the device by
install-dumpvdl2.sh against the RTL-SDR Blog librtlsdr):

    dumpvdl2 --rtlsdr 0 --gain 40 --output decoded:json:file:path=- 136650000 ...

prints one JSON object per VDL2 frame; parse_vdl2() keeps those that carry an
ACARS message. Keys from dumpvdl2's fmtr-json.c / avlc.c and libacars'
acars.c. The device build fed dumpvdl2's own test recording
(test/vdl2_model_16b_1050kHz.wav, 2026-12-21) printed two frames like this
one (cut short); they carry X.25 data, not ACARS, so parse_vdl2() skips them:

  {"vdl2":{"app":{"name":"dumpvdl2","ver":"2.7.0"},"t":{"sec":1797905790,
   "usec":783012},"freq":136975000,"burst_len_octets":504,"hdr_bits_fixed":0,
   "octets_corrected_by_fec":0,"idx":0,"sig_level":-9.840635,
   "noise_level":1.799103,"freq_skew":-0.070474,"avlc":{"src":{"addr":"345678",
   "type":"Ground station","status":"On ground"},"dst":{"addr":"A23721",
   "type":"Aircraft"},"cr":"Command","frame_type":"I",...,"x25":{...}}}}

The "acars" object (libacars: reg, flight, label, blk_id, msg_num,
msg_num_seq, msg_text, ...) sits inside "avlc"; VDL2_SAMPLE has live ones.
Datalink.frames counts every frame, link traffic too, so a caller can tell
"nothing on the air" from "no text". US channels: 136.975 is the common
signalling channel everywhere; 136.650 and 136.700 (ARINC), 136.800 (SITA)
and 136.875 are the US secondaries (radioreference / sigidwiki lists; the
assignment is industry-run and changes).

ACARS part:

    acarsdec --output json:file:path=- -g 40 --rtlsdr 0 130.025 130.425 ...

acarsdec (github.com/f00b4r0/acarsdec, built on the device by
install-acarsdec.sh against the RTL-SDR Blog librtlsdr) listens to several
channels at once as long as they fit in about 2 MHz, and prints one JSON object
per message. The channel set is the US one; every frequency in it also
appears in the channel lists of acarsdec's own README (131.550 is the primary).

The JSON keys used here are the ones output.c writes (acarsdec 4.7):
timestamp, channel, freq, level, noise, error, mode, label, block_id, ack,
tail, flight, msgno, text, end, depa, dsta, eta, sublabel. Two lines the build
on the device printed (2026-12-21) when fed the recording that ships with
acarsdec (test.wav, as AM IQ through --iqfile), cut short here:

  {"station_id":"cardputer-zero","channel":0,"freq":131.550,"level":-11.1,
   "noise":-80.2,"error":0,"mode":"G","label":"H1","block_id":"3","ack":false,
   "tail":"F-GTAE","flight":"AF7728","msgno":"D65C","text":"#DFB00000/V206,...",
   "app":{"name":"acarsdec","ver":"4.7"}}
  {"station_id":"cardputer-zero","channel":0,"freq":131.550,"level":-20.5,
   "noise":-77.2,"error":0,"mode":"x","label":"_d","block_id":"A","ack":"5",
   "tail":"LN-DYY","app":{"name":"acarsdec","ver":"4.7"}}

On the air (same day, 2 x 150 s on the five US channels, gain 40 and 49.6,
small indoor dipole) acarsdec opened the dongle and ran but decoded NOTHING,
so reception of live traffic is still unproven here.

SAMPLE holds the README's own example line plus two shaped after its one-line
examples; VDL2_SAMPLE is real dumpvdl2 output (see there). FAKE feeds them
through the same parser, so the preview shows sample data, never a decode.
"""
import collections
import json
import os
import shutil
import subprocess
import threading
import time

import rtlsdr

GAIN = 40
MAX_MSGS = 300
TOOLS = {"acars": "acarsdec", "vdl2": "dumpvdl2"}
# Channels per decoder. VDL2: the US set fits one tuning (325 kHz).
FREQS = {
    "vdl2": (136.650, 136.700, 136.800, 136.875, 136.975),
    "acars": (130.025, 130.425, 130.450, 131.125, 131.550),
}

# What the two-character label means, for the common ones only.
LABELS = {
    "_d": "acknowledgement, no text",
    "Q0": "link test",
    "SQ": "ground station squitter",
    "SA": "media advisory (which links are up)",
    "H1": "message to or from the aircraft's computers",
    "5Z": "airline-defined message",
    "5U": "weather request",
    "A9": "atis report",
    "B9": "atis request",
    "QA": "out of the gate",
    "QB": "off the ground",
    "QC": "on the ground",
    "QD": "in at the gate",
}

# Line 1 is the JSON example from acarsdec's README, unchanged. Lines 2 and 3
# are built from the README's one-line examples (F-GSPN AF0650 "_d" and "H1").
SAMPLE = (
    '{"timestamp":1752154097.8392439,"station_id":"MY-STATION-ID","channel":2,"freq":131.825,'
    '"level":-34.6,"noise":-48.7,"error":3,"mode":"2","label":"H1","block_id":"9","ack":false,'
    '"tail":"N827NW","flight":"NW0183","msgno":"D52A","text":"239182200601010098079\\r\\n'
    'R39/A33039,1,1\\r\\n239N827NW183 071025132804821 4783-  205339-19-49297 29AB0510111800\\r\\n'
    ' 286 451 000303600030IH-LIRFKJFK","sublabel":"DF","assstat":"skipped",'
    '"app":{"name":"acarsdec","ver":"4.1"}}',
    '{"timestamp":1752154316.647,"channel":0,"freq":131.525,"level":-11.7,"noise":-59.1,"error":0,'
    '"mode":"2","label":"_d","block_id":"2","ack":false,"tail":"F-GSPN","flight":"AF0650",'
    '"msgno":"S90A"}',
    '{"timestamp":1752154346.087,"channel":0,"freq":131.525,"level":-13.9,"noise":-49.6,"error":0,'
    '"mode":"2","label":"H1","block_id":"2","ack":false,"tail":"F-GSPN","flight":"AF0650",'
    '"msgno":"D21A","text":"OP FUELPROBES  106110 94105 98 82 84 77 72 66 65 62 10 62 5"}',
)


# Three frames dumpvdl2 decoded on the device from the air (indoors,
# 2026-12-22 02:30 UTC, 136.650 MHz, indoor dipole): a CPDLC disconnect and a
# link test from a business jet, a position report (label 32) from a regional
# airliner. Aircraft registrations and flight ids are public broadcast data.
VDL2_SAMPLE = (
    '{"vdl2":{"app":{"name":"dumpvdl2","ver":"2.7.0"},"t":{"sec":1797906640,"usec":291398},"f'
    'req":136650000,"burst_len_octets":74,"hdr_bits_fixed":0,"octets_corrected_by_fec":1,"idx'
    '":0,"sig_level":-27.412607,"noise_level":-44.774208,"freq_skew":-1.790726,"avlc":{"src":'
    '{"addr":"A1A9BC","type":"Aircraft","status":"Airborne"},"dst":{"addr":"11103A","type":"G'
    'round station"},"cr":"Command","frame_type":"I","rseq":4,"sseq":4,"poll":false,"acars":{'
    '"err":false,"crc_ok":true,"more":false,"reassembly":"skipped","reg":".N206QS","mode":"2"'
    ',"label":"H1","blk_id":"7","ack":"!","flight":"GS0001","msg_num":"M99","msg_num_seq":"A"'
    ',"sublabel":"M1","mfi":"BA","msg_text":"USADCXA.DR1.N206QSF8F2","arinc622":{"msg_type":"'
    'fans1a_cpdlc_disconnect_request","crc_ok":true,"gs_addr":"USADCXA","air_addr":".N206QS",'
    '"cpdlc":{"err":false}}}}}}',
    '{"vdl2":{"app":{"name":"dumpvdl2","ver":"2.7.0"},"t":{"sec":1797906642,"usec":119094},"f'
    'req":136650000,"burst_len_octets":44,"hdr_bits_fixed":0,"octets_corrected_by_fec":1,"idx'
    '":0,"sig_level":-27.040537,"noise_level":-45.099213,"freq_skew":-1.907893,"avlc":{"src":'
    '{"addr":"A1A9BC","type":"Aircraft","status":"Airborne"},"dst":{"addr":"11500A","type":"G'
    'round station"},"cr":"Command","frame_type":"I","rseq":0,"sseq":0,"poll":false,"acars":{'
    '"err":false,"crc_ok":true,"more":false,"reassembly":"skipped","reg":".N206QS","mode":"2"'
    ',"label":"Q0","blk_id":"8","ack":"!","flight":"GS0001","msg_num":"S01","msg_num_seq":"A"'
    ',"msg_text":""}}}}',
    '{"vdl2":{"app":{"name":"dumpvdl2","ver":"2.7.0"},"t":{"sec":1797906739,"usec":29661},"fr'
    'eq":136650000,"burst_len_octets":133,"hdr_bits_fixed":0,"octets_corrected_by_fec":1,"idx'
    '":0,"sig_level":-25.735344,"noise_level":-44.414551,"freq_skew":1.466541,"avlc":{"src":{'
    '"addr":"A675A9","type":"Aircraft","status":"Airborne"},"dst":{"addr":"11500A","type":"Gr'
    'ound station"},"cr":"Command","frame_type":"I","rseq":2,"sseq":2,"poll":false,"acars":{"'
    'err":false,"crc_ok":true,"more":false,"reassembly":"skipped","reg":".N515SY","mode":"2",'
    '"label":"32","blk_id":"6","ack":"!","flight":"OO6212","msg_num":"M21","msg_num_seq":"A",'
    '"msg_text":"P,E,2026-12-22 02:32:17,5790,63025,N 34.239 W 116.915,22981,277,051,-32,345,'
    '388,642,0248,"}}}}',
)


def _find(o, key):
    """The first dict under `key` anywhere in a parsed JSON tree, or None."""
    if isinstance(o, dict):
        if isinstance(o.get(key), dict):
            return o[key]
        o = list(o.values())
    if isinstance(o, list):
        for v in o:
            r = _find(v, key)
            if r is not None:
                return r
    return None


def parse_vdl2(o):
    """One parsed dumpvdl2 JSON object -> message dict, or None when the frame
    carries no ACARS message (most VDL2 frames are link management)."""
    v = o.get("vdl2")
    a = _find(v, "acars")
    if a is None or "label" not in a:
        return None
    avlc = v.get("avlc") if isinstance(v.get("avlc"), dict) else {}
    src, dst = avlc.get("src") or {}, avlc.get("dst") or {}
    plane = src if src.get("type") == "Aircraft" else dst if dst.get("type") == "Aircraft" else {}
    t = v.get("t") if isinstance(v.get("t"), dict) else {}
    try:
        ts = float(t["sec"]) + float(t.get("usec", 0)) / 1e6
    except (KeyError, TypeError, ValueError):
        ts = None
    try:
        mhz = int(v.get("freq")) / 1e6
    except (TypeError, ValueError):
        mhz = None
    bid = str(a.get("blk_id") or "")
    text = str(a.get("msg_text") or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    return {
        "src": "vdl2",
        "t": ts,
        "flight": str(a.get("flight") or "").strip(),
        "tail": str(a.get("reg") or "").strip().lstrip("."),
        "icao": str(plane.get("addr") or ""),
        "label": str(a.get("label") or ""),
        "text": text,
        "freq": mhz,
        "level": v.get("sig_level"),
        "errors": v.get("octets_corrected_by_fec"),
        "msgno": str(a.get("msg_num") or "") + str(a.get("msg_num_seq") or ""),
        "block": bid,
        # VDL2 says who sent the frame; that beats guessing from the block id
        "down": src.get("type") == "Aircraft" if src.get("type") else None,
        "depa": "", "dsta": "", "eta": "",
    }


def parse_line(line):
    """One acarsdec or dumpvdl2 JSON line -> message dict, or None."""
    try:
        o = json.loads(line)
    except (ValueError, TypeError):
        return None
    if isinstance(o, dict) and isinstance(o.get("vdl2"), dict):
        return parse_vdl2(o)
    if not isinstance(o, dict) or "label" not in o:
        return None
    bid = str(o.get("block_id") or "")
    text = str(o.get("text") or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    try:
        t = float(o.get("timestamp"))
    except (TypeError, ValueError):
        t = None
    return {
        "src": "acars",
        "t": t,
        "icao": "",
        "flight": str(o.get("flight") or "").strip(),
        "tail": str(o.get("tail") or "").strip().lstrip("."),
        "label": str(o.get("label") or ""),
        "text": text,
        "freq": o.get("freq"),
        "level": o.get("level"),
        "errors": o.get("error"),
        "msgno": str(o.get("msgno") or ""),
        "block": bid,
        # ACARS block ids: digits come down from the aircraft, letters go up to it
        "down": bid[:1].isdigit() if bid else None,
        "depa": str(o.get("depa") or ""),
        "dsta": str(o.get("dsta") or ""),
        "eta": str(o.get("eta") or ""),
    }


def have_tool(decoder="vdl2"):
    exe = TOOLS[decoder]
    return bool(shutil.which(exe) or os.path.exists("/usr/local/bin/" + exe))


def command(decoder, freqs=None):
    """The decoder's command line for these channels (MHz)."""
    freqs = freqs or FREQS[decoder]
    if decoder == "vdl2":
        return (["dumpvdl2", "--rtlsdr", "0", "--gain", str(GAIN),
                 "--output", "decoded:json:file:path=-"]
                + ["%d" % round(f * 1e6) for f in freqs])
    return (["acarsdec", "--output", "json:file:path=-", "-g", str(GAIN), "--rtlsdr", "0"]
            + ["%.3f" % f for f in freqs])


class Datalink:
    """One decoder (vdl2 or acars) on the dongle, its messages collected.

        dl = Datalink(); dl.on_msg = fn    # fn(msg) per decoded message
        dl.start("vdl2"); ...; dl.stop()
        dl.msgs (newest first), dl.frames (JSON lines this run), dl.error

    FAKE: start() feeds SAMPLE and VDL2_SAMPLE once, spawns nothing."""

    def __init__(self):
        self.decoder = "vdl2"
        self.msgs = []
        self.frames = 0
        self.error = None
        self.on_msg = None
        self._lock = threading.Lock()
        self._proc = None
        self._faked = False
        self._errtail = collections.deque(maxlen=20)

    def start(self, decoder="vdl2"):
        self.stop()
        self.decoder, self.error, self.frames = decoder, None, 0
        self._errtail.clear()
        if rtlsdr.FAKE:
            if not self._faked:
                self._faked = True
                lines = list(SAMPLE) + list(VDL2_SAMPLE)
                for i, line in enumerate(lines):
                    self._ingest(line, now=time.time() - 95 * (len(lines) - i))
            return
        if not have_tool(decoder):
            self.error = "missing"
            return
        try:
            # rtlsdr.spawn() waits out the settle gap only for tools in HOLDERS;
            # wait here too in case this decoder is not listed there yet, and
            # mark the process so rtlsdr.kill() notes when it let go.
            wait = getattr(rtlsdr, "_last_close", 0.0) + rtlsdr.SETTLE - time.time()
            if wait > 0:
                time.sleep(min(wait, rtlsdr.SETTLE))
            p = rtlsdr.spawn(command(decoder), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, errors="replace")
            p._holds_dongle = True
            self._proc = p
            threading.Thread(target=self._read, args=(p,), daemon=True).start()
            threading.Thread(target=self._read_err, args=(p,), daemon=True).start()
        except Exception:  # noqa: BLE001
            self._proc = None
            self.error = "stopped"

    def stop(self):
        p, self._proc = self._proc, None
        rtlsdr.kill(p)

    def running(self):
        return self._proc is not None and self._proc.poll() is None

    def poll(self):
        """Notice a decoder that died; sets error (busy / absent / ... / stopped)."""
        p = self._proc
        if p is not None and self.error is None and p.poll() is not None:
            self.error = rtlsdr.classify_error("".join(self._errtail)) or "stopped"
        return self.error

    def _read(self, p):
        try:
            for line in p.stdout:
                if p is not self._proc:
                    return
                self._ingest(line)
        except (OSError, ValueError):
            pass

    def _read_err(self, p):
        try:
            for line in p.stderr:
                self._errtail.append(line)
        except (OSError, ValueError):
            pass

    def _ingest(self, line, now=None):
        if line.startswith("{"):
            self.frames += 1
        m = parse_line(line)
        if m is None:
            return
        if now is not None or m["t"] is None:
            m["t"] = time.time() if now is None else now
        with self._lock:
            self.msgs.insert(0, m)
            del self.msgs[MAX_MSGS:]
        if self.on_msg:
            try:
                self.on_msg(m)
            except Exception:  # noqa: BLE001
                pass
