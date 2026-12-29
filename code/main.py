#!/usr/bin/env python3
"""code: describe a program, an agent writes it and runs it on the Cardputer.

The sibling of the flasher, but the target is this device: small servers (IoT /
test / local endpoints, reachable over the mesh) and programs that can grow into
launcher apps. Pick a language (python runs here; rust / c++ compile on a build
host), say what you want, and a pi-rust agent writes it, runs it, reads the
output and fixes it. Servers are supervised and memory-capped, and you can
start / stop / query them here.

Keys (project list): enter open · n new · esc quit
Keys (a project):    type to steer · del erase · enter send · tab tools ·
                     up/down (Fn+f / Fn+x) scroll · esc back

Headless preview:  cp0-app test code wait:1 enter wait:1 esc esc
"""
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import cp0code
import cp0tts
import codeproj
import runner
import codebuild
import codegit
import agentcode as ag

W, H = cp0.W, cp0.H
ABOUT = ("Describe a program; a pi-rust agent writes it, runs it on this device, reads the "
         "output and fixes it. Two kinds of thing: small servers and programs you can later promote "
         "to a launcher app. Servers listen on every interface by default (CODE_BIND sets the "
         "address); your host firewall decides who can reach them. "
         "Pick the language when you make a project: python runs here as-is; rust and c++ compile "
         "on a build host. Servers are supervised and memory-capped; start, stop and read their "
         "logs from a project's tab menu. The agent steps across turns; esc stops it.")
LANG = [("python", "python  (runs here, no build)"), ("rust", "rust  (compiles on a build host)"),
        ("cpp", "c++  (compiles on a build host)")]
STATE_COLOR = {"running": cp0.GOOD, "crashed": cp0.BAD, "starting": cp0.WARN,
               "stopped": cp0.DIM, "new": cp0.DIM}
ACTIONS = ["run / restart", "stop", "logs", "status", "view / edit code", "speak replies",
           "promote to app", "coding model", "git", "rename", "delete project"]


def _lines(app, title, rows, hint="esc back"):
    """A simple scrollable coloured list (rows: [(text, color)])."""
    scroll = 0
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title(title)
            scroll = min(scroll, w.log_view(app, rows, scroll))
            app.hint(hint)
            app.show()
            for k in app.keys(0.3):
                if k.name in ("esc", "enter", "del"):
                    return
                if k.name in ("up", "f"):
                    scroll += 1
                elif k.name in ("down", "x"):
                    scroll = max(0, scroll - 1)
    finally:
        app.esc_quits = old


def pick_language(app):
    i = app.menu([lab for _, lab in LANG], "language")
    return LANG[i][0] if i is not None else None


def new_flow(app):
    name = app.input("what should this do? (a short name, or describe it)")
    if not name:
        return None
    lang = pick_language(app)
    if not lang:
        return None
    app.busy("creating...")
    pr = codeproj.new_project(codeproj.slug(name) or codeproj.auto_name(name), lang)
    return pr


def screen_list(app):
    sel = 0
    while app.running:
        states = runner.states()
        rows = ["+ new project"] + ["%s  ·  %s  ·  %s" % (
            pr.name[:16], st["state"], pr.language) for pr, st in states]
        i = app.menu(rows, title="code", selected=min(sel, len(rows) - 1),
                     hint="enter open  n new  esc quit")
        if i is None:
            return
        sel = i
        if i == 0:
            pr = new_flow(app)
        else:
            pr = states[i - 1][0]
        if pr:
            screen_project(app, pr)


def _header(app, pr, right=""):
    st = runner.status(pr)
    app.title(pr.name[:18], right=right or ("%s · %d" % (st["state"], pr.port)))
    return st


