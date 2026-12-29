#!/usr/bin/env python3
"""UI-free live traffic watch: which hosts are talking and what protocols.

Listens on the local interface with tcpdump and, instead of a wall of packets,
reports it in plain language: the top talkers (which hosts move the most traffic)
and the protocol mix (web / dns / ssh / ...). main.py (the screens) and cli.py
(the JSON CLI) both import this; neither is imported here, and nothing here draws.

Capture shells out to tcpdump (CAP_NET_RAW, via `sudo -n` on the device where
sudo is passwordless). It is never imported. A missing tool or a denied capture
returns empty rather than crashing.

FAKE / CP0_REAL gate (same pattern as scan.py / camera.py):
  * On the device (not headless, or CP0_REAL=1) it runs real tcpdump.
  * Headless with no CP0_REAL (a computer, cp0-preview, selftest) replays a
    sample packet stream (below) so every screen animates with no NIC and no
    root. Force the sample anywhere with CP0_FAKE=1.
Importing or previewing never needs a network, root or tcpdump installed.

Only sniff traffic on a network you own or are allowed to test. On a switched
LAN you mostly see your own device's traffic plus broadcast and multicast (mDNS,
ARP, SSDP). Seeing everyone else's needs a span port or monitor mode and is often
illegal off your own gear. The copy in main.py repeats this.
"""
import os
import re
import shutil
import socket
import subprocess
import threading
import time

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


# ---------------------------------------------------------------- fake gate
def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()


# ---------------------------------------------------------------- screen-flow model
# The app's screen flow as a pure, headless-testable model so the GUI (main.py)
# and the selftest share one source of truth for the transitions.
_FLOW = {
    ("idle", "start"): "live",
    ("idle", "back"): "idle",
    ("live", "open"): "detail",
    ("live", "stop"): "idle",
    ("live", "back"): "idle",
    ("detail", "back"): "live",
}


def next_screen(screen, event):
    """Next screen for (screen, event); unchanged screen for an unknown pair."""
    return _FLOW.get((screen, event), screen)


# ---------------------------------------------------------------- protocol map
# Well-known port -> short category used for the protocol-mix breakdown. A packet
# is categorised by whichever endpoint port we recognise (dst first, then src).
_PORT_CAT = {
    80: "web", 443: "web", 8080: "web", 8443: "web", 8123: "web",
    53: "dns", 5353: "mdns", 123: "ntp", 67: "dhcp", 68: "dhcp",
    22: "ssh", 23: "telnet", 21: "ftp", 25: "mail", 587: "mail", 993: "mail",
    445: "smb", 139: "smb", 138: "smb", 137: "smb",
    1900: "ssdp", 554: "rtsp", 3389: "rdp", 5900: "vnc", 1883: "mqtt",
    5060: "voip", 3478: "stun", 51820: "vpn", 1194: "vpn",
}

# Plain-language, no-jargon one-liners for the `?` overlay's protocol legend.
PROTO_HELP = {
    "web": "web pages / APIs (http/https)",
    "dns": "name lookups, turning names into IPs",
    "mdns": "local device auto-discovery (Bonjour)",
    "ntp": "clock sync",
    "dhcp": "a device getting an IP address",
    "ssh": "encrypted remote login / shell",
    "telnet": "remote login, unencrypted, risky",
    "ftp": "file transfer, often unencrypted",
    "mail": "email (smtp / imap)",
    "smb": "windows / NAS file sharing",
    "ssdp": "media / UPnP device discovery",
    "rtsp": "a camera / video stream",
    "rdp": "windows remote desktop",
    "vnc": "remote desktop (screen sharing)",
    "mqtt": "an IoT message bus",
    "voip": "a voice / video call",
    "stun": "NAT traversal for calls",
    "vpn": "an encrypted tunnel",
    "arp": "'who has this IP?' LAN address lookups",
    "icmp": "ping / network control messages",
    "tcp": "a connection we can't name by port",
    "udp": "a datagram we can't name by port",
}


def proto_help(cat):
    """One plain-language line for a protocol category (always non-empty)."""
    return PROTO_HELP.get((cat or "").lower(), "a network protocol")


def classify(l4, sport, dport):
    """Short protocol category from the L4 proto + ports. ARP/ICMP pass straight
    through; TCP/UDP refine to a service by a known port, else fall back to the
    raw L4 name. dst port wins over src port (the server side is more telling)."""
    l4 = (l4 or "").lower()
    if l4 in ("arp", "icmp", "icmp6"):
        return "arp" if l4 == "arp" else "icmp"
    for p in (dport, sport):
        if p in _PORT_CAT:
            return _PORT_CAT[p]
    return l4 or "tcp"


