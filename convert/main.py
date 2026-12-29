#!/usr/bin/env python3
"""convert: an offline encoder / decoder / converter multitool for the CardputerZero.

Pick a tool from the menu, type one input and read the result. Uses only the
stdlib and needs no network or extra hardware. Bad input shows an error message
instead of crashing.

  base64   text <-> base64 (decode tolerates bad input)
  hex      text <-> hex bytes
  url      percent-encode / -decode (urllib.parse)
  hash     md5, sha1 and sha256 of the text
  base     a number in base 2, 8, 10 or 16 -> dec / hex / bin / oct
  mac      OUI vendor lookup from a MAC or 6-hex prefix (nmap-mac-prefixes)
  radio    freq (MHz) <-> wavelength (m), and dBm <-> mW

The conversion helpers below use only the stdlib, so they can be tested without
cp0 or PIL:
    cd apps/convert && python3 -c "import main; main._selftest()"

Preview on a computer (no device needed):
    tools/cp0-preview apps/convert "enter text:hi enter esc esc"
Without the nmap OUI database (/usr/share/nmap/nmap-mac-prefixes) the mac tool
reports "OUI db not found". Installing nmap provides it.
"""
import base64
import binascii
import hashlib
import os
import sys
import urllib.parse

OUI_DB = "/usr/share/nmap/nmap-mac-prefixes"