def screen_project(app, pr):
    entries = _history_entries(pr)
    buf, ask, scroll = [], None, 0
    flash = None
    ui = {"speak": False, "speaker": None}                # talk mode: off by default
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            if ask and ask.done:
                entries.append(("assistant", ask.reply))
                pr = codeproj.get(pr.path) or pr          # pick up about/meta the agent set
                if codegit.configured():
                    app.background(codegit.sync, pr.name, "agent: " + (pr.about or "update")[:50])
                if ui["speak"] and ask.reply and (cp0tts.tts_available() or codeproj.fake()):
                    if ui["speaker"]:
                        ui["speaker"].stop()
                    ui["speaker"] = cp0tts.Speaker(cp0tts.spoken_part(ask.reply), fake=codeproj.fake())
                ask, scroll = None, 0
            app.clear()
            _header(app, pr, right=("working" if ask else None))
            rows = [_fmt(e) for e in entries]
            if ask:
                rows.append(("· " + ask.stage(), cp0.ACCENT))
            scroll = min(scroll, w.log_view(app, rows, scroll))
            if flash and time.time() < flash[1]:
                app.hint(flash[0])
            elif ask:
                app.hint("esc stop  ·  working...")
            else:
                app.hint(("› " + "".join(buf) + "_") if buf else "type to steer  enter send  tab tools  esc back")
            app.show()
            for k in app.keys(0.2, raw=True):              # raw: f/x/z/c type letters; Fn gives arrows
                n = k.name
                if ask:
                    if n == "esc":
                        ask.cancel()
                    continue
                if n == "esc":
                    if ui["speaker"] and ui["speaker"].playing:   # esc first stops the voice
                        ui["speaker"].stop()
                        ui["speaker"] = None
                    elif buf:
                        buf = []
                    else:
                        return
                elif n == "enter":
                    text = "".join(buf).strip()
                    buf = []
                    if text:
                        if ui["speaker"]:                   # stop talking when you send the next message
                            ui["speaker"].stop()
                            ui["speaker"] = None
                        entries.append(("user", text))
                        ask = ag.Ask(pr, text).start()
                        scroll = 0
                elif n == "tab":
                    r = _actions(app, pr, ui)
                    if r is None:
                        return                              # deleted
                    pr, entries = r, _history_entries(pr)
                elif n == "del":
                    if buf:
                        buf.pop()
                elif n == "up":
                    scroll += 1
                elif n == "down":
                    scroll = max(0, scroll - 1)
                elif k.ch == "?" and not buf:
                    app.message(ABOUT, title="code")
                elif k.ch and k.ch.isprintable():
                    buf.append(k.ch)
    finally:
        app.esc_quits = old


def _history_entries(pr):
    return list(ag.history(pr))


def _fmt(e):
    role, text = e
    return (text, cp0.WHITE, "right") if role == "user" else (text, cp0.MID, "left")


def _actions(app, pr, ui):
    """Tab menu. Returns the (maybe renamed) project, or None if deleted."""
    st = runner.status(pr)
    rights = {"run / restart": st["state"], "coding model": ag.short_model(ag.chosen_model()),
              "git": codegit.state(),
              "speak replies": "on" if ui["speak"]
              else ("off" if (cp0tts.tts_available() or codeproj.fake()) else "no tts")}
    i = app.menu(["%s  %s" % (a, rights[a]) if a in rights else a for a in ACTIONS], pr.name[:18])
    if i is None:
        return pr
    act = ACTIONS[i]
    if act == "run / restart":
        app.busy("building...")
        b = codebuild.build(pr)
        if not b["ok"]:
            _lines(app, "build failed", [(b["error"] or "failed", cp0.BAD)]
                   + [(ln, cp0.MID) for ln in (b.get("log") or "").splitlines()[-20:]])
        else:
            app.busy("starting...")
            r = runner.restart(pr)
            s = runner.status(pr)
            app.message(("started.\n\n%s\nstate: %s" % (s["url"], s["state"])) if r["ok"]
                        else ("couldn't start:\n%s" % r.get("error")), title="run")
    elif act == "stop":
        r = runner.stop(pr)
        app.message("stopped." if r.get("ok") else "couldn't stop it:\n%s" % (r.get("error") or "unknown error"),
                    title="stop")
    elif act == "logs":
        _lines(app, "logs · " + pr.name[:14], [(ln or " ", cp0.WHITE) for ln in runner.logs(pr, 80)])
    elif act == "status":
        s = runner.status(pr)
        app.message("state: %s\nport: %d\nurl: %s\npid: %s\nmemory: %s MB\nlanguage: %s" % (
            s["state"], s["port"], s["url"], s["pid"] or "-", s["mem_mb"], pr.language), title="status")
    elif act == "view / edit code":
        paths = [os.path.join(pr.path, r) for r in sorted(pr.files())] or [pr.main_file()]
        if len(paths) == 1:
            path = paths[0]
        else:
            j = app.menu([os.path.basename(p) for p in paths], "which file")
            if j is None:
                return pr
            path = paths[j]
        if cp0code.edit(app, path, os.path.basename(path)):
            pr.snapshot("hand edit")
            if codegit.configured():
                app.background(codegit.sync, pr.name, "hand edit " + os.path.basename(path))
    elif act == "speak replies":
        if not (cp0tts.tts_available() or codeproj.fake()):
            app.message("no tts server set (voice tts_url).", title="speak")
        else:
            ui["speak"] = not ui["speak"]
            if not ui["speak"] and ui["speaker"]:
                ui["speaker"].stop()
                ui["speaker"] = None
            app.message("speak replies: " + ("on" if ui["speak"] else "off") + " (talk mode)", title="speak")
    elif act == "promote to app":
        _promote(app, pr)
    elif act == "coding model":
        k = _pick_model(app)
        if k:
            ag.set_model(k)
    elif act == "git":
        _screen_git(app, pr)
    elif act == "rename":
        v = app.input("new name", pr.name)
        if v and codeproj.slug(v) and codeproj.slug(v) != pr.name:
            pr = _rename(app, pr, v)
    elif act == "delete project":
        if _confirm(app, "delete %s?" % pr.name[:16], "Removes the project and stops its server."):
            r = runner.stop(pr)
            if not r.get("ok"):
                app.message("couldn't stop its server, so the project is kept:\n%s"
                            % (r.get("error") or "unknown error"), title="delete")
                return pr
            codeproj.delete(pr)
            return None
    return pr