# ---------------------------------------------------------------- parsing (pure)
_IPV4 = r"\d{1,3}(?:\.\d{1,3}){3}"
_LEN_RE = re.compile(r"length\s+(\d+)")
_TAIL_INT_RE = re.compile(r"(\d+)\s*$")


def _split_host_port(tok):
    """'192.168.1.10.54321' -> ('192.168.1.10', 54321); 'fe80::1.5353' ->
    ('fe80::1', 5353); a bare IP -> (ip, None). Trailing ':' is stripped."""
    tok = (tok or "").rstrip(":")
    m = re.match(r"^(%s)\.(\d+)$" % _IPV4, tok)
    if m:
        return m.group(1), int(m.group(2))
    m = re.match(r"^(%s)$" % _IPV4, tok)
    if m:
        return m.group(1), None
    if ":" in tok:                                  # IPv6 (may have .port suffix)
        host, dot, port = tok.rpartition(".")
        if dot and port.isdigit():
            return host, int(port)
        return tok, None
    return tok, None


def parse_line(line):
    """One tcpdump line (`-n -q -t` style) -> a packet dict, or None for a line
    we don't understand. Dict: {src, sport, dst, dport, l4, cat, length}.

    Handles IPv4/IPv6 tcp+udp ('IP a.p > b.q: tcp 517' / 'UDP, length 45'),
    ICMP, and ARP ('ARP, Request who-has A tell B, length 28')."""
    s = (line or "").strip()
    if not s:
        return None

    # ARP: 'ARP, Request who-has 192.168.1.1 tell 192.168.1.50, length 28'
    if s.startswith("ARP"):
        ips = re.findall(_IPV4, s)
        tell = re.search(r"tell\s+(%s)" % _IPV4, s)
        who = re.search(r"who-has\s+(%s)" % _IPV4, s)
        src = tell.group(1) if tell else (ips[-1] if ips else None)
        dst = who.group(1) if who else (ips[0] if ips else None)
        ln = _LEN_RE.search(s)
        return {"src": src, "sport": None, "dst": dst, "dport": None,
                "l4": "arp", "cat": "arp", "length": int(ln.group(1)) if ln else 28}

    if not (s.startswith("IP ") or s.startswith("IP6 ")):
        return None

    body = s.split(None, 1)[1]                      # drop the 'IP'/'IP6' tag
    m = re.match(r"(\S+)\s+>\s+(\S+):\s*(.*)$", body)
    if not m:
        return None
    src, sport = _split_host_port(m.group(1))
    dst, dport = _split_host_port(m.group(2))
    rest = m.group(3).strip()

    low = rest.lower()
    if low.startswith("icmp"):
        l4 = "icmp"
    elif low.startswith("udp") or " udp" in (" " + low):
        l4 = "udp"
    elif low.startswith("tcp") or rest.startswith("Flags") or " tcp" in (" " + low):
        l4 = "tcp"
    elif sport or dport:
        l4 = "tcp"
    else:
        l4 = "ip"

    ln = _LEN_RE.search(rest)
    if ln:
        length = int(ln.group(1))
    else:
        t = _TAIL_INT_RE.search(rest)              # '... tcp 517'
        length = int(t.group(1)) if t else 0

    return {"src": src, "sport": sport, "dst": dst, "dport": dport,
            "l4": l4, "cat": classify(l4, sport, dport), "length": length}


# ---------------------------------------------------------------- aggregation
class Aggregator:
    """Rolls a stream of parsed packets into the two plain-language views the UI
    shows: top talkers (per host, packets and bytes, both endpoints credited) and
    the protocol mix (packets per category), plus a packets-per-second series for
    the rate sparkline. Pure and headless-testable: add(pkt, now=...) takes an
    explicit timestamp so a test never depends on the wall clock."""

    def __init__(self, rate_window=30):
        self.rate_window = rate_window
        self.hosts = {}                 # ip -> {packets, bytes, cats:set}
        self.protos = {}                # cat -> packets
        self.packets = 0
        self.bytes = 0
        self._sec = {}                  # int(ts) -> packets in that second
        self._lock = threading.Lock()

    def add(self, pkt, now=None):
        if not pkt:
            return
        now = time.time() if now is None else now
        length = int(pkt.get("length") or 0)
        cat = pkt.get("cat") or (pkt.get("l4") or "tcp")
        with self._lock:
            self.packets += 1
            self.bytes += length
            self.protos[cat] = self.protos.get(cat, 0) + 1
            for ip in (pkt.get("src"), pkt.get("dst")):
                if not ip:
                    continue
                h = self.hosts.get(ip)
                if h is None:
                    h = self.hosts[ip] = {"packets": 0, "bytes": 0, "cats": set()}
                h["packets"] += 1
                h["bytes"] += length
                h["cats"].add(cat)
            sec = int(now)
            self._sec[sec] = self._sec.get(sec, 0) + 1
            cutoff = sec - self.rate_window
            for k in [k for k in self._sec if k < cutoff]:
                del self._sec[k]

    def top_talkers(self, limit=6):
        """Hosts ranked by bytes desc (then packets): [{ip, packets, bytes, cats}]."""
        with self._lock:
            items = [{"ip": ip, "packets": h["packets"], "bytes": h["bytes"],
                      "cats": sorted(h["cats"])} for ip, h in self.hosts.items()]
        items.sort(key=lambda h: (-h["bytes"], -h["packets"], h["ip"]))
        return items[:limit] if limit else items

    def proto_mix(self):
        """Protocol categories ranked by packet count desc: [(cat, packets)]."""
        with self._lock:
            return sorted(self.protos.items(), key=lambda kv: (-kv[1], kv[0]))

    def rate_series(self, seconds=None):
        """Packets-per-second over the last `seconds` whole seconds (default the
        full window), oldest-first, as a list of ints for the sparkline."""
        seconds = seconds or self.rate_window
        now = int(time.time())
        with self._lock:
            return [self._sec.get(now - i, 0) for i in range(seconds - 1, -1, -1)]

    def totals(self):
        with self._lock:
            return {"packets": self.packets, "bytes": self.bytes,
                    "hosts": len(self.hosts), "protos": len(self.protos)}


