"""wifiscan.py: Wi-Fi channel and congestion scanning for the radar app.

No cp0 or PIL imports and no drawing, so it can be tested headless. main.py
calls scan() for the live data and the stats helpers for the chart and the
channel recommendation.

Scanning uses NetworkManager's `nmcli`, which ships on the CardputerZero, so it
needs neither root nor monitor mode:

    nmcli -t -e yes -f IN-USE,BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY device wifi list --rescan yes

The terse (-t) output is colon-separated with `\\:` and `\\\\` escapes (BSSIDs
contain colons), so lines are split with split_terse(). Each AP has ssid,
bssid, chan, freq (MHz), signal (0-100 %), security tokens, the in-use flag and
a derived band.

The parsing and congestion maths are reimplemented from the official
CardputerZero wifi tools (src/platform/wifi_scan.cpp and
src/model/wifi_model.cpp, Rob Prouse, MIT): terse splitting, the signal% to dBm
inverse, frequency to channel, per-channel counts with the 2.4 GHz +/-4
overlap, the signal-weighted {1,6,11} recommendation, the 5 GHz 80 MHz group
pick, and describe_security tokens.

Fake backend: with CP0_FAKE=1, when headless (preview or a desktop) without
CP0_REAL=1, or when nmcli is missing or returns nothing on the device, scan()
serves a few sample networks so the chart, list and detail screens all
preview. The result has .faked set and a note saying why.
"""
import os
import subprocess

try:
    import cp0
    _HEADLESS = cp0.HEADLESS
except Exception:  # noqa: BLE001 - importable standalone (tests, CLI)
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

# ---------------------------------------------------------------- bands / channels
BAND_24 = "2.4"
BAND_5 = "5"
BANDS = (BAND_24, BAND_5)

# Non-overlapping 2.4 GHz channels; a 2.4 GHz AP crowds anything within +/-4 channels.
GHZ24_CANDIDATES = (1, 6, 11)
OVERLAP_DISTANCE = 4

# Standard 20 MHz 5 GHz channels (UNII-1..3).
GHZ5_CHANNELS = (36, 40, 44, 48, 52, 56, 60, 64,
                 100, 104, 108, 112, 116, 120, 124, 128, 132, 136, 140, 144,
                 149, 153, 157, 161, 165)

# 80 MHz groups (the common width for modern 5 GHz APs); dfs = needs radar detection.
GHZ5_GROUPS = (
    (36, 48, False),
    (52, 64, True),
    (100, 112, True),
    (116, 128, True),
    (132, 144, True),
    (149, 161, False),
)


def fake_enabled():
    """True when scan() should serve sample data instead of using the radio:
    CP0_FAKE=1, or headless (preview, desktop) unless CP0_REAL=1 forces a live scan."""
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return _HEADLESS and os.environ.get("CP0_REAL") != "1"


# ---------------------------------------------------------------- helpers
def freq_to_channel(freq_mhz):
    """WiFi centre frequency (MHz) -> channel number, or 0 if out of the known bands."""
    f = int(freq_mhz)
    if f == 2484:
        return 14
    if 2412 <= f <= 2472:
        return (f - 2407) // 5
    if 5150 <= f <= 5895:
        return (f - 5000) // 5
    if 5955 <= f <= 7115:              # 6 GHz, mapped onto the 5 GHz view
        return (f - 5950) // 5
    return 0


def band_of(freq_mhz):
    """'2.4', '5' or '' for a centre frequency in MHz."""
    f = int(freq_mhz)
    if 2400 <= f < 2500:
        return BAND_24
    if 5150 <= f < 5925:
        return BAND_5
    return ""


def signal_to_dbm(pct):
    """Inverse of NetworkManager's dBm->percent mapping (-100 dBm = 0 %, -40 dBm =
    100 %), so a terse SIGNAL percentage becomes an approximate RSSI in dBm."""
    p = max(0, min(100, int(pct)))
    return -40 - (100 - p) * 60 // 100


def _parse_leading_int(text, fallback=0):
    """First integer in a string like '2412 MHz' or '80' (-> 2412 / 80)."""
    s = str(text).strip()
    i, n = 0, len(s)
    if i < n and s[i] in "+-":
        i += 1
    j = i
    while j < n and s[j].isdigit():
        j += 1
    if j > i:
        try:
            return int(s[:j])
        except ValueError:
            return fallback
    return fallback


def split_terse(line):
    """Split one `nmcli -t -e yes` line on ':' honouring the \\: and \\\\ escapes."""
    fields = [""]
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n:
            fields[-1] += line[i + 1]
            i += 2
            continue
        if ch == ":":
            fields.append("")
        else:
            fields[-1] += ch
        i += 1
    return fields


