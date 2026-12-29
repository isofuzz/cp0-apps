#!/usr/bin/env python3
"""Vikunja client and offline queue for the todo app. No UI code.

Reads open tasks from a Vikunja server, marks them done and adds new ones.
Both writes go through a local queue first: the entry is written to disk, the
request is tried, and the entry is removed once the server has it. So a write
made offline, or one cut short by the app closing, is retried on the next
launch, refresh or action. Nothing syncs while the app is closed.

main.py (the GUI) and cli.py (the JSON CLI) both import this. The token never
reaches the UI layer. Calls here block; the GUI runs them on its worker thread.

Configuration:
  TODO_URL in ~/.config/cp0/settings (or env CP0_TODO_URL), e.g.
  https://vikunja.example.com. The API token goes in the file
  ~/.config/cp0/tokens/vikunja-token (a Bearer token).

Sample data (a few projects, changed in memory so the UI behaves as if live) is
used when CP0_FAKE=1, CP0_NO_NET=1, or when headless without CP0_REAL=1. The
GUI on the device is not headless, so it talks to the server. The CLI sets
CP0_HEADLESS=1 and CP0_REAL=1, so it talks to the server too.

Preview-only switches for cp0-preview:
  CP0_OFFLINE=1     sample writes are queued instead of synced
  CP0_DEMO_SETUP=1  show the setup screen
  CP0_DEMO_EMPTY=1  show the empty screen
  CP0_DEMO_ERROR=1  show the "can't reach Vikunja" screen

API calls used: GET /projects, GET /user (default project),
GET /tasks?filter=done=false, GET + POST /tasks/<id> (the whole task with
done=true: a partial body would wipe its other fields), PUT /projects/<id>/tasks.

Queue file (~/.config/cp0/todo-queue.<server>.json, one per TODO_URL so a
queue made against one server is never replayed against another): a list whose
entries are a task id (int: mark it done) or {"add": title, "project_id": n,
"tmp": -n} (create it). An add the server refused (400/403/404) stays in the
queue with "failed": reason, shown as a failed task, and is only resent by an
explicit refresh; ticking it discards it. The cache is namespaced the same way;
the old un-namespaced files are adopted by whatever server is configured first.
"""
import contextlib
import fcntl
import hashlib
import secrets
import datetime
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001  (cli may import before cp0 is on the path)
    cp0 = None
    HEADLESS = True


def _setting(name):
    if cp0 is not None and hasattr(cp0, "setting"):
        return cp0.setting(name)
    return os.environ.get("CP0_" + name)


# New installs keep tokens in ~/.config/cp0/tokens/; ~/.config/homelab/ is the older spot.
TOKEN_PATH = next((p for p in map(os.path.expanduser, ("~/.config/cp0/tokens/vikunja-token", "~/.config/homelab/vikunja-token"))
                   if os.path.exists(p)), os.path.expanduser("~/.config/cp0/tokens/vikunja-token"))
URL_KEY = "TODO_URL"
BASE = (_setting(URL_KEY) or "").rstrip("/")
NEED_URL = "set %s in ~/.config/cp0/settings" % URL_KEY
API = "/api/v1"

_CFG = os.path.expanduser("~/.config/cp0")
_NS = hashlib.sha1(BASE.encode()).hexdigest()[:10] if BASE else "none"
_LEGACY_QUEUE = os.path.join(_CFG, "todo-queue.json")
_LEGACY_CACHE = os.path.join(_CFG, "todo-cache.json")
QUEUE_PATH = os.environ.get("CP0_TODO_QUEUE") or os.path.join(_CFG, "todo-queue.%s.json" % _NS)
CACHE_PATH = os.environ.get("CP0_TODO_CACHE") or os.path.join(_CFG, "todo-cache.%s.json" % _NS)

