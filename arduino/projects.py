"""projects: sketches under ~/firmware, built remotely, flashed locally. UI-free.

    ~/firmware/<name>/
        <name>.ino  (+ .h/.cpp/.c, src/)   the sketch
        project.json                       {"fqbn", "libraries", "baud", "builder", "about"}
        build/<artifact> build/log.txt build/build.json
        .agent/                            the project's pi-rust session, stage.json
                                           (what cp0-fw is doing), snapshots/ (undo)

Loose .bin/.uf2/.hex files directly in ~/firmware can be flashed as-is.
"""
import hashlib
import json
import os
import re
import time

import boards
import builder

ROOT = os.path.expanduser(os.environ.get("CP0_FIRMWARE_DIR", "~/firmware"))
if boards.fake() and "CP0_FIRMWARE_DIR" not in os.environ:   # previews never touch ~/firmware
    ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "fake-firmware")
SRC_EXT = (".ino", ".h", ".hpp", ".c", ".cpp", ".S")
ART_EXT = (".bin", ".uf2", ".hex")

TEMPLATE = """// %(name)s: blink + hello on serial. Edit away (or ask the agent).
void setup() {
  Serial.begin(%(baud)d);
  pinMode(LED_BUILTIN, OUTPUT);
}

void loop() {
  digitalWrite(LED_BUILTIN, HIGH);
  delay(250);
  digitalWrite(LED_BUILTIN, LOW);
  delay(750);
  Serial.println("hello from %(name)s");
}
"""


def slug(name):
    s = re.sub(r"[^a-z0-9_]+", "_", name.strip().lower()).strip("_")
    if s and s[0].isdigit():
        s = "p_" + s
    return s[:40]


DEFAULT_META = {"fqbn": "", "libraries": [], "baud": 115200, "builder": None, "about": ""}


