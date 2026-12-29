#!/usr/bin/env python3
"""Sure client for the spend app. No UI code.

Reads transactions from a Sure server and sums them up: what was spent this
week or month, a per-day trend, and the recent ledger. Read-only; it never
writes a transaction.

Sure tags each transaction with `classification` (expense or income) and marks
transfers with a `transfer` object. Spending counts expenses only, so moving
money between your own accounts doesn't inflate the total. Amounts come from
`amount_cents`, an unsigned integer, so no currency strings are parsed.

main.py (GUI) and cli.py (JSON) import this. The API key never reaches the UI.

Configuration:
  SPEND_URL in ~/.config/cp0/settings (or env CP0_SPEND_URL), e.g.
  https://sure.example.com. The API key goes in ~/.config/cp0/tokens/sure-key and
  is sent as the X-Api-Key header.

Sample data (one week) is used when CP0_FAKE=1 or when headless without
CP0_REAL=1. Preview switches: CP0_DEMO_SETUP=1, CP0_DEMO_ERROR=1.
"""
import datetime
import json
import os
import ssl
import urllib.error
import urllib.request

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = True


def _setting(name):
    if cp0 is not None and hasattr(cp0, "setting"):
        return cp0.setting(name)
    return os.environ.get("CP0_" + name)


# New installs keep tokens in ~/.config/cp0/tokens/; ~/.config/homelab/ is the older spot.
TOKEN_PATH = next((p for p in map(os.path.expanduser, ("~/.config/cp0/tokens/sure-key", "~/.config/homelab/sure-key"))
                   if os.path.exists(p)), os.path.expanduser("~/.config/cp0/tokens/sure-key"))
URL_KEY = "SPEND_URL"
BASE = (_setting(URL_KEY) or "").rstrip("/")
NEED_URL = "set %s in ~/.config/cp0/settings" % URL_KEY
API = "/api/v1"

DEMO_SETUP = os.environ.get("CP0_DEMO_SETUP") == "1"
DEMO_ERROR = os.environ.get("CP0_DEMO_ERROR") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()


# ---------------------------------------------------------------- key / http
def url_set():
    return bool(BASE)


def token_present():
    return os.path.exists(TOKEN_PATH)


def _key():
    """The Sure API key, read fresh. Only used for the X-Api-Key header; never
    logged or passed to the UI."""
    try:
        with open(TOKEN_PATH) as f:
            return f.read().strip()
    except OSError:
        return None


def _request(path, timeout=8):
    if not BASE:
        raise RuntimeError(NEED_URL)
    key = _key()
    if not key:
        raise RuntimeError("no Sure key at %s" % TOKEN_PATH)
    req = urllib.request.Request(BASE + API + path, method="GET")
    req.add_header("X-Api-Key", key)          # Sure uses X-Api-Key, not Bearer
    # Certificates are checked (private CA: system store or TLS_CA_FILE; see cp0.tls_context).
    ctx = cp0.tls_context(BASE) if cp0 else (ssl.create_default_context() if BASE.startswith("https://") else None)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


# ---------------------------------------------------------------- shaping
def _is_transfer(t):
    return bool(t.get("transfer")) or t.get("classification") == "transfer"


def _kind(t):
    if _is_transfer(t):
        return "transfer"
    return t.get("classification") or "expense"


def _shape(t):
    cat = t.get("category")
    acct = t.get("account") or {}
    mer = t.get("merchant")
    return {
        "id": t.get("id"),
        "date": (t.get("date") or "")[:10],
        "name": t.get("name") or (mer or {}).get("name") or "(unnamed)",
        "cents": int(t.get("amount_cents") or 0),
        "kind": _kind(t),
        "category": cat.get("name") if isinstance(cat, dict) else None,
        "account": acct.get("name") if isinstance(acct, dict) else None,
        "account_type": acct.get("account_type") if isinstance(acct, dict) else None,
        "notes": t.get("notes") or "",
    }


def _period_range(period, today=None):
    today = today or datetime.date.today()
    if period == "month":
        return today.replace(day=1), today
    return today - datetime.timedelta(days=today.weekday()), today   # Monday..today


def _label(period, start, end):
    if period == "month":
        return start.strftime("%B")
    return "this week"


def _fetch_txns(start, end):
    out, page = [], 1
    while True:
        q = "start_date=%s&end_date=%s&per_page=100&page=%d" % (start, end, page)
        d = _request("/transactions?" + q)
        batch = (d.get("transactions") if isinstance(d, dict) else d) or []
        if not batch:
            break
        out.extend(batch)
        if len(batch) < 100:
            break
        page += 1
        if page > 30:
            break
    return out


