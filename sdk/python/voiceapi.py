"""voiceapi.py: speech to text through a voice front, streamed while you talk.

A "voice front" is a small HTTP service with the handheld API
(/v1/device/transcribe, /speak, /ping, /wake; one bearer token per device).
Which one, and its token file, come from the [voice] table of
~/.config/cp0/agent-providers.toml (cp0providers), else VOICE_URL and
VOICE_TOKEN_FILE in ~/.config/cp0/settings. It takes a take as a chunked
upload from the moment the mic opens, so at release only the last chunk is
still on its way: the transcript is back ~0.3 s later. The token is read
from the file inside this process; it never goes into argv or logs.

Simplest use (blocks until stop() says so; run it in a thread from a UI):

    import voiceapi
    try:
        text, engine = voiceapi.transcribe_stream(stop=lambda: done.is_set(),
                                                  on_start=lambda: beep(),
                                                  on_level=lambda lv: meter(lv))
    except voiceapi.VoiceError as e:
        text = my_fallback(e.pcm)      # the take as 16 kHz mono s16le, kept in memory

Or feed your own recorder: st = StreamTake(); st.push(chunk) per chunk
(16 kHz mono s16le); st.end(); st.result() -> (text, engine). st.cancel()
throws the take away.
"""
import re
import json
import math
import os
import queue
import shutil
import subprocess
import threading
import time

import cp0
import cp0providers

RATE = 16000
_V = cp0providers.voice()
TOKEN_FILE = os.path.expanduser(_V.get("token_file") or "~/.config/voice/token")
# VOICE_WAKE=no (setting, or CP0_VOICE_WAKE=no): never wake a sleeping speech
# host (X-Voice-Wake: no); whatever is up answers. Default: requests may wake it.
NO_WAKE = (cp0.setting("VOICE_WAKE", "yes") or "yes").strip().lower() in ("no", "0", "off", "false")
# VOICE_PUSH=no (or CP0_VOICE_PUSH=no): X-Voice-Push: no, so a job result nobody
# picks up never goes to the phone (tests). Default: unclaimed results push.
NO_PUSH = (cp0.setting("VOICE_PUSH", "yes") or "yes").strip().lower() in ("no", "0", "off", "false")


class VoiceError(RuntimeError):
    """The front couldn't transcribe the take. .pcm has the take for a fallback."""

    def __init__(self, msg, pcm=b""):
        super().__init__(msg)
        self.pcm = pcm


def base_url():
    return (_V.get("url") or "") if _V.get("kind") == "voice-front" else ""


def usable():
    return bool(base_url() and os.path.exists(TOKEN_FILE))


