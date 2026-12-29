"""cp0git: a tiny git helper shared by the apps that version their work to a
remote -- the firmware flasher, the on-device servers, the agent's own prompt.

No host is hard-coded: the caller passes the remote (or it is already set on the
repo), so this stays generic enough to open-source. Every call is a thin wrapper
over `git` with a timeout; only push touches the network.
"""
import os
import subprocess


def run(repo, *args, timeout=60):
    """(returncode, combined stdout+stderr) for `git -C repo <args>`."""
    try:
        r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def is_repo(repo):
    """True only when `repo` is itself the top of a work tree. A folder that merely sits
    inside some other repo (say ~/apps) is not: init() must not reconfigure the parent."""
    code, top = run(repo, "rev-parse", "--show-toplevel")
    return code == 0 and os.path.realpath(top) == os.path.realpath(repo)


def has_remote(repo, name="origin"):
    return run(repo, "remote", "get-url", name)[0] == 0


def init(repo, remote=None, branch="main", gitignore=None, ssh_key=None):
    """Make `repo` a git repo (idempotent): set origin to `remote` if given,
    write a .gitignore if provided and absent, ensure an identity and a first
    commit so the branch exists. `ssh_key` (a private key path) pins this repo's
    transport to that key via core.sshCommand -- for hosts that use a per-repo
    deploy key; leave it None to use the default ssh setup."""
    os.makedirs(repo, exist_ok=True)
    if not is_repo(repo):
        run(repo, "init", "-b", branch)
    if ssh_key:
        key = os.path.expanduser(ssh_key)
        run(repo, "config", "core.sshCommand",
            "ssh -i %s -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new" % key)
    if gitignore and not os.path.exists(os.path.join(repo, ".gitignore")):
        with open(os.path.join(repo, ".gitignore"), "w", encoding="utf-8") as f:
            f.write(gitignore if gitignore.endswith("\n") else gitignore + "\n")
    if remote:
        run(repo, "remote", "set-url", "origin", remote) if has_remote(repo) \
            else run(repo, "remote", "add", "origin", remote)
    if run(repo, "config", "user.email")[0] != 0:          # a generic identity, never a real person
        run(repo, "config", "user.email", "cardputer@local")
        run(repo, "config", "user.name", "cardputer")
    if run(repo, "rev-parse", "HEAD")[0] != 0:            # an empty first commit: files get
        run(repo, "commit", "--allow-empty", "-m", "init")  # committed on purpose, later


def dirty(repo):
    return bool(run(repo, "status", "--porcelain")[1])


def ahead(repo):
    """Commits not yet pushed to the upstream, or None if there is no upstream."""
    code, out = run(repo, "rev-list", "--count", "@{u}..HEAD")
    return int(out) if code == 0 and out.isdigit() else None


def commit_push(repo, paths=None, message="update", push=True):
    """Stage `paths` (or everything), commit if anything changed, and push when
    asked and a remote exists. Returns {state, detail} where state is one of
    pushed | committed | clean | error."""
    code, out = run(repo, "add", "--", *paths) if paths else run(repo, "add", "-A")
    if code != 0:
        return {"state": "error", "detail": (out.splitlines()[-1] if out else "git add failed")}
    # With paths, commit only those: anything else already staged stays staged, uncommitted.
    code, out = run(repo, "commit", "-m", message, *(["--", *paths] if paths else []))
    committed = code == 0
    if not committed and "nothing to commit" not in out:
        return {"state": "error", "detail": (out.splitlines()[-1] if out else "commit failed")}
    if not (push and has_remote(repo)):
        return {"state": "committed" if committed else "clean", "detail": ""}
    if not committed and ahead(repo) == 0:          # nothing new and already pushed
        return {"state": "clean", "detail": ""}
    code, out = run(repo, "push", "-u", "origin", "HEAD")
    if code == 0:
        return {"state": "pushed", "detail": ""}
    return {"state": "committed", "detail": "push failed (will retry): "
            + (out.splitlines()[-1] if out else "")}


def log(repo, path=None, n=10):
    """Recent commits as [{hash, date, subject}], newest first."""
    args = ["log", "--format=%h\t%cd\t%s", "--date=short", "-n", str(n)]
    if path:
        args += ["--", path]
    code, out = run(repo, *args)
    rows = []
    if code == 0:
        for ln in out.splitlines():
            parts = ln.split("\t", 2)
            if len(parts) == 3:
                rows.append({"hash": parts[0], "date": parts[1], "subject": parts[2]})
    return rows