# ---------------------------------------------------------------- data
class AP:
    """One access point (a BSSID)."""
    __slots__ = ("ssid", "bssid", "chan", "freq", "signal", "security", "in_use", "band")

    def __init__(self, ssid, bssid, chan, freq, signal, security, in_use):
        self.ssid = ssid
        self.bssid = bssid
        self.chan = int(chan)
        self.freq = int(freq)
        self.signal = int(signal)
        self.security = security or ""
        self.in_use = bool(in_use)
        self.band = band_of(freq) or (BAND_24 if self.chan and self.chan <= 14 else BAND_5)

    @property
    def dbm(self):
        return signal_to_dbm(self.signal)

    def __repr__(self):
        return "AP(%r ch%d %d%%)" % (self.ssid or "<hidden>", self.chan, self.signal)


class ScanResult:
    """aps: list[AP]; ok: a scan ran; faked: sample data; note: why (shown in
    the UI); error: a non-fatal message to show."""
    __slots__ = ("aps", "ok", "faked", "note", "error")

    def __init__(self, aps=None, ok=False, faked=False, note="", error=""):
        self.aps = aps or []
        self.ok = ok
        self.faked = faked
        self.note = note
        self.error = error


# ---------------------------------------------------------------- fake backend
def _fake_aps():
    """Eight sample networks on 2.4 GHz channels 1, 6 and 11 plus two on 5 GHz,
    with varied signal and security, so every screen has content."""
    rows = [
        # ssid, bssid, chan, freq, signal, security, in_use
        ("home-wifi",      "AA:BB:CC:00:11:01", 1,  2412, 82, "WPA2", True),
        ("linksys",        "AA:BB:CC:00:11:02", 1,  2412, 48, "WPA1 WPA2", False),
        ("xfinitywifi",    "AA:BB:CC:00:11:03", 6,  2437, 63, "", False),
        ("NETGEAR-Guest",  "AA:BB:CC:00:11:04", 6,  2437, 34, "WPA2", False),
        ("HomeMesh",       "AA:BB:CC:00:11:05", 11, 2462, 71, "WPA2 WPA3", False),
        ("CoffeeShop-5min","AA:BB:CC:00:11:06", 11, 2462, 26, "WPA2", False),
        ("home-wifi-5G",   "AA:BB:CC:00:22:01", 36, 5180, 77, "WPA2 WPA3", False),
        ("HomeMesh-5G",    "AA:BB:CC:00:22:02", 149, 5745, 55, "WPA2", False),
    ]
    return [AP(*r) for r in rows]


def _fake_result(note):
    return ScanResult(aps=_fake_aps(), ok=True, faked=True, note=note)


# ---------------------------------------------------------------- live backend
NMCLI_FIELDS = "IN-USE,BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY"


def _run_nmcli(rescan="yes"):
    """Run the terse wifi list. Returns (exit_code, stdout). exit_code 127 means
    nmcli is not installed; -1 means it could not be launched at all."""
    cmd = ["nmcli", "-t", "-e", "yes", "-f", NMCLI_FIELDS,
           "device", "wifi", "list", "--rescan", rescan]
    env = dict(os.environ, LC_ALL="C")
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=20, env=env)
    except FileNotFoundError:
        return 127, ""
    except (OSError, subprocess.SubprocessError):
        return -1, ""
    return p.returncode, p.stdout


def _parse_nmcli(text):
    """Parse terse nmcli output into a de-duplicated list of AP (one per BSSID,
    keeping the strongest signal when an adapter lists a BSSID more than once)."""
    by_bssid = {}
    order = []
    for line in text.splitlines():
        if not line.strip():
            continue
        f = split_terse(line)
        if len(f) < 7:
            continue
        in_use = f[0].strip() == "*"
        bssid = f[1].strip()
        ssid = f[2]
        freq = _parse_leading_int(f[4], 0)
        chan = freq_to_channel(freq) or _parse_leading_int(f[3], 0)
        signal = _parse_leading_int(f[5], 0)
        sec = f[6].strip()
        if sec in ("--", ""):
            sec = ""
        if chan <= 0:
            continue
        ap = AP(ssid, bssid, chan, freq, signal, sec, in_use)
        key = bssid or "%s|%d" % (ssid, chan)
        prev = by_bssid.get(key)
        if prev is None:
            by_bssid[key] = ap
            order.append(key)
        else:
            if ap.in_use:
                prev.in_use = True
            if ap.signal > prev.signal:
                ap.in_use = ap.in_use or prev.in_use
                by_bssid[key] = ap
    return [by_bssid[k] for k in order]


def scan():
    """Scan for access points. Returns a ScanResult. Falls back to sample data
    (with a note) when running headless, when nmcli is missing, or when a live
    scan comes back empty."""
    if fake_enabled():
        return _fake_result("sample data (headless preview)")

    code, out = _run_nmcli("yes")
    if code == 127:
        return _fake_result("nmcli not found, showing sample data")
    if code == -1:
        return _fake_result("could not run nmcli, showing sample data")
    if code != 0:
        # Rescans can be refused (rate limit / permissions); retry with cached results.
        code, out = _run_nmcli("no")
        if code != 0:
            first = out.strip().splitlines()[0] if out.strip() else "scan failed"
            res = _fake_result("nmcli error, showing sample data")
            res.error = first[:60]
            return res

    aps = _parse_nmcli(out)
    if not aps:
        return _fake_result("no networks found, showing sample data")
    return ScanResult(aps=aps, ok=True)


