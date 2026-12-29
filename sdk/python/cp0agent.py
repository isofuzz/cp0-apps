"""cp0agent: the on-device pi agent's brain, shared by the apps that run one.

The `agents` app (the general chat) and the `flasher` app (the firmware
workbench) both drive `pi-rust -p` the same way. What they share lives here:

  models     load_models() from ~/.pi/agent/models.json, toggle_list() (the
             models `alt` cycles: a setting such as AGENT_MODELS, else the
             [[model]] list in agent-providers.toml, cp0providers), short_name(),
             reachable() for a local server, server_busy() (llama.cpp /slots)
  Turn       one pi-rust run in the background, read as its JSON event stream:
             .text fills in as the model writes, .status says what it's doing,
             .tools lists the tools it ran (labels; a hook can rewrite them from
             the tool's result). It runs in its own systemd user scope with a
             memory ceiling (the Zero hard-hung from an OOM), so switching apps
             (cgroup freeze) doesn't pause it. A cloud model's turn runs in a
             private mount namespace with the personal files hidden
             (CLOUD_HIDE: pi's private dirs plus the config's [privacy]
             cloud_hide); if hiding fails the turn isn't sent. A cloud model
             that never starts answering is retried once (stall=).
  Dictation  the mic to text: streamed to the voice front while you talk
             (voiceapi), else the take goes to AGENT_STT_URL (Whisper). For
             "space, speak, space" input in any app.
  text       clean() (markdown -> plain lines for the 320 px screen),
             time_note() (appended to every prompt), tool_label().

FAKE (cp0.HEADLESS without AGENT_REAL=1, or AGENT_FAKE=1): no pi, no mic;
Turn plays a short scripted run (or the fake= callable) so screens preview.

Nothing here reads model keys: only provider names and base URLs.
"""
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import wave

import cp0
import cp0providers

HOME = os.path.expanduser("~")
BIN = "pi-rust"
AGENT = os.path.join(HOME, ".pi/agent")
SETTINGS = os.path.join(AGENT, "settings.json")
MODELS_JSON = os.path.join(AGENT, "models.json")
APPEND = os.path.join(AGENT, "APPEND_SYSTEM.md")
_PRIV = cp0providers.privacy()
PRIVATE_SKILLS = _PRIV["private_skills"] or ""             # local models only; none if not set up
CACHE = os.path.join(HOME, ".cache/cp0-agent")
FAKE = (bool(cp0.HEADLESS) and os.environ.get("AGENT_REAL") != "1") or os.environ.get("AGENT_FAKE") == "1"

# What a cloud model's turn must not be able to read, even with a shell: pi's
# private sessions and skills, plus whatever the config's [privacy] cloud_hide
# lists (notes, chat logs, keys...). Hidden in a private mount namespace for
# that turn only.
CLOUD_HIDE = _PRIV["cloud_hide"]
HIDE_SH = r'''
uid=$1; gid=$2; path=$3; shift 3
IFS='
'
for p in $CP0_HIDE; do
  if [ -d "$p" ]; then mount -t tmpfs -o size=4k,mode=000 cp0-hidden "$p" || exit 97
  elif [ -e "$p" ]; then mount --bind /dev/null "$p" || exit 97
  fi
done
exec env PATH="$path" setpriv --reuid="$uid" --regid="$gid" --init-groups "$@"
'''
CLOUD_NOTE = _PRIV["cloud_note"] or ""     # told to a cloud model so it doesn't hunt for what's hidden

DEFAULT_MODELS = ""                        # none: the config's [[model]] list, else pi's default
DEFAULT_TOOLS = "read,bash,edit,write,grep,find,ls,jobs,current_time"


# ---------------------------------------------------------------- models
def _read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def is_local_url(base):
    """A provider on the user's own network: a bare host name (mesh) or a
    private/mesh address. Everything else counts as cloud."""
    host = re.sub(r"^\w+://", "", base or "").split("/")[0].split(":")[0]
    if not host:
        return False
    if "." not in host:
        return True
    return bool(re.match(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.|127\.)",
                         host))