NO_NET = os.environ.get("CP0_NO_NET") == "1"
DEMO_SETUP = os.environ.get("CP0_DEMO_SETUP") == "1"
DEMO_EMPTY = os.environ.get("CP0_DEMO_EMPTY") == "1"
DEMO_ERROR = os.environ.get("CP0_DEMO_ERROR") == "1"
OFFLINE = os.environ.get("CP0_OFFLINE") == "1"

_ZERO_DATE = "0001-01-01T00:00:00Z"


def _fake():
    if os.environ.get("CP0_FAKE") == "1" or NO_NET:
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()


def _adopt_legacy():
    """Files from before the queue/cache were namespaced belong to the server
    configured now (the only one there was): move them over once."""
    if FAKE or not BASE:
        return
    for env, old, new in (("CP0_TODO_QUEUE", _LEGACY_QUEUE, QUEUE_PATH),
                          ("CP0_TODO_CACHE", _LEGACY_CACHE, CACHE_PATH)):
        if os.environ.get(env) or os.path.exists(new) or not os.path.exists(old):
            continue
        try:
            os.rename(old, new)
        except OSError:
            pass


_adopt_legacy()


# ---------------------------------------------------------------- token
def url_set():
    return bool(BASE)


def token_present():
    return os.path.exists(TOKEN_PATH)


def _token():
    """The Bearer token, read fresh from the file. Only ever used for the
    Authorization header; never logged or passed to the UI."""
    try:
        with open(TOKEN_PATH) as f:
            return f.read().strip()
    except OSError:
        return None


# ---------------------------------------------------------------- real HTTP
def _request(path, method="GET", payload=None, timeout=6):
    """One REST call to Vikunja. Returns parsed JSON (list or dict, or {}).
    TLS verification is off so a server with a self-signed or private-CA
    certificate works."""
    if not BASE:
        raise RuntimeError(NEED_URL)
    tok = _token()
    if not tok:
        raise RuntimeError("no token at %s" % TOKEN_PATH)
    body = json.dumps(payload).encode() if payload is not None else None
    url = BASE + API + path
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", "Bearer " + tok)
    req.add_header("Content-Type", "application/json")
    ctx = cp0.tls_context(url) if cp0 else (ssl.create_default_context() if url.startswith("https://") else None)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


