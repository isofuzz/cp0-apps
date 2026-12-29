"""Read the Obsidian vault from the device, without keeping any of it.

The vault answers on `cardputer-read`, an ssh forced command that can only
list, read and search (server side: docs/notes-server.md).
The key that reaches it is the device's own ~/.ssh/cardputer-read (from the
device's mesh IP only). Nothing fetched is written anywhere: replies live in
this process's memory while they are on screen.

The launcher runs the notes app in a sandbox that hides ~/.ssh, so there the
app asks the broker, cp0-vault-read (a systemd user socket at
~/.local/lib/cp0-vault-read/sock, a folder sandboxed apps can't change), which
holds the key and answers only the notes app and programs that could read the
key anyway. From a shell the key is used directly.

Settings (env CP0_NAME or NAME=value in ~/.config/cp0/settings):
  NOTES_READ_HOST   user@host of your notes server (unset: reading is off)
  NOTES_READ_KEY    default ~/.ssh/cardputer-read
Headless runs (CP0_HEADLESS=1) use a small made-up vault unless NOTES_READ_REAL=1.
"""
import json
import os
import socket
import subprocess
import time

HOME = os.path.expanduser("~")
SOCK = os.path.join(HOME, ".local/lib/cp0-vault-read/sock")
VERBS = ("list", "read", "search", "recent", "find", "ping")
MAX_REPLY = 4 << 20


class VaultError(Exception):
    """kind: offline (no route, timed out), refused (the vault said no), setup, error."""

    def __init__(self, kind, msg=""):
        super().__init__(msg or kind)
        self.kind, self.msg = kind, msg or kind


def setting(name, default=""):
    """A cp0 setting (env CP0_NAME, ~/.config/cp0/settings, settings.d/); see cp0conf."""
    try:
        import cp0conf
    except ImportError:                     # SDK not installed: env only
        return os.environ.get("CP0_" + name) or default
    return cp0conf.setting(name, default)

def key_path():
    return os.path.expanduser(setting("NOTES_READ_KEY", "~/.ssh/cardputer-read"))


def _check(verb, arg):
    if verb not in VERBS:
        raise VaultError("error", "unknown request")
    if any(c in arg for c in "\n\r\x00") or len(arg) > 400:
        raise VaultError("error", "bad request")


def _reply(raw):
    try:
        out = json.loads(raw)
    except ValueError:
        raise VaultError("error", "bad reply from the vault")
    if isinstance(out, dict) and "error" in out:
        raise VaultError(out.get("kind", "refused"), str(out["error"]))
    return out


def ssh_call(verb, arg="", timeout=40):
    """Ask the vault over ssh with the read key. Returns the reply's bytes."""
    _check(verb, arg)
    key = key_path()
    if not os.path.exists(key):
        raise VaultError("setup", "no read key on this device")
    host = setting("NOTES_READ_HOST")
    if not host:
        raise VaultError("setup", "no notes server (set NOTES_READ_HOST)")
    cmd = verb + (" " + arg if arg else "")
    args = ["ssh", "-i", key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2",
            "-o", "StrictHostKeyChecking=accept-new", "-T", host, cmd]
    try:
        r = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise VaultError("offline", "timed out")
    if r.returncode == 255:
        raise VaultError("offline", "no route to the vault")
    if r.returncode == 1 and r.stdout.strip().startswith(b"{"):
        return r.stdout                                  # {"error": ...}: the vault refused
    if r.returncode != 0:
        tail = (r.stderr.decode(errors="replace").strip().splitlines() or ["vault error"])[-1]
        raise VaultError("error", tail[:100])
    return r.stdout[:MAX_REPLY]


def sock_call(verb, arg="", timeout=45):
    """Ask the broker (for the sandboxed app). Returns the reply's bytes."""
    _check(verb, arg)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        try:
            s.connect(SOCK)
        except OSError:
            raise VaultError("setup", "the reader's helper isn't running")
        s.sendall((json.dumps({"verb": verb, "arg": arg}) + "\n").encode())
        s.shutdown(socket.SHUT_WR)
        buf = b""
        while len(buf) <= MAX_REPLY:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        return buf
    except socket.timeout:
        raise VaultError("offline", "timed out")
    except OSError as e:
        raise VaultError("error", "the reader's helper hung up (%s)" % (e.strerror or e))
    finally:
        s.close()


class Vault:
    """list / read / search / recent / find, each a dict straight from the vault."""

    def __init__(self):
        self._list = {}                       # folder -> (time, reply): quick back-and-forth

    def call(self, verb, arg=""):
        try:
            readable = os.access(key_path(), os.R_OK)
        except OSError:
            readable = False
        raw = ssh_call(verb, arg) if readable else sock_call(verb, arg)
        return _reply(raw)

    def list(self, folder="", fresh=False):
        hit = self._list.get(folder)
        if hit and not fresh and time.time() - hit[0] < 60:
            return hit[1]
        out = self.call("list", folder)
        self._list[folder] = (time.time(), out)
        return out

    def read(self, path):
        return self.call("read", path)

    def search(self, q):
        return self.call("search", q)

    def recent(self):
        return self.call("recent")

    def find(self, name):
        return self.call("find", name).get("paths", [])


