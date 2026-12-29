"""cp0providers: which brains, which voice and which build hosts this device
uses, from one config file instead of code.

    ~/.config/cp0/agent-providers.toml      (setting AGENT_PROVIDERS moves it)

The example with every field explained: apps/agents/agent-providers.example.toml;
what each capability changes: apps/agents/SETUP.md. Shared by the agent app,
the flasher, voiceapi and cp0agent.

Without the file nothing breaks: models come from pi's own
~/.pi/agent/models.json, the voice from VOICE_URL / AGENT_STT_URL /
AGENT_TTS_URL in ~/.config/cp0/settings, places from the host names, and the
cloud hiding is the generic part only (pi's private sessions and skills).

Nothing here reads a secret: token files are named, read only by
token_for() at the moment a request or a turn needs one.
"""
import json
import os
import re

import cp0

HOME = os.path.expanduser("~")
PATH = os.path.expanduser(cp0.setting("AGENT_PROVIDERS", "~/.config/cp0/agent-providers.toml")
                          or "~/.config/cp0/agent-providers.toml")
_CACHE = {"mtime": None, "data": {}}


def load():
    """The whole config as a dict ({} without a file). Re-read when it changes."""
    try:
        mt = os.path.getmtime(PATH)
    except OSError:
        _CACHE.update(mtime=None, data={})
        return {}
    if mt != _CACHE["mtime"]:
        try:
            import tomllib
            with open(PATH, "rb") as f:
                data = tomllib.load(f)
        except Exception:  # noqa: BLE001  (a broken file: behave as if there were none)
            data = {}
        _CACHE.update(mtime=mt, data=data)
    return _CACHE["data"]


def expand(p):
    return os.path.expanduser(p) if isinstance(p, str) else p


def token_for(entry):
    """A backend's token: from its token_file, else the environment variable
    named in token_env. None if neither. Never log or print it."""
    if not entry:
        return None
    path = expand(entry.get("token_file"))
    if path:
        try:
            with open(path) as f:
                return f.read().strip() or None
        except OSError:
            return None
    env = entry.get("token_env")
    return os.environ.get(env) if env else None


# ---------------------------------------------------------------- places
def place_label(name):
    """A host's name -> what the user calls it ([places] in the config:
    gpu-box = "compute"). Unknown names stay as they are."""
    if not name:
        return name
    places = load().get("places") or {}
    return places.get(name, name)


def place_of_url(url):
    """A base URL -> a place word: "cloud" for a public host, else the
    host's short name (then place_label)."""
    host = re.sub(r"^\w+://", "", url or "").split("/")[0].split(":")[0]
    if not host:
        return None
    if not is_local_host(host):
        return "cloud"
    return place_label(host.split(".")[0] if not re.match(r"^\d", host) else host)


def is_local_host(host):
    """A host on the user's own network: a bare name (mesh/LAN), or a
    private, CGNAT (Tailscale/Headscale) or loopback address."""
    if not host:
        return False
    if "." not in host or host.endswith((".local", ".lan", ".home.arpa", ".internal")):
        return True
    return bool(re.match(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.|127\.)",
                         host))


# ---------------------------------------------------------------- models
def model_entries():
    """[[model]] entries in order (the first is the default), each a dict
    with at least "id" ('provider/model' as pi knows it)."""
    return [m for m in (load().get("model") or []) if isinstance(m, dict) and m.get("id")]


def model_entry(key):
    for m in model_entries():
        if m["id"] == key:
            return m
    return None


def model_order():
    """The configured model keys (alt cycles them; first = default), or None."""
    ms = model_entries()
    return [m["id"] for m in ms] if ms else None


