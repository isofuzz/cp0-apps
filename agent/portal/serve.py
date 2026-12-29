#!/usr/bin/env python3
"""cp0 agent config portal: a private, local editor for the agent's "brain".

Edit the files that shape the on-device pi agent -- its system prompt, your own
notes, the device notes and the skills -- in a browser on your Mac, then push +
deploy to the Cardputer with one button. It runs only on 127.0.0.1, so what you
type stays on your machine and your own infra (Gitea + the device); nothing goes
to a cloud model. The same files are editable on the device itself (/notes).

    python3 apps/agents/portal/serve.py            # opens http://127.0.0.1:8787
    python3 apps/agents/portal/serve.py --port N   # a different port
    python3 apps/agents/portal/serve.py --no-open  # don't open a browser

Save writes the file in the app checkout (apps/). Your notes go there too
(agents/APPEND_USER.md) unless AGENT_USER_NOTES / CP0_AGENT_USER_NOTES names
another file in the environment (e.g. in a private repo). Deploy commits only
the files this portal edits (`git commit -- paths`) in the repo that holds each
one, pushes that repo, then on the Cardputer does `git pull` + `cp0-skill
deploy` so the live prompt is rebuilt (your notes concatenated onto it). A notes
file named by AGENT_USER_NOTES is copied to the same place on the device (a
path under your home lands under the device's home); set AGENT_USER_NOTES in
the device's settings to the same path so it reads that copy.
The commit lists file names only -- this script never reads your text back to
you, and neither do I.
"""
import argparse
import glob
import json
import os
import shlex
import subprocess
import sys
import webbrowser
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))        # the cp0-apps clone (apps/)
DEVICE = os.environ.get("CP0_HOST", "cardputer")               # ssh host for the Cardputer
CATALOG_NOTES = os.path.join(REPO, "agent", "APPEND_USER.md")


def notes_path():
    """Your notes file: CP0_AGENT_USER_NOTES / AGENT_USER_NOTES, else the catalog
    copy (agents/main.py and cp0-skill resolve it the same way)."""
    p = os.environ.get("CP0_AGENT_USER_NOTES") or os.environ.get("AGENT_USER_NOTES")
    if p:
        return os.path.abspath(os.path.expanduser(p))
    return CATALOG_NOTES


def device_path(path):
    """Where a notes file named by AGENT_USER_NOTES goes on the device: the same
    path, with this machine's home swapped for the device's (~/...)."""
    home = os.path.expanduser("~")
    if path.startswith(home + os.sep):
        return "~/" + os.path.relpath(path, home)
    return path


def registry():
    """The editable files, in display order: the brain first, then the skills.
    id -> {label, rel (path under the repo), path (absolute), hint}. The id is
    the only thing a request may name, so arbitrary paths can never be written."""
    files = [
        ("mynotes", "My notes", "agents/APPEND_USER.md",
         "Your own thoughts, added to the agent's brain every turn. Plain language: "
         "who you are, how you want it to talk to you, standing preferences, facts to "
         "remember. Loaded after the built-in prompt, so your notes win on conflicts."),
        ("system", "System prompt", "agents/APPEND_SYSTEM.md",
         "The engineered brain (how the agent behaves). Edit with care."),
        ("device", "Device notes", "agents/AGENTS.md",
         "What the Cardputer is and its limits. Becomes ~/AGENTS.md on the device."),
    ]
    out = {}
    for fid, label, rel, hint in files:
        out[fid] = {"label": label, "rel": rel, "path": _abs(rel), "hint": hint}
    out["mynotes"]["path"] = notes_path()
    for path in sorted(glob.glob(os.path.join(REPO, "agent", "skills", "*", "*.md"))):
        rel = os.path.relpath(path, REPO)
        name, fname = rel.split(os.sep)[-2], os.path.basename(path)
        label = "Skill: " + name + ("" if fname == "SKILL.md" else " / " + fname[:-3])
        out["skill:" + name + "/" + fname] = {"label": label, "rel": rel, "path": _abs(rel),
                                               "hint": "A skill the agent loads on demand."}
    return out


def _abs(rel):
    p = os.path.normpath(os.path.join(REPO, rel))
    if not p.startswith(REPO + os.sep):
        raise ValueError("path escapes repo")
    return p


def _git(repo, *args, timeout=60):
    """(returncode, output). Output is kept exactly as git printed it (porcelain
    lines start with a space for unstaged changes, so never strip it)."""
    try:
        r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return 1, str(e)
    return r.returncode, r.stdout + r.stderr


def _toplevel(path):
    code, out = _git(os.path.dirname(path), "rev-parse", "--show-toplevel")
    return out.strip() if code == 0 else None


def _porcelain_paths(out):
    """File names from `git status --porcelain -z` (NUL separated, renames add
    the old name as an extra entry, which is skipped)."""
    names, parts, i = [], out.split("\0"), 0
    while i < len(parts):
        ent = parts[i]
        i += 1
        if len(ent) < 4:
            continue
        names.append(ent[3:])
        if ent[0] in "RC":
            i += 1
    return names


