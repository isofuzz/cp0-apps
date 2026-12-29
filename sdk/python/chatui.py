"""chatui.py: shared chat UI for every CardputerZero chat app.

One implementation in the SDK, used by the directchat (lora/subghz/ir) and
meshchat (meshtastic/meshcore) runners, not copied per app.

It drives any chatradio `Radio` (open/close/send_text/poll, plus optional
contacts()/channels() gated by the has_contacts / has_channels / supports_dm
capability flags). The log view, compose line, up/down scroll and scrollbar, the
header with the link status folded in, the Channels view and the Contacts-to-DM
view all live here. Each host app's main.py stays thin: it builds the radio,
owns its own settings screen, and calls chatui.run(...).

Two conveniences live here too, in the Tab menu so they don't collide with the
compose line (which takes every letter key):
  * keep awake: hold the screen on (awake.KeepAwake) so it doesn't blank
    mid-conversation and miss traffic; released when the app exits.
  * log chat: append each line to a per-chat JSONL and reload it on open, so the
    conversation survives a crash or hard power-off.
Both are opt-in, persisted by the host via save_pref.
"""
import json
import os
import time

import cp0
import chatradio as rad
import awake

W, H = cp0.W, cp0.H
LOG_Y0, LOG_Y1 = 28, 132
MAX_MESSAGES = 200
_LINE_H = {"meta": 13, "text": 13, "gap": 3}
_LOG_DIR = os.path.expanduser("~/.local/share/cp0/chatlog")


# ---------------------------------------------------------------- chat log (persistence)
def log_file(name):
    return os.path.join(_LOG_DIR, "%s.jsonl" % name)


def log_append(path, m):
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(m) + "\n")
    except Exception:  # noqa: BLE001  (logging must never break the chat)
        pass


def log_load(path, limit):
    if not path or not os.path.exists(path):
        return []
    out = []
    try:
        with open(path) as f:
            for ln in f.readlines()[-limit:]:
                ln = ln.strip()
                if ln:
                    out.append(json.loads(ln))
    except Exception:  # noqa: BLE001
        return []
    return out


# ---------------------------------------------------------------- small helpers
def now_str():
    return time.strftime("%H:%M")


