"""voice.py: the agent app's ears and mouth in talk mode.

- Api: the voice front's handheld API (VOICE_URL, docs in the voice repo:
  docs/cardputer.md), used for speech only: takes into text (/transcribe)
  and pi's answers into speech (/speak), on the host the user picked
  (voiceapi.SPEECH, from the config's [voice] hosts). The token is read from
  ~/.config/voice/token inside this process for each request; it never goes
  into argv, logs or the screen. /wake is only called when the user asks
  gemma something while the PC sleeps.
- Audio comes as Ogg Opus (~8 kB a sentence instead of ~70-110 kB of WAV,
  which took 0.2-0.8 s over the Zero's Wi-Fi): decoded in-process with
  libopusfile (ctypes, ~55 ms per second of speech on the CM0, chunk by chunk
  so the first sound waits only for the first chunk). No libopusfile: wav16.
  (ffmpeg per sentence costs ~0.9 s to start; PyAV ~3 s and 60 MB to import.)
- Player: gapless raw PCM into one pw-cat (48 kHz for opus: the graph's own
  rate, no resampling). Fed from a queue, so feeding never blocks the reader
  or the UI.

AGENT_MUTE=1 plays everything into `aplay -D null` (silent tests on the
device). Headless previews fake the API (see FAKE in main.py).
"""
import base64
import io
import json
import os
import queue
import re
import socket
import subprocess
import threading
import time
import wave

import cp0
import cp0providers
import voiceapi

TOKEN_FILE = voiceapi.TOKEN_FILE
MUTE = os.environ.get("AGENT_MUTE") == "1"
TIMEOUT = (3, 60)                    # connect, read (a cold fallback turn takes seconds)

# VOICE_WAKE=no in ~/.config/cp0/settings (or CP0_VOICE_WAKE=no for a test):
# every request says X-Voice-Wake: no, so nothing wakes a sleeping speech host
# (whatever is up answers). Default: talking may wake it.
NO_WAKE = (cp0.setting("VOICE_WAKE", "yes") or "yes").strip().lower() in ("no", "0", "off", "false")
# VOICE_PUSH=no (or CP0_VOICE_PUSH=no): X-Voice-Push: no, so a job result nobody
# picks up never goes to the phone (tests). Default: unclaimed results push.
NO_PUSH = (cp0.setting("VOICE_PUSH", "yes") or "yes").strip().lower() in ("no", "0", "off", "false")

ADDRESSED = re.compile(r"^\W*(hey |ok |okay )?(pi|agent|device)\b[,:]?\s*", re.I)   # "pi, ..." is dropped


class _Opus:
    """libopusfile through ctypes: Ogg Opus bytes -> 48 kHz s16 PCM chunks."""

    def __init__(self):
        import ctypes
        self.c = ctypes
        of = ctypes.CDLL("libopusfile.so.0")
        of.op_open_memory.restype = ctypes.c_void_p
        of.op_open_memory.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int)]
        of.op_read.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_int, ctypes.c_void_p]
        of.op_free.argtypes = [ctypes.c_void_p]
        of.op_channel_count.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.of = of

    def chunks(self, data):
        """Yields (channels, pcm bytes), about 120 ms at a time."""
        c, of = self.c, self.of
        err = c.c_int()
        h = of.op_open_memory(data, len(data), c.byref(err))
        if not h:
            return
        try:
            ch = of.op_channel_count(h, -1)
            buf = (c.c_int16 * 11520)()
            while True:
                n = of.op_read(h, buf, 11520, None)
                if n <= 0:
                    break
                yield ch, bytes(memoryview(buf).cast("B")[:n * ch * 2])
        finally:
            of.op_free(h)


try:
    OPUS = _Opus()
except Exception:  # noqa: BLE001  (no libopusfile: ask for wav16)
    OPUS = None
AUDIO = (cp0.setting("VOICE_AUDIO", "") or ("opus" if OPUS else "wav16")).lower()
if AUDIO == "opus" and not OPUS:
    AUDIO = "wav16"
OUT_RATE = {"opus": 48000, "wav16": 16000}.get(AUDIO, 24000)   # what the player starts at


def now_iso():
    """Local time with its UTC offset, e.g. 2026-12-22T23:41:07-05:00."""
    import datetime
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


