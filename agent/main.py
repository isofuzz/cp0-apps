#!/usr/bin/env python3
"""agent: the on-device pi agent as a screen app, with the camera and your voice.

The home screen's "agent" opens this. You type, talk or show it something; pi
(pi-rust, print mode, one session file per conversation) answers in the chat.

Three input modes, ctrl switches (kept in ~/.config/cp0/agent.json):
  type     what it always did: type, or space to say it and send it at once
  dictate  space, speak, space: your words land in the line to fix up, enter
           sends; the answer is text
  talk     the same agent, by voice: space, speak, space (or hands-free).
           Your words are turned into text by the voice front (/transcribe),
           pi answers with the model you picked, and the answer is shown in
           full and read out (/speak). Where speech runs
           is yours to pick (shift+alt). After a spoken
           answer it waits for space (AGENT_TALK_FOLLOWUP=1: listens 5 s more)

  enter   send
  tab     camera: live viewfinder, space takes the photo; then type or say
          what you want to know about it (a photo always goes with a question)
  space   (on an empty line) talk: the chat turns into a live waveform that
          says "hearing you" when it picks you up; space again sends
  ctrl    input mode: type / dictate / talk
  alt     next model (the [[model]] list in agent-providers.toml, first = default)
  shift+alt  pick the model (and, in dictate/talk, where speech runs) from a list
  up/down scroll the chat (Fn+f / Fn+x)
  del     delete a letter; on an empty line, drop the photo
  esc     cancel what's running, else clear the box, else quit
  ?       (on an empty line) help
  /new /model /secret NAME /q   typed commands, as in the text chat

Photos go to pi as an @file attachment, shrunk to 768 px (vision models are
much faster on small images). Tab is hidden when the model can't see images
("input" in ~/.pi/agent/models.json). Voice is recorded here and transcribed by
a Whisper server (AGENT_STT_URL, OpenAI /v1/audio/transcriptions), so it works
with every model: pi only gets the text. Without AGENT_STT_URL, talk is hidden.

Settings (~/.config/cp0/settings):
  AGENT_MODELS     provider/model list that alt cycles, first is the default
  VOICE_HOST       which [voice] host speaks and listens before you pick one
Backends (models, voice, build hosts, what cloud turns can't read):
~/.config/cp0/agent-providers.toml, see SETUP.md and agent-providers.example.toml.
  AGENT_STT_URL    e.g. http://your-gpu-host:8010/v1/audio/transcriptions;
                   a comma list is tried in order (a fast GPU box first, a
                   server that's always up last), AGENT_STT_MODEL likewise
  AGENT_STT_MODEL  the server's model id (optional)
  VOICE_URL        the voice front for talk mode (token: ~/.config/voice/token)
  AGENT_MODE       type|dictate|talk before you've picked one with ctrl
  AGENT_TALK_SILENCE  s of quiet after speech that ends a take in talk mode (default 0: only space)

Off the device (cp0 HEADLESS) pi, the mic and the STT are faked so the screens
preview: tools/cp0-preview apps/agents "tab wait:1 space wait:1 text:what_is_it enter wait:2 esc esc"
"""
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cp0
import cp0agent as ca
import cp0providers as cpp
import voice
import voiceapi

W, H = cp0.W, cp0.H
HOME = os.path.expanduser("~")
BIN = "pi-rust"
AGENT = os.path.join(HOME, ".pi/agent")
SETTINGS = os.path.join(AGENT, "settings.json")
MODELS_JSON = os.path.join(AGENT, "models.json")
APPEND = os.path.join(AGENT, "APPEND_SYSTEM.md")
SESS_DIR = os.path.join(AGENT, "sessions")
# "My notes" to the agent: a user-owned file (APPEND_USER.md) that cp0-skill
# concatenates onto the live prompt. Edited here (/notes) or from the Mac portal.
# Where it lives (cp0-skill and the portal resolve it the same way): the
# AGENT_USER_NOTES setting if set (e.g. a file in a private repo), else the
# catalog copy next to this file. Saving commits that one file in whichever git
# repo holds it.
APP_DIR = os.path.dirname(os.path.abspath(__file__))     # ~/apps/agents, the app clone
CP0_SKILL = os.path.join(APP_DIR, "cp0-skill")


def user_notes_path():
    """The notes file in use (see above)."""
    p = cp0.setting("AGENT_USER_NOTES")
    if p:
        return os.path.abspath(os.path.expanduser(p))
    return os.path.join(APP_DIR, "APPEND_USER.md")


USER_NOTES = user_notes_path()


def load_notes(path=None):
    """The user's notes as a list of lines (blank lines dropped)."""
    try:
        with open(path or USER_NOTES, encoding="utf-8") as f:
            return [ln.rstrip() for ln in f.read().splitlines() if ln.strip()]
    except FileNotFoundError:
        return []


def dump_notes(notes, path=None):
    """Write the notes back, one per line (empty file when there are none)."""
    text = "\n".join(n.strip() for n in notes if n.strip()).strip()
    path = path or USER_NOTES
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text + "\n" if text else "")


def save_notes_deploy(notes, path=None):
    """Write the notes, rebuild the live prompt (cp0-skill), commit the one file
    in the repo that holds it and push. Returns a short status line for the
    chat, naming the first step that failed. A no-op in FAKE/headless."""
    if FAKE:
        return "saved (preview: nothing written)"
    path = path or USER_NOTES
    where = os.path.dirname(path)

    def run(cmd):
        try:
            return subprocess.run(cmd, cwd=where, capture_output=True, text=True, timeout=30)
        except Exception as e:  # noqa: BLE001
            return subprocess.CompletedProcess(cmd, 1, "", str(e))
    try:
        dump_notes(notes, path)
    except OSError as e:
        return "NOT saved: %s" % e
    env = dict(os.environ, CP0_AGENT_USER_NOTES=path)               # cp0-skill reads this exact file
    try:
        d = subprocess.run([sys.executable, CP0_SKILL, "deploy", "mynotes"], cwd=APP_DIR, env=env,
                           capture_output=True, text=True, timeout=30)
        live = d.returncode == 0
    except Exception:  # noqa: BLE001
        live = False
    head = "saved · live" if live else "saved · NOT live (cp0-skill deploy failed)"
    top = run(["git", "-C", where, "rev-parse", "--show-toplevel"])
    if top.returncode != 0:
        return head + " · not in a git repo"
    if run(["git", "-C", where, "add", "--", path]).returncode != 0:   # only this file
        return head + " · git add failed"
    st = run(["git", "-C", where, "status", "--porcelain", "--", path])
    committed = bool(st.stdout.strip())
    if st.returncode != 0:
        return head + " · git status failed"
    if committed and run(["git", "-C", where, "commit", "-m", "agent: edit my notes (on-device)",
                          "--", path]).returncode != 0:
        return head + " · git commit failed"
    if run(["git", "-C", where, "push"]).returncode == 0:
        return head + (" · pushed to git" if committed else " · nothing new to commit, push ok")
    return head + (" · committed, will push later" if committed else " · nothing new to commit, push failed")
# Personal skills (notes, todo, calendar via the local Assistant): handed to
# local models only, never auto-discovered, so a cloud model never sees them.
PRIVATE_SKILLS = os.path.join(AGENT, "private-skills")
PRIVATE_SESS = os.path.join(AGENT, "sessions-private")   # chats that touched personal data
CLOUD_NOTE = ca.CLOUD_NOTE


def location_prompt(local):
    """Local models only: where the device is, as an extra system prompt file
    (rounded to ~100 m so it stays the same, and the prompt cache with it,
    while you stand still). Cloud turns get no location at all."""
    loc = voice.here() if local else None
    if not loc:
        if local:                                # no fix any more: don't leave an old one lying around
            for p_ in (LOCATION_FILES[0] % os.getuid(), LOCATION_FILES[1]):
                try:
                    os.remove(p_)
                except OSError:
                    pass
        return None
    lat, lon, acc, src = loc
    text = ("- Where this device is now: %.3f, %.3f%s (%s). Use it for local questions (weather, places, "
            "sunset, distances); don't read it out unless asked.\n" % (
                lat, lon, " +-%d m" % acc if acc else "", "GPS fix" if src == "gps" else "the user's set location"))
    base = ""
    if os.path.exists(APPEND):
        with open(APPEND) as f:
            base = f.read()
    path = LOCATION_FILES[0] % os.getuid()
    if not os.path.isdir(os.path.dirname(path)):
        path = LOCATION_FILES[1]
    want = base.rstrip() + "\n" + text
    try:
        with open(path) as f:
            if f.read() == want:
                return path
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        f.write(want)
    os.chmod(path + ".tmp", 0o600)
    os.replace(path + ".tmp", path)
    return path


def cloud_extra_hide():
    """Hidden from a cloud turn on top of cp0agent.CLOUD_HIDE (pi's private
    dirs + the config's [privacy] cloud_hide): where we are, and the token
    files of the backends (a local model's key is no business of a cloud one)."""
    toks = [cpp.expand(e.get("token_file")) for e in cpp.model_entries() if e.get("token_file")]
    return [LOCATION_FILES[0] % os.getuid(), LOCATION_FILES[1], voiceapi.TOKEN_FILE] + toks


CACHE = os.path.join(HOME, ".cache/cp0-agent")       # shots + voice, not synced
LOCATION_FILES = ("/run/user/%d/cp0-agent-system.md", os.path.join(CACHE, "system.md"))   # local turns only
CAMERA_DIR = os.path.join(os.path.dirname(HERE), "camera")
SECRET_TOOL = os.path.join(HOME, ".local/bin/cp0-secret")
# Headless runs fake pi/mic/STT, unless AGENT_REAL=1 (scripted tests on the device).
FAKE = (bool(cp0.HEADLESS) and os.environ.get("AGENT_REAL") != "1") or os.environ.get("AGENT_FAKE") == "1"
PHOTO_PX = 768                                       # longest side sent to the model
KEEP_FILES = 30                                      # shots/recordings kept in CACHE
RATE = 16000                                         # mic sample rate (Whisper's)
MAX_TALK = 60                                        # seconds; then it stops by itself
STT_PROMPT = "Cardputer, sitrep, Tailscale, Wi-Fi, Bluetooth, Home Assistant, nmap, SDR, NFC."
MAX_TURN = 300                                       # pi stops at the next step after this (s)
MAX_STEPS = 25                                       # tool calls per turn (pi-rust's default: 50)
CLOUD_STALL = 40                                     # cloud model silent this long before starting: retry once
BUSY_AFTER = 15                                      # no word from a local model this long: say so
AGENT_NAME = "agent"                                 # how the assistant names itself to the user (the
#                                                      model it runs on shows in the title, top-right)
# Levels. The Zero's mic sits at about -78 dBFS in a quiet room (ADC 0 dB, PGA
# +24 dB, ALC off) and opens with a pop. The meter spans -80..-20 dBFS.
FLOOR_DB, TOP_DB = -80.0, -20.0
HEARD_DB = -58.0                                     # a chunk this loud counts as "hearing you"
HEARD = (HEARD_DB - FLOOR_DB) / (TOP_DB - FLOOR_DB)  # the same on the meter's 0..1 scale
QUIET_PEAK = 60                                      # take peak below this (-55 dBFS) = only room noise
POP = 0.1                                            # s dropped where the mic opens
MODES = ("type", "dictate", "talk")
MODE_FILE = os.path.join(HOME, ".config/cp0/agent.json")
# Hands-free (talk mode, shift+space): the mic stays open and a small voice
# detector starts takes. Tuned to this mic: ~-78 dBFS in a quiet room.


def num_setting(name, default, cast=float, lo=None, hi=None):
    """A numeric setting; a value that isn't a number (or is out of range)
    falls back to the default instead of stopping the app from opening."""
    try:
        v = cast(cp0.setting(name, "") or default)
    except (TypeError, ValueError):
        return default
    if v != v or (lo is not None and v < lo) or (hi is not None and v > hi):   # NaN or out of range
        return default
    return v


HF_SILENCE = num_setting("AGENT_HF_SILENCE", 0.9, lo=0)   # s of quiet that ends a take
HF_MIN_SPEECH = 0.4                                  # s of voice a take needs, else it was noise
HF_PREROLL = 0.3                                     # s kept from before the voice started
FOLLOWUP = 5.0                                       # talk: s to wait for a follow-up after an answer
TALK_SPEAK = 1200                                    # talk: at most this much of pi's answer is read out
ACK = "On it."