def ago(ts):
    if not ts:
        return "--"
    d = int(time.time() - ts)
    if d < 0:
        return "now"
    if d < 60:
        return "%ds" % d
    if d < 3600:
        return "%dm" % (d // 60)
    return "%dh" % (d // 3600)


def clip_left(app, s, width, size, bold=False):
    if app.text_width(s, size, bold) <= width:
        return s
    while s and app.text_width("…" + s, size, bold) > width:
        s = s[1:]
    return "…" + s


def clip_right(app, s, width, size, bold=False):
    if app.text_width(s, size, bold) <= width:
        return s
    while s and app.text_width(s + "…", size, bold) > width:
        s = s[:-1]
    return s + "…"


# ---------------------------------------------------------------- conversation model
def channel_name(radio, idx):
    for c in (radio.channels() or []):
        if c.index == idx:
            return c.name
    return "channel %d" % idx


def conv_label(radio, active):
    if active["kind"] == "dm":
        return "DM " + active.get("name", "?")
    return channel_name(radio, active["idx"])


def header_right(radio, active, tag, gps_token=None):
    """tag (mode/band from the host app) + channel/DM + the live link signal,
    folded into the top-right so the bottom is free for messages."""
    parts = [tag, conv_label(radio, active)]
    if radio.error:
        parts.append("offline")
    elif not radio.ok:
        parts.append("…")
    elif radio.last_rssi is not None:
        parts.append("%ddBm" % radio.last_rssi)
    elif radio.last_rx_at:
        parts.append("heard %s" % ago(radio.last_rx_at))
    if gps_token:
        parts.append(gps_token)
    return " · ".join(p for p in parts if p)


def visible_messages(messages, active):
    if active["kind"] == "dm":
        peer = active["peer"]
        return [m for m in messages if m["dm_peer"] == peer]
    idx = active["idx"]
    return [m for m in messages if m["dm_peer"] is None and m["chan"] == idx]


# ---------------------------------------------------------------- log
def build_lines(app, messages):
    lines = []
    for m in messages:
        lines.append(("meta", m))
        for ln in app.wrap(m["text"], width=W - 20, size=11):
            lines.append(("text", (ln, m["dir"])))
        lines.append(("gap", None))
    return lines


def draw_log(app, messages, scroll):
    if not messages:
        app.text(0, 68, "no messages yet", size=13, color=cp0.MID, align="center", width=W)
        app.text(0, 88, "type below, Enter to send", size=11, color=cp0.DIM, align="center", width=W)
        return 0
    lines = build_lines(app, messages)
    total = len(lines)
    scroll = max(0, min(scroll, total - 1))
    y = LOG_Y1
    i = total - 1 - scroll
    placed = []
    hit_top = False
    while i >= 0:
        kind, val = lines[i]
        h = _LINE_H[kind]
        if y - h < LOG_Y0:
            break
        y -= h
        placed.append((y, kind, val))
        i -= 1
    else:
        hit_top = True
    for py, kind, val in placed:
        if kind == "meta":
            _draw_meta(app, py, val)
        elif kind == "text":
            ln, side = val
            if side == "rx":
                app.text(14, py, ln, size=11, color=cp0.WHITE)
            else:
                app.text(8, py, ln, size=11, color=cp0.WHITE, align="right", width=W - 20)
    shown = len(placed)
    if total > shown and shown > 0:
        avail = LOG_Y1 - LOG_Y0
        th = max(10, int(avail * shown / total))
        rng = max(1, total - shown)
        top_idx = total - scroll - shown
        frac = max(0.0, min(1.0, top_idx / rng))
        ty = LOG_Y0 + int((avail - th) * frac)
        app.rect(W - 2, LOG_Y0, 1, avail, fill=cp0.DIM)
        app.rect(W - 3, ty, 2, th, fill=cp0.WHITE)
    return scroll if hit_top else scroll + 1


def _draw_meta(app, y, m):
    if m["dir"] == "rx":
        app.text(10, y, (m["nick"] or "anon")[:14], size=11, color=cp0.WHITE, bold=True)
        stats = []
        if m["rssi"] is not None:
            stats.append("%ddBm" % m["rssi"])
        if m["snr"] is not None:
            stats.append("snr%d" % m["snr"])
        stats.append(m["time"])
        app.text(10, y, "  ".join(stats), size=11, color=cp0.DIM, align="right", width=W - 20)
    else:
        app.text(10, y, "%s · %s" % (m["time"], m["status"]), size=11, color=cp0.DIM)
        app.text(8, y, "you", size=11, color=cp0.WHITE, bold=True, align="right", width=W - 16)


# ---------------------------------------------------------------- chat screen
def draw_chat(app, radio, title, tag, messages, buf, scroll, active, gps_token=None,
              keep_awake=False, logging=False):
    app.clear()
    app.text(8, 4, title, size=15, bold=True)
    app.text(8, 6, clip_right(app, header_right(radio, active, tag, gps_token), W - 70, 11),
             size=11, color=cp0.MID, align="right", width=W - 16)
    app.line(8, 24, W - 8, 24, cp0.DIM)
    vis = visible_messages(messages, active)
    max_scroll = draw_log(app, vis, scroll)
    app.line(8, 135, W - 8, 135, cp0.DIM)
    shown = "".join(buf)
    prompt, cursor = "> ", "_"
    reserve = app.text_width(prompt + cursor, 13)
    if shown:
        tail = clip_left(app, shown, W - 16 - reserve, 13)
        app.text(8, 137, prompt + tail + cursor, size=13, color=cp0.WHITE)
    else:
        app.text(8, 137, "type a message", size=13, color=cp0.DIM)
    flags = [w for w, on in (("awake", keep_awake), ("rec", logging)) if on]
    hint = "enter send · tab menu · esc quit"
    if flags:
        hint += "   [" + " ".join(flags) + "]"
    app.hint(hint)
    return max_scroll


# ---------------------------------------------------------------- channels view
def channels_screen(app, radio, active):
    chans = radio.channels() or []
    if not chans:
        app.message("this backend has no channels", title="channels")
        return active
    sel = 0
    for i, c in enumerate(chans):
        if active["kind"] == "chan" and c.index == active["idx"]:
            sel = i
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            rows = [(c.name, "active" if (active["kind"] == "chan" and c.index == active["idx"]) else "")
                    for c in chans]
            app.clear()
            app.title("channels", right="%d" % len(chans))
            app.list(rows, sel)
            app.hint("enter open  esc back")
            app.show()
            for k in app.keys(0.5):
                if k.name in ("up", "f", "k"):
                    sel = (sel - 1) % len(chans)
                elif k.name in ("down", "x", "j"):
                    sel = (sel + 1) % len(chans)
                elif k.name == "enter":
                    return {"kind": "chan", "idx": chans[sel].index}
                elif k.name in ("esc", "del"):
                    return active
    finally:
        app.esc_quits = old
    return active


# ---------------------------------------------------------------- contacts view
def contacts_screen(app, radio, active):
    contacts = radio.contacts()
    if contacts is None:
        app.message("this backend has no contacts", title="contacts")
        return active
    if not contacts:
        app.message("no one heard yet.\nmessages you receive add their\nsender here.", title="contacts")
        return active
    sel = 0
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            rows = []
            for c in contacts:
                meta = ago(c.last_heard)
                if c.rssi is not None:
                    meta += "  %ddBm" % c.rssi
                elif c.snr is not None:
                    meta += "  snr %.0fdB" % c.snr
                rows.append((c.name[:18], meta))
            app.clear()
            title = "contacts" + (" · enter=DM" if radio.supports_dm else "")
            app.title(title, right="%d" % len(contacts))
            app.list(rows, sel)
            app.hint("enter DM  esc back" if radio.supports_dm else "esc back")
            app.show()
            for k in app.keys(0.5):
                if k.name in ("up", "f", "k"):
                    sel = (sel - 1) % len(contacts)
                elif k.name in ("down", "x", "j"):
                    sel = (sel + 1) % len(contacts)
                elif k.name == "enter":
                    if radio.supports_dm:
                        c = contacts[sel]
                        return {"kind": "dm", "peer": c.peer, "name": c.name}
                elif k.name in ("esc", "del"):
                    return active
    finally:
        app.esc_quits = old
    return active


def nav_menu(app, radio, has_location=False, keep_awake=None, logging=None):
    labels, tokens = [], []

    def add(label, token):
        labels.append(label)
        tokens.append(token)

    if radio.has_channels:
        add("channels", "channels")
    if radio.has_contacts:
        add("contacts", "contacts")
    if has_location:
        add("send location", "location")
    if keep_awake is not None:
        add("keep awake: " + ("on" if keep_awake else "off"), "awake")
    if logging is not None:
        add("log chat: " + ("on" if logging else "off"), "log")
    add("settings", "settings")
    add("help", "help")
    choice = app.menu(labels, title="menu")
    return None if choice is None else tokens[choice]


CHAT_KEYS = [("enter", "send the message"), ("tab", "menu: channels, settings, help"),
             ("up/down", "scroll the log"), ("del", "delete a character")]
CHAT_ABOUT = ("just type: every other key goes into the message. ? is a letter here, "
              "so this page lives in the tab menu.")


# ---------------------------------------------------------------- the loop
def _default_active(initial_channel):
    return {"kind": "chan", "idx": int(initial_channel() if callable(initial_channel) else initial_channel)}


def _start(make_radio):
    try:
        r = make_radio()
        r.open()
        return r
    except Exception as e:  # noqa: BLE001  (defensive; open() is non-blocking)
        r = make_radio()
        r.error = "%s: %s" % (type(e).__name__, e)
        return r


def run(app, make_radio, settings_fn, header_tag, title="chat",
        initial_channel=0, error_hint=None, gps_token=None, location_body=None,
        prefs=None, save_pref=None, log_name=None):
    """Drive the chat UI. The host app provides:
      make_radio()      -> Radio (unopened)
      settings_fn(app)  -> bool (True if the radio must be re-opened)
      header_tag(radio) -> short str for the header (mode/band)
      initial_channel   -> int or callable giving the starting channel index
      error_hint(radio) -> str shown when the radio is unavailable (optional)
      gps_token()       -> short header token (e.g. 'gps'/'gps?') or None (optional)
      location_body()   -> a 'send location' message body, or None if no fix (optional)
      prefs             -> dict with 'awake'/'log' initial bools (menu toggles)
      save_pref(k, v)   -> persist a toggle change (optional)
      log_name          -> basename for the chat log file; enables logging if set
    """
    prefs = prefs or {}
    log_path = log_file(log_name) if log_name else None
    keep_awake = bool(prefs.get("awake"))
    logging = bool(log_path) and bool(prefs.get("log"))
    ka = awake.KeepAwake(app_name="cp0-" + (log_name or "chat"))
    if keep_awake:
        keep_awake = ka.enable()                   # reflect whether it actually took

    def load_history():
        return log_load(log_path, MAX_MESSAGES) if logging else []

    radio = _start(make_radio)
    messages, buf, scroll = load_history(), [], 0

    def record(m):
        messages.append(m)
        del messages[:-MAX_MESSAGES]
        if logging:
            log_append(log_path, m)

    active = _default_active(initial_channel)
    need_draw, last_draw, shown_error_for = True, 0.0, None
    last_probe = time.time()
    try:
        while app.running:
            # hotplug: while the radio is down, silently re-create it every few
            # seconds so seating the cap recovers without a relaunch. The error
            # dialog below still fires once; repeat failures stay quiet.
            if not radio.ok and time.time() - last_probe > 3.0:
                last_probe = time.time()
                if id(radio) == shown_error_for:
                    radio.close()
                    radio = _start(make_radio)
                    if radio.error:
                        shown_error_for = id(radio)
                    else:
                        need_draw = True
            if radio.error and id(radio) != shown_error_for:
                shown_error_for = id(radio)
                hint = (error_hint(radio) if error_hint else None) or \
                    ("radio unavailable:\n%s\n\npress Tab -> settings to retry." % (radio.error or "?"))
                app.message(hint, title="unavailable")
                need_draw = True
                if not app.running:
                    break
                continue
            for k in app.keys(0.12, raw=True):   # typing a message
                if k.name == "tab":
                    has_loc = bool(location_body and location_body())
                    dest = nav_menu(app, radio, has_location=has_loc,
                                    keep_awake=keep_awake,
                                    logging=(logging if log_path else None))
                    if dest == "awake":
                        keep_awake = ka.set(not keep_awake)
                        if save_pref:
                            save_pref("awake", keep_awake)
                    elif dest == "log":
                        logging = not logging
                        if save_pref:
                            save_pref("log", logging)
                        if logging:                      # capture the on-screen convo too
                            for m in messages:
                                log_append(log_path, m)
                    elif dest == "help":
                        app.message(CHAT_ABOUT, title="%s  help" % title, keys=CHAT_KEYS)
                    elif dest == "channels":
                        active = channels_screen(app, radio, active)
                    elif dest == "contacts":
                        active = contacts_screen(app, radio, active)
                    elif dest == "location":
                        body = location_body() if location_body else None
                        if body:
                            if active["kind"] == "dm":
                                ok = radio.send_text(body, dm_peer=active["peer"])
                                chan, peer = None, active["peer"]
                            else:
                                ok = radio.send_text(body, channel=active["idx"])
                                chan, peer = active["idx"], None
                            record({"dir": "tx", "nick": "", "text": body, "rssi": None,
                                    "snr": None, "time": now_str(),
                                    "status": "sent" if ok else "radio off",
                                    "chan": chan, "dm_peer": peer})
                    elif dest == "settings":
                        if settings_fn(app):
                            radio.close()
                            radio = _start(make_radio)
                            shown_error_for = None
                            messages[:] = load_history()
                            active = _default_active(initial_channel)
                        else:
                            active = _default_active(initial_channel) if active["kind"] == "chan" else active
                    scroll = 0
                    need_draw = True
                elif k.name == "enter":
                    text = "".join(buf).strip()
                    if text:
                        if active["kind"] == "dm":
                            ok = radio.send_text(text, dm_peer=active["peer"])
                            chan, peer = None, active["peer"]
                        else:
                            ok = radio.send_text(text, channel=active["idx"])
                            chan, peer = active["idx"], None
                        record({"dir": "tx", "nick": "", "text": text, "rssi": None,
                                "snr": None, "time": now_str(),
                                "status": "sent" if ok else "radio off",
                                "chan": chan, "dm_peer": peer})
                        buf = []
                        scroll = 0
                    need_draw = True
                elif k.name == "del":
                    if buf:
                        buf.pop()
                    need_draw = True
                elif k.name == "up":
                    scroll += 1
                    need_draw = True
                elif k.name == "down":
                    scroll = max(0, scroll - 1)
                    need_draw = True
                elif k.ch:
                    if len("".join(buf)) < rad.TEXT_MAX:
                        buf.append(k.ch)
                    need_draw = True
            if not app.running:
                break
            for m in radio.poll():
                record({"dir": "rx", "nick": m.nick, "text": m.text, "rssi": m.rssi,
                        "snr": m.snr, "time": now_str(), "status": "",
                        "chan": (None if m.is_dm else (m.channel if m.channel is not None else 0)),
                        "dm_peer": (m.peer if m.is_dm else None)})
                scroll = 0
                need_draw = True
            now = time.time()
            if need_draw or now - last_draw >= 1.0:
                max_scroll = draw_chat(app, radio, title, header_tag(radio), messages, buf, scroll,
                                       active, gps_token() if gps_token else None,
                                       keep_awake=keep_awake, logging=logging)
                scroll = min(scroll, max_scroll)
                app.show()
                need_draw = False
                last_draw = now
    finally:
        ka.close()
        radio.close()
