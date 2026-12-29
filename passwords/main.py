#!/usr/bin/env python3
"""pass: an offline password generator and TOTP authenticator for the CardputerZero.

Two screens; Tab switches between them. It uses no network, and nothing leaves
the device.

  GENERATE  a password from the stdlib `secrets` module (a CSPRNG). Toggle the
            four character classes with l/u/d/s, change the length with
            up/down (8..64), and press g or enter to generate. Every enabled
            class appears at least once. A rough entropy estimate
            (length x log2(pool size)) is shown.
  TOTP      press enter, type a base32 secret, and it shows the current
            RFC 6238 code (6 digits, 30 s step, SHA1) with a countdown bar.
            Stdlib only. A bad or empty secret shows a message instead of
            crashing.

`gen_password(length, sets)` and `totp(secret, when=None)` don't need cp0 or
PIL, so they can be tested on any computer:
    python3 -c "import main; main._selftest()"
cp0 is imported inside main(); only the GUI needs it.

Preview on a computer:
    tools/cp0-preview apps/pass "l d g tab enter text:GEZDGNBVGY3TQOJQ enter"
"""
import math
import time

# ---------------------------------------------------------------- pure logic
# stdlib only, so `import main` works without cp0 or PIL.

CHARSETS = {
    "lower": "abcdefghijklmnopqrstuvwxyz",
    "upper": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "digits": "0123456789",
    "symbols": "!@#$%^&*()-_=+[]{};:,.?/",
}
# Display and toggle-key order for the four classes.
ORDER = (("l", "lower"), ("u", "upper"), ("d", "digits"), ("s", "symbols"))

MIN_LEN, MAX_LEN = 8, 64


def _enabled(sets):
    """Which class names are on. `sets` may be a {name: bool} dict or any
    iterable of enabled names. Order follows CHARSETS (stable output)."""
    if isinstance(sets, dict):
        return [n for n in CHARSETS if sets.get(n)]
    want = set(sets)
    return [n for n in CHARSETS if n in want]


def pool_size(sets):
    """Total number of distinct characters across the enabled classes."""
    return sum(len(CHARSETS[n]) for n in _enabled(sets))


def entropy_bits(length, sets):
    """Rough password entropy: length x log2(poolsize). 0 if nothing enabled."""
    p = pool_size(sets)
    if p <= 1 or length <= 0:
        return 0.0
    return length * math.log2(p)


