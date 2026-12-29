#!/usr/bin/env python3
"""status: this CardputerZero at a glance. Battery, cpu, ram and SD card,
network, what's plugged in, and the state of the system.

  overview  six bordered panels: power, compute, network, hardware, system, and
            the warnings behind the verdict in the title (`ok`, `2 warn`).
  1-5       one detail page per section. left/right step pages, esc goes back.

Arrows move the selection on the overview, enter opens it, r re-reads now.
sysfs and one `iw` call run every 3 s; tailscale, systemctl and gear every 30 s.
Both run in a background thread, and only while the app is open. The data
comes from status.py, which also documents the optional settings.

Preview (sample data):
    tools/cp0-preview apps/status --no-net "wait:1 1 wait:1 right right right right esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import status as st

W, H = cp0.W, cp0.H
FAST_EVERY, SLOW_EVERY = 3.0, 30.0
NAMES = ("power", "compute", "network", "hardware", "system")

HELP = (
    "status shows the health of this Cardputer.\n\n"
    "The overview has a panel per section. A filled square means fine. A "
    "hollow one means something there needs a look, and WARN lists what. The "
    "title says ok or how many warnings.\n\n"
    "esc goes back, or quits from the overview.\n\n"
    "Battery, cpu and wifi refresh every 3 s. Tailscale, systemd, apt and "
    "the hardware scan refresh every 30 s. The update count is from the "
    "update engine's last check, so nothing is fetched.\n\n"
    "Optional, in ~/.config/cp0/settings:\n"
    "STATUS_PING  a tailnet machine to probe\n"
    "STATUS_FORK  your gh0st version tag\n"
    "STATUS_HOLDS  apt packages kept on hold"
)

KEYS = [("1-5", "open power, compute, network, hardware, system"),
        ("enter", "open the selected panel (WARN opens the first warning)"),
        ("arrows", "move on the overview; previous / next page inside"),
        ("tab/space", "next page (inside a page)"),
        ("r", "read everything again now")]


# ---------------------------------------------------------------- formatting
def dur(s):
    if s is None:
        return "--"
    s = int(s)
    d, h, m = s // 86400, (s % 86400) // 3600, (s % 3600) // 60
    if d:
        return "%dd%dh" % (d, h)
    if h:
        return "%dh%02d" % (h, m)
    return "%dm" % max(1, m) if s >= 60 else "%ds" % s


def ago(s):
    return "--" if s is None else dur(s) + " ago"


def gb(v):
    return "--" if v is None else ("%.0fG" % v if v >= 10 else "%.1fG" % v)


def short_ver(v):
    """Split a gh0st version into (version, build). A fork tag after the '+'
    stays with the version: '0.7.2+myfork.text.2026' -> ('0.7.2+myfork', 'text.2026')."""
    if not v:
        return "--", ""
    head, _, tail = v.partition("+")
    tag, _, rest = tail.partition(".")
    if tag and not tag[0].isdigit():
        return head + "+" + tag, rest
    return head, tail


# ---------------------------------------------------------------- data
class Collector:
    """Holds the latest tiers; refreshes them off the draw loop."""

    def __init__(self, app):
        self.app = app
        self.f = st.fast()
        self.s = None
        self.t_fast = time.time()
        self.t_slow = 0.0
        self.jobs = {}
        self.version = 0

    def _kick(self, tier, fn):
        job = self.jobs.get(tier)
        if job is None or job["done"]:
            self.jobs[tier] = self.app.background(fn)

    def tick(self, force=False):
        now = time.time()
        if force or now - self.t_fast >= FAST_EVERY:
            self.t_fast = now
            self._kick("fast", st.fast)
        if force or (self.s is None and "slow" not in self.jobs) or now - self.t_slow >= SLOW_EVERY:
            self.t_slow = now
            self._kick("slow", st.slow)
        changed = False
        for tier, job in list(self.jobs.items()):
            if job["done"]:
                if "result" in job:
                    if tier == "fast":
                        self.f = job["result"]
                    else:
                        self.s = job["result"]
                    changed = True
                del self.jobs[tier]
        if changed:
            self.version += 1
        return changed

    @property
    def busy(self):
        return "slow" in self.jobs and self.s is None

    def snap(self):
        return st.merge(self.f, self.s)


# ---------------------------------------------------------------- overview
COLS = (6, 162)
ROWS = (33, 75, 117)
PW, PH = 152, 36


def _cell(i):
    return COLS[i % 2], ROWS[i // 2]


def _lines(app, x, y, a, b):
    """The two readout lines inside an overview panel."""
    if a:
        app.text(x, y, a, size=11)
    if b:
        app.text(x, y + 15, b, size=10, color=cp0.MID)


def ov_power(app, x, y, p):
    if not p.get("present"):
        _lines(app, x, y, "no battery", "")
        return
    pct = p.get("pct") or 0
    app.text(x, y - 1, "%d%%" % pct, size=12, bold=True)
    s = p.get("state")
    if s == "charging":
        est, line2 = dur(p.get("time_to_full")), "charging · %.1fW" % p.get("watts", 0)
    elif s == "discharging":
        est, line2 = dur(p.get("time_to_empty")), "on battery · %.1fW" % p.get("watts", 0)
    else:
        est, line2 = s or "--", "plugged in"
    w.meter(app, x + 34, y + 3, 58, pct / 100.0, h=7)
    app.text(x, y, est, size=11, align="right", width=PW - 12)
    app.text(x, y + 15, line2, size=10, color=cp0.MID)


def ov_compute(app, x, y, c):
    cpu = c.get("cpu_pct")
    a = ("cpu %d%%" % round(cpu)) if cpu is not None else "load %.2f" % c["load"][0]
    t = c.get("temp")
    right = "%.0fC up %s" % (t, dur(c.get("uptime"))) if t is not None else "up " + dur(c.get("uptime"))
    app.text(x, y, a, size=11)
    app.text(x, y, right, size=11, align="right", width=PW - 12)
    ram = "ram %d%%" % round(100.0 * c["ram_used"] / max(1, c["ram_total"]))
    sd = "sd %s free" % gb((c.get("root") or {}).get("free_gb"))
    app.text(x, y + 15, ram, size=10, color=cp0.MID)
    app.text(x, y + 15, sd, size=10, color=cp0.MID, align="right", width=PW - 12)


def ov_network(app, x, y, n):
    wifi, lan = n.get("wifi") or {}, n.get("lan") or {}
    if wifi.get("connected"):
        a, r = "wifi " + wifi["ssid"][:9], "%sdBm" % wifi.get("dbm", "--")
    elif lan.get("link"):
        a, r = "lan " + (lan.get("ip") or "up"), ""
    else:
        a, r = "offline", ""
    app.text(x, y, a, size=11)
    if r:
        app.text(x, y, r, size=11, align="right", width=PW - 12)
    m = n.get("mesh")
    if m is None:
        b = "tailscale ..."
    elif not m.get("ts_up"):
        b = "tailscale " + m.get("ts_state", "down")
    elif m.get("ping"):
        v = m["ping"]
        b = "ts up · %s %s" % (v["name"][:9], ("%dms" % v["ms"]) if v.get("reach") else "no answer")
    else:
        b = "ts up · %d/%d peers" % (m["peers_online"], m["peers"])
    app.text(x, y + 15, b, size=10, color=cp0.MID)


def ov_hardware(app, x, y, h):
    if h is None:
        _lines(app, x, y, "scanning...", "")
        return
    plugged = [st.short_name(n) for n in h["plugged"]]
    a = ", ".join(plugged) if plugged else "nothing plugged"
    if app.text_width(a, 11) > PW - 12:
        a = "%d plugged in" % len(plugged)
    g = h.get("grove")
    b = "grove %s · %d/%d chips" % (g or "--", h["onboard_ok"], h["onboard_total"])
    _lines(app, x, y, a, b)


def ov_system(app, x, y, s):
    if s is None:
        _lines(app, x, y, "reading...", "")
        return
    ver, _tail = short_ver(s.get("gh0st"))
    u = s["updates"]
    sy = s["sync"]
    if sy.get("installed", True):
        b = "%d updates · sync %s" % (u["count"], dur(sy["ago"]) if sy.get("ago") is not None else "--")
    else:
        b = "%d updates" % u["count"]
    _lines(app, x, y, "gh0st " + ver, b)


def ov_warn(app, x, y, warns, busy):
    if busy and not warns:
        _lines(app, x, y, "checking...", "")
        return
    if not warns:
        app.text(x, y, "all clear", size=11)
        return
    shown = warns[:2]
    for i, (_sec, text) in enumerate(shown):
        yy = y + i * 15
        w.dot(app, x, yy + 3, False)
        more = " +%d" % (len(warns) - 2) if i == 1 and len(warns) > 2 else ""
        app.text(x + 11, yy, (text[:18 - len(more)] + more), size=10 if i else 11,
                 color=cp0.WHITE if i == 0 else cp0.MID)


def overview(app, snap, warns, sel, busy):
    app.title("status", right="checking" if busy and not warns else st.verdict(warns))
    draw = (ov_power, ov_compute, ov_network, ov_hardware, ov_system)
    for i, name in enumerate(NAMES):
        x, y = _cell(i)
        ok = st.section_ok(warns, name)
        if snap.get(name) is None:
            ok = None
        ix, iy = w.panel(app, x, y, PW, PH, "%d %s" % (i + 1, name.upper()), on=(sel == i), ok=ok)
        draw[i](app, ix, iy, snap.get(name))
    x, y = _cell(5)
    ix, iy = w.panel(app, x, y, PW, PH, "WARN" if not warns else "WARN %d" % len(warns),
                     on=(sel == 5), ok=None if busy and not warns else not warns)
    ov_warn(app, ix, iy, warns, busy)
    app.hint("1-5 page · r refresh · ? keys · esc")


# ---------------------------------------------------------------- detail pages
L, R, CW = 10, 166, 144                  # two field columns


def section(app, y, label):
    app.text(L, y, label, size=10, color=cp0.MID)
    app.line(L + app.text_width(label, 10) + 6, y + 7, W - 10, y + 7, cp0.DIM)


def page_power(app, p, warns):
    if not p.get("present"):
        app.text(L, 60, "no battery gauge found", size=13, color=cp0.MID)
        return
    pct = p.get("pct") or 0
    app.text(L, 27, "%d%%" % pct, size=26, bold=True)
    s = p.get("state") or "unknown"
    est = {"charging": "%s to full" % dur(p.get("time_to_full")),
           "discharging": "%s left" % dur(p.get("time_to_empty"))}.get(s, "")
    app.text(96, 31, s, size=13)
    app.text(96, 31, est, size=13, align="right", width=W - 106)
    app.text(96, 47, "%.2f W  %d mA  %.2f V" % (p.get("watts", 0), p.get("ma", 0), p.get("volts", 0)),
             size=10, color=cp0.MID)
    w.meter(app, L, 64, W - 20, pct / 100.0, h=9)
    y = 80
    temp = p.get("temp")
    w.field(app, L, y, CW, "batt temp", "%.1fC" % temp if temp is not None else "--")
    w.field(app, R, y, CW, "health", p.get("health") or "--")
    y += 15
    w.field(app, L, y, CW, "cycles", str(p.get("cycles") if p.get("cycles") is not None else "--"))
    full = p.get("mah_full")
    w.field(app, R, y, CW, "full", ("%dmAh %d%%" % (full, p.get("wear_pct") or 0)) if full else "--")
    y += 19
    section(app, y, "LOW-BATTERY GUARD")
    y += 15
    g = p.get("guard")
    if g is None:
        w.field(app, L, y, W - 20, "guard", "checking...")
        return
    w.field(app, L, y, CW, "timer", g["state"], ok=g["armed"])
    w.field(app, R, y, CW, "off at", "%d%%" % g["low"])


def _mrow(app, y, label, frac, value):
    app.text(L, y, label, size=11, color=cp0.MID)
    w.meter(app, 52, y + 3, 168, frac or 0.0, h=8, warn=0.7, bad=0.9)
    app.text(L, y, value, size=11, align="right", width=W - 20)


def page_compute(app, c, warns):
    cpu = c.get("cpu_pct")
    _mrow(app, 28, "cpu", (cpu or 0) / 100.0, "%d%%" % round(cpu) if cpu is not None else "--")
    _mrow(app, 43, "ram", c["ram_used"] / max(1, c["ram_total"]),
          "%d/%dM" % (c["ram_used"], c["ram_total"]))
    z = c.get("zram")
    if z:
        _mrow(app, 58, "zram", z["stored_mb"] / max(1, z["size_mb"]),
              "%dM x%s" % (z["stored_mb"], z.get("ratio") or "-"))
    else:
        _mrow(app, 58, "zram", 0, "none")
    st_ = c.get("swap_total") or 0
    _mrow(app, 73, "swap", (c.get("swap_used") or 0) / max(1, st_),
          "%d/%dM" % (c.get("swap_used") or 0, st_) if st_ else "none")
    r, b = c.get("root") or {}, c.get("boot") or {}
    _mrow(app, 88, "sd", r.get("pct", 0) / 100.0, "%s free" % gb(r.get("free_gb")))
    _mrow(app, 103, "boot", b.get("pct", 0) / 100.0, "%s free" % gb(b.get("free_gb")))
    t = c.get("temp")
    mhz = "%d/%dMHz" % (c["mhz"], c["mhz_max"]) if c.get("mhz") and c.get("mhz_max") else "--"
    app.text(L, 121, "%s  %s  %d cores" % ("%.1fC" % t if t is not None else "--", mhz, c.get("cores") or 0),
             size=11)
    ld = c.get("load") or [0, 0, 0]
    app.text(L, 136, "load %.2f %.2f %.2f" % tuple(ld[:3]), size=11, color=cp0.MID)
    app.text(L, 136, "up " + dur(c.get("uptime")), size=11, color=cp0.MID, align="right", width=W - 20)


def page_network(app, n, warns):
    rows = []
    wifi, lan = n.get("wifi"), n.get("lan")
    if wifi is None:
        rows.append(("wifi", "no wlan0", False))
    elif wifi.get("connected"):
        rows.append(("wifi", "%s %sdBm %sMb" % (wifi["ssid"][:12], wifi.get("dbm", "--"), wifi.get("mbit", "-")), True))
    else:
        rows.append(("wifi", "not connected", False))
    rows.append(("ip", (wifi or {}).get("ip") or "--", None))
    m = n.get("mesh")
    if m is None:
        rows.append(("tailscale", "checking...", None))
    else:
        rows.append(("tailscale", "%s %s" % (m["ts_state"], m.get("ts_ip") or ""), m["ts_up"]))
        v = m.get("ping")
        if v and not v.get("found"):
            rows.append((v["name"][:9], "not in tailnet", False))
        elif v:
            val = ("%dms %s" % (v["ms"], v["path"])) if v.get("reach") else "no answer (%s)" % (
                "online" if v.get("online") else "offline")
            rows.append((v["name"][:9], val, bool(v.get("reach"))))
        rows.append(("peers", "%d/%d online" % (m["peers_online"], m["peers"]), None))
    if lan:
        rows.append(("usb lan", "%s %s" % (lan.get("driver") or lan["name"],
                                           lan.get("ip") or ("link" if lan.get("link") else "no link")),
                     bool(lan.get("link"))))
    else:
        rows.append(("usb lan", "not plugged", False))
    bt = n.get("bt")
    if bt is None:
        val, ok = ("blocked" if n.get("bt_blocked") else "..."), None
    elif bt.get("powered") is None:
        val, ok = ("blocked" if n.get("bt_blocked") else "no bluez"), False
    else:
        val = "on · %d connected" % bt["connected"] if bt["powered"] else "off"
        ok = bool(bt["powered"])
    rows.append(("bluetooth", val, ok))
    for r in n.get("radios") or []:
        rows.append((r["name"], "%s %s" % (r.get("driver") or "", "monitor" if r["monitor"] else
                                            ("up" if r["up"] else "down")), None))
    for i, (k, v, ok) in enumerate(rows[:8]):
        w.field(app, L, 29 + i * 15, W - 20, k, v, ok=ok, gutter=True)


def page_hardware(app, h, warns):
    if h is None:
        app.text(0, 75, "scanning...", size=13, color=cp0.MID, align="center", width=W)
        return
    section(app, 28, "PLUGGED IN")
    names = h["plugged"]
    if not names:
        app.text(L, 42, "nothing on usb or grove", size=11, color=cp0.MID)
    for i, name in enumerate(names[:6]):
        x = L + (i % 3) * 102
        y = 42 + (i // 3) * 14
        w.dot(app, x, y + 3, True)
        app.text(x + 12, y, st.short_name(name)[:12], size=11)
    y = 42 + 14 * max(1, (min(len(names), 6) + 2) // 3) + 4
    section(app, y, "GROVE · EXT")
    y += 15
    g = h.get("grove")
    w.field(app, L, y, CW, "mux", {"i2c": "i2c-1", "uart": "uart"}.get(g, "--"), gutter=True)
    w.field(app, R, y, CW, "grove 5v", "on" if h.get("grove_5v") else "off", ok=bool(h.get("grove_5v")), gutter=True)
    y += 15
    caps = h.get("caps") or []
    cap_on = [c for c in caps if c["present"]]
    w.field(app, L, y, CW, "spi caps", "%d/%d bus" % (len(cap_on), len(caps)), gutter=True)
    w.field(app, R, y, CW, "ext 5v", "on" if h.get("ext_5v") else "off", ok=bool(h.get("ext_5v")), gutter=True)
    y += 15
    miss = h.get("onboard_missing") or []
    w.field(app, L, y, W - 20, "onboard", ("%d/%d chips" % (h["onboard_ok"], h["onboard_total"])) +
            (" · no " + ", ".join(miss)[:20] if miss else ""), ok=not miss, gutter=True)


def page_system(app, s, warns):
    if s is None:
        app.text(0, 75, "reading...", size=13, color=cp0.MID, align="center", width=W)
        return
    ver, tail = short_ver(s.get("gh0st"))
    rows = [("gh0st", ver, s["fork"]), ("build", tail or "--", None),
            ("holds", " ".join(s["holds"]) or "none", s["holds_ok"] if st.EXPECTED_HOLDS else None)]
    u = s["updates"]
    rows.append(("updates", "%d (%d sec) · %s" % (u["count"], u["security"], ago(u["checked_ago"])), None))
    sy = s["sync"]
    sync_ok = sy.get("result") in ("success", "running") and (sy.get("ago") or 0) <= st.SYNC_STALE
    sync_ok = sync_ok or (sy.get("result") is None and sy.get("ago") is not None
                          and sy["ago"] <= st.SYNC_STALE)
    res = sy.get("result") or ("ran" if sy.get("ago") is not None else "never")
    if sy.get("installed", True):
        rows.append(("cp0-sync", "%s %s · %d unsynced" % (res, ago(sy.get("ago")), sy["unsynced"]), sync_ok))
    else:
        rows.append(("cp0-sync", "not installed", None))
    f = s.get("failed") or []
    rows.append(("failed", (str(len(f)) + " " + ", ".join(f))[:30] if f else "none", not f))
    rows.append(("kernel", s.get("kernel") or "--", None))
    rows.append(("os", s.get("os") or "--", None))
    for i, (k, v, ok) in enumerate(rows):
        w.field(app, L, 29 + i * 15, W - 20, k, v, ok=ok, gutter=True)


PAGES = (page_power, page_compute, page_network, page_hardware, page_system)


def detail(app, page, snap, warns):
    name = NAMES[page - 1]
    app.title("status", right="%s %d/5" % (name, page))
    data = snap.get(name)
    if data is None and name in ("power", "compute", "network"):
        app.text(0, 75, "reading...", size=13, color=cp0.MID, align="center", width=W)
    else:
        PAGES[page - 1](app, data, warns)
    app.hint("←→ page · r refresh · ? keys · esc back")


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("status", fps=10)
    app.busy("reading...")
    col = Collector(app)
    page, sel = 0, 0
    need, seen = True, -1
    while app.running:
        app.esc_quits = page == 0
        col.tick()
        if need or col.version != seen:
            seen = col.version
            snap = col.snap()
            warns = st.warnings(snap)
            app.clear()
            if page == 0:
                overview(app, snap, warns, sel, col.busy)
            else:
                detail(app, page, snap, warns)
            app.show()
            need = False
        for k in app.keys(0.25):
            need = True
            n = k.name
            if len(n) == 1 and n in "12345":
                page = int(n)
            elif n == "r":
                col.tick(force=True)
            elif n in ("?", "help"):
                app.message(HELP, title="status  keys", keys=KEYS)
            elif page == 0:
                if n in ("right", "l"):
                    sel = min(5, sel + 1)
                elif n in ("left", "h"):
                    sel = max(0, sel - 1)
                elif n in ("down", "j"):
                    sel = min(5, sel + 2)
                elif n in ("up", "k"):
                    sel = max(0, sel - 2)
                elif n == "enter":
                    if sel < 5:
                        page = sel + 1
                    else:
                        ws = st.warnings(col.snap())
                        page = NAMES.index(ws[0][0]) + 1 if ws else 1
            else:
                if n in ("right", "l", "tab", "space"):
                    page = page % 5 + 1
                elif n in ("left", "h"):
                    page = (page - 2) % 5 + 1
                elif n in ("esc", "del", "0"):
                    sel = page - 1
                    page = 0


if __name__ == "__main__":
    main()
