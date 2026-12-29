"""FM audio QA that doesn't need anyone listening. Scans the FM band, captures
the demodulated audio of the strongest and a weak frequency, and classifies each
as real audio (structured spectrum) or noise (flat spectrum). Also smoke-tests the pw-cat and
aplay sinks the app can use. Run on the device: python3 qa_fm.py"""
import subprocess
import numpy as np

try:                    # the SDK picks the ALSA card by name; card numbers move
    from rtlsdr import alsa_out
except ImportError:
    def alsa_out():
        return "default"

SR = 32000


def scan():
    subprocess.run(["rtl_power", "-f", "88M:108M:100k", "-g", "20", "-i", "1", "-e", "8",
                    "/tmp/qa_scan.csv"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=22)
    peaks = []
    for line in open("/tmp/qa_scan.csv"):
        p = [x.strip() for x in line.split(",")]
        if len(p) < 7:
            continue
        lo, step = float(p[2]), float(p[4])
        for i, v in enumerate(p[6:]):
            try:
                peaks.append((float(v), lo + i * step))
            except ValueError:
                pass
    peaks.sort(reverse=True)
    seen, top = [], []
    for db, f in peaks:
        if any(abs(f - g) < 150000 for g in seen):
            continue
        seen.append(f)
        top.append((f, db))
        if len(top) >= 8:
            break
    return top


def capture(hz, secs=3):
    with open("/tmp/qa_aud.raw", "wb") as f:
        try:
            subprocess.run(["rtl_fm", "-M", "wbfm", "-f", str(int(hz)), "-s", "170000",
                            "-r", str(SR), "-E", "deemp", "-"], stdout=f,
                           stderr=subprocess.DEVNULL, timeout=secs + 1)
        except subprocess.TimeoutExpired:
            pass
    return np.fromfile("/tmp/qa_aud.raw", dtype=np.int16).astype(np.float64)


def analyze(a):
    if len(a) < 4096:
        return None
    rms = float(np.sqrt(np.mean(a ** 2)))
    x = a - np.mean(a)
    n = min(len(x), 32768)
    w = x[:n] * np.hanning(n)
    sp = np.abs(np.fft.rfft(w)) ** 2 + 1e-9
    flat = float(np.exp(np.mean(np.log(sp))) / np.mean(sp))
    freqs = np.fft.rfftfreq(n, 1.0 / SR)
    band = (freqs >= 300) & (freqs <= 3400)
    vfrac = float(np.sum(sp[band]) / np.sum(sp))
    return rms, flat, vfrac


def verdict(r):
    if r is None:
        return "NO SAMPLES (rtl_fm produced nothing: device busy or dead)"
    rms, flat, vfrac = r
    if rms < 50:
        return "SILENCE (rms~0)"
    if flat < 0.55:
        return "REAL AUDIO (structured spectrum: a station is locked)"
    return "NOISE (flat spectrum: no station or too weak)"


def sink_test(name, cmd):
    """Pipe 1s of a rtl_fm capture into a sink; report if it ran without dying."""
    try:
        fm = subprocess.Popen(["rtl_fm", "-M", "wbfm", "-f", str(int(STRONG)), "-s", "170000",
                               "-r", str(SR), "-E", "deemp", "-"], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL)
        pl = subprocess.Popen(cmd, stdin=fm.stdout, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE)
        fm.stdout.close()
        import time
        time.sleep(2.0)
        alive = (pl.poll() is None and fm.poll() is None)
        pl.kill(); fm.kill()
        err = (pl.stderr.read() or b"").decode(errors="ignore")[:120] if pl.stderr else ""
        print("  sink %-6s: %s%s" % (name, "OK (alive 2s)" if alive else "DIED",
                                     ("  err=" + err.strip()) if err.strip() else ""))
    except Exception as e:  # noqa: BLE001
        print("  sink %-6s: FAIL %s" % (name, e))


top = scan()
print("stations:", ", ".join("%.1f(%.0f)" % (f / 1e6, db) for f, db in top))
STRONG = top[0][0]
for label, (f, db) in (("STRONGEST", top[0]), ("WEAKEST-of-top", top[-1])):
    r = analyze(capture(f))
    if r:
        print("%-15s %.1f MHz %4.0fdB -> rms=%6.0f flat=%.3f voice=%.2f  => %s"
              % (label, f / 1e6, db, r[0], r[1], r[2], verdict(r)))
    else:
        print("%-15s %.1f MHz -> %s" % (label, f / 1e6, verdict(r)))
print("sink smoke-test (strongest station):")
sink_test("pw-cat", ["pw-cat", "--playback", "--raw", "--format", "s16", "--rate", str(SR), "--channels", "1", "-"])
sink_test("aplay", ["aplay", "-q", "-r", str(SR), "-f", "S16_LE", "-c", "1", "-D", alsa_out(), "-"])