def _friendly(e):
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (401, 403):
            return "key rejected (%d)" % e.code
        return "Sure error %s" % e.code
    return "can't reach the server"


# ---------------------------------------------------------------- public API
def summary(period="week"):
    """Totals for a period:
        {"ok","setup","error","period","label","start","end",
         "spent"(cents),"income"(cents),"count","daily"[cents...],"txns"[shaped]}
    """
    if not FAKE and not url_set():
        return {"ok": False, "setup": "url", "error": NEED_URL, "period": period, "txns": []}
    if DEMO_SETUP or (not FAKE and not token_present()):
        return {"ok": True, "setup": True, "period": period, "txns": []}
    if DEMO_ERROR:
        return {"ok": False, "setup": False, "error": "connection timed out",
                "period": period, "txns": []}
    if FAKE:
        return _fake_summary(period)
    try:
        start, end = _period_range(period)
        shaped = [_shape(t) for t in _fetch_txns(start, end)]
        # Investment-account activity (dividends, reinvestments, buys) isn't
        # spending, so leave it out of the total and the ledger.
        shaped = [s for s in shaped if s.get("account_type") != "investment"]
        exp = [s for s in shaped if s["kind"] == "expense"]
        inc = [s for s in shaped if s["kind"] == "income"]
        ndays = (end - start).days + 1
        daily = [0] * ndays
        for s in exp:
            try:
                i = (datetime.date.fromisoformat(s["date"]) - start).days
                if 0 <= i < ndays:
                    daily[i] += s["cents"]
            except ValueError:
                pass
        shown = [s for s in shaped if s["kind"] in ("expense", "income")]
        shown.sort(key=lambda s: s["date"], reverse=True)
        return {"ok": True, "setup": False, "error": None, "period": period,
                "label": _label(period, start, end), "start": str(start), "end": str(end),
                "spent": sum(s["cents"] for s in exp), "income": sum(s["cents"] for s in inc),
                "count": len(exp), "daily": daily, "txns": shown}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "setup": False, "error": _friendly(e),
                "period": period, "txns": []}


# ---------------------------------------------------------------- sample data
_FAKE = [
    ("2026-12-06", "Whole Foods Market", 4731, "expense", "Groceries", "Amex Gold"),
    ("2026-12-06", "Corner Coffee", 580, "expense", "Coffee", "Amex Gold"),
    ("2026-12-05", "Mouser Electronics", 13820, "expense", "Hardware", "Business Checking"),
    ("2026-12-05", "Refund - Returns", 2299, "income", "Shopping", "Amex Gold"),
    ("2026-12-04", "City Power", 8412, "expense", "Utilities", "Chase Checking"),
    ("2026-12-03", "Spotify", 1199, "expense", "Subscriptions", "Amex Gold"),
    ("2026-12-02", "Trader Joe's", 3644, "expense", "Groceries", "Amex Gold"),
    ("2026-12-02", "Metro Transit", 290, "expense", "Transit", "Chase Checking"),
    ("2026-12-01", "Paycheck", 212534, "income", "Income", "Chase Checking"),
    ("2026-12-01", "Netflix", 1549, "expense", "Subscriptions", "Amex Gold"),
]


def _fake_summary(period):
    today = datetime.date(2026, 12, 6)
    start, end = _period_range(period, today)
    shaped = [{"id": "fake-%d" % i, "date": d, "name": n, "cents": c, "kind": k,
               "category": cat, "account": ac, "notes": ""}
              for i, (d, n, c, k, cat, ac) in enumerate(_FAKE)
              if start <= datetime.date.fromisoformat(d) <= end]
    exp = [s for s in shaped if s["kind"] == "expense"]
    inc = [s for s in shaped if s["kind"] == "income"]
    ndays = (end - start).days + 1
    daily = [0] * ndays
    for s in exp:
        i = (datetime.date.fromisoformat(s["date"]) - start).days
        if 0 <= i < ndays:
            daily[i] += s["cents"]
    shaped.sort(key=lambda s: s["date"], reverse=True)
    return {"ok": True, "setup": False, "error": None, "period": period,
            "label": _label(period, start, end), "start": str(start), "end": str(end),
            "spent": sum(s["cents"] for s in exp), "income": sum(s["cents"] for s in inc),
            "count": len(exp), "daily": daily, "txns": shaped}
