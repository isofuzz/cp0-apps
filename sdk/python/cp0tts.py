"""cp0tts: shared text-to-speech for the device's apps.

Reads a reply aloud through the voice front's /speak (the fast GPU voice, when
an `api` is given) or a plain TTS server (cp0providers.voice()["tts_url"], an
OpenAI /v1/audio/speech, e.g. Kokoro on speaches), playing it gaplessly through
one pw-cat. `fake=True` (headless/preview) and AGENT_MUTE / CP0_MUTE=1 (silent
tests, into `aplay -D null`) both keep it quiet.

Used by the flasher's and the code app's talk mode; the agent app's own voice
stack is slated to migrate onto this module too (it needs on-device audio
testing first). Logic is otherwise verbatim from that stack, so it's proven.
"""
import io
import os
import queue
import re
import subprocess
import threading
import time
import wave

import cp0
import cp0agent as ca
import cp0providers as cpp

MUTE = bool(os.environ.get("AGENT_MUTE") or os.environ.get("CP0_MUTE"))


def tts_available():
    """True when a TTS server is configured, so talk mode can actually speak."""
    return bool(cpp.voice().get("tts_url"))
TALK_SPEAK = 1200                                    # at most this much of an answer is read out
TALK_HINT = ("[voice] (talk mode: use your tools exactly as you would for a typed question (check, don't guess); "
             "only the answer's form changes: it shows as text and is read aloud in full. Answer every part of the "
             "question in short spoken sentences, as you'd say them: plain words, no lists, markdown, symbols, "
             "URLs or addresses, numbers as people say them. Keep it brief; code or tables only if asked.) ")


# ---------------------------------------------------------------- opus decode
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
OUT_RATE = {"opus": 48000, "wav16": 16000}.get(AUDIO, 24000)


def silence_wav(secs, rate=24000):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(rate * secs))
    return b.getvalue()


# ---------------------------------------------------------------- playback
class Player:
    """Plays WAVs back to back through one pw-cat. feed_wav() queues and returns
    at once; close() says no more is coming; .playing is True until the sound
    has finished. Start it early so the first sentence doesn't wait for pw-cat."""

    def __init__(self, rate=None, channels=1, fake=False):
        rate = rate or OUT_RATE
        self.fake = fake
        self.fmt = (rate, channels)
        self._q = queue.Queue()
        self._p = None
        self._stopped = False
        self._closed = False
        self.playing = True
        self.started = None
        self.until = 0.0
        self.item_times = []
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
        """Queue one file: wav/wav16, or opus (decoded as it plays)."""
        if fmt in ("opus", "ogg"):
            if OPUS:
                self._q.put(("opus", data))
        elif fmt in ("wav", "wav16"):
            self.feed_wav(data)

    def busy(self):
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
        if fmt != self.fmt or self._p is None:
            self._finish()
            self.fmt = fmt
            self._spawn()
        if self._p is None:
            return False
        try:
            if self.started is None:
                self.started = time.time()
            for i in range(0, len(pcm), 9600):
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
                    parts = (((48000, ch), pcm) for ch, pcm in OPUS.chunks(item[1]))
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


# ---------------------------------------------------------------- text for the ear
_UNITS = [(r"dBm", "d B m"), (r"dB", "decibels"), (r"GHz", "gigahertz"), (r"MHz", "megahertz"),
          (r"kHz", "kilohertz"), (r"Hz", "hertz"), (r"GB", "gigabytes"), (r"MB", "megabytes"),
          (r"KB|kB", "kilobytes"), (r"mAh", "milliamp hours"), (r"mA", "milliamps"), (r"mV", "millivolts"),
          (r"V", "volts"), (r"W", "watts"), (r"ms", "milliseconds"), (r"km", "kilometers"),
          (r"°C", "degrees Celsius"), (r"°F", "degrees Fahrenheit"), (r"°", "degrees"), (r"%", " percent")]
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")


def speakable(text, limit=700):
    """What to say out loud: no bullets, URLs or code, at most `limit` chars."""
    t = ca.clean(text)
    t = re.sub(r"https?://\S+", "a link", t)
    t = t.replace("• ", "").replace("\n", " ")
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = max(t.rfind(". ", 0, limit), t.rfind("? ", 0, limit), t.rfind("! ", 0, limit))
        t = t[:cut + 1] if cut > 80 else t[:limit]
    return t


