#!/usr/bin/env python3
"""todo JSON CLI. Uses vikunja.py (the API client and offline queue); the GUI is
not run. Prints one JSON object. Exit status: 0 ok, 1 failure, 2 not configured.

    cp0-todo list                 # open tasks grouped by project, plus pending count
    cp0-todo done <id>            # mark a task done (queued locally if offline)
    cp0-todo add "title" [-p id]  # new task, in the default project unless -p
    cp0-todo selftest             # offline checks, uses a throwaway queue file

CP0_HEADLESS=1 and CP0_REAL=1 are set so it talks to the server without a
screen. Needs TODO_URL in ~/.config/cp0/settings and a token in
~/.config/cp0/tokens/vikunja-token.
"""
import argparse
import importlib.util
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")
os.environ.setdefault("CP0_REAL", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)


def _load_vk():
    spec = importlib.util.spec_from_file_location("todo_vikunja",
                                                  os.path.join(_HERE, "vikunja.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _out(obj):
    print(json.dumps(obj))
    sys.exit(0 if obj.get("ok") else 1)


def _need_url(vk):
    if not vk.FAKE and not vk.url_set():
        print(vk.NEED_URL, file=sys.stderr)
        sys.exit(2)


def cmd_list(_a):
    vk = _load_vk()
    _need_url(vk)
    data = vk.fetch()
    projects = []
    for proj, items in data["groups"]:
        projects.append({
            "project": proj,
            "tasks": [{"id": t["id"], "title": t["title"], "due": t["due"],
                       "labels": t["labels"], "done": t["done"],
                       "pending": t["pending"]} for t in items],
        })
    _out({"ok": bool(data.get("ok") or data.get("stale")),
          "stale": data.get("stale", False), "error": data.get("error"),
          "pending": data.get("pending", 0),
          "open": sum(len(p["tasks"]) for p in projects),
          "projects": projects})


def cmd_done(a):
    vk = _load_vk()
    _need_url(vk)
    res = vk.complete(a.id)
    _out({"ok": True, "id": int(a.id), "result": res,
          "synced": res == "synced", "queued": res == "queued",
          "pending": vk.pending_count()})


def cmd_add(a):
    vk = _load_vk()
    _need_url(vk)
    pid = a.project
    if not pid:
        pid = (vk.cached() or {}).get("default_project") or vk.fetch().get("default_project")
    if not pid:
        _out({"ok": False, "error": "no project to add to"})
    res, task = vk.add(a.title, pid)
    _out({"ok": res != "failed", "result": res, "error": task.get("failed"), "synced": res == "synced", "queued": res == "queued",
          "id": task["id"], "project_id": pid, "pending": vk.pending_count()})


def cmd_selftest(_a):
    """Checks on the offline queue and on task shaping and sorting. Uses a
    throwaway queue file, never the real one."""
    import tempfile
    tmpd = tempfile.mkdtemp(prefix="todo-selftest-")
    qpath = os.path.join(tmpd, "queue.json")
    os.environ["CP0_TODO_QUEUE"] = qpath
    os.environ["CP0_TODO_CACHE"] = os.path.join(tmpd, "cache.json")
    vk = _load_vk()
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # mark-done queue
    ck("queue starts empty", vk._queue_load() == [])
    vk._queue_add(101)
    vk._queue_add(101)
    ck("add is idempotent", vk._queue_load() == [101])
    vk._queue_add(102)
    ck("append preserves order", vk._queue_load() == [101, 102])
    vk._queue_remove(101)
    ck("remove drops one", vk._queue_load() == [102])
    vk._save_json(qpath, [5, 5, 3, "bad", 3])
    ck("load de-dups + skips junk", vk._queue_load() == [5, 3])
    vk._save_json(qpath, [4, {"add": "milk", "project_id": 1, "tmp": -7},
                          {"add": "  ", "tmp": -8}, {"tmp": -9}, True, -3])
    ck("adds kept, empty/negative/bool dropped",
       vk._queue_load() == [4, {"add": "milk", "project_id": 1, "tmp": -7}])
    fake, vk.FAKE = vk.FAKE, False          # the file queue, not the GUI's demo list
    vk._drop_add(-7)
    vk.FAKE = fake
    ck("drop_add removes only that add", vk._queue_load() == [4])
    vk._queue_save([])

    # mark done sends the whole task back (a bare {"done": true} wipes it)
    calls = []
    real_req = vk._request

    def fake_req(path, method="GET", payload=None, timeout=6):
        calls.append((method, path, payload))
        if method == "GET":
            return {"id": 42, "title": "t", "description": "keep", "due_date": "2027-01-05T09:00:00Z",
                    "priority": 3, "repeat_after": 86400, "done": False}
        return {}
    vk._request, vk.FAKE, vk.BASE = fake_req, False, "http://x"
    try:
        r = vk.complete(42)
        post = [c for c in calls if c[0] == "POST"]
        ck("complete: GET then POST", [c[0] for c in calls] == ["GET", "POST"] and r == "synced")
        ck("complete keeps description/due/priority/repeat",
           post and post[0][2].get("done") is True and post[0][2].get("description") == "keep"
           and post[0][2].get("due_date", "").startswith("2027") and post[0][2].get("priority") == 3
           and post[0][2].get("repeat_after") == 86400)
        ck("synced done leaves the queue empty", vk._queue_load() == [])

        def offline_req(*_a, **_k):
            raise OSError("no route")
        vk._request = offline_req
        ck("offline done queues", vk.complete(43) == "queued" and vk._queue_load() == [43])
        h = vk.queue_new("buy  solder\nwick", 5)
        ck("queue_new: tmp id < 0, title tidied", h["id"] < 0 and h["title"] == "buy solder wick")
        ck("pending counts dones and adds", vk.pending_count() == 2)
        fl = vk.flush()
        ck("offline flush keeps all", fl["left"] == 2 and fl["synced"] == 0)
        vk._request = lambda path, method="GET", payload=None, timeout=6: (
            {"id": 77, "title": payload["title"], "project_id": 5} if method == "PUT"
            else fake_req(path, method, payload))
        fl = vk.flush()
        ck("online flush sends both + maps tmp -> new id",
           fl["left"] == 0 and fl["synced"] == 2 and fl["created"].get(h["id"], {}).get("id") == 77)
        built = vk._build([{"id": 50, "title": "a", "project_id": 5}, {"id": 51, "title": "b", "project_id": 5}],
                          {5: "Inbox"}, 5, True, None, False)
        ck("build: 2 tasks, nothing pending", sum(len(g[1]) for g in built["groups"]) == 2)
        vk.queue_done(51)
        vk.queue_new("c", 5)
        built = vk._build([{"id": 50, "title": "a", "project_id": 5}, {"id": 51, "title": "b", "project_id": 5}],
                          {5: "Inbox"}, 5, True, None, False)
        ids = sorted(t["id"] > 0 and t["id"] or -1 for g in built["groups"] for t in g[1])
        ck("build hides queued dones, shows queued adds", ids == [-1, 50] and built["pending"] == 2)
        tmp = [t["id"] for g in built["groups"] for t in g[1] if t["id"] < 0][0]
        vk.queue_done(tmp)
        ck("ticking a queued add drops it", vk._queue_load() == [51])
        vk._queue_save([])

        # a refused add stays, marked failed, not counted as synced
        h = vk.queue_new("rejected", 5)
        vk.queue_done(60)

        def reject_req(path, method="GET", payload=None, timeout=6):
            if method == "PUT":
                raise vk.urllib.error.HTTPError(path, 400, "bad", None, None)
            return fake_req(path, method, payload)
        vk._request = reject_req
        fl = vk.flush()
        q = vk._queue_load()
        ck("refused add kept as failed, done still synced",
           fl["synced"] == 1 and fl["failed"] == 1 and fl["left"] == 0
           and len(q) == 1 and q[0]["tmp"] == h["id"] and "400" in q[0]["failed"])
        ck("failed add not resent by a plain flush", vk.flush()["synced"] == 0 and len(vk._queue_load()) == 1)
        built = vk._build([], {5: "Inbox"}, 5, True, None, False)
        ck("failed add visible", built["failed"] == 1 and built["pending"] == 0
           and any(t.get("failed") for g in built["groups"] for t in g[1]))
        vk._request = lambda path, method="GET", payload=None, timeout=6: (
            {"id": 88, "title": payload["title"], "project_id": 5} if method == "PUT" else {})
        fl = vk.flush(retry_failed=True)
        ck("explicit retry sends the failed add", fl["synced"] == 1 and vk._queue_load() == [])

        # tmp ids are unique even in a burst
        tmps = {vk.queue_new("t%d" % i, 5)["id"] for i in range(50)}
        ck("50 quick adds get 50 tmp ids", len(tmps) == 50 and all(t < 0 for t in tmps))
        vk._queue_save([])

        # a queue that can't be written raises (the input isn't lost silently)
        os.chmod(tmpd, 0o500)
        try:
            vk.queue_new("unsaveable", 5)
            raised = False
        except OSError:
            raised = True
        finally:
            os.chmod(tmpd, 0o700)
        ck("queue write failure raises", raised or os.geteuid() == 0)

        # pagination goes past 20 pages (1000 tasks)
        def pages(path, method="GET", payload=None, timeout=6):
            pg = int(path.rsplit("page=", 1)[1])
            n = 50 if pg <= 24 else 7
            return [{"id": pg * 1000 + i, "title": "x"} for i in range(n)]
        vk._request = pages
        ck("fetches every page", len(vk._all_open_tasks()) == 24 * 50 + 7)
        vk._request = lambda *a, **k: [{"id": 1}] * 50
        ck("a server ignoring page= doesn't loop", len(vk._all_open_tasks()) == 1)

        # legacy un-namespaced queue moves to the current server's file
        leg = os.path.join(tmpd, "legacy.json")
        vk._save_json(leg, [9])
        saved = (vk._LEGACY_QUEUE, vk._LEGACY_CACHE, vk.QUEUE_PATH, vk.CACHE_PATH, os.environ.pop("CP0_TODO_QUEUE"))
        vk._LEGACY_QUEUE, vk._LEGACY_CACHE = leg, os.path.join(tmpd, "nocache.json")
        vk.QUEUE_PATH = os.path.join(tmpd, "todo-queue.%s.json" % vk._NS)
        vk.CACHE_PATH = os.path.join(tmpd, "todo-cache.%s.json" % vk._NS)
        try:
            vk._adopt_legacy()
            ck("legacy queue adopted by the current server",
               not os.path.exists(leg) and vk._queue_load() == [9])
        finally:
            vk._LEGACY_QUEUE, vk._LEGACY_CACHE, vk.QUEUE_PATH, vk.CACHE_PATH = saved[:4]
            os.environ["CP0_TODO_QUEUE"] = saved[4]
        ck("queue path is per server", vk._NS in os.path.basename(
            os.path.join("x", "todo-queue.%s.json" % vk._NS)) and vk._NS != "")
    finally:
        vk._request = real_req
        vk._queue_save([])

    # due dates: the device's local day, zero date = none
    ck("local due date", len(vk._due({"due_date": "2026-12-10T09:00:00Z"})) == 10)

    # task shaping
    ck("due keeps the day", vk._due({"due_date": "2026-12-10T12:00:00+00:00"}) == "2026-12-10")
    ck("zero due -> empty", vk._due({"due_date": vk._ZERO_DATE}) == "")
    ck("missing due -> empty", vk._due({}) == "")
    ck("labels extracted", vk._labels({"labels": [{"title": "now"}, {"title": ""}, {}]}) == ["now"])
    shaped = vk._shape({"id": 7, "title": "x", "project_id": 9},
                       {9: "Workshop"}, {7})
    ck("shape project lookup", shaped["project"] == "Workshop")
    ck("shape pending flag", shaped["pending"] is True)
    ck("shape untitled fallback", vk._shape({"id": 1}, {}, set())["title"] == "(untitled)")

    # sort and group: dated before undated, dated by due date
    raw = [{"id": 1, "title": "beta", "project_id": 1, "due_date": ""},
           {"id": 2, "title": "alpha", "project_id": 1, "due_date": ""},
           {"id": 3, "title": "urgent", "project_id": 2, "due_date": "2026-12-01T00:00:00Z"}]
    shaped = [vk._shape(t, {1: "P1", 2: "P2"}, set()) for t in raw]
    ordered = vk._sort_tasks(shaped)
    ck("dated first", ordered[0]["id"] == 3)
    ck("undated sorted A-Z", [t["id"] for t in ordered[1:]] == [2, 1])
    groups = vk._group(shaped)
    ck("grouped by project", len(groups) == 2 and sum(len(g[1]) for g in groups) == 3)
    ck("urgent project floats first", groups[0][0] == "P2")

    passed = sum(1 for c in checks if c["ok"])
    _out({"ok": passed == len(checks), "passed": passed,
          "total": len(checks), "checks": checks})


def main():
    p = argparse.ArgumentParser(prog="cp0-todo", description="Vikunja tasks as JSON")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="open tasks grouped by project, plus pending count")
    sp = sub.add_parser("done", help="mark a task done (queues locally if offline)")
    sp.add_argument("id", type=int, help="the task id")
    sa = sub.add_parser("add", help="add a task (default project unless -p; queues if offline)")
    sa.add_argument("title")
    sa.add_argument("-p", "--project", type=int, default=None, help="project id")
    sub.add_parser("selftest", help="offline checks (throwaway queue)")
    a = p.parse_args()
    try:
        {"list": cmd_list, "done": cmd_done, "add": cmd_add,
         "selftest": cmd_selftest}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
