#!/usr/bin/env python3
"""opsec: what does the Zero ITSELF give away over the air and on networks?

A counter-surveillance device shouldn't be a beacon. opsec audits the things
the Zero broadcasts or answers on its own, says in plain words why each one
matters, and offers a one-key fix where a fix is safe:

  1 bluetooth      discoverable / pairable / an alias that names the device
  2 wifi scan mac  NetworkManager's scan MAC randomisation (default on)
  3 wifi profiles  per saved network: real MAC (trackable), hidden SSID (the
                   Zero shouts it everywhere), DHCP sending the hostname
  4 mdns           avahi announcing the hostname on every LAN joined
  5 listening      services bound to non-loopback, non-tailscale addresses
  6 meshtastic     meshtasticd on the air (info only)
  7 hostname       an identifying hostname (optional fix, never in travel)

and at what someone gets if they have the Zero in their hands:

  8 boot files     did the unencrypted system files (boot partition, services,
                   login rules, the lock itself) change since you last vouched
                   for them? sha256 of each, kept with the app's state, which
                   doodad-lock can encrypt
  9 if taken       are the folders encrypted, and are they open right now
 10 ai model       does the agent's default model run on your own machine
 11 transmitters   which radios can send, and whether SILENT MODE holds

SILENT MODE turns every transmitter off (Wi-Fi, Bluetooth, the LoRa daemon)
and puts back exactly what it turned off. It is the ONE thing here that drops
the network, tailscale with it: only ever from a confirmed keypress on the
device, never from the CLI, travel mode or a fix.

TRAVEL MODE flips the safe set in one go and HOME MODE reverts exactly what
travel mode changed (the prior values are written to
~/.local/share/opsec/state.json BEFORE anything is changed).

Hard rules: never touches tailscale, ssh, the firewall, or the active
connection's link state (profile edits apply on the next connect; nothing is
ever brought up/down or reapplied), silent mode excepted. Every privileged change goes through one
seam, _sudo(). A failed change is reported, never raised.

Nothing here draws; main.py and cli.py import it. Headless without CP0_REAL a
sample device (FakeExec: an in-memory world that answers the same commands)
stands in, every fix acts on that fake, and nothing ever shells out.
"""
import copy
import getpass
import hashlib
import ipaddress
import json
import fnmatch
import os
import re
import subprocess
import threading
import sys
import time

_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

OK, LEAK, INFO = "OK", "LEAK", "INFO"
CHECK = "CHECK"                          # not a leak: something to look at yourself
RANK = {LEAK: 0, CHECK: 1, INFO: 2, OK: 3}      # worst first
STATE_PATH = os.path.expanduser("~/.local/share/opsec/state.json")
DROPIN = "/etc/NetworkManager/conf.d/99-opsec.conf"
BT_MAIN_CONF = "/etc/bluetooth/main.conf"
HOSTS = "/etc/hosts"
NM_CONF_DIRS = ("/usr/lib/NetworkManager/conf.d", "/run/NetworkManager/conf.d",
                "/etc/NetworkManager/conf.d")
NM_CONF_MAIN = "/etc/NetworkManager/NetworkManager.conf"
AVAHI_SVC, AVAHI_SOCK = "avahi-daemon.service", "avahi-daemon.socket"
UNITS = (AVAHI_SVC, AVAHI_SOCK, "systemd-resolved.service", "meshtasticd.service",
         "cp0-firewall.service")
NET_TIMER = "cp0-net-watchdog.timer"     # turns Wi-Fi back on by itself when the link dies
MESH_SVC = "meshtasticd.service"
BOOT_PATH = os.path.join(os.path.dirname(STATE_PATH), "boot.json")
# What decides which code runs before and at the first unlock. None of it can be
# encrypted, so whoever holds the card can edit it. find's own arguments:
# folders are walked, missing ones are skipped.
BOOT_WATCH = ("/boot/firmware", "/etc/systemd/system", "/etc/pam.d", "/etc/sudoers",
              "/etc/sudoers.d", "/etc/ssh/sshd_config", "/etc/ssh/sshd_config.d",
              "/etc/ssh/authorized_keys", "/etc/ld.so.preload", "/etc/ld.so.conf.d",
              "/etc/crontab", "/etc/cron.d", "/etc/rc.local", "/etc/profile",
              "/etc/profile.d", "/etc/udev/rules.d", "/etc/doodad", "/etc/gh0st/unsandboxed",
              "/usr/local/sbin", "/usr/bin/doodad-lock", "/usr/bin/gh0st", "/usr/bin/sudo",
              "/usr/lib/systemd/systemd", "/usr/sbin/sshd")
PI_SETTINGS = os.path.expanduser("~/.pi/agent/settings.json")
WIFI_PROPS = ("802-11-wireless.ssid", "802-11-wireless.cloned-mac-address",
              "802-11-wireless.hidden", "ipv4.dhcp-send-hostname",
              "ipv6.dhcp-send-hostname")
# words that make a name point at this device / its owner
IDENT_WORDS = ("cardputer", "cp0", "m5stack", "gh0st", "ghost", "kali", "pwn", "hack",
               "flipper", "pineapple", "raspberry", "rpi")
GENERIC_USERS = ("pi", "root", "user", "admin", "debian", "kali")
FALSY = ("no", "false", "0", "off")


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def mode():
    return "sample" if _fake() else "real"


def _setting(name, default):
    if cp0 is not None:
        try:
            return cp0.setting(name, default) or default
        except Exception:  # noqa: BLE001
            return default
    return os.environ.get("CP0_" + name) or default


def generic_alias():
    return _setting("OPSEC_BT_ALIAS", "BT Device")


def generic_hostname():
    return _setting("OPSEC_HOSTNAME", "debian")


# ---------------------------------------------------------------- the seams
_ENV = dict(os.environ, LC_ALL="C", LANG="C")


def _proc(argv, input=None, timeout=10):
    try:
        p = subprocess.run(argv, input=input, capture_output=True, text=True,
                           timeout=timeout, env=_ENV)
        return p.returncode, p.stdout or "", p.stderr or ""
    except FileNotFoundError:
        return 127, "", "%s: not installed" % argv[0]
    except subprocess.TimeoutExpired:
        return 124, "", "%s: timed out" % " ".join(argv[:3])
    except Exception as e:  # noqa: BLE001
        return 1, "", "%s: %s" % (type(e).__name__, e)


def _run(*args, timeout=8):
    """Unprivileged read-only command. Never used in fake mode."""
    if _fake():
        raise RuntimeError("opsec: fake mode must never shell out")
    return _proc(list(args), timeout=timeout)


def _sudo(*args, input=None, timeout=12):
    """THE privileged seam: every change (and the few root-only reads) goes
    through here as `sudo -n ...` (passwordless on the device; the app runs
    unsandboxed). Returns (rc, stdout, stderr); never raises for a failed
    command."""
    if _fake():
        raise RuntimeError("opsec: fake mode must never shell out")
    return _proc(["sudo", "-n", *args], input=input, timeout=timeout)


class RealExec:
    fake = False

    def run(self, argv, timeout=8):
        return _run(*argv, timeout=timeout)

    def sudo(self, argv, input=None):
        return _sudo(*argv, input=input)

    def read_file(self, path):
        try:
            with open(path) as f:
                return f.read()
        except FileNotFoundError:
            return None
        except PermissionError:
            rc, out, _ = _sudo("cat", path)
            return out if rc == 0 else None
        except OSError:
            return None

    def listdir(self, path):
        try:
            return sorted(os.listdir(path))
        except OSError:
            return []

    def user(self):
        try:
            return getpass.getuser()
        except Exception:  # noqa: BLE001
            return ""

    def scan_boot(self):
        """sha256 of every file in BOOT_WATCH, and where each symlink points.
        -> (text, error). Needs root: sudoers and the lock's files are private."""
        rc, out, err = _sudo("find", *BOOT_WATCH, "-xdev", "-type", "f",
                             "-exec", "sha256sum", "{}", "+", timeout=60)
        if not out.strip():                       # find exits 1 for a missing path
            return "", (err or "no output").strip().splitlines()[-1][:70]
        rc2, links, _ = _sudo("find", *BOOT_WATCH, "-xdev", "-type", "l",
                              "-printf", "link:%l  %p\\n", timeout=30)
        if rc == 124 or rc2 == 124:
            return "", "timed out"
        return out + links, ""

    def load_boot(self):
        try:
            with open(BOOT_PATH) as f:
                d = json.load(f)
            return d if isinstance(d, dict) and isinstance(d.get("files"), dict) else None
        except (OSError, ValueError):
            return None

    def save_boot(self, d):
        try:
            os.makedirs(os.path.dirname(BOOT_PATH), exist_ok=True)
            tmp = BOOT_PATH + ".tmp"
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                json.dump(d, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, BOOT_PATH)
            return ""
        except OSError as e:
            return "can't save: %s" % (e.strerror or e)

    def ai_model(self):
        """The agent's default model: {name, local} or None if there's no agent."""
        if not os.path.exists(PI_SETTINGS):
            return None
        try:
            import cp0agent
            cp0agent.FAKE = False           # the CLI is headless; this is the real device
            models = cp0agent.load_models()
            m = models.get((cp0agent.toggle_list(models) or [""])[0])   # as the agent picks it
            return {"name": m["id"], "local": bool(m["local"])} if m else {"name": "", "local": None}
        except Exception:  # noqa: BLE001 - no toolkit module: say so, don't guess
            return {"name": "", "local": None}


# ---------------------------------------------------------------- parsers
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x01|\x02")


