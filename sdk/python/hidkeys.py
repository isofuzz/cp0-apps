#!/usr/bin/env python3
"""Transport-agnostic HID keyboard core: Ducky-style parsing and the US-layout
keycode tables, shared by every badXX backend.

This is the reusable half of the old badusb app, lifted out verbatim so it has
NOTHING to do with how the keystrokes finally leave the device. It turns
Ducky-style text into steps, and steps into 8-byte boot-keyboard reports. A
backend (BLE today in blehid.py; a wired USB-HID micro later) consumes those
reports; this module never touches a bus, a socket, or a cable.

Pure functions, no I/O, no root, no device needed. Both main.py (the GUI) and
cli.py (the JSON CLI) import this; selftest in cli.py exercises it fully and
runs anywhere, including on a laptop.

Report format: 8 bytes = [modifier, reserved, key1..key6], the USB HID
boot-keyboard report. BLE HOGP uses the identical layout, which is why this
core is shared unchanged.
"""

# ---------------------------------------------------------------- HID tables
# USB HID usage IDs for a US keyboard, boot-protocol report. Values are the
# standard ones from the USB HID Usage Tables (0x07 Keyboard/Keypad page).
MODIFIER_BITS = {"ctrl": 0x01, "shift": 0x02, "alt": 0x04, "gui": 0x08}

_MOD_NAMES = {"GUI": "gui", "WINDOWS": "gui", "COMMAND": "gui", "SUPER": "gui",
              "CTRL": "ctrl", "CONTROL": "ctrl",
              "ALT": "alt", "MENU": "alt",
              "SHIFT": "shift"}

# Named, non-character keys (STRING handles everything else, char by char).
NAMED_KEYS = {
    "ENTER": 0x28, "RETURN": 0x28, "ESC": 0x29, "ESCAPE": 0x29,
    "BACKSPACE": 0x2A, "TAB": 0x2B, "SPACE": 0x2C,
    "CAPSLOCK": 0x39,
    "F1": 0x3A, "F2": 0x3B, "F3": 0x3C, "F4": 0x3D, "F5": 0x3E, "F6": 0x3F,
    "F7": 0x40, "F8": 0x41, "F9": 0x42, "F10": 0x43, "F11": 0x44, "F12": 0x45,
    "INSERT": 0x49, "HOME": 0x4A, "PAGEUP": 0x4B, "DELETE": 0x4C, "DEL": 0x4C,
    "END": 0x4D, "PAGEDOWN": 0x4E,
    "RIGHT": 0x4F, "LEFT": 0x50, "DOWN": 0x51, "UP": 0x52,
}

# Printable US-layout characters: char -> (keycode, needs_shift).
US_LAYOUT = {}
for _i, _c in enumerate("abcdefghijklmnopqrstuvwxyz"):
    US_LAYOUT[_c] = (0x04 + _i, False)
    US_LAYOUT[_c.upper()] = (0x04 + _i, True)
for _i, _c in enumerate("123456789"):
    US_LAYOUT[_c] = (0x1E + _i, False)
US_LAYOUT["0"] = (0x27, False)
for _c, _s in zip("!@#$%^&*()", "123456789" "0"):
    US_LAYOUT[_c] = (US_LAYOUT[_s][0], True)
US_LAYOUT[" "] = (0x2C, False)
_PUNCT = {
    "-": (0x2D, False), "_": (0x2D, True),
    "=": (0x2E, False), "+": (0x2E, True),
    "[": (0x2F, False), "{": (0x2F, True),
    "]": (0x30, False), "}": (0x30, True),
    "\\": (0x31, False), "|": (0x31, True),
    ";": (0x33, False), ":": (0x33, True),
    "'": (0x34, False), '"': (0x34, True),
    "`": (0x35, False), "~": (0x35, True),
    ",": (0x36, False), "<": (0x36, True),
    ".": (0x37, False), ">": (0x37, True),
    "/": (0x38, False), "?": (0x38, True),
}
US_LAYOUT.update(_PUNCT)


def char_to_keycode(ch):
    """(keycode, needs_shift) for one printable char, or None if unsupported."""
    return US_LAYOUT.get(ch)


