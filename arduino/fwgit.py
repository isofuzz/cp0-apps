"""fwgit: version the flasher's firmware projects to a git remote.

~/firmware is one git repo; a successful flash (or an explicit "sync") commits
and pushes it. The remote is configured, never hard-coded, so this is safe to
open-source: set `CP0_FIRMWARE_REMOTE`, or the `firmware_remote` cp0 setting
(e.g. ssh://git@host:port/you/cp0-firmware.git). With nothing set, the flasher
just works without version control. UI-free; FAKE-safe (previews never touch it).
"""
import os

import boards
import cp0
import cp0git

ROOT = os.path.expanduser(os.environ.get("CP0_FIRMWARE_DIR", "~/firmware"))
GITIGNORE = ("# build outputs (regenerable from source)\n"
             "build/\n.build/\n*.o\n*.elf\n*.map\n*.d\n__pycache__/\n"
             ".staged/\n")        # pocket-flasher staging cache (binaries, regenerable)


def remote():
    return os.environ.get("CP0_FIRMWARE_REMOTE") or cp0.setting("firmware_remote") or ""


def ssh_key():
    """Optional private-key path for hosts that use a per-repo deploy key."""
    return os.environ.get("CP0_FIRMWARE_SSH_KEY") or cp0.setting("firmware_ssh_key") or None


def configured():
    """Version control is on: a remote is set and this isn't a FAKE preview
    (previews must never commit or push the real ~/firmware)."""
    return bool(remote()) and not boards.fake()


def ensure():
    """Make ~/firmware a git repo wired to the remote (idempotent). No-op with
    no remote configured. Returns True when version control is on."""
    if not configured():
        return False
    cp0git.init(ROOT, remote=remote(), gitignore=GITIGNORE, ssh_key=ssh_key())
    return True


def sync(subpath="", label="update"):
    """Commit and push the firmware repo (subpath limits it to one project).
    Returns cp0git.commit_push's dict, or {state:'off'} when unconfigured."""
    if not configured():
        return {"state": "off", "detail": ""}
    if not cp0git.is_repo(ROOT):
        ensure()
    return cp0git.commit_push(ROOT, paths=[subpath] if subpath else None, message=label)


def state():
    """One word for the UI: off | synced | local (uncommitted or unpushed)."""
    if not configured() or not cp0git.is_repo(ROOT):
        return "off"
    if cp0git.dirty(ROOT):
        return "local"
    return "synced" if cp0git.ahead(ROOT) == 0 else "local"   # None (no upstream yet) counts as local


def history(subpath="", n=10):
    if boards.fake():
        return []
    return cp0git.log(ROOT, path=subpath or None, n=n) if cp0git.is_repo(ROOT) else []