# ---------------------------------------------------------------- sample stream
# A minute of sample home-LAN traffic the FAKE path replays so the live screens
# animate with no NIC. Fields: (src, dst, l4, sport, dport, length, weight),
# where weight is how often this flow recurs in the synthetic stream.
_SAMPLE_FLOWS = [
    ("192.168.1.10", "140.82.113.26", "tcp", 51514, 443, 1452, 9),   # Pi -> github (web)
    ("140.82.113.26", "192.168.1.10", "tcp", 443, 51514, 1452, 9),
    ("192.168.1.20", "17.253.144.10", "tcp", 49820, 443, 980, 6),    # NAS -> apple (web)
    ("192.168.1.50", "192.168.1.1", "udp", 54000, 53, 76, 7),        # phone dns
    ("192.168.1.1", "192.168.1.50", "udp", 53, 54000, 180, 7),
    ("192.168.1.42", "239.255.255.250", "udp", 1900, 1900, 300, 4),  # camera ssdp
    ("192.168.1.66", "224.0.0.251", "udp", 5353, 5353, 90, 5),       # tv mdns
    ("192.168.1.33", "224.0.0.251", "udp", 5353, 5353, 90, 2),       # printer mdns
    ("192.168.1.50", "192.168.1.20", "tcp", 50210, 445, 512, 3),     # phone -> NAS smb
    ("192.168.1.10", "192.168.1.1", "udp", 123, 123, 76, 1),         # ntp
]
_SAMPLE_ARP = ("ARP, Request who-has 192.168.1.1 tell 192.168.1.50, length 28", 2)

# Raw tcpdump-style lines for the `v` (raw output) escape hatch in the preview.
_FAKE_RAW = [
    "listening on wlan0, link-type EN10MB (Ethernet), capture size 262144 bytes",
    "IP 192.168.1.10.51514 > 140.82.113.26.443: tcp 1452",
    "IP 140.82.113.26.443 > 192.168.1.10.51514: tcp 1452",
    "IP 192.168.1.50.54000 > 192.168.1.1.53: UDP, length 76",
    "IP 192.168.1.1.53 > 192.168.1.50.54000: UDP, length 180",
    "IP 192.168.1.42.1900 > 239.255.255.250.1900: UDP, length 300",
    "IP 192.168.1.66.5353 > 224.0.0.251.5353: UDP, length 90",
    "ARP, Request who-has 192.168.1.1 tell 192.168.1.50, length 28",
    "IP 192.168.1.50.50210 > 192.168.1.20.445: tcp 512",
]


def _sample_packets():
    """The weighted sample flows expanded + lightly shuffled into a packet list
    (as parse_line would yield), so the replay has realistic proportions."""
    pkts = []
    for src, dst, l4, sp, dp, ln, weight in _SAMPLE_FLOWS:
        for _ in range(weight):
            pkts.append({"src": src, "sport": sp, "dst": dst, "dport": dp,
                         "l4": l4, "cat": classify(l4, sp, dp), "length": ln})
    for _ in range(_SAMPLE_ARP[1]):
        pkts.append(parse_line(_SAMPLE_ARP[0]))
    # stable interleave (no RNG, so previews/selftests are deterministic)
    pkts.sort(key=lambda p: (p["dport"] or 0, p["src"]))
    out, mid = [], len(pkts) // 2
    for a, b in zip(pkts[:mid], pkts[mid:]):
        out += [a, b]
    out += pkts[2 * mid:]
    return out