def describe(key, pi_model=None):
    """What a model is, for labels and capability checks:
    {label, place, cloud, vision, tools, status_url, wakes}.
    Config fields win; otherwise from pi's models.json entry (pi_model:
    {prov, id, base, image, local}) and the URL."""
    e = model_entry(key) or {}
    pm = pi_model or {}
    mid = (key or "").split("/", 1)[-1]
    word = re.match(r"[a-zA-Z]+", pm.get("id") or mid)
    base = e.get("base_url") or pm.get("base")
    cloud = e.get("cloud")
    if cloud is None:
        cloud = not pm.get("local", is_local_host(re.sub(r"^\w+://", "", base or "").split("/")[0].split(":")[0]))
    place = e.get("place") or ("cloud" if cloud else place_of_url(base) or "local")
    return {"label": e.get("label") or (word.group(0).lower() if word else mid),
            "place": place_label(place),
            "cloud": bool(cloud),
            "vision": e.get("vision", pm.get("image", False)),
            "tools": e.get("tools", True),
            "status_url": e.get("status_url"),
            "wakes": bool(e.get("wake")),
            "context": e.get("context")}


def model_status(key, timeout=3):
    """Can this model answer now? -> "up" | "asleep" | "gaming" | "waking" |
    "offline", or None when the config gives nothing to ask (then it's pi's
    provider: the caller checks that). Uses the entry's status_url
    ({"state": ...}) if it has one, else its server's /models. Never wakes."""
    import requests
    e = model_entry(key) or {}
    hdr = {}
    tok = token_for(e)
    if tok:
        hdr["Authorization"] = "Bearer " + tok
    if e.get("status_url"):
        try:
            r = requests.get(e["status_url"], headers=hdr, timeout=(timeout, timeout))
            if r.status_code == 200:
                st = (r.json() or {}).get("state") or "offline"
                return {"up": "up", "gaming": "gaming", "waking": "waking"}.get(st, "asleep")
        except Exception:  # noqa: BLE001
            pass
    for url in [u for u in (e.get("base_url"), e.get("fallback_url")) if u]:
        try:
            r = requests.get(url.rstrip("/") + "/models", headers=hdr if url == e.get("base_url") else {},
                             timeout=(timeout, timeout))
            if r.status_code < 400:
                return "up"
        except Exception:  # noqa: BLE001
            continue
    if not (e.get("status_url") or e.get("base_url")):
        return None
    return "asleep" if e.get("wake") else "offline"


def _pi_entry(e, url, keyed):
    """The models.json provider entry for a config model of kind "openai"."""
    caps = ["text", "image"] if e.get("vision") else ["text"]
    return {"baseUrl": url.rstrip("/"),
            "api": "openai-completions",
            # pi reads a bare name as "the key is in this environment variable":
            # the app sets it only in that model's own turns (turn_env)
            "apiKey": (e.get("key_env") or "CP0_MODEL_KEY") if keyed else "none",
            "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": bool(e.get("reasoning"))},
            "models": [{"id": e["id"].split("/", 1)[1], "name": e.get("name") or e["id"],
                        "reasoning": bool(e.get("reasoning")), "input": caps,
                        "contextWindow": int(e.get("context") or 32768),
                        "maxTokens": int(e.get("max_tokens") or 4096),
                        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}]}


def ensure_pi_models(models_json):
    """Config models of kind "openai" (an OpenAI-compatible server pi
    doesn't know yet) go into pi's models.json as their own provider; the
    base_url if it answers, else fallback_url. Other providers are left
    exactly as they are; the file is only written when something differs.
    Returns the keys it (re)wrote."""
    import requests
    todo = [e for e in model_entries() if e.get("kind") == "openai" and "/" in e["id"]]
    if not todo:
        return []
    try:
        with open(models_json) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    provs = d.setdefault("providers", {})
    changed = []
    for e in todo:
        prov = e["id"].split("/", 1)[0]
        url, keyed = e.get("base_url"), bool(e.get("token_file") or e.get("token_env"))
        if e.get("fallback_url"):
            try:
                tok = token_for(e)
                r = requests.get(url.rstrip("/") + "/models", timeout=(3, 5),
                                 headers={"Authorization": "Bearer " + tok} if tok else {})
                if r.status_code == 404:             # not there (yet): the fallback, without a key
                    url, keyed = e["fallback_url"], False
            except Exception:  # noqa: BLE001  (down right now: keep what's written)
                if provs.get(prov):
                    continue
        want = _pi_entry(e, url, keyed)
        if provs.get(prov) != want:
            provs[prov] = want
            changed.append(e["id"])
    if changed:
        tmp = models_json + ".tmp"
        with open(tmp, "w") as f:
            json.dump(d, f, indent=2)
            f.write("\n")
        os.chmod(tmp, os.stat(models_json).st_mode & 0o777)
        os.replace(tmp, models_json)
    return changed


