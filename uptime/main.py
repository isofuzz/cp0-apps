#!/usr/bin/env python3
"""uptime: are your machines and services up, as seen from this device?

The overview shows this device's RAM, disk, temperature and uptime, your
Tailscale hosts (online or not) and your services (TCP reach and latency).
Arrows move the cursor, enter opens a detail view, r re-checks.

Detail views:
  device   local stats with bars
  host     CPU, RAM and disk from Prometheus (if set up), the Tailscale link
           (direct or relay, latency, last handshake) and the services on it
  service  an HTTPS GET with status code, round-trip time and URL

Hosts and services come from the PULSE_HOSTS and PULSE_SERVICES settings; see
pulse.py. Host utilisation is optional and set up in metrics.py.

Preview (renders a built-in sample):
    tools/cp0-preview apps/pulse
    tools/cp0-preview apps/pulse "wait:1 down down enter wait:2 esc"
    tools/cp0-preview apps/pulse "wait:1 right enter wait:2 esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import pulse as pl

W, H = cp0.W, cp0.H
Y0, Y1 = 28, H - 18


# ---------------------------------------------------------------- formatting
def _uptime(secs):
    s = int(secs or 0)
    d, h, m = s // 86400, (s % 86400) // 3600, (s % 3600) // 60
    if d:
        return "%dd%dh" % (d, h)
    if h:
        return "%dh%dm" % (h, m)
    return "%dm" % m


def _ago(secs):
    if secs is None:
        return "--"
    if secs < 60:
        return "%ds ago" % secs
    if secs < 3600:
        return "%dm ago" % (secs // 60)
    if secs < 86400:
        return "%dh ago" % (secs // 3600)
    return "%dd ago" % (secs // 86400)


def _bytes(n):
    if n is None:
        return "--"
    n = float(n)
    for u in ("B", "K", "M", "G"):
        if n < 1024 or u == "G":
            return ("%d%s" % (int(n), u)) if u == "B" else ("%.1f%s" % (n, u))
        n /= 1024.0


# ---------------------------------------------------------------- overview
def _sel_len(st, col):
    return (1 + len(st["mesh"])) if col == 0 else len(st["services"])


def sel_target(st, sel):
    col, row = sel
    if col == 0:
        return ("device", None) if row == 0 else ("host", st["mesh"][row - 1])
    if row < len(st["services"]):
        return ("service", st["services"][row])
    return None


def _statrow(app, x, y, w, label, up, right, on):
    if on:
        app.rect(x - 3, y - 1, w + 6, 14, fill=cp0.WHITE)
    fg = cp0.BLACK if on else cp0.WHITE
    dim = cp0.BLACK if on else cp0.DIM
    lab = fg if up else (cp0.BLACK if on else cp0.MID)
    if up:
        app.rect(x, y + 2, 8, 8, fill=fg)
    else:
        app.rect(x, y + 2, 8, 8, color=lab)
    app.text(x + 13, y, label, size=13, color=lab)
    if right:
        app.text(x, y, right, size=11, color=dim, align="right", width=w)


def overview(app, st, sel):
    up, total = st["up"], st["total"]
    app.title("uptime", right=("%d/%d up" % (up, total)) if total else "not set")

    d = st["device"]
    temp = ("%.0fC" % d["temp"]) if d.get("temp") is not None else "--"
    strip = "device ram %d/%dM disk %d%% %s up %s" % (
        d["mem_used"], d["mem_total"], d["disk_pct"], temp, _uptime(d["uptime"]))
    on_dev = sel[0] == 0 and sel[1] == 0
    if on_dev:
        app.rect(6, 27, W - 12, 14, fill=cp0.WHITE)
    app.text(10, 28, strip, size=11, color=cp0.BLACK if on_dev else cp0.MID)
    app.line(8, 43, W - 8, 43, cp0.DIM)

    if not st.get("configured", True):
        app.text(10, 54, "nothing to check yet", size=13, color=cp0.MID)
        app.text(10, 78, "set PULSE_HOSTS and PULSE_SERVICES", size=11, color=cp0.DIM)
        app.text(10, 92, "in ~/.config/cp0/settings", size=11, color=cp0.DIM)
        app.hint("enter device · r refresh · ? help · esc")
        return

    lx, rx = 8, W // 2 + 6
    lw, rw = W // 2 - 16, W // 2 - 18
    app.text(lx, 47, "MESH", size=11, color=cp0.DIM)
    app.text(rx, 47, "SERVICES", size=11, color=cp0.DIM)
    app.line(lx, 59, lx + lw, 59, cp0.DIM)
    app.line(rx, 59, rx + rw, 59, cp0.DIM)

    y0, step = 63, 15
    if not st["mesh"]:
        app.text(lx, y0, "none set", size=11, color=cp0.DIM)
    if not st["services"]:
        app.text(rx, y0, "none set", size=11, color=cp0.DIM)
    for i, h in enumerate(st["mesh"]):
        on = sel[0] == 0 and sel[1] == i + 1
        right = "" if h["online"] else "offline"
        _statrow(app, lx, y0 + i * step, lw, h["name"], h["online"], right, on)
    for i, s in enumerate(st["services"]):
        on = sel[0] == 1 and sel[1] == i
        right = ("%dms" % s["ms"]) if s["up"] else "down"
        _statrow(app, rx, y0 + i * step, rw, s["name"], s["up"], right, on)

    app.hint("arrows move · enter open · r refresh · esc")


# ---------------------------------------------------------------- detail: bars
def _util_color(frac):
    """Utilisation fill colour (shared with the rest of the device via cp0widgets:
    amber from 70%, red from 90%, white below)."""
    return w.util_color(frac)


def _bar_row(app, y, label, left, frac, right):
    app.text(10, y, label, size=15, color=cp0.MID)
    bx = 78
    bw = 150
    app.rect(bx, y + 3, bw, 9, color=cp0.DIM)
    frac = max(0.0, min(1.0, frac))
    app.rect(bx, y + 3, max(1, int(bw * frac)), 9, fill=_util_color(frac))
    for i in range(1, 4):                                 # quarter ticks (25/50/75)
        tx = bx + int(i * bw / 4)
        app.line(tx, y + 13, tx, y + 15, color=cp0.DIM)
    app.text(10, y, right, size=13, color=cp0.WHITE, align="right", width=W - 16)


def device_screen(app, d):
    app.title("uptime", right="device")
    app.text(10, 30, "this device", size=15, bold=True)
    mt = max(1, d["mem_total"])
    _bar_row(app, 54, "ram", None, d["mem_used"] / mt,
             "%d/%d MB" % (d["mem_used"], d["mem_total"]))
    _bar_row(app, 76, "disk", None, (d["disk_pct"] or 0) / 100.0,
             "%.1f/%.0f GB  %d%%" % (d["disk_used"], d["disk_total"], d["disk_pct"]))
    temp = ("%.1f C" % d["temp"]) if d.get("temp") is not None else "--"
    app.text(10, 100, "temp", size=15, color=cp0.MID)
    app.text(10, 100, temp, size=15, align="right", width=W - 16)
    app.text(10, 120, "load", size=15, color=cp0.MID)
    app.text(10, 120, "%.2f" % d["load"], size=15, align="right", width=W - 16)
    app.text(10, 120, "up " + _uptime(d["uptime"]), size=13, color=cp0.DIM,
             align="center", width=W)
    app.hint("r refresh · esc back")


def _mbar(app, y, label, frac, right):
    """Compact bar row: label, bar, value on the right."""
    app.text(10, y, label, size=13, color=cp0.MID)
    bx, bw = 52, 132
    app.rect(bx, y + 2, bw, 8, color=cp0.DIM)
    frac = max(0.0, min(1.0, frac or 0.0))
    app.rect(bx, y + 2, max(1, int(bw * frac)), 8, fill=_util_color(frac))
    app.text(10, y, right, size=12, color=cp0.WHITE, align="right", width=W - 16)


def _stat_bars(app, y, s):
    """Draw whichever of cpu, ram and disk Prometheus returned. Returns the next y."""
    if s.get("cpu") is not None:
        _mbar(app, y, "cpu", s["cpu"] / 100.0, "%d%%" % round(s["cpu"]))
        y += 16
    if s.get("mem_total"):
        _mbar(app, y, "ram", s["mem_used"] / max(1, s["mem_total"]),
              "%.1f/%.1fG" % (s["mem_used"] / 1024.0, s["mem_total"] / 1024.0))
        y += 16
    if s.get("disk_total"):
        _mbar(app, y, "disk", (s.get("disk_pct") or 0) / 100.0,
              "%.0f/%.0fG %d%%" % (s["disk_used"], s["disk_total"], s["disk_pct"]))
        y += 16
    return y


def host_screen(app, d):
    app.title("uptime", right=d["label"])
    big = "ONLINE" if d["online"] else "OFFLINE"
    w.lamp(app, 10, 32, d["online"], color=cp0.GOOD)
    app.text(32, 30, big, size=17, bold=True,
             color=cp0.WHITE if d["online"] else cp0.MID)
    os_ip = "  ".join(x for x in (d.get("os"), d.get("ip")) if x)
    app.text(10, 32, os_ip, size=11, color=cp0.DIM, align="right", width=W - 16)

    stats = d.get("stats")
    has_bars = bool(d["online"] and isinstance(stats, dict) and not stats.get("_need_token")
                    and any(stats.get(k) is not None for k in ("cpu", "mem_total", "disk_total")))

    y = 48
    if has_bars:
        y = _stat_bars(app, y, stats)
        link, lat = d.get("link"), d.get("latency")
        bits = []
        if link:
            bits.append(("%s %dms" % (link, lat)) if lat is not None else link)
        bits.append("hs " + _ago(d.get("handshake")))
        if stats.get("uptime") is not None:
            bits.append("up " + _uptime(stats["uptime"]))
        if stats.get("load") is not None:
            bits.append("load %.2f" % stats["load"])
        app.text(10, y, "  ".join(bits), size=11, color=cp0.DIM)
        y += 14
    elif d["online"]:
        link, lat = d.get("link"), d.get("latency")
        val = ("%s  %dms" % (link, lat)) if (link and lat is not None) else (link or "--")
        _kv(app, y, "link", val); y += 17
        _kv(app, y, "handshake", _ago(d.get("handshake"))); y += 17
        _kv(app, y, "data", "rx %s   tx %s" % (_bytes(d.get("rx")), _bytes(d.get("tx")))); y += 17
        if isinstance(stats, dict) and stats.get("_need_token"):
            app.text(10, y, "cpu / ram / disk: add grafana token", size=11,
                     color=cp0.DIM); y += 15
    else:
        _kv(app, y, "last seen", _ago(d.get("handshake"))); y += 17

    svc = d.get("services") or []
    if svc:
        app.text(10, y, "SERVICES HERE", size=11, color=cp0.DIM)
        app.line(10, y + 11, W - 10, y + 11, cp0.DIM)
        y += 14
        for col, s in enumerate(svc):
            x = 10 + (col % 3) * 102
            ry = y + (col // 3) * 13
            _statrow(app, x, ry, 94, s["name"], s["up"],
                     ("%dms" % s["ms"]) if s["up"] else "down", False)
    app.hint("r refresh · esc back")


def service_screen(app, d):
    app.title("uptime", right=d["name"])
    big = "UP" if d["up"] else "DOWN"
    w.lamp(app, 10, 32, d["up"], color=cp0.GOOD)
    app.text(32, 30, big, size=17, bold=True,
             color=cp0.WHITE if d["up"] else cp0.MID)
    y = 58
    if d["up"]:
        _kv(app, y, "http", "%s   %dms" % (d.get("code"), d["ms"])); y += 20
    elif d.get("err"):
        _kv(app, y, "error", d["err"]); y += 20
    _kv(app, y, "host", "%s:%d" % (d["host"], d["port"])); y += 20
    app.text(10, y, d["url"], size=12, color=cp0.DIM)
    app.hint("r refresh · esc back")


def _kv(app, y, k, v):
    app.text(10, y, k, size=13, color=cp0.MID)
    app.text(84, y, v, size=15, color=cp0.WHITE)


def draw_detail(app, dd):
    k = dd["_kind"]
    if k == "device":
        device_screen(app, dd)
    elif k == "host":
        host_screen(app, dd)
    else:
        service_screen(app, dd)


def load_detail(app, tgt):
    kind, obj = tgt
    if kind == "device":
        app.busy("reading device...")
        d = pl.device_now()
    elif kind == "host":
        app.busy("checking %s..." % obj["name"])
        d = pl.host_detail(obj["name"])
    else:
        app.busy("checking %s..." % obj["name"])
        d = pl.service_detail(obj["name"])
    d["_kind"] = kind
    d["_tgt"] = tgt
    return d


KEYS = {
    "list": [("up/down", "move"), ("left/right", "switch between mesh and services"),
             ("enter", "open the detail view"), ("r", "re-check everything")],
    "detail": [("r", "re-check this one"), ("left", "back to the list")],
}


def about(app, view="list"):
    app.message(
        "uptime shows whether your machines and services are up, and whether "
        "this device can reach them.\n\n"
        "The top strip is this device: ram, disk, temperature, uptime. MESH lists "
        "your Tailscale hosts and whether they are online. SERVICES shows a TCP "
        "connect from here to each service, with latency. A filled square is up, "
        "a hollow one is down.\n\n"
        "A host's detail view shows its Tailscale link (direct or relay, latency, "
        "last handshake), the services on it and, if Grafana is set up, CPU, RAM "
        "and disk. A service's view makes an HTTPS request and shows the status "
        "code and round-trip time.\n\n"
        "Set PULSE_HOSTS and PULSE_SERVICES in ~/.config/cp0/settings, for example:\n"
        "PULSE_HOSTS=nas,pi\n"
        "PULSE_SERVICES=git=git.example.lan,nas=nas.lan:5001",
        title="uptime  about", keys=KEYS[view])


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("uptime", fps=20)
    app.busy("checking...")
    st = pl.status()
    sel = [0, 0]
    view = "list"
    dd = None
    need = True
    while app.running:
        app.esc_quits = (view == "list")
        sel[1] = max(0, min(sel[1], _sel_len(st, sel[0]) - 1))

        if need:
            app.clear()
            if view == "list":
                overview(app, st, sel)
            else:
                draw_detail(app, dd)
            app.show()
            need = False

        for k in app.keys(0.5):
            need = True
            n = k.name
            if view == "list":
                if n in ("down", "j"):
                    sel[1] = min(_sel_len(st, sel[0]) - 1, sel[1] + 1)
                elif n in ("up", "k"):
                    sel[1] = max(0, sel[1] - 1)
                elif n in ("right", "l", "tab"):
                    sel[0] = 1
                    sel[1] = min(sel[1], _sel_len(st, 1) - 1)
                elif n in ("left", "h"):
                    sel[0] = 0
                elif n == "enter":
                    tgt = sel_target(st, sel)
                    if tgt:
                        dd = load_detail(app, tgt)
                        view = "detail"
                elif n == "r":
                    app.busy("checking...")
                    st = pl.status()
                elif n in ("?", "help"):
                    about(app, "list")
            else:
                if n in ("esc", "del", "left"):
                    view = "list"
                elif n == "r":
                    dd = load_detail(app, dd["_tgt"])
                elif n in ("?", "help"):
                    about(app, "detail")


if __name__ == "__main__":
    main()
