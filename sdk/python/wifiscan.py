#!/usr/bin/env python3
"""Passive Wi-Fi scan helpers, shared by the cp0 Wi-Fi apps.

One place for "list the access points around me, listening only" — a normal
NetworkManager scan (`nmcli device wifi list`) on the built-in adapter. This is
the same probe-request traffic any phone sends: no root, no monitor mode, no
deauth, no association, no AP. It is NOT the monitor-mode path (that lives in
mt7612u.py for the Alfa); use this for detectors that only need to see beacons.

Functions:
  freq_to_channel(mhz)            -> channel number (2.4/5/6 GHz)
  find_iface(want="auto")         -> the NetworkManager Wi-Fi device, or None
  parse_nmcli(text)               -> [ap, ...] from `nmcli -t` output
  parse_iw(text)                  -> [ap, ...] from `iw dev X scan` output
  run_scan(iface) -> (aps, error) -> one passive scan via nmcli

Each ap is a plain dict:
  {bssid, ssid, signal (dBm, approx), freq (MHz), channel, secure (bool)}
Hidden SSIDs come back as "". Nothing here draws or holds state; callers own
their own baselines, threads and UI. Pure parsers (parse_*) take text so they
can be unit-tested with no radio.
"""
import re
import subprocess


def freq_to_channel(mhz):
    """Wi-Fi centre frequency (MHz) -> channel number. 0 if out of range."""
    if mhz == 2484:
        return 14
    if 2412 <= mhz < 2484:
        return (mhz - 2407) // 5
    if 5000 <= mhz < 5900:
        return (mhz - 5000) // 5
    if 5955 <= mhz <= 7115:
        return (mhz - 5950) // 5
    return 0


def find_iface(want="auto"):
    """The NetworkManager-managed Wi-Fi device (usually the built-in wlan0), or
    the explicit name in `want`. Passive scanning needs no monitor adapter."""
    if want and want != "auto":
        return want
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "DEVICE,TYPE", "device"],
                             capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            dev, _, typ = line.partition(":")
            if typ == "wifi" and dev:
                return dev
    except Exception:  # noqa: BLE001
        pass
    return None


def _nmcli_split(line):
    r"""Split one `nmcli -t -e yes` line on ':' honouring the \: and \\ escapes."""
    out, cur, i = [], [], 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur.append(line[i + 1]); i += 2; continue
        if c == ":":
            out.append("".join(cur)); cur = []; i += 1; continue
        cur.append(c); i += 1
    out.append("".join(cur))
    return out


def parse_nmcli(text):
    """Parse `nmcli -t -f BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY device wifi list`.
    SIGNAL is a 0-100 quality; convert to an approximate dBm. An empty SECURITY
    column means an open network."""
    aps = []
    for line in text.splitlines():
        if not line.strip():
            continue
        f = _nmcli_split(line)
        if len(f) < 6:
            continue
        bssid, ssid, chan, freq, signal, security = f[0], f[1], f[2], f[3], f[4], f[5]
        try:
            quality = int(signal)
        except ValueError:
            quality = 0
        try:
            freq_mhz = int(freq.split()[0])
        except (ValueError, IndexError):
            freq_mhz = 0
        try:
            channel = int(chan)
        except ValueError:
            channel = freq_to_channel(freq_mhz)
        aps.append({"bssid": bssid.lower(), "ssid": ssid,
                    "signal": quality / 2.0 - 100.0, "freq": freq_mhz,
                    "channel": channel, "secure": bool(security.strip())})
    return aps


def parse_iw(text):
    """Parse `iw dev X scan` output into the same shape as parse_nmcli. secure is
    True when the AP advertises RSN/WPA or sets the Privacy bit (WEP)."""
    aps, cur = [], None
    for line in text.splitlines():
        m = re.match(r"BSS ([0-9a-fA-F:]{17})", line)
        if m:
            cur = {"bssid": m.group(1).lower(), "ssid": "", "signal": -100.0,
                   "freq": 0, "channel": 0, "secure": False}
            aps.append(cur)
            continue
        if cur is None:
            continue
        s = line.strip()
        if s.startswith("freq:"):
            try:
                cur["freq"] = int(float(s.split(":", 1)[1]))
                cur["channel"] = freq_to_channel(cur["freq"])
            except ValueError:
                pass
        elif s.startswith("signal:"):
            m = re.search(r"-?\d+(\.\d+)?", s)
            if m:
                cur["signal"] = float(m.group(0))
        elif s.startswith("SSID:"):
            cur["ssid"] = re.sub(r"\\x[0-9a-fA-F]{2}", "?", s[5:].strip())
        elif s.startswith("RSN:") or s.startswith("WPA:"):
            cur["secure"] = True
        elif s.startswith("capability:") and "Privacy" in s:
            cur["secure"] = True
    return aps


def run_scan(iface):
    """One passive Wi-Fi scan through NetworkManager. No root, no monitor mode,
    no interface reconfiguration. Returns (aps, error, raw_lines)."""
    cmd = ["nmcli", "-t", "-e", "yes", "-f",
           "BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY",
           "device", "wifi", "list", "--rescan", "yes"]
    if iface:
        cmd += ["ifname", iface]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except Exception as e:  # noqa: BLE001
        return [], "%s: %s" % (type(e).__name__, e), []
    if p.returncode != 0:
        err = (p.stderr or p.stdout).strip().splitlines()[-1:] or ["scan failed"]
        return [], err[0], []
    return parse_nmcli(p.stdout), "", p.stdout.splitlines()[-400:]