# chat layout
CHAT_TOP, CHAT_BOT = 28, 124
INPUT_Y, HINT_Y = 129, H - 15
LINE_H, SIZE = 16, 13
THUMB_H = 48                                         # photo in the chat; 72 while you ask


# ---------------------------------------------------------------- models
_read_json = ca._read_json
short_name = ca.short_name
server_busy = ca.server_busy
tool_label = ca.tool_label
clean = ca.clean


def load_models():
    """{'provider/id': {...}} from ~/.pi/agent/models.json (cp0agent), each
    with what the config says about it (cp0providers.describe): its label
    ("qwen · compute"), local or cloud, sees images, has tools, can be woken."""
    out = ca.load_models()
    for k, m in out.items():
        d = cpp.describe(k, m)
        m.update(local=not d["cloud"], image=bool(d["vision"]), tools=bool(d["tools"]),
                 label="%s · %s" % (d["label"], d["place"]), wakes=d["wakes"] or bool(d["status_url"]))
    return out


def toggle_list(models):
    return ca.toggle_list(models, "AGENT_MODELS")


def reachable(m):
    return ca.reachable(m)


def turn_model(turn):
    return getattr(turn, "model_key", None)


def model_label(m, key=None):
    """A model as the user names it: "label · place" ("qwen · compute", "glm · cloud")."""
    if not m:
        return None
    return m.get("label") or "%s · %s" % (short_name(key or m.get("id", "")), "local" if m.get("local") else "cloud")


def label_of(m, key=None):
    return (model_label(m, key) or short_name(key)).split(" · ")[0]


def place_of(m, key=None):
    return (model_label(m, key) or "").split(" · ")[-1] or "its server"


def _prune():
    try:
        files = sorted((os.path.join(CACHE, f) for f in os.listdir(CACHE)
                        if os.path.isfile(os.path.join(CACHE, f))), key=os.path.getmtime)
        for f in files[:-KEEP_FILES]:
            os.remove(f)
    except OSError:
        pass


def _stamp(ext):
    os.makedirs(CACHE, exist_ok=True)
    return os.path.join(CACHE, time.strftime("%Y%m%d-%H%M%S") + ext)


def thumb(path, h):
    from PIL import Image
    im = Image.open(path).convert("RGB")
    im.thumbnail((h * 4, h))
    return im


# ---------------------------------------------------------------- camera
def take_photo(app):
    """Full-screen viewfinder. Returns the saved (shrunk) JPEG path, or None."""
    from PIL import Image
    if CAMERA_DIR not in sys.path:
        sys.path.insert(0, CAMERA_DIR)
    try:
        import camera as C
    except Exception as e:  # noqa: BLE001
        app.message("the camera app isn't installed (%s)" % e, title="camera")
        return None
    app.busy("starting the camera...")
    cam = C.Camera(preview_size=(W, H)).start()
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            for k in app.keys(1.0 / 12, raw=True):
                if k.name == "esc":
                    return None
                if k.name in ("space", "enter", "tab"):
                    app.busy("taking the photo...")
                    cp0.tone(1600, 40)
                    try:
                        full = cam.snap(look="color", path=_stamp("-full.jpg"))
                    except Exception as e:  # noqa: BLE001  no camera / capture failed
                        app.message("no photo: %s" % e, title="camera")
                        continue
                    im = Image.open(full).convert("RGB")
                    im.thumbnail((PHOTO_PX, PHOTO_PX))
                    out = full.replace("-full.jpg", ".jpg")
                    im.save(out, "JPEG", quality=85)
                    os.remove(full)
                    _prune()
                    return out
            app.clear()
            try:
                app.image(cam.preview(), 0, 0)
            except Exception:  # noqa: BLE001  a bad frame must not kill the UI
                pass
            app.rect(0, H - 20, W, 20, fill=cp0.BLACK)
            app.text(8, H - 17, "space take it · esc back" + ("" if cam.real else " · (sample scene)"),
                     size=11, color=cp0.WHITE)
            app.show()
    finally:
        app.esc_quits = old
        cam.close()
    return None


# Talk mode: a spoken question about what's in front of the camera.
VISUAL = re.compile(r"\b(what('s| is) this\b(?! (song|music|track|tool|app|mode))|"
                    r"what('s| is) (that|it|here)\W*$|what('s| is) in front of me|what am i (looking at|holding)|"
                    r"what do you see|what can you see|read (this|that|it)( out)?\b|what does (this|that|it) say|"
                    r"describe (this|that|what i)|look at (this|that)|identify (this|that)|"
                    r"what kind of \w+ is (this|that)|take a (photo|picture|pic)\b)", re.I)
LOOK = "Let me look."
# The frame EarlyCam takes for a spoken "what is this": shrunk to PHOTO_PX and
# attached to a pi turn like a tab photo (every model in the list sees).
FRAME = (896, 672)


def _jpeg(im, px=None):
    import io
    if px and max(im.size) > px:
        im = im.copy()
        im.thumbnail((px, px))
    b = io.BytesIO()
    im.convert("RGB").save(b, "JPEG", quality=80)
    return b.getvalue()


class EarlyCam:
    """The camera, opened in the background as soon as it might be needed (a
    talk take starts), so a photo question finds it running with exposure
    settled: opening takes ~1.8 s and settling ~0.8 s, the frame then 0.1 s.
    Costs ~23 MB and ~12% CPU while open; closed again as soon as the words
    turn out not to be about something to look at. Nothing is saved."""

    def __init__(self):
        self.cam, self.err = None, None
        self._ready = threading.Event()
        self._closed = False
        self._lock = threading.Lock()
        threading.Thread(target=self._open, daemon=True).start()

    def _open(self):
        try:
            if CAMERA_DIR not in sys.path:
                sys.path.insert(0, CAMERA_DIR)
            import camera as C
            cam = C.Camera(preview_size=FRAME).start()
            with self._lock:
                if self._closed:
                    cam.close()
                else:
                    self.cam = cam
        except Exception as e:  # noqa: BLE001
            self.err = "%s: %s" % (type(e).__name__, str(e)[:60])
        finally:
            self._ready.set()

    def grab(self, timeout=6):
        """One color frame (PIL image), exposure settled. Raises if the camera won't."""
        if not self._ready.wait(timeout) or self.cam is None:
            raise RuntimeError(self.err or "the camera didn't open")
        cam = self.cam
        if getattr(cam, "failed", None):          # never hand the model a black/sample frame
            raise RuntimeError(cam.failed)
        if cam.real:
            with cam._io:
                cam._settle(2.0)
        im = cam.preview(look="color")
        if not hasattr(im, "save"):
            from PIL import Image
            im = Image.open(im)
        return im.convert("RGB")

    def close(self):
        def run():
            with self._lock:
                self._closed = True
                cam, self.cam = self.cam, None
            if cam is not None:
                cam.close()
        threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------- voice
def _mic_cmd(allow_bt=True):
    """(command, kind): the mic picked fresh for this take, so a headset that
    connected since is used. A bonded Bluetooth headset first (only with
    allow_bt and the shell's headphones switch on), then a USB mic, then the
    built-in one. kind is "bt", "usb" or "builtin"."""
    cmd = voiceapi.mic_cmd(RATE, allow_bt=allow_bt)
    return cmd, (voiceapi.LAST_SOURCE if cmd else "builtin")


def hands_free_bt():
    """Hands-free may listen through a Bluetooth headset: off unless opted in
    (/btmic, or AGENT_HANDS_FREE_BT=1). It keeps the headset in its 8 kHz call
    profile for as long as hands-free listens, so music through it drops to
    call quality the whole time."""
    return (cp0.setting("AGENT_HANDS_FREE_BT") == "1"
            or bool(_read_json(MODE_FILE, {}).get("hands_free_bt")))


