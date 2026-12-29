"""codeproj: projects the agent writes, run on THIS device. UI-free.

The sibling of the flasher's projects.py, but the target is the Cardputer
itself, not an MCU: a project is a small program (a server, a script, something
that may grow into an app), in a language you pick.

    ~/code/<name>/
        project.json      {"language","entry","run","port","about"}
        <sources>         app.py | src/main.rs+Cargo.toml | main.cpp | ...
        .agent/           the pi-rust session, stage.json, snapshots/ (undo)
        build/            compiled binary + log (rust/c++ only)

Deliberately small and language-agnostic so it is easy to open-source.
"""
import hashlib
import json
import os
import re
import time

import cp0

ROOT = os.path.expanduser(os.environ.get("CP0_CODE_DIR", "~/code"))
DEFAULT_PORT = 8080


def fake():
    """Headless preview: never run real services or touch ~/code."""
    return bool(cp0.HEADLESS) and os.environ.get("CP0_REAL") != "1"


if fake() and "CP0_CODE_DIR" not in os.environ:
    ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "fake-code")


def bind_address():
    """Where a project's server listens: CODE_BIND (default 0.0.0.0, every
    interface; the host firewall decides who reaches it). runner passes it to
    the server as $BIND, which the starter templates read."""
    return (cp0.setting("CODE_BIND", "0.0.0.0") or "0.0.0.0").strip()

# language -> (entry file, run command, default port, source extensions, needs build)
LANGS = {
    "python": {"entry": "app.py", "run": "python3 app.py", "port": 8080,
               "ext": (".py",), "build": False},
    "rust": {"entry": "src/main.rs", "run": "./build/%(name)s", "port": 8080,
             "ext": (".rs", ".toml"), "build": True},
    "cpp": {"entry": "main.cpp", "run": "./build/%(name)s", "port": 8080,
            "ext": (".cpp", ".hpp", ".h", ".c"), "build": True},
}
ALL_EXT = tuple(sorted({e for v in LANGS.values() for e in v["ext"]}))

TEMPLATES = {
    "python": '''"""%(name)s: a small HTTP server on the Cardputer.

It listens on $BIND (the code app's CODE_BIND setting, default 0.0.0.0: every
interface; your host firewall decides who can reach it). Edit away, or ask the
agent to change it.
"""
import http.server, socketserver, os

PORT = int(os.environ.get("PORT", "%(port)d"))
BIND = os.environ.get("BIND", "0.0.0.0")


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"hello from %(name)s\\n")

    def log_message(self, *a):
        print(self.address_string(), self.command, self.path, flush=True)


with socketserver.TCPServer((BIND, PORT), Handler) as s:
    print("%(name)s listening on", BIND, PORT, flush=True)
    s.serve_forever()
''',
    "rust": '''// %(name)s: a tiny TCP/HTTP server. Build on the compile host, run here.
// Listens on $BIND (CODE_BIND, default 0.0.0.0: every interface; the host firewall decides).
use std::io::Write;
use std::net::TcpListener;

fn main() {
    let port = std::env::var("PORT").unwrap_or("%(port)d".into());
    let bind = std::env::var("BIND").unwrap_or("0.0.0.0".into());
    let l = TcpListener::bind(format!("{}:{}", bind, port)).unwrap();
    println!("%(name)s listening on {}:{}", bind, port);
    let body = "hello from %(name)s\\n";
    let resp = format!("HTTP/1.1 200 OK\\r\\nContent-Length: {}\\r\\nConnection: close\\r\\n\\r\\n{}", body.len(), body);
    for s in l.incoming() {
        if let Ok(mut s) = s {
            let _ = s.write_all(resp.as_bytes());
        }
    }
}
''',
    "cpp": '''// %(name)s: a tiny HTTP server. Built on the device (g++) or a compile host; runs here.
// Listens on $BIND (CODE_BIND, default 0.0.0.0: every interface; the host firewall decides).
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <unistd.h>
#include <arpa/inet.h>
#include <netinet/in.h>

int main() {
    const char* p = getenv("PORT");
    int port = p ? atoi(p) : %(port)d;
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    int one = 1; setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    sockaddr_in a; memset(&a, 0, sizeof(a));
    const char* b = getenv("BIND");
    a.sin_family = AF_INET; a.sin_addr.s_addr = INADDR_ANY; a.sin_port = htons(port);
    if (b && *b && inet_pton(AF_INET, b, &a.sin_addr) != 1) { fprintf(stderr, "bad BIND %%s\\n", b); return 1; }
    if (bind(fd, (sockaddr*)&a, sizeof(a)) < 0) { perror("bind"); return 1; }
    listen(fd, 16);
    printf("%(name)s listening on %%d\\n", port); fflush(stdout);
    const char* body = "hello from %(name)s\\n";
    char resp[512];
    for (;;) {
        int c = accept(fd, 0, 0);
        if (c < 0) continue;
        int n = snprintf(resp, sizeof(resp),
            "HTTP/1.1 200 OK\\r\\nContent-Length: %%zu\\r\\nConnection: close\\r\\n\\r\\n%%s",
            strlen(body), body);
        (void)!write(c, resp, n);
        close(c);
    }
}
''',
}
CARGO = '''[package]
name = "%(name)s"
version = "0.1.0"
edition = "2021"

[[bin]]
name = "%(name)s"
path = "src/main.rs"
'''