class Project:
    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        self.meta = dict(DEFAULT_META)
        try:
            with open(os.path.join(path, "project.json")) as f:
                self.meta.update(json.load(f))
        except (OSError, ValueError):
            pass

    # --- metadata
    @property
    def fqbn(self):
        return self.meta.get("fqbn") or ""

    @property
    def family(self):
        return boards.family_of_fqbn(self.fqbn)

    @property
    def baud(self):
        return int(self.meta.get("baud") or 115200)

    def save(self):
        with open(os.path.join(self.path, "project.json"), "w") as f:
            json.dump(self.meta, f, indent=2)

    def set(self, **kw):
        self.meta.update(kw)
        self.save()

    # --- files
    def files(self):
        """{relpath: text} of the sketch sources (top level + src/)."""
        out = {}
        for sub in ("", "src"):
            d = os.path.join(self.path, sub)
            if not os.path.isdir(d):
                continue
            for n in sorted(os.listdir(d)):
                p = os.path.join(d, n)
                if os.path.isfile(p) and n.endswith(SRC_EXT):
                    with open(p, encoding="utf-8", errors="replace") as f:
                        out[os.path.join(sub, n) if sub else n] = f.read()
        return out

    def main_file(self):
        p = os.path.join(self.path, self.name + ".ino")
        if os.path.exists(p):
            return p
        inos = [n for n in os.listdir(self.path) if n.endswith(".ino")]
        return os.path.join(self.path, inos[0]) if inos else p

    @property
    def about(self):
        return self.meta.get("about") or ""

    # --- undo: a snapshot of the sources before each agent turn
    def _snapdir(self):
        return os.path.join(self.path, ".agent", "snapshots")

    def snapshot(self, label=""):
        d = self._snapdir()
        os.makedirs(d, exist_ok=True)
        snap = {"label": label, "time": time.time(), "files": self.files(), "meta": self.meta}
        last = self.snapshots()
        if last and last[-1][1].get("files") == snap["files"] and last[-1][1].get("meta") == self.meta:
            return                                      # nothing changed since the last one
        with open(os.path.join(d, "%d.json" % int(time.time() * 1000)), "w") as f:
            json.dump(snap, f)
        for old, _ in last[:-19]:                       # keep 20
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
        """Put the sources back to before the last agent turn. Returns the label
        of the undone request, or None if there's nothing to undo."""
        snaps = self.snapshots()
        cur = self.files()
        while snaps and snaps[-1][1].get("files") == cur and snaps[-1][1].get("meta", self.meta) == self.meta:
            os.remove(snaps.pop()[0])                   # identical to now: not a change
        if not snaps:
            return None
        path, snap = snaps[-1]
        for rel in cur:
            if rel not in snap["files"]:
                os.remove(os.path.join(self.path, rel))
        for rel, text in snap["files"].items():
            os.makedirs(os.path.dirname(os.path.join(self.path, rel)) or self.path, exist_ok=True)
            with open(os.path.join(self.path, rel), "w") as f:
                f.write(text)
        if isinstance(snap.get("meta"), dict):          # the whole saved metadata, not a merge
            self.meta = dict(DEFAULT_META, **snap["meta"])
        self.save()
        os.remove(path)
        with open(os.path.join(self.path, ".agent", "undone"), "w") as f:
            f.write(snap.get("label") or "")
        return snap.get("label") or "last change"

    # --- live stage (written by cp0-fw while the agent works)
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

    def src_mtime(self):
        t = 0
        for rel in self.files():
            try:
                t = max(t, os.path.getmtime(os.path.join(self.path, rel)))
            except OSError:
                pass
        return t

    def state(self):
        """One word for lists: not built / built / failed / changed."""
        b = self.last_build()
        if not b:
            return "new"
        if not b.get("ok"):
            return "failed"
        return "changed" if self.stale() else "built"

    # --- build
    def build_dir(self):
        return os.path.join(self.path, "build")

    def last_build(self):
        try:
            with open(os.path.join(self.build_dir(), "build.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def artifact(self):
        """(path, format, offset) of the last successful build, or None."""
        b = self.last_build()
        if b and b.get("ok") and b.get("artifact"):
            p = os.path.join(self.build_dir(), b["artifact"])
            if os.path.exists(p):
                return p, b.get("format"), int(b.get("offset") or 0)
        return None

    def stale(self):
        """True if sources, board or libraries changed since the last build."""
        b = self.last_build()
        return not b or b.get("src_sha") != self.src_sha() or (b.get("fqbn") or "") != self.fqbn

    def src_sha(self, fqbn=None, files=None, libraries=None):
        """Hash of what a build depends on: board, sources, libraries. Pass the
        exact snapshot sent to the builder; with no arguments it hashes now."""
        fqbn = self.fqbn if fqbn is None else fqbn
        files = self.files() if files is None else files
        libraries = (self.meta.get("libraries") or []) if libraries is None else libraries
        h = hashlib.sha256(fqbn.encode())
        for k, v in sorted(files.items()):
            h.update(k.encode() + b"\0" + v.encode() + b"\0")
        h.update(json.dumps(libraries or []).encode())
        return h.hexdigest()[:16]

    def build(self, host=None):
        """Compile on `host` (builder name). Writes build/. Returns the
        builder result plus "path" of the saved artifact."""
        host = host or self.meta.get("builder") or builder.builders()[0][0]
        if not self.fqbn:
            return {"ok": False, "error": "no board set for this project", "log": ""}
        files = self.files()
        if not any(k.endswith(".ino") and "/" not in k for k in files):
            return {"ok": False, "error": "no .ino file in %s" % self.path, "log": ""}
        fqbn, libs = self.fqbn, list(self.meta.get("libraries") or [])
        sha = self.src_sha(fqbn, files, libs)           # what is sent, not what's on disk after
        r, host = self._build_with_fallback(host, files, fqbn, libs)
        os.makedirs(self.build_dir(), exist_ok=True)
        with open(os.path.join(self.build_dir(), "log.txt"), "w") as f:
            f.write(r.get("log") or r.get("error") or "")
        rec = {"ok": r["ok"], "host": host, "fqbn": fqbn, "time": time.time(),
               "seconds": r.get("seconds"), "src_sha": sha, "error": r.get("error")}
        art = r.get("artifact")
        if r["ok"] and art:
            name = "%s.%s" % (self.name, art["format"])
            path = os.path.join(self.build_dir(), name)
            with open(path, "wb") as f:
                f.write(art["data"])
            rec.update(artifact=name, format=art["format"], offset=art.get("offset", 0),
                       size=len(art["data"]))
            r["path"] = path
        with open(os.path.join(self.build_dir(), "build.json"), "w") as f:
            json.dump(rec, f, indent=2)
        r["record"] = rec
        return r


def _fallback_order(host):
    names = [n for n, _ in builder.builders()]
    return [host] + [n for n in names if n != host]


def _build_with_fallback(self, host, files, fqbn=None, libraries=None):
    """Build on `host`; if it doesn't answer, try the other build hosts in order
    (a build host may be asleep; the next one is the backup). Returns (result, host used)."""
    tried = []
    for h in _fallback_order(host):
        if not boards.fake() and not builder.health(h).get("ok"):
            tried.append(h)
            continue
        r = builder.build(h, self.fqbn if fqbn is None else fqbn, files,
                          self.meta.get("libraries") if libraries is None else libraries)
        if tried:
            r["log"] = "(%s down, built on %s)\n" % (", ".join(tried), h) + (r.get("log") or "")
        return r, h
    return {"ok": False, "seconds": 0, "log": "", "artifact": None,
            "error": "no build host answered (%s)" % ", ".join(tried)}, host


Project._build_with_fallback = _build_with_fallback


def list_projects():
    out = []
    if os.path.isdir(ROOT):
        for n in sorted(os.listdir(ROOT)):
            p = os.path.join(ROOT, n)
            if os.path.isdir(p) and not n.startswith(".") and (
                    os.path.exists(os.path.join(p, "project.json"))
                    or any(f.endswith(".ino") for f in os.listdir(p))):
                out.append(Project(p))
    out.sort(key=lambda pr: -os.path.getmtime(pr.path))
    if not out and boards.fake():
        out = [new_project("blink_demo", "rp2040:rp2040:seeed_xiao_rp2040")]
    return out


def get(name_or_path):
    p = name_or_path if os.path.isabs(name_or_path) else os.path.join(ROOT, name_or_path)
    if os.path.isdir(p):
        return Project(p)
    if os.path.isdir(os.path.abspath(name_or_path)):
        return Project(os.path.abspath(name_or_path))
    return None


def new_project(name, fqbn, baud=115200):
    s = slug(name) or "sketch"
    path = os.path.join(ROOT, s)
    os.makedirs(path, exist_ok=True)
    ino = os.path.join(path, s + ".ino")
    if not os.path.exists(ino):
        src = TEMPLATE % {"name": s, "baud": baud}
        if boards.family_of_fqbn(fqbn or "") == "nrf52":     # Adafruit-based core: Serial lives in TinyUSB
            src = "#include <Adafruit_TinyUSB.h>\n" + src
        with open(ino, "w") as f:
            f.write(src)
    pr = Project(path)
    pr.set(fqbn=fqbn or "", baud=baud)
    return pr


STOP = {"a", "an", "the", "make", "it", "to", "and", "that", "when", "with", "on", "of",
        "so", "my", "me", "i", "want", "should", "can", "you", "please", "board", "for"}


def auto_name(text):
    """A short project name from the first request: 'blink the led when I press
    the button' -> blink_led_press_button (unique under ~/firmware)."""
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP][:4]
    base = slug("_".join(words)) or "sketch"
    name, n = base, 2
    while os.path.exists(os.path.join(ROOT, name)):
        name, n = "%s_%d" % (base, n), n + 1
    return name


def rename(pr, new):
    s = slug(new)
    if not s or s == pr.name or os.path.exists(os.path.join(ROOT, s)):
        return pr
    dst = os.path.join(ROOT, s)
    os.rename(pr.path, dst)
    old_ino = os.path.join(dst, pr.name + ".ino")
    if os.path.exists(old_ino):
        os.rename(old_ino, os.path.join(dst, s + ".ino"))
    return Project(dst)


def delete(pr):
    import shutil
    shutil.rmtree(pr.path, ignore_errors=True)


def loose_files():
    """Prebuilt .bin/.uf2/.hex sitting directly in ~/firmware."""
    out = []
    if os.path.isdir(ROOT):
        for n in sorted(os.listdir(ROOT)):
            p = os.path.join(ROOT, n)
            if os.path.isfile(p) and n.lower().endswith(ART_EXT):
                out.append(p)
    return out