def gen_password(length, sets):
    """A password of `length` chars from the enabled classes, with at least one
    char from each.

    Uses `secrets` (CSPRNG), not `random`. `sets` is a {name: bool} dict or an
    iterable of enabled class names. Raises ValueError if no class is enabled.
    `length` is raised if needed to fit one char per enabled class."""
    import secrets

    names = _enabled(sets)
    if not names:
        raise ValueError("no character sets enabled")
    length = max(len(names), int(length))
    pool = "".join(CHARSETS[n] for n in names)
    # one guaranteed char per enabled class, then fill from the whole pool
    chars = [secrets.choice(CHARSETS[n]) for n in names]
    chars += [secrets.choice(pool) for _ in range(length - len(names))]
    # Fisher-Yates with secrets, so the guaranteed chars aren't always first
    for i in range(len(chars) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        chars[i], chars[j] = chars[j], chars[i]
    return "".join(chars)


def totp(secret, when=None, step=30, digits=6):
    """Current RFC 6238 TOTP for a base32 `secret` (SHA1, 6 digits, 30 s step).

    Ignores case and spaces and pads the base32. `when` is a unix time (default:
    now). Raises ValueError on an empty or non-base32 secret."""
    import base64
    import binascii
    import hashlib
    import hmac
    import struct

    s = "".join(str(secret).split()).upper()
    if not s:
        raise ValueError("empty secret")
    s += "=" * (-len(s) % 8)                       # base32 wants 8-char groups
    try:
        key = base64.b32decode(s)
    except (binascii.Error, ValueError) as e:
        raise ValueError("not valid base32") from e
    if not key:
        raise ValueError("empty key")
    counter = int((time.time() if when is None else when) // step)
    msg = struct.pack(">Q", counter)
    h = hmac.new(key, msg, hashlib.sha1).digest()
    off = h[-1] & 0x0F                             # dynamic truncation (RFC 4226)
    code = (((h[off] & 0x7F) << 24) | ((h[off + 1] & 0xFF) << 16) |
            ((h[off + 2] & 0xFF) << 8) | (h[off + 3] & 0xFF))
    return str(code % (10 ** digits)).zfill(digits)


def seconds_left(when=None, step=30):
    """Seconds remaining in the current TOTP window."""
    now = time.time() if when is None else when
    return step - int(now) % step


# ---------------------------------------------------------------- self-test
def _selftest():
    """Check the RFC 6238 test vector and the password guarantees. Needs no
    cp0 or PIL: `python3 -c "import main; main._selftest()"`."""
    # RFC 6238, SHA1, key = ASCII "12345678901234567890" (base32 below), T=59.
    # The 8-digit reference code is 94287082; the low 6 digits are 287082.
    vec = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    got = totp(vec, when=59)
    assert got == "287082", "TOTP vector failed: expected 287082, got %s" % got

    pw = gen_password(16, {"lower": True, "upper": True,
                           "digits": True, "symbols": True})
    assert len(pw) == 16, "length wrong: %d" % len(pw)
    for name in ("lower", "upper", "digits", "symbols"):
        assert any(c in CHARSETS[name] for c in pw), "missing a %s char" % name

    # a bad secret must raise ValueError
    for bad in ("", "not base32!!", "   "):
        try:
            totp(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("bad secret %r did not raise" % bad)
    print("selftest ok: TOTP(T=59)=%s, password=%r" % (got, pw))


# ---------------------------------------------------------------- GUI
def _draw_gen(app, cp0, sets, length, pw):
    W = cp0.W
    app.title("passwords", right="generate")
    app.text(8, 28, "charsets", size=11, color=cp0.DIM)
    app.text(8, 28, "l u d s toggle", size=11, color=cp0.DIM,
             align="right", width=W - 16)
    for i, (kk, name) in enumerate(ORDER):
        on = bool(sets.get(name))
        x = 8 + (i % 2) * 158
        y = 44 + (i // 2) * 17
        app.text(x, y, "%s %-7s %s" % (kk, name, "on" if on else "off"),
                 size=13, color=cp0.GOOD if on else cp0.DIM)

    app.text(8, 80, "length %d" % length, size=13)
    app.text(8, 80, "up/down 8-64", size=11, color=cp0.DIM,
             align="right", width=W - 16)
    bits = entropy_bits(length, sets)
    if bits:
        app.text(8, 96, "~%d bits entropy" % round(bits), size=11, color=cp0.MID)
    app.line(8, 112, W - 8, 112, cp0.DIM)

    if pw:
        # the biggest size at which the WHOLE password fits above the hint line
        room = cp0.H - 18 - 116
        for size in (24, 18, 13, 11, 9):
            lines = app.wrap(pw, width=W - 16, size=size, bold=True) or [pw]
            if len(lines) * (size + 3) <= room:
                break
        y = 116
        for ln in lines:
            app.text(8, y, ln, size=size, bold=True)
            y += size + 3
    elif any(sets.get(n) for _, n in ORDER):
        app.text(0, 128, "press g to generate", size=14, color=cp0.MID,
                 align="center", width=W)
    else:
        app.text(0, 128, "enable a charset (l/u/d/s)", size=13, color=cp0.WARN,
                 align="center", width=W)
    app.hint("l/u/d/s · up/down len · g gen · tab totp · ?")


def _draw_totp(app, cp0, secret, now):
    W = cp0.W
    app.title("passwords", right="totp")
    if not secret:
        app.text(0, 56, "no secret set", size=17, bold=True, color=cp0.MID,
                 align="center", width=W)
        app.text(0, 88, "press enter to type a base32 secret", size=11,
                 color=cp0.DIM, align="center", width=W)
        app.hint("enter set secret · tab generate · ? · esc")
        return
    try:
        code = totp(secret, when=now)
    except Exception:  # noqa: BLE001  bad base32 etc.: show a message
        app.text(0, 56, "bad secret", size=17, bold=True, color=cp0.BAD,
                 align="center", width=W)
        app.text(0, 88, "not valid base32, press enter to retry", size=11,
                 color=cp0.DIM, align="center", width=W)
        app.hint("enter set secret · tab generate · ? · esc")
        return
    disp = code[:3] + " " + code[3:]
    app.text(0, 42, disp, size=46, bold=True, align="center", width=W)
    remain = seconds_left(now)
    bx, bw = 34, W - 68
    app.rect(bx, 118, bw, 10, color=cp0.DIM)
    frac = max(0.0, min(1.0, remain / 30.0))
    app.rect(bx + 1, 119, max(1, int((bw - 2) * frac)), 8, fill=cp0.WHITE)
    app.text(0, 134, "%ds left" % remain, size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("enter new secret · tab generate · ? · esc")


ABOUT = ("pass makes random passwords and shows 6-digit two-factor (TOTP) codes. "
         "Nothing is saved: the password and the secret live only while the app "
         "is open.\n\n"
         "generate: the entropy line says how hard the password is to guess; "
         "longer and more charsets is stronger. Length runs 8-64.\n\n"
         "totp: type the base32 secret a site gave you and the code renews "
         "every 30 seconds, like an authenticator app.")
KEYS = {
    "gen": [("l/u/d/s", "toggle lower, upper, digits, symbols"),
            ("up/down", "length"), ("g", "generate (enter does too)"),
            ("tab", "switch to totp")],
    "totp": [("enter", "type a new base32 secret"), ("tab", "switch to generate")],
}


def main():
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import cp0

    app = cp0.App("passwords", fps=12)
    screen = "gen"
    sets = {"lower": True, "upper": True, "digits": True, "symbols": True}
    length = 16
    pw = None
    secret = ""
    need_draw = True
    last_sec = -1

    while app.running:
        app.esc_quits = True
        live = (screen == "totp" and bool(secret))   # countdown redraws each second
        for k in app.keys(0.2 if live else 0.5):
            n = k.name
            if n in ("?", "help"):
                app.esc_quits = False
                app.message(ABOUT, title="pass  about", keys=KEYS[screen])
                need_draw = True
                continue
            if n == "tab":
                screen = "totp" if screen == "gen" else "gen"
                need_draw = True
                last_sec = -1
                continue
            if screen == "gen":
                if n in ("l", "u", "d", "s"):
                    name = {"l": "lower", "u": "upper",
                            "d": "digits", "s": "symbols"}[n]
                    sets[name] = not sets[name]
                    pw = None                   # it no longer matches the settings shown
                    need_draw = True
                elif n in ("up", "+", "=") or k.ch in ("+", "="):
                    pw = None if length < MAX_LEN else pw
                    length = min(MAX_LEN, length + 1)
                    need_draw = True
                elif n in ("down", "-", "_") or k.ch in ("-", "_"):
                    pw = None if length > MIN_LEN else pw
                    length = max(MIN_LEN, length - 1)
                    need_draw = True
                elif n in ("g", "enter"):
                    pw = gen_password(length, sets) if any(sets.values()) else None
                    need_draw = True
            elif screen == "totp":
                if n in ("enter", "e"):
                    s = app.input("base32 secret", default=secret)
                    if s is not None:
                        secret = s.strip()
                    need_draw = True
                    last_sec = -1

        if not app.running:
            break
        if live:
            sec = int(time.time())
            if sec != last_sec:
                last_sec = sec
                need_draw = True

        if need_draw:
            app.clear()
            if screen == "gen":
                _draw_gen(app, cp0, sets, length, pw)
            else:
                _draw_totp(app, cp0, secret, time.time())
            app.show()
            need_draw = False


if __name__ == "__main__":
    main()
