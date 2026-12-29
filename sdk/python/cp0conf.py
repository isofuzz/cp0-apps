"""cp0conf: where apps get their settings and secrets. No dependencies, any OS.

Each app declares what it reads in `<app>/settings.toml` (shared keys live in
`sdk/settings.toml`). Values never go in the repo; they come from, first hit wins:

  setting(NAME)
    1. the environment, as CP0_NAME            (tests, one-off runs)
    2. ~/.config/cp0/settings                  (your file: NAME=value lines)
    3. ~/.config/cp0/settings.d/*.conf         (layers, in name order: a private
                                                profile repo drops its file here)
  secret(NAME)
    1. ~/.config/cp0/secrets                   (NAME=value, mode 600; `cp0-secret set`)
    2. ~/.config/cp0/tokens/NAME               (one file per token)
    3. ~/.config/homelab/NAME                  (older installs)

An empty value counts as unset. Python apps use cp0.setting / cp0.secret (same
functions); shell and C apps can run `python3 -m cp0conf get NAME`.
"""
import glob
import os
import sys
import tempfile

try:
    import fcntl
except ImportError:                     # Windows: no lock, last writer wins
    fcntl = None

CONF = os.path.expanduser(os.environ.get("CP0_CONF_DIR", "~/.config/cp0"))
SETTINGS = os.path.join(CONF, "settings")
SECRETS = os.path.join(CONF, "secrets")
TOKENS = os.path.join(CONF, "tokens")
LEGACY_TOKENS = os.path.expanduser("~/.config/homelab")


def _read(path):
    """NAME=value lines of one file as a dict ('#' comments, blank lines skipped)."""
    out = {}
    try:
        # errors="replace": one bad byte must not stop every app from starting
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1].strip()
                if k and v and k not in out:
                    out[k] = v
    except OSError:
        pass
    return out


def setting_files():
    """The settings files in lookup order (existing or not)."""
    return [SETTINGS] + sorted(glob.glob(os.path.join(CONF, "settings.d", "*.conf")))


def lookup(name):
    """(value, where) for a setting, or (None, None) when unset."""
    env = os.environ.get("CP0_" + name)
    if env:
        return env, "env CP0_" + name
    for path in setting_files():
        v = _read(path).get(name)
        if v:
            return v, path
    return None, None


def setting(name, default=None):
    """A plain, non-secret setting such as a server URL; default when unset."""
    v, _ = lookup(name)
    return default if v is None else v


def secret_where(name):
    """Where a secret is stored, or None. Never returns the value."""
    if _read(SECRETS).get(name):
        return SECRETS
    for d in (TOKENS, LEGACY_TOKENS):
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            return p
    return None


def secret(name, default=None):
    """A token or password. Apps use it and never print or log it."""
    v = _read(SECRETS).get(name)
    if v:
        return v
    p = secret_where(name)
    if p and p != SECRETS:
        try:
            with open(p) as f:
                v = f.read().strip()
            if v:
                return v
        except OSError:
            pass
    return default


def secret_file(name):
    """Path of the per-token file for apps that want a file: the existing one,
    else ~/.config/cp0/tokens/NAME (where a new token should be written)."""
    for d in (TOKENS, LEGACY_TOKENS):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    return os.path.join(TOKENS, name)


def set_setting(name, value, path=SETTINGS):
    """Write NAME=value into your settings file, replacing an existing line
    (commented-out example lines like '#NAME=' are replaced too). value None removes it.
    Safe against two writers at once: the read-modify-write holds a lock, and the new
    file lands with an atomic rename."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path + ".lock", "a") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        lines = []
        try:
            with open(path, encoding="utf-8", errors="surrogateescape") as f:
                lines = f.read().splitlines()
        except OSError:
            pass

        def key(line, commented):
            s = line.strip()
            if s.startswith("#") != commented or "=" not in s:
                return None
            return s.lstrip("#").partition("=")[0].strip()

        out = [l for l in lines if key(l, False) != name]          # drop active lines
        if value is not None:
            new = "%s=%s" % (name, value)
            at = next((i for i, l in enumerate(out) if key(l, True) == name), None)
            if at is None:
                out.append(new)
            else:
                out.insert(at + 1, new)                             # right under its '#NAME=' example
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".settings.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
                f.write("\n".join(out) + "\n")
            if os.path.exists(path):
                os.chmod(tmp, os.stat(path).st_mode & 0o777)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise


def _main(argv):
    if len(argv) == 2 and argv[0] == "get":
        v = setting(argv[1])
        if v is None:
            return 1
        print(v)
        return 0
    if len(argv) == 2 and argv[0] == "where":
        v, where = lookup(argv[1])
        print(where or "unset")
        return 0 if where else 1
    print("usage: python3 -m cp0conf get|where NAME   (secrets: use cp0-secret)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
