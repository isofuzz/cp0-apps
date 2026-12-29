"""codegit: version the code projects to a git remote (shares cp0git with the
flasher's fwgit). ~/code is one repo, committed and pushed when you save/run a
project or on an explicit sync. The remote is configured, never hard-coded, so
this is open-source-clean: set `code_remote` / `CP0_CODE_REMOTE`, and
`code_ssh_key` / `CP0_CODE_SSH_KEY` for a per-repo deploy key. With none set,
the app just works without version control. FAKE/headless previews (sample
projects, codeproj.fake()) never touch git. UI-free.
"""
import os

import cp0
import cp0git
import codeproj

ROOT = codeproj.ROOT                     # the same project root codeproj uses (sample dir in FAKE)
GITIGNORE = ("# build outputs (regenerable from source)\n"
             "target/\nbuild/\n*.o\n*.rlib\n__pycache__/\n.agent/\n")


def remote():
    return os.environ.get("CP0_CODE_REMOTE") or cp0.setting("code_remote") or ""


def ssh_key():
    return os.environ.get("CP0_CODE_SSH_KEY") or cp0.setting("code_ssh_key") or None


def configured():
    return bool(remote()) and not codeproj.fake()


def ensure():
    if not configured():
        return False
    cp0git.init(ROOT, remote=remote(), gitignore=GITIGNORE, ssh_key=ssh_key())
    return True


def sync(subpath="", label="update"):
    if not configured():
        return {"state": "off", "detail": ""}
    if not cp0git.is_repo(ROOT):
        ensure()
    return cp0git.commit_push(ROOT, paths=[subpath] if subpath else None, message=label)


def state():
    if not configured() or not cp0git.is_repo(ROOT):
        return "off"
    if cp0git.dirty(ROOT):
        return "local"
    return "synced" if cp0git.ahead(ROOT) == 0 else "local"


def history(subpath="", n=10):
    return cp0git.log(ROOT, path=subpath or None, n=n) if configured() and cp0git.is_repo(ROOT) else []
