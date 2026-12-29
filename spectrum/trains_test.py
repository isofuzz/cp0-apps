"""Self test for sdr/trains.py: encode EOT/HOT frames, turn them into the I/Q
rtl_fm -M raw would hand over (1200/1800 Hz FSK on narrow FM, noise, a tuning
error), stream it through trains.Decoder in odd-sized chunks, and check that
exactly the frames sent come out. No hardware, no audio.

    python3 trains_test.py                 # all checks
    python3 trains_test.py rec.wav         # also decode an FM-audio recording
                                           # (8/16-bit mono WAV, e.g. PyEOT's demo3eot.wav)
    python3 trains_test.py rec.iq          # or rtl_fm -M raw -s 12500 I/Q

The BCH oracle below is written independently of trains.py (plain long
division over bit strings, PyEOT's construction: reversed data block,
remainder, XOR key), so a shared mistake cannot hide.
"""
import os
import sys
import wave

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("CP0_HEADLESS", "1")
import trains as T  # noqa: E402


# ---------------------------------------------------------------- encoder
def _rem(bits, gen):
    """Remainder of bits * x^(len(gen)-1) divided by gen, as a bit string."""
    r = len(gen) - 1
    w = [int(b) for b in bits] + [0] * r
    g = [int(b) for b in gen]
    for i in range(len(bits)):
        if w[i]:
            for j in range(len(g)):
                w[i + j] ^= g[j]
    return "".join(map(str, w[-r:]))


def _xor(a, b):
    return "".join("1" if x != y else "0" for x, y in zip(a, b))


def _lsb(v, n):
    return format(v, "0%db" % n)[::-1]


def encode_eot(unit, psi, moving=1, marker=1, batt="11", mtype="000", charge=0, chain="11",
               valve=1, confirm=0, turbine=1, mkr_batt=0):
    """data (45) + check (18) bits, field order from PyEOT's eot_decoder.py."""
    d = (chain + batt[::-1] + mtype + _lsb(unit, 17) + _lsb(psi, 7) + _lsb(charge, 7)
         + "0" + str(valve) + str(confirm) + str(turbine) + str(moving) + str(mkr_batt) + str(marker))
    assert len(d) == 45
    return d + _xor(_rem(d[::-1], T.EOT_GEN), T.EOT_KEY)


def encode_hot(unit, cmd=0x55, chain="11", mtype="000"):
    """data (30) + check (33) bits, field order from eot-tools' HOTParser."""
    d = chain + mtype + _lsb(unit, 17) + _lsb(cmd, 8)
    return d + _rem(d[::-1], T.HOT_GEN)


def eot_burst(frame):
    """What the rear unit keys up with: 69 bits of 1010 preamble, the 11-bit
    frame sync, the frame and a dummy bit, all sent twice (eot-tools' encoder)."""
    one = "01" * 34 + "0" + "11100010010" + frame + "1"
    return one + one


def hot_burst(frame):
    """Locomotive: a long 0101 preamble, the 24-bit sync once, then the frame
    (+ parity bit) three times (eot-tools' encoder and its captured samples)."""
    return "01" * 228 + T.HOT_SYNC + (frame + "0") * 3


# ---------------------------------------------------------------- synthesizer
def fsk_iq(bits, rate=T.RATE, dev=2500.0, offset=0.0, snr_db=25.0, lead_s=0.5, tail_s=0.5, seed=1):
    """s16 interleaved I/Q bytes of `bits` as FSK on narrow FM, between noise."""
    rng = np.random.default_rng(seed)
    sps = rate / T.BAUD
    n = int(round(len(bits) * sps))
    tone = np.where(np.array([bits[min(int(i / sps), len(bits) - 1)] for i in range(n)]) == "1",
                    T.MARK, T.SPACE)
    msg = np.sin(2 * np.pi * np.cumsum(tone) / rate)
    f = offset + dev * msg
    sig = np.exp(2j * np.pi * np.cumsum(f) / rate)
    lead, tail = np.zeros(int(lead_s * rate)), np.zeros(int(tail_s * rate))
    x = np.concatenate((lead, sig, tail)).astype(np.complex128)
    noise = (rng.standard_normal(len(x)) + 1j * rng.standard_normal(len(x))) / np.sqrt(2)
    x = x + noise * 10 ** (-snr_db / 20)
    x *= 3000
    out = np.empty(2 * len(x), "<i2")
    out[0::2] = np.clip(x.real, -32767, 32767)
    out[1::2] = np.clip(x.imag, -32767, 32767)
    return out.tobytes()