# ---------------------------------------------------------------- local files
def _load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save_json(path, obj):
    """Write via a temp file so a crash never leaves half a queue. Raises
    OSError when it can't be written: a queued write must never look saved
    when it isn't."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        with open(tmp, "w") as f:
            json.dump(obj, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- queue
def _queue_load():
    """Queued writes, order preserved: task ids (done, de-duplicated) and add
    entries (dicts). Anything else is junk and skipped."""
    q = _load_json(QUEUE_PATH, [])
    seen, out = set(), []
    for x in q if isinstance(q, list) else []:
        if isinstance(x, dict):
            if isinstance(x.get("add"), str) and x["add"].strip() and isinstance(x.get("tmp"), int):
                out.append(x)
            continue
        if isinstance(x, bool):
            continue
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if i > 0 and i not in seen:
            seen.add(i)
            out.append(i)
    return out


# The GUI writes the queue from its main thread (a quick, durable note) while
# its worker thread syncs it, and the CLI may run at the same time; every
# read-modify-write holds _queue_locked() (a thread lock plus a file lock).
_QLOCK = threading.RLock()
_QHOLD = {"depth": 0, "fd": None}


@contextlib.contextmanager
def _queue_locked():
    with _QLOCK:
        if _QHOLD["depth"] == 0:
            os.makedirs(os.path.dirname(QUEUE_PATH) or ".", exist_ok=True)
            fd = os.open(QUEUE_PATH + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError:
                os.close(fd)
                raise
            _QHOLD["fd"] = fd
        _QHOLD["depth"] += 1
        try:
            yield
        finally:
            _QHOLD["depth"] -= 1
            if _QHOLD["depth"] == 0:
                os.close(_QHOLD["fd"])      # closing drops the flock
                _QHOLD["fd"] = None


@contextlib.contextmanager
def _flush_lock():
    """Only one flush at a time across the GUI and CLI, so an add is never
    sent twice. Yields False (without waiting) if another flush is running."""
    fd = None
    try:
        os.makedirs(os.path.dirname(QUEUE_PATH) or ".", exist_ok=True)
        fd = os.open(QUEUE_PATH + ".flush", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        if fd is not None:
            os.close(fd)
        yield False
        return
    try:
        yield True
    finally:
        os.close(fd)


def _queue_save(entries):
    _save_json(QUEUE_PATH, list(entries))


def _queue_add(task_id):
    with _queue_locked():
        q = _queue_load()
        if task_id not in q:
            q.append(task_id)
            _queue_save(q)


def _queue_remove(task_id):
    with _queue_locked():
        q = _queue_load()
        if task_id in q:
            _queue_save([e for e in q if e != task_id])


def _queued_adds():
    return [e for e in _queue_load() if isinstance(e, dict)]


def _live(e):
    """A queued write still waiting to go (not an add the server refused)."""
    return not (isinstance(e, dict) and e.get("failed"))


def pending_ids():
    """Task ids queued as done but not yet synced."""
    if FAKE:
        return set(_fake_queue)
    return {e for e in _queue_load() if isinstance(e, int)}


def pending_count():
    """Every queued write still waiting to sync (dones and adds; refused adds
    are counted by failed_count instead)."""
    if FAKE:
        return len(_fake_queue) + len(_fake_adds_q)
    return sum(1 for e in _queue_load() if _live(e))


def failed_count():
    """Adds the server refused, kept so they aren't silently lost."""
    if FAKE:
        return 0
    return sum(1 for e in _queue_load() if not _live(e))


def _new_tmp(used):
    """A placeholder id (< 0) not already in the queue."""
    while True:
        tmp = -(secrets.randbelow(10 ** 12) + 1)
        if tmp not in used:
            return tmp


def queue_done(task_id):
    """Note a mark-done on disk without touching the network; flush() sends
    it. A negative id is a queued add, which is simply dropped instead.
    Returns the pending count."""
    task_id = int(task_id)
    if task_id < 0:
        _drop_add(task_id)
    elif FAKE:
        if task_id not in _fake_queue:
            _fake_queue.append(task_id)
    else:
        _queue_add(task_id)
    return pending_count()


def queue_new(title, project_id):
    """Note a new task on disk without touching the network; flush() creates
    it. Returns a placeholder task whose id is a negative tmp id."""
    title = " ".join((title or "").split())
    if not title:
        raise ValueError("empty title")
    if FAKE:
        tmp = _new_tmp({e["tmp"] for e in _fake_adds_q})
        entry = {"add": title, "project_id": project_id, "tmp": tmp}
        _fake_adds_q.append(entry)
    else:
        with _queue_locked():           # raises OSError if it can't be saved
            q = _queue_load()
            tmp = _new_tmp({e["tmp"] for e in q if isinstance(e, dict)})
            entry = {"add": title, "project_id": project_id, "tmp": tmp}
            q.append(entry)
            _queue_save(q)
    return {"id": tmp, "title": title, "project_id": project_id, "project": "",
            "due": "", "labels": [], "done": False, "pending": True, "note": False,
            "repeat": False, "priority": 0}