def load_models():
    """{'provider/id': {prov, id, base, image, local}} from ~/.pi/agent/models.json."""
    if FAKE:                                         # predictable previews off the device
        return {"home/qwen4-35b-a3b": {"prov": "home", "id": "qwen4-35b-a3b", "base": "http://gpu-box:8089/v1",
                                       "image": True, "local": True},
                "desk/gemma-12b": {"prov": "desk", "id": "gemma-12b", "base": "http://desktop:8090/v1",
                                   "image": True, "local": True},
                "cloud/glm-5.4": {"prov": "cloud", "id": "glm-5.4", "base": "https://api.example.com/v1",
                                  "image": True, "local": False},
                "cloud/kimi-k2.7-code": {"prov": "cloud", "id": "kimi-k2.7-code",
                                         "base": "https://api.example.com/v1", "image": False, "local": False}}
    out = {}
    d = _read_json(MODELS_JSON, {})
    for prov, p in (d.get("providers") or {}).items():
        base = (p or {}).get("baseUrl", "")
        for m in (p or {}).get("models") or []:
            mid = m.get("id")
            if mid:
                out["%s/%s" % (prov, mid)] = {"prov": prov, "id": mid, "base": base,
                                              "image": "image" in (m.get("input") or ["text"]),
                                              "local": is_local_url(base)}
    return out


def toggle_list(models, setting="AGENT_MODELS", default=DEFAULT_MODELS):
    """The models `alt` cycles through, first = default: the first setting
    in `setting` (a name or a list) that's set, else the config's [[model]]
    list, else `default`, else pi's default model."""
    names = [setting] if isinstance(setting, str) else list(setting)
    raw = next((cp0.setting(n) for n in names if cp0.setting(n)), None)
    keys = raw.split(",") if raw else (cp0providers.model_order() or (default or "").split(","))
    out = [k.strip() for k in keys if k.strip() in models]
    if not out and pi_default(models):
        out = [pi_default(models)]
    return out or list(models)[:1]


def short_name(key):
    """'qwen4' / 'glm-5.4' for titles."""
    if not key:
        return "no model"
    mid = key.split("/", 1)[-1].split(":")[0]
    return mid.split("-")[0] if len(mid) > 10 else mid


def pi_default(models=None):
    """pi's own default ('provider/id' from settings.json), if it's a known model."""
    s = _read_json(SETTINGS, {})
    key = "%s/%s" % (s.get("defaultProvider"), s.get("defaultModel"))
    return key if models is None or key in models else None


def reachable(m, timeout=3, tries=2):
    """Can we reach a local model's server? Cloud ones are assumed up.

    Retries once before giving up, with a split connect/read timeout, so a
    single mesh blip, a MagicDNS hiccup on a bare host name, or a slow first
    byte from a loaded GPU box does not falsely mark the model offline (the
    agent would then wrongly say "<place> isn't available"). An unreachable
    host still fails fast: a refused connection or no route returns at once,
    and only a black-holed host waits out the (short) read timeout."""
    if FAKE or not m or not m.get("local"):
        return True
    import requests
    url = m["base"].rstrip("/") + "/models"
    to = (2, max(timeout, 3))                     # (connect, read)
    for i in range(max(1, tries)):
        try:
            requests.get(url, timeout=to)
            return True
        except Exception:  # noqa: BLE001
            if i + 1 < tries:
                time.sleep(0.4)
    return False


def server_busy(base):
    """True if a llama.cpp server is already working on someone else's request
    (its /slots all busy), so a question would wait in line. None if unknown."""
    root = re.sub(r"/v1/?$", "", base or "")
    if not root or FAKE:
        return None
    try:
        import requests
        slots = requests.get(root + "/slots", timeout=2).json()
        return all(sl.get("is_processing") for sl in slots) if slots else None
    except Exception:  # noqa: BLE001  (not llama.cpp, or no /slots: can't tell)
        return None


def cloud_hide_list(extra=()):
    more = (cp0.setting("AGENT_CLOUD_HIDE", "") or "").split(",") + list(extra)
    return [os.path.expanduser(p.strip()) for p in CLOUD_HIDE + more if p and p.strip()]


# ---------------------------------------------------------------- text
def time_note():
    """Appended to every pi prompt (all providers): local date, time, weekday
    and timezone. In the message, not the system prompt, so a local model's
    prompt cache survives from turn to turn."""
    now = time.localtime()
    off = time.strftime("%z", now)
    tz = ""
    try:
        tz = os.path.relpath(os.path.realpath("/etc/localtime"), "/usr/share/zoneinfo")
        tz = "" if tz.startswith("..") else ", " + tz
    except (OSError, ValueError):
        pass
    return "\n\n[sent %s (UTC%s:%s%s)]" % (time.strftime("%A %Y-%m-%d %H:%M %Z", now), off[:3], off[3:], tz)