def _rename(app, pr, new):
    """Rename = new folder and a new unit name: stop the old unit first, then
    rebuild and restart under the new name if it was running."""
    if os.path.exists(os.path.join(codeproj.ROOT, codeproj.slug(new))):
        app.message("%s already exists." % codeproj.slug(new), title="rename")
        return pr
    was_running = runner.running(pr)
    r = runner.stop(pr)
    if not r.get("ok"):
        app.message("couldn't stop its server, so it keeps its name:\n%s" % (r.get("error") or ""),
                    title="rename")
        return pr
    npr = codeproj.rename(pr, new)
    if npr is pr or not was_running:
        return npr
    app.busy("rebuilding...")
    b = codebuild.build(npr)
    s = runner.start(npr) if b["ok"] else {"ok": False, "error": b["error"]}
    if not s["ok"]:
        app.message("renamed, but couldn't restart it:\n%s" % s.get("error"), title="rename")
    return npr


def _pick_model(app):
    app.busy("models...")
    ms = ag.list_models()
    cur = ag.chosen_model()
    rows = [ag.short_model(k) + ("  <" if k == cur else "") for k in ms]
    if not rows:
        app.message("no models configured (~/.pi/agent/models.json).", title="model")
        return None
    i = app.menu(rows, "coding model", selected=ms.index(cur) if cur in ms else 0)
    return ms[i] if i is not None else None


def _screen_git(app, pr):
    if not codegit.configured():
        app.message("version control is off. set a remote to push your code:\n\n'code_remote' in "
                    "~/.config/cp0/settings (or CP0_CODE_REMOTE), e.g.\nssh://git@host:port/you/"
                    "cp0-code.git. then saving / running a project pushes it.", title="git")
        return
    while app.running:
        app.busy("checking git...")
        state = codegit.state()
        hist = codegit.history(n=12)
        top = ("sync now (local changes)" if state == "local"
               else "synced to git" if state == "synced" else state)
        i = app.menu([top] + ["%s  %s" % (h["date"], h["subject"][:30]) for h in hist], "git")
        if i == 0 and state == "local":
            app.busy("pushing...")
            codegit.sync(pr.name, "manual sync")
            continue
        return


APPS = os.path.expanduser("~/apps")          # the launcher's user apps (cp0-app-register only takes ~/apps/<slug>)
PROMOTE_MARK = "code_project"               # cp0app key: this launcher entry belongs to a code project


def _promote_slug(pr):
    """A cp0-app name for the project: lower-case letters, digits and '-'."""
    s = re.sub(r"[^a-z0-9-]+", "-", pr.name.replace("_", "-")).strip("-")[:31].rstrip("-")
    return s if s and s[0].isalnum() else ("p" + s)[:31]


def _is_gui(pr):
    """A python project that draws with the cp0 SDK runs as a screen app;
    anything else (a server, a script) runs in a terminal, showing its output."""
    if pr.language != "python":
        return False
    try:
        with open(pr.main_file(), encoding="utf-8", errors="replace") as f:
            return bool(re.search(r"^\s*(import cp0\b|from cp0 import)", f.read(), re.M))
    except OSError:
        return False