_HERE = {"fix": None, "t": 0.0, "busy": False}


def _gpsd_fix(timeout=2.0):
    """(lat, lon, acc_m or None) from gpsd on :2947 if it has a fix now, else None.
    One short WATCH, then the socket closes: nothing keeps the GPS busy."""
    try:
        s = socket.create_connection(("127.0.0.1", 2947), timeout=0.5)
    except OSError:
        return None
    end = time.time() + timeout
    buf = b""
    try:
        s.settimeout(0.5)
        s.sendall(b'?WATCH={"enable":true,"json":true};\n')
        while time.time() < end:
            try:
                chunk = s.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                ln, buf = buf.split(b"\n", 1)
                try:
                    e = json.loads(ln)
                except ValueError:
                    continue
                if e.get("class") == "TPV" and (e.get("mode") or 0) >= 2 and e.get("lat") is not None:
                    acc = e.get("eph") or max(e.get("epx") or 0, e.get("epy") or 0) or None
                    return float(e["lat"]), float(e["lon"]), acc
    except OSError:
        return None
    finally:
        s.close()
    return None


def here():
    """Where the device is: a GPS fix through gpsd (checked in the background,
    at most once a minute), else the LOCATION setting (cp0.location()), else
    None. Never blocks. (lat, lon, acc_m or None, "gps"|"setting")."""
    now = time.time()
    if now - _HERE["t"] > 60 and not _HERE["busy"]:
        _HERE["busy"] = True

        def look():
            try:
                f = _gpsd_fix()
                _HERE["fix"] = (f + ("gps",)) if f else None
            finally:
                _HERE["t"], _HERE["busy"] = time.time(), False
        threading.Thread(target=look, daemon=True).start()
    if _HERE["fix"] and now - _HERE["t"] < 300:
        return _HERE["fix"]
    loc = cp0.location()
    return (loc["lat"], loc["lon"], None, "setting") if loc else None


def _token():
    try:
        with open(TOKEN_FILE) as f:
            return f.read().strip() or None
    except OSError:
        return None


