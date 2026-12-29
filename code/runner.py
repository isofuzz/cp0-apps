"""runner: run a project's server on the device, supervised and capped. UI-free.

A server is a transient systemd --user unit (cp0code-<name>), so it is memory-
capped (a 414 MB box must not be eaten by a runaway), survives the app closing,
and is start/stop/restart/status/logs-able. The server gets $PORT and $BIND (the
CODE_BIND setting, default 0.0.0.0 = every interface); whether the LAN can reach
it is up to the host firewall. Nothing here outlives what you asked for: stop
removes the unit (--collect).

Headless/FAKE: no real units; a couple of fake servers so previews and tests run.
"""
import os
import shutil
import subprocess
import time

import codeproj

MEM = (os.environ.get("CP0_CODE_MEM_HIGH", "80M"),
       os.environ.get("CP0_CODE_MEM_MAX", "96M"),
       os.environ.get("CP0_CODE_MEM_SWAP", "32M"))      # per server: High, Max, SwapMax
_MESH = {"ip": None, "t": 0.0}
MESH_TTL, MESH_RETRY = 300, 15                          # s: keep a found address / retry a failed lookup
_FAKE_STATE = {}                                        # name -> bool, for previews


def fake():
    return codeproj.fake()


def _env():
    e = dict(os.environ)
    e.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    return e


def _run(*args, timeout=15):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=_env())
        return r.returncode, (r.stdout or ""), (r.stderr or "")
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)


def have_systemd():
    return bool(shutil.which("systemctl"))


def mesh_ip():
    """This device's mesh address. A found address is kept a few minutes; a
    failed lookup is retried after a short pause, not cached for good."""
    if fake():
        return "100.64.0.5"
    now = time.time()
    ip = _MESH["ip"]
    if ip is None or now - _MESH["t"] > (MESH_TTL if ip else MESH_RETRY):
        code, out, _ = _run("tailscale", "ip", "-4", timeout=5)
        _MESH["ip"] = out.strip().splitlines()[0] if code == 0 and out.strip() else ""
        _MESH["t"] = now
    return _MESH["ip"]


def url(pr):
    bind = codeproj.bind_address()
    if bind in ("127.0.0.1", "localhost"):
        ip = "127.0.0.1"
    elif bind not in ("", "0.0.0.0"):
        ip = bind
    else:
        ip = mesh_ip() or "this-device"
    return "http://%s:%d" % (ip, pr.port)


def start(pr):
    """Launch the project's server as a capped transient --user unit."""
    if fake():
        _FAKE_STATE[pr.name] = True
        return {"ok": True}
    if not have_systemd():
        return {"ok": False, "error": "systemd --user not available"}
    stop(pr)                                             # a clean slate (no stale unit)
    hi, mx, sw = MEM
    cmd = ["systemd-run", "--user", "--unit", pr.unit(), "--collect",
           "--working-directory=" + pr.path,
           "-p", "MemoryHigh=" + hi, "-p", "MemoryMax=" + mx, "-p", "MemorySwapMax=" + sw,
           "-E", "PORT=%d" % pr.port, "-E", "BIND=" + codeproj.bind_address(),
           "/bin/sh", "-lc", pr.run_cmd]
    code, _out, err = _run(*cmd)
    if code != 0:
        return {"ok": False, "error": (err or "systemd-run failed").strip()[:200]}
    return {"ok": True}


def stop(pr):
    if fake():
        _FAKE_STATE[pr.name] = False
        return {"ok": True}
    code, _o, err = _run("systemctl", "--user", "stop", pr.unit() + ".service")
    _run("systemctl", "--user", "reset-failed", pr.unit() + ".service")
    return {"ok": code == 0 or "not loaded" in err.lower(), "error": err.strip()[:160]}


def restart(pr):
    stop(pr)
    time.sleep(0.2 if not fake() else 0)
    return start(pr)


def status(pr):
    """{running, state, pid, mem_mb, since, port, url}."""
    if fake():
        on = _FAKE_STATE.get(pr.name, pr.name.endswith("server"))
        return {"running": on, "state": "running" if on else "stopped", "pid": 321 if on else 0,
                "mem_mb": 11 if on else 0, "since": "", "port": pr.port, "url": url(pr)}
    unit = pr.unit() + ".service"
    code, out, _ = _run("systemctl", "--user", "show", unit, "-p",
                        "ActiveState,SubState,MainPID,MemoryCurrent,ExecMainStartTimestamp")
    d = dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)
    active = d.get("ActiveState", "inactive")
    mem = d.get("MemoryCurrent", "")
    mem_mb = round(int(mem) / 1048576, 1) if mem.isdigit() else 0
    return {"running": active == "active",
            "state": {"active": "running", "failed": "crashed"}.get(active, "stopped")
            if active != "activating" else "starting",
            "pid": int(d.get("MainPID") or 0), "mem_mb": mem_mb,
            "since": d.get("ExecMainStartTimestamp", ""), "port": pr.port, "url": url(pr)}


def running(pr):
    return status(pr)["running"]


def logs(pr, n=60):
    """The last n log lines of the server (stdout/stderr via the journal)."""
    if fake():
        return ["%s listening on %d" % (pr.name, pr.port), "127.0.0.1 GET /", "127.0.0.1 GET /health"]
    code, out, err = _run("journalctl", "--user", "-u", pr.unit() + ".service",
                         "-n", str(int(n)), "--no-pager", "-o", "cat")
    text = out if code == 0 else (err or "no logs")
    return text.splitlines() or ["(no output yet)"]


def states():
    """[(project, status)] for every project, newest first."""
    return [(pr, status(pr)) for pr in codeproj.list_projects()]