def slug(name):
    s = re.sub(r"[^a-z0-9_]+", "_", (name or "").strip().lower()).strip("_")
    if s and s[0].isdigit():
        s = "p_" + s
    return s[:40]


class Project:
    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        self.meta = {"language": "python", "entry": "app.py", "run": "python3 app.py",
                     "port": 8080, "about": ""}
        try:
            with open(os.path.join(path, "project.json")) as f:
                self.meta.update(json.load(f))
        except (OSError, ValueError):
            pass

    # --- metadata
    @property
    def language(self):
        return self.meta.get("language") or "python"

    @property
    def port(self):
        """The port from project.json; a value that isn't a port falls back to
        the default so one bad file can't break the project list."""
        try:
            p = int(self.meta.get("port") or DEFAULT_PORT)
        except (TypeError, ValueError):
            return DEFAULT_PORT
        return p if 0 < p < 65536 else DEFAULT_PORT

    @property
    def run_cmd(self):
        return self.meta.get("run") or LANGS.get(self.language, {}).get("run", "")

    @property
    def about(self):
        return self.meta.get("about") or ""

    @property
    def needs_build(self):
        return LANGS.get(self.language, {}).get("build", False)

    def save(self):
        with open(os.path.join(self.path, "project.json"), "w") as f:
            json.dump(self.meta, f, indent=2)

    def set(self, **kw):
        self.meta.update(kw)
        self.save()

    # --- files
    def files(self):
        """{relpath: text} of the sources (top level + src/)."""
        ext = LANGS.get(self.language, {}).get("ext", ALL_EXT)
        out = {}
        for sub in ("", "src"):
            d = os.path.join(self.path, sub)
            if not os.path.isdir(d):
                continue
            for n in sorted(os.listdir(d)):
                p = os.path.join(d, n)
                if os.path.isfile(p) and n.endswith(ext):
                    with open(p, encoding="utf-8", errors="replace") as f:
                        out[os.path.join(sub, n) if sub else n] = f.read()
        return out

    def main_file(self):
        p = os.path.join(self.path, self.meta.get("entry") or "app.py")
        if os.path.exists(p):
            return p
        fs = sorted(self.files())
        return os.path.join(self.path, fs[0]) if fs else p

    # --- undo: a snapshot of the sources before each agent turn
    def _snapdir(self):
        return os.path.join(self.path, ".agent", "snapshots")

    def snapshot(self, label=""):
        d = self._snapdir()
        os.makedirs(d, exist_ok=True)
        snap = {"label": label, "time": time.time(), "files": self.files(), "meta": dict(self.meta)}
        last = self.snapshots()
        if last and last[-1][1].get("files") == snap["files"] and last[-1][1].get("meta") == self.meta:
            return
        with open(os.path.join(d, "%d.json" % int(time.time() * 1000)), "w") as f:
            json.dump(snap, f)
        for old, _ in last[:-19]:
            os.remove(old)

    def snapshots(self):
        d = self._snapdir()
        out = []
        if os.path.isdir(d):
            for n in sorted(os.listdir(d), key=lambda n: int(n.split(".")[0]) if n[0].isdigit() else 0):
                try:
                    with open(os.path.join(d, n)) as f:
                        out.append((os.path.join(d, n), json.load(f)))
                except (OSError, ValueError):
                    pass
        return out

    def undo(self):
        snaps = self.snapshots()
        cur = self.files()
        while snaps and snaps[-1][1].get("files") == cur and snaps[-1][1].get("meta", self.meta) == self.meta:
            os.remove(snaps.pop()[0])
        if not snaps:
            return None
        path, snap = snaps[-1]
        for rel in cur:
            if rel not in snap["files"]:
                os.remove(os.path.join(self.path, rel))
        for rel, text in snap["files"].items():
            fp = os.path.join(self.path, rel)
            os.makedirs(os.path.dirname(fp) or self.path, exist_ok=True)
            with open(fp, "w") as f:
                f.write(text)
        self.meta = dict(self.meta, **snap.get("meta", {}))
        self.save()
        os.remove(path)
        return snap.get("label") or "last change"

    # --- live stage (written by cp0-code while the agent works)
    def set_stage(self, text):
        d = os.path.join(self.path, ".agent")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "stage.json"), "w") as f:
            json.dump({"stage": text, "time": time.time()}, f)

    def stage(self):
        try:
            with open(os.path.join(self.path, ".agent", "stage.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def src_sha(self):
        h = hashlib.sha256(self.language.encode())
        for k, v in sorted(self.files().items()):
            h.update(k.encode() + b"\0" + v.encode() + b"\0")
        return h.hexdigest()[:16]

    def unit(self):
        """The systemd --user unit name for this project's server."""
        return "cp0code-" + self.name


def list_projects():
    out = []
    if os.path.isdir(ROOT):
        for n in sorted(os.listdir(ROOT)):
            p = os.path.join(ROOT, n)
            if os.path.isdir(p) and not n.startswith(".") and os.path.exists(os.path.join(p, "project.json")):
                out.append(Project(p))
    out.sort(key=lambda pr: -os.path.getmtime(pr.path))
    if not out and fake():
        out = [new_project("hello_server", "python"), new_project("sensor_feed", "python")]
    return out


def get(name_or_path):
    p = name_or_path if os.path.isabs(name_or_path) else os.path.join(ROOT, name_or_path)
    return Project(p) if os.path.isdir(p) else None


def free_name(name):
    """slug(name), or name_2, name_3... when that folder is already taken."""
    base = slug(name) or "project"
    s, n = base, 2
    while os.path.exists(os.path.join(ROOT, s)):
        s, n = "%s_%d" % (base[:36], n), n + 1
    return s


def new_project(name, language="python", port=DEFAULT_PORT):
    """Create a project. A name that's already taken gets a free variant
    (name_2...) instead of rewriting the other project; check .name."""
    s = free_name(name)
    language = language if language in LANGS else "python"
    path = os.path.join(ROOT, s)
    os.makedirs(path, exist_ok=True)
    spec = LANGS[language]
    sub = {"name": s, "port": port}
    entry = os.path.join(path, spec["entry"])
    os.makedirs(os.path.dirname(entry) or path, exist_ok=True)
    if not os.path.exists(entry):
        with open(entry, "w") as f:
            f.write(TEMPLATES[language] % sub)
    if language == "rust" and not os.path.exists(os.path.join(path, "Cargo.toml")):
        with open(os.path.join(path, "Cargo.toml"), "w") as f:
            f.write(CARGO % sub)
    pr = Project(path)
    pr.set(language=language, entry=spec["entry"], run=spec["run"] % sub, port=port)
    return pr


STOP = {"a", "an", "the", "make", "it", "to", "and", "that", "when", "with", "on", "of",
        "so", "my", "me", "i", "want", "should", "can", "you", "please", "server", "for"}


def auto_name(text):
    words = [w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in STOP][:4]
    return free_name("_".join(words))


def rename(pr, new):
    """Move the project to a new name. The caller stops its server first (the
    unit is named after the project). Generated native run commands and the
    Cargo bin name follow the new name; the next run rebuilds build/<new>."""
    s = slug(new)
    if not s or s == pr.name or os.path.exists(os.path.join(ROOT, s)):
        return pr
    old = pr.name
    os.rename(pr.path, os.path.join(ROOT, s))
    npr = Project(os.path.join(ROOT, s))
    spec = LANGS.get(npr.language, {})
    if npr.meta.get("run") == spec.get("run", "") % {"name": old}:
        npr.set(run=spec["run"] % {"name": s})
    cargo = os.path.join(npr.path, "Cargo.toml")
    if npr.language == "rust" and os.path.exists(cargo):
        with open(cargo) as f:
            text = f.read()
        new_text = text.replace('name = "%s"' % old, 'name = "%s"' % s)
        if new_text != text:
            with open(cargo, "w") as f:
                f.write(new_text)
    return npr


def delete(pr):
    import shutil
    shutil.rmtree(pr.path, ignore_errors=True)
