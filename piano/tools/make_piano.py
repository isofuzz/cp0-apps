#!/usr/bin/env python3
"""Build piano's compact multisample from the Salamander Grand Piano V3 by
Alexander Holm (CC-BY, a sampled Yamaha C5). Salamander has A, C, D# and F# in
every octave (every 3 semitones), so one medium-velocity layer per pitch gives
an even multisample across the whole keyboard.

    python3 tools/make_piano.py              # downloads ~78 MB, writes assets/piano/<midi>.wav

Each note is converted to 48 kHz mono, trimmed to the onset, capped at a few
seconds with the silent tail cut and a short fade, and peak-normalized to
-3 dBFS 16-bit PCM. Needs numpy and ffmpeg (no scipy).
"""
import os, re, subprocess, sys, tarfile, urllib.request, wave
import numpy as np

URL = "https://archive.org/download/SalamanderGrandPianoV3/SalamanderGrandPianoV3_OggVorbis.tar.bz2"
SR = 48000
TARGET_V = 11            # velocity layer 1..16; ~11 = a solid mezzo-forte
MAX_S = 3.6              # cap each note
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "assets", "piano")
CACHE = os.path.join("/tmp", "salamander-dl")
TARBALL = os.path.join(CACHE, "sal.tar.bz2")

PITCH = {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5, "F#": 6, "G": 7, "G#": 8, "A": 9, "A#": 10, "B": 11}

def midi_of(name):                       # "D#3" -> 51, "A0" -> 21  (C4 = 60)
    m = re.match(r"^([A-G]#?)(-?\d+)$", name)
    if not m:
        return None
    return 12 * (int(m.group(2)) + 1) + PITCH[m.group(1)]

def ensure_tarball():
    os.makedirs(CACHE, exist_ok=True)
    if not os.path.exists(TARBALL) or os.path.getsize(TARBALL) < 1_000_000:
        print("downloading Salamander OggVorbis set (~78 MB)...")
        urllib.request.urlretrieve(URL, TARBALL)
    return TARBALL

def decode(blob):
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-ac", "1", "-ar", str(SR), "-f", "f32le", "pipe:1"],
                       input=blob, capture_output=True, check=True)
    return np.frombuffer(p.stdout, dtype="<f4").astype(np.float64)

def process(x):
    pk = np.max(np.abs(x)) or 1.0
    on = int(np.argmax(np.abs(x) > pk * 0.02))
    on = max(0, on - int(0.001 * SR))
    x = x[on:]
    x = x[: int(MAX_S * SR)]
    env = np.convolve(np.abs(x), np.ones(480) / 480, mode="same")
    above = np.nonzero(env > pk * 0.0025)[0]       # drop tail below ~-52 dB
    if len(above):
        x = x[: min(len(x), above[-1] + 480)]
    fade = min(len(x) // 3, int(0.08 * SR))
    if fade > 0:
        x[-fade:] *= np.linspace(1, 0, fade) ** 1.5
    x = x / (np.max(np.abs(x)) or 1.0) * 0.707      # -3 dBFS
    return (np.clip(x, -1, 1) * 32767).astype("<i2")

def main():
    ensure_tarball()
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        if f.endswith(".wav"):
            os.remove(os.path.join(OUT, f))
    tf = tarfile.open(TARBALL, "r:bz2")
    # index: pitch -> {velocity layer -> member}
    want = {}
    for m in tf.getmembers():
        b = os.path.basename(m.name)
        mm = re.match(r"^([A-G]#?-?\d+)v(\d+)\.ogg$", b)
        if not mm:
            continue
        midi = midi_of(mm.group(1))
        if midi is None:
            continue
        want.setdefault(midi, {})[int(mm.group(2))] = m
    total = 0
    for midi in sorted(want):
        layers = want[midi]
        v = min(layers, key=lambda k: abs(k - TARGET_V))     # nearest available layer
        pcm = process(decode(tf.extractfile(layers[v]).read()))
        path = os.path.join(OUT, f"{midi}.wav")
        with wave.open(path, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
            w.writeframes(pcm.tobytes())
        sz = os.path.getsize(path); total += sz
        print(f"  midi {midi:3d}  v{v:<2d}  {len(pcm)/SR:4.2f}s  {sz//1024:4d} KiB")
    tf.close()
    print(f"{len(want)} zones, total {total/1024/1024:.1f} MiB -> {OUT}")

if __name__ == "__main__":
    sys.exit(main())