def headers():
    try:
        with open(TOKEN_FILE) as f:
            t = f.read().strip()
    except OSError:
        t = ""
    if not t:
        raise VoiceError("no voice token in %s" % TOKEN_FILE)
    import datetime
    h = {"Authorization": "Bearer " + t,
         "X-Voice-Time": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
    if NO_WAKE:
        h["X-Voice-Wake"] = "no"
    if NO_PUSH:
        h["X-Voice-Push"] = "no"
    h.update(speech_headers())
    return h


# ---------------------------------------------------------------- where speech runs
# The user may pick where speech is heard and made: the [voice] hosts in the
# config (e.g. a GPU box first, an always-on one second), sent as
# X-Voice-Host on every request, plus any headers that host lists. No hosts
# configured: no header, the front decides.
SPEECH_HOSTS = tuple(n for n, _ in cp0providers.voice_hosts())
SPEECH = {"host": None}


def set_speech_host(host):
    SPEECH["host"] = host if host in SPEECH_HOSTS else (SPEECH_HOSTS[0] if SPEECH_HOSTS else None)


set_speech_host((cp0.setting("VOICE_HOST", "") or "").strip().lower())


def speech_label(host=None):
    """What the user calls a speech host ("pc", "compute")."""
    host = host or SPEECH["host"]
    for h in _V["hosts"]:
        if h["name"] == host:
            return h["label"]
    return cp0providers.place_label(host)


# ---------------------------------------------------------------- vocabulary
# What speech-to-text should expect, sent as X-Voice-Prompt (the front takes
# 200 plain-ASCII chars and adds its own base list). A long list drowns the
# model, so each request sends a short, relevant one, in this order:
#   1. gear that is plugged in now: the [voice] gear_vocabulary words that name
#      something in the gear state file (written by the gear app's probe, so
#      nothing is probed here; its USB part is re-checked live from sysfs)
#   2. the current app's words: [voice.app_vocabulary] <app> = "..." from the
#      config plus whatever the app adds with set_context(words=...)
#   3. the static [voice] vocabulary
PROMPT_MAX = 200
CONTEXT = {"app": None, "words": []}
GEAR_STATE = os.path.expanduser(_V.get("gear_state") or "~/.cache/cp0/gear.json")
_GEAR_CACHE = {"mtime": None, "state": {}}


def set_context(app=None, words=()):
    """The app now in front, and extra words for it (e.g. the flasher's board
    names). app defaults to the program's folder name (~/apps/<app>/main.py)."""
    if app is not None:
        CONTEXT["app"] = app
    CONTEXT["words"] = [str(w) for w in words if w]


def _words(v):
    if isinstance(v, (list, tuple)):
        v = ",".join(str(x) for x in v)
    return [w.strip() for w in re.split(r"[,\n]", str(v or "")) if w.strip()]


def _clean(w):
    return re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9 .'-]", " ", w)).strip()


def _gear_text():
    """Lower-case text naming the gear attached now (state file + live USB)."""
    try:
        mt = os.path.getmtime(GEAR_STATE)
    except OSError:
        return ""
    if mt != _GEAR_CACHE["mtime"]:
        try:
            import json
            with open(GEAR_STATE) as f:
                _GEAR_CACHE["state"] = json.load(f)
        except (OSError, ValueError):
            _GEAR_CACHE["state"] = {}
        _GEAR_CACHE["mtime"] = mt
    st = _GEAR_CACHE["state"]
    bits = ["%s %s %s" % (a.get("name", ""), a.get("what", ""), a.get("use", ""))
            for a in st.get("attached") or [] if a.get("kind") != "usb"]
    kit = st.get("usb_kit") or {}
    if kit:                                     # USB: what is on the bus right now
        import glob
        for d in glob.glob("/sys/bus/usb/devices/*/idVendor"):
            try:
                with open(d) as f:
                    vid = f.read().strip().lower()
                with open(d[:-len("idVendor")] + "idProduct") as f:
                    pid = f.read().strip().lower()
            except OSError:
                continue
            hit = kit.get("%s:%s" % (vid, pid)) or kit.get("%s:*" % vid)
            if hit:
                bits.append(hit)
    else:
        bits += ["%s %s %s" % (a.get("name", ""), a.get("what", ""), a.get("use", ""))
                 for a in st.get("attached") or [] if a.get("kind") == "usb"]
    return " ".join(bits).lower()


def _app():
    if CONTEXT["app"]:
        return CONTEXT["app"]
    import sys
    return os.path.basename(os.path.dirname(os.path.abspath(sys.argv[0] or ""))) or ""


def vocabulary():
    """The X-Voice-Prompt for this request: plugged-in gear first, then the
    app's words, then the static list; deduplicated, at most 200 chars, cut at
    a comma."""
    picked = []
    gear = _gear_text()
    if gear:
        for w in _words(_V.get("gear_vocabulary")):
            if re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(w.lower()), gear):
                picked.append(w)
    appv = _V.get("app_vocabulary") or {}
    picked += _words(appv.get(_app()) if isinstance(appv, dict) else "")
    picked += CONTEXT["words"]
    picked += _words(_V.get("vocabulary"))
    out, seen, n = [], set(), 0
    for w in picked:
        w = _clean(w)
        if not w or w.lower() in seen:
            continue
        add = len(w) + (2 if out else 0)
        if n + add > PROMPT_MAX:
            break
        out.append(w)
        seen.add(w.lower())
        n += add
    return ", ".join(out)