def turn_env(key):
    """Environment for one pi turn on this model: its key, if it has one
    (named in models.json's apiKey). Nothing for other models."""
    e = model_entry(key)
    if not e or not (e.get("token_file") or e.get("token_env")):
        return {}
    tok = token_for(e)
    return {(e.get("key_env") or "CP0_MODEL_KEY"): tok} if tok else {}


def wake_url(key):
    """Where to ask for this model's host to be woken (POST), or None."""
    e = model_entry(key) or {}
    w = e.get("wake")
    if isinstance(w, str) and w.startswith("http"):
        return w
    if w is True or w == "voice":                    # the voice backend's /wake
        v = voice()
        return v["url"].rstrip("/") + "/v1/device/wake" if v.get("kind") == "voice-front" and v.get("url") else None
    return None


# ---------------------------------------------------------------- voice
def voice():
    """The speech backend:
    {"kind": "voice-front" | "openai" | "none", "url", "token_file",
     "stt_url", "stt_model", "tts_url", "tts_model", "tts_voice",
     "hosts": [{"name", "label"}]}.
    Without a [voice] table: from the old settings (VOICE_URL, AGENT_STT_URL...)."""
    v = dict(load().get("voice") or {})
    if not v:
        if cp0.setting("VOICE_URL"):
            v = {"kind": "voice-front", "url": cp0.setting("VOICE_URL"),
                 "token_file": cp0.setting("VOICE_TOKEN_FILE", "~/.config/voice/token")}
        elif cp0.setting("AGENT_STT_URL") or cp0.setting("AGENT_TTS_URL"):
            v = {"kind": "openai"}
        else:
            v = {"kind": "none"}
    v.setdefault("kind", "voice-front" if v.get("url") else "openai" if v.get("stt_url") else "none")
    for k, s in (("stt_url", "AGENT_STT_URL"), ("stt_model", "AGENT_STT_MODEL"), ("tts_url", "AGENT_TTS_URL"),
                 ("tts_model", "AGENT_TTS_MODEL"), ("tts_voice", "AGENT_TTS_VOICE")):
        if not v.get(k) and cp0.setting(s):
            v[k] = cp0.setting(s)
    if v.get("url"):
        v["url"] = v["url"].rstrip("/")
    v["hosts"] = [h if isinstance(h, dict) else {"name": str(h)} for h in (v.get("hosts") or [])]
    for h in v["hosts"]:
        h.setdefault("label", place_label(h["name"]))
    return v


def voice_hosts():
    """[(name, label)] the user can pick for speech, first = default ([] = no choice)."""
    return [(h["name"], h["label"]) for h in voice()["hosts"]]


# ---------------------------------------------------------------- privacy
GENERIC_HIDE = ["~/.pi/agent/sessions-private", "~/.pi/agent/private-skills"]
GENERIC_NOTE = "\n[cloud model this turn: the user's private files and skills are switched off]"


def privacy():
    """{"cloud_hide": [paths a cloud turn can't read], "cloud_note": text
    added to a cloud turn's message, "private_skills": dir or None,
    "markers": [strings in a tool call that mean it touched personal data]}.
    Only pi's own private dirs without a [privacy] table."""
    p = load().get("privacy") or {}
    skills = expand(p.get("private_skills", "~/.pi/agent/private-skills"))
    hide = GENERIC_HIDE + ([skills] if skills else []) + list(p.get("cloud_hide") or [])
    return {"cloud_hide": list(dict.fromkeys(expand(x) for x in hide)),
            "cloud_note": p.get("cloud_note", GENERIC_NOTE),
            "private_skills": skills if skills and os.path.isdir(skills) else None,
            "markers": list(p.get("markers") or []) + ["private-skills"]}


# ---------------------------------------------------------------- build hosts (flasher)
def builders():
    """[(name, url)] from [[builder]] entries, or None if there are none."""
    out = [(b.get("name") or b["url"], b["url"].rstrip("/")) for b in (load().get("builder") or [])
           if isinstance(b, dict) and b.get("url")]
    return out or None