class HandsFree:
    """Talk mode without hands: the mic stays open and a light voice detector
    (20 ms frames: level against a tracked room floor, plus a spectral check
    that turns away hiss, fans and clicks) says when someone starts talking.
    It only listens while .armed (the app is idle and silent: half-duplex, so
    it never hears its own voice). On a voice onset it sets .onset and keeps
    everything from HF_PREROLL before it, so the first word isn't cut; the
    app then attach()es a take, which gets those frames and what follows.
    .last_voice / .voiced tell the app when the take has ended and whether
    it was speech at all. AGENT_FAKE_MIC=file.wav feeds a file in at real
    time (then room noise), for tests. Nothing is written anywhere."""

    FRAME = 640                                  # 20 ms of 16 kHz s16

    def __init__(self):
        import collections
        self.armed = False
        self.onset = False
        self.err = None
        self.level = 0.0
        self.floor = -78.0                       # the room, dBFS; follows it slowly while armed
        self.last_voice = 0.0
        self.voiced = 0.0                        # s of voice frames in the current take
        self._take = None
        self._pending = None
        self._pre = collections.deque(maxlen=int(HF_PREROLL / 0.02))
        self._recent = collections.deque(maxlen=6)
        self._lock = threading.Lock()
        self._stop = False
        self._p = None
        self._file = None
        self.source = "builtin"                  # where it listens: "bt", "usb" or "builtin"
        fake_mic = os.environ.get("AGENT_FAKE_MIC")
        if fake_mic:
            try:
                with wave.open(fake_mic) as w:
                    self._file = w.readframes(w.getnframes())
            except Exception as e:  # noqa: BLE001
                self.err = "AGENT_FAKE_MIC: %s" % e
        elif not FAKE:
            # chosen each time it opens; a Bluetooth mic only with the opt-in
            # (no key press means nothing tells you a headset is listening)
            cmd, self.source = _mic_cmd(allow_bt=hands_free_bt())
            if not cmd:
                self.err = "no pw-record or arecord here"
            else:
                try:
                    self._p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                except Exception as e:  # noqa: BLE001
                    self.err = "mic: %s" % e
        threading.Thread(target=self._run, daemon=True).start()

    def _read(self, pos):
        import numpy as np
        if self._file is not None or self._p is None:
            self._t0 = getattr(self, "_t0", None) or time.time()
            time.sleep(max(0.0, self._t0 + (pos + self.FRAME) / 32000.0 - time.time()))   # real time
            data = self._file[pos:pos + self.FRAME] if self._file is not None else b""
            if len(data) < self.FRAME:           # after the file (or no mic at all): room noise
                data = (np.random.randn(self.FRAME // 2) * 4).astype("<i2").tobytes()
            return data
        return self._p.stdout.read(self.FRAME)

    @staticmethod
    def frame_info(a):
        """(dBFS, high-band ratio) of one frame. The ratio is rms of the first
        difference over rms: ~1.4 for hiss and clicks, well under 1 for voice."""
        import math
        import numpy as np
        f = a.astype(np.float32)
        rms = float(np.sqrt(np.mean(f * f))) + 1.0
        hi = float(np.sqrt(np.mean(np.diff(f) ** 2))) + 1.0
        return 20 * math.log10(rms / 32768.0), hi / rms

    def _run(self):
        import numpy as np
        pos = 0
        while not self._stop:
            data = self._read(pos)
            pos += self.FRAME
            if not data:
                break
            a = np.frombuffer(data[:len(data) // 2 * 2], "<i2")
            if not len(a):
                continue
            db, hfr = self.frame_info(a)
            self.level = max(0.0, min(1.0, (db - FLOOR_DB) / (TOP_DB - FLOOR_DB)))
            voice_ = db > max(self.floor + 10, -64) and hfr < 1.1
            near = db > max(self.floor + 6, -68) and hfr < 1.25        # softer word ends count too
            now = time.time()
            with self._lock:
                if self._take is not None:
                    self._take.put(data)
                    if near:
                        self.last_voice = now
                    if voice_:
                        self.voiced += 0.02
                elif self._pending is not None:  # voice started, the app hasn't taken it yet
                    self._pending.append(data)
                    if near:
                        self.last_voice = now
                    if voice_:
                        self.voiced += 0.02
                    if not self.armed or len(self._pending) > 150:     # it moved on: forget it
                        self._reset()
                elif self.armed:
                    self._pre.append(data)
                    self._recent.append(voice_)
                    if not voice_:
                        self.floor += (db - self.floor) * (0.05 if db < self.floor else 0.002)
                        self.floor = min(-45.0, max(-90.0, self.floor))
                    if sum(self._recent) >= 4:   # 80 ms of voice within 120 ms
                        self._pending = list(self._pre)
                        self.voiced = sum(self._recent) * 0.02
                        self.last_voice = now
                        self.onset = True
                else:
                    self._reset()

    def _reset(self):
        self._pending, self.onset = None, False
        self._pre.clear()
        self._recent.clear()

    def attach(self):
        """Start a take: a queue that gets the pre-roll (if a voice started it)
        and every frame from now on, until detach()."""
        q = queue.Queue()
        with self._lock:
            for f in self._pending or []:
                q.put(f)
            if self._pending is None:            # a manual take (space): no pre-roll, fresh counts
                self.voiced, self.last_voice = 0.0, time.time()
            self._pending, self.onset = None, False
            self._take = q
        return q

    def detach(self):
        with self._lock:
            self._take = None
            self._reset()

    def close(self):
        self._stop = True
        self.armed = False
        if self._p is not None:
            self._p.terminate()
            try:
                self._p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._p.kill()
            self._p = None


class Recorder:
    """Mic -> 16 kHz mono PCM in memory (never written to the card), with a
    live level for the meter. AGENT_FAKE_MIC=file.wav plays a recording in as
    if spoken (then silence), for tests without a voice."""

    def __init__(self, sink=None, source=None):
        self.sink = sink          # gets each chunk as it's recorded (a StreamTake), after the opening pop
        self.source = source      # a HandsFree mic that's already open (no pop, pre-roll included)
        self.pcm = bytearray()
        self.level = 0.0          # 0..1 for the meter
        self.history = []         # one level per 50 ms chunk, for the waveform
        self.heard = 0.0          # when the level last crossed HEARD
        self.speech = 0.0         # s of chunks at or above HEARD
        self.span = None          # [first, last] byte offsets of heard chunks
        self.peak = 0
        self.top_db = FLOOR_DB    # loudest 50 ms chunk
        self.floor_db = 0.0       # quietest 50 ms chunk: the room
        self.ready = None         # when the mic delivered its first sound (~0.25-0.4 s after start)
        self.t0 = time.time()
        self.t_end = None         # when the take stopped
        self.err = None
        self._stop = False
        self._p = None
        self._file = None
        self._src = None
        self.kind = "builtin"     # where this take records: "bt", "usb" or "builtin"
        cmd = None
        fake_mic = os.environ.get("AGENT_FAKE_MIC")
        if source is not None:
            self._src = source.attach()
            self.kind = source.source
        elif fake_mic:
            try:
                with wave.open(fake_mic) as w:
                    self._file = w.readframes(w.getnframes())
            except Exception as e:  # noqa: BLE001
                self.err = "AGENT_FAKE_MIC: %s" % e
        elif not FAKE:
            cmd, self.kind = _mic_cmd()          # fresh for every take
            if not cmd:
                self.err = "no pw-record or arecord here"
        if cmd:
            try:
                self._p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except Exception as e:  # noqa: BLE001
                self.err = "mic: %s" % e
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def seconds(self):
        return time.time() - self.t0

    def _run(self):
        import math
        import numpy as np
        pos = 0
        pop = 0 if self._src is not None or self.kind == "bt" else POP   # a headset has no codec pop
        while not self._stop:
            if self._src is not None:             # hands-free: frames from the mic that's already open
                try:
                    data = self._src.get(timeout=0.2)
                except queue.Empty:
                    continue
                a = np.frombuffer(data[:len(data) // 2 * 2], "<i2")
            elif self._file is not None:          # AGENT_FAKE_MIC: the file in real time, then quiet
                time.sleep(0.05)
                data = self._file[pos:pos + 1600] or b"\0" * 1600
                pos += 1600
                a = np.frombuffer(data[:len(data) // 2 * 2], "<i2")
            elif self._p is None:                 # fake mic: a quiet wobble
                time.sleep(0.05)
                a = (np.sin(np.arange(800) / 9.0) * 3000 * (0.5 + 0.5 * math.sin(time.time() * 3))).astype("<i2")
                data = a.tobytes()
            else:
                data = self._p.stdout.read(1600)  # 50 ms
                if not data:
                    break
                a = np.frombuffer(data[:len(data) // 2 * 2], "<i2")
                # A headset's mic sends silence while its call link starts
                # (profile switch, then SCO, ~0.5-1 s): not listening yet, so
                # LISTENING and the cue wait for real sound and no word is cut.
                if (self.ready is None and self.kind == "bt" and not voiceapi.bt_settled(data)
                        and time.time() - self.t0 < voiceapi.BT_SETTLE_MAX):
                    continue
            if self.ready is None:
                self.ready = time.time()          # only now is it really listening
            if len(self.pcm) < MAX_TALK * RATE * 2 + 32000:
                self.pcm += data[:len(data) // 2 * 2]
            end = len(self.pcm)
            if not len(a) or end <= pop * RATE * 2:
                continue                          # the mic's opening pop
            if self.sink is not None:
                try:
                    self.sink(data[:len(data) // 2 * 2])
                except Exception:  # noqa: BLE001  (the stream is only a head start; the copy here stays)
                    self.sink = None
            pk = int(np.abs(a.astype(np.int32)).max())
            self.peak = max(self.peak, pk)
            rms = float(np.sqrt(np.mean(a.astype(np.float32) ** 2))) + 1.0
            db = 20 * math.log10(rms / 32768.0)    # about -90 .. 0
            self.top_db, self.floor_db = max(self.top_db, db), min(self.floor_db, db)
            self.level = max(0.0, min(1.0, (db - FLOOR_DB) / (TOP_DB - FLOOR_DB)))
            self.history.append(self.level)
            del self.history[:-400]
            if db >= HEARD_DB:
                self.heard = time.time()
                self.speech += len(a) / float(RATE)
                if self.span is None:
                    self.span = [end - len(a) * 2, end]
                self.span[1] = end

    def stop(self):
        """Stop and return the take as WAV bytes: all of it but the opening pop
        (cutting it down to the loud parts lost quiet words). Only a long quiet
        tail, which just a silence auto-stop leaves, is shortened."""
        self._stop = True
        self.t_end = time.time()
        if self.source is not None:
            self.source.detach()
        if self._p is not None:
            self._p.terminate()
            try:
                self._p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._p.kill()
        self._t.join(timeout=2)
        start, end = (0 if self._src is not None or self.kind == "bt" else int(POP * RATE) * 2), len(self.pcm)
        if self.span and end - self.span[1] > RATE * 2:
            end = self.span[1] + int(0.6 * RATE) * 2
        self.sent = max(0, end - start) / 2.0 / RATE
        return bytes(self.pcm[start:end])         # raw PCM; level_up() makes the WAV if it's needed

    def stats(self):
        """What a take was like, for the takes log and the reason a take gave nothing."""
        return {"secs": round(self.seconds(), 1), "sent": round(getattr(self, "sent", 0), 1),
                "mic_ms": round((self.ready - self.t0) * 1000) if self.ready else None,
                "peak_db": round(20 * math.log10(max(1, self.peak) / 32768.0)),
                "loudest_db": round(self.top_db), "room_db": round(self.floor_db),
                "speech_s": round(self.speech, 1)}

    def cancel(self):
        self.stop()
        self.pcm = bytearray()


def level_up(pcm, rate=RATE):
    """16 kHz mono PCM -> WAV bytes, a quiet take raised to about -3 dBFS
    (at most 20x).
    Whisper servers run a voice detector that drops quiet speech whole; a take
    peaking near 2000/32768 came back empty until it was levelled. (Same as
    home/voice.py.)"""
    import io
    import numpy as np
    a = np.frombuffer(pcm[:len(pcm) // 2 * 2], "<i2").astype(np.float32)
    if len(a):
        g = min(40.0, 0.7 * 32767 / max(1.0, float(np.abs(a).max())))
        a = np.clip(a * g, -32767, 32767)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(a.astype("<i2").tobytes())
    return out.getvalue()


_STT_DOWN = {}                                      # url -> until when it's skipped
_STT = {}                                           # url -> requests.Session (kept alive)


def transcribe(wav, api=None):
    """WAV bytes -> text. The voice front's /transcribe first (its fast GPU
    Whisper, its own fallback); if the front can't be reached, AGENT_STT_URL,
    which may list several servers: the first that answers wins; one that
    fails is skipped for two minutes."""
    if FAKE:
        time.sleep(0.6)
        return os.environ.get("AGENT_FAKE_SAID", "what is this"), "fake"
    if api is not None and api.usable() and not api.down():
        try:
            return unhallucinate(api.transcribe(wav)), "front/%s" % api.stt_engine
        except Exception:  # noqa: BLE001  (the front is down or failed: our own Whisper)
            if not cpp.voice().get("stt_url"):
                raise
    import requests
    urls = [u.strip() for u in (cpp.voice().get("stt_url") or "").split(",") if u.strip()]
    models = [m.strip() for m in (cpp.voice().get("stt_model") or "").split(",")]
    # Whisper's prompt: words it would otherwise mishear ("sit-trap", "Alpha").
    # Your own names (servers, rooms) go in AGENT_STT_PROMPT in the settings file.
    prompt = cp0.setting("AGENT_STT_PROMPT", STT_PROMPT)
    live = [u for u in urls if _STT_DOWN.get(u, 0) < time.time()] or urls[-1:]
    err = None
    for i, url in enumerate(live):
        data = {"prompt": prompt, "language": "en"}
        model = models[urls.index(url)] if urls.index(url) < len(models) else models[-1]
        if model:
            data["model"] = model
        s = _STT.setdefault(url, requests.Session())
        try:
            r = s.post(url, files={"file": ("voice.wav", wav, "audio/wav")}, data=data,
                       timeout=(2, 30 if i < len(live) - 1 else 120))
            r.raise_for_status()
            return unhallucinate(r.json().get("text") or ""), re.sub(r"^\w+://", "", url).split("/")[0]
        except Exception as e:  # noqa: BLE001
            err = e
            if len(urls) > 1:
                _STT_DOWN[url] = time.time() + 120
    raise err or RuntimeError("no AGENT_STT_URL")


# What Whisper makes up from silence or noise at the end of a take ("Go to
# www.example.com for more", "Thanks for watching"): such sentences are dropped.
HALLUCINATED = re.compile(r"www\.|\bsubscribe\b|thanks? (you )?for watching|subtitles? by|"
                          r"transcri(bed|ption) by|amara\.org", re.I)


def unhallucinate(text):
    keep = [p_ for p_ in re.split(r"(?<=[.?!])\s+", (text or "").strip()) if not HALLUCINATED.search(p_)]
    return " ".join(keep).strip()


def take_job(stream, pcm, api):
    """A finished take -> (text, engine): the streamed transcript if the
    stream worked, else the copy in memory goes the old way."""
    if stream is not None:
        stream.end()
        try:
            text, engine = stream.result(25)
            return unhallucinate(text), "front/%s, streamed" % engine
        except Exception as e:  # noqa: BLE001
            if os.environ.get("AGENT_TALK_LOG") == "1":
                sys.stderr.write("talk: the streamed take failed (%s), sending the copy\n" % e)
    return transcribe(level_up(pcm), api if api is not None and not api.down() else None)


def grab_frame(cam, photo):
    """The photo for a spoken "what is this": the tab photo if there is one,
    else a frame from the camera opened while you talked. -> path."""
    if photo:
        return photo
    if cam is None:
        cam = EarlyCam()
    try:
        im = cam.grab()
    finally:
        cam.close()
    im.thumbnail((PHOTO_PX, PHOTO_PX))
    os.makedirs(CACHE, exist_ok=True)
    path = _stamp(".jpg")
    im.save(path, "JPEG", quality=85)
    return path


def warm_stt():
    """Open the STT connection ahead of the first take (talk/dictate mode)."""
    if FAKE:
        return
    import requests
    for url in [u.strip() for u in (cpp.voice().get("stt_url") or "").split(",") if u.strip()][:1]:
        try:
            _STT.setdefault(url, requests.Session()).get(re.sub(r"/v1/.*$", "/health", url), timeout=3)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- text
def speakable(text, limit=700):
    """What to say out loud: no bullets, URLs or code, at most `limit` chars,
    cut at a sentence end."""
    t = clean(text)
    t = re.sub(r"https?://\S+", "a link", t)
    t = t.replace("• ", "").replace("\n", " ")
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = max(t.rfind(". ", 0, limit), t.rfind("? ", 0, limit), t.rfind("! ", 0, limit))
        t = t[:cut + 1] if cut > 80 else t[:limit]
    return t


# ---- talk mode only: answers written for the ear
TALK_HINT = ("[voice] (talk mode: use your tools exactly as you would for a typed question (check, don't guess); "
             "only the answer's form changes: it shows as text and is read aloud in full. Answer every part of the "
             "question in short spoken sentences, as you'd say them: plain words, no lists, markdown, symbols, "
             "URLs or addresses, numbers as people say them. Keep it brief; code or tables only if asked.) ")
_UNITS = [(r"dBm", "d B m"), (r"dB", "decibels"), (r"GHz", "gigahertz"), (r"MHz", "megahertz"),
          (r"kHz", "kilohertz"), (r"Hz", "hertz"), (r"GB", "gigabytes"), (r"MB", "megabytes"),
          (r"KB|kB", "kilobytes"), (r"mAh", "milliamp hours"), (r"mA", "milliamps"), (r"mV", "millivolts"),
          (r"V", "volts"), (r"W", "watts"), (r"ms", "milliseconds"), (r"km", "kilometers"),
          (r"°C", "degrees Celsius"), (r"°F", "degrees Fahrenheit"), (r"°", "degrees"), (r"%", " percent")]
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")


def for_ear(text):
    """A text answer made fit to read aloud: no markdown, links, addresses or
    emoji, symbols and units as words."""
    t = clean(text)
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
    """Talk mode: what to say of an answer: all of its prose, list items as
    sentences, for the ear; code blocks and tables stay on screen only. Cut
    at a sentence end past `limit` (the screen keeps the rest)."""
    t = re.sub(r"```.*?(```|$)", "", text or "", flags=re.S)           # code: on screen only
    keep = []
    for line in t.split("\n"):
        s_ = line.strip()
        if s_.startswith("|") or re.fullmatch(r"[-=*_ ]{3,}", s_ or "x"):   # tables, rules
            continue
        s_ = re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", s_)                       # a list item reads as a sentence
        if s_ and not re.search(r"[.!?:;,]$", s_):
            s_ += "."
        keep.append(s_)
    t = for_ear("\n".join(keep)) or for_ear(text)
    if len(t) > limit:
        cut = max(t.rfind(". ", 0, limit), t.rfind("? ", 0, limit), t.rfind("! ", 0, limit))
        t = t[:cut + 1] if cut > 60 else t[:limit]
    return t


def sentences(t):
    """Chunks to synthesise: the first sentence alone (so speech starts fast),
    then groups of about 200 characters."""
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
class Speaker:
    """Reads a reply aloud: through the voice front's /speak (the fast GPU
    voice, sentence by sentence), else a TTS server (AGENT_TTS_URL, OpenAI
    /v1/audio/speech, e.g. Kokoro on speaches). Each chunk is queued on one
    player as soon as it's made, so the next is being made while the last one
    plays."""

    def __init__(self, text, lead=None, api=None):
        self.text = text
        self.stopped = False
        self.playing = True
        self.err = None
        self.player = voice.Player(fake=FAKE)
        if lead:                                     # a ready-made clip first ("on it"): (format, bytes)
            self.player.feed(*lead)
        threading.Thread(target=self._run, args=(text, api), daemon=True).start()

    def _run(self, text, api):
        # text: a string, or an iterator of pieces still being written (each
        # piece is said as soon as it's there, on the same gapless player)
        for piece in ([text] if text is None or isinstance(text, str) else text):
            if self.stopped:
                break
            self._say(piece, api)
        self.player.close()
        while self.player.playing and not self.stopped:
            time.sleep(0.05)
        self.playing = False

    def _say(self, text, api):
        if text and api is not None and api.usable() and not api.down() and not FAKE:
            started = self.player.started
            try:
                api.speak(text, self.player, stop=lambda: self.stopped)
                text = None
            except Exception:  # noqa: BLE001
                if self.player.started != started:   # half said: don't start over
                    text = None
        try:
            for chunk in sentences(text) if text else []:
                if self.stopped:
                    break
                wav = tts(chunk)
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


_TTS = {}


def tts(text):
    """One chunk of speech as WAV bytes from AGENT_TTS_URL (None when faked)."""
    if FAKE:
        time.sleep(0.2)
        return voice.silence_wav(0.4)
    import requests
    body = {"input": text, "response_format": "wav"}
    for key, name in (("model", "tts_model"), ("voice", "tts_voice")):
        v = cpp.voice().get(name)
        if v:
            body[key] = v
    r = _TTS.setdefault("s", requests.Session()).post(cpp.voice().get("tts_url"), json=body, timeout=(3, 60))
    r.raise_for_status()
    return r.content


# ---------------------------------------------------------------- pi
def _post_quietly(url, entry):
    try:
        import requests
        tok = cpp.token_for(entry)
        requests.post(url, headers={"Authorization": "Bearer " + tok} if tok else {}, timeout=(3, 8))
    except Exception:  # noqa: BLE001
        pass


def _fake_turn(turn):
    """Headless previews: a scripted run."""
    t0 = time.time()
    while turn.queued and not turn.cancelled and time.time() - t0 < 6:
        time.sleep(0.1)                          # AGENT_FAKE_BUSY: sit in the "queue"
    if turn.cancelled:
        return
    for st in ("thinking", "running bash ls ~/Pictures", "writing"):
        turn.status = st
        if st.startswith("running"):
            turn.tools.append("bash: ls ~/Pictures")
        time.sleep(0.4)
    turn.text = ("**Fake reply.** I can see a test scene with a few shapes on it.\n\n"
                 "- a sun\n- some blocks\n\nAsk me `more` for detail.")


def Turn(session, model, prompt, photo, stall=None, local=False):
    """One pi turn (cp0agent.Turn, shared with the arduino app) with this app's
    extras: local turns get where we are in their system prompt, cloud turns
    don't and can't read it; a gemma turn through the voice front's proxy
    gets the device token in its own environment only."""
    try:
        where = location_prompt(local)
    except OSError:
        where = None
    env = cpp.turn_env(model) if model else {}       # that model's own key, in its own turn only
    tools = None if (cpp.model_entry(model) or {}).get("tools", True) else "none"
    t = ca.Turn(session, model, prompt, photo=photo, local=local, stall=stall, tools=tools,
                system=where or None, env=env, extra_hide=cloud_extra_hide(), fake=_fake_turn,
                max_time=num_setting("AGENT_MAX_TIME", MAX_TURN, int, lo=1),
                max_steps=num_setting("AGENT_MAX_STEPS", MAX_STEPS, int, lo=1))
    t.model_key = model
    return t


def set_secret(app, name):
    """/secret NAME: hidden entry, stored by cp0-secret's own code. Never shown."""
    if not re.match(r"^[A-Za-z0-9_.-]{1,40}$", name):
        return "secret names are letters, digits, . _ -"
    val = app.input("value for %s (hidden, never sent to pi)" % name, secret=True)
    if not val:
        return "(not saved)"
    if FAKE:
        return "saved %s" % name
    try:
        from importlib.machinery import SourceFileLoader
        mod = SourceFileLoader("cp0_secret", SECRET_TOOL).load_module()
        d = mod.load()
        d[name] = val
        mod.save(d)
        return "saved %s" % name
    except Exception as e:  # noqa: BLE001
        return "couldn't save: %s" % type(e).__name__


# ---------------------------------------------------------------- the app
class Chat:
    def __init__(self, app):
        self.app = app
        self.models = load_models()
        self.toggles = toggle_list(self.models)
        self.model = self.toggles[0] if self.toggles else None    # Qwen: the default every time
        self.up = {}                   # model key -> reachable?
        self.why = {}                  # model key -> "asleep" / "gaming" / "offline" when it isn't
        self.waking = None             # a message held while the PC wakes for gemma: {prompt, photo, t0}
        self.entries = []              # {"who": you|pi|note, "text", "thumb"}
        self.buf = []
        self.photo = None
        self.photo_thumb = None
        self.photo_draft = None        # bigger preview while you ask about it
        self.spoken = False            # buf came from the mic
        self.state = "idle"            # idle | rec | stt | think
        self.rec = None
        self.job = None
        self.turn = None
        self.pi_entry = None
        self.anchor = None             # entry to scroll to on the next draw
        self._flash = None             # (hint text, until)
        self.last_history = []
        self.send_after_stt = False
        self.scroll = 0                # px up from the bottom
        self.session = self.new_session()
        self.stt = bool(FAKE or cpp.voice().get("stt_url"))
        self.tts = bool(FAKE or cpp.voice().get("tts_url"))
        # off (default): voice in, text out. auto: answers to spoken questions
        # are spoken. always: every answer. /speak changes it for this session.
        self.speak_mode = (cp0.setting("AGENT_SPEAK", "off") or "off").lower()
        self.speaker = None
        self.turn_spoken = False
        self.user_scrolled = False
        self.awake = None
        self.handoff = None                      # model to resend a waiting question to
        self.private_chat = False                # this session used personal skills
        try:
            import awake
            self.awake = awake.KeepAwake("agent", "answering")
        except Exception:  # noqa: BLE001  (no SDK module / no bus: the screen may sleep, pi keeps going)
            pass
        # input modes (ctrl): type | dictate | talk
        self.api = voice.Api(fake=FAKE)
        self.stt = self.stt or self.api.usable()       # the front transcribes and speaks too
        self.tts = self.tts or self.api.usable()
        self.talk_turn = False                   # the pi turn running came from talk mode
        self.followup = False                    # this take is the after-answer listen
        self.clips = {}                          # "On it." / "Let me look." -> (format, bytes), made once per run
        self.look_job = None                     # talk: the frame for a "what is this" being taken
        host = _read_json(MODE_FILE, {}).get("voice_host")
        if host in voiceapi.SPEECH_HOSTS:
            voiceapi.set_speech_host(host)       # where speech runs: the first [voice] host unless picked
        self._voice_hint = ("", 0.0)             # (text, until): "voice · pc" in the title, briefly
        self._voice_place = None
        self.hands = (cp0.setting("AGENT_HANDS_FREE") == "1"                  # talk mode: always listening
                      or bool(_read_json(MODE_FILE, {}).get("hands_free")))
        self.hf = None                           # the open mic + voice detector (HandsFree)
        self.hands_take = False                  # this take was started by the voice detector
        self._quiet_since = None
        self.silence = num_setting("AGENT_TALK_SILENCE", 0.0, lo=0)   # 0: only space ends a take
        self.takes = []                          # the last takes, in memory only (/takes)
        self.stream = None                       # the take being streamed to /transcribe
        self.early = None                        # the camera, opened while a talk take runs (EarlyCam)
        self._cued = False
        self._t_said = self._t_heard = time.time()
        self._pi_talk = None
        self.mode = self.load_mode()
        self.check_model()
        if not FAKE:
            threading.Thread(target=self.add_models, daemon=True).start()
        if self.mode != "type":
            self.enter_mode()

    # ---- helpers
    @staticmethod
    def new_session():
        os.makedirs(SESS_DIR, exist_ok=True)
        return os.path.join(SESS_DIR, "cp0-%s.jsonl" % uuid.uuid4().hex)

    def m(self):
        return self.models.get(self.model)

    def sees(self):
        return bool(self.m() and self.m()["image"])

    def has_camera(self):
        return os.path.isdir(CAMERA_DIR)

    def keep_awake(self, on):
        """Hold the screen on while pi is working, talking or listening."""
        if self.awake is None or cp0.HEADLESS:
            return
        try:
            self.awake.enable() if on else self.awake.disable()
        except Exception:  # noqa: BLE001
            pass

    def speaking(self):
        return bool(self.speaker and self.speaker.playing)

    def hush(self):
        if self.speaker:
            self.speaker.stop()
            self.speaker = None

    def last_reply(self):
        for e in reversed(self.entries):
            if e["who"] == "pi" and e["text"]:
                return e["text"]
        return None

    def flash(self, text, secs=2.5):
        self._flash = (text, time.time() + secs)

    def note(self, text):
        self.entries.append({"who": "note", "text": text})
        self.scroll = 0

    def add_models(self):
        """Models the config describes as plain OpenAI-compatible servers go
        into pi's models.json (cp0providers.ensure_pi_models); nothing is woken."""
        try:
            cpp.ensure_pi_models(MODELS_JSON)
        except OSError:
            return
        self.models = load_models()
        self.toggles = toggle_list(self.models)

    def wakes(self, key=None):
        """A model whose host may be asleep (the config gives it a status_url or wake)."""
        return bool((self.models.get(key or self.model) or {}).get("wakes"))

    def status(self, key, timeout=3):
        """"up" / "asleep" / "gaming" / "waking" / "offline", and remember it."""
        st = "up" if FAKE else cpp.model_status(key, timeout=timeout)
        if st is None:                           # pi's own provider: is its server there?
            st = "up" if reachable(self.models.get(key)) else "offline"
        self.up[key] = st == "up"
        self.why[key] = None if st == "up" else st
        return st

    def check_model(self, quiet=False):
        """Is the picked model's server up? Gemma: the PC may be asleep or in a game."""
        key = self.model
        if key is None or (key in self.up and not self.wakes(key)):
            return

        def run():
            self.status(key)
            if not self.up[key] and not quiet and not self.wakes(key):
                self.note("%s isn't answering right now · alt picks another model" % model_label(
                    self.models.get(key), key))
        threading.Thread(target=run, daemon=True).start()

    def switch_model(self, key, keep=True):
        if self.private_chat and not (self.models.get(key) or {}).get("local"):
            self.session = self.new_session()        # your notes/todos never go to a cloud model
            self.private_chat = False
            self.note("new chat: this one used your notes, so it stays with the local model")
        self.model = key                         # for this run: the first model is the default every time
        self.check_model()

    def drop_photo(self):
        self.photo, self.photo_thumb, self.photo_draft = None, None, None

    # ---- input modes
    def modes(self):
        """The modes this device can do: dictate needs STT, talk STT and the voice front
        (or at least TTS, then pi answers everything out loud)."""
        out = ["type"]
        if self.stt:
            out.append("dictate")
            if self.api.usable() or self.tts:
                out.append("talk")
        return out

    def show_voice_place(self, engines, always=False):
        """Flash where the voice engines run, if it's new (or always: entering talk mode)."""
        place = voice.voice_place(engines)
        if place and (always or place != self._voice_place):
            self._voice_hint = (place, time.time() + 4)
        if place:
            self._voice_place = place

    def picker(self):
        """shift+alt: the model, and in dictate/talk where speech runs, from
        one short list. A model that can't answer now says why, dimmed."""
        app = self.app
        rows = [("head", "model")] + [("model", k) for k in self.toggles]
        if self.mode != "type" and self.stt and self.api.usable() and len(voiceapi.SPEECH_HOSTS) > 1:
            rows += [("head", "voice")] + [("voice", h) for h in voiceapi.SPEECH_HOSTS]
        if not FAKE:
            for k in self.toggles:               # fresh availability while the list is up
                threading.Thread(target=self.status, args=(k, 2), daemon=True).start()
        pick = [i for i, r in enumerate(rows) if r[0] != "head"]
        cur = next((i for i in pick if rows[i] == ("model", self.model)), pick[0])
        old, app.esc_quits = app.esc_quits, False
        try:
            while app.running:
                app.clear()
                app.title("agent", right=model_label(self.m(), self.model) or "")
                y = CHAT_TOP - 2
                for i, (kind, v) in enumerate(rows):
                    if kind == "head":
                        app.text(10, y + 2, v, size=11, color=cp0.DIM)
                        y += 15
                        continue
                    if kind == "model":
                        text, chosen = model_label(self.models.get(v), v), v == self.model
                        why = self.why.get(v) if self.up.get(v) is False else None
                        side = {"offline": "off"}.get(why, why) or ""
                    else:
                        text, chosen, side = voiceapi.speech_label(v), v == voiceapi.SPEECH["host"], ""
                    on = i == cur
                    if on:
                        app.rect(4, y, W - 8, 17, fill=cp0.WHITE)
                    fg = cp0.BLACK if on else (cp0.MID if side else cp0.WHITE)
                    if chosen:                   # the one in use: a small dot
                        app.draw.ellipse((10, y + 6, 15, y + 11), fill=fg)
                    app.text(22, y + 1, text, size=13, color=fg)
                    if side:
                        app.text(10, y + 2, side, size=11, color=cp0.BLACK if on else cp0.DIM,
                                 align="right", width=W - 20)
                    y += 18
                app.show()
                for k in app.keys(0.3):
                    if k.name in ("up", "f", "k"):
                        cur = pick[(pick.index(cur) - 1) % len(pick)]
                    elif k.name in ("down", "x", "j"):
                        cur = pick[(pick.index(cur) + 1) % len(pick)]
                    elif k.name == "enter":
                        kind, v = rows[cur]
                        if kind == "model" and v != self.model:
                            self.switch_model(v)
                        elif kind == "voice" and v != voiceapi.SPEECH["host"]:
                            self.set_voice_host(v)
                        return
                    elif k.name in ("esc", "del"):
                        return
        finally:
            app.esc_quits = old

    def set_voice_host(self, host):
        """Where speech is heard and made, one of the config's [voice] hosts (kept in agent.json)."""
        voiceapi.set_speech_host(host)
        if not FAKE:
            try:
                d = _read_json(MODE_FILE, {})
                d["voice_host"] = voiceapi.SPEECH["host"]
                with open(MODE_FILE + ".tmp", "w") as f:
                    json.dump(d, f)
                os.replace(MODE_FILE + ".tmp", MODE_FILE)
            except OSError:
                pass
        self.clips = {}                          # "on it" again, in the new voice place
        self._voice_place = "voice · " + voiceapi.speech_label()
        self._voice_hint = (self._voice_place, time.time() + 3)
        if self.mode == "talk":
            self.enter_mode()

    def set_hands(self, on):
        """Hands-free on/off (talk mode; kept in agent.json)."""
        self.hands = on
        if not FAKE:
            try:
                d = _read_json(MODE_FILE, {})
                d["hands_free"] = on
                with open(MODE_FILE + ".tmp", "w") as f:
                    json.dump(d, f)
                os.replace(MODE_FILE + ".tmp", MODE_FILE)
            except OSError:
                pass
        self.flash("hands-free: just talk; shift+space turns it off" if on else "hands-free off: space to talk", 3)

    def set_hands_bt(self, on):
        """/btmic: may hands-free listen through a Bluetooth headset (agent.json)."""
        if not FAKE:
            try:
                d = _read_json(MODE_FILE, {})
                d["hands_free_bt"] = on
                with open(MODE_FILE + ".tmp", "w") as f:
                    json.dump(d, f)
                os.replace(MODE_FILE + ".tmp", MODE_FILE)
            except OSError:
                pass
        if self.hf is not None:                  # reopen it on the mic it may use now
            self.hf.close()
            self.hf = None
        self.flash("hands-free may use the bt mic: the headset stays in 8 kHz call quality while it listens"
                   if on else "hands-free uses the built-in mic; space talk still uses the bt mic", 4)

    def hands_free_tick(self):
        """Keep the open mic while hands-free talk mode is on, listening only
        when the app is idle and quiet (and 0.3 s after it stops speaking);
        start a take when it hears a voice."""
        want = self.hands and self.mode == "talk" and self.stt and self.app.running
        if not want:
            if self.hf is not None:
                self.hf.close()
                self.hf = None
            return
        if self.hf is None:
            self.hf = HandsFree()
            if self.hf.err:
                self.note("hands-free: " + self.hf.err)
                self.hf.close()
                self.hf, self.hands = None, False
                return
        now = time.time()
        # Opted in to the bt mic but listening elsewhere: every 5 s, while
        # nothing is being said, see whether a headset came; reopen on it.
        if (self.hf.source != "bt" and not self.hf.onset and self.hf._take is None
                and now - getattr(self, "_hf_bt_check", 0) > 5):
            self._hf_bt_check = now
            if hands_free_bt() and voiceapi.headset_mic():
                self.hf.close()
                self.hf = None
                return
        quiet = self.state == "idle" and not self.rec and not self.speaking() and not self.buf
        self._quiet_since = (self._quiet_since or now) if quiet else None
        self.hf.armed = quiet and now - self._quiet_since >= 0.3
        if self.hf.onset and self.hf.armed:
            self.start_talk(hands=True)

    def load_mode(self):
        m = _read_json(MODE_FILE, {}).get("mode") or cp0.setting("AGENT_MODE", "type")
        return m if m in self.modes() else "type"

    def set_mode(self, m):
        self.mode = m
        if not FAKE:
            try:
                os.makedirs(os.path.dirname(MODE_FILE), exist_ok=True)
                d = _read_json(MODE_FILE, {})
                d["mode"] = m
                with open(MODE_FILE + ".tmp", "w") as f:
                    json.dump(d, f)
                os.replace(MODE_FILE + ".tmp", MODE_FILE)
            except OSError:
                pass
        self.flash({"type": "type mode: space says it and sends it",
                    "dictate": "dictate: space, speak, space; fix it up, enter sends",
                    "talk": "talk: space and speak; it answers out loud"}[m], 3)
        self.enter_mode()

    def enter_mode(self):
        """Warm up what the mode needs while you get ready to speak: the STT
        connection, the voice front and the
        "on it" clip."""
        if self.mode == "type":
            return
        if self.mode == "talk" and self.api.usable():
            def where():                         # ping never wakes anything: just who's up
                if self.api.ping():
                    self.show_voice_place(self.api.primary, always=True)
            threading.Thread(target=where, daemon=True).start()
        if not self.api.usable():
            threading.Thread(target=warm_stt, daemon=True).start()
        if self.mode == "talk" and not self.clips and self.tts:
            def make():
                for line in (ACK, LOOK):
                    self.clips[line] = ("", b"")
                    try:
                        self.clips[line] = (self.api.clip(line) if self.api.usable() and not FAKE
                                            else ("wav", tts(line)))
                    except Exception:  # noqa: BLE001
                        try:
                            if cpp.voice().get("tts_url"):
                                self.clips[line] = ("wav", tts(line))
                        except Exception:  # noqa: BLE001  (a beep instead)
                            pass
            threading.Thread(target=make, daemon=True).start()

    def say_ack(self, line=ACK):
        """Short "on it" / "let me look" before a slow answer: the cached clip, else two beeps."""
        clip = self.clips.get(line)
        if clip and clip[1]:
            self.hush()
            self.speaker = Speaker(None, lead=clip)
        else:
            cp0.tone(990, 40)
            cp0.tone(1320, 40)

    def can_look(self):
        """Talk mode can take a photo for "what is this": a camera and a model that sees."""
        return self.has_camera() and self.sees()

    def blind(self, spoken=False):
        """A photo question for a model that can't see images: one line, the photo stays."""
        name = label_of(self.m(), self.model)
        self.flash("%s can't see images · alt picks one that can" % name, 4)
        if spoken:
            self.note("%s can't see images" % name)
            if self.tts:
                self.speaker = Speaker("%s can't see images." % name.capitalize(), api=self.api)

    def look(self, text):
        """Talk mode, a photo question: "let me look", a frame from the camera
        (usually open already, see EarlyCam) or the tab photo, then a pi turn
        with it attached, like any photo question."""
        self.hush()
        self.say_ack(LOOK)
        cam, self.early = self.early, None
        if cam is not None and self.photo:
            cam.close()
            cam = None
        self._look = {"text": text, "you": self.entries[-1], "t": time.time(),
                      "ack": self.speaker.player if self.speaker else None}
        self.look_job = self.app.background(grab_frame, cam, self.photo)
        self.drop_photo()
        self.state = "look"

    def route_talk(self, text):
        """A spoken request in talk mode: the picked model answers it with
        every tool it has; the answer is shown and read out."""
        self.entries.append({"who": "you", "text": "said: " + text, "thumb": self.photo_thumb})
        self.scroll = 0
        if (self.photo or VISUAL.search(text)) and self.has_camera():
            if not self.sees():
                self.blind(spoken=True)
                return
            self.look(text)
            return
        self.say_ack()
        self._pi_talk = {"said": self._t_said, "text": time.time(),
                         "ack": self.speaker.player if self.speaker else None}
        self.start_turn(TALK_HINT + voice.ADDRESSED.sub("", text), self.photo)
        self.turn_spoken = self.talk_turn = True
        self.drop_photo()

    def listen_again(self):
        """Talk mode, after a spoken answer: listen a few seconds for a follow-up."""
        if (self.mode == "talk" and self.state == "idle" and not self.buf
                and cp0.setting("AGENT_TALK_FOLLOWUP", "0") == "1"):
            self.start_talk(followup=True)

    # ---- actions
    def send(self):
        text = "".join(self.buf).strip()
        if not text:
            if self.photo:
                self.flash("type or say a question about the photo")
            return
        if text.startswith("/") and not self.photo:
            self.command(text)
            self.buf, self.spoken = [], False
            return
        if self.photo and not self.sees():
            self.blind()
            return
        shown = text
        self.entries.append({"who": "you", "text": ("said: " if self.spoken else "") + shown,
                             "thumb": self.photo_thumb})
        prompt = ("[voice] " if self.spoken else "") + shown
        self.hush()
        self.start_turn(prompt, self.photo)
        self.turn_spoken = self.spoken
        self.buf, self.spoken = [], False
        self.drop_photo()

    def start_turn(self, prompt, photo):
        if self.wakes() and not FAKE and self.waking is None:
            st = self.status(self.model, timeout=1.5)     # a sleeping host: don't hang the screen
            if st != "up":
                self.wake_for(prompt, photo, st)
                return
        m = self.m() or {}
        self.turn = Turn(self.session, self.model, prompt, photo,
                         stall=None if m.get("local") else CLOUD_STALL, local=bool(m.get("local")))
        if FAKE:
            self.turn.queued = bool(m.get("local") and os.environ.get("AGENT_FAKE_BUSY"))
        elif m.get("local"):                     # shared local server: say at once if it's busy
            turn = self.turn

            def check():
                if server_busy(m.get("base")):
                    turn.queued = True
            threading.Thread(target=check, daemon=True).start()
        self.user_scrolled = False
        self.pi_entry = {"who": "pi", "text": "", "tools": self.turn.tools, "by": model_label(m, self.model)}
        self.entries.append(self.pi_entry)
        self.state, self.scroll = "think", 0

    def wake_for(self, prompt, photo, state):
        """You asked a model whose host sleeps: wake it (its config says how)
        and send the message when it's up. In a game it stays off."""
        m = self.m()
        self.up[self.model], self.why[self.model] = False, state or "asleep"
        if state == "gaming":
            self.note("%s is in a game: %s is off · alt picks another model" % (place_of(m), label_of(m)))
            if self.talk_turn and self.tts:
                self.speaker = Speaker("The %s is busy with a game." % place_of(m), api=self.api)
            self.talk_turn = False
            return
        url = cpp.wake_url(self.model)
        if url and not voiceapi.NO_WAKE:
            if self.api.usable() and url.startswith(self.api.base or "-"):
                self.api.warm()                  # the voice front's /wake: only because you asked
            else:
                threading.Thread(target=_post_quietly, args=(url, cpp.model_entry(self.model)),
                                 daemon=True).start()
        self.waking = {"prompt": prompt, "photo": photo, "t0": time.time(), "checked": time.time()}
        self.state = "wake"

    def wake_tick(self):
        w = self.waking
        now = time.time()
        if now - w["checked"] < 3:
            return
        w["checked"] = now
        if w.get("busy"):
            return
        w["busy"] = True

        key = self.model

        def check():
            w["state"] = cpp.model_status(key)
            w["busy"] = False
        threading.Thread(target=check, daemon=True).start()
        if w.get("state") == "up":
            self.waking, self.state = None, "idle"
            self.up[self.model], self.why[self.model] = True, None
            self.start_turn(w["prompt"], w["photo"])
            self.waking = None
        elif w.get("state") == "gaming" or now - w["t0"] > 90:
            self.waking, self.state = None, "idle"
            m = self.m()
            self.note("%s didn't come up (%s) · alt picks another model" % (label_of(m), (
                "the %s is in a game" if w.get("state") == "gaming" else "the %s didn't wake") % place_of(m)))
            self.talk_turn = False

    def handoff_to(self):
        """The model a waiting question can go to instead: the next one that
        can take it (sees images if there's a photo), or None."""
        t = self.turn
        if not t or t.started or t.done or t.cancelled or len(self.toggles) < 2:
            return None
        if not (t.queued or ((self.m() or {}).get("local") and time.time() - t.last_event > BUSY_AFTER)):
            return None
        for k in self.toggles[self.toggles.index(self.model) + 1:] + self.toggles:
            if k != self.model and (not t.photo or (self.models.get(k) or {}).get("image")):
                return k
        return None

    def edit_notes(self):
        """/notes: view and edit "my notes to the agent" (APPEND_USER.md), the
        user's own lines that ride along with the agent's prompt every turn."""
        notes = load_notes()
        before = list(notes)
        while self.app.running:
            rows = ["+ add a thought"] + ["• " + n for n in notes]
            i = self.app.menu(rows, title="my notes to the agent",
                              hint="enter edit · esc save & back")
            if i is None:
                break
            if i == 0:
                new = self.app.input("a thought for the agent to keep in mind")
                if new and new.strip():
                    notes.append(new.strip())
            else:
                idx = i - 1
                edited = self.app.input("edit this note (blank it to delete)", notes[idx])
                if edited is None:
                    continue
                if edited.strip():
                    notes[idx] = edited.strip()
                else:
                    notes.pop(idx)
        if notes == before:
            self.note("notes unchanged")
            return
        self.app.busy("saving your notes...")
        self.note(save_notes_deploy(notes))

    def command(self, line):
        parts = line.split()
        cmd = parts[0].lower()
        if cmd in ("/q", "/quit", "/exit"):
            self.app.quit()
        elif cmd == "/voice":
            want = parts[1].lower() if len(parts) > 1 else ""
            hosts = voiceapi.SPEECH_HOSTS
            if hosts:
                labels = {voiceapi.speech_label(h): h for h in hosts}
                want = labels.get(want, want)
                nxt = hosts[(hosts.index(voiceapi.SPEECH["host"]) + 1) % len(hosts)] \
                    if voiceapi.SPEECH["host"] in hosts else hosts[0]
                self.set_voice_host(want if want in hosts else nxt)
        elif cmd in ("/handsfree", "/hf"):
            self.set_hands(not self.hands)
        elif cmd == "/btmic":
            self.set_hands_bt(not hands_free_bt())
        elif cmd == "/new":
            self.session = self.new_session()
            self.private_chat = False
            self.entries = []
            self.note("new conversation")
        elif cmd == "/model":
            keys = list(self.models)
            rows = ["%s%s%s" % (k, "  · sees" if self.models[k]["image"] else "",
                                "  <" if k == self.model else "") for k in keys]
            i = self.app.menu(rows, title="model", selected=keys.index(self.model) if self.model in keys else 0)
            if i is not None:
                self.switch_model(keys[i])
        elif cmd == "/takes":                    # the last voice takes: why one gave nothing
            rows = ["%s  %ss sent %ss, loudest %s dB, room %s dB, speech %ss, mic %s ms%s: %s" % (
                t["at"], t["secs"], t["sent"], t["loudest_db"], t["room_db"], t["speech_s"], t["mic_ms"],
                ", " + t["engine"] if t.get("engine") else "", t["result"]) for t in reversed(self.takes)]
            self.app.message("\n\n".join(rows) or "no takes yet", title="voice takes")
        elif cmd == "/secret":
            self.note(set_secret(self.app, parts[1]) if len(parts) == 2 else "usage: /secret NAME")
        elif cmd in ("/notes", "/brain"):
            self.edit_notes()
        elif cmd == "/speak":
            want = parts[1].lower() if len(parts) > 1 else ""
            want = {"on": "always", "yes": "always", "no": "off", "never": "off"}.get(want, want)
            if want in ("auto", "always", "off"):
                self.speak_mode = want
            elif not want:                                   # bare /speak flips it
                self.speak_mode = "off" if self.speak_mode != "off" else "auto"
            if not self.tts:
                self.note("no AGENT_TTS_URL set, so it can't speak")
                return
            self.note({"auto": "answers to spoken questions are read aloud", "always": "every answer is read aloud",
                       "off": "answers stay quiet (text only)"}[self.speak_mode] + "  · /speak auto|on|off")
        else:
            self.note("commands: /new /model /notes /speak /takes /secret NAME /q")

    def start_talk(self, followup=False, hands=False):
        self.hush()
        self.hands_take = hands
        self.stream = None
        if self.api.usable() and not self.api.down() and not FAKE:
            try:
                self.stream = voice.stream_take(self.api, RATE)    # the take goes up while you talk
            except Exception:  # noqa: BLE001  (no token: the copy in memory goes up after release)
                self.stream = None
        self.rec = Recorder(sink=self.stream.push if self.stream else None, source=self.hf)
        if (self.mode == "talk" and self.early is None and not self.photo
                and cp0.setting("AGENT_LOOK_EARLY", "1") != "0" and self.can_look()):
            self.early = EarlyCam()              # in case it's "what is this": open while you talk
        if self.rec.err:
            self.note(self.rec.err)
            self.rec = None
            return
        self.followup = followup
        self._cued = hands                       # the "listening" beep waits for the mic's first sound
                                                 # (hands-free: you're already talking, no beep)
        if (self.wakes() and self.up.get(self.model) is False and self.api.usable() and not voiceapi.NO_WAKE
                and (cpp.wake_url(self.model) or "").startswith(self.api.base or "-")):
            self.api.warm()                      # you're asking a model whose host sleeps: wake it now
        self.state = "rec"

    def log_take(self, st, result):
        st = dict(st, result=result, at=time.strftime("%H:%M:%S"))
        self.takes = (self.takes + [st])[-20:]
        if os.environ.get("AGENT_TALK_LOG") == "1":
            sys.stderr.write("take: %s\n" % json.dumps(st))
            sys.stderr.flush()
        return st

    def stop_talk(self, send):
        rec = self.rec
        pcm = rec.stop()
        stream, self.stream = self.stream, None
        st = rec.stats()
        self._t_said, self._t_heard = rec.t_end, rec.heard or rec.t_end
        self.last_history = list(rec.history)
        self.rec = None
        self.take = st
        if stream is not None:
            st["streamed"] = True
        if self.followup and rec.speech < 0.3:      # no follow-up: back to quiet, no fuss
            if stream:
                stream.cancel()
            self.log_take(st, "no follow-up")
            self.state = "idle"
            return
        if not self.hands_take:
            cp0.tone(660, 40)
        why = None
        if rec.ready is None or st["sent"] < 0.3:
            why = "too short: the mic hadn't started yet (wait for the beep and the red dot)"
        elif rec.peak < QUIET_PEAK and not FAKE:
            why = "too quiet: only room noise (loudest %d dBFS); speak closer to the mic" % st["loudest_db"]
        if why:
            if stream:
                stream.cancel()
            self.log_take(st, why)
            if not self.hands_take:
                self.note("didn't catch that: " + why)
            self.state = "idle"
            return
        self.flash("sent %.1f s" % st["sent"], 1.5)
        if stream:
            stream.end()                             # the last chunk goes now; the transcript is ~0.3 s away
        self.send_after_stt = send
        self.job = self.app.background(take_job, stream, pcm, self.api)
        self.state = "stt"

    def help(self):
        keys = [("enter", "send; on an empty line, read the last answer full screen")]
        if self.stt:
            keys.append(("space", {"type": "on an empty line: talk; space again sends",
                                   "dictate": "on an empty line: dictate; space again puts it in the line",
                                   "talk": "on an empty line: talk; space again sends, it answers out "
                                           "loud"}[self.mode]))
        keys.append(("alt", "next model: " + " / ".join(model_label(self.models.get(k), k) or short_name(k)
                                                        for k in self.toggles)
                     + "; while a busy model keeps you waiting, ask the next one instead"))
        keys.append(("shift+alt", "pick the model" + (" and where speech runs" if self.mode != "type"
                                                      and voiceapi.SPEECH_HOSTS else "")))
        if len(self.modes()) > 1:
            if "talk" in self.modes():
                keys.append(("shift+space", "talk mode: hands-free on/off (%s): it listens all the time and "
                             "answers when you stop talking; space still talks or cuts an answer short"
                             % ("on" if self.hands else "off")))
            keys.append(("ctrl", "input mode: " + " / ".join(self.modes()) + " (now %s)" % self.mode))
        if self.has_camera():
            keys.append(("tab", "camera; space takes the photo, then ask about it"
                         + ("" if self.sees() else " (with a model that sees)")))
        keys += [("up/down", "scroll the chat"),
                 ("del", "delete; on an empty line, drop the photo"),
                 ("esc", "stop talking/thinking, clear the box, then quit")]
        self.app.message(
            "Chat with pi, the agent on this device. Whichever model you pick gets all of its tools: "
            "the device's radios and sensors, search, datasheets, notes.\n\n"
            "Models: %s. The first is the default. A cloud model never sees your location or private "
            "files; asking a model whose computer sleeps wakes it first.\n\n"
            "Modes. type: what you type or say goes straight to pi. dictate: what you say lands in the "
            "line so you can fix it before enter. talk: the same agent by voice; the answer is shown in "
            "full and its first part read out. 'what is this' takes a photo. Talk once the red dot and "
            "LISTENING show; if a take gives nothing, the chat says why (/takes lists the last ones).\n\n"
            "Photos are shrunk to %d px and attached to your message; the last few stay in "
            "~/.cache/cp0-agent. Recordings are never saved.\n\n"
            "Typed commands: /new (fresh chat), /model (all models), /notes (your own notes to the "
            "agent, saved into its brain and pushed to git), /voice [place], /speak auto|on|off "
            "(read typed answers aloud), /takes, /btmic (may hands-free listen through a bluetooth headset; "
            "off by default), /secret NAME (store a token for apps; pi never sees it), /q.\n\n"
            "Bluetooth headset: space talk records from a paired headset's mic when Settings > bluetooth > "
            "headphones is on (the screen says bt mic); it drops to 8 kHz call quality only while it records."
            % (", ".join(model_label(self.models.get(k), k) or k for k in self.toggles), PHOTO_PX),
            title="agent  help", keys=keys)

    # ---- loop
    def on_key(self, k):
        n = k.name
        if n in ("up", "down"):
            self.scroll = max(0, self.scroll + (LINE_H * 2 if n == "up" else -LINE_H * 2))
            self.user_scrolled = True
            return
        if self.state == "rec":
            if n == "esc":
                self.rec.cancel()
                if self.stream:
                    self.stream.cancel()
                self.rec, self.state = None, "idle"
            elif n in ("space", "enter"):
                self.stop_talk(send=self.mode != "dictate")
            return
        if self.state == "stt":
            if n == "esc":
                self.job, self.state = None, "idle"
            return
        if self.state == "look":
            if n == "esc":
                self.hush()
                self.look_job, self.state = None, "idle"
            return
        if self.state == "wake":
            if n == "esc":
                self.waking, self.state, self.talk_turn = None, "idle", False
            elif n == "alt":                     # don't wait for the PC: the next model takes it
                w, self.waking, self.state = self.waking, None, "idle"
                i = self.toggles.index(self.model) if self.model in self.toggles else -1
                self.switch_model(self.toggles[(i + 1) % len(self.toggles)])
                self.start_turn(w["prompt"], w["photo"])
            return
        if self.state == "think":
            if n == "esc":
                self.hush()
                self.turn.cancel()
            elif n == "alt" and self.handoff_to():
                self.handoff = self.handoff_to()        # done in tick, once the first pi has stopped
                self.turn.cancel()
            return
        # idle
        empty = not self.buf
        if n == "esc" and self.speaking():
            self.hush()
        elif n == "esc":
            if self.buf or self.photo:
                self.buf, self.spoken = [], False
                self.drop_photo()
            else:
                self.app.quit()
        elif n == "ctrl":
            ms = self.modes()
            if len(ms) > 1:
                self.set_mode(ms[(ms.index(self.mode) + 1) % len(ms)] if self.mode in ms else ms[0])
        elif n == "enter" and empty and not self.photo:
            reply = self.last_reply()
            if reply:
                self.app.message(reply, title="%s says" % AGENT_NAME,
                                 hint="up/down or space scroll · esc back")
        elif n == "enter":
            self.send()
        elif n == "tab":
            if self.has_camera():
                path = take_photo(self.app)
                if path:
                    self.photo, self.photo_thumb = path, thumb(path, THUMB_H)
                    self.photo_draft = thumb(path, 72)
                    self.scroll = 0
        elif n == "alt" and k.shift:
            self.picker()
        elif n == "alt":
            if len(self.toggles) > 1:
                i = self.toggles.index(self.model) if self.model in self.toggles else -1
                self.switch_model(self.toggles[(i + 1) % len(self.toggles)])
        elif n == "del":
            if self.buf:
                self.buf.pop()
            elif self.photo:
                self.drop_photo()
            if not self.buf:
                self.spoken = False
        elif n == "space" and k.shift and empty and self.mode == "talk" and self.stt:
            self.set_hands(not self.hands)
        elif n == "space" and empty and self.stt:
            self.start_talk()
        elif k.ch == "?" and empty:
            self.help()
        elif k.ch and k.ch.isprintable():
            self.buf.append(k.ch)

    def tick(self):
        self.hands_free_tick()
        rec = self.rec
        if self.early is not None and self.state not in ("rec", "stt"):
            self.early.close()                   # the take wasn't about something to look at
            self.early = None
        if self.state == "rec" and rec.ready and not self._cued:
            self._cued = True                    # the mic is really open now: say so
            cp0.tone(880 if not self.followup else 740, 40)
        if self.state == "rec" and self.hands_take and self.hf is not None:
            if time.time() - self.hf.last_voice > HF_SILENCE:
                if self.hf.voiced >= HF_MIN_SPEECH:
                    self.stop_talk(send=True)    # you stopped talking: send it
                else:                            # a cough, a knock, the fan: drop it quietly
                    st = rec.stats()
                    rec.cancel()
                    if self.stream:
                        self.stream.cancel()
                    self.stream, self.rec, self.state = None, None, "idle"
                    self.log_take(st, "hands-free: only noise (%.2f s of voice)" % self.hf.voiced)
                return
        if self.state == "rec" and rec.seconds() >= MAX_TALK:
            self.stop_talk(send=self.mode != "dictate")
        elif self.state == "rec" and self.followup and rec.speech < 0.3 and rec.seconds() > FOLLOWUP:
            self.stop_talk(send=True)                # nobody followed up: quiet again
        elif (self.state == "rec" and self.mode == "talk" and self.silence > 0 and rec.speech >= 0.3
              and time.time() - rec.heard > self.silence):
            self.stop_talk(send=True)                # you stopped talking: send it
        elif self.state == "stt" and self.job and self.job["done"]:
            job, self.job = self.job, None
            text, engine = job.get("result") or ("", None)
            text = text.strip()
            st = getattr(self, "take", {}) or {}
            if job.get("error"):
                self.log_take(st, "error: " + job["error"][:80])
                self.note("couldn't turn it into text: %s" % job["error"][:70])
                self.state = "idle"
            elif not text:
                quiet = st.get("speech_s", 0) < 0.3
                why = ("no speech heard (loudest %s dBFS, speak closer or louder)" % st.get("loudest_db")
                       if quiet else "%s s of sound but no words came back (%s)" % (st.get("speech_s"), engine))
                self.log_take(dict(st, engine=engine), "empty: " + why)
                if not self.hands_take:              # hands-free: a silent drop (noise, "thanks for watching")
                    self.note("didn't catch that: " + why)
                self.state = "idle"
            elif self.mode == "talk":
                self.log_take(dict(st, engine=engine), text[:60])
                self.state = "idle"
                self.route_talk(text)
            else:
                self.log_take(dict(st, engine=engine), text[:60])
                typed = "".join(self.buf).strip()
                self.buf, self.spoken = list((typed + " " + text).strip()), True
                self.state = "idle"
                if self.send_after_stt:
                    self.send()
        elif self.state == "wake":
            self.wake_tick()
        elif self.state == "look" and self.look_job is not None and self.look_job["done"]:
            job, self.look_job = self.look_job, None
            lk = self._look
            if job.get("error") or not job.get("result"):
                self.state = "idle"
                self.note("couldn't take the photo: %s" % (job.get("error") or "no frame")[:60])
                self.talk_turn = False
            else:
                path = job["result"]
                lk["you"]["thumb"] = thumb(path, THUMB_H)
                self._pi_talk = {"said": self._t_said, "text": lk["t"], "ack": lk["ack"]}
                self.start_turn(TALK_HINT + voice.ADDRESSED.sub("", lk["text"]), path)
                self.turn_spoken = self.talk_turn = True
        elif self.state == "think":
            self.pi_entry["text"] = clean(self.turn.text)
            if not self.user_scrolled:
                self.anchor = self.pi_entry          # read from the top as it streams
            if self.turn.done and self.handoff:
                turn, key, self.handoff = self.turn, self.handoff, None
                self.entries.remove(self.pi_entry)
                self.switch_model(key, keep=False)
                self.note("asked %s instead" % short_name(key))
                self.start_turn(turn.prompt, turn.photo)
                return
            if self.turn.done:
                turn = self.turn
                if turn.private_used:
                    self.private_chat = True
                    if os.path.dirname(self.session) != PRIVATE_SESS and os.path.exists(self.session):
                        os.makedirs(PRIVATE_SESS, mode=0o700, exist_ok=True)
                        dest = os.path.join(PRIVATE_SESS, os.path.basename(self.session))
                        try:
                            os.replace(self.session, dest)
                            self.session = dest
                        except OSError:
                            pass
                self.pi_entry["text"] = turn.reply()
                key = turn_model(turn)
                down = (not turn.cancelled and not clean(turn.text) and turn.local
                        and reachable(self.models.get(key)) is False)
                if down:                         # the model's server is down: say so plainly
                    name = place_of(self.models.get(key), key)
                    name = name[:1].upper() + name[1:]
                    self.up[key], self.why[key] = False, "offline"
                    self.pi_entry["text"] = "%s isn't available right now. alt picks another model." % name
                    if self.talk_turn and self.tts:
                        self.hush()
                        self.speaker = Speaker("%s isn't available right now." % name, api=self.api)
                    self.talk_turn = False
                    self.turn, self.state = None, "idle"
                    return
                if not self.user_scrolled:
                    self.anchor = self.pi_entry
                if os.environ.get("AGENT_TALK_LOG") == "1":
                    sys.stderr.write("turn [%s]: %d ms, %d tools%s; %r\n" % (
                        model_label(self.models.get(key), key), (time.time() - turn.t0) * 1000, len(turn.tools),
                        " (talk)" if self.talk_turn else "", clean(turn.text)[:160]))
                    sys.stderr.flush()
                self.turn, self.state = None, "idle"
                talk, self.talk_turn = self.talk_turn, False
                say = self.tts and not turn.cancelled and turn.text.strip() and (
                    talk or self.speak_mode == "always" or (self.speak_mode == "auto" and self.turn_spoken))
                if say:
                    self.hush()
                    self.speaker = Speaker(spoken_part(turn.text) if talk else speakable(turn.text, 700),
                                           api=self.api)
                    self.speaker.then_listen = talk
                    if talk and getattr(self, "_pi_talk", None):
                        self._pi_talk["done"] = time.time()
                        self._pi_talk["model"] = model_label(self.models.get(turn_model(turn)), turn_model(turn))
                        self.speaker.log = self._pi_talk
                else:
                    cp0.tone(1320, 30)
        if self.speaker and not self.speaker.playing:
            sp, self.speaker = self.speaker, None
            if sp.err:
                self.flash("couldn't speak: " + sp.err[:40], 4)
            if getattr(sp, "log", None) and os.environ.get("AGENT_TALK_LOG") == "1":
                lg = sp.log
                ms = lambda t: round((t - lg["said"]) * 1000) if t else "-"
                sys.stderr.write("talk/pi [%s]: stop->transcript %s, ->ack audio %s, ->pi done %s, ->answer audio "
                                 "%s ms; voice %s; spoken %r\n" % (
                    lg.get("model"), ms(lg["text"]), ms(lg["ack"] and lg["ack"].started), ms(lg["done"]),
                    ms(sp.player.started), voiceapi.speech_label(), (sp.text or "")[:200]))
                sys.stderr.flush()
            if not sp.err and getattr(sp, "then_listen", False) and not sp.stopped:
                self.listen_again()

    # ---- drawing
    def frame_key(self):
        """Everything draw() shows, cheaply: a new value means redraw."""
        now = time.time()
        last = self.entries[-1] if self.entries else {}
        t = self.turn
        return (self.state, self.mode, self.model, self.up.get(self.model), self.why.get(self.model),
                len(self.entries),
                last.get("text"), len(last.get("tools") or []), self.scroll, self.anchor is not None,
                "".join(self.buf), self.photo, self._flash[0] if self._flash and now < self._flash[1] else None,
                self.speaking(),
                int(now * 2) if self.state in ("stt", "think", "look", "wake") else 0,       # dots, seconds
                (int(self.rec.seconds() * 10), self.rec.ready is None, now - self.rec.heard < 0.6,
                 self.rec.speech < 0.3) if self.rec else None,
                (t.status, t.queued, len(t.tools)) if t else None,
                (self.hf.armed,) if self.hf is not None else None,
                self._voice_hint[0] if now < self._voice_hint[1] else None)

    def rows(self):
        """Chat as rows: ('t', text, colour) or ('i', image)."""
        out = []
        width = W - 16
        self._starts = {}
        self._text_starts = {}                   # where a pi entry's answer starts, below its tool lines
        for e in self.entries:
            self._starts[id(e)] = sum(self._h(r) for r in out)
            if e["who"] == "you":
                if e.get("thumb") is not None:
                    out.append(("i", e["thumb"], "right"))
                for ln in self.app.wrap(e["text"], width - 40, SIZE):
                    out.append(("t", ln, cp0.MID, "right"))
            elif e["who"] == "note":
                for ln in self.app.wrap(e["text"], width, 11):
                    out.append(("n", ln, cp0.DIM, "center"))
            else:
                for tl in e.get("tools") or []:
                    out.append(("n", "· " + tl[:44], cp0.DIM))
                self._text_starts[id(e)] = sum(self._h(r) for r in out)
                for ln in self.app.wrap(e["text"], width, SIZE):
                    out.append(("t", ln, cp0.WHITE))
                if e.get("by") and e["text"]:
                    out.append(("n", e["by"], cp0.DIM, "right"))     # who answered, quietly
            out.append(("gap",))
        if self.photo_draft is not None and self.state != "rec":
            out.append(("i", self.photo_draft, "right"))
            out.append(("n", "ask about it: type, or space to talk", cp0.MID, "right"))
            out.append(("gap",))
        return out[:-1] if out else out

    @staticmethod
    def _h(r):
        return {"i": r[1].size[1] + 4 if r[0] == "i" else 0, "gap": 5, "n": 14}.get(r[0], LINE_H)

    def draw(self):
        app = self.app
        app.clear()
        m = self.m()
        if m is None:
            right = "no model"
        else:
            # "qwen · compute"; a model that isn't there says why: "gemma · asleep"
            right = model_label(m, self.model) or short_name(self.model)
            if self.up.get(self.model) is False:
                right = "%s · %s" % (right.split(" · ")[0], self.why.get(self.model) or "offline")
        if self.mode != "type" and time.time() < self._voice_hint[1]:
            right = self._voice_hint[0]          # briefly: where speech runs ("voice · pc")
        mode = "hands-free" if self.mode == "talk" and self.hf is not None else self.mode
        app.title("agent" if self.mode == "type" else "agent · " + mode, right=right)

        if self.state in ("rec", "stt"):
            self.draw_listening(app)
            app.line(8, INPUT_Y - 3, W - 8, INPUT_Y - 3, cp0.DIM)
            self.draw_input(app)
            app.hint(self.hint_text())
            return
        rows = self.rows()
        total = sum(self._h(r) for r in rows)
        view = CHAT_BOT - CHAT_TOP
        if self.anchor is not None:              # a reply opens at its first line of text
            start = self._starts.get(id(self.anchor))
            if (self.anchor.get("text") or "").strip():
                # Not at the tool lines above it: after a scan with several tool
                # calls they filled the view and the answer sat below the fold
                # (in talk mode it looked as if the answer was only spoken).
                start = self._text_starts.get(id(self.anchor), start)
            if start is not None:
                self.scroll = max(0, total - start - view)
            self.anchor = None
        self.scroll = min(self.scroll, max(0, total - view))
        y = CHAT_BOT - total + self.scroll       # bottom-anchored
        for r in rows:
            h = self._h(r)
            if r[0] == "i" and y + h > CHAT_TOP and y < CHAT_BOT:      # photos clip at the edges
                im = r[1]
                top = max(0, CHAT_TOP - (y + 1))
                bot = min(im.size[1], CHAT_BOT - (y + 1))
                if bot > top:
                    x = W - 8 - im.size[0] if len(r) > 2 and r[2] == "right" else 8
                    app.image(im.crop((0, top, im.size[0], bot)), x, y + 1 + top)
            elif y + h > CHAT_TOP and y + h <= CHAT_BOT + 1 and y >= CHAT_TOP - 1:
                if r[0] in ("t", "n"):
                    align = r[3] if len(r) > 3 else "left"
                    app.text(8, y, r[1], size=SIZE if r[0] == "t" else 11, color=r[2],
                             align=align, width=W - 16)
            y += h
        if not rows:
            tips = ["type a message"]
            if self.mode == "talk":
                tips = ["space and speak: it answers out loud", "or type a message"]
            elif self.mode == "dictate":
                tips.append("or space to dictate it")
            elif self.stt:
                tips.append("or space to talk")
            if self.has_camera() and self.sees():
                tips.append("tab to show it something")
            for i, t in enumerate(tips):
                app.text(0, 44 + i * 20, t, size=13, color=cp0.DIM, align="center", width=W)
        if CHAT_BOT - total + self.scroll < CHAT_TOP:       # more above
            app.rect(W - 16, CHAT_TOP, 12, 14, fill=cp0.BLACK)
            app.text(W - 14, CHAT_TOP, "↑", size=11, color=cp0.MID)
        if self.scroll:                                     # more below
            app.rect(W - 16, CHAT_BOT - 14, 12, 14, fill=cp0.BLACK)
            app.text(W - 14, CHAT_BOT - 13, "↓", size=11, color=cp0.MID)

        app.line(8, INPUT_Y - 3, W - 8, INPUT_Y - 3, cp0.DIM)
        self.draw_input(app)
        app.hint(self.hint_text())

    def draw_listening(self, app):
        """While you talk: a red dot and LISTENING once the mic is really
        open, a live level meter (the tick is the "hearing you" line) and the
        waveform, newest sound on the right."""
        top = CHAT_TOP + 4
        mid, amp = 74, 18
        if self.state == "stt":
            app.text(0, top, "sent", size=17, bold=True, align="center", width=W)
            hist, level = self.last_history, 0.0
        else:
            rec = self.rec
            if rec.ready is None:
                app.text(0, top, "starting the bt mic..." if rec.kind == "bt" else "starting the mic...",
                         size=17, color=cp0.MID, align="center", width=W)
            else:
                hearing = time.time() - rec.heard < 0.6
                label = "LISTENING · bt mic" if rec.kind == "bt" else "LISTENING"
                w = app.text_width(label, 17, True)
                x = (W - w - 20) // 2
                app.draw.ellipse((x, top + 4, x + 12, top + 16), fill=cp0.BAD)
                app.text(x + 20, top, label, size=17, bold=True)
                sub = ("hearing you" if hearing else
                       "anything else?" if self.followup and rec.speech < 0.3 else "go ahead, then space")
                app.text(0, top + 22, sub, size=12, color=cp0.WHITE if hearing else cp0.MID,
                         align="center", width=W)
            hist, level = rec.history, rec.level
        step = 3
        n = (W - 16) // step
        bars = hist[-n:]
        x = W - 8 - len(bars) * step
        for lv in bars:
            h = max(1, int(amp * lv))
            app.rect(x, mid - h, 2, 2 * h, fill=cp0.WHITE if lv >= HEARD else cp0.DIM)
            x += step
        if not bars:
            app.line(8, mid, W - 8, mid, cp0.DIM)
        if self.state == "rec":                       # the level right now
            y, w = 100, W - 16
            app.rect(8, y, w, 9, color=cp0.DIM)
            fill = int((w - 2) * level)
            if fill > 0:
                app.rect(9, y + 1, fill, 7, fill=cp0.WHITE if level >= HEARD else cp0.MID)
            tx = 8 + int(w * HEARD)
            app.line(tx, y - 3, tx, y + 11, cp0.MID)

    def draw_input(self, app):
        if self.state == "rec":
            secs = int(self.rec.seconds())
            app.text(8, INPUT_Y, "%d:%02d%s" % (secs // 60, secs % 60, "  + photo" if self.photo else ""),
                     size=13, color=cp0.WHITE)
            return
        if self.state == "stt":
            app.text(8, INPUT_Y, "turning your words into text...", size=13, color=cp0.MID)
            return
        if self.state in ("look", "wake"):
            dots = "." * (1 + int(time.time() * 2) % 3)
            t0 = self._look["t"] if self.state == "look" else self.waking["t0"]
            label = "taking the photo" if self.state == "look" else "waking the %s for %s" % (
                place_of(self.m(), self.model), label_of(self.m(), self.model))
            app.text(8, INPUT_Y, label + dots, size=13, color=cp0.MID)
            app.text(8, INPUT_Y + 2, "%ds" % (time.time() - t0), size=11, color=cp0.DIM, align="right",
                     width=W - 16)
            return
        if self.state == "think":
            dots = "." * (1 + int(time.time() * 2) % 3)
            st = self.turn.status
            quiet = time.time() - self.turn.last_event
            m = self.m() or {}
            if self.turn.queued and not self.turn.started:
                label = "%s is busy, you're next" % AGENT_NAME
            elif st == "starting" and quiet > BUSY_AFTER and m.get("local"):
                label = "%s's server is busy, waiting" % AGENT_NAME
            elif quiet > 60 and not st.startswith("running"):
                label = "no word from the %s for %ds" % (AGENT_NAME, quiet)
            else:
                label = st if st.startswith("running") else ("%s is %s" % (AGENT_NAME, st))
            secs = "%ds" % (time.time() - self.turn.t0)
            room = W - 16 - app.text_width(secs, 11) - 8
            s = label + dots
            while len(s) > 4 and app.text_width(s, 13) > room:
                s = s[:-2]
            app.text(8, INPUT_Y, s, size=13, color=cp0.MID)
            app.text(8, INPUT_Y + 2, secs, size=11, color=cp0.DIM, align="right", width=W - 16)
            return
        x = 8
        if self.photo_thumb is not None:
            small = self.photo_thumb.copy()
            small.thumbnail((40, 18))
            app.image(small, x, INPUT_Y)
            x += small.size[0] + 6
        shown = "".join(self.buf)
        room = W - 8 - x
        s = "› " + shown + "_"
        while len(s) > 3 and app.text_width(s, SIZE) > room:
            s = "…" + s[2:]
        app.text(x, INPUT_Y, s, size=SIZE, color=cp0.WHITE)

    def hint_text(self):
        if self.state == "rec":
            if self.mode == "dictate":
                return "space done · esc cancel"
            if self.mode == "talk" and self.silence > 0:
                return "space send (or just stop) · esc cancel"
            return "space send · esc cancel"
        if self._flash and time.time() < self._flash[1]:
            return self._flash[0]
        if self.state == "think" and self.handoff_to():
            return "alt: ask %s instead · esc stop" % short_name(self.handoff_to())
        if self.state == "wake":
            return "alt ask the next model · esc stop"
        if self.state in ("stt", "think", "look"):
            return "esc stops it"
        if self.speaking():
            return "esc stop talking · space talk back"
        parts = []                           # most useful first; the tail drops if it won't fit
        if self.buf:
            parts.append("enter send")
        elif not self.photo and self.last_reply() and len(self.last_reply()) > 120:
            parts.append("enter read")
        if self.hf is not None and not self.buf:
            bt = " · bt mic" if self.hf.source == "bt" else ""
            parts.append(("listening" if self.hf.armed else "space talk") + bt)
        elif self.stt and not self.buf:
            parts.append("space " + ("ask" if self.photo else "dictate" if self.mode == "dictate" else "talk"))
        if len(self.modes()) > 1:
            parts.append("ctrl mode")
        if self.has_camera():
            parts.append("tab " + ("retake" if self.photo else "photo"))
        if self.photo and not self.buf:
            parts.append("del drop photo")
        if len(self.toggles) > 1:
            parts.append("alt model")
        if not self.buf and not self.photo:
            parts.append("? help")
        while len(parts) > 1 and self.app.text_width(" · ".join(parts), 11) > W - 16:
            parts.pop()
        return " · ".join(parts)


def main():
    app = cp0.App("agent", fps=10, letter_arrows=False)
    app.esc_quits = False                    # esc cancels/clears first; long esc still quits
    chat = Chat(app)
    _prune()
    if chat.stt:                             # numpy takes ~1 s to import on the CM0: not on the first take
        threading.Thread(target=lambda: __import__("numpy"), daemon=True).start()
    shown = None
    while app.running:
        keys = app.keys(0.1, raw=True)
        for k in keys:
            chat.on_key(k)
            if not app.running:
                break
        if not app.running:
            break
        chat.tick()
        busy = chat.state != "idle" or chat.speaking() or chat.hf is not None
        if busy != getattr(chat, "_held", False):        # screen stays on while it works
            chat.keep_awake(busy)
            chat._held = busy
        # A frame costs ~110 ms of the Zero's CPU (each text line is ~10 ms of
        # font rendering), so redraw only when something on it changed: a
        # redraw every tick starved the threads that fetch and play answers.
        now = chat.frame_key()
        if keys or now != shown:
            chat.draw()
            app.show()
            shown = now
    if chat.rec:
        chat.rec.cancel()
    if chat.turn:
        chat.turn.cancel()
    if chat.early:
        chat.early.close()
    if chat.hf:
        chat.hf.close()
    chat.hush()
    chat.keep_awake(False)


if __name__ == "__main__":
    main()