def parse_btshow(text):
    """`bluetoothctl show` -> {present, addr, name, alias, powered,
    discoverable, pairable}. Values stay "yes"/"no" strings."""
    d = {"present": False}
    for line in _ANSI.sub("", text or "").splitlines():
        s = line.strip()
        m = re.search(r"Controller ([0-9A-Fa-f:]{17})", s)
        if m and not d["present"]:          # may follow a "[bluetooth]#" prompt
            d["present"] = True
            d["addr"] = m.group(1)
        elif d["present"] and ":" in s:
            k, _, v = s.partition(":")
            k = k.strip().lower()
            if k in ("name", "alias", "powered", "discoverable", "pairable") and k not in d:
                d[k] = v.strip()
    return d


def split_terse(line):
    """Split one `nmcli -t` line on unescaped ':' and unescape '\\:' / '\\\\'."""
    out, cur, esc = [], [], False
    for ch in line:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


def parse_nm_list(text):
    """`nmcli -t -f NAME,UUID,TYPE,DEVICE connection show` -> [dict]."""
    out = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        f = split_terse(line)
        if len(f) < 4:
            continue
        out.append({"name": f[0], "uuid": f[1], "type": f[2], "device": f[3]})
    return out


def parse_nm_props(text):
    """`nmcli -t connection show uuid U` -> {property: value}."""
    d = {}
    for line in (text or "").splitlines():
        if ":" not in line:
            continue
        parts = split_terse(line)
        d.setdefault(parts[0].strip(), ":".join(parts[1:]))
    return d


def parse_units(text, order):
    """`systemctl show -p Id,LoadState,ActiveState,UnitFileState U1 U2 ...`
    -> {requested_unit: {load, active, file}}. Blocks come in request order."""
    blocks, cur = [], {}
    for line in (text or "").splitlines():
        if not line.strip():
            if cur:
                blocks.append(cur)
                cur = {}
            continue
        k, _, v = line.partition("=")
        cur[k.strip()] = v.strip()
    if cur:
        blocks.append(cur)
    out = {}
    for unit, b in zip(order, blocks):
        out[unit] = {"load": b.get("LoadState", ""), "active": b.get("ActiveState", ""),
                     "file": b.get("UnitFileState", "")}
    for unit in order:
        out.setdefault(unit, {"load": "unknown", "active": "unknown", "file": ""})
    return out


def installed(u):
    return u.get("load") not in ("not-found", "unknown", "")


def parse_ini(text):
    """Minimal ini -> {section: {key: value}} (later keys win; # ; comments)."""
    d, sec = {}, None
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        if s.startswith("[") and s.endswith("]"):
            sec = s[1:-1].strip()
            d.setdefault(sec, {})
            continue
        if "=" in s and sec is not None:
            k, _, v = s.partition("=")
            d[sec][k.strip()] = v.strip()
    return d


def merge_ini(texts):
    out = {}
    for t in texts:
        for sec, kv in parse_ini(t).items():
            out.setdefault(sec, {}).update(kv)
    return out


def render_ini(d):
    parts = []
    for sec, kv in d.items():
        parts.append("[%s]" % sec)
        parts += ["%s=%s" % (k, v) for k, v in kv.items()]
        parts.append("")
    return "\n".join(parts)


def _spec_hits(spec, dev):
    """One match-device entry against one Wi-Fi device {name, driver}."""
    if spec == "*":
        return True
    kind, _, val = spec.partition(":")
    if kind == "driver":
        return dev.get("driver") == val
    if kind == "interface-name":
        return fnmatch.fnmatch(dev.get("name", ""), val.lstrip("="))
    return True  # a spec we don't model: assume it applies (conservative)


def section_applies(kv, wifi_devs):
    """Does a [device-*] section reach any of our Wi-Fi devices? Debian ships
    e.g. [device-31-mac-addr-change] match-device=driver:eagle_sdio,driver:wl
    with scan randomisation off: a quirk for those drivers only, not a leak
    on brcmfmac. Unknown devices (None) -> assume it applies."""
    m = (kv.get("match-device") or "").strip()
    if not m or wifi_devs is None:
        return True
    specs = [x.strip() for x in m.split(",") if x.strip() and not x.strip().startswith("except:")]
    return any(_spec_hits(sp, d) for sp in specs for d in wifi_devs) if specs else True


def scan_rand_settings(conf, wifi_devs=None):
    """[(section, value)] for every device section that sets
    wifi.scan-rand-mac-address and applies to one of our Wi-Fi devices."""
    return [(sec, kv["wifi.scan-rand-mac-address"]) for sec, kv in conf.items()
            if (sec == "device" or sec.startswith("device-"))
            and "wifi.scan-rand-mac-address" in kv
            and section_applies(kv, wifi_devs)]


def parse_wifi_devs(dev_list, drivers):
    """`nmcli -t -f DEVICE,TYPE device` text + {dev: driver} -> [{name, driver}]."""
    out = []
    for line in (dev_list or "").splitlines():
        name, _, typ = line.partition(":")
        if typ.strip() == "wifi" and name:
            out.append({"name": name, "driver": drivers.get(name, "")})
    return out


def parse_manifest(text):
    """`sha256sum` lines plus our `link:TARGET  PATH` lines -> {path: digest}."""
    out = {}
    for line in (text or "").splitlines():
        line = line.lstrip("\\")                 # sha256sum's mark for an escaped name
        dig, sep, path = line.partition("  ")
        if sep and path.startswith("/") and (dig.startswith("link:") or len(dig) == 64):
            out[path] = dig
    return out