def flush(timeout=4, retry_failed=False):
    """Send every queued write. Sending done twice is harmless. A done for a
    task deleted on the server (404) or no longer ours (403) is dropped. An
    add the server refuses (400/403/404) is kept, marked failed, and only
    resent when retry_failed=True (an explicit refresh). Returns
    {"synced": n, "left": n, "failed": n, "created": {tmp: task}}, where
    created maps each queued add's tmp id to the task the server made."""
    if FAKE:
        return _fake_flush()
    out = {"synced": 0, "left": 0, "failed": 0, "created": {}}
    with _flush_lock() as mine:
        if not mine:                    # another process is flushing right now
            out["left"], out["failed"], out["busy"] = pending_count(), failed_count(), True
            return out
        with _queue_locked():
            q = _queue_load()
        if not q:
            return out
        done, refused = set(), {}
        for e in q:
            if not _live(e) and not retry_failed:
                continue
            try:
                if isinstance(e, dict):
                    raw = _create(e["add"], e.get("project_id"), timeout=timeout)
                    out["created"][e["tmp"]] = _shape(raw, {}, set())
                else:
                    _mark_done(e, timeout=timeout)
                done.add(_qkey(e))
                out["synced"] += 1
            except urllib.error.HTTPError as err:
                if isinstance(e, dict) and err.code in (400, 403, 404):
                    refused[_qkey(e)] = "server refused it (%d)" % err.code
                elif not isinstance(e, dict) and err.code in (404, 403):
                    done.add(_qkey(e))  # the task is gone: nothing left to mark
            except Exception:  # noqa: BLE001  (offline or timeout: keep it)
                break          # the server is gone; don't wait out a timeout per entry
        with _queue_locked():  # re-read: more may have been queued while we were sending
            left = []
            for e in _queue_load():
                k = _qkey(e)
                if k in done:
                    continue
                if k in refused:
                    e = dict(e, failed=refused[k])
                left.append(e)
            _queue_save(left)
    out["left"] = sum(1 for e in left if _live(e))
    out["failed"] = len(left) - out["left"]
    return out


def _qkey(e):
    return ("add", e["tmp"]) if isinstance(e, dict) else e


# ---------------------------------------------------------------- sample backend
def _rel(days):
    """A sample due date `days` from today (the demo never goes stale)."""
    d = datetime.date.today() + datetime.timedelta(days=days)
    return d.isoformat() + "T17:00:00Z"


_FAKE_PROJECTS = {1: "Inbox", 7: "Home", 9: "Workshop", 12: "Reading"}
_FAKE_DEFAULT = 1
_FAKE_TASKS = [
    {"id": 101, "project_id": 1, "title": "Reply to the parts supplier", "due": -3,
     "labels": [{"title": "errand"}]},
    {"id": 102, "project_id": 1, "title": "Renew the domain", "due": 0, "labels": []},
    {"id": 103, "project_id": 1, "title": "Book the bike service", "due": 1, "labels": []},
    {"id": 104, "project_id": 1, "title": "Scan the receipts from the trip", "due": None, "labels": []},
    {"id": 201, "project_id": 7, "title": "Descale the espresso machine", "due": None,
     "labels": [{"title": "home-assistant"}]},
    {"id": 202, "project_id": 7, "title": "Change the HVAC filter", "due": -9,
     "labels": [{"title": "home-assistant"}], "description": "<p>20x25x1, MERV 11</p>"},
    {"id": 203, "project_id": 7, "title": "Fix the drip in the bathroom sink", "due": 4, "labels": []},
    {"id": 204, "project_id": 7, "title": "Water the plants", "due": 0, "labels": [],
     "repeat_after": 259200},
    {"id": 301, "project_id": 9, "title": "Draft the field-hat BOM", "due": 2,
     "labels": [{"title": "hardware"}]},
    {"id": 302, "project_id": 9, "title": "Order the LoRa antennas", "due": None,
     "labels": [{"title": "hardware"}]},
    {"id": 303, "project_id": 9, "title": "Write the README and the install notes for the field hat, "
     "with photos of every step", "due": None, "labels": []},
    {"id": 304, "project_id": 9, "title": "Reflow the spare ESP32 boards", "due": 12, "labels": []},
    {"id": 305, "project_id": 9, "title": "Label the parts drawers", "due": None, "labels": []},
    {"id": 401, "project_id": 12, "title": "Finish the Vikunja API chapter", "due": None,
     "labels": [{"title": "study"}]},
    {"id": 402, "project_id": 12, "title": "Return the library books", "due": 5, "labels": []},
]
_fake_done = set()          # sample ids marked done and synced
_fake_queue = []            # sample ids queued while simulating offline
_fake_adds_q = []           # sample adds queued while simulating offline
_fake_added = []            # sample adds that "reached the server"
_fake_next = [900]


