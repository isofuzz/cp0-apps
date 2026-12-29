"""agent: a pi-rust firmware engineer living inside one project. UI-free.

Each message is one pi turn (sdk/python/cp0agent.Turn: JSON event stream, its own
memory-capped systemd scope, cloud turns with personal files hidden, a stalled
cloud model retried once) in the project folder, against the project's own
session (.agent/session.jsonl), so the conversation carries across turns and
app launches. Its prompt is focused on purpose (a small local model follows it
better): agent_prompt.md (the loop and the tools) + a few lines about this
project and the board plugged in; pi's skill and AGENTS.md discovery are off.

The fix loop lives in the tools, not only in the prompt: cp0-fw build counts
the tries of this request (CP0_FW_TURN, buildloop.py), says when the same
errors came back, and refuses a 6th failed build. If the model ends without a
reply (or is stopped), the reply is made from the loop state ("Stuck: ...").

Ask(...).start() runs in the background: .done .reply .tools .stage() .cancel().
"""
import json
import os
import re
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
_SDK = os.path.normpath(os.path.join(HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.append(_SDK)                    # cp0agent from the repo if the SDK copy is older

import boards       # noqa: E402
import buildloop    # noqa: E402
import cp0agent as ca   # noqa: E402

HOME = os.path.expanduser("~")
PROMPT = os.path.join(HERE, "agent_prompt.md")
TOOLS = "read,bash,edit,write,ls,grep"
MAX_STEPS = 40                               # a full loop: facts, 5 builds with fixes, flash, serial
MAX_TIME = 600
CLOUD_STALL = 40
MODEL_SETTINGS = ("FLASHER_MODELS", "AGENT_MODELS")


def cloud_fallback():
    """May a request meant for an unreachable local model go to a cloud model
    instead? Setting CLOUD_FALLBACK: "1" (default, as before) yes; "0" never
    (the reply says the local model is off)."""
    try:
        import cp0
        v = cp0.setting("CLOUD_FALLBACK", "1")
    except Exception:                                   # noqa: BLE001
        v = os.environ.get("CP0_CLOUD_FALLBACK") or "1"
    return str(v).strip().lower() not in ("0", "no", "false", "off")


def _choice_file():
    import projects
    return os.path.join(projects.ROOT, ".flasher.json")


# ---------------------------------------------------------------- models
def models():
    return ca.load_models()


def toggles(ms=None):
    """The models alt cycles through: FLASHER_MODELS, else AGENT_MODELS (local Qwen, then GLM)."""
    return ca.toggle_list(ms if ms is not None else models(), MODEL_SETTINGS)


def chosen_model(ms=None):
    ms = ms if ms is not None else models()
    try:
        with open(_choice_file()) as f:
            m = json.load(f).get("model")
        if m in ms:
            return m
    except (OSError, ValueError):
        pass
    t = toggles(ms)
    return t[0] if t else None


def set_model(key):
    path = _choice_file()
    try:
        with open(path) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d["model"] = key
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(d, f, indent=2)


def is_local(key, ms=None):
    return bool(((ms if ms is not None else models()).get(key) or {}).get("local"))


def short_model(key, ms=None):
    """'qwen4 · local' / 'glm-5.4 · cloud' for titles."""
    if not key:
        return "no model"
    return "%s · %s" % (ca.short_name(key), "local" if is_local(key, ms) else "cloud")


def list_models():
    """Every configured model, the user's own machines first."""
    ms = models()
    return sorted(ms, key=lambda k: (not ms[k]["local"], k))


def reachable(key):
    return ca.reachable(models().get(key))


def binary():
    for c in (os.path.join(HOME, ".local/bin/pi-rust"),):
        if os.path.exists(c):
            return c
    import shutil
    return shutil.which("pi-rust")


# ---------------------------------------------------------------- prompt
def _system(project, device):
    parts = []
    try:
        with open(PROMPT) as f:
            parts.append(f.read())
    except OSError:
        pass
    if device:
        dev = "%s (USB %s, family %s) on %s" % (device.name, device.id, device.family or "unknown",
                                                device.where())
    elif boards.usb_mode() != "host":
        dev = "nothing can be seen: the USB-SW switch is on Slave"
    else:
        dev = "nothing plugged in right now"
    parts.append("## This session\nproject: %s (folder %s)\nboard set for the project: %s\nplugged in: %s\n"
                 "libraries set: %s\nbuild tries per request: %d\n" % (
                     project.name, project.path, project.fqbn or "(none yet: step 1)", dev,
                     ", ".join(project.meta.get("libraries") or []) or "none", buildloop.MAX_TRIES))
    d = os.path.join(project.path, ".agent")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "system.md")
    with open(path, "w") as f:
        f.write("\n\n".join(parts))
    return path


# ---------------------------------------------------------------- tool lines
def _cmd_of(args):
    return str((args or {}).get("command") or "").strip()


def label(name, args):
    """The dim line shown while a tool runs: what it's doing, in a few words."""
    if name == "bash":
        c = _cmd_of(args)
        m = re.search(r"cp0-fw\s+(\w+)(.*)", c)
        if m:
            sub, rest = m.group(1), m.group(2).strip()
            rest = re.sub(r"--(yes|json)\b", "", rest).strip().strip("'\"")
            return {"build": "building", "run": "build, flash, serial", "pins": "board pins",
                    "detect": "what's plugged in", "info": "asking the chip", "monitor": "reading serial",
                    "flash": "flashing"}.get(sub, ("%s %s" % (sub, rest[:40])).strip())
        m = re.search(r"cp0-tool\s+(search|fetch|pdf|datasheet)\s+(.*)", c)
        if m:
            return "%s %s" % (m.group(1), m.group(2).strip().strip("'\"")[:40])
        return "$ " + c[:44]
    if name in ("edit", "write", "read"):
        p = os.path.basename(str((args or {}).get("path") or (args or {}).get("file_path") or ""))
        return {"edit": "edited", "write": "wrote", "read": "read"}[name] + " " + p
    return ca.tool_label(name, args, long=True)


def on_result(name, args, text, is_error):
    """Rewrite a tool's line from its result: 'build 2/5: 3 errors', 'built in 6 s'."""
    if name != "bash" or "cp0-fw" not in _cmd_of(args):
        return None
    t = text or ""
    m = re.search(r"BUILD FAILED \(try (\d+) of (\d+)[^)]*\): (\d+ errors?)", t)
    if m:
        same = " (same)" if "SAME ERRORS" in t else ""
        return "build %s/%s: %s%s" % (m.group(1), m.group(2), m.group(3), same)
    m = re.search(r"BUILD OK \(try (\d+), ([\d.]+) s", t)
    if m:
        extra = " · flashed" if "FLASHED" in t else ""
        return "built (try %s, %s s)%s" % (m.group(1), m.group(2), extra)
    if t.startswith("NOT BUILT"):
        return "build: out of tries"
    if t.startswith("BUILD NOT RUN"):
        return "build host down"
    m = re.match(r"datasheet: (\S+)", t)
    if m:
        return "datasheet %s" % os.path.basename(m.group(1))[:36]
    return None


# ---------------------------------------------------------------- a turn
class Ask:
    def __init__(self, project, text, device=None, model=None, spoken=False):
        self.project, self.text, self.device = project, text, device
        self.spoken = spoken
        self.done = False
        self.reply = ""
        self.started = None
        self.turn = None
        self.note = ""
        self.model = model
        self.tools = []
        self.queued = False

    def start(self):
        self.started = time.time()
        tid = uuid.uuid4().hex[:12]
        buildloop.begin(self.project.path, tid)          # a fresh try budget for this request
        self.project.snapshot(self.text)
        ms = models()
        key = self.model or chosen_model(ms)
        if key and ms.get(key, {}).get("local") and not ca.reachable(ms.get(key)):
            if not cloud_fallback():                     # the project never leaves this device
                self.reply = ("(local model off: %s isn't answering, and CLOUD_FALLBACK=0 keeps this "
                              "project off cloud models. Try again when it's up.)" % ca.short_name(key))
                self.model = key
                self.done = True
                return self
            alt = next((k for k in toggles(ms) if k != key and not ms[k]["local"]), None)
            if alt:
                self.note = "(%s is off, asked %s)\n" % (ca.short_name(key), ca.short_name(alt))
                key = alt
        self.model = key
        m = ms.get(key) or {}
        sess = os.path.join(self.project.path, ".agent", "session.jsonl")
        env = {"PATH": "%s:%s/.local/bin:%s" % (HERE, HOME, os.environ.get("PATH", "")),
               "CP0_FW_PROJECT": self.project.path, "CP0_FW_TURN": tid}
        try:
            import cp0providers
            env.update(cp0providers.turn_env(key) if key else {})   # that model's own key, if it has one
        except Exception:                                           # noqa: BLE001
            pass
        self.turn = ca.Turn(sess, key, self._message(), local=bool(m.get("local")),
                            system=_system(self.project, self.device), cwd=self.project.path, env=env,
                            tools=TOOLS, no_skills=True, no_context=True, private_skills=False,
                            max_time=MAX_TIME, max_steps=MAX_STEPS, keep_steps=False,
                            stall=None if m.get("local") else CLOUD_STALL, cloud_note="",
                            label=label, on_result=on_result, fake=self._fake)
        self.tools = self.turn.tools
        if m.get("local") and not boards.fake():
            import threading
            turn = self.turn

            def check():
                if ca.server_busy(m.get("base")):
                    turn.queued = True
            threading.Thread(target=check, daemon=True).start()
        import threading
        threading.Thread(target=self._wait, daemon=True).start()
        return self

    def _message(self):
        """The user's text, plus a note if they hit undo since the last turn."""
        text = ("[voice] " if self.spoken else "") + self.text
        p = os.path.join(self.project.path, ".agent", "undone")
        try:
            with open(p) as f:
                lab = f.read().strip()
            os.remove(p)
            return ("(The user pressed undo: the sketch is back to how it was before "
                    "\"%s\". Re-read it.)\n\n%s" % (lab or "your last change", text))
        except OSError:
            return text

    def _wait(self):
        t = self.turn
        while not t.done:
            time.sleep(0.2)
        st = buildloop.load(self.project.path)
        out = tidy(t.reply()) if t.text.strip() else ""
        if t.cancelled:
            out = (out + "\n" if out else "") + "(stopped)"
            if st.get("tries"):
                out += " " + buildloop.status_text(st)
        elif not out:
            # The model ended without a word (time/step cap, or a small model
            # that just stops): say where the loop got to instead of nothing.
            out = buildloop.summary(st) or t.reply()
        self.reply = self.note + out
        self.done = True

    @property
    def status(self):
        return self.turn.status if self.turn else "starting"

    def stage(self):
        """What it's doing right now, in a few words, for the working line."""
        t = self.turn
        if t and t.status.startswith("running bash") and t.tools and t.tools[-1] in (
                "building", "build, flash, serial", "flashing", "reading serial"):
            st = self.project.stage()                  # what cp0-fw itself says it's doing
            if (st.get("time") or 0) >= (self.started or 0) and st.get("stage"):
                return st["stage"]
        if t and t.queued and not t.started:
            return "%s is busy, you're next" % ca.short_name(self.model)
        if t and t.status.startswith("running"):
            return (t.tools[-1] if t.tools else t.status)[:40]
        if t and t.status == "writing":
            return "writing the answer"
        return {"starting": "starting", "thinking": "thinking", "planning a step": "thinking",
                "retrying": "retrying", "finishing": "finishing"}.get(self.status, self.status)

    def busy_waiting(self):
        """A local model hasn't started: the alt key can hand the request to the other one."""
        t = self.turn
        return bool(t and not t.started and not t.done and (t.queued or (
            is_local(self.model) and time.time() - t.last_event > 15)))

    def cancel(self):
        if self.turn:
            self.turn.cancel()

    # ---- preview off the device
    def _fake(self, turn):
        steps = [("read", {"path": "blink.ino"}, None),
                 ("bash", {"command": "cp0-fw pins"}, None),
                 ("edit", {"path": "blink.ino"}, None),
                 ("bash", {"command": "cp0-fw build"}, "BUILD FAILED (try 1 of 5, on gpu-box, 2.1 s): 2 errors"),
                 ("edit", {"path": "blink.ino"}, None),
                 ("bash", {"command": "cp0-fw build"}, "BUILD OK (try 2, 6.0 s on gpu-box)")]
        st = buildloop.load(self.project.path)
        for i, (name, args, res) in enumerate(steps):
            if turn.cancelled:
                return
            turn._event({"type": "tool_execution_start", "toolCallId": str(i), "toolName": name, "args": args})
            if "build" in _cmd_of(args):
                self.project.set_stage("building on gpu-box (try %d/5)" % (len(st.get("tries") or []) + 1))
            time.sleep(float(os.environ.get("FLASHER_FAKE_STEP", "0.5")))
            if res and "FAILED" in res:
                buildloop.record(self.project.path, st, False, {"count": 2, "errors": [
                    {"file": "blink.ino", "line": 3, "msg": "expected ';'"}], "lib_install_failed": []})
            elif res:
                buildloop.record(self.project.path, st, True, seconds=6.0, host="gpu-box")
            turn._event({"type": "tool_execution_end", "toolCallId": str(i), "toolName": name,
                         "result": {"content": [{"type": "text", "text": res or ""}]}})
        turn.status = "writing"
        self.project.set(about="blinks twice a second, ticks on serial")
        turn.text = ("Done: the LED blinks twice a second and it counts on serial.\n"
                     "Saw: it compiles (try 2); no board plugged in to flash.\n"
                     "Next: plug the XIAO in and say 'flash it'.")


def tidy(text):
    """Keep the Done/Saw/Next block; drop the narration in front of it."""
    text = ca.clean(text or "").strip()
    m = re.search(r"(Done|Saw|Next|Stuck|Tried|Not yet):", text)
    if m and m.start() > 0:
        text = text[m.start():]
    return re.sub(r"\s*(?<!^)(Saw|Next|Tried):", r"\n\1:", text).strip()


def history(project, limit=40):
    """Past (role, text) turns from the session file, for redrawing the chat."""
    out = []
    path = os.path.join(project.path, ".agent", "session.jsonl")
    try:
        with open(path) as f:
            for ln in f:
                try:
                    e = json.loads(ln)
                except ValueError:
                    continue
                msg = e.get("message") if isinstance(e.get("message"), dict) else e
                role = msg.get("role")
                if role not in ("user", "assistant"):
                    continue
                c = msg.get("content")
                if isinstance(c, list):
                    c = " ".join(x.get("text", "") for x in c
                                 if isinstance(x, dict) and x.get("type") == "text")
                if not isinstance(c, str) or not c.strip():
                    continue
                if role == "user":
                    c = re.sub(r"\n\n\[sent [^\]]*\]\s*$", "", c.strip())
                    c = re.sub(r"^\(The user pressed undo:.*?\)\n\n", "", c, flags=re.S)
                    c = c.replace("[voice] ", "")
                    out.append(("user", c))
                else:
                    out.append(("assistant", tidy(c)))
    except OSError:
        pass
    # a run of assistant messages (steps of one turn): keep the last one
    merged = []
    for role, text in out:
        if merged and role == "assistant" and merged[-1][0] == "assistant":
            merged[-1] = (role, text)
        else:
            merged.append((role, text))
    return merged[-limit:]