def promote_stub(pr, apps=APPS):
    """Write ~/apps/<slug>/ (cp0app + run) that launches the project in place.
    Returns (slug, error). Refuses a folder that isn't this project's stub."""
    slug = _promote_slug(pr)
    d = os.path.join(apps, slug)
    meta_path = os.path.join(d, "cp0app")
    home = os.path.expanduser("~")
    where = pr.path.replace(home, "$HOME", 1) if pr.path.startswith(home + os.sep) else pr.path
    if os.path.exists(d):
        try:
            with open(meta_path) as f:
                mine = any(ln.strip() == "%s=%s" % (PROMOTE_MARK, where) for ln in f)
        except OSError:
            mine = False
        if not mine:
            return slug, "%s already exists and isn't this project's launcher entry" % d
    os.makedirs(d, exist_ok=True)
    gui = _is_gui(pr)
    label = re.sub(r"[^A-Za-z0-9 ._+-]", " ", pr.name.replace("_", " ")).strip()[:24].strip() or slug
    with open(meta_path, "w") as f:
        f.write("name=%s\nlabel=%s\nkind=%s\nfolder=tools\nterminal=%s\n%s=%s\n" % (
            slug, label, "python" if gui else "terminal", "false" if gui else "true", PROMOTE_MARK, where))
    runp = os.path.join(d, "run")
    with open(runp, "w") as f:
        f.write('#!/bin/sh\n# launcher entry for the code project %s (made by the code app: promote)\n'
                'cd "%s" || exit 1\nexport PORT=%d BIND="%s"\nexec %s\n'
                % (pr.name, where, pr.port, codeproj.bind_address(), pr.run_cmd))
    os.chmod(runp, 0o755)
    # The project itself is versioned in the code root (codegit); keep its launcher
    # stub out of the app catalog clone, which cp0-app install would commit and push.
    exclude = os.path.join(apps, ".git", "info", "exclude")
    if os.path.isdir(os.path.dirname(os.path.dirname(exclude))):
        try:
            os.makedirs(os.path.dirname(exclude), exist_ok=True)
            line = "/%s/" % slug
            have = open(exclude).read().split("\n") if os.path.exists(exclude) else []
            if line not in have:
                with open(exclude, "a") as f:
                    f.write(("" if not have or have[-1] == "" else "\n") + line + "\n")
        except OSError:
            pass
    return slug, None


def _promote(app, pr):
    """Make the project launchable from the home screen: a small launcher app in
    ~/apps/<slug> runs it in place, and `cp0-app install` registers it (sudo
    helper, home folder). A ui-less server becomes a terminal entry that runs it."""
    if not _confirm(app, "promote %s?" % pr.name[:14],
                    "Add it to the home screen as an app. You can keep editing it here."):
        return
    slug = _promote_slug(pr)
    if runner.fake():
        app.message("preview: would add %s to the home screen (~/apps/%s)." % (pr.name, slug), title="promote")
        return
    slug, err = promote_stub(pr)
    if err:
        app.message("can't promote:\n%s" % err, title="promote")
        return
    import shutil
    import subprocess
    tool = shutil.which("cp0-app") or os.path.expanduser("~/.local/bin/cp0-app")
    if not os.path.exists(tool):
        app.message("prepared ~/apps/%s.\n\nrun `cp0-app install %s` to add it to the launcher."
                    % (slug, slug), title="promote")
        return
    app.busy("adding to the home screen...")
    try:
        r = subprocess.run([tool, "install", slug, "-m", "%s: launcher entry for a code project" % slug],
                           capture_output=True, text=True, timeout=60)
        ok, said = r.returncode == 0, (r.stderr or r.stdout).strip()
    except Exception as e:  # noqa: BLE001
        ok, said = False, str(e)
    app.message("added %s to the home screen (tools)." % pr.name if ok
                else "prepared ~/apps/%s, but cp0-app install said:\n%s" % (slug, said[:160]),
                title="promote")


def _confirm(app, title, body):
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("code", right="confirm")
            app.text(0, 34, title, size=15, bold=True, align="center", width=W)
            y = 60
            for ln in app.wrap(body, width=W - 24, size=12)[:5]:
                app.text(12, y, ln, size=12, color=cp0.MID)
                y += 16
            app.hint("y yes  n no")
            app.show()
            for k in app.keys(0.3):
                if k.name == "y" or k.ch == "y":
                    return True
                if k.name in ("n", "esc", "del") or k.ch == "n":
                    return False
    finally:
        app.esc_quits = old
    return False


def main():
    app = cp0.App("code", fps=10)
    try:
        screen_list(app)
    finally:
        pass


if __name__ == "__main__":
    main()
