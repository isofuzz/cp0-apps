"""codebuild: get a project ready to run.

Python needs no build (the entry runs directly, after a syntax check). Rust and
C++ go to build/<name>, picked in this order (native_build):
  1. a remote native build host when cp0build is configured (build_native_url),
     which keeps heavy builds off the 414 MB device and handles crates;
  2. on the device: C++ with g++, std-only Rust with rustc, each memory- and
     time-capped (rustc on the device can't fetch crates);
  3. otherwise an error naming what's missing.
FAKE writes a fake binary so previews and the selftest run anywhere.

Returns {ok, log, error, binary} -- `binary` is the path to the runnable artifact
(None for python: the entry is run as-is).
"""
import os
import shutil
import subprocess

import codeproj


def fake():
    return codeproj.fake()


def needs_build(pr):
    return pr.needs_build


def build(pr):
    """Prepare `pr` to run. Fast and real for python; native langs via the host."""
    lang = pr.language
    if lang == "python":
        entry = pr.main_file()
        if not os.path.exists(entry):
            return {"ok": False, "log": "", "error": "no %s" % os.path.basename(entry), "binary": None}
        # a cheap syntax check so "run" doesn't silently crash-loop
        import py_compile
        try:
            py_compile.compile(entry, doraise=True)
        except py_compile.PyCompileError as e:
            return {"ok": False, "log": str(e), "error": "python syntax error", "binary": None}
        return {"ok": True, "log": "python: no build needed", "error": None, "binary": None}
    return native_build(pr)


def _have(prog):
    return bool(shutil.which(prog))


def _bin_path(pr):
    bindir = os.path.join(pr.path, "build")
    os.makedirs(bindir, exist_ok=True)
    return os.path.join(bindir, pr.name)


def native_build(pr):
    """Compile a native (rust/c++) project to build/<name>.

    A configured remote host (cp0build, the flasher's model) is preferred -- it
    keeps heavy builds off the 414 MB device. With none set, C++ compiles on the
    device itself (it's aarch64 with g++; a small server is a sub-second build),
    capped so a pathological build can't eat the box. Rust needs the remote host.
    FAKE writes a fake binary so previews/tests run."""
    if fake():
        binpath = _bin_path(pr)
        with open(binpath, "wb") as f:
            f.write(b"\x7fELF fake")
        os.chmod(binpath, 0o755)
        return {"ok": True, "log": "fake native build", "error": None, "binary": binpath}
    try:
        import cp0build
        remote = cp0build.configured()
    except Exception:  # noqa: BLE001
        cp0build, remote = None, False
    if remote:
        return _remote_build(pr, cp0build)
    if pr.language == "cpp" and _have("g++"):
        return _local_cpp(pr)
    if pr.language == "rust" and _have("rustc"):
        return _local_rust(pr)
    miss = "g++" if pr.language == "cpp" else "rustc"
    return {"ok": False, "binary": None, "log": "",
            "error": "no native build host set (build_native_url), and %s isn't on the device. "
                     "Python runs without a build." % miss}


def _remote_build(pr, cp0build):
    res = cp0build.native(pr.language, pr.files(), target="aarch64-linux", name=pr.name)
    if not res.get("ok"):
        return {"ok": False, "binary": None, "log": res.get("log", ""), "error": res.get("error")}
    binpath = _bin_path(pr)
    with open(binpath, "wb") as f:
        f.write(res["binary"])
    os.chmod(binpath, 0o755)
    return {"ok": True, "log": res.get("log", ""), "error": None, "binary": binpath}


def _local_cpp(pr):
    """Compile the project's C/C++ sources with the device's g++, capped."""
    srcs = [os.path.join(pr.path, r) for r in sorted(pr.files()) if r.endswith((".cpp", ".cc", ".c"))]
    if not srcs:
        return {"ok": False, "binary": None, "log": "", "error": "no .cpp source to build"}
    out = _bin_path(pr)
    gpp = ["g++", "-O2", "-std=c++17", "-pipe", "-o", out, *srcs]
    cmd = (["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=220M", "-p", "RuntimeMaxSec=90"] + gpp
           if _have("systemd-run") else gpp)
    try:
        r = subprocess.run(cmd, cwd=pr.path, capture_output=True, text=True, timeout=120)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "binary": None, "log": "", "error": "g++: %s" % e}
    if r.returncode != 0:
        return {"ok": False, "binary": None, "log": (r.stdout + r.stderr), "error": "compile failed"}
    os.chmod(out, 0o755)
    return {"ok": True, "binary": out, "log": "g++ built " + os.path.basename(out), "error": None}


def _local_rust(pr):
    """Compile a std-only Rust project with the device's rustc, capped. Projects
    that pull external crates need the remote host (no cargo/registry on-device)."""
    rs = [os.path.join(pr.path, r) for r in sorted(pr.files()) if r.endswith(".rs")]
    main = next((p for p in rs if os.path.basename(p) == "main.rs"), rs[0] if rs else None)
    if not main:
        return {"ok": False, "binary": None, "log": "", "error": "no .rs source to build"}
    out = _bin_path(pr)
    rc = ["rustc", "-O", "--edition", "2021", "-o", out, main]
    cmd = (["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=340M", "-p", "RuntimeMaxSec=150"] + rc
           if _have("systemd-run") else rc)
    try:
        r = subprocess.run(cmd, cwd=pr.path, capture_output=True, text=True, timeout=200)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "binary": None, "log": "", "error": "rustc: %s" % e}
    if r.returncode != 0:
        return {"ok": False, "binary": None, "log": (r.stdout + r.stderr), "error": "compile failed"}
    os.chmod(out, 0o755)
    return {"ok": True, "binary": out, "log": "rustc built " + os.path.basename(out), "error": None}
