#!/usr/bin/env python3
"""wardrive: map the networks around you as you move.

  setup    what's plugged in (GPS, Wi-Fi adapters, Bluetooth, nRF52840)
  live     tab cycles: dashboard · list (enter = details) · map
  run      a finished run: summary · list · map, upload to WiGLE
  runs     every past run

Logs are crash-safe and an unfinished run can be resumed. Backend, file
formats and settings: wardrive.py.

Preview without a device:
    tools/cp0-preview apps/wardrive space wait:4 tab wait:1 tab wait:1 space enter
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import wardrive as WD

W, H = cp0.W, cp0.H
TOP, BOTTOM = 28, H - 20
VX = 76                       # x of the value column in label/value rows

ABOUT = (
    "wardrive maps the networks around you as you move.\n\n"
    "Every Wi-Fi network and Bluetooth device it hears is logged with where you "
    "were, using every radio that's plugged in at once: external Wi-Fi adapters "
    "(fast, 2.4 and 5 GHz), the built-in Wi-Fi (slower, so your connection stays "
    "up), built-in Bluetooth, and an nRF52840 dongle if you have one. GPS comes "
    "from gpsd (a GPS cap or USB GPS) or a serial receiver.\n\n"
    "While logging there are three views: dashboard, list and map. Stopping "
    "saves the run.\n\n"
    "Each run is saved as a WiGLE CSV (upload it from the saved run, or at wigle.net), a GPX "
    "route and a KML map for Google Earth, in ~/.local/share/wardrive. Logging "
    "writes to disk as it goes: if the power cuts out, open wardrive again to "
    "resume.\n\n"
    "\"new\" means you have never logged it before, on any run.\n\n"
    "Watchlist: Flock license-plate cameras, gunshot sensors and camera setup "
    "networks are flagged with a beep (signatures shared with findcam). Add "
    "your own in ~/.config/wardrive/watchlist.txt, one per line: ssid <regex>, "
    "name <regex> (Bluetooth) or mac <prefix>.\n\n"
    "WiGLE upload: make an API token at wigle.net (Account), then run "
    "cp0-secret set wigle and enter NAME:TOKEN. Nothing is uploaded unless you "
    "ask for it.\n\n"
    "The upload leaves out everything heard near home and near where the run "
    "started and stopped, so the map doesn't lead to your door. Home is the "
    "LOCATION setting; WARDRIVE_HOME_M is how far around it, 400 m if unset. The "
    "gap is off-centre on purpose. Your files on the Zero stay complete. A regular "
    "route can still give away your part of town.\n\n"
    "Settings in ~/.config/cp0/settings: WARDRIVE_UNITS=imperial, "
    "WARDRIVE_EXPORT_DIR (a folder for a note and map of each run, e.g. in the "
    "notes outbox ~/notes-outbox, which syncs to the vault), WARDRIVE_BLE=0.\n\n"
    "Passive only: it listens to what devices already broadcast and never "
    "connects to anything. Only log where you're allowed to."
)

_LIST = [("up/down", "pick a network (list)"), ("left/right", "jump 6 rows (list)"),
         ("s", "change the sort (list)"), ("enter", "details (list)")]
KEYS = {
    "setup": [("space", "start a new run"),
              ("enter", "resume the unfinished run"),
              ("b", "built-in bluetooth on or off"),
              ("r", "past runs")],
    "live": [("tab", "dashboard, list, map"),
             ("space", "stop and save"),
             ("a", "mute alert beeps")] + _LIST,
    "run": [("tab", "summary, list, map"),
            ("w", "upload to WiGLE"),
            ("space", "new run (just after stopping)"),
            ("esc", "back")] + _LIST,
    "runs": [("up/down", "pick a run"), ("enter", "open it")],
}

SORTS = ("signal", "newest", "name")


# ---------------------------------------------------------------- helpers
def fit(app, s, w, size=13, bold=False):
    s = str(s)
    if app.text_width(s, size, bold) <= w:
        return s
    while s and app.text_width(s + "…", size, bold) > w:
        s = s[:-1]
    return s + "…"


def net_name(n):
    if n["ssid"]:
        return n["ssid"]
    if n["type"] == "WIFI":
        return "(hidden) " + n["mac"][-8:]
    return "%s %s" % ("BLE" if n["type"] == "BLE" else n["type"], n["mac"][-8:])


def row(app, y, label, value, color=cp0.WHITE, right=None, rcolor=cp0.MID):
    app.text(8, y + 1, label, size=11, color=cp0.DIM)
    left_w = W - VX - 8
    if right:
        rw = app.text_width(right, 12)
        app.text(8, y, right, size=12, color=rcolor, align="right", width=W - 16)
        left_w = W - 8 - rw - VX - 10
    app.text(VX, y, fit(app, value, left_w, 12), size=12, color=color)


def stamp(t, fmt="%b %d %H:%M"):
    return time.strftime(fmt, time.localtime(t)).replace(" 0", " ")


def beep_alert():
    def go():
        cp0.tone(1568, 110, 0.35)
        time.sleep(0.16)
        cp0.tone(2093, 160, 0.35)
    threading.Thread(target=go, daemon=True).start()


def gps_text(gps, fix):
    if gps.source == "none":
        return "none · networks won't be placed", cp0.WARN
    src = {"gpsd": "gpsd", "serial": "serial", "demo": "demo"}.get(gps.source, gps.source)
    if not fix and gps.source == "gpsd" and gps.receivers == 0:
        return "gpsd · no receiver plugged in", cp0.WARN
    if not fix:
        sats = gps.sats()
        return "%s · waiting for a fix%s" % (src, (" (%d sats)" % sats) if sats else ""), cp0.WARN
    bits = ["3D" if fix.get("mode", 2) >= 3 else "2D"]
    if fix.get("sats"):
        bits.append("%d sats" % fix["sats"])
    if fix.get("acc"):
        bits.append("±%s" % WD.fmt_dist(fix["acc"]))
    return " · ".join(bits), cp0.GOOD


# ---------------------------------------------------------------- screens
def draw_setup(app, hw, gps, fix, ble_on, hist, unfinished):
    app.title("wardrive", right=("%s in history" % format(hist["networks"], ",")) if hist else "")
    y = 32
    g, gc = gps_text(gps, fix)
    row(app, y, "gps", g, gc)
    y += 19
    ifs = hw["wifi"]
    if ifs:
        txt = " + ".join(("%s %s" % ("ext" if i["kind"] == "external" else "onboard", i["iface"]))
                         for i in ifs)
        row(app, y, "wi-fi", txt, cp0.GOOD)
    else:
        row(app, y, "wi-fi", "no adapter", cp0.BAD)
    y += 19
    if not hw["ble"]:
        row(app, y, "bluetooth", "unavailable", cp0.DIM)
    else:
        row(app, y, "bluetooth", "on" if ble_on else "off", cp0.GOOD if ble_on else cp0.MID)
    y += 19
    if hw["dongle"]:
        row(app, y, "nRF52840", "%s · %s" % ("BLE" if hw["dongle"] == "ble" else "802.15.4",
                                             hw["dongle_tool"]), cp0.GOOD)
        y += 19
    if unfinished:
        u = unfinished[-1]
        row(app, y, "unfinished", "%s · %d networks" % (stamp(WD.run_started(u["id"])),
                                                        u["networks"]), cp0.WARN)
        app.text(0, BOTTOM - 16, "enter resume · space start a new run", size=13,
                 color=cp0.ACCENT, align="center", width=W)
    else:
        app.text(0, BOTTOM - 16, "space to start logging", size=13, color=cp0.ACCENT,
                 align="center", width=W)
    app.hint("space start · b bluetooth · r runs · ? help")


def draw_head(app, run, y=TOP):
    c = run.counts()
    s = format(c["total"], ",")
    app.text(8, y - 2, s, size=34, bold=True, color=cp0.ACCENT)
    x = 8 + app.text_width(s, 34, True) + 8
    app.text(x, y + 4, "networks", size=12, color=cp0.MID)
    app.text(x, y + 20, "%s new" % format(c["new"], ","), size=12, color=cp0.GOOD)
    rt = "%s on the map" % format(c["located"], ",")
    app.text(8, y + 4, rt, size=12, color=cp0.MID, align="right", width=W - 16)
    if c["watch"]:
        app.text(8, y + 20, "%d on watchlist" % c["watch"], size=12, color=cp0.BAD,
                 align="right", width=W - 16)
    app.line(8, y + 40, W - 8, y + 40, cp0.DIM)
    return c, y + 45


def mix_text(c):
    return "open %s · WEP %s · WPA %s" % (format(c["open"], ","), format(c["wep"], ","),
                                         format(c["wpa"], ","))


def draw_dash(app, run, gps, fix, radios, tick, alert):
    spin = "·•●•"[(tick // 2) % 4]
    app.title("wardrive", right="%s %s" % (spin, WD.fmt_dur(run.duration())))
    c, y = draw_head(app, run)
    row(app, y, "wi-fi", format(c["wifi"], ","), right=mix_text(c))
    y += 16
    chips = []
    for s in radios.status():
        name = s["key"].split(":")[-1] if s["key"].startswith("wifi:") else \
            ("bt" if s["key"] == "ble" else "nrf")
        chips.append((name, cp0.GOOD if s["ok"] else cp0.BAD))
    other = (" · other %d" % c["other"]) if c["other"] else ""
    app.text(8, y + 1, "bt", size=11, color=cp0.DIM)
    app.text(VX, y, format(c["ble"], ",") + other, size=12)
    x = W - 8
    for name, col in reversed(chips):
        x -= app.text_width(name, 11)
        app.text(x, y + 1, name, size=11, color=col)
        x -= 8
    y += 16
    g, gc = gps_text(gps, fix)
    row(app, y, "gps", g, gc, right=WD.fmt_speed(fix.get("speed")) if fix else None)
    y += 16
    row(app, y, "trip", "%s · %s" % (WD.fmt_dist(run.distance), WD.fmt_dur(run.duration())),
        right=("%.5f, %.5f" % (fix["lat"], fix["lon"])) if fix else None)
    y += 16
    if run.hits and not alert:
        n = run.nets[run.hits[-1]]
        row(app, y, "watch", "%s · %s" % (n["watch"]["label"], net_name(n)), cp0.BAD)
    foot(app, "tab list/map · space stop · ? help", alert)


def foot(app, hint, alert=None):
    """The hint line, or a watchlist alert in its place (red frame + bar)."""
    if not alert:
        app.hint(hint)
        return
    app.rect(0, 0, W, H, cp0.BAD)
    app.rect(1, 1, W - 2, H - 2, cp0.BAD)
    app.rect(0, H - 19, W, 19, fill=cp0.BAD)
    app.text(8, H - 18, fit(app, "%s · %s" % (alert["watch"]["label"], net_name(alert)),
                            W - 16, 13, True), size=13, bold=True, color=cp0.WHITE)


def sorted_nets(run, sort):
    nets = list(run.nets.values())
    if sort == "signal":
        nets.sort(key=lambda n: (not n.get("watch"), -n["rssi"]))
    elif sort == "newest":
        nets.sort(key=lambda n: -n["first_t"])
    else:
        nets.sort(key=lambda n: (n["ssid"] == "", n["ssid"].lower(), n["mac"]))
    return nets


def list_rows(app, nets):
    rows = []
    for n in nets:
        if n["type"] == "WIFI":
            rt = "%d ch%s" % (n["rssi"], n["channel"])
        else:
            rt = "%d %s" % (n["rssi"], "BLE" if n["type"] == "BLE" else "15.4")
        if n.get("watch"):
            col = cp0.BAD
        elif n["new"]:
            col = cp0.GOOD
        else:
            col = cp0.MID
        rows.append((fit(app, net_name(n), W - 100, 13), rt, col))
    return rows


def draw_list(app, run, nets, sel, sort, live, alert=None):
    right = "%s · by %s" % (format(len(nets), ","), sort)
    app.title("networks" if live else "run networks", right=right)
    if not nets:
        app.text(0, 70, "nothing heard yet", size=13, color=cp0.MID, align="center", width=W)
    else:
        app.list(list_rows(app, nets), sel, y=TOP + 1, bottom=BOTTOM, row_h=20, size=13)
    foot(app, "tab map · s sort · enter info · " + ("space stop" if live else "esc back"), alert)


def draw_detail(app, n):
    app.title(fit(app, net_name(n), 200, 15, True), right=n["type"].lower().replace("wifi", "wi-fi"))
    y = TOP + 2
    rows = [("address", n["mac"] + (("  " + n["vendor"][:22]) if n.get("vendor") else ""))]
    if n["type"] == "WIFI":
        rows.append(("security", "%s  %s" % (WD.auth_class(n), n["auth"] or "")))
        rows.append(("channel", str(n["channel"])))
    rows.append(("signal", "best %d dBm · heard %d×" % (n["rssi"], n["seen"])))
    rows.append(("first", stamp(n["first_t"], "%H:%M:%S") + ("  · new to you" if n["new"]
                                                             else "  · seen on an earlier run")))
    rows.append(("place", ("%.5f, %.5f" % (n["lat"], n["lon"])) if n["lat"] is not None
                 else "not placed (no GPS fix)"))
    for lab, val in rows:
        row(app, y, lab, val, cp0.GOOD if (lab == "first" and n["new"]) else cp0.WHITE)
        y += 16
    if n.get("watch"):
        app.text(8, y + 2, n["watch"]["label"], size=12, bold=True, color=cp0.BAD)
        y += 16
        for ln in app.wrap(n["watch"]["why"], W - 16, 11)[:2]:
            app.text(8, y, ln, size=11, color=cp0.BAD)
            y += 13
    app.hint("esc back")


def draw_map(app, run, fix, live, alert=None):
    pts = WD.map_points(run)
    coords = [(p[0], p[1]) for p in pts] + [(t[1], t[2]) for t in run.track]
    if fix:
        coords.append((fix["lat"], fix["lon"]))
    x0, y0, w, h = 4, TOP, W - 8, BOTTOM - TOP - 2
    app.title("map" if live else "run map", right="%s placed" % format(len(pts), ","))
    if not coords:
        app.text(0, 70, "no GPS fix yet, nothing to place", size=13, color=cp0.MID,
                 align="center", width=W)
        app.hint("tab dashboard" if live else "tab summary · esc back")
        return
    pr = WD.Projection(coords, x0, y0, w, h, pad=6)
    d = app.draw
    if len(run.track) > 1:
        d.line([pr(t[1], t[2]) for t in run.track[-1500:]], fill=(120, 120, 120), width=1)
    cols = {"open": cp0.ACCENT, "wep": cp0.WARN, "wpa": cp0.MID, "ble": (70, 140, 255),
            "other": cp0.DIM, "watch": cp0.BAD}
    for lat, lon, cls, _n in pts[-4000:]:
        px, py = pr(lat, lon)
        if cls == "watch":
            d.ellipse((px - 3, py - 3, px + 3, py + 3), fill=cp0.BAD)
        else:
            d.rectangle((px - 1, py - 1, px + 1, py + 1), fill=cols[cls])
    if fix:
        px, py = pr(fix["lat"], fix["lon"])
        d.ellipse((px - 4, py - 4, px + 4, py + 4), outline=cp0.WHITE, width=2)
    spx, label = WD.nice_scale(pr.mpp, 70)
    app.line(10, BOTTOM - 8, 10 + spx, BOTTOM - 8, cp0.WHITE)
    app.text(14 + spx, BOTTOM - 15, label, size=11, color=cp0.MID)
    foot(app, "tab dashboard · space stop" if live else "tab summary · esc back", alert)


def draw_summary(app, run, fresh):
    app.title("saved" if fresh else "run", right=stamp(run.started))
    c, y = draw_head(app, run)
    row(app, y, "wi-fi", format(c["wifi"], ","), right=mix_text(c))
    y += 16
    row(app, y, "bt", format(c["ble"], ",") + ((" · other %d" % c["other"]) if c["other"] else ""))
    y += 16
    row(app, y, "trip", "%s · %s" % (WD.fmt_dist(run.distance), WD.fmt_dur(run.duration())))
    y += 16
    up = WD.uploads().get(run.id)
    if up and up.get("ok"):
        w, wc = "uploaded %s" % stamp(up["t"]), cp0.GOOD
    elif up:
        w, wc = up.get("msg", "upload failed"), cp0.WARN
    else:
        w, wc = ("press w to upload" if WD.wigle_ready() else "not uploaded"), cp0.MID
    row(app, y, "wigle", w, wc)
    y += 16
    note = (run.summary or {}).get("note")
    row(app, y, "files", (run.id + ".*") + ("  + note" if note else ""), cp0.MID)
    app.hint(("space new · " if fresh else "") + "tab list · w wigle · esc back")


def draw_runs(app, runs, sel):
    app.title("runs", right="%d saved" % len(runs))
    if not runs:
        app.text(0, 70, "no runs yet", size=13, color=cp0.MID, align="center", width=W)
    else:
        rows = []
        for r in runs:
            n = r["networks"] or 0
            rt = "%s nets" % format(n, ",")
            if r.get("distance_m"):
                rt += " · " + WD.fmt_dist(r["distance_m"])
            col = cp0.BAD if r.get("watch") else (cp0.GOOD if r.get("uploaded") else cp0.MID)
            rows.append((stamp(r["started"]) if r["started"] else r["id"], rt, col))
        app.list(rows, sel, y=TOP + 1, bottom=BOTTOM, row_h=20, size=13)
    app.hint("enter open · esc back")


# ---------------------------------------------------------------- app
class State:
    def __init__(self):
        self.screen = "setup"
        self.view = "dash"           # live: dash/list/map · finished: summary/list/map
        self.run = None
        self.fresh = False           # finished run just now (offers "new run")
        self.back = "setup"
        self.sort = "signal"
        self.sel = 0
        self.detail = None
        self.back_detail = "run"
        self.runs = []
        self.rsel = 0
        self.alert = None
        self.alert_until = 0.0
        self.sound = (WD.setting("ALERT_SOUND", "1") or "1") != "0"
        self._nets_cache = (0.0, None, None)

    def nets(self):
        t, key, val = self._nets_cache
        k = (len(self.run.nets), self.sort, id(self.run))
        if val is None or key != k or time.time() - t > 1.5:
            val = sorted_nets(self.run, self.sort)
            self._nets_cache = (time.time(), k, val)
        return val


def main():
    app = cp0.App("wardrive", fps=8)
    WD.demo_seed()
    gps = WD.Gps()
    gps.start()
    ble_on = (WD.setting("BLE", "1") or "1") != "0"
    hw = WD.hardware(ble_on)
    watch = WD.Watch()
    try:
        hist = WD.History()
    except Exception:  # noqa: BLE001  a broken history never blocks logging
        hist = None
    hstats = hist.stats() if hist else None
    unfinished = WD.unfinished_runs()
    radios = None
    st = State()
    tick = 0

    def start_run(resume_id=None):
        nonlocal radios
        app.busy("resuming…" if resume_id else "starting the radios…")
        for u in WD.unfinished_runs():          # seal any other leftover first
            if u["id"] != resume_id:
                try:
                    WD.Run.resume(u["id"], hist, watch).finish()
                except Exception:  # noqa: BLE001
                    pass
        if resume_id:
            st.run = WD.Run.resume(resume_id, hist, watch, gps_label=gps.source)
        else:
            st.run = WD.Run(history=hist, watch=watch, gps_label=gps.source)
            st.run.open()
        radios = WD.Radios(ble=ble_on and hw["ble"])
        radios.start()
        st.screen, st.view, st.sel = "live", "dash", 0

    def stop_run():
        nonlocal radios, unfinished, hstats
        app.busy("saving…")
        if radios:
            radios.stop()
            radios = None
        try:
            st.run.ingest([], gps.fix())
            s = st.run.finish()
        except Exception as e:  # noqa: BLE001  full/read-only card: keep the .part log
            rid = st.run.id
            try:
                st.run.close_files()
            except Exception:  # noqa: BLE001
                pass
            st.screen, st.run = "setup", None
            unfinished = WD.unfinished_runs()
            app.message("Could not finish saving run %s (%s). The raw log is kept as "
                        "an unfinished run: free some space, then resume or save it "
                        "from the start screen." % (rid, str(e)[:80]),
                        title="wardrive: not saved")
            return
        unfinished = WD.unfinished_runs()
        hstats = hist.stats() if hist else None
        if s is None:
            st.screen, st.run = "setup", None
            app.message("Nothing was heard, so nothing was saved.", title="wardrive")
            return
        st.screen, st.view, st.fresh, st.back, st.sel = "run", "summary", True, "setup", 0

    def ask_stop():
        old, app.esc_quits = app.esc_quits, False
        try:
            c = app.menu(["keep logging", "stop and save"], title="stop this run?", selected=0)
        finally:
            app.esc_quits = old
        if c == 1:
            stop_run()

    def upload():
        if not WD.wigle_ready() and not WD.FAKE:
            app.message("To upload to WiGLE, make an API token at wigle.net "
                        "(Account, API token), then run\n\ncp0-secret set wigle\n\nand enter "
                        "NAME:TOKEN. Or upload the .csv file at wigle.net yourself.",
                        title="WiGLE")
            return
        try:
            sp = WD.home_split(st.run.id)
        except OSError as e:
            app.message("can't read this run: %s" % (e.strerror or e), title="WiGLE")
            return
        c = app.menu(["cancel", "upload %d, leave out home (%d)" % (sp["kept"], sp["hidden"])
                      if sp["kept"] else "all %d are near home" % sp["hidden"],
                      "upload everything, home too"], title="send to wigle.net?", selected=0)
        if c not in (1, 2):
            return
        app.busy("uploading to WiGLE…")
        ok, msg = WD.wigle_upload(st.run.id, hide_home=c == 1)
        if ok and c == 1:
            msg += ("\n\nLeft out %d rows within about %s of home and of where the run "
                    "started and stopped." % (sp["hidden"], WD.fmt_dist(WD.home_radius())))
            if not sp["home"]:
                msg = msg.replace("home and of ", "") + (" Set LOCATION in ~/.config/cp0/settings "
                                                         "so home is always left out.")
        app.message(msg, title="WiGLE")

    while app.running:
        app.esc_quits = st.screen == "setup"
        fix = gps.fix()
        now = time.time()

        if radios:
            hits = st.run.ingest(radios.drain(), fix, now)
            hits = [h for h in hits if h["watch"]["level"] == "alert"] or \
                [h for h in hits if h["watch"]]
            if hits:
                st.alert, st.alert_until = hits[-1], now + 3.5
                if st.sound and hits[-1]["watch"]["level"] == "alert":
                    beep_alert()
        if st.alert and now > st.alert_until:
            st.alert = None

        for k in app.keys(0.1):
            n = k.name
            if n in ("?", "help"):
                old, app.esc_quits = app.esc_quits, False
                try:
                    app.message(ABOUT, title="wardrive  help", keys=KEYS.get(st.screen))
                finally:
                    app.esc_quits = old
                continue
            if st.screen == "setup":
                if n == "space":
                    start_run()
                elif n == "enter" and unfinished:
                    start_run(unfinished[-1]["id"])
                elif n == "b" and hw["ble"]:
                    ble_on = not ble_on
                elif n == "r":
                    st.runs, st.rsel, st.screen = WD.list_runs(), 0, "runs"
            elif st.screen == "detail":
                if n in ("esc", "del", "enter"):
                    st.screen, st.detail = st.back_detail, None
            elif st.screen == "runs":
                if n in ("up", "down") and st.runs:
                    st.rsel = (st.rsel + (1 if n == "down" else -1)) % len(st.runs)
                elif n == "enter" and st.runs:
                    app.busy("loading…")
                    st.run = WD.Run.load(st.runs[st.rsel]["id"], hist, watch)
                    st.screen, st.view, st.fresh, st.back, st.sel = "run", "summary", False, "runs", 0
                elif n in ("esc", "del"):
                    st.screen = "setup"
            elif st.screen in ("live", "run"):
                live = st.screen == "live"
                views = ("dash", "list", "map") if live else ("summary", "list", "map")
                if n == "tab":
                    st.view = views[(views.index(st.view) + 1) % 3]
                elif n == "space" and live:
                    ask_stop()
                elif n == "esc" and live:
                    ask_stop()
                elif n == "a" and live:
                    st.sound = not st.sound
                    st.alert_until = 0
                elif n == "space" and st.fresh:
                    start_run()
                elif n == "w" and not live:
                    upload()
                elif n in ("esc", "del") and not live:
                    if st.view != views[0]:
                        st.view = views[0]
                    else:
                        if st.back == "runs":
                            st.runs = WD.list_runs()
                        st.screen, st.run = st.back, None
                elif st.view == "list":
                    nets = st.nets()
                    if n in ("up", "down") and nets:
                        st.sel = (st.sel + (1 if n == "down" else -1)) % len(nets)
                    elif n in ("pageup", "left") and nets:
                        st.sel = max(0, st.sel - 6)
                    elif n in ("pagedown", "right") and nets:
                        st.sel = min(len(nets) - 1, st.sel + 6)
                    elif n == "s":
                        st.sort = SORTS[(SORTS.index(st.sort) + 1) % len(SORTS)]
                        st.sel = 0
                    elif n == "enter" and nets:
                        d = dict(nets[min(st.sel, len(nets) - 1)])
                        d["vendor"] = WD.vendor(d["mac"]) if d["type"] != "802.15.4" else ""
                        st.detail, st.back_detail, st.screen = d, st.screen, "detail"
            if not app.running:
                break

        if not app.running:
            break
        tick += 1
        app.clear()
        if st.screen == "setup":
            draw_setup(app, dict(hw), gps, fix, ble_on, hstats, unfinished)
        elif st.screen == "runs":
            draw_runs(app, st.runs, st.rsel)
        elif st.screen == "detail":
            draw_detail(app, st.detail)
        elif st.screen in ("live", "run"):
            live = st.screen == "live"
            alert = st.alert if live else None
            if st.view == "dash":
                draw_dash(app, st.run, gps, fix, radios, tick, alert)
            elif st.view == "summary":
                draw_summary(app, st.run, st.fresh)
            elif st.view == "list":
                nets = st.nets()
                st.sel = min(st.sel, max(0, len(nets) - 1))
                draw_list(app, st.run, nets, st.sel, st.sort, live, alert)
            else:
                draw_map(app, st.run, fix if live else None, live, alert)
        app.show()

    # Leaving (esc held, or the system closing the app): never lose the run.
    if radios:
        radios.stop()
    if st.run is not None and st.run._csv:
        try:
            st.run.ingest([], gps.fix())
            st.run.finish()
        except Exception:  # noqa: BLE001  the .part files stay; next launch offers resume
            pass
    gps.stop()
    if hist:
        hist.close()


if __name__ == "__main__":
    main()
