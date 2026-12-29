"""agentcode: a pi-rust engineer living inside one code project. UI-free.

Mirrors the flasher's agent (sdk/python/cp0agent.Turn: JSON event stream, memory-
capped scope, cloud files hidden, stall retry) but authors programs that run on
THIS device (servers, scripts, future apps), not firmware. Each message is one
turn in the project folder against .agent/session.jsonl, so it carries across
turns. The prompt (agent_prompt.md + a few project lines) is purpose-focused so
a small local model follows it; skill/AGENTS discovery is off.

Ask(...).start() runs in the background: .done .reply .tools .stage() .cancel().

When the picked model is local and its host is off, the turn goes to the first
cloud model in the list instead (the project's files then go to that provider).
CLOUD_FALLBACK=0 turns that off: the turn stops with "local model off" instead.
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
    sys.path.append(_SDK)

import codeproj       # noqa: E402
import cp0agent as ca  # noqa: E402

HOME = os.path.expanduser("~")
PROMPT = os.path.join(HERE, "agent_prompt.md")
TOOLS = "read,bash,edit,write,ls,grep"
MAX_STEPS = 40
MAX_TIME = 600
CLOUD_STALL = 40
MODEL_SETTINGS = ("CODE_MODELS", "AGENT_MODELS")


def cloud_fallback():
    """CLOUD_FALLBACK (default 1): may a turn for an unreachable local model go
    to a cloud model? 0 = never leave a local model."""
    import cp0
    return (cp0.setting("CLOUD_FALLBACK", "1") or "1").strip().lower() not in ("0", "no", "off", "false")


def _choice_file():
    return os.path.join(codeproj.ROOT, ".code.json")


def models():
    return ca.load_models()


def toggles(ms=None):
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
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path) as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    d["model"] = key
    with open(path, "w") as f:
        json.dump(d, f, indent=2)


def is_local(key, ms=None):
    return bool(((ms if ms is not None else models()).get(key) or {}).get("local"))


def short_model(key, ms=None):
    if not key:
        return "no model"
    return "%s · %s" % (ca.short_name(key), "local" if is_local(key, ms) else "cloud")


def list_models():
    ms = models()
    return sorted(ms, key=lambda k: (not ms[k]["local"], k))


def reachable(key):
    return ca.reachable(models().get(key))


def _system(project):
    parts = []
    try:
        with open(PROMPT) as f:
            parts.append(f.read())
    except OSError:
        pass
    parts.append("## This project\nname: %s (folder %s)\nlanguage: %s\nrun command: %s\nport: %d\n"
                 "about: %s\n" % (project.name, project.path, project.language, project.run_cmd,
                                  project.port, project.about or "(not set yet)"))
    d = os.path.join(project.path, ".agent")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "system.md")
    with open(path, "w") as f:
        f.write("\n\n".join(parts))
    return path


def _cmd_of(args):
    return str((args or {}).get("command") or "").strip()


def label(name, args):
    if name == "bash":
        c = _cmd_of(args)
        m = re.search(r"cp0-code\s+(\w+)(.*)", c)
        if m:
            sub = m.group(1)
            return {"run": "running it", "start": "running it", "stop": "stopping it",
                    "restart": "restarting", "logs": "reading logs", "status": "checking it"}.get(
                sub, ("%s %s" % (sub, m.group(2).strip()))[:40])
        return "$ " + c[:44]
    if name in ("edit", "write", "read"):
        p = os.path.basename(str((args or {}).get("path") or (args or {}).get("file_path") or ""))
        return {"edit": "edited", "write": "wrote", "read": "read"}[name] + " " + p
    return ca.tool_label(name, args, long=True)


class Ask:
    def __init__(self, project, text, model=None, spoken=False):
        self.project, self.text, self.spoken = project, text, spoken
        self.done, self.reply, self.started, self.turn = False, "", None, None
        self.note, self.model, self.tools, self.queued = "", model, [], False

    def start(self):
        self.started = time.time()
        tid = uuid.uuid4().hex[:12]
        self.project.snapshot(self.text)
        ms = models()
        key = self.model or chosen_model(ms)
        if key and ms.get(key, {}).get("local") and not ca.reachable(ms.get(key)):
            alt = next((k for k in toggles(ms) if k != key and not ms[k]["local"]), None)
            if not cloud_fallback():
                return self._finish_now("local model off (%s isn't reachable; CLOUD_FALLBACK=0 keeps "
                                        "this project off cloud models)" % ca.short_name(key), key)
            if alt:
                self.note = "(%s is off, asked %s)\n" % (ca.short_name(key), ca.short_name(alt))
                key = alt
        self.model = key
        m = ms.get(key) or {}
        sess = os.path.join(self.project.path, ".agent", "session.jsonl")
        # cp0-code (the agent's tool) is headless and fakes everything unless told
        # otherwise: device turns act for real on this app's project root, previews
        # stay on the sample projects.
        env = {"PATH": "%s:%s/.local/bin:%s" % (HERE, HOME, os.environ.get("PATH", "")),
               "CP0_CODE_PROJECT": self.project.path,
               "CP0_REAL": "0" if codeproj.fake() else "1",
               "CP0_CODE_DIR": codeproj.ROOT}
        try:
            import cp0providers
            env.update(cp0providers.turn_env(key) if key else {})
        except Exception:  # noqa: BLE001
            pass
        self.turn = ca.Turn(sess, key, self._message(), local=bool(m.get("local")),
                            system=_system(self.project), cwd=self.project.path, env=env,
                            tools=TOOLS, no_skills=True, no_context=True, private_skills=False,
                            max_time=MAX_TIME, max_steps=MAX_STEPS, keep_steps=False,
                            stall=None if m.get("local") else CLOUD_STALL, cloud_note="",
                            label=label, fake=self._fake)
        self.tools = self.turn.tools
        import threading
        threading.Thread(target=self._wait, daemon=True).start()
        return self

    def _finish_now(self, text, key):
        """End the turn before it starts (nothing is sent anywhere)."""
        self.model, self.reply, self.done = key, text, True
        return self

    def _message(self):
        return ("[voice] " if self.spoken else "") + self.text

    def _wait(self):
        t = self.turn
        while not t.done:
            time.sleep(0.2)
        out = _tidy(t.reply()) if t.text.strip() else ""
        if t.cancelled:
            out = (out + "\n" if out else "") + "(stopped)"
        elif not out:
            out = "(no reply)"
        self.reply = self.note + out
        self.done = True

    @property
    def status(self):
        if self.turn:
            return self.turn.status
        return "finishing" if self.done else "starting"

    def stage(self):
        t = self.turn
        if t and t.status.startswith("running bash") and t.tools:
            st = self.project.stage()
            if (st.get("time") or 0) >= (self.started or 0) and st.get("stage"):
                return st["stage"]
            return (t.tools[-1] if t.tools else "working")[:40]
        if t and t.status.startswith("running"):
            return (t.tools[-1] if t.tools else t.status)[:40]
        return {"starting": "starting", "thinking": "thinking", "planning a step": "thinking",
                "writing": "writing the answer", "finishing": "finishing"}.get(self.status, self.status)

    def cancel(self):
        if self.turn:
            self.turn.cancel()

    def _fake(self, turn):
        for i, (name, args, res) in enumerate([
                ("write", {"path": "app.py"}, None),
                ("bash", {"command": "cp0-code run %s" % self.project.name}, "started on 100.64.0.5:8080"),
                ("bash", {"command": "cp0-code logs %s" % self.project.name}, "listening on 8080")]):
            if turn.cancelled:
                return
            turn._event({"type": "tool_execution_start", "toolCallId": str(i), "toolName": name, "args": args})
            self.project.set_stage("running it")
            time.sleep(float(os.environ.get("CODE_FAKE_STEP", "0.4")))
            turn._event({"type": "tool_execution_end", "toolCallId": str(i), "toolName": name,
                         "result": {"content": [{"type": "text", "text": res or ""}]}})
        turn.status = "writing"
        self.project.set(about="serves hello over http on the mesh")
        turn.text = ("Done: it serves hello over http and is running on the mesh.\n"
                     "Saw: started on 100.64.0.5:8080, logged a request.\n"
                     "Next: query it, or say what to change.")


def _tidy(text):
    text = ca.clean(text or "").strip()
    m = re.search(r"(Done|Saw|Next|Stuck|Tried|Not yet):", text)
    if m and m.start() > 0:
        text = text[m.start():]
    return re.sub(r"\s*(?<!^)(Saw|Next|Tried):", r"\n\1:", text).strip()


def history(project, limit=40):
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
                    c = re.sub(r"\n\n\[sent [^\]]*\]\s*$", "", c.strip()).replace("[voice] ", "")
                    out.append(("user", c))
                else:
                    out.append(("assistant", _tidy(c)))
    except OSError:
        pass
    merged = []
    for role, text in out:
        if merged and role == "assistant" and merged[-1][0] == "assistant":
            merged[-1] = (role, text)
        else:
            merged.append((role, text))
    return merged[-limit:]
