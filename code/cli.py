#!/usr/bin/env python3
"""cp0-code: headless control for the device's code projects (JSON out).

The code app's agent uses it to run and check its work; the agent app and you
can use it to see and stop what's running.

    cp0-code list                 # every project: language, state, port, url
    cp0-code status NAME          # one project's server: running, pid, mem, url
    cp0-code run NAME             # build if needed, then (re)start the server
    cp0-code start|stop|restart NAME
    cp0-code logs NAME [n]        # last n log lines (default 60)
    cp0-code new NAME [language]  # create a project (python|rust|cpp); a taken
                                  # name gets a free variant (see "name" in the reply)
    cp0-code selftest             # assertions on sample projects (FAKE, temp folder)

CP0_HEADLESS=1 is forced; without CP0_REAL=1 it uses the sample projects and
never starts a real service. With CP0_REAL=1 it acts for real on ~/code
(CP0_CODE_DIR). The code app's agent sets both explicitly for its turns.
"""
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")
if sys.argv[1:2] == ["selftest"]:          # never real, never the user's projects
    import atexit
    import shutil
    import tempfile
    os.environ["CP0_HEADLESS"] = "1"
    os.environ.pop("CP0_REAL", None)
    os.environ["CP0_CODE_DIR"] = tempfile.mkdtemp(prefix="cp0-code-selftest-")
    atexit.register(shutil.rmtree, os.environ["CP0_CODE_DIR"], True)

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import codeproj  # noqa: E402
import codebuild  # noqa: E402
import runner  # noqa: E402


def _need(name):
    pr = codeproj.get(name)
    if not pr:
        print(json.dumps({"ok": False, "error": "no project %r" % name}))
        sys.exit(1)
    return pr


def _run(pr):
    pr.set_stage("building")
    b = codebuild.build(pr)
    if not b["ok"]:
        pr.set_stage("build failed")
        return {"ok": False, "error": b["error"], "log": (b.get("log") or "")[-400:]}
    pr.set_stage("starting")
    r = runner.start(pr)
    if not r["ok"]:
        pr.set_stage("start failed")
        return {"ok": False, "error": r.get("error")}
    st = runner.status(pr)
    pr.set_stage("running" if st["running"] else "started")
    return {"ok": True, "name": pr.name, "state": st["state"], "url": st["url"], "port": pr.port}


def _selftest():
    checks = []

    def ck(n, cond):
        checks.append({"check": n, "ok": bool(cond)})

    ck("selftest is FAKE in a temp folder", codeproj.fake() and codeproj.ROOT == os.environ.get("CP0_CODE_DIR"))
    prs = codeproj.list_projects()
    ck("sample projects exist", len(prs) >= 1)
    pr = prs[0]
    ck("python build ok", codebuild.build(codeproj.new_project("st_py", "python"))["ok"])
    ck("rust needs build flag", codeproj.new_project("st_rs", "rust").needs_build)
    ck("fake native build returns binary", codebuild.build(codeproj.new_project("st_rs2", "rust"))["binary"])
    r = _run(pr)
    ck("run ok (fake)", r["ok"] and r["state"] == "running")
    ck("status running after run", runner.status(pr)["running"])
    ck("url has mesh ip", "100.64.0.5" in runner.status(pr)["url"])
    ck("logs non-empty", bool(runner.logs(pr)))
    runner.stop(pr)
    ck("stopped", not runner.status(pr)["running"])
    ck("unit name", pr.unit() == "cp0code-" + pr.name)
    ck("slug", codeproj.slug("My Cool Server!") == "my_cool_server")
    ck("auto_name skips stopwords", "server" not in codeproj.auto_name("a server for the sensor data"))
    a = codeproj.new_project("st_same", "python")
    b = codeproj.new_project("st_same", "rust")
    ck("name collision gets a free name", b.name == "st_same_2" and codeproj.get("st_same").language == "python")
    a.set(port="eighty")
    ck("bad port falls back", codeproj.get("st_same").port == codeproj.DEFAULT_PORT)
    rs = codeproj.TEMPLATES["rust"] % {"name": "x", "port": 1}
    ck("rust template sizes its body", "Content-Length: 18" not in rs and "body.len()" in rs)
    ck("templates read BIND", all("BIND" in t for t in codeproj.TEMPLATES.values()))
    rr = codeproj.new_project("st_ren", "rust")
    rn = codeproj.rename(rr, "st_ren_new")
    ck("rename follows native run cmd", rn.run_cmd == "./build/st_ren_new"
       and 'name = "st_ren_new"' in open(os.path.join(rn.path, "Cargo.toml")).read())
    import codegit
    ck("git off in FAKE", not codegit.configured() and codegit.ROOT == codeproj.ROOT)
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks), "checks": checks}


def main(argv):
    if not argv:
        print(json.dumps({"ok": False, "error": "usage: cp0-code list|status|run|start|stop|restart|logs|new|selftest"}))
        sys.exit(1)
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "list":
            d = {"ok": True, "mesh": runner.mesh_ip(), "projects": [
                {"name": pr.name, "language": pr.language, "state": st["state"],
                 "port": pr.port, "url": st["url"], "about": pr.about}
                for pr, st in runner.states()]}
        elif cmd == "status":
            d = dict(ok=True, name=rest[0], **runner.status(_need(rest[0])))
        elif cmd == "run":
            d = _run(_need(rest[0]))
        elif cmd in ("start", "restart"):
            pr = _need(rest[0])
            b = codebuild.build(pr)
            d = ({"ok": False, "error": b["error"]} if not b["ok"]
                 else {"ok": (runner.restart(pr) if cmd == "restart" else runner.start(pr))["ok"],
                       "name": pr.name, **runner.status(pr)})
        elif cmd == "stop":
            pr = _need(rest[0])
            r = runner.stop(pr)
            d = {"ok": bool(r.get("ok")), "name": pr.name, "state": runner.status(pr)["state"]}
            if not r.get("ok"):
                d["error"] = r.get("error") or "stop failed"
        elif cmd == "logs":
            n = int(rest[1]) if len(rest) > 1 else 60
            d = {"ok": True, "name": rest[0], "lines": runner.logs(_need(rest[0]), n)}
        elif cmd == "new":
            lang = rest[1] if len(rest) > 1 else "python"
            pr = codeproj.new_project(rest[0], lang)
            d = {"ok": True, "name": pr.name, "language": pr.language, "path": pr.path}
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "unknown command %r" % cmd}
    except IndexError:
        d = {"ok": False, "error": "missing NAME argument"}
    except Exception as e:  # noqa: BLE001
        d = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    print(json.dumps(d, ensure_ascii=False))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main(sys.argv[1:])
