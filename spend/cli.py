#!/usr/bin/env python3
"""spend JSON CLI. Uses sure.py (the Sure client); the GUI is not run. Read-only.
Prints one JSON object. Exit status: 0 ok, 1 failure, 2 not configured.

    cp0-spend summary [--period week|month]    # totals and recent ledger
    cp0-spend selftest                         # offline checks on sample data

CP0_HEADLESS=1 and CP0_REAL=1 are set so it talks to the server without a
screen. Needs SPEND_URL in ~/.config/cp0/settings and a key in
~/.config/cp0/tokens/sure-key.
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


def _load():
    spec = importlib.util.spec_from_file_location("sure_mod", os.path.join(_HERE, "sure.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def cmd_summary(a):
    su = _load()
    if not su.FAKE and not su.url_set():
        print(su.NEED_URL, file=sys.stderr)
        sys.exit(2)
    d = su.summary(a.period)
    d["spent_dollars"] = round(d.get("spent", 0) / 100.0, 2)
    d["income_dollars"] = round(d.get("income", 0) / 100.0, 2)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


def cmd_selftest(_a):
    """Checks on transaction shaping, period ranges and totals. Runs on the
    sample data, so it needs no server or key."""
    import datetime
    os.environ["CP0_FAKE"] = "1"
    su = _load()
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # classification
    ck("transfer detected", su._is_transfer({"classification": "transfer"}))
    ck("kind income", su._kind({"classification": "income"}) == "income")
    ck("kind defaults expense", su._kind({}) == "expense")
    ck("kind transfer", su._kind({"transfer": True}) == "transfer")

    # shaping a raw Sure transaction
    s = su._shape({"id": 9, "date": "2026-12-06T10:00:00Z", "amount_cents": 4731,
                   "merchant": {"name": "Whole Foods"}, "category": {"name": "Groceries"}})
    ck("shape date trimmed", s["date"] == "2026-12-06")
    ck("shape cents int", s["cents"] == 4731 and isinstance(s["cents"], int))
    ck("shape name fallback", su._shape({"merchant": {"name": "X"}})["name"] == "X")

    # period ranges
    start, end = su._period_range("month", datetime.date(2026, 12, 15))
    ck("month starts day 1", start == datetime.date(2026, 12, 1) and end == datetime.date(2026, 12, 15))
    wstart, wend = su._period_range("week", datetime.date(2026, 12, 15))
    ck("week starts monday", (wend - wstart).days == datetime.date(2026, 12, 15).weekday())

    # sample totals add up
    d = su.summary("week")
    ck("summary ok", d["ok"] and not d.get("setup"))
    ck("spent == sum(daily)", d["spent"] == sum(d["daily"]))
    ck("daily length == span", len(d["daily"]) == (datetime.date.fromisoformat(d["end"]) -
                                                   datetime.date.fromisoformat(d["start"])).days + 1)
    ck("count matches expenses", d["count"] == sum(1 for t in d["txns"] if t["kind"] == "expense"))
    ck("income present", d["income"] > 0)
    ck("txns sorted desc", all(d["txns"][i]["date"] >= d["txns"][i + 1]["date"]
                               for i in range(len(d["txns"]) - 1)))

    passed = sum(1 for c in checks if c["ok"])
    print(json.dumps({"ok": passed == len(checks), "passed": passed,
                      "total": len(checks), "checks": checks}))
    sys.exit(0 if passed == len(checks) else 1)


def main():
    p = argparse.ArgumentParser(prog="cp0-spend", description="Sure spending as JSON (read-only)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("summary", help="totals and recent ledger")
    sp.add_argument("--period", choices=("week", "month"), default="week")
    sub.add_parser("selftest", help="offline checks on sample data")
    a = p.parse_args()
    try:
        {"summary": cmd_summary, "selftest": cmd_selftest}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