def clean(text):
    """Markdown -> plain text for a 320 px screen (and for speaking)."""
    out = []
    fence = False
    for ln in (text or "").replace("\r", "").split("\n"):
        if ln.strip().startswith("```"):
            fence = not fence
            continue
        if not fence:
            ln = re.sub(r"^\s{0,3}#{1,6}\s+", "", ln)              # headings
            ln = re.sub(r"^(\s*)[-*+]\s+", r"\1• ", ln)            # bullets
            ln = re.sub(r"(\*\*|__)(.+?)\1", r"\2", ln)             # bold
            ln = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", ln)  # italics
            ln = re.sub(r"`([^`]+)`", r"\1", ln)                    # inline code
            ln = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1", ln)  # links
            if re.match(r"^\s*\|?\s*:?-{3,}", ln):                # table rules
                continue
        out.append(ln.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def tool_label(name, args, long=False):
    """'bash: ls ~/Pictures' style one-liner for a tool call."""
    name = name or "tool"
    args = args or {}
    detail = args.get("command") or args.get("path") or args.get("file_path") or args.get("url") \
        or args.get("query") or args.get("pattern") or ""
    detail = str(detail).replace("\n", " ").strip()
    if not long:
        detail = detail.split(" ")[0] if name == "bash" else ""
        return ("%s %s" % (name, os.path.basename(detail))).strip()
    return ("%s: %s" % (name, detail))[:120] if detail else name


def new_session(folder):
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "cp0-%s.jsonl" % uuid.uuid4().hex)