# ---------------------------------------------------------------- parsing
def _parse_line(raw, n):
    """One Ducky-style line -> a step dict, or None for a blank/REM line.

    kind "delay"  : ms
    kind "string" : text
    kind "combo"  : mods (list), keycode (int or None for a bare modifier),
                    keyname (the token, for display)
    kind "error"  : message (bad syntax or an unknown key name)
    Every step carries n (1-based line number) and raw (the original line),
    plus a human label for the preview list.
    """
    line = raw.strip()
    if not line or line.upper().startswith("REM"):
        return None
    tokens = line.split()
    head = tokens[0].upper()

    if head == "DELAY":
        if len(tokens) != 2 or not tokens[1].isdigit():
            return {"n": n, "raw": raw, "kind": "error",
                     "message": "DELAY needs one number, in milliseconds",
                     "label": "? bad delay: %s" % line}
        ms = int(tokens[1])
        return {"n": n, "raw": raw, "kind": "delay", "ms": ms,
                 "label": "wait %d ms" % ms}

    if head == "STRING":
        text = line.split(" ", 1)[1] if " " in line else ""
        shown = text if len(text) <= 28 else text[:27] + "…"
        return {"n": n, "raw": raw, "kind": "string", "text": text,
                 "label": "type: %s" % shown}

    # A combo: zero or more modifier names, then an optional final key (a
    # named key, or one printable character). "GUI" alone means "press GUI".
    mods, key_token, bad = [], None, None
    for i, t in enumerate(tokens):
        tu = t.upper()
        if tu in _MOD_NAMES:
            mods.append(_MOD_NAMES[tu])
        elif i == len(tokens) - 1:
            key_token = t
        else:
            bad = t
            break
    if bad is not None:
        return {"n": n, "raw": raw, "kind": "error",
                 "message": "unrecognized key '%s'" % bad,
                 "label": "? unknown key: %s" % bad}

    keycode, keyname, need_shift = None, None, False
    if key_token is not None:
        tu = key_token.upper()
        if tu in _MOD_NAMES and len(tokens) == 1:
            keyname = tu                         # e.g. a bare "CTRL" line
        elif tu in NAMED_KEYS:
            keycode, keyname = NAMED_KEYS[tu], tu
        elif len(key_token) == 1 and key_token in US_LAYOUT:
            keycode, need_shift = US_LAYOUT[key_token]
            keyname = key_token
        else:
            return {"n": n, "raw": raw, "kind": "error",
                     "message": "unrecognized key '%s'" % key_token,
                     "label": "? unknown key: %s" % key_token}
    elif not mods:
        return {"n": n, "raw": raw, "kind": "error",
                 "message": "nothing to press", "label": "? empty line"}
    else:
        keyname = "+".join(m.upper() for m in mods)

    if need_shift and "shift" not in mods:
        mods.append("shift")
    modbyte = 0
    for m in mods:
        modbyte |= MODIFIER_BITS[m]
    label = "+".join(m.upper() for m in mods)
    if key_token is not None and keyname not in label.split("+"):
        label = (label + " + " + keyname) if label else keyname
    elif not label:
        label = keyname
    return {"n": n, "raw": raw, "kind": "combo", "mods": mods,
             "modbyte": modbyte, "keycode": keycode, "keyname": keyname,
             "label": label}


def parse_script(text):
    """Ducky-style script text -> list of step dicts (see _parse_line).
    Blank lines and REM comments are dropped; everything else, including
    lines that don't parse, becomes one step so the preview shows it."""
    steps = []
    for i, raw in enumerate((text or "").splitlines(), 1):
        st = _parse_line(raw, i)
        if st is not None:
            steps.append(st)
    return steps


def has_errors(steps):
    return any(s["kind"] == "error" for s in steps)


# ---------------------------------------------------------------- reports
def steps_to_reports(steps):
    """Steps -> a flat list of ops in send order: ("report", 8 bytes) for a
    press immediately followed by its all-zero release, or ("delay", ms).
    Pure and side-effect free; used both to drive a backend and to count
    what a run will actually send."""
    ops = []
    release = bytes(8)
    for st in steps:
        if st["kind"] == "delay":
            ops.append(("delay", st["ms"]))
        elif st["kind"] == "combo":
            kc = st.get("keycode") or 0
            ops.append(("report", bytes([st["modbyte"], 0, kc, 0, 0, 0, 0, 0])))
            ops.append(("report", release))
        elif st["kind"] == "string":
            for ch in st["text"]:
                hit = US_LAYOUT.get(ch)
                if hit is None:
                    continue                      # unsupported char: skip it
                kc, shift = hit
                mb = MODIFIER_BITS["shift"] if shift else 0
                ops.append(("report", bytes([mb, 0, kc, 0, 0, 0, 0, 0])))
                ops.append(("report", release))
        # "error" steps send nothing
    return ops


# ---------------------------------------------------------------- demo payloads
# Benign only: these open a text editor or a browser (via the generic
# "press the GUI/Super key, type an app name" idiom most desktops use for
# their app search) and type a harmless line. No credential harvesting, no
# shell commands, no downloads. Write your own for anything else.
DEMOS = [
    {"id": "hello", "name": "say hello",
     "desc": "types one friendly line into whatever has focus",
     "script": "STRING Hello from CardputerZero over Bluetooth. Harmless typing test.\nENTER"},
    {"id": "editor", "name": "open text editor",
     "desc": "opens a text editor and types a short note",
     "script": ("REM opens a text editor and types a short note\n"
                "GUI\nDELAY 500\nSTRING text editor\nENTER\nDELAY 1200\n"
                "STRING Hello! This was typed by a CardputerZero running badbt, "
                "a Bluetooth keyboard demo.\nENTER")},
    {"id": "browser", "name": "open example.com",
     "desc": "opens a browser to a safe, static test page",
     "script": ("REM opens a browser to example.com, a safe test domain\n"
                "GUI\nDELAY 500\nSTRING web browser\nENTER\nDELAY 1500\n"
                "STRING example.com\nENTER")},
]


def demo_by_id(demo_id):
    for d in DEMOS:
        if d["id"] == demo_id:
            return d
    return None


def custom_script(text):
    """Wrap typed text as a script that only types it: no auto-launch, no
    auto-enter. The user reviews it in the preview screen like any payload."""
    return "STRING %s" % (text or "")