class Api:
    def __init__(self, fake=False):
        self.fake = fake
        self.base = voiceapi.base_url()
        self.fast = None             # the fast speech host up? None = don't know yet
        self.err = None
        self.down_until = 0.0        # unreachable: talk goes straight to pi until then
        self.no_wake_until = 0.0     # the front said cooldown (e.g. in a game): no /wake until then
        self.primary = None          # ping: {"stt","llm","tts": "model@host"} that would answer now
        self.stt_engine = None
        self._s = None
        self._warming = False

    def usable(self):
        return self.fake or bool(self.base and os.path.exists(TOKEN_FILE))

    def down(self):
        return time.time() < self.down_until

    def session(self):
        if self._s is None:
            import requests
            self._s = requests.Session()     # one keep-alive connection to the front
        return self._s

    def headers(self):
        """voiceapi's (token, time, the no-wake/no-push test switches, where
        speech runs) plus where we are: the front is local."""
        import voiceapi
        try:
            h = voiceapi.headers()
        except voiceapi.VoiceError as e:
            raise RuntimeError(str(e))
        loc = here()
        if loc:
            h["X-Voice-Location"] = "%.5f,%.5f" % loc[:2] + (",%d" % loc[2] if loc[2] else "")
        return h

    def ping(self):
        if self.fake:
            self.fast = True
            return {"ok": True, "fast": True}
        try:
            r = self.session().get(self.base + "/v1/device/ping", headers=self.headers(), timeout=(3, 8))
            r.raise_for_status()
            d = r.json()
            self.fast, self.err, self.down_until = bool(d.get("fast")), None, 0.0
            self.primary = d.get("primary") or self.primary
            return d
        except Exception as e:  # noqa: BLE001
            self.err = type(e).__name__
            if "Connect" in self.err or "Timeout" in self.err:
                self.down_until = time.time() + 60
            return None

    def _failed(self, e):
        self.err = type(e).__name__
        if "Connect" in self.err or "Timeout" in self.err:
            self.down_until = time.time() + 60

    def warm(self):
        """In the background: /wake starts waking a sleeping host and loading
        its models (only when you ask gemma something while it sleeps);
        returns at once. Not again for 10 min after "cooldown" (in a game)."""
        if self._warming or not self.usable() or NO_WAKE or time.time() < self.no_wake_until:
            return
        self._warming = True

        def run():
            try:
                if self.fake:
                    self.fast = True
                    return
                r = self.session().post(self.base + "/v1/device/wake", headers=self.headers(), timeout=(3, 8))
                r.raise_for_status()
                d = r.json()
                self.fast, self.err, self.down_until = bool(d.get("fast")), None, 0.0
                if d.get("wake") in ("cooldown", "disabled"):
                    self.no_wake_until = time.time() + 600   # in a game / held off: don't keep asking
            except Exception as e:  # noqa: BLE001
                self._failed(e)
            finally:
                self._warming = False
        threading.Thread(target=run, daemon=True).start()

    def transcribe(self, wav):
        """Speech to text on the front's engines (the picked host, or its fallback).
        Raises if the front can't do it, so the caller can fall back."""
        try:
            r = self.session().post(self.base + "/v1/device/transcribe", data=wav, timeout=(2, 30),
                                    headers=dict(self.headers(), **{"Content-Type": "audio/wav"}))
            r.raise_for_status()
            d = r.json()
            self.stt_engine = d.get("engine")
            return d.get("text") or ""
        except Exception as e:  # noqa: BLE001
            self._failed(e)
            raise

    def speak(self, text, player, stop=lambda: False):
        """Speak text through the player, sentence by sentence as each is made
        (/speak, ndjson). Raises if the front can't."""
        r = None
        try:
            r = self.session().post(self.base + "/v1/device/speak", stream=True, timeout=(2, 60),
                                    headers=self.headers(), json={"text": text, "audio": AUDIO, "format": "ndjson"})
            r.raise_for_status()
            for ln in r.iter_lines(chunk_size=16384):
                if stop():
                    break
                if ln:
                    try:
                        e = json.loads(ln)
                    except ValueError:
                        continue
                    if e.get("type") == "audio_error":
                        self.audio_missing = getattr(self, "audio_missing", 0) + 1
                    feed_event(player, e)
        except Exception as e:  # noqa: BLE001
            self._failed(e)
            raise
        finally:
            if r is not None:
                r.close()

    def clip(self, text):
        """One short clip ("on it") as (format, bytes), made once and kept."""
        r = self.session().post(self.base + "/v1/device/speak", timeout=(2, 20), headers=self.headers(),
                                json={"text": text, "audio": AUDIO, "format": "raw"})
        r.raise_for_status()
        if r.status_code == 204 or not r.content or r.headers.get("X-Voice-Audio-Error"):
            raise RuntimeError("no audio for the clip")
        return AUDIO, r.content


def stream_take(api, rate=16000):
    """A take streamed to /transcribe while it's recorded (voiceapi.StreamTake,
    sharing this app's connection; a failure marks the front down a minute)."""
    import voiceapi
    return voiceapi.StreamTake(api.base, api.session(), rate, on_fail=api._failed)


def feed_event(player, e):
    """Queue an ndjson audio event ({"wav": b64} or {"format", "audio": b64}). True if it was one.
    An audio_error event (no engine could voice that sentence) is skipped: the text still shows."""
    if e.get("type") != "audio":
        return False
    if e.get("wav"):
        player.feed_wav(base64.b64decode(e["wav"]))
    elif e.get("audio"):
        player.feed(e.get("format") or "wav", base64.b64decode(e["audio"]))
    else:
        return False
    return True


def place_of(host):
    """A "model@host" host or a URL -> what the user calls that place
    (cp0providers: [places] in the config; e.g. gpu-box -> "compute")."""
    h = (host or "").strip()
    if not h:
        return None
    if "://" in h or "." in h:
        return cp0providers.place_of_url(h if "://" in h else "http://" + h)
    return cp0providers.place_label(h)


def voice_place(engines):
    """Where speech is heard and made, tersely: "voice · pc", or
    "stt pc · tts compute" when they differ (place labels from the config). None if unknown."""
    if not isinstance(engines, dict):
        return None
    where = {}
    for k in ("stt", "tts"):
        v = engines.get(k)
        if v and "@" in str(v):
            where[k] = place_of(str(v).split("@", 1)[1])
    if not where:
        return None
    if len(set(where.values())) == 1:
        return "voice · " + next(iter(where.values()))
    return " · ".join("%s %s" % (k, where[k]) for k in ("stt", "tts") if where.get(k))


