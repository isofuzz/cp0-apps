#!/usr/bin/env python3
"""home: a Home Assistant remote for the CardputerZero.

What to show comes from Home Assistant itself: every entity labelled
"Cardputer", published in `sensor.cardputer_manifest`. Change the labels in
Home Assistant and the device follows without code changes.

Entities are grouped by area and drawn by domain:
  * switch / light / fan / humidifier  -> on/off toggle
  * number                             -> stepper (min/max/step)
  * sensor / binary_sensor             -> read-only value and unit
  * humidifier also has a detail panel -> power, target humidity, mode
  * anything else                      -> its state, read-only

Talk mode (talk.py, voice.py): space on the list listens, space again sends;
Whisper makes it text, Home Assistant's own conversation agent acts on it and
its answer is shown and read aloud. t types a request instead.

ha.py holds the network code and token; this file only draws. Set HOME_URL in
~/.config/cp0/settings and save a long-lived access token to
~/.config/cp0/tokens/ha-token. Until both exist the app shows a setup screen.

Preview without a device or Home Assistant (six sample entities):
    tools/cp0-preview apps/home
    tools/cp0-preview apps/home "wait:1 down down enter wait:1 esc down enter esc esc"
    tools/cp0-preview apps/home "wait:1 space wait:1 space wait:3 esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as W_
import ha
import talk

W, H = cp0.W, cp0.H
REFRESH = 4.0                      # seconds between background state polls
Y0, Y1 = 28, H - 18                # content band (below title, above hint)
H_AREA, H_ENT = 15, 18             # row heights


# ---------------------------------------------------------------- summaries
def state_summary(it):
    """The right-hand readout for an entity row, by domain."""
    dom = it.get("domain")
    st = it.get("state") or {}
    s = str(st.get("state", "?"))
    at = st.get("attributes") or {}
    if dom in ha.TOGGLE_DOMAINS:
        on = ha.is_on(st)
        if dom == "humidifier":
            tgt = at.get("humidity")
            if on and tgt is not None:
                return "on  %d%%" % tgt
        return "on" if on else "off"
    if dom == "number":
        return s
    if dom in ("sensor", "binary_sensor"):
        u = at.get("unit_of_measurement", "")
        return ("%s%s" % (s, u)) if u else s
    return s


def _flat(data):
    """Every selectable entity, in draw order (area by area)."""
    return [it for _area, items in data["areas"] for it in items]


# ---------------------------------------------------------------- home list
def draw_home(app, data, sel):
    ents = _flat(data)
    if ha.FAKE:
        right = "demo"
    elif not ha.url_set():
        right = "setup"
    else:
        right = "%d" % len(ents) if data.get("ok") else "offline"
    app.title("hass", right=right)

    if not data["areas"]:
        if not ha.FAKE and not ha.url_set():
            return _need_url(app)
        if not ha.FAKE and not ha.token_present():
            return _setup(app)
        if data.get("ok"):
            return _empty(app)
        return _error(app, data.get("error"))

    # Area headers and entity rows; ent_cell maps each entity to its cell so the
    # cursor skips headers.
    cells = []
    ent_cell = []
    for area, items in data["areas"]:
        cells.append(("area", area))
        for it in items:
            cells.append(("ent", it))
            ent_cell.append(len(cells) - 1)
    heights = [H_AREA if c[0] == "area" else H_ENT for c in cells]
    tops, y = [], Y0
    for h in heights:
        tops.append(y)
        y += h
    total = y - Y0
    view_h = Y1 - Y0

    # keep the selected row fully in view
    sc = ent_cell[sel] if ents else 0
    scroll = getattr(app, "_home_scroll", 0)
    if tops[sc] - Y0 - scroll < 0:
        scroll = tops[sc] - Y0
    if tops[sc] - Y0 + heights[sc] - scroll > view_h:
        scroll = tops[sc] - Y0 + heights[sc] - view_h
    scroll = max(0, min(scroll, max(0, total - view_h)))
    app._home_scroll = scroll

    for i, c in enumerate(cells):
        yy = tops[i] - scroll
        if yy < Y0 - 1 or yy + heights[i] > Y1 + 1:
            continue
        if c[0] == "area":
            app.text(8, yy + 1, c[1].upper(), size=11, color=cp0.DIM)
            app.line(8, yy + 13, W - 8, yy + 13, cp0.DIM) if hasattr(app, "line") else None
        else:
            it = c[1]
            on = i == ent_cell[sel]
            if on:
                app.rect(4, yy, W - 8, H_ENT - 1, fill=cp0.WHITE)
            ty = yy + (H_ENT - 1 - 15) // 2 - 1
            app.text(10, ty, ha.short_name(it)[:22], size=15,
                     color=cp0.BLACK if on else cp0.WHITE)
            app.text(10, ty, state_summary(it), size=13,
                     color=cp0.BLACK if on else cp0.MID, align="right", width=W - 20)

    if total > view_h:
        bh = max(6, view_h * view_h // total)
        by = Y0 + (view_h - bh) * scroll // max(1, total - view_h)
        app.rect(W - 3, by, 2, bh, fill=cp0.DIM)

    it = ents[sel]
    dom = it.get("domain")
    if dom == "number":
        act = "enter set"
    elif dom == "humidifier":
        act = "enter open"
    elif dom in ha.TOGGLE_DOMAINS:
        act = "enter toggle"
    else:
        act = "enter view"
    app.hint("%s · space talk · t type · ? · esc" % act)


# ---------------------------------------------------------------- empty/error/setup
def _center(app, lines):
    y = 54
    for s, size, col in lines:
        app.text(0, y, s, size=size, color=col, align="center", width=W)
        y += size + 8


def _empty(app):
    _center(app, [
        ("no entities yet", 17, cp0.WHITE),
        ("in Home Assistant, label entities", 13, cp0.MID),
        ("'Cardputer' and they appear here", 13, cp0.MID),
    ])
    app.hint("space talk · r refresh · ? help · esc")


def _error(app, err):
    _center(app, [
        ("can't reach Home Assistant", 15, cp0.WHITE),
        (err or "check the network", 12, cp0.MID),
    ])
    app.hint("r retry · ? help · esc")


def _setup(app):
    _center(app, [
        ("setup needed", 17, cp0.WHITE),
        ("no HA token on this device yet", 13, cp0.MID),
        ("save a long-lived token to", 12, cp0.DIM),
        ("~/.config/cp0/tokens/ha-token", 12, cp0.DIM),
    ])
    app.hint("? help · esc")


def _need_url(app):
    _center(app, [
        ("setup needed", 17, cp0.WHITE),
        ("no Home Assistant address set", 13, cp0.MID),
        ("set %s in" % ha.URL_KEY, 12, cp0.DIM),
        ("~/.config/cp0/settings", 12, cp0.DIM),
    ])
    app.hint("? help · esc")


def home_keys(data, ents, sel):
    """The ? keys block for the main list, matching whatever its hint shows."""
    if not data["areas"] and not ha.FAKE and (not ha.url_set() or not ha.token_present()):
        return None
    if ents:
        dom = ents[sel].get("domain")
        act = ("set" if dom == "number" else "open" if dom == "humidifier" else
               "toggle" if dom in ha.TOGGLE_DOMAINS else "view")
        return [("enter", act + " the selected entity"), ("space", "talk to Home Assistant"),
                ("t", "type a request"), ("r", "refresh now")]
    return [("space", "talk to Home Assistant"), ("t", "type a request"), ("r", "refresh now")]


def about(app, keys=None):
    app.message(
        "home controls Home Assistant entities.\n\n"
        "It shows whatever you label 'Cardputer' in Home Assistant, listed by "
        "a template sensor named sensor.cardputer_manifest. Entities are grouped "
        "by area: switches and lights toggle, numbers step, sensors are "
        "read-only.\n\n"
        "Enter toggles a switch or light, or opens a panel for a humidifier "
        "(power, target humidity, mode) or a number.\n\n"
        "Space talks: say something like '<thing> off' or 'what's the <sensor>' "
        "and Home Assistant's own assistant does it and answers out loud (t "
        "types it instead). Harder requests: the agent app.\n\n"
        "HOME_URL in ~/.config/cp0/settings is the server address; HOME_LAN_URL "
        "is an optional fallback. The token lives in ~/.config/cp0/tokens/ha-token "
        "and is never shown. A token from a separate non-admin user is easy to "
        "revoke: delete that user.",
        title="home  about", keys=keys)


# ---------------------------------------------------------------- detail panels
def number_detail(app, it):
    st = it.get("state") or {}
    at = st.get("attributes") or {}
    mn = float(at.get("min", 0))
    mx = float(at.get("max", 100))
    step = float(at.get("step", 1)) or 1.0
    try:
        val = float(st.get("state"))
    except (TypeError, ValueError):
        val = mn
    whole = step == int(step)
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("hass", right=it.get("area", ""))
            app.text(0, 32, ha.short_name(it), size=15, bold=True, align="center", width=W)
            shown = int(val) if whole else round(val, 1)
            W_.ctext(app, W // 2, 82, str(shown), size=44, bold=True)
            frac = (val - mn) / (mx - mn) if mx > mn else 0
            W_.meter(app, 40, 120, W - 80, frac)
            app.text(8, 119, "%g" % mn, size=10, color=cp0.DIM)
            app.text(0, 119, "%g" % mx, size=10, color=cp0.DIM, align="right", width=W - 8)
            app.hint("up/down adjust · enter set · esc back")
            app.show()
            for k in app.keys(0.3):
                n = k.name
                if n in ("up", "f", "right"):
                    val = min(mx, val + step)
                elif n in ("down", "x", "left"):
                    val = max(mn, val - step)
                elif n == "enter":
                    ok = ha.set_number(it["entity_id"], int(val) if whole else val)
                    cp0.tone(1200 if ok else 320, 45)
                    return
                elif n in ("esc", "del"):
                    return
    finally:
        app.esc_quits = old


def humidifier_detail(app, it):
    st = it.get("state") or {}
    at = st.get("attributes") or {}
    on = ha.is_on(st)
    tgt = int(at.get("humidity", 50))
    mn = int(at.get("min_humidity", 40))
    mx = int(at.get("max_humidity", 80))
    modes = at.get("available_modes") or ["normal", "auto"]
    mode = at.get("mode", modes[0])
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("hass", right=it.get("area", ""))
            app.text(0, 28, ha.short_name(it), size=15, bold=True, align="center", width=W)
            app.text(10, 54, "power  [t]", size=14, color=cp0.MID)
            app.text(10, 54, "ON" if on else "OFF", size=14, bold=True,
                     align="right", width=W - 20)
            app.text(10, 80, "target", size=14, color=cp0.MID)
            W_.ctext(app, W - 44, 86, "%d%%" % tgt, size=22, bold=True)
            frac = (tgt - mn) / (mx - mn) if mx > mn else 0
            W_.meter(app, 10, 104, W - 20, frac)
            app.text(10, 120, "mode  [m]   " + str(mode), size=13, color=cp0.MID)
            app.hint("up/down target · enter set · ? · esc")
            app.show()
            for k in app.keys(0.3):
                n = k.name
                if n == "t":
                    on = not on
                    ha.toggle(it["entity_id"])
                    cp0.tone(1000, 30)
                elif n in ("up", "f", "right"):
                    tgt = min(mx, tgt + 1)
                elif n in ("down", "x", "left"):
                    tgt = max(mn, tgt - 1)
                elif n == "m" and modes:
                    i = modes.index(mode) if mode in modes else -1
                    mode = modes[(i + 1) % len(modes)]
                    ha.set_mode(it["entity_id"], mode)
                    cp0.tone(900, 30)
                elif n in ("?", "help"):
                    app.message("humidifier detail panel.", title="home  about",
                                keys=[("t", "toggle power"), ("m", "cycle mode"),
                                      ("up/down", "adjust target humidity"),
                                      ("enter", "set target humidity")])
                elif n == "enter":
                    ok = ha.set_humidity(it["entity_id"], tgt)
                    cp0.tone(1200 if ok else 320, 45)
                elif n in ("esc", "del"):
                    return
    finally:
        app.esc_quits = old


def sensor_detail(app, it):
    st = it.get("state") or {}
    at = st.get("attributes") or {}
    u = at.get("unit_of_measurement", "")
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("hass", right=it.get("area", ""))
            app.text(0, 36, ha.short_name(it), size=15, bold=True, align="center", width=W)
            val = str(st.get("state", "?")) + ((" " + u) if u else "")
            W_.ctext(app, W // 2, 92, val, size=34, bold=True)
            app.text(0, 130, "read-only", size=11, color=cp0.DIM, align="center", width=W)
            app.hint("esc back")
            app.show()
            for k in app.keys(0.5):
                if k.name in ("esc", "del", "enter"):
                    return
    finally:
        app.esc_quits = old


def activate(app, it):
    """Enter on an entity: toggle, or open the right detail panel."""
    dom = it.get("domain")
    if dom == "number":
        number_detail(app, it)
    elif dom == "humidifier":
        humidifier_detail(app, it)
    elif dom in ha.TOGGLE_DOMAINS:
        ok = ha.toggle(it["entity_id"])
        cp0.tone(1200 if ok else 320, 40)
    else:
        sensor_detail(app, it)


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("hass", fps=20)
    app.busy("connecting to home assistant...")
    data = ha.fetch()
    last = time.time()
    sel = 0
    need = True
    job = None
    while app.running:
        app.esc_quits = True
        ents = _flat(data)
        if sel >= len(ents):
            sel = max(0, len(ents) - 1)

        # Refresh state in the background so the UI (and esc) never freeze.
        if job is None and time.time() - last > REFRESH:
            job = app.background(ha.fetch)
        if job is not None and job["done"]:
            new = job.get("result")
            if new is not None:
                data = new
                need = True
            last = time.time()
            job = None

        if need:
            app.clear()
            draw_home(app, data, sel)
            app.show()
            need = False

        for k in app.keys(0.5):
            need = True
            ents = _flat(data)
            n = k.name
            if n in ("down", "x", "j"):
                sel = min(len(ents) - 1, sel + 1) if ents else 0
            elif n in ("up", "f", "k"):
                sel = max(0, sel - 1)
            elif n == "enter" and ents:
                activate(app, ents[sel])
                data = ha.fetch()
                last = time.time()
            elif n in ("space", "t") and (ha.FAKE or (ha.url_set() and ha.token_present())):
                talk.run(app, "voice" if n == "space" else "type", data)
                data = ha.fetch()
                last = time.time()
            elif n == "r":
                app.busy("refreshing...")
                data = ha.fetch()
                last = time.time()
            elif n in ("?", "help"):
                about(app, keys=home_keys(data, ents, sel))


if __name__ == "__main__":
    main()