def deploy():
    """Commit the agent files this portal edits (only those, in the repo that
    holds each one), push each repo, then pull + cp0-skill deploy on the device.
    Push and device sync run even when there is nothing new to commit, so a
    deploy that failed half-way can simply be retried. Returns (ok, log). Only
    file names are logged, never contents."""
    log = []
    by_repo = {}
    for v in registry().values():
        top = _toplevel(v["path"])
        if top is None:
            log.append("not in a git repo, not committed: " + os.path.basename(v["path"]))
            continue
        by_repo.setdefault(top, []).append(os.path.relpath(os.path.realpath(v["path"]), os.path.realpath(top)))
    for top, rels in sorted(by_repo.items()):
        code, out = _git(top, "status", "--porcelain", "-z", "--", *rels)
        if code != 0:
            return False, "\n".join(log + ["git status failed in %s:" % top, out.strip()])
        changed = _porcelain_paths(out)
        tag = os.path.basename(top)
        if changed:
            log.append("%s changed: %s" % (tag, ", ".join(os.path.basename(c) for c in changed)))
            code, out = _git(top, "add", "--", *changed)
            if code != 0:
                return False, "\n".join(log + ["git add failed:", out.strip()])
            msg = "agent: edit brain via portal (" + ", ".join(sorted(os.path.basename(c) for c in changed)) + ")"
            code, out = _git(top, "commit", "-m", msg, "--", *changed)
            lines = out.strip().splitlines()
            log.append("commit: " + (lines[-1] if lines else "ok"))
            if code != 0 and "nothing to commit" not in out:
                return False, "\n".join(log + ["commit failed:", out.strip()])
        else:
            log.append("%s: nothing new to commit" % tag)
        code, out = _git(top, "push", "origin", "HEAD")
        log.append("push %s: %s" % (tag, "ok" if code == 0 else "FAILED\n" + out.strip()))
        if code != 0:
            return False, "\n".join(log)
    notes = registry()["mynotes"]["path"]
    copy_notes = notes != CATALOG_NOTES and os.path.isfile(notes)
    try:
        if copy_notes:                       # AGENT_USER_NOTES isn't in ~/apps: hand it over directly
            # A device copy that differs (edited there with /notes) is kept aside, never lost.
            dest = device_path(notes)
            where = ('"$HOME"/' + shlex.quote(dest[2:])) if dest.startswith("~/") else shlex.quote(dest)
            script = ('f=%s; mkdir -p "$(dirname "$f")" && cat > "$f.tmp" || exit 1; '
                      'if [ -f "$f" ] && ! cmp -s "$f" "$f.tmp"; then b="$f.device-$(date +%%Y%%m%%d-%%H%%M%%S)"; '
                      'cp -p "$f" "$b" && echo "kept the device copy as ${b#$HOME/}"; fi; '
                      'mv "$f.tmp" "$f"' % where)
            with open(notes, "rb") as f:
                r = subprocess.run(["ssh", DEVICE, script], stdin=f, capture_output=True, timeout=60)
            log.append("device notes copy: " + ("ok" if r.returncode == 0 else "FAILED"))
            log.extend("  " + ln for ln in r.stdout.decode("utf-8", "replace").strip().splitlines())
            if r.returncode != 0:
                return False, "\n".join(log)
        r = subprocess.run(
            ["ssh", DEVICE, "cd ~/apps && git pull --ff-only && python3 ~/apps/agents/cp0-skill deploy"],
            capture_output=True, text=True, timeout=120)
        log.append("device: " + ("ok" if r.returncode == 0 else "FAILED"))
        tail = (r.stdout + r.stderr).strip().splitlines()[-3:]
        log.extend("  " + ln for ln in tail)
        return r.returncode == 0, "\n".join(log)
    except Exception as e:  # noqa: BLE001
        return False, "\n".join(log + ["device sync failed: %s" % e])


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj))

    def log_message(self, *a):            # keep the terminal quiet
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        if path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if path == "/api/files":
            reg = registry()
            items = [{"id": k, "label": v["label"], "hint": v["hint"]} for k, v in reg.items()]
            return self._json(200, {"files": items, "host": DEVICE})
        if path == "/api/file":
            try:
                fid = (parse_qs(url.query).get("id") or [""])[0]
            except ValueError:
                return self._json(400, {"error": "bad query"})
            reg = registry()
            if fid not in reg:
                return self._json(404, {"error": "unknown file"})
            try:
                with open(reg[fid]["path"], encoding="utf-8") as f:
                    return self._json(200, {"id": fid, "content": f.read()})
            except FileNotFoundError:
                return self._json(200, {"id": fid, "content": ""})
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body must be a JSON object")
        except ValueError:
            return self._json(400, {"error": "bad request body"})
        if self.path == "/api/save":
            reg = registry()
            fid = body.get("id", "")
            if fid not in reg:
                return self._json(404, {"error": "unknown file"})
            content = body.get("content", "")
            if not isinstance(content, str):
                return self._json(400, {"error": "content must be text"})
            p = reg[fid]["path"]
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(content)
            return self._json(200, {"ok": True})
        if self.path == "/api/deploy":
            ok, log = deploy()
            return self._json(200, {"ok": ok, "log": log})
        return self._json(404, {"error": "not found"})


def main(argv):
    ap = argparse.ArgumentParser(description="cp0 agent config portal")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args(argv)
    url = "http://127.0.0.1:%d" % a.port
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    print("cp0 agent config portal  ->  %s" % url)
    print("editing: %s  (device: %s)" % (REPO, DEVICE))
    print("Ctrl+C to stop.")
    if not a.no_open:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main(sys.argv[1:])