def speech_headers():
    v = vocabulary()
    h = {"X-Voice-Prompt": v} if v else {}
    if not SPEECH["host"]:
        return h
    h["X-Voice-Host"] = SPEECH["host"]
    for hh in _V["hosts"]:
        if hh["name"] == SPEECH["host"]:
            h.update({str(k): str(v) for k, v in (hh.get("headers") or {}).items()})
    return h


def wake(session=None):
    """Start waking a sleeping speech host (returns at once): call it on key down.
    Does nothing with VOICE_WAKE=no."""
    if NO_WAKE:
        return {"wake": "disabled"}
    import requests
    r = (session or requests).post(base_url() + "/v1/device/wake", headers=headers(), timeout=(3, 8))
    r.raise_for_status()
    return r.json()


class StreamTake:
    """One take sent to /v1/device/transcribe while it's being recorded: a
    chunked request with raw PCM (audio/L16). The level is raised as it goes,
    like levelling a whole take (Whisper's voice detector drops quiet speech;
    this mic sits around -78 dBFS): the gain only ever falls, to whatever
    keeps the loudest chunk so far unclipped."""

    def __init__(self, base=None, session=None, rate=RATE, on_fail=None):
        import requests
        self.base, self.rate = base or base_url(), rate
        self.session = session or requests.Session()
        self.on_fail = on_fail                   # called with the exception (e.g. mark the front down)
        self.text = self.engine = self.err = None
        self.engines, self.host, self.fallback = None, None, None    # who listened: {"stt": "whisper@pc"}
        self.done = self.cancelled = False
        self.t_result = None
        self._gain = 40.0
        self._q = queue.Queue()
        self._hdr = headers()                    # fail now, not halfway through a take
        threading.Thread(target=self._run, daemon=True).start()

    def push(self, pcm):
        """One chunk from the mic (16-bit mono little-endian)."""
        import numpy as np
        a = np.frombuffer(pcm[:len(pcm) // 2 * 2], "<i2").astype(np.float32)
        if not len(a):
            return
        self._gain = min(self._gain, 0.7 * 32767 / max(1.0, float(np.abs(a).max())))
        self._q.put(np.clip(a * self._gain, -32767, 32767).astype("<i2").tobytes())

    def end(self):
        """The take is over: send the last chunk and close the upload."""
        self._q.put(None)

    def cancel(self):
        self.cancelled = True
        self._q.put(None)

    def _body(self):
        while True:
            b = self._q.get()
            if self.cancelled:
                raise IOError("take cancelled")  # aborts the request: nothing is transcribed
            if b is None:
                return
            yield b

    def _run(self):
        try:
            r = self.session.post(
                self.base + "/v1/device/transcribe", data=self._body(), timeout=(4, 30),   # a mesh hiccup shouldn't kill it
                headers=dict(self._hdr, **{"Content-Type": "audio/L16; rate=%d; channels=1" % self.rate}))
            r.raise_for_status()
            d = r.json()
            self.text, self.engine = d.get("text") or "", d.get("engine")
            self.engines, self.host, self.fallback = d.get("engines"), d.get("host"), d.get("fallback")
        except Exception as e:  # noqa: BLE001
            self.err = "%s: %s" % (type(e).__name__, str(e)[:60])
            if not self.cancelled and self.on_fail:
                self.on_fail(e)
        finally:
            self.t_result = time.time()
            self.done = True

    def result(self, timeout=25):
        """(text, engine) once the stream has ended; raises VoiceError if it failed."""
        t0 = time.time()
        while not self.done and time.time() - t0 < timeout:
            time.sleep(0.01)
        if not self.done or self.err is not None:
            raise VoiceError(self.err or "no transcript in %d s" % timeout)
        return self.text, self.engine


# The shell's headphones switch (Settings > bluetooth > headphones), a secure
# key the shell keeps beside config.json; a sandboxed app can only read it.
SHELL_SECURE = os.path.expanduser("~/.config/gh0st/settings.json")
HEADPHONES_KEY = "gh0st.bluetooth.headphones"
# Handsfree and Headset: a device in the headset role (the Zero is the gateway).
HEADSET_UUIDS = ("0000111e-0000-1000-8000-00805f9b34fb", "00001108-0000-1000-8000-00805f9b34fb")
_ADDR = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")
# Below this peak a frame is the silence a Bluetooth mic sends while its call
# link starts (WirePlumber's profile switch, then SCO): not the take yet.
BT_SILENT_PEAK = 20
BT_SETTLE_MAX = 1.5      # s of that at most, then the take starts anyway
LAST_SOURCE = "builtin"  # what the last mic_cmd() picked: "bt", "usb" or "builtin"


def headphones_on(path=None):
    """The shell's headphones switch, off unless it says on."""
    try:
        with open(path or SHELL_SECURE, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(d, dict):
        return False
    if d.get(HEADPHONES_KEY) is True:          # a flat dotted key
        return True
    for k in HEADPHONES_KEY.split("."):
        d = d.get(k) if isinstance(d, dict) else None
    return d is True


def _run_json(argv, timeout=2):
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout
        return json.loads(out) if out.strip() else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _pw_nodes():
    """PipeWire's nodes as props dicts (pw-dump), or [] when it can't say."""
    d = _run_json(["pw-dump"], timeout=3)
    if not isinstance(d, list):
        return []
    return [((o.get("info") or {}).get("props") or {}) for o in d
            if isinstance(o, dict) and o.get("type") == "PipeWire:Interface:Node"]


def _bluez_headsets():
    """Addresses of the headsets BlueZ has bonded, connected and not blocked,
    that talk Handsfree or Headset. Nothing (fail closed) when the system bus
    or BlueZ can't be asked."""
    d = _run_json(["busctl", "--system", "--json=short", "call", "org.bluez", "/",
                   "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"])
    data = d.get("data") if isinstance(d, dict) else None
    objs = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
    out = set()
    for ifaces in objs.values():
        dev = ifaces.get("org.bluez.Device1") if isinstance(ifaces, dict) else None
        if not isinstance(dev, dict):
            continue
        v = {k: (x.get("data") if isinstance(x, dict) else None) for k, x in dev.items()}
        bonded = v.get("Bonded") if "Bonded" in v else v.get("Paired")
        uuids = v.get("UUIDs") or []
        if (v.get("Paired") is True and bonded is True and v.get("Connected") is True
                and v.get("Blocked") is not True and any(u in uuids for u in HEADSET_UUIDS)
                and isinstance(v.get("Address"), str)):
            out.add(v["Address"].upper())
    return out


def headset_mic(nodes=None, headsets=None, switch=None):
    """The PipeWire node of a connected Bluetooth headset's mic, or None.

    Only WirePlumber's headset loopback source counts: named exactly
    bluez_input.<AA:BB:CC:DD:EE:FF> (bluez5.loopback, Audio/Source; it exists
    only for a device with both A2DP sink and headset profiles), for a device
    BlueZ has bonded, connected, not blocked, in the Handsfree/Headset role,
    and only while the shell's headphones switch is on. Any other bluez_input
    node (a phone's A2DP stream is bluez_input.XX_XX_..N) never is. The
    built-in mic stays the default source (cardputer system/bluetooth), so
    voice asks for the headset by name; recording from it moves the headset
    to its call profile (HFP, 8 kHz) only while the recording runs, and back
    to music quality about 2 s after. Arguments are for tests."""
    if not (headphones_on() if switch is None else switch):
        return None
    nodes = _pw_nodes() if nodes is None else nodes
    for props in nodes:
        name = props.get("node.name") or ""
        if not name.startswith("bluez_input."):
            continue
        addr = name[len("bluez_input."):]
        if not _ADDR.match(addr) or props.get("media.class") != "Audio/Source":
            continue
        if str(props.get("bluez5.loopback")).lower() != "true":
            continue
        if headsets is None:
            headsets = _bluez_headsets()
        if addr.upper() in headsets:
            return name
    return None


def voice_source(allow_bt=True, nodes=None, headsets=None, switch=None):
    """Where voice records from, fresh each time: (target, kind). A bonded
    Bluetooth headset's mic ("bt", only if allow_bt), else a USB mic ("usb"),
    else (None, "builtin"): the default source, the built-in codec (the 3.5 mm
    jack's mic is a port on it). Arguments past allow_bt are for tests."""
    nodes = _pw_nodes() if nodes is None else nodes
    if allow_bt:
        bt = headset_mic(nodes, headsets, switch)
        if bt:
            return bt, "bt"
    for props in nodes:
        name = props.get("node.name") or ""
        if name.startswith("alsa_input.usb-") and props.get("media.class") == "Audio/Source":
            return name, "usb"
    return None, "builtin"


def mic_cmd(rate=RATE, allow_bt=True):
    """Raw s16 mono PCM on stdout from the mic voice_source() picks (its kind
    goes to LAST_SOURCE). allow_bt=False never records from Bluetooth."""
    global LAST_SOURCE
    if shutil.which("pw-record"):
        cmd = ["pw-record", "--raw", "--format", "s16", "--rate", str(rate), "--channels", "1"]
        target, LAST_SOURCE = voice_source(allow_bt)
        if target:
            cmd += ["--target", target]
        return cmd + ["-"]
    LAST_SOURCE = "builtin"
    if shutil.which("arecord"):
        return ["arecord", "-q", "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw", "-"]
    return None


def bt_settled(data):
    """A Bluetooth mic's frame with real signal in it (see BT_SILENT_PEAK)."""
    import numpy as np
    a = np.frombuffer(data[:len(data) // 2 * 2], "<i2")
    return bool(len(a)) and int(np.abs(a.astype(np.int32)).max()) > BT_SILENT_PEAK


def _mic():
    return mic_cmd() or ["arecord", "-q", "-f", "S16_LE", "-r", str(RATE), "-c", "1", "-t", "raw", "-"]


def transcribe_stream(stop, on_level=None, on_start=None, max_secs=120, pop=0.1):
    """Record from the mic and stream it to the voice front until stop()
    returns True (checked every 50 ms). on_start() runs when the mic delivers
    its first sound (it takes ~0.25-0.4 s to open: say "listening" then, not
    before). on_level(0..1) gets the level of each 50 ms chunk (-80..-20 dBFS).
    Returns (text, engine); text is "" for silence. Raises VoiceError with the
    take in .pcm if the front couldn't do it."""
    import numpy as np
    pcm = bytearray()
    st = StreamTake() if usable() else None
    p = subprocess.Popen(_mic(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    bt = LAST_SOURCE == "bt"
    started = False
    t0 = time.time()
    try:
        while not stop() and time.time() - t0 < max_secs:
            data = p.stdout.read(1600)               # 50 ms
            if not data:
                break
            if bt and not started and not bt_settled(data) and time.time() - t0 < BT_SETTLE_MAX:
                continue                             # the headset's call link is still starting
            if not started:
                started = True
                if on_start:
                    on_start()
            pcm += data
            if len(pcm) <= pop * RATE * 2:
                continue                             # the mic's opening pop
            if st is not None:
                st.push(data)
            if on_level:
                a = np.frombuffer(data[:len(data) // 2 * 2], "<i2").astype(np.float32)
                db = 20 * math.log10(float(np.sqrt(np.mean(a ** 2))) / 32768.0 + 1e-9) if len(a) else -90
                on_level(max(0.0, min(1.0, (db + 80) / 60)))
    finally:
        p.terminate()
        try:
            p.wait(timeout=2)
        except subprocess.TimeoutExpired:
            p.kill()
    take = bytes(pcm[int(pop * RATE) * 2:])
    if st is None:
        raise VoiceError("the voice front isn't set up (VOICE_URL, %s)" % TOKEN_FILE, take)
    st.end()
    try:
        return st.result()
    except VoiceError as e:
        e.pcm = take
        raise