def _fake_raw(t):
    r = {"id": t["id"], "project_id": t["project_id"], "title": t["title"], "done": False,
         "due_date": _rel(t["due"]) if t.get("due") is not None else _ZERO_DATE,
         "labels": t.get("labels") or [], "description": t.get("description", ""),
         "repeat_after": t.get("repeat_after", 0), "priority": 0}
    return r


def _fake_flush():
    global _fake_queue, _fake_adds_q
    if OFFLINE:
        return {"synced": 0, "left": len(_fake_queue) + len(_fake_adds_q), "failed": 0, "created": {}}
    out = {"synced": len(_fake_queue) + len(_fake_adds_q), "left": 0, "failed": 0, "created": {}}
    _fake_done.update(_fake_queue)
    for e in _fake_adds_q:
        raw = _fake_create(e["add"], e["project_id"])
        out["created"][e["tmp"]] = _shape(raw, dict(_FAKE_PROJECTS), set())
    _fake_queue, _fake_adds_q = [], []
    return out


def _fake_create(title, pid):
    _fake_next[0] += 1
    t = {"id": _fake_next[0], "project_id": pid, "title": title, "due": None, "labels": []}
    _fake_added.append(t)
    return _fake_raw(t)


def _fake_tasks():
    return [_fake_raw(t) for t in _FAKE_TASKS + _fake_added if t["id"] not in _fake_done]


# ---------------------------------------------------------------- shaping
def _due(task):
    raw = task.get("due_date") or ""
    if not raw or raw.startswith("0001-01-01"):
        return ""
    return _local_date(raw)


def _local_date(raw):
    """Vikunja sends due dates in UTC ("...Z") or with an offset; the day that
    matters is the device's local one."""
    try:
        d = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if d.tzinfo is not None:
            d = d.astimezone()
        return d.date().isoformat()
    except ValueError:
        return raw[:10]


def _labels(task):
    return [l.get("title", "") for l in (task.get("labels") or []) if l.get("title")]


def _shape(task, projects, pend):
    tid = task.get("id")
    return {
        "id": tid,
        "title": " ".join((task.get("title") or "(untitled)").split()),
        "project_id": task.get("project_id", 0),
        "project": projects.get(task.get("project_id", 0), "Other"),
        "due": _due(task),
        "labels": _labels(task),
        "done": bool(task.get("done")),
        "pending": tid in pend,
        "note": bool((task.get("description") or "").replace("<p></p>", "").strip()),
        "repeat": bool(task.get("repeat_after") or task.get("repeat_mode")),
        "priority": task.get("priority") or 0,
    }


def _sort_tasks(tasks):
    """Dated tasks first (overdue and soonest at the top), then undated A to Z."""
    def key(t):
        due = t.get("due") or ""
        title = (t.get("title") or "").lower()
        return (0, due, title) if due else (1, "", title)
    return sorted(tasks, key=key)


def _group(tasks):
    """Group by project. Projects keep first-seen order after the due-date sort,
    so the project with the most urgent task comes first."""
    tasks = _sort_tasks(tasks)
    order, buckets = [], {}
    for t in tasks:
        pid = t["project_id"]
        if pid not in buckets:
            buckets[pid] = []
            order.append(pid)
        buckets[pid].append(t)
    return [(buckets[p][0]["project"], buckets[p]) for p in order]