def run(dec, data, seed=0):
    """Feed bytes in random chunk sizes (rtl_fm's reads are not frame aligned)."""
    rng = np.random.default_rng(seed)
    out, i = [], 0
    while i < len(data):
        k = int(rng.integers(1, 9000))
        out += dec.feed_iq(data[i:i + k])
        i += k
    return out


# ---------------------------------------------------------------- checks
def check(name, ok):
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        check.failed += 1


check.failed = 0


def main():
    # 1. parser: encoder -> parse_bits round trip, fields as encoded
    f = encode_eot(43210, 73, moving=0, marker=1, charge=23)
    got = T.parse_bits(T.EOT_SYNC + f)
    check("eot round trip", len(got) == 1 and got[0][1]["unit"] == 43210 and got[0][1]["psi"] == 73
          and not got[0][1]["moving"] and got[0][1]["marker"] and got[0][1]["batt"] == "ok")
    h = encode_hot(54321, 0xAA)
    got = T.parse_bits(T.HOT_SYNC + h, "hot")
    check("hot round trip", len(got) == 1 and got[0][1]["unit"] == 54321
          and got[0][1]["cmd"] == "emergency")

    # 2. real bits. EOT: two frames received on the device on 2026-12-21
    # (rtl_fm -M raw at 12.5 kHz, this demodulator), with the 30 bits before
    # the sync: the local units' '00011001 101010' lead-in, not a plain preamble.
    real = (("010101010101010100011001101010" + "11100010010"
             "111100000011011101011010101010100000000111101011011001010001000", 46552, 85),
            ("010101010101010100011001101010" + "11100010010"
             "111100010100110011100001010110100000000111101010100110011001010", 69221, 90))
    for raw, unit, psi in real:
        got = T.parse_bits(raw)
        check("real eot frame: unit %d, %d psi" % (unit, psi),
              [(g["unit"], g["psi"]) for _i, g in got] == [(unit, psi)])
    # HOT: raw frames listed in eot-tools v2/parser.py (richyliu), first rows of
    # its test(); they start one preamble bit before the sync.
    hot_raw = ("1100011110001000100101001110001100101001011111010101010110000100101010001101101"
               "0010110100110001100101001011111010101010110000100101010001101101001011010000",
               "1100011110001000100101001110001001001100101101010101010011111011010101110001111"
               "0100111010110001001001100101101010101010011111011010101110001111010011101011")
    for i, raw in enumerate(hot_raw):
        got = T.parse_bits(raw, "hot")
        check("eot-tools hot sample %d passes bch (unit %s, %s)" % (
            i, got and got[0][1]["unit"], got and got[0][1]["cmd"]), len(got) == 1)
    # EOTDecode's README prints unit 39351, 87 psig, motion 1, marker 1,
    # turbine 1, battery OK, charge 0% (bits not published): re-encode those
    # fields and make sure they read back the same through the parser.
    f = encode_eot(39351, 87, moving=1, marker=1, turbine=1, batt="11", charge=0)
    got = T.parse_bits(T.EOT_SYNC + f)[0][1]
    check("eotdecode readme fields", (got["unit"], got["psi"], got["moving"], got["marker"],
                                       got["batt"], dict(got["raw"])["turbine"])
          == (39351, 87, True, True, "ok", "1"))

    # 3. garbage: any flipped bit (one or two) is rejected, never passed on
    f = encode_eot(12345, 88)
    passed = 0
    for p in range(63):
        b = f[:p] + ("1" if f[p] == "0" else "0") + f[p + 1:]
        passed += bool(T.parse_bits(T.EOT_SYNC + b))
        for q in range(p + 1, 63):
            c = b[:q] + ("1" if b[q] == "0" else "0") + b[q + 1:]
            passed += bool(T.parse_bits(T.EOT_SYNC + c))
    check("all 2016 one- and two-bit errors rejected", passed == 0)
    rng = np.random.default_rng(7)
    rand = "".join(rng.choice(["0", "1"], 2_000_000))
    check("2M random bits: no frames", not T.parse_bits(rand) and not T.parse_bits(rand, "hot"))

    # 4. demodulator end to end on synthetic I/Q
    sent = [encode_eot(23456, 90, moving=1), encode_eot(23456, 89, moving=0),
            encode_eot(70001, 0, moving=0, marker=0, batt="10")]
    bits = ("".join("0" * 300 + eot_burst(fr) for fr in sent[:2])
            + "0" * 300 + "01" * 30 + "00011001101010" + "11100010010" + sent[2] + "1")
    for snr, off in ((30, 0), (15, 400), (10, -600)):
        dec = T.Decoder()
        out = run(dec, fsk_iq(bits, snr_db=snr, offset=off, seed=snr))
        units = [(o["unit"], o["psi"]) for o in out]
        check("synthetic eot, snr %d dB, %+d Hz off: %s" % (snr, off, units),
              units == [(23456, 90), (23456, 89), (70001, 0)])
        check("  level reported (%s dB)" % [o["db"] for o in out],
              all(o["db"] is not None and o["db"] > 3 for o in out))
    dec = T.Decoder(link="hot")
    out = run(dec, fsk_iq(hot_burst(encode_hot(54321, 0x55)), snr_db=20, seed=3))
    check("synthetic hot: %s" % [(o["unit"], o["cmd"]) for o in out],
          [(o["unit"], o["cmd"]) for o in out] == [(54321, "status request")])
    dec = T.Decoder(link="hot")
    check("eot burst on the hot decoder: nothing",
          not run(dec, fsk_iq(eot_burst(encode_eot(1, 2)), seed=4)))

    # 5. noise only: ten minutes of it, nothing decodes
    rng = np.random.default_rng(11)
    dec = T.Decoder()
    bad = 0
    for _ in range(600):
        x = (rng.standard_normal(2 * T.RATE) * 3000).astype("<i2").tobytes()
        bad += len(dec.feed_iq(x))
    check("10 min of noise: %d frames" % bad, bad == 0)

    # 6. SAMPLE (the preview data) is valid and what it claims
    ok = True
    for _ago, _db, link, b in T.SAMPLE:
        ok &= len(T.parse_bits(T._LINK[link][0] + b, link)) == 1
    check("SAMPLE frames all valid", ok)

    for path in sys.argv[1:]:
        decode_iq(path) if path.endswith(".iq") else decode_wav(path)
    print("FAILED %d" % check.failed if check.failed else "all passed")
    return 1 if check.failed else 0