# ---------------------------------------------------------------- stats
def networks_in_band(aps, band):
    """APs on `band`, strongest first (hidden SSIDs sort last on a signal tie)."""
    sel = [ap for ap in aps if ap.band == band]
    sel.sort(key=lambda a: (-a.signal, a.ssid == "", a.ssid.lower()))
    return sel


def channel_list(band, aps):
    """Channels to chart for a band: the standard grid plus any in-use oddballs."""
    if band == BAND_24:
        chans = list(range(1, 14))
    else:
        chans = list(GHZ5_CHANNELS)
    for ap in aps:
        if ap.band == band and ap.chan not in chans:
            chans.append(ap.chan)
    return sorted(set(chans))


class ChannelStat:
    __slots__ = ("channel", "count", "overlap", "strongest", "has_connected")

    def __init__(self, channel):
        self.channel = channel
        self.count = 0          # APs exactly on this channel
        self.overlap = 0        # 2.4 GHz APs within +/-4 (partial overlap)
        self.strongest = 0      # strongest signal % on this channel
        self.has_connected = False

    @property
    def crowd(self):
        """A rough busy-ness score: on-channel APs plus partial overlappers."""
        return self.count + self.overlap


def channel_stats(band, aps):
    """Per-channel AP counts for a band. On 2.4 GHz each channel also counts APs
    within +/-4 channels, since those partially overlap it."""
    out = []
    for ch in channel_list(band, aps):
        st = ChannelStat(ch)
        for ap in aps:
            if ap.band != band:
                continue
            if ap.chan == ch:
                st.count += 1
                st.strongest = max(st.strongest, ap.signal)
                st.has_connected = st.has_connected or ap.in_use
            elif band == BAND_24 and abs(ap.chan - ch) <= OVERLAP_DISTANCE:
                st.overlap += 1
        out.append(st)
    return out


def recommend_channel(band, aps):
    """Suggest the least-congested channel for a band.

    2.4 GHz: pick from {1, 6, 11} the one with the least signal-weighted overlap
    (same channel counts fully, partial overlap counts less with distance), skipping
    the network you are connected to. Returns an int channel.

    5 GHz: pick the least-crowded 80 MHz group by summed signal, preferring groups
    that do not need radar detection on a tie. Returns the group's first channel.
    """
    own = {ap.ssid for ap in aps if ap.in_use and ap.ssid}

    def is_own(ap):
        return ap.in_use or (ap.ssid and ap.ssid in own)

    if band == BAND_24:
        best_ch, best_score = GHZ24_CANDIDATES[0], None
        for cand in GHZ24_CANDIDATES:
            score = 0
            for ap in aps:
                if ap.band != band or is_own(ap):
                    continue
                dist = abs(ap.chan - cand)
                if dist <= OVERLAP_DISTANCE:
                    score += max(ap.signal, 0) * (OVERLAP_DISTANCE + 1 - dist)
            if best_score is None or score < best_score:
                best_score, best_ch = score, cand
        return best_ch

    best_ch, best_key = GHZ5_GROUPS[0][0], None
    for first, last, dfs in GHZ5_GROUPS:
        score = 0
        for ap in aps:
            if ap.band == band and not is_own(ap) and first <= ap.chan <= last:
                score += max(ap.signal, 0)
        key = (score, dfs)
        if best_key is None or key < best_key:
            best_key, best_ch = key, first
    return best_ch


def describe_security(tokens):
    """A short security label from nmcli SECURITY tokens, and a risk level:
    'open', 'weak' (WEP / WPA1) or 'ok'. Returns (label, level)."""
    toks = set(tokens.upper().split())

    def has(t):
        return t in toks

    wpa1 = has("WPA1") or has("WPA")
    wpa2 = has("WPA2")
    wpa3 = has("WPA3") or has("SAE")
    enterprise = has("802.1X")
    wep = has("WEP")
    owe = has("OWE")

    level = "ok"
    if wpa2 and wpa3:
        label = "WPA2/3"
    elif wpa3:
        label = "WPA3"
    elif wpa1 and wpa2:
        label, level = "WPA1/2", "weak"
    elif wpa2:
        label = "WPA2"
    elif wpa1:
        label, level = "WPA1", "weak"
    elif wep:
        label, level = "WEP", "weak"
    elif owe:
        label = "OWE"
    else:
        label, level = "Open", "open"

    if enterprise and (wpa1 or wpa2 or wpa3):
        label += "-Ent"
    return label, level