# ---------------------------------------------------------------- environment
def mode():
    return "sample" if FAKE else "real"


def have(tool="tcpdump"):
    """True if capture is possible here (tcpdump directly, or via the Kali box)."""
    return FAKE or shutil.which(tool) is not None or shutil.which("gh0st") is not None


def _local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))     # RFC-5737 reserved, nothing is sent
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return None


def iface():
    """The interface we'd capture on: the one carrying the default route, else
    None. FAKE -> 'wlan0' so the status line reads naturally."""
    if FAKE:
        return "wlan0"
    try:
        out = subprocess.run(["ip", "route", "show", "default"],
                             capture_output=True, text=True, timeout=4).stdout
        m = re.search(r"\bdev\s+(\S+)", out)
        if m:
            return m.group(1)
    except Exception:  # noqa: BLE001
        pass
    return None


# ---------------------------------------------------------------- tool runner
def _tcpdump_cmd(dev):
    """argv for a line-buffered, numeric, brief tcpdump on `dev`: directly if
    installed (via sudo -n, passwordless on the device), else in the Kali box.
    None if neither path exists. '-t' drops timestamps; we time packets at RX."""
    base = ["tcpdump", "-l", "-n", "-q", "-t"] + (["-i", dev] if dev else [])
    if shutil.which("tcpdump"):
        return ["sudo", "-n"] + base
    if shutil.which("gh0st"):
        return ["gh0st", "kali", "--"] + base
    return None


class Sniffer:
    """Owns the live capture: streams tcpdump (or replays the sample) on a daemon
    thread, parses each line, feeds an Aggregator, and keeps a bounded ring of raw
    lines for the `v` escape hatch. The GUI reads the aggregator and raw each
    frame and calls stop() on exit, so the subprocess is always torn down."""

    def __init__(self, raw_keep=200):
        self.agg = Aggregator()
        self.raw = []
        self.raw_keep = raw_keep
        self.error = None
        self.note = None
        self.running = False
        self.start_t = None
        self._p = None
        self._thread = None
        self._stop = threading.Event()

    @property
    def elapsed(self):
        return 0.0 if self.start_t is None else time.time() - self.start_t

    def start(self):
        if self.running:
            return
        self.running = True
        self.start_t = time.time()
        self._stop.clear()
        target = self._run_fake if FAKE else self._run_real
        self._thread = threading.Thread(target=target, daemon=True)
        self._thread.start()

    def _keep_raw(self, line):
        self.raw.append(line)
        if len(self.raw) > self.raw_keep:
            del self.raw[: len(self.raw) - self.raw_keep]

    # ---- FAKE: replay the sample stream on a gentle cadence so screens animate
    def _run_fake(self):
        for line in _FAKE_RAW[:1]:
            self._keep_raw(line)
        pkts = _sample_packets()
        i = 0
        while not self._stop.is_set():
            pkt = pkts[i % len(pkts)]
            self.agg.add(dict(pkt))
            self._keep_raw(_FAKE_RAW[1 + (i % (len(_FAKE_RAW) - 1))])
            i += 1
            time.sleep(0.05)

    # ---- real device path (gated out of FAKE / preview)
    def _run_real(self):
        dev = iface()
        if dev is None:
            self.error = "no network up, connect wifi first"
            self.running = False
            return
        argv = _tcpdump_cmd(dev)
        if argv is None:
            self.error = "tcpdump not found (install it, or `gh0st kali install`)"
            self.running = False
            return
        try:
            self._p = subprocess.Popen(argv, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                       text=True, bufsize=1)
        except Exception as e:  # noqa: BLE001
            self.error = str(e)[:80]
            self.running = False
            return
        try:
            for line in self._p.stdout:
                if self._stop.is_set():
                    break
                line = line.rstrip("\n")
                self._keep_raw(line)
                pkt = parse_line(line)
                if pkt:
                    self.agg.add(pkt)
                elif line.strip():
                    self.note = line.strip()        # tool chatter / sudo errors
        except Exception:  # noqa: BLE001
            pass
        if not self._stop.is_set():
            # tcpdump ended on its own (sudo denied, bad iface): say so, don't spin
            self.running = False
            if not self.agg.packets:
                self.error = (self.note or "capture stopped")[:40]

    def stop(self):
        self._stop.set()
        self.running = False
        p = self._p
        self._p = None
        if p is not None and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=0.6)
            except Exception:  # noqa: BLE001
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    pass


# ---------------------------------------------------------------- formatting
def human_bytes(b):
    b = float(b or 0)
    for unit in ("B", "K", "M", "G"):
        if b < 1024 or unit == "G":
            return ("%d%s" % (b, unit)) if unit == "B" else ("%.1f%s" % (b, unit))
        b /= 1024.0
    return "%.1fG" % b