# ---------------------------------------------------------------- pi turn
class Turn:
    """One `pi-rust -p --mode json` run in the background.

    session      the session file (conversation carries across turns)
    model        'provider/id' or None (pi's default)
    prompt       the user's message (time_note() is added; cloud turns also get
                 cloud_note)
    local        the model runs on the user's own machines (no namespace, may
                 get private skills with private_skills=True)
    system       a file appended as system prompt (default APPEND_SYSTEM.md;
                 "" for none)
    cwd, env     where pi runs, extra environment
    tools        --tools list ("all" for pi's default set)
    skills       --skill paths; no_skills=True drops pi's own skill discovery,
                 no_context=True its AGENTS.md discovery (a host with its own
                 focused prompt)
    stall        cloud: s with nothing begun -> stop and retry once
    keep_steps   keep earlier steps' substantive text (>=120 chars) in .text;
                 False: .text is only the last message
    label        f(name, args) -> the tool line shown while it runs
    on_result    f(name, args, text, is_error) -> a new label for that line, or None
    fake         f(turn) run instead of pi when FAKE (fills .text/.status/.tools)
    mem          (MemoryHigh, MemoryMax, MemorySwapMax) of pi's scope

    .text .status .tools .done .cancelled .started .queued .last_event .err
    .private_used (touched personal data) .reply() .cancel()
    """

    def __init__(self, session, model, prompt, photo=None, local=False, system=None, cwd=None, env=None,
                 tools=None, skills=(), no_skills=False, no_context=False, private_skills=None,
                 thinking=None, max_time=300, max_steps=25, stall=None, keep_steps=True,
                 label=None, on_result=None, fake=None, cloud_note=CLOUD_NOTE, extra_hide=(),
                 mem=("200M", "260M", "64M")):
        self.text, self.err, self.done, self.cancelled = "", "", False, False
        self.status = "starting"
        self.tools = []
        self.t0 = time.time()
        self.last_event = self.t0
        self._p = None
        self._msg = ""
        self._kept = []
        self._calls = {}            # toolCallId -> index into .tools
        self.session = session
        self.prompt, self.photo = prompt, photo
        self.queued = False
        self.local = local
        self.private_used = False
        self.stall = stall
        self.started = False
        self.retried = False
        self.keep_steps = keep_steps
        self.label = label
        self.on_result = on_result
        self._fake = fake
        self.cwd = cwd or HOME
        self.extra_env = dict(env or {})
        self.extra_hide = list(extra_hide)
        self.mem = mem
        cmd = [BIN]
        system = APPEND if system is None else system
        if system and os.path.exists(system):
            cmd += ["--append-system-prompt", system]
        cmd += ["-p", "--mode", "json", "--no-mcp", "--yolo", "--wait-async",
                "--max-time", str(int(max_time)), "--max-tool-iterations", str(int(max_steps)),
                "--session", session]
        tools = tools or cp0.setting("AGENT_TOOLS", DEFAULT_TOOLS)
        if tools == "none":                      # a model without tool calling: chat only
            cmd.append("--no-tools")
        elif tools and tools != "all":
            cmd += ["--tools", tools]
        if thinking is None:                     # per model ("thinking" in agent-providers.toml), then the setting
            thinking = (cp0providers.model_entry(model) or {}).get("thinking") if model else None
        think = thinking if thinking is not None else cp0.setting("AGENT_THINKING", "low")
        if think:
            cmd += ["--thinking", think]
        if no_skills:
            cmd.append("--no-skills")
        if no_context:
            cmd.append("--no-context-files")
        for s in skills or ():
            cmd += ["--skill", s]
        if private_skills is None:
            private_skills = local
        if private_skills and local and os.path.isdir(PRIVATE_SKILLS):
            for name in sorted(os.listdir(PRIVATE_SKILLS)):
                skill = os.path.join(PRIVATE_SKILLS, name, "SKILL.md")
                if os.path.isfile(skill):
                    cmd += ["--skill", skill]
        if model:
            prov, mid = model.split("/", 1)
            cmd += ["--provider", prov, "--model", mid]
        cmd.append(prompt + time_note() + ("" if local or not cloud_note else cloud_note))
        if photo:
            cmd.append("@" + photo)
        self.cmd = cmd
        threading.Thread(target=self._run, args=(cmd,), daemon=True).start()

    # ---- events
    def _event(self, e):
        self.last_event = time.time()
        t = e.get("type")
        if t in ("message_update", "tool_execution_start"):
            self.started = True
        if t == "message_update":
            a = e.get("assistantMessageEvent") or {}
            at = a.get("type", "")
            if at.startswith("thinking"):
                self.status = "thinking"
            elif at == "text_delta":
                self._msg += a.get("delta", "")
                self.text = "\n\n".join(self._kept + [self._msg])
                self.status = "writing"
            elif at.startswith("toolcall"):
                self.status = "planning a step"
        elif t == "message_start" and (e.get("message") or {}).get("role") == "assistant":
            if self.keep_steps and len(self._msg.strip()) >= 120:
                self._kept.append(self._msg.strip())
            self._msg = ""
        elif t == "tool_execution_start":
            name, args = e.get("toolName"), e.get("args") or {}
            a_ = json.dumps(args)
            if self.local and any(w in a_ for w in _PRIV["markers"]):
                self.private_used = True
            lab = self.label(name, args) if self.label else tool_label(name, args, long=True)
            self.status = "running " + tool_label(name, args)
            self._calls[e.get("toolCallId")] = (len(self.tools), name, args)
            self.tools.append(lab)
        elif t == "tool_execution_end":
            self.status = "thinking"
            got = self._calls.pop(e.get("toolCallId"), None)
            if got and self.on_result:
                i, name, args = got
                res = e.get("result") or {}
                text = "".join(c.get("text", "") for c in (res.get("content") or [])
                               if isinstance(c, dict)) if isinstance(res, dict) else str(res)
                try:
                    lab = self.on_result(name, args, text, bool(e.get("isError")))
                except Exception:  # noqa: BLE001  (a label hook must never break the turn)
                    lab = None
                if lab:
                    self.tools[i] = lab
        elif t == "agent_end":
            self.status = "finishing"

    def _run(self, cmd):
        if FAKE:
            try:
                (self._fake or _fake_run)(self)
            finally:
                self.done = True
            return
        out_path = os.path.join(CACHE, "%s-%s-turn.jsonl" % (time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6]))
        err_path = out_path.replace(".jsonl", ".err")
        env = dict(os.environ, PATH="%s/.local/bin:%s" % (HOME, os.environ.get("PATH", "")),
                   PI_HTTP_REQUEST_TIMEOUT_SECS="300")
        env.update(self.extra_env)
        env.pop("CP0_HEADLESS", None)
        env.pop("CP0_PRIVATE_OK", None)
        if self.local:
            env["CP0_PRIVATE_OK"] = "1"
        else:
            env["PI_PROVIDER_IS_CLOUD"] = "1"
            env["CP0_HIDE"] = "\n".join(cloud_hide_list(self.extra_hide))
            cmd = (["sudo", "-n", "-E", "unshare", "-m", "--propagation", "private", "sh", "-c", HIDE_SH,
                    "cp0-hide", str(os.getuid()), str(os.getgid()), env["PATH"]] + cmd)
        run_dir = "/run/user/%d" % os.getuid()
        env.setdefault("XDG_RUNTIME_DIR", run_dir)
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=%s/bus" % run_dir)
        hi, mx, sw = self.mem
        scoped = ["systemd-run", "--user", "--scope", "--quiet", "--collect",
                  "-p", "MemoryHigh=" + hi, "-p", "MemoryMax=" + mx, "-p", "MemorySwapMax=" + sw] + cmd
        try:
            os.makedirs(CACHE, exist_ok=True)        # inside the try: a full disk still ends the turn
            size0 = os.path.getsize(self.session) if os.path.exists(self.session) else None
            for attempt in (1, 2):
                if self.cancelled:
                    break
                with open(out_path, "w") as out, open(err_path, "w") as err:
                    self._p = None
                    if shutil.which("systemd-run") and os.path.exists(os.path.join(run_dir, "bus")):
                        self._p = subprocess.Popen(scoped, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                                   cwd=self.cwd, env=env)
                        try:                                     # no user manager? run it plainly
                            # (a turn cancelled in this first second also exits nonzero:
                            # that must not launch the command a second time, unscoped)
                            if (self._p.wait(timeout=1.0) != 0 and os.path.getsize(out_path) == 0
                                    and not self.cancelled):
                                self._p = None
                        except subprocess.TimeoutExpired:
                            pass
                    if self._p is None and not self.cancelled:
                        err.seek(0)
                        err.truncate()
                        self._p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                                   cwd=self.cwd, env=env)
                if self._read(out_path) != "stalled" or attempt == 2:
                    break
                self._truncate(size0)                    # nothing ran yet: ask once more, cleanly
                self.status = "retrying"
                self.retried = True
                self.stall = None
                self.t0 = self.last_event = time.time()
            if self.cancelled and not self.started:
                self._truncate(size0)
            if os.path.exists(err_path):
                with open(err_path) as f:
                    self.err = f.read()[-4000:]
            if not self.local and self._p is not None and not self.started and (
                    self._p.returncode == 97 or "sudo:" in self.err or "unshare:" in self.err):
                self.err = ("didn't send: couldn't hide your notes from the cloud model "
                            "(needs passwordless sudo + unshare)\n" + self.err[-300:])
        except FileNotFoundError:
            self.err = "pi-rust isn't installed (apps/agents/install.sh)"
        except Exception as e:  # noqa: BLE001
            self.err = "%s: %s" % (type(e).__name__, e)
        finally:
            for pth in (out_path, err_path):
                try:
                    os.remove(pth)
                except OSError:
                    pass
            self.done = True

    def _truncate(self, size0):
        try:
            if size0 is None:
                os.remove(self.session)
            else:
                os.truncate(self.session, size0)
        except OSError:
            pass

    def _read(self, out_path):
        with open(out_path) as f:
            buf = ""
            while True:
                chunk = f.readline()
                if chunk:
                    buf += chunk
                    if buf.endswith("\n"):
                        try:
                            self._event(json.loads(buf))
                        except ValueError:
                            pass
                        buf = ""
                    continue
                if self._p.poll() is not None:
                    for ln in (buf + f.read()).splitlines():
                        try:
                            self._event(json.loads(ln))
                        except ValueError:
                            pass
                    return "exited"
                if (self.stall and not self.started and not self.cancelled
                        and time.time() - self.t0 > self.stall):
                    self._p.terminate()
                    try:
                        self._p.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self._p.kill()
                    return "stalled"
                time.sleep(0.1)

    def cancel(self):
        self.cancelled = True
        if self._p is not None and self._p.poll() is None:
            self._p.terminate()

    def reply(self):
        if self.cancelled:
            return clean(self.text) + ("\n" if self.text.strip() else "") + "(stopped)"
        out = clean(self.text)
        if out:
            return out
        err = [ln for ln in self.err.strip().splitlines() if ln.strip() and "theme" not in ln.lower()]
        return "\n".join(err[-3:]) or "(no reply)"