def manifest_id(files):
    """One short digest for a whole manifest (None for no manifest)."""
    if not files:
        return None
    body = "\n".join("%s %s" % (files[p], p) for p in sorted(files))
    return hashlib.sha256(body.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def manifest_diff(old, new):
    """[(word, path)]: changed / new / gone, by path."""
    out = [("changed" if p in old else "new", p) for p in new if old.get(p) != new[p]]
    out += [("gone", p) for p in old if p not in new]
    return sorted(out, key=lambda x: x[1])


def parse_lock(text):
    """`doodad-lock status` -> dict. It answers like
    "secret=pin unlocked=1 open=1 pin=set window=0": secret is what the lock
    asks for next (password before setup), pin is set | off (waiting for the
    passphrase) | none, window the seconds agents still have sudo."""
    return dict(w.split("=", 1) for w in (text or "").split() if "=" in w)


def parse_rfkill(text):
    """`rfkill -rno TYPE,SOFT,HARD` -> {wifi|bluetooth: on|off}. A type is on
    when any radio of it can send (the onboard one or a USB adapter)."""
    out = {}
    for line in (text or "").splitlines():
        f = line.split()
        if len(f) < 3 or f[0] not in ("wlan", "bluetooth"):
            continue
        k = "wifi" if f[0] == "wlan" else "bluetooth"
        live = f[1] == "unblocked" and f[2] == "unblocked"
        out[k] = "on" if live or out.get(k) == "on" else "off"
    return out


def conn_default(conf, key):
    v = conf.get("connection", {}).get(key)
    return v if v not in (None, "") else None


def _ip_of(host):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


_TS4 = ipaddress.ip_network("100.64.0.0/10")
_TS6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def classify_addr(local):
    """A `ss` local address -> (scope, host, iface, port).
    scope: loopback | mesh | all | lan."""
    host, _, port = local.rpartition(":")
    host = host.strip("[]")
    iface = ""
    if "%" in host:
        host, _, iface = host.partition("%")
        host = host.strip("[]")
    if iface == "lo":
        return "loopback", host, iface, port
    if iface.startswith("tailscale"):
        return "mesh", host, iface, port
    if host in ("*", "0.0.0.0", "::", ""):
        return "all", host, iface, port
    ip = _ip_of(host)
    if ip is not None:
        if ip.is_loopback:
            return "loopback", host, iface, port
        if (ip.version == 4 and ip in _TS4) or (ip.version == 6 and ip in _TS6):
            return "mesh", host, iface, port
    return "lan", host, iface, port


def parse_ss(text):
    """`ss -H -tulpn` -> [{proto, local, scope, port, proc}] for every socket."""
    out = []
    for line in (text or "").splitlines():
        f = line.split()
        if len(f) < 5:
            continue
        if f[0] in ("Netid", "State"):
            continue
        proto, local = f[0], f[4]
        rest = " ".join(f[6:]) if len(f) > 6 else ""
        m = re.search(r'"([^"]+)"', rest)
        scope, host, iface, port = classify_addr(local)
        out.append({"proto": proto, "local": local, "scope": scope, "host": host,
                    "iface": iface, "port": port, "proc": m.group(1) if m else "?"})
    return out


DHCP_CLIENT_PORTS = {("udp", "68"), ("udp", "546")}


def exposed_listeners(socks):
    """Listening sockets reachable from a LAN: not loopback, not mesh-only,
    not a DHCP client port. tailscaled is split out (it's the mesh, leave it).
    Deduped by (proto, port, proc) so v4+v6 count once. -> (exposed, mesh_side)"""
    exposed, mesh, seen = [], [], set()
    for s in socks:
        if s["scope"] in ("loopback", "mesh"):
            continue
        if (s["proto"], s["port"]) in DHCP_CLIENT_PORTS:
            continue
        key = (s["proto"], s["port"], s["proc"])
        if key in seen:
            continue
        seen.add(key)
        (mesh if s["proc"] == "tailscaled" else exposed).append(s)
    return exposed, mesh


def hosts_rename(text, old, new):
    """Swap the hostname token on the 127.0.1.1 line of /etc/hosts (append one
    if there is none), so sudo keeps resolving the new name."""
    lines = (text or "").splitlines()
    done = False
    for i, line in enumerate(lines):
        f = line.split()
        if f and f[0] == "127.0.1.1":
            names = f[1:]
            names = [new if t == old else t for t in names] if old in names else [new] + names
            lines[i] = "\t".join([f[0]] + names)
            done = True
            break
    if not done:
        lines.append("127.0.1.1\t%s" % new)
    return "\n".join(lines) + "\n"


def identifying(name, user=""):
    n = (name or "").lower()
    if not n:
        return False
    words = list(IDENT_WORDS)
    if user and len(user) >= 4 and user.lower() not in GENERIC_USERS:
        words.append(user.lower())
    return any(w in n for w in words)


def mac_status(raw, default=None):
    """cloned-mac-address -> (trackable, short words)."""
    v = (raw or "").strip() or (default or "preserve")
    lv = v.lower()
    if lv == "random":
        return False, "new random MAC each connect"
    if lv in ("stable", "stable-ssid"):
        return False, "own random MAC per network"
    if lv in ("preserve", "permanent"):
        return True, "real MAC"
    return True, "fixed MAC " + v


def sends_hostname(raw):
    return (raw or "yes").strip().lower() not in FALSY


# ---------------------------------------------------------------- gather
def gather(ex):
    """Read everything the audit needs. Read-only; returns a plain dict."""
    s = {"errors": {}}
    boot = {"text": "", "err": "no answer"}       # hashing takes a few seconds: alongside

    def scan():
        try:
            boot["text"], boot["err"] = ex.scan_boot()
        except Exception as e:  # noqa: BLE001 - an audit still shows the rest
            boot["err"] = type(e).__name__
    scanner = threading.Thread(target=scan, daemon=True)
    scanner.start()
    rc, out, err = ex.run(["hostname"])
    s["hostname"] = out.strip() if rc == 0 else ""
    s["user"] = ex.user()

    rc, out, err = ex.run(["bluetoothctl", "show"], timeout=6)
    s["bt"] = parse_btshow(out)
    if not s["bt"]["present"]:
        s["bt"]["err"] = (err or out).strip().splitlines()[-1][:60] if (err or out).strip() else ""
    bconf = parse_ini(ex.read_file(BT_MAIN_CONF) or "")
    s["bt_privacy"] = bconf.get("General", {}).get("Privacy", "off")

    rc, out, err = ex.run(["NetworkManager", "--print-config"])
    if rc == 127:
        s["errors"]["nmconf"] = "NetworkManager not found"
    if rc == 0 and out.strip():
        s["nmconf"] = parse_ini(out)
        s["nmconf_src"] = "print-config"
    else:
        texts = []
        for d in NM_CONF_DIRS[:2]:
            texts += [ex.read_file(os.path.join(d, n)) or "" for n in ex.listdir(d)
                      if n.endswith(".conf")]
        texts.append(ex.read_file(NM_CONF_MAIN) or "")
        d = NM_CONF_DIRS[2]
        texts += [ex.read_file(os.path.join(d, n)) or "" for n in ex.listdir(d)
                  if n.endswith(".conf")]
        s["nmconf"] = merge_ini(texts)
        s["nmconf_src"] = "files"
    s["dropin"] = ex.read_file(DROPIN)
    # which Wi-Fi devices (and drivers) exist, so driver-specific quirk
    # sections aren't mistaken for leaks; None = couldn't tell
    s["wifi_devs"] = None
    rc, out, err = ex.run(["nmcli", "-t", "-f", "DEVICE,TYPE", "device"])
    if rc == 0:
        drivers = {}
        for line in out.splitlines():
            name, _, typ = line.partition(":")
            if typ.strip() == "wifi" and name:
                r2, o2, e2 = ex.run(["nmcli", "-g", "GENERAL.DRIVER", "device", "show", name])
                drivers[name] = o2.strip() if r2 == 0 else ""
        s["wifi_devs"] = parse_wifi_devs(out, drivers)

    rc, out, err = ex.run(["nmcli", "-t", "-f", "NAME,UUID,TYPE,DEVICE", "connection", "show"])
    s["wifi"] = []
    if rc != 0:
        s["errors"]["wifi"] = (err or "nmcli failed").strip()[:60]
    else:
        for c in parse_nm_list(out):
            if c["type"] not in ("802-11-wireless", "wifi"):
                continue
            rc2, out2, err2 = ex.run(["nmcli", "-t", "connection", "show", "uuid", c["uuid"]])
            props = parse_nm_props(out2) if rc2 == 0 else {}
            c["props"] = {k: props[k] for k in WIFI_PROPS if k in props}
            if rc2 != 0:
                c["err"] = (err2 or "read failed").strip()[:60]
            s["wifi"].append(c)

    rc, out, err = ex.run(["systemctl", "show", "--no-pager",
                           "-p", "Id,LoadState,ActiveState,UnitFileState", *UNITS])
    s["units"] = parse_units(out if rc == 0 else "", UNITS)
    if rc != 0:
        s["errors"]["units"] = (err or "systemctl failed").strip()[:60]

    rc, out, err = ex.sudo(["ss", "-H", "-tulpn"])      # root to see process names
    if rc != 0:
        rc, out, err = ex.run(["ss", "-H", "-tulpn"])
    s["listen"] = parse_ss(out) if rc == 0 else []
    if rc != 0:
        s["errors"]["listen"] = (err or "ss failed").strip()[:60]

    scanner.join(95)
    text, err = boot["text"], boot["err"]
    s["boot"] = parse_manifest(text)
    if err or not s["boot"]:
        s["errors"]["boot"] = err or "nothing to read"
    s["boot_base"] = ex.load_boot()

    rc, out, err = ex.run(["doodad-lock", "status"], timeout=4)
    s["lock"] = parse_lock(out) if rc == 0 else None
    if rc not in (0, 127):
        s["errors"]["lock"] = (err or out or "no answer").strip()[:60]
    s["ai"] = ex.ai_model()

    rc, out, err = ex.run(["rfkill", "-rno", "TYPE,SOFT,HARD"], timeout=4)
    s["radios"] = parse_rfkill(out) if rc == 0 else {}
    if rc != 0:
        s["errors"]["radios"] = (err or "rfkill failed").strip()[:60]
    s["net_timer"] = _read_unit(ex, NET_TIMER)
    return s


# ---------------------------------------------------------------- changes
# A change is a plain dict {kind, ..., before, after}. apply writes `after`,
# revert writes `before`; both are verified by reading the value back.
def ch_bt(prop, before, after, name=""):
    return {"kind": "bt", "prop": prop, "before": before, "after": after, "name": name}


def ch_nm(conn, prop, after):
    return {"kind": "nm", "uuid": conn["uuid"], "conn": conn["name"],
            "active": bool(conn.get("device")), "prop": prop,
            "before": conn["props"].get(prop, ""), "after": after}


def ch_unit(unit, cur, after):
    return {"kind": "unit", "unit": unit,
            "before": {"file": cur.get("file", ""), "active": cur.get("active", "")},
            "after": after}


def ch_file(path, before, after):
    return {"kind": "file", "path": path, "before": before, "after": after}


def ch_hostname(before, after):
    return {"kind": "hostname", "before": before, "after": after}


def ch_radio(dev, before, after):
    return {"kind": "radio", "dev": dev, "before": before, "after": after}


def ch_boot(base, files):
    """Vouch for the files as they are now. Only the digests travel in the
    change (it lands in the history); the manifest itself is on the executor."""
    return {"kind": "boot", "n": len(files), "before": manifest_id((base or {}).get("files")),
            "after": manifest_id(files)}


NM_SHORT = {"802-11-wireless.cloned-mac-address": "mac",
            "ipv4.dhcp-send-hostname": "send hostname v4",
            "ipv6.dhcp-send-hostname": "send hostname v6",
            "802-11-wireless.hidden": "hidden"}


def _fmt(v):
    if v is None:
        return "none"
    if isinstance(v, dict):                  # a unit: "running, enabled"
        up = "running" if v.get("active") in ("active", "activating") else "stopped"
        return "%s, %s" % (up, v.get("file") or "-") if v.get("file") != "masked" else "masked"
    return v if v != "" else "default"


def describe(c, reverse=False):
    a, b = (c["after"], c["before"]) if reverse else (c["before"], c["after"])
    k = c["kind"]
    if k == "bt":
        return "bluetooth %s: %s → %s" % (c["prop"], _fmt(a), _fmt(b))
    if k == "nm":
        return "%s %s: %s → %s" % (c["conn"], NM_SHORT.get(c["prop"], c["prop"]),
                                     _fmt(a), _fmt(b))
    if k == "unit":
        name = c["unit"].replace("-daemon", "").replace(".service", "").replace(".", " ")
        if a.get("file") == b.get("file"):       # only started or stopped
            name = {NET_TIMER: "the wi-fi watchdog", MESH_SVC: "meshtastic (lora)"}.get(c["unit"], name)
            return "%s: %s" % (name, "start" if b.get("active") == "active" else "stop")
        return "%s: %s → %s" % (name, _fmt(a), _fmt(b))
    if k == "file":
        name = os.path.basename(c["path"])
        return ("remove %s" % name) if b is None else ("write %s" % name)
    if k == "hostname":
        return "hostname: %s → %s" % (a, b)
    if k == "radio":
        return "%s: %s → %s" % (c["dev"], a, b)
    if k == "boot":
        return "remember %d files as good" % c["n"]
    return str(c)


def _err(rc, out, err):
    msg = (err or out or "").strip().splitlines()
    return (msg[-1] if msg else "exit %d" % rc)[:70]


def _bt_failed(rc, out, err):
    text = (out or "") + (err or "")
    return rc != 0 or "Failed" in text or "not available" in text or "Invalid" in text


def _set_unit(ex, unit, target, cur):
    """Drive a unit to target {file, active}. Returns an error string or ''."""
    errs = []

    def sc(*a):
        rc, out, err = ex.sudo(["systemctl", *a])
        if rc != 0:
            errs.append(_err(rc, out, err))
    cur_file, tfile = cur.get("file", ""), target.get("file", "")
    want_up = target.get("active") == "active"
    if not want_up:
        sc("stop", unit)
    if tfile == "masked":
        if cur_file == "enabled":
            sc("disable", unit)
        if cur_file != "masked":
            sc("mask", unit)
    else:
        if cur_file == "masked":
            sc("unmask", unit)
        if tfile == "enabled" and cur_file != "enabled":
            sc("enable", unit)
        elif tfile == "disabled" and cur_file in ("enabled", "masked"):
            sc("disable", unit)
    if want_up:
        sc("start", unit)
    return "; ".join(errs)


def _read_unit(ex, unit):
    rc, out, err = ex.run(["systemctl", "show", "--no-pager",
                           "-p", "Id,LoadState,ActiveState,UnitFileState", unit])
    return parse_units(out if rc == 0 else "", [unit])[unit]


def read_value(ex, c):
    """Current value of what a change touches (for verify)."""
    k = c["kind"]
    if k == "bt":
        rc, out, err = ex.run(["bluetoothctl", "show"], timeout=6)
        return parse_btshow(out).get(c["prop"])
    if k == "nm":
        rc, out, err = ex.run(["nmcli", "-t", "connection", "show", "uuid", c["uuid"]])
        return parse_nm_props(out).get(c["prop"]) if rc == 0 else None
    if k == "unit":
        u = _read_unit(ex, c["unit"])
        return {"file": u["file"], "active": u["active"]}
    if k == "file":
        return ex.read_file(c["path"])
    if k == "hostname":
        rc, out, err = ex.run(["hostname"])
        return out.strip() if rc == 0 else None
    if k == "radio":
        rc, out, err = ex.run(["rfkill", "-rno", "TYPE,SOFT,HARD"], timeout=4)
        return parse_rfkill(out).get(c["dev"]) if rc == 0 else None
    if k == "boot":
        return manifest_id((ex.load_boot() or {}).get("files"))
    return None


def _matches(c, want, got):
    if c["kind"] == "unit":
        if got is None:
            return False
        up = got.get("active") in ("active", "activating", "reloading")
        if up != (want.get("active") == "active"):
            return False
        if want.get("file") in ("enabled", "disabled", "masked"):
            return got.get("file") == want.get("file")
        return True
    if c["kind"] == "nm" and want == "" and got == "":
        return True
    if c["kind"] == "nm":
        # NM ternaries (e.g. dhcp-send-hostname on trixie) read back as
        # -1/0/1 after being written as default/no/yes
        return _tern(got) == _tern(want)
    return got == want


_TERN = {"no": "0", "false": "0", "off": "0", "0": "0",
         "yes": "1", "true": "1", "on": "1", "1": "1",
         "default": "-1", "-1": "-1"}


def _tern(v):
    if v is None:
        return None
    return _TERN.get(str(v).strip().lower(), v)


def write_value(ex, c, want):
    """Write `want` for change c. Returns '' on success or an error string.
    Never touches link state: nm edits only modify the saved profile."""
    k = c["kind"]
    try:
        if k == "bt":
            if c["prop"] == "alias":
                if want == c.get("name"):
                    argv = ["bluetoothctl", "reset-alias"]
                else:
                    argv = ["bluetoothctl", "system-alias", want]
            else:
                argv = ["bluetoothctl", c["prop"], "on" if want == "yes" else "off"]
            rc, out, err = ex.sudo(argv)
            return _err(rc, out, err) if _bt_failed(rc, out, err) else ""
        if k == "nm":
            rc, out, err = ex.sudo(["nmcli", "connection", "modify", "uuid", c["uuid"],
                                    c["prop"], want])
            return _err(rc, out, err) if rc != 0 else ""
        if k == "unit":
            return _set_unit(ex, c["unit"], want, read_value(ex, c) or {})
        if k == "file":
            if want is None:
                rc, out, err = ex.sudo(["rm", "-f", c["path"]])
            else:
                rc, out, err = ex.sudo(["tee", c["path"]], input=want)
            if rc != 0:
                return _err(rc, out, err)
            if "/NetworkManager/" in c["path"]:
                ex.sudo(["nmcli", "general", "reload", "conf"])
            return ""
        if k == "hostname":
            cur = read_value(ex, c) or ""
            hosts = ex.read_file(HOSTS) or ""
            rc, out, err = ex.sudo(["tee", HOSTS], input=hosts_rename(hosts, cur, want))
            if rc != 0:
                return _err(rc, out, err)
            rc, out, err = ex.sudo(["hostnamectl", "set-hostname", want])
            return _err(rc, out, err) if rc != 0 else ""
        if k == "radio":
            if c["dev"] == "wifi":            # through NetworkManager, so it agrees
                argv = ["nmcli", "radio", "wifi", want]
            else:
                argv = ["rfkill", "unblock" if want == "on" else "block", c["dev"]]
            rc, out, err = ex.sudo(argv)
            return _err(rc, out, err) if rc != 0 else ""
        if k == "boot":
            files = getattr(ex, "boot_files", None)
            if not files or manifest_id(files) != want:
                return "the files changed again: r to rescan"
            return ex.save_boot({"at": _now(), "files": files})
    except Exception as e:  # noqa: BLE001
        return "%s: %s" % (type(e).__name__, e)
    return "unknown change kind %r" % k


def apply_one(ex, c, reverse=False):
    """Write one change and read it back. -> {ok, err, text}."""
    want = c["before"] if reverse else c["after"]
    err = write_value(ex, c, want)
    got = None
    try:
        got = read_value(ex, c)
    except Exception as e:  # noqa: BLE001
        err = err or "%s: %s" % (type(e).__name__, e)
    ok = _matches(c, want, got)
    if not ok and not err:
        err = "did not take (now %s)" % _fmt(got)
    return {"ok": ok, "err": "" if ok else err, "text": describe(c, reverse)}


# ---------------------------------------------------------------- state file
class Store:
    """Prior values for travel/home + a history of individual fixes.
    path=None keeps it in memory (headless preview / selftest)."""

    def __init__(self, path=STATE_PATH):
        self.path = path
        self.data = {"travel": None, "silent": None, "history": []}
        self.err = ""
        if path and os.path.exists(path):
            try:
                with open(path) as f:
                    d = json.load(f)
                if isinstance(d, dict):
                    self.data.update(d)
            except (OSError, ValueError) as e:
                self.err = "state unreadable: %s" % e
        # a hand-edited / damaged file must not crash startup
        for mode_ in ("travel", "silent"):
            t = self.data.get(mode_)
            if t is not None and not (isinstance(t, dict)
                                      and isinstance(t.get("changes", []), list)):
                self.err = "state file: ignored a malformed %s record" % mode_
                self.data[mode_] = None
            elif isinstance(t, dict):
                t["changes"] = [c for c in t.get("changes", []) if isinstance(c, dict)]
        if not isinstance(self.data.get("history"), list):
            self.data["history"] = []

    def record(self, mode_):
        t = self.data.get(mode_)
        return t if isinstance(t, dict) and t.get("on") else None

    @property
    def travel(self):
        return self.record("travel")

    @property
    def silent(self):
        return self.record("silent")

    def save(self):
        self.data["history"] = self.data.get("history", [])[-50:]
        if not self.path:
            return True
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.data, f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            return True
        except OSError as e:
            self.err = "can't save state: %s" % e
            return False


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- fixes
def fix_bt(snap):
    bt = snap["bt"]
    if not bt.get("present"):
        return []
    out = []
    if bt.get("discoverable") == "yes":
        out.append(ch_bt("discoverable", "yes", "no"))
    if bt.get("pairable") == "yes":
        out.append(ch_bt("pairable", "yes", "no"))
    alias = generic_alias()
    if bt.get("alias", "") != alias:
        out.append(ch_bt("alias", bt.get("alias", ""), alias, bt.get("name", "")))
    return out


def fix_avahi(snap):
    u = snap["units"]
    out = []
    svc, sock = u.get(AVAHI_SVC, {}), u.get(AVAHI_SOCK, {})
    # order matters: service first (stop/disable), then mask the socket; the
    # revert runs in reverse so the socket is unmasked before the service
    # (which Requires= it) starts again.
    if installed(svc) and (svc.get("active") == "active" or svc.get("file") == "enabled"):
        out.append(ch_unit(AVAHI_SVC, svc, {"file": "disabled", "active": "inactive"}))
    if installed(sock) and (sock.get("active") == "active" or sock.get("file") == "enabled"):
        out.append(ch_unit(AVAHI_SOCK, sock, {"file": "masked", "active": "inactive"}))
    return out


def profile_issues(conn, conf):
    p = conn.get("props", {})
    track, mac_words = mac_status(p.get("802-11-wireless.cloned-mac-address"),
                                  conn_default(conf, "wifi.cloned-mac-address"))
    issues = []
    if track:
        issues.append(mac_words)
    if p.get("802-11-wireless.hidden", "no").lower() in ("yes", "true"):
        issues.append("hidden: probes for it")
    host = [v for v in ("ipv4", "ipv6") if "%s.dhcp-send-hostname" % v in p
            and sends_hostname(p["%s.dhcp-send-hostname" % v])]
    if host:
        issues.append("sends hostname")
    return issues, track, host


def fix_profile(conn, conf):
    issues, track, host = profile_issues(conn, conf)
    out = []
    if track:
        out.append(ch_nm(conn, "802-11-wireless.cloned-mac-address", "stable"))
    for v in host:
        out.append(ch_nm(conn, "%s.dhcp-send-hostname" % v, "no"))
    return out


def fix_scanrand(snap):
    bad = [sec for sec, v in scan_rand_settings(snap["nmconf"], snap.get("wifi_devs")) if v.lower() in FALSY]
    if not bad:
        return []
    cur = parse_ini(snap.get("dropin") or "")
    for sec in bad:
        cur.setdefault(sec, {})["wifi.scan-rand-mac-address"] = "yes"
    body = "# written by the opsec app: scan with a random MAC\n" + render_ini(cur)
    return [ch_file(DROPIN, snap.get("dropin"), body)]


def plan_travel(snap):
    """Everything travel mode would change, skipping what's already right."""
    out = fix_bt(snap) + fix_avahi(snap)
    for c in snap["wifi"]:
        out += fix_profile(c, snap["nmconf"])
    return out


def plan_silent(snap):
    """Every transmitter off. Order matters: the watchdog first, or it turns
    Wi-Fi back on within 30 s; the revert runs backwards, so it starts last.
    Units are only stopped, never disabled: a reboot brings them back."""
    out = []
    for unit, cur in ((NET_TIMER, snap.get("net_timer") or {}),
                      (MESH_SVC, snap["units"].get(MESH_SVC, {}))):
        if cur.get("active") == "active":
            out.append(ch_unit(unit, cur, {"file": cur.get("file", ""), "active": "inactive"}))
    for dev in ("bluetooth", "wifi"):
        if snap.get("radios", {}).get(dev) == "on":
            out.append(ch_radio(dev, "on", "off"))
    return out


def on_air(snap):
    """What can transmit right now, in plain words."""
    out = [w for k, w in (("wifi", "wi-fi"), ("bluetooth", "bt"))
           if snap.get("radios", {}).get(k) == "on"]
    if snap["units"].get(MESH_SVC, {}).get("active") == "active":
        out.append("lora")
    return out


def hidden_ssids(snap):
    return [c["props"].get("802-11-wireless.ssid") or c["name"] for c in snap["wifi"]
            if c.get("props", {}).get("802-11-wireless.hidden", "no").lower() in ("yes", "true")]


# ---------------------------------------------------------------- audit
def _check(cid, title, verdict, summary, why, items=(), fixes=()):
    return {"id": cid, "title": title, "verdict": verdict, "summary": summary,
            "why": why, "items": list(items), "fixes": list(fixes)}


def _fix(fid, label, changes, note=""):
    return {"id": fid, "label": label, "changes": changes, "note": note}


ACTIVE_NOTE = ("Profile edits apply the next time it connects. The active "
               "connection is NOT dropped or reconnected now.")


def audit(snap):
    checks = []
    for fn in (_a_bt, _a_scanrand, _a_profiles, _a_mdns, _a_listen, _a_mesh, _a_hostname,
               _a_boot, _a_taken, _a_ai, _a_radio):
        try:
            checks.append(fn(snap))
        except Exception as e:  # noqa: BLE001
            checks.append(_check(fn.__name__[3:], fn.__name__[3:], INFO, "couldn't check",
                                 "The check itself failed: %s: %s" % (type(e).__name__, e)))
    return checks


def leaks(checks):
    return sum(1 for c in checks if c["verdict"] == LEAK)


def to_check(checks):
    return sum(1 for c in checks if c["verdict"] == CHECK)


def worst_first(checks):
    """For the screens: leaks, then things to look at, info, ok. Stable."""
    return sorted(checks, key=lambda c: RANK.get(c["verdict"], 9))


def _a_bt(s):
    bt, user = s["bt"], s.get("user", "")
    title = "bluetooth"
    if not bt.get("present"):
        return _check("bt", title, OK, "no controller",
                      "No Bluetooth controller answered, so nothing is broadcast. "
                      + (bt.get("err") or ""))
    items = ["powered %s · discoverable %s · pairable %s" % (
        bt.get("powered", "?"), bt.get("discoverable", "?"), bt.get("pairable", "?")),
        "alias: %s" % bt.get("alias", "?")]
    disc = bt.get("discoverable") == "yes"
    named = identifying(bt.get("alias", ""), user)
    pair = bt.get("pairable") == "yes"
    priv = s.get("bt_privacy", "off").lower() in ("off", "")
    if priv:
        items.append("BLE privacy off: active scans send the real BT address "
                     "(set Privacy = device in %s, then restart bluetooth)" % BT_MAIN_CONF)
    fixes = []
    ch = fix_bt(s)
    if ch:
        fixes.append(_fix("bt", "quiet bluetooth: hidden, no pairing, generic name", ch,
                          "Bluetooth stays ON so trackers / floodwatch / skimmer can still "
                          "scan; scanning doesn't need discoverable."))
    if bt.get("powered") != "yes" and not disc:
        return _check("bt", title, OK if not named else INFO, "powered off",
                      "Bluetooth is off, so it isn't broadcasting. When it's on, the "
                      "alias below is what nearby devices would see.", items, fixes)
    why = []
    if disc:
        why.append("It's discoverable: any phone or scanner nearby can list it.")
    if named:
        why.append("Its name ('%s') says what it is; it's answered to anyone who "
                   "knows its address, even when not discoverable." % bt.get("alias"))
    if pair:
        why.append("It accepts pairing requests.")
    if disc or named:
        summ = ", ".join(w for w, on in (("discoverable", disc), ("named", named),
                                         ("pairable", pair)) if on)
        return _check("bt", title, LEAK, summ, " ".join(why), items, fixes)
    if pair or priv:
        return _check("bt", title, INFO, "pairable" if pair else "ble privacy off",
                      " ".join(why) or "Not discoverable and generically named; only "
                      "the BLE address note below remains.", items, fixes)
    return _check("bt", title, OK, "quiet",
                  "Not discoverable, not pairable, generic name.", items, fixes)


def _a_scanrand(s):
    if s["errors"].get("nmconf"):
        return _check("scanrand", "wifi scan mac", INFO, "can't read",
                      "Couldn't read the NetworkManager config: %s" % s["errors"]["nmconf"])
    sets = scan_rand_settings(s["nmconf"], s.get("wifi_devs"))
    bad = [(sec, v) for sec, v in sets if v.lower() in FALSY]
    items = ["[%s] wifi.scan-rand-mac-address=%s" % (sec, v) for sec, v in sets] or \
        ["not set anywhere: NetworkManager default (yes)"]
    if bad:
        return _check("scanrand", "wifi scan mac", LEAK, "real MAC in scans",
                      "Wi-Fi scans send probe requests. With randomisation off they carry "
                      "the adapter's real MAC, so every scan anywhere is the same "
                      "trackable device.", items,
                      [_fix("scanrand", "turn scan MAC randomisation back on", fix_scanrand(s),
                            "Writes %s and reloads NetworkManager's config (no "
                            "reconnect). Some drivers apply it from the next scan, some "
                            "after a reboot." % DROPIN)])
    return _check("scanrand", "wifi scan mac", OK, "randomised",
                  "Scans use a random MAC (NetworkManager's default), so probe requests "
                  "don't identify the Zero.", items)


def _a_profiles(s):
    title = "wifi profiles"
    if s["errors"].get("wifi"):
        return _check("profiles", title, INFO, "can't read",
                      "Couldn't list saved networks: %s" % s["errors"]["wifi"])
    conf = s["nmconf"]
    if not s["wifi"]:
        return _check("profiles", title, OK, "none saved", "No saved Wi-Fi networks.")
    items, bad, fixes, all_ch = [], 0, [], []
    for c in s["wifi"]:
        issues, track, host = profile_issues(c, conf)
        tag = " (active)" if c.get("device") else ""
        if c.get("err"):
            items.append("%s%s: couldn't read (%s)" % (c["name"], tag, c["err"]))
            continue
        items.append("%s%s: %s" % (c["name"], tag, ", ".join(issues) if issues else "ok"))
        bad += 1 if issues else 0
        all_ch += fix_profile(c, conf)
    if all_ch:
        fixes.append(_fix("profiles", "all profiles: own random MAC per network, "
                          "don't send hostname", all_ch,
                          "'stable' = a random MAC that stays the same for each network, "
                          "so DHCP leases keep working (but a router reservation keyed on "
                          "the old MAC won't match). " + ACTIVE_NOTE))
    for c in s["wifi"]:
        if c.get("props", {}).get("802-11-wireless.hidden", "no").lower() in ("yes", "true"):
            ssid = c["props"].get("802-11-wireless.ssid") or c["name"]
            fixes.append(_fix("hidden:" + c["uuid"], "stop probing for '%s'" % ssid,
                              [ch_nm(c, "802-11-wireless.hidden", "no")],
                              "The Zero stops shouting this name, but it will no longer "
                              "find or auto-join that hidden network. " + ACTIVE_NOTE))
    if not bad:
        return _check("profiles", title, OK, "%d clean" % len(s["wifi"]),
                      "Every saved network uses a randomised MAC and keeps the hostname "
                      "to itself.", items, fixes)
    why = []
    if any(profile_issues(c, conf)[1] for c in s["wifi"]):
        why.append("A real or fixed MAC is the same at every network, so venues and "
                   "sniffers can link your visits.")
    if hidden_ssids(s):
        why.append("A hidden network makes the Zero call its name everywhere it goes.")
    if any(profile_issues(c, conf)[2] for c in s["wifi"]):
        why.append("DHCP 'send hostname' tells every router the device's name.")
    return _check("profiles", title, LEAK, "%d of %d leak" % (bad, len(s["wifi"])),
                  " ".join(why), items, fixes)


def _units_err(s, cid, title):
    return _check(cid, title, INFO, "can't read",
                  "Couldn't read service states: %s" % s["errors"]["units"])


def _a_mdns(s):
    if s["errors"].get("units"):
        return _units_err(s, "mdns", "mdns")
    u = s["units"]
    svc, sock = u.get(AVAHI_SVC, {}), u.get(AVAHI_SOCK, {})
    res = u.get("systemd-resolved.service", {})
    items = ["avahi-daemon: %s / %s" % (svc.get("active") or "-", svc.get("file") or "-"),
             "avahi socket: %s / %s" % (sock.get("active") or "-", sock.get("file") or "-")]
    if res.get("active") == "active":
        items.append("systemd-resolved is running: it may answer LLMNR/mDNS for the "
                     "hostname too (resolved.conf LLMNR=no, MulticastDNS=no)")
    ch = fix_avahi(s)
    fixes = [_fix("mdns", "stop + disable avahi, mask its socket", ch,
                  "'.local' name lookups and service discovery stop working.")] if ch else []
    if not installed(svc) and not installed(sock):
        return _check("mdns", "mdns", OK, "no avahi", "avahi isn't installed.", items)
    if svc.get("active") == "active" or sock.get("active") == "active":
        return _check("mdns", "mdns", LEAK, "announcing",
                      "avahi announces '%s.local' and its services to every network the "
                      "Zero joins, so anyone on the same Wi-Fi sees it by name."
                      % (s.get("hostname") or "the hostname"), items, fixes)
    if ch:
        return _check("mdns", "mdns", INFO, "starts on boot",
                      "avahi is stopped but will start again at boot or on demand.",
                      items, fixes)
    return _check("mdns", "mdns", OK, "off", "avahi is off.", items, fixes)


def _a_listen(s):
    title = "listening"
    fw = s["units"].get("cp0-firewall.service", {}).get("active") == "active"
    if s["errors"].get("listen"):
        return _check("listen", title, INFO, "can't read",
                      "Couldn't list sockets: %s" % s["errors"]["listen"])
    exposed, mesh = exposed_listeners(s["listen"])
    items = ["%s %s  %s" % (x["proto"], x["local"], x["proc"]) for x in exposed]
    items += ["%s %s  %s (mesh, left alone)" % (x["proto"], x["local"], x["proc"]) for x in mesh]
    items.append("cp0-firewall: %s" % ("active, drops LAN inbound" if fw else
                                       "unknown" if s["errors"].get("units") else "NOT active"))
    if not exposed:
        return _check("listen", title, OK, "nothing open",
                      "Nothing listens on a LAN-facing address (loopback and Tailscale "
                      "are fine).", items)
    summ = "%d open, %s" % (len(exposed), "fw on" if fw else "fw OFF")
    why = ("%d service(s) listen on LAN-facing addresses, so a port scan on any network "
           "the Zero joins would find them." % len(exposed))
    if s["errors"].get("units"):
        return _check("listen", title, INFO, "%d open, fw ?" % len(exposed),
                      why + " Couldn't read whether cp0-firewall is active.", items)
    if fw:
        return _check("listen", title, INFO, summ, why + " cp0-firewall is active and drops "
                      "LAN inbound, so they're only reachable over Tailscale. No fix needed.",
                      items)
    return _check("listen", title, LEAK, summ, why + " The firewall is NOT active. No "
                  "automatic fix (opsec never touches the firewall or ssh): start "
                  "cp0-firewall, or stop the services you don't need.", items)


def _a_mesh(s):
    if s["errors"].get("units"):
        return _units_err(s, "mesh", "meshtastic")
    u = s["units"].get("meshtasticd.service", {})
    if u.get("active") == "active":
        return _check("mesh", "meshtastic", INFO, "node on air",
                      "meshtasticd transmits over LoRa: a node name, and a position if "
                      "one is configured, to every receiver in range (km). No automatic "
                      "fix.",
                      ["change the owner name and turn off position sharing in the "
                       "meshtastic app, or: meshtastic --host localhost --set-owner NAME",
                       "config: /etc/meshtasticd/config.yaml",
                       "to go silent: stop meshtasticd"])
    return _check("mesh", "meshtastic", OK, "off" if installed(u) else "not installed",
                  "meshtasticd isn't running, so the LoRa radio isn't announcing a node.")


def _a_hostname(s):
    h = s.get("hostname") or "?"
    if identifying(h, s.get("user", "")):
        new = generic_hostname()
        return _check("hostname", "hostname", INFO, h,
                      "'%s' says what this is. It leaks wherever the hostname is sent "
                      "(DHCP, mDNS, the Bluetooth name); travel mode closes those paths, "
                      "so renaming is optional." % h,
                      ["optional: rename to '%s' (not part of travel mode)" % new],
                      [_fix("hostname", "rename host to '%s'" % new,
                            [ch_hostname(h, new)],
                            "Updates /etc/hosts and the hostname. The Tailscale node may "
                            "report the new name to the mesh (its IP stays the same); "
                            "the prompt changes on the next login.")])
    return _check("hostname", "hostname", OK, h, "The hostname doesn't identify the device.")


BOOT_LIMIT = ("This catches a quick edit of the card. It can't catch someone who also "
              "replaced this app or the kernel, so if the Zero was out of your hands and "
              "it matters, don't type your passphrase: put the card in another computer.")


def _a_boot(s):
    title = "boot files"
    if s["errors"].get("boot"):
        return _check("boot", title, INFO, "can't read",
                      "Couldn't read the system files (it needs root): %s" % s["errors"]["boot"])
    files, base = s["boot"], s.get("boot_base")
    ch = [ch_boot(base, files)]
    if not base:
        return _check("boot", title, INFO, "not remembered yet",
                      "The system itself isn't encrypted, so anyone holding the card could "
                      "plant something that steals your passphrase. Remember the files now, "
                      "while you trust them, and opsec will tell you when one changes. "
                      + BOOT_LIMIT, ["%d files: boot, services, login, the lock" % len(files)],
                      [_fix("boot", "remember these files as good", ch,
                            "Do this only when the Zero has been in your hands.")])
    diff = manifest_diff(base["files"], files)
    when = (base.get("at") or "").replace("T", " ")[:16]
    if not diff:
        return _check("boot", title, OK, "unchanged",
                      "Nothing that runs at startup has changed since you vouched for it. "
                      + BOOT_LIMIT, ["%d files, remembered %s" % (len(files), when)])
    items = ["%s %s" % d for d in diff[:20]]
    if len(diff) > 20:
        items.append("and %d more" % (len(diff) - 20))
    fix = _fix("boot", "these changes are mine: remember them", ch,
               "Only if you updated the Zero or changed these yourself.")
    fix["about"] = list(items)                   # what you're vouching for
    items.append("remembered %s" % when)
    return _check("boot", title, CHECK, "%d changed" % len(diff),
                  "Files that run at startup or guard the login aren't what you vouched for. "
                  "An update or a change you made does this too. If you did neither, treat "
                  "the Zero as tampered with. " + BOOT_LIMIT, items, [fix])


def _a_taken(s):
    title, lk = "if taken", s.get("lock")
    keep = "wi-fi passwords and the mesh login stay readable on the card, so if it's lost, " \
           "remove the Zero from the mesh right away"
    if s["errors"].get("lock"):
        return _check("taken", title, CHECK, "lock not answering",
                      "The lock service didn't answer: %s" % s["errors"]["lock"])
    if lk is None:
        return _check("taken", title, INFO, "no folder lock",
                      "doodad-lock isn't installed, so opsec can't tell whether your files "
                      "are encrypted. If they aren't, whoever has the card can read them.", [keep])
    if lk.get("secret") not in ("pin", "passphrase"):
        return _check("taken", title, LEAK, "not encrypted",
                      "The lock has no passphrase yet, so whoever has the card can read "
                      "your files. Set it in Settings > System.", [keep])
    win = int(lk["window"]) if str(lk.get("window", "")).isdigit() else 0
    items = ["agents have sudo for %d more min" % max(1, win // 60)] if win else []
    items.append("pin: " + {"set": "set", "off": "waiting for the passphrase"}.get(
        lk.get("pin"), "not set"))
    items.append(keep)
    if lk.get("open") == "1":
        return _check("taken", title, INFO, "folders open",
                      "Your folders are encrypted on the card, but open until the next "
                      "restart, even with the screen locked. If someone might take the Zero, "
                      "power it off: p on the first screen does it and seals them.", items)
    return _check("taken", title, OK, "sealed", "Your folders are encrypted and closed.", items)


def _a_ai(s):
    title, m = "ai model", s.get("ai")
    if m is None:
        return _check("ai", title, OK, "no agent", "The agent isn't set up here.")
    if m["local"] is None:
        return _check("ai", title, INFO, "can't tell",
                      "Couldn't work out which model the agent uses by default.")
    if m["local"]:
        return _check("ai", title, OK, "your own", "The agent's default model runs on your own "
                      "machine, so what you ask it stays with you.", [m["name"]])
    return _check("ai", title, INFO, "cloud", "The agent's default model runs on someone else's "
                  "computer. What you type, say or show it leaves the Zero.",
                  [m["name"], "for anything sensitive, switch to a local model in the agent (/model)"])


def _a_radio(s):
    title, air = "transmitters", on_air(s)
    if s["errors"].get("radios"):
        return _check("radio", title, INFO, "can't read",
                      "Couldn't read the radios: %s" % s["errors"]["radios"])
    items = ["not counted: LoRa, sub-GHz and nRF apps, which only send while you use them",
             "listening still works in silent mode: the SDR and GPS never transmit"]
    if s.get("silent"):
        if air:
            return _check("radio", title, CHECK, "silent broken: " + ", ".join(air),
                          "Silent mode is on, but something turned a transmitter back on "
                          "(a restart does this). Press s to end silent mode, then s again.", items)
        return _check("radio", title, OK, "silent", "Every transmitter is off. "
                      "Press s to put them back.", items)
    if not air:
        return _check("radio", title, OK, "all off", "Nothing is transmitting.", items)
    return _check("radio", title, INFO, ", ".join(air),
                  "These can be heard and located by anyone nearby with the right receiver, "
                  "whatever name or MAC they use. s (silent mode) turns them all off.", items)


# ---------------------------------------------------------------- actions
class Opsec:
    """The app's state: the executor, the state file, the latest audit."""

    def __init__(self, ex=None, store=None):
        self.fake = _fake() if ex is None else ex.fake
        self.ex = ex or (FakeExec() if self.fake else RealExec())
        if store is None:
            store = Store(None if self.fake else STATE_PATH)
        self.store = store
        self.snap, self.checks = None, []

    def run_audit(self):
        self.snap = self._gather()
        self.checks = audit(self.snap)
        return self.checks

    def _gather(self):
        snap = gather(self.ex)
        snap["silent"] = self.silent_on
        self.ex.boot_files = snap["boot"]           # what "remember" would save
        return snap

    @property
    def travel_on(self):
        return self.store.travel is not None

    @property
    def silent_on(self):
        return self.store.silent is not None

    def plan_silent(self):
        return plan_silent(self.snap or self._gather())

    def plan_unsilent(self):
        t = self.store.silent
        return [c for c in reversed(t["changes"]) if _maybe_applied(c)] if t else []

    def silent(self):
        return self._enter("silent", plan_silent)

    def unsilent(self):
        return self._leave("silent")

    def power_off(self):
        """Clean shutdown: the folder key only lives in memory, so this seals
        them. -> '' or an error."""
        rc, out, err = self.ex.sudo(["systemctl", "poweroff"])
        return "" if rc == 0 else _err(rc, out, err)

    def plan_travel(self):
        return plan_travel(self.snap or self._gather())

    def plan_home(self):
        t = self.store.travel
        return [c for c in reversed(t["changes"]) if _maybe_applied(c)] if t else []

    def apply_fix(self, fix):
        res = []
        for c in fix["changes"]:
            r = apply_one(self.ex, c)
            res.append(r)
            if r["ok"]:
                self.store.data.setdefault("history", []).append(
                    dict(c, at=_now(), fix=fix["id"]))
        self.store.save()
        return res

    def travel(self):
        return self._enter("travel", plan_travel)

    def home(self):
        return self._leave("travel")

    def _enter(self, mode_, planner):
        """Save prior values first, then change. -> list of results."""
        if self.store.record(mode_):
            return [{"ok": False, "err": "%s mode is already on" % mode_, "text": mode_}]
        snap = self._gather()
        plan = planner(snap)
        rec = {"on": True, "since": _now(), "hidden": hidden_ssids(snap),
               "changes": [dict(c, applied=False) for c in plan]}
        self.store.data[mode_] = rec
        if not self.store.save() and self.store.path:
            self.store.data[mode_] = None
            return [{"ok": False, "err": self.store.err, "text": "save prior values"}]
        res = []
        for c in rec["changes"]:
            # Persist "pending" BEFORE touching the system, so a crash or a
            # failed save afterwards still leaves a record home mode reverts.
            c["pending"] = True
            if not self.store.save():
                c["pending"] = False
                res.append({"ok": False, "err": "can't save state (%s); stopped before "
                            "this change" % self.store.err, "text": describe(c)})
                break
            r = apply_one(self.ex, c)
            # a partial/failed write that still moved the value is reverted too
            c["applied"] = bool(r["ok"]) or not _matches(c, c["before"],
                                                         read_value_safe(self.ex, c))
            c["pending"] = False
            c["err"] = r["err"]
            res.append(r)
            if not self.store.save():
                # on disk it's still "pending", which home also reverts
                res.append({"ok": False, "err": "can't save state (%s); stopped. Turning "
                            "the mode off will still revert it" % self.store.err,
                            "text": "record: " + describe(c)})
                break
        return res

    def _leave(self, mode_):
        """Revert exactly what the mode changed, newest first. The state file is
        updated as part of the operation: if it can't be written, the mode
        stays on (in memory and on disk) and the result says so; running it
        again is safe because each revert just sets the saved prior value."""
        t = self.store.record(mode_)
        if not t:
            return [{"ok": False, "err": "%s mode is off" % mode_, "text": mode_}]
        orig = json.loads(json.dumps(t))
        res, keep = [], []
        for c in reversed(t["changes"]):
            if not _maybe_applied(c):
                continue
            r = apply_one(self.ex, c, reverse=True)
            res.append(r)
            if not r["ok"]:
                keep.insert(0, c)
        if keep:
            t["changes"] = keep
        else:
            self.store.data[mode_] = None
        if not self.store.save():
            self.store.data[mode_] = orig
            res.append({"ok": False, "err": "values restored but can't save state (%s); "
                        "%s mode still shows on. Turning it off again is safe"
                        % (self.store.err, mode_), "text": "%s: record" % mode_})
        return res


def _maybe_applied(c):
    """A travel change home mode must revert: applied, or recorded as pending
    (the app stopped between the write and saving its outcome)."""
    return bool(c.get("applied") or c.get("pending"))


def read_value_safe(ex, c):
    try:
        return read_value(ex, c)
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- the fake
# the onboard radio plus the Alfa (named wlx..., so the sample's
# interface-name:wlx* quirk section applies to it)
DEFAULT_FAKE_WIFI_DEVS = [{"name": "wlan0", "driver": "brcmfmac"},
                          {"name": "wlx00c0cab1e2f3", "driver": "mt76x2u"}]


def sample_world():
    """A plausible un-hardened Zero: BT pairable + named, avahi on, three saved
    networks (one hidden), sshd/meshtasticd on 0.0.0.0 behind cp0-firewall."""
    def wifi(name, uuid, dev, ssid, mac="", hidden="no", h4="yes", h6="yes"):
        return {"name": name, "uuid": uuid, "type": "802-11-wireless", "device": dev,
                "props": {"connection.id": name, "connection.uuid": uuid,
                          "802-11-wireless.ssid": ssid,
                          "802-11-wireless.cloned-mac-address": mac,
                          "802-11-wireless.hidden": hidden,
                          "ipv4.dhcp-send-hostname": h4, "ipv6.dhcp-send-hostname": h6}}
    unit = lambda a, f, load="loaded": {"load": load, "active": a, "file": f}  # noqa: E731
    return {
        "hostname": "cardputer-zero", "user": "user",
        "bt": {"present": True, "addr": "B8:27:EB:00:00:01", "name": "cardputer-zero",
               "alias": "cardputer-zero", "powered": "yes", "discoverable": "no",
               "pairable": "yes"},
        "files": {
            BT_MAIN_CONF: "[General]\n#Privacy = off\n",
            NM_CONF_MAIN: "[main]\nplugins=ifupdown,keyfile\n\n[ifupdown]\nmanaged=false\n",
            HOSTS: "127.0.0.1\tlocalhost\n127.0.1.1\tcardputer-zero\n",
        },
        "conns": [
            wifi("HomeNet", "1a2b-home", "wlan0", "HomeNet"),
            wifi("lab", "3c4d-lab", "", "LabNet-hidden", hidden="yes"),
            wifi("cafe", "5e6f-cafe", "", "Cafe Guest", mac="random", h4="no", h6="no"),
            {"name": "usb0", "uuid": "7a8b-usb", "type": "802-3-ethernet", "device": "",
             "props": {}},
        ],
        "units": {AVAHI_SVC: unit("active", "enabled"), AVAHI_SOCK: unit("active", "enabled"),
                  "systemd-resolved.service": unit("inactive", "", "not-found"),
                  "meshtasticd.service": unit("active", "enabled"),
                  "cp0-firewall.service": unit("active", "enabled"),
                  NET_TIMER: unit("active", "enabled")},
        # three startup files, one of them edited since it was vouched for
        "boot": {"/boot/firmware/cmdline.txt": "a" * 64, "/etc/pam.d/sudo": "b" * 64,
                 "/etc/systemd/system/doodad-lock.service": "c" * 64},
        "boot_base": {"at": "2026-12-20T09:30:00",
                      "files": {"/boot/firmware/cmdline.txt": "a" * 64, "/etc/pam.d/sudo": "0" * 64,
                                "/etc/systemd/system/doodad-lock.service": "c" * 64}},
        "lock": "secret=pin unlocked=1 open=1 pin=set window=0\n",
        "ai": {"name": "example-cloud-model", "local": False},
        "radios": {"wifi": "on", "bluetooth": "on"},
        "power": "on",
        "listen": [
            ("tcp", "LISTEN", "0.0.0.0:22", "sshd"), ("tcp", "LISTEN", "[::]:22", "sshd"),
            ("tcp", "LISTEN", "127.0.0.1:631", "cupsd"),
            ("tcp", "LISTEN", "0.0.0.0:4403", "meshtasticd"),
            ("udp", "UNCONN", "0.0.0.0:5353", "avahi-daemon"),
            ("udp", "UNCONN", "0.0.0.0%wlan0:68", "NetworkManager"),
            ("udp", "UNCONN", "0.0.0.0:41641", "tailscaled"),
            ("tcp", "LISTEN", "100.64.0.5:41112", "tailscaled"),
            ("tcp", "LISTEN", "[fd7a:115c:a1e0::5]:41112", "tailscaled"),
        ],
    }


def _esc(v):
    return v.replace("\\", "\\\\").replace(":", "\\:")


class FakeExec:
    """An in-memory Zero that answers the exact commands opsec runs, so the
    real parsers and write paths are exercised headless. Writes mutate
    self.world; nothing ever leaves the process. self.calls logs every
    command, self.unknown any command it didn't recognise, self.fail lets a
    test make a write fail."""
    fake = True

    def __init__(self, world=None):
        self.world = copy.deepcopy(world or sample_world())
        self.calls, self.writes, self.unknown = [], [], []
        self.fail = set()                    # argv[0:2] tuples that should fail

    # -- reads
    def user(self):
        return self.world["user"]

    def read_file(self, path):
        return self.world["files"].get(path)

    def scan_boot(self):
        return "".join("%s  %s\n" % (d, p) for p, d in self.world["boot"].items()), ""

    def load_boot(self):
        return copy.deepcopy(self.world["boot_base"])

    def save_boot(self, d):
        self.world["boot_base"] = copy.deepcopy(d)
        return ""

    def ai_model(self):
        return self.world["ai"]

    def listdir(self, path):
        pre = path.rstrip("/") + "/"
        return sorted(p[len(pre):] for p in self.world["files"]
                      if p.startswith(pre) and "/" not in p[len(pre):])

    def _btshow(self):
        b = self.world["bt"]
        if not b.get("present"):
            return 1, "", "No default controller available\n"
        power = b["powered"] if self.world["radios"]["bluetooth"] == "on" else "no"
        lines = ["Controller %s (public)" % b["addr"], "\tManufacturer: 0x000f (15)",
                 "\tName: %s" % b["name"], "\tAlias: %s" % b["alias"],
                 "\tClass: 0x00000000 (0)", "\tPowered: %s" % power,
                 "\tPowerState: %s" % ("on" if power == "yes" else "off"),
                 "\tDiscoverable: %s" % b["discoverable"],
                 "\tDiscoverableTimeout: 0x000000b4 (180)",
                 "\tPairable: %s" % b["pairable"], "\tDiscovering: no"]
        return 0, "\n".join(lines) + "\n", ""

    def _ss(self):
        avahi_up = self.world["units"][AVAHI_SVC]["active"] == "active"
        out = []
        for i, (proto, state, local, proc) in enumerate(self.world["listen"]):
            if proc == "avahi-daemon" and not avahi_up:
                continue
            out.append('%-5s %-6s 0      128    %s    %s    users:(("%s",pid=%d,fd=3))'
                       % (proto, state, local, "0.0.0.0:*" if "." in local else "[::]:*",
                          proc, 400 + i))
        return 0, "\n".join(out) + "\n", ""

    def _conn(self, uuid):
        return next((c for c in self.world["conns"] if c["uuid"] == uuid), None)

    def run(self, argv, timeout=8):
        self.calls.append(("run", tuple(argv)))
        w = self.world
        a = list(argv)
        if a == ["hostname"]:
            return 0, w["hostname"] + "\n", ""
        if a == ["bluetoothctl", "show"]:
            return self._btshow()
        if a == ["NetworkManager", "--print-config"]:
            texts = [w["files"].get(NM_CONF_MAIN, "")]
            d = NM_CONF_DIRS[2]
            texts += [w["files"][d + "/" + n] for n in self.listdir(d)]
            return 0, "# NetworkManager configuration (fake)\n" + render_ini(merge_ini(texts)), ""
        if a[:4] == ["nmcli", "-t", "-f", "NAME,UUID,TYPE,DEVICE"]:
            return 0, "".join("%s:%s:%s:%s\n" % (_esc(c["name"]), c["uuid"], c["type"],
                                                 c["device"]) for c in w["conns"]), ""
        if a == ["nmcli", "-t", "-f", "DEVICE,TYPE", "device"]:
            devs = w.get("wifi_devs", DEFAULT_FAKE_WIFI_DEVS)
            return 0, "".join("%s:wifi\n" % d["name"] for d in devs) + "lo:loopback\n", ""
        if a[:4] == ["nmcli", "-g", "GENERAL.DRIVER", "device"]:
            devs = {d["name"]: d["driver"] for d in w.get("wifi_devs", DEFAULT_FAKE_WIFI_DEVS)}
            return (0, devs[a[5]] + "\n", "") if a[5] in devs else (10, "", "Error: no device\n")
        if a[:5] == ["nmcli", "-t", "connection", "show", "uuid"]:
            c = self._conn(a[5])
            if not c:
                return 10, "", "Error: no such connection profile.\n"
            return 0, "".join("%s:%s\n" % (k, _esc(v)) for k, v in c["props"].items()), ""
        if a[:2] == ["systemctl", "show"]:
            units = [x for x in a[2:] if not x.startswith("-") and x != "Id,LoadState,ActiveState,UnitFileState"]
            blocks = []
            for u in units:
                s = w["units"].get(u, {"load": "not-found", "active": "inactive", "file": ""})
                blocks.append("Id=%s\nLoadState=%s\nActiveState=%s\nUnitFileState=%s\n"
                              % (u, "masked" if s["file"] == "masked" else s["load"],
                                 s["active"], s["file"]))
            return 0, "\n".join(blocks), ""
        if a == ["ss", "-H", "-tulpn"]:
            return self._ss()
        if a == ["doodad-lock", "status"]:
            return (0, w["lock"], "") if w["lock"] else (127, "", "doodad-lock: not installed")
        if a == ["rfkill", "-rno", "TYPE,SOFT,HARD"]:
            return 0, "".join("%s %s unblocked\n" % (t, "unblocked" if w["radios"][k] == "on" else "blocked")
                              for t, k in (("wlan", "wifi"), ("bluetooth", "bluetooth"))), ""
        if a[:1] == ["cat"] and len(a) == 2:
            v = w["files"].get(a[1])
            return (0, v, "") if v is not None else (1, "", "No such file\n")
        self.unknown.append(tuple(argv))
        return 1, "", "fake: unknown command %s\n" % " ".join(argv)

    # -- writes
    def sudo(self, argv, input=None):
        a = list(argv)
        if a in (["ss", "-H", "-tulpn"],) or a[:1] == ["cat"]:
            return self.run(a)
        self.calls.append(("sudo", tuple(argv)))
        self.writes.append(tuple(argv))
        if tuple(a[:2]) in self.fail or tuple(a[:3]) in self.fail:
            return 1, "", "fake: forced failure\n"
        w = self.world
        if a[0] == "bluetoothctl":
            b = w["bt"]
            if a[1] in ("discoverable", "pairable") and len(a) == 3:
                b[a[1]] = "yes" if a[2] == "on" else "no"
                return 0, "Changing %s %s succeeded\n" % (a[1], a[2]), ""
            if a[1] == "system-alias" and len(a) == 3:
                b["alias"] = a[2]
                return 0, "Changing %s succeeded\n" % a[2], ""
            if a[1] == "reset-alias":
                b["alias"] = b["name"]
                return 0, "Changing %s succeeded\n" % b["name"], ""
        if a[:4] == ["nmcli", "connection", "modify", "uuid"] and len(a) >= 7:
            c = self._conn(a[4])
            if not c:
                return 10, "", "Error: unknown connection\n"
            pairs = a[5:]
            for k, v in zip(pairs[::2], pairs[1::2]):
                c["props"][k] = v
            return 0, "", ""
        if a == ["nmcli", "general", "reload", "conf"]:
            return 0, "", ""
        if a[:3] == ["nmcli", "radio", "wifi"] and len(a) == 4:
            w["radios"]["wifi"] = a[3]
            return 0, "", ""
        if a[0] == "rfkill" and len(a) == 3:
            w["radios"][a[2]] = "on" if a[1] == "unblock" else "off"
            return 0, "", ""
        if a == ["systemctl", "poweroff"]:
            w["power"] = "off"
            return 0, "", ""
        if a[0] == "systemctl" and len(a) == 3:
            u = w["units"].setdefault(a[2], {"load": "loaded", "active": "inactive", "file": "disabled"})
            verb = a[1]
            if verb in ("start",) and u["file"] == "masked":
                return 1, "", "Failed to start %s: Unit %s is masked.\n" % (a[2], a[2])
            if verb == "start" and a[2] == AVAHI_SVC and w["units"][AVAHI_SOCK]["file"] == "masked":
                return 1, "", "Failed to start: avahi-daemon.socket is masked\n"
            if verb == "start":
                u["active"] = "active"
            elif verb == "stop":
                u["active"] = "inactive"
            elif verb == "enable":
                u["file"] = "enabled"
            elif verb == "disable":
                u["file"] = "disabled" if u["file"] != "masked" else "masked"
            elif verb == "mask":
                u["_unmasked_file"] = u["file"]
                u["file"] = "masked"
            elif verb == "unmask":
                if u["file"] == "masked":       # back to whatever the symlinks say
                    u["file"] = u.pop("_unmasked_file", "disabled")
            else:
                return 1, "", "fake: unknown verb\n"
            return 0, "", ""
        if a[0] == "tee" and len(a) == 2:
            w["files"][a[1]] = input or ""
            return 0, input or "", ""
        if a[:2] == ["rm", "-f"] and len(a) == 3:
            w["files"].pop(a[2], None)
            return 0, "", ""
        if a[:2] == ["hostnamectl", "set-hostname"] and len(a) == 3:
            w["hostname"] = a[2]
            return 0, "", ""
        self.unknown.append(tuple(argv))
        return 1, "", "fake: unknown command %s\n" % " ".join(argv)


def world_values(world):
    """The parts of a fake world a round trip must restore (for selftest)."""
    w = copy.deepcopy(world)
    for u in w["units"].values():
        u.pop("_unmasked_file", None)
    return w


if __name__ == "__main__":
    o = Opsec()
    for c in o.run_audit():
        print("%-5s %-14s %s" % (c["verdict"], c["title"], c["summary"]))
    print("leaks:", leaks(o.checks))