def decode_iq(path):
    """Decode an rtl_fm -M raw -s 12500 recording (s16 I/Q) at 457.9375 MHz."""
    with open(path, "rb") as f:
        raw = f.read()
    dec = T.Decoder()
    out = []
    for i in range(0, len(raw), 12500):
        out += dec.feed_iq(raw[i:i + 12500])
    print("%s: %d frames, %d units, %.0f s" % (os.path.basename(path), len(out),
          len({o["unit"] for o in out}), len(raw) / 4 / T.RATE))
    for o in out:
        print("   t=%5.1fs %s dB unit %d %d psi" % (o["t"], o["db"], o["unit"], o["psi"]))


def decode_wav(path):
    """Decode an FM-audio recording through the same demodulator."""
    with wave.open(path) as w:
        rate, width, ch = w.getframerate(), w.getsampwidth(), w.getnchannels()
        raw = w.readframes(w.getnframes())
    a = np.frombuffer(raw, np.uint8 if width == 1 else "<i2").astype(np.float32)
    if width == 1:
        a -= 128
    a = a[::ch]
    for link in ("eot", "hot"):
        dec = T.Decoder(rate, link)
        out = []
        for i in range(0, len(a), rate // 4):
            out += dec.feed_audio(a[i:i + rate // 4])
        print("%s: %s frames %s" % (os.path.basename(path), link, len(out)))
        for o in out:
            print("   t=%.2fs unit %d %s" % (
                o["t"], o["unit"], "%d psi" % o["psi"] if link == "eot" else o["cmd"]))


if __name__ == "__main__":
    sys.exit(main())