def _fake_run(turn):
    for st in ("thinking", "running bash ls", "writing"):
        turn.status = st
        if st.startswith("running"):
            turn.tools.append("bash: ls")
        time.sleep(0.4)
    turn.text = "Fake reply. Ask me more."


# ---------------------------------------------------------------- dictation
RATE = 16000
FLOOR_DB, TOP_DB, HEARD_DB = -80.0, -20.0, -58.0


def voice_ok():
    """Can this device turn speech into text (voice front or a Whisper server)?"""
    if FAKE:
        return True
    try:
        import voiceapi
        if voiceapi.usable():
            return True
    except Exception:  # noqa: BLE001
        pass
    return bool(cp0providers.voice().get("stt_url"))


def _level_wav(pcm, rate=RATE):
    """PCM -> WAV with a quiet take raised to about -3 dBFS (Whisper's voice
    detector drops quiet speech whole)."""
    import io
    import numpy as np
    a = np.frombuffer(pcm[:len(pcm) // 2 * 2], "<i2").astype(np.float32)
    if len(a):
        a = np.clip(a * min(40.0, 0.7 * 32767 / max(1.0, float(np.abs(a).max()))), -32767, 32767)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(a.astype("<i2").tobytes())
    return out.getvalue()


def stt_whisper(pcm):
    """A whole take -> text through AGENT_STT_URL (comma list: first that answers)."""
    import requests
    urls = [u.strip() for u in (cp0providers.voice().get("stt_url") or "").split(",") if u.strip()]
    models = [m.strip() for m in (cp0providers.voice().get("stt_model") or "").split(",")]
    if not urls:
        raise RuntimeError("no voice front and no AGENT_STT_URL")
    wav = _level_wav(pcm)
    err = None
    for i, url in enumerate(urls):
        data = {"language": "en", "prompt": cp0.setting("AGENT_STT_PROMPT", "") or ""}
        mdl = models[i] if i < len(models) else (models[-1] if models else "")
        if mdl:
            data["model"] = mdl
        try:
            r = requests.post(url, files={"file": ("voice.wav", wav, "audio/wav")}, data=data, timeout=(2, 60))
            r.raise_for_status()
            return (r.json().get("text") or "").strip()
        except Exception as e:  # noqa: BLE001
            err = e
    raise err


class Dictation:
    """space, speak, space: one take from the mic to text, in the background.

    d = Dictation(); ...draw d.level (0..1), d.ready (mic open), d.seconds()...
    d.stop() when the user presses space again; then wait for d.done:
    d.text (str) or d.err. d.cancel() throws it away. Nothing touches the card.
    """

    def __init__(self, max_secs=60):
        self.level, self.ready, self.heard = 0.0, False, 0.0
        self.text, self.err, self.done = "", None, False
        self.stopped = False
        self.cancelled = False
        self.t0 = time.time()
        self.max_secs = max_secs
        self.history = []
        threading.Thread(target=self._run, daemon=True).start()

    def seconds(self):
        return time.time() - self.t0

    def _on_level(self, lv):
        self.level = lv
        self.history.append(lv)
        del self.history[:-200]
        if lv >= (HEARD_DB - FLOOR_DB) / (TOP_DB - FLOOR_DB):
            self.heard = time.time()

    def _run(self):
        try:
            if FAKE:
                self.ready = True
                while not self.stopped and not self.cancelled:
                    self._on_level(0.3 + 0.3 * math.sin(time.time() * 5))
                    time.sleep(0.05)
                time.sleep(0.4)
                self.text = os.environ.get("AGENT_FAKE_SAID", "blink the led twice a second")
                return
            import voiceapi
            try:
                text, _eng = voiceapi.transcribe_stream(
                    stop=lambda: self.stopped or self.cancelled, on_level=self._on_level,
                    on_start=lambda: setattr(self, "ready", True), max_secs=self.max_secs)
                self.text = (text or "").strip()
            except voiceapi.VoiceError as e:     # front down: the take we kept goes to Whisper
                if self.cancelled:
                    return
                if not e.pcm:
                    raise
                self.text = stt_whisper(e.pcm)
        except Exception as e:  # noqa: BLE001
            self.err = "%s: %s" % (type(e).__name__, str(e)[:80])
        finally:
            self.done = True

    def stop(self):
        self.stopped = True

    def cancel(self):
        self.cancelled = True