def silence_wav(secs, rate=24000):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(rate * secs))
    return b.getvalue()


class Player:
    """Plays WAVs back to back through one pw-cat. feed_wav() queues and returns
    at once; close() says no more is coming; .playing is True until the sound
    has finished. Start it early (prewarm) so the first sentence doesn't wait
    for pw-cat to start."""

    def __init__(self, rate=None, channels=1, fake=False):
        rate = rate or OUT_RATE
        self.fake = fake
        self.fmt = (rate, channels)
        self._q = queue.Queue()
        self._p = None
        self._stopped = False
        self._closed = False
        self.playing = True
        self.started = None          # when the first audio was written to the sink
        self.until = 0.0             # when what's been written so far ends
        self.item_times = []         # when each fed file starts to be heard (for timing logs)
        if not fake:
            self._spawn()
        threading.Thread(target=self._run, daemon=True).start()

    def _spawn(self):
        rate, ch = self.fmt
        if MUTE:
            cmd = ["aplay", "-q", "-D", "null", "-t", "raw", "-f", "S16_LE", "-r", str(rate), "-c", str(ch), "-"]
        else:
            cmd = ["pw-cat", "--playback", "--raw", "--format", "s16", "--rate", str(rate),
                   "--channels", str(ch), "-"]
        try:
            self._p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
        except OSError:
            self._p = None

    def feed_wav(self, data):
        try:
            with wave.open(io.BytesIO(data)) as w:
                fmt = (w.getframerate(), w.getnchannels())
                if w.getsampwidth() != 2:
                    return
                pcm = w.readframes(w.getnframes())
        except Exception:  # noqa: BLE001  (not a WAV we can play)
            return
        self._q.put((fmt, pcm))

    def feed(self, fmt, data):
        """Queue one file the front sent: wav/wav16, or opus (decoded as it plays)."""
        if fmt in ("opus", "ogg"):
            if OPUS:
                self._q.put(("opus", data))
        elif fmt in ("wav", "wav16"):
            self.feed_wav(data)

    def busy(self):
        """Sound queued or still playing (the stream may still send more)."""
        return not self._q.empty() or time.time() < self.until

    def close(self):
        self._closed = True
        self._q.put(None)

    def stop(self):
        self._stopped = True
        self._q.put(None)
        if self._p is not None and self._p.poll() is None:
            self._p.kill()
        self.playing = False

    def _finish(self):
        if self._p is None:
            return
        try:
            self._p.stdin.close()
        except OSError:
            pass
        try:
            self._p.wait(timeout=120)
        except subprocess.TimeoutExpired:
            self._p.kill()
        self._p = None

    def _write(self, fmt, pcm):
        dur = len(pcm) / 2.0 / fmt[0] / fmt[1]
        self.until = max(self.until, time.time()) + dur
        if self.fake:
            time.sleep(dur)
            return True
        if fmt != self.fmt or self._p is None:  # another rate: one more pw-cat
            self._finish()
            self.fmt = fmt
            self._spawn()
        if self._p is None:
            return False
        try:
            if self.started is None:
                self.started = time.time()
            for i in range(0, len(pcm), 9600):   # small writes: stop() cuts in quickly
                if self._stopped:
                    break
                self._p.stdin.write(pcm[i:i + 9600])
            self._p.stdin.flush()
            return True
        except (BrokenPipeError, OSError, ValueError):
            return False

    def _run(self):
        try:
            while not self._stopped:
                item = self._q.get()
                if item is None:
                    break
                if item[0] == "opus":
                    parts = ((((48000, ch), pcm) for ch, pcm in OPUS.chunks(item[1])))
                else:
                    parts = [item]
                self.item_times.append(max(time.time(), self.until))
                for fmt, pcm in parts:
                    if self._stopped or not self._write(fmt, pcm):
                        break
                if self._p is None and not self.fake:
                    break
            if not self._stopped:
                self._finish()
        finally:
            if self._p is not None and self._p.poll() is None:
                self._p.kill()
            self.playing = False