def for_ear(text):
    """A text answer made fit to read aloud: no markdown, links, addresses or
    emoji; symbols and units as words."""
    t = ca.clean(text)
    t = re.sub(r"https?://\S+|www\.\S+", "a link", t)
    t = re.sub(r"\b([0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", "a MAC address", t, flags=re.I)
    t = re.sub(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(/\d+)?\b",
               lambda m: " dot ".join(m.group(i) for i in range(1, 5)), t)
    t = re.sub(r"\b0x([0-9a-f]+)\b", lambda m: "hex " + " ".join(m.group(1).upper()), t, flags=re.I)
    t = _EMOJI.sub("", t)
    for unit, word in _UNITS:
        t = re.sub(r"(?<=\d)\s?(%s)(?![A-Za-z])" % unit, " " + word.strip(), t)
    for sym, word in (("&", " and "), (" + ", " plus "), ("~", "about "), ("→", " to "), ("->", " to "),
                      ("=", " equals "), (" / ", " or "), ("e.g.", "for example"), ("i.e.", "that is"),
                      (" vs ", " versus "), ("—", ", "), ("–", ", "), ("•", ""), ("#", "number ")):
        t = t.replace(sym, word)
    t = re.sub(r"(?<![\w])\+(?=\d)", "plus ", t)
    t = re.sub(r"(?<![\w.])-(?=\d)", "minus ", t)
    t = re.sub(r"\s*[(\[]\s*", ", ", t)
    t = re.sub(r"\s*[)\]]", ",", t)
    t = re.sub(r"[{}*_`|<>]", " ", t)
    t = re.sub(r",\s*(?=[,.!?])", "", t)
    t = t.replace("\n", " ")
    return re.sub(r"\s+([,.!?])", r"\1", re.sub(r"\s+", " ", t)).strip()


def spoken_part(text, limit=TALK_SPEAK):
    """What to say of an answer: its prose and list items as sentences, for the
    ear; code blocks and tables stay on screen. Cut at a sentence end past limit."""
    t = re.sub(r"```.*?(```|$)", "", text or "", flags=re.S)
    keep = []
    for line in t.split("\n"):
        s_ = line.strip()
        if s_.startswith("|") or re.fullmatch(r"[-=*_ ]{3,}", s_ or "x"):
            continue
        s_ = re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", s_)
        if s_ and not re.search(r"[.!?:;,]$", s_):
            s_ += "."
        keep.append(s_)
    t = for_ear("\n".join(keep)) or for_ear(text)
    if len(t) > limit:
        cut = max(t.rfind(". ", 0, limit), t.rfind("? ", 0, limit), t.rfind("! ", 0, limit))
        t = t[:cut + 1] if cut > 60 else t[:limit]
    return t


def sentences(t):
    """Chunks to synthesise: the first sentence alone (fast start), then ~200-char groups."""
    parts = re.split(r"(?<=[.!?])\s+", t)
    out, cur = [], ""
    for p_ in parts:
        if not out and not cur:
            out.append(p_)
            continue
        if len(cur) + len(p_) > 200 and cur:
            out.append(cur)
            cur = ""
        cur = (cur + " " + p_).strip()
    if cur:
        out.append(cur)
    return [c for c in out if c.strip()]


# ---------------------------------------------------------------- speech out
_TTS = {}


def tts(text, fake=False):
    """One chunk of speech as WAV bytes from the TTS server (silence when faked)."""
    if fake:
        time.sleep(0.2)
        return silence_wav(0.4)
    import requests
    body = {"input": text, "response_format": "wav"}
    for key, name in (("model", "tts_model"), ("voice", "tts_voice")):
        v = cpp.voice().get(name)
        if v:
            body[key] = v
    r = _TTS.setdefault("s", requests.Session()).post(cpp.voice().get("tts_url"), json=body, timeout=(3, 60))
    r.raise_for_status()
    return r.content


class Speaker:
    """Reads a reply aloud: through an optional voice-front `api` (fast, sentence
    by sentence), else the TTS server. Each chunk is queued on one player as soon
    as it's made, so the next is being made while the last one plays."""

    def __init__(self, text, lead=None, api=None, fake=False):
        self.text = text
        self.fake = fake
        self.stopped = False
        self.playing = True
        self.err = None
        self.player = Player(fake=fake)
        if lead:
            self.player.feed(*lead)
        threading.Thread(target=self._run, args=(text, api), daemon=True).start()

    def _run(self, text, api):
        for piece in ([text] if text is None or isinstance(text, str) else text):
            if self.stopped:
                break
            self._say(piece, api)
        self.player.close()
        while self.player.playing and not self.stopped:
            time.sleep(0.05)
        self.playing = False

    def _say(self, text, api):
        if text and api is not None and api.usable() and not api.down() and not self.fake:
            started = self.player.started
            try:
                api.speak(text, self.player, stop=lambda: self.stopped)
                text = None
            except Exception:  # noqa: BLE001
                if self.player.started != started:
                    text = None
        try:
            for chunk in sentences(text) if text else []:
                if self.stopped:
                    break
                wav = tts(chunk, self.fake)
                if self.stopped:
                    break
                if wav:
                    self.player.feed_wav(wav)
        except Exception as e:  # noqa: BLE001
            self.err = "%s: %s" % (type(e).__name__, e)

    def stop(self):
        self.stopped = True
        self.player.stop()
        self.playing = False