# ---------------------------------------------------------------- a made-up vault, for headless runs
FAKE_NOTES = {
    "Welcome.md": "# Welcome\nThis is a **made-up** vault for screenshots. See [[Antennas]] and "
                  "[[Research/Radio/LoRa basics|LoRa]].\n",
    "Research/Antennas.md":
        "---\ncreated: 2026-11-02T10:00\ntags: [radio, antennas]\n---\n# Antennas\n\nA quarter-wave "
        "whip for **433 MHz** is about *17 cm* long. The ground plane matters as much as the whip.\n\n"
        "## Types\n- dipole: two quarter-wave arms\n- monopole over a ground plane\n  - whip\n  - rubber duck\n"
        "- [ ] try a coil-loaded whip\n- [x] cut the 868 MHz one\n\n> [!tip] Rule of thumb\n> Shorter "
        "than a quarter wave means a lower gain and a narrower band.\n\n```\nlength_cm = 7500 / f_MHz\n```\n\n"
        "| band | quarter wave |\n|---|---|\n| 433 | 17.3 cm |\n| 868 | 8.6 cm |\n\n"
        "See also [[SDR]] and [the ARRL page](https://www.arrl.org). Inline `code` and ==a highlight==.\n\n---\n"
        "1. measure\n2. cut long\n3. trim\n",
    "Research/Radio/LoRa basics.md":
        "# LoRa basics\nChirp spread spectrum trades speed for range. Spreading factor SF7 to SF12: each "
        "step doubles the time on air.\n\nBack to [[Antennas]].\n",
    "Research/Radio/SDR.md": "# SDR\nThe RTL-SDR Blog V4 tunes 24 MHz to 1.7 GHz.\n",
    "Research/Reading list.md": "# Reading list\n- Practical antenna handbook\n- The ARRL handbook\n",
    "Ideas/Pocket weather station.md": "# Pocket weather station\nA BME688 on the grove port.\n",
}
FAKE_FOLDERS = ["Ideas", "Research", "Research/Radio", "Projects"]
FAKE_T0 = int(time.time()) - 5400           # notes "changed" an hour and a half ago, a day before, ...


class FakeVault(Vault):
    def __init__(self, offline=False):
        super().__init__()
        self.offline = offline

    def call(self, verb, arg=""):
        time.sleep(0.05)
        if self.offline:
            raise VaultError("offline", "no route to the vault")
        notes = FAKE_NOTES
        mt = {p: FAKE_T0 - 86400 * i for i, p in enumerate(sorted(notes))}
        if verb == "list":
            base = arg.strip("/")
            pre = base + "/" if base else ""
            if base and base not in FAKE_FOLDERS:
                raise VaultError("refused", "not found")
            subs = sorted({p[len(pre):].split("/")[0] for p in list(notes) + FAKE_FOLDERS
                           if p.startswith(pre) and "/" in p[len(pre):]} |
                          {f[len(pre):] for f in FAKE_FOLDERS if f.startswith(pre) and "/" not in f[len(pre):]})
            folders = [{"name": s, "n": sum(1 for p in list(notes) + FAKE_FOLDERS
                                            if p.startswith(pre + s + "/") and "/" not in p[len(pre + s) + 1:]),
                        "mtime": FAKE_T0} for s in subs if s]
            files = [{"name": p[len(pre):], "size": len(notes[p]), "mtime": mt[p]}
                     for p in sorted(notes) if p.startswith(pre) and "/" not in p[len(pre):]]
            return {"path": base, "folders": folders, "notes": files}
        if verb == "read":
            if arg not in notes:
                raise VaultError("refused", "not found")
            return {"path": arg, "size": len(notes[arg]), "mtime": mt[arg], "text": notes[arg], "truncated": False}
        if verb == "search":
            ws = arg.casefold().split()
            hits = []
            for p, t in notes.items():
                if all(w in (p + " " + t).casefold() for w in ws):
                    line = next((ln for ln in t.splitlines() if ws[0] in ln.casefold()), "")
                    hits.append({"path": p, "name_hit": all(w in p.casefold() for w in ws), "line": line,
                                 "mtime": mt[p]})
            hits.sort(key=lambda h: (not h["name_hit"], -h["mtime"]))
            return {"hits": hits, "more": False, "partial": False}
        if verb == "recent":
            return {"notes": [{"path": p, "size": len(notes[p]), "mtime": mt[p]}
                              for p in sorted(notes, key=lambda p: -mt[p])]}
        if verb == "find":
            w = arg.casefold().removesuffix(".md")
            return {"paths": [p for p in notes if p.casefold()[:-3] == w or p.casefold()[:-3].endswith("/" + w)]}
        return {}


def open_vault():
    """The real vault, or the made-up one in headless runs (NOTES_READ_FAKE=offline: unreachable)."""
    fake = os.environ.get("NOTES_READ_FAKE", "")
    if fake or (os.environ.get("CP0_HEADLESS") == "1" and os.environ.get("NOTES_READ_REAL") != "1"):
        return FakeVault(offline=fake == "offline")
    return Vault()