def _build(raw, projects, default_pid, ok, error, stale):
    """The dict the UI and CLI read. Tasks queued as done are left out (they
    are done as far as you're concerned); queued adds show as pending tasks."""
    pend = pending_ids()
    tasks = [_shape(t, projects, pend) for t in raw]
    tasks = [t for t in tasks if not t["pending"]]
    adds = _fake_adds_q if FAKE else _queued_adds()
    for e in adds:
        pid = e.get("project_id") or default_pid
        tasks.append({"id": e["tmp"], "title": e["add"], "project_id": pid,
                      "project": projects.get(pid, "Other"), "due": "", "labels": [],
                      "done": False, "pending": True, "note": False, "repeat": False,
                      "priority": 0, "failed": e.get("failed") or ""})
    return {"ok": ok, "error": error, "stale": stale, "pending": pending_count(),
            "failed": failed_count(),
            "groups": _group(tasks), "projects": projects, "default_project": default_pid}


def _empty(ok, error):
    return {"ok": ok, "error": error, "stale": False, "pending": pending_count(),
            "failed": failed_count(), "groups": [], "projects": {}, "default_project": None}


# ---------------------------------------------------------------- public API
def fetch(retry_failed=False):
    """Flush the queue (resending refused adds too when retry_failed), then
    read open tasks. Returns:
        {"ok": bool, "error": str|None, "stale": bool, "pending": int,
         "groups": [(project_name, [task,...]), ...],
         "projects": {id: name}, "default_project": id|None}
    Each task is a shaped dict (see _shape). When the server can't be reached,
    the last cached list is returned (stale=True) so tasks can still be marked
    done offline."""
    if DEMO_SETUP or DEMO_EMPTY:
        return _empty(True, None)
    if DEMO_ERROR:
        return _empty(False, "connection timed out")
    if not FAKE and not BASE:
        return _empty(False, NEED_URL)

    fl = flush(retry_failed=retry_failed)

    if FAKE:
        if OFFLINE and os.environ.get("CP0_DEMO_STALE") == "1":
            d = _build(_fake_tasks(), dict(_FAKE_PROJECTS), _FAKE_DEFAULT,
                       False, "can't reach the server", True)
        else:
            d = _build(_fake_tasks(), dict(_FAKE_PROJECTS), _FAKE_DEFAULT, True, None, False)
        d["created"] = fl["created"]
        return d

    try:
        projects = _projects()
        raw = _all_open_tasks()
        dflt = _default_project(projects)
        try:
            _save_json(CACHE_PATH, {"projects": {str(k): v for k, v in projects.items()},
                                    "default_project": dflt, "tasks": raw,
                                    "at": int(time.time())})
        except OSError:
            pass                        # only the offline copy is missed
        d = _build(raw, projects, dflt, True, None, False)
    except Exception as e:  # noqa: BLE001
        d = cached() or _empty(False, _friendly(e))
        d["error"] = _friendly(e)
    d["created"] = fl["created"]
    return d


def cached():
    """The last list fetched, from disk, without touching the network (so the
    app can show something the moment it opens). None if there's no cache."""
    if FAKE or DEMO_SETUP or DEMO_EMPTY or DEMO_ERROR or not BASE:
        return None
    c = _load_json(CACHE_PATH, None)
    if not isinstance(c, dict) or not isinstance(c.get("tasks"), list):
        return None
    projects = {}
    for k, v in (c.get("projects") or {}).items():
        try:
            projects[int(k)] = v
        except ValueError:
            pass
    d = _build(c["tasks"], projects, c.get("default_project"), False, None, True)
    d["cached_at"] = c.get("at")
    return d


def _projects():
    """id -> title for every project that isn't archived."""
    data = _request("/projects")
    out = {}
    for p in data if isinstance(data, list) else []:
        if not p.get("is_archived") and p.get("id", 0) > 0:     # < 0 are saved filters
            out[p.get("id")] = p.get("title", "Project %s" % p.get("id"))
    return out