# ---------------------------------------------------------------- pure helpers
# stdlib only, so _selftest() runs on any machine.
def b64_encode(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def b64_decode(text):
    """Decode base64 to text. Raises ValueError on anything malformed."""
    try:
        raw = base64.b64decode(text.strip(), validate=True)
        return raw.decode("utf-8", "replace")
    except (binascii.Error, ValueError) as e:
        raise ValueError("not valid base64: %s" % e)


def hex_encode(text):
    return text.encode("utf-8").hex()


def hex_decode(text):
    """Hex string -> text. Tolerates spaces / 0x / colons; raises on bad hex."""
    s = text.strip().lower().replace("0x", "")
    for ch in " :-\t\n":
        s = s.replace(ch, "")
    try:
        return bytes.fromhex(s).decode("utf-8", "replace")
    except ValueError as e:
        raise ValueError("not valid hex: %s" % e)


def url_encode(text):
    return urllib.parse.quote(text, safe="")


def url_decode(text):
    return urllib.parse.unquote(text)


def hashes(text):
    """(md5, sha1, sha256) hex digests of the text."""
    raw = text.encode("utf-8")
    return (hashlib.md5(raw).hexdigest(),
            hashlib.sha1(raw).hexdigest(),
            hashlib.sha256(raw).hexdigest())


def base_convert(text, base):
    """Parse a number written in `base` (2..36); return dec/hex/bin/oct strings."""
    s = text.strip().lower()
    # strip only the prefix that belongs to this base: in hex, "0b10" is the
    # number 0xb10, not binary 10
    pfx = {16: "0x", 2: "0b", 8: "0o"}.get(base)
    neg = s.startswith("-")
    if neg:
        s = s[1:]
    if pfx and s.startswith(pfx):
        s = s[2:]
    n = int(("-" if neg else "") + s, base)
    return {"dec": str(n), "hex": hex(n), "bin": bin(n), "oct": oct(n)}


def oui_prefix(mac):
    """Normalize a MAC or prefix to its first 3 bytes as uppercase hex.
    '00:11:22:aa:bb:cc' -> '001122'. Raises ValueError if < 6 hex digits."""
    s = "".join(c for c in mac if c in "0123456789abcdefABCDEF").upper()
    if len(s) < 6:
        raise ValueError("need at least 6 hex digits (3 bytes)")
    return s[:6]


def oui_lookup(mac, db_path=OUI_DB):
    """Vendor name for a MAC or prefix, or 'unknown'. Returns None if the nmap
    OUI database can't be read."""
    prefix = oui_prefix(mac)
    if not os.path.exists(db_path):
        return None
    try:
        with open(db_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                key, _, vendor = line.partition(" ")
                if key.upper() == prefix:
                    return vendor.strip() or "unknown"
    except OSError:
        return None
    return "unknown"


# ---------------------------------------------------------------- radio helpers
_C = 299792458.0  # speed of light, m/s


def freq_to_wavelength(mhz):
    """MHz -> wavelength in metres."""
    return _C / (float(mhz) * 1e6)


def wavelength_to_freq(m):
    """metres -> frequency in MHz."""
    return _C / float(m) / 1e6


def dbm_to_mw(dbm):
    return 10.0 ** (float(dbm) / 10.0)


def mw_to_dbm(mw):
    import math
    return 10.0 * math.log10(float(mw))


# ---------------------------------------------------------------- self test
def _selftest():
    """Asserts over the helpers. Needs no cp0 or PIL."""
    assert b64_decode(b64_encode("hello world")) == "hello world"
    assert b64_encode("hi") == "aGk="
    assert hex_decode(hex_encode("hello")) == "hello"
    assert hex_encode("A") == "41"
    assert hashes("")[2] == (
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")
    b = base_convert("255", 10)
    assert b["hex"] == "0xff", b["hex"]
    assert b["bin"] == "0b11111111", b["bin"]
    assert b["oct"] == "0o377" and b["dec"] == "255"
    assert base_convert("ff", 16)["dec"] == "255"
    assert base_convert("0B10", 16)["dec"] == str(0xB10), "hex 0B10 keeps its digits"
    assert base_convert("0x1f", 16)["dec"] == "31" and base_convert("0b101", 2)["dec"] == "5"
    assert base_convert("0o17", 8)["dec"] == "15" and base_convert("-0x10", 16)["dec"] == "-16"
    assert oui_prefix("00:11:22:aa:bb:cc") == "001122"
    assert oui_prefix("001122") == "001122"
    assert url_decode(url_encode("a b&c")) == "a b&c"
    assert abs(dbm_to_mw(0) - 1.0) < 1e-9
    assert abs(mw_to_dbm(1.0)) < 1e-9
    assert abs(freq_to_wavelength(433.0) - 0.6923) < 1e-3
    print("convert selftest: OK")


# ---------------------------------------------------------------- GUI
# cp0 (and PIL) are imported only inside main(), so _selftest() needs neither.
def _run_text_tool(app, cp0, prompt, fn, title):
    """Prompt for text, run fn(str) -> str and show the result or the error."""
    s = app.input(prompt)
    if s is None:
        return
    try:
        out = fn(s)
    except Exception as e:  # noqa: BLE001  show the error instead of crashing
        app.message("error: %s" % e, title=title)
        return
    app.message(out, title=title)


def _tool_base64(app, cp0):
    which = app.menu(["encode  text -> base64", "decode  base64 -> text"],
                     title="base64")
    if which is None:
        return
    if which == 0:
        _run_text_tool(app, cp0, "text to encode", b64_encode, "base64 encode")
    else:
        _run_text_tool(app, cp0, "base64 to decode", b64_decode, "base64 decode")


def _tool_hex(app, cp0):
    which = app.menu(["encode  text -> hex", "decode  hex -> text"], title="hex")
    if which is None:
        return
    if which == 0:
        _run_text_tool(app, cp0, "text to encode", hex_encode, "hex encode")
    else:
        _run_text_tool(app, cp0, "hex to decode", hex_decode, "hex decode")


def _tool_url(app, cp0):
    which = app.menu(["encode  percent-encode", "decode  percent-decode"],
                     title="url")
    if which is None:
        return
    if which == 0:
        _run_text_tool(app, cp0, "text to url-encode", url_encode, "url encode")
    else:
        _run_text_tool(app, cp0, "text to url-decode", url_decode, "url decode")


def _tool_hash(app, cp0):
    s = app.input("text to hash")
    if s is None:
        return
    md5, sha1, sha256 = hashes(s)
    body = ("md5\n%s\n\nsha1\n%s\n\nsha256\n%s" % (md5, sha1, sha256))
    app.message(body, title="hash")


def _tool_base(app, cp0):
    bsel = app.menu(["from decimal (10)", "from hex (16)", "from binary (2)",
                     "from octal (8)"], title="base: input is...")
    if bsel is None:
        return
    base = (10, 16, 2, 8)[bsel]
    s = app.input("number in base %d" % base)
    if s is None:
        return
    try:
        r = base_convert(s, base)
    except Exception as e:  # noqa: BLE001
        app.message("error: %s" % e, title="base")
        return
    body = ("dec  %s\nhex  %s\nbin  %s\noct  %s"
            % (r["dec"], r["hex"], r["bin"], r["oct"]))
    app.message(body, title="base convert")


def _tool_mac(app, cp0):
    s = app.input("MAC or 6-hex prefix", default="00:11:22:33:44:55")
    if s is None:
        return
    try:
        prefix = oui_prefix(s)
    except Exception as e:  # noqa: BLE001
        app.message("error: %s" % e, title="mac vendor")
        return
    vendor = oui_lookup(s)
    if vendor is None:
        body = "prefix  %s\n\nOUI db not found\n(%s)\n\ninstall nmap to enable lookups." % (
            prefix, OUI_DB)
    else:
        body = "prefix  %s\n\nvendor\n%s" % (prefix, vendor)
    app.message(body, title="mac vendor")


def _tool_radio(app, cp0):
    which = app.menu(["freq MHz -> wavelength m", "wavelength m -> freq MHz",
                      "dBm -> mW", "mW -> dBm"], title="radio")
    if which is None:
        return
    prompts = ("frequency in MHz", "wavelength in metres", "power in dBm",
               "power in mW")
    s = app.input(prompts[which])
    if s is None:
        return
    try:
        v = float(s.strip())
        if which == 0:
            body = "%.6g MHz\n= %.6g m wavelength" % (v, freq_to_wavelength(v))
        elif which == 1:
            body = "%.6g m\n= %.6g MHz" % (v, wavelength_to_freq(v))
        elif which == 2:
            body = "%.6g dBm\n= %.6g mW" % (v, dbm_to_mw(v))
        else:
            body = "%.6g mW\n= %.6g dBm" % (v, mw_to_dbm(v))
    except Exception as e:  # noqa: BLE001
        app.message("error: %s" % e, title="radio")
        return
    app.message(body, title="radio")


TOOLS = (
    ("base64", _tool_base64),
    ("hex", _tool_hex),
    ("url", _tool_url),
    ("hash  md5 / sha1 / sha256", _tool_hash),
    ("base  number base convert", _tool_base),
    ("mac  OUI vendor lookup", _tool_mac),
    ("radio  freq / power", _tool_radio),
)


def main():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import cp0
    app = cp0.App("convert", fps=12)
    while app.running:
        choice = app.menu([t[0] for t in TOOLS], title="convert",
                          hint="enter pick · esc quit")
        if choice is None:
            break
        TOOLS[choice][1](app, cp0)


if __name__ == "__main__":
    main()