def _default_project(projects):
    """The project new tasks go to: the user's default in Vikunja, else one
    called Inbox, else the first."""
    try:
        u = _request("/user")
        pid = ((u or {}).get("settings") or {}).get("default_project_id")
        if pid and pid in projects:
            return pid
    except Exception:  # noqa: BLE001
        pass
    for pid, name in projects.items():
        if name.strip().lower() == "inbox":
            return pid
    return next(iter(projects), None)


def _all_open_tasks():
    """Every open task across all projects, following pages to the end
    (Vikunja returns at most 50 per page). A page with nothing new stops it,
    in case a server ignores the page number."""
    out, seen, page = [], set(), 1
    while True:
        q = "filter=done=false&per_page=50&page=%d" % page
        batch = _request("/tasks?" + q)
        if not isinstance(batch, list) or not batch:
            break
        new = 0
        for t in batch:
            tid = t.get("id") if isinstance(t, dict) else None
            if tid is None or tid in seen:
                continue
            seen.add(tid)
            out.append(t)
            new += 1
        if not new:
            break
        if len(batch) < 50:
            break
        page += 1
    return out


def _mark_done(task_id, timeout=6):
    """POST /tasks/<id> replaces the whole task: a body of just {"done": true}
    clears the description, due date, priority and repeat (checked against
    Vikunja 2.8). So read the task, flip done, and send all of it back. A
    repeating task comes back open with its next due date; Vikunja does that."""
    task = _request("/tasks/%d" % task_id, timeout=timeout)
    if not isinstance(task, dict) or not task.get("id"):
        raise RuntimeError("bad task %d" % task_id)
    task["done"] = True
    return _request("/tasks/%d" % task_id, "POST", task, timeout=timeout)


def _create(title, project_id, timeout=6):
    if not project_id:
        raise urllib.error.HTTPError("", 400, "no project", None, None)
    return _request("/projects/%d/tasks" % int(project_id), "PUT",
                    {"title": title}, timeout=timeout)


def complete(task_id):
    """Mark one task done now (the CLI's path). The id is queued on disk
    first, so a request cut short still syncs later. Returns 'synced' (the
    server has it), 'queued' (offline or failed, kept for the next flush) or
    'gone' (deleted on the server). A negative id is a queued add: dropped."""
    task_id = int(task_id)
    if task_id < 0:
        _drop_add(task_id)
        return "synced"
    if FAKE:
        if OFFLINE:
            if task_id not in _fake_queue:
                _fake_queue.append(task_id)
            return "queued"
        _fake_done.add(task_id)
        return "synced"
    _queue_add(task_id)
    try:
        _mark_done(task_id)
        _queue_remove(task_id)
        return "synced"
    except urllib.error.HTTPError as e:
        if e.code in (404, 403):
            _queue_remove(task_id)
            return "gone"
        return "queued"
    except Exception:  # noqa: BLE001
        return "queued"


def _drop_add(tmp):
    global _fake_adds_q
    if FAKE:
        _fake_adds_q = [e for e in _fake_adds_q if e["tmp"] != tmp]
        return
    with _queue_locked():
        _queue_save([e for e in _queue_load() if _qkey(e) != ("add", tmp)])


def add(title, project_id):
    """Create a task now (the CLI's path). Returns ('synced', task),
    ('queued', placeholder) (syncs on a later flush) or ('failed',
    placeholder) (the server refused it; kept in the queue, marked failed)."""
    holder = queue_new(title, project_id)
    created = flush()["created"]
    if holder["id"] in created:
        return "synced", created[holder["id"]]
    for e in _queue_load():
        if isinstance(e, dict) and e.get("tmp") == holder["id"] and e.get("failed"):
            holder["failed"] = e["failed"]
            return "failed", holder
    return "queued", holder


def _friendly(e):
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (401, 403):
            return "token rejected (%d)" % e.code
        return "Vikunja error %s" % e.code
    return "can't reach the server"
