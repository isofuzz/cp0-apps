#!/usr/bin/env python3
"""UI-free web server check: fingerprint, TLS, known weak spots, open services.

Runs four standard tools against ONE web address the user picked and owns, then
turns their output into a ranked, plain-language findings list and an A-F grade:

  whatweb   what software the site says it runs (one gentle request, -a 1)
  sslscan   how its HTTPS is set up (protocols, ciphers, certificate)
  nikto     known weak spots in the web server
  nmap -sV  which common services answer on the host, and what they are

No drawing, no cp0 GUI. main.py (screens) and cli.py (JSON CLI) import this.
Tools are never imported. They run from PATH, or inside the Kali container via
`gh0st kali -- <tool>` when that is what the device has. A missing tool does not
crash: the step is marked "did not run" and the grade says it is incomplete.

FAKE / CP0_REAL gate (same pattern as apps/scan):
  * On the device (not headless, or CP0_REAL=1) the real tools run, but only
    from run_scan(), which main.py calls after the on-screen confirm.
  * Headless with no CP0_REAL (a computer, cp0-preview, selftest) serves sample
    tool output for a made-up host, so every screen renders with no tools and no
    network. Nothing is ever sent. Force the sample with CP0_FAKE=1.

Only test a site you own or are allowed to test.
"""
import os
import re
import shutil
import subprocess
import threading
import time

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()

TOOLS = ("whatweb", "sslscan", "nikto", "nmap")
TOOL_BLURB = {
    "whatweb": "what software it runs",
    "sslscan": "how its HTTPS is set up",
    "nikto": "known weak spots",
    "nmap": "which services answer",
}
# seconds per tool; nikto also gets its own -maxtime so it ends by itself.
TIMEOUTS = {"whatweb": 60, "sslscan": 90, "nikto": 240, "nmap": 120}

# Ports nmap checks: the ones that matter for a web host, not a full sweep.
NMAP_PORTS = "21,22,23,25,80,110,139,143,443,445,993,995,3306,3389,5432,6379,8080,8443,11211,27017"


def mode():
    return "sample" if FAKE else "real"


# ---------------------------------------------------------------- target
_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")


def normalize_target(text):
    """'host', 'host:port' or 'http(s)://host[:port][/path]' -> target dict.
    Raises ValueError with a short plain message. The result only ever holds a
    validated hostname and port, so it is safe to pass as argv (no shell)."""
    s = (text or "").strip()
    if not s:
        raise ValueError("type a host or address")
    scheme = "https"
    m = re.match(r"^(https?)://(.*)$", s, re.I)
    if m:
        scheme, s = m.group(1).lower(), m.group(2)
    elif "://" in s:
        raise ValueError("only http:// or https:// addresses")
    s = re.split(r"[/?#]", s, 1)[0]
    if "@" in s:
        raise ValueError("leave out the user@ part")
    host, port = s, None
    if ":" in s:
        host, _, p = s.rpartition(":")
        if not p.isdigit() or not 1 <= int(p) <= 65535:
            raise ValueError("port must be 1 to 65535")
        port = int(p)
    host = host.strip(".").lower()
    if not host or not _HOST_RE.match(host):
        raise ValueError("that is not a valid host name")
    dport = port or (80 if scheme == "http" else 443)
    show = host if port is None else "%s:%d" % (host, port)
    url = "%s://%s/" % (scheme, show)
    return {"host": host, "port": dport, "explicit_port": port, "scheme": scheme,
            "url": url, "show": show}


# ---------------------------------------------------------------- tool runner
def have(tool):
    return shutil.which(tool) is not None or shutil.which("gh0st") is not None


def _tool_cmd(tool, args):
    if shutil.which(tool):
        return [tool] + args
    if shutil.which("gh0st"):
        return ["gh0st", "kali", "--", tool] + args
    return None


def _run(argv, timeout):
    """(rc, stdout, stderr); never raises. rc 127 missing, 124 timed out."""
    if argv is None:
        return 127, "", "tool not found"
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except FileNotFoundError:
        return 127, "", "tool not found"
    except subprocess.TimeoutExpired as e:
        out = e.stdout if isinstance(e.stdout, str) else ""
        return 124, out, "timeout"
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)[:120]


def tool_argv(tool, t):
    """The exact command for one tool against target t (also shown in raw)."""
    if tool == "whatweb":
        return ["whatweb", "--color=never", "--no-errors", "-a", "1", t["url"]]
    if tool == "sslscan":
        return ["sslscan", "--no-colour", "%s:%d" % (t["host"], t["port"])]
    if tool == "nikto":
        return ["nikto", "-h", t["url"], "-nointeractive", "-maxtime", "180s"]
    ports = NMAP_PORTS
    if str(t["port"]) not in ports.split(","):
        ports += ",%d" % t["port"]
    return ["nmap", "-sV", "--version-light", "-Pn", "-p", ports, t["host"]]


# ---------------------------------------------------------------- sample data
def _sample_cert_end(days=20):
    return time.strftime("%b %d %H:%M:%S %Y GMT", time.gmtime(time.time() + days * 86400))


_S_WHATWEB = """\
@URL@ [200 OK] Apache[2.4.29], Bootstrap, Cookies[PHPSESSID], Country[RESERVED][ZZ], HTML5, HTTPServer[Ubuntu Linux][Apache/2.4.29 (Ubuntu)], IP[203.0.113.10], JQuery[1.12.4], PHP[7.2.24], Title[Corner Shop], X-Powered-By[PHP/7.2.24]"""

_S_SSLSCAN = """\
Testing SSL server @HOST@ on port @PORT@ using SNI name @HOST@

  SSL/TLS Protocols:
SSLv2     disabled
SSLv3     disabled
TLSv1.0   enabled
TLSv1.1   disabled
TLSv1.2   enabled
TLSv1.3   enabled

  TLS Fallback SCSV:
Server supports TLS Fallback SCSV

  Heartbleed:
TLSv1.3 not vulnerable to heartbleed
TLSv1.2 not vulnerable to heartbleed
TLSv1.0 not vulnerable to heartbleed

  Supported Server Cipher(s):
Preferred TLSv1.3  128 bits  TLS_AES_128_GCM_SHA256
Accepted  TLSv1.3  256 bits  TLS_AES_256_GCM_SHA384
Preferred TLSv1.2  128 bits  ECDHE-RSA-AES128-GCM-SHA256
Accepted  TLSv1.2  256 bits  ECDHE-RSA-AES256-GCM-SHA384
Accepted  TLSv1.0  256 bits  ECDHE-RSA-AES256-SHA

  SSL Certificate:
Signature Algorithm: sha256WithRSAEncryption
RSA Key Strength:    2048

Subject:  @HOST@
Altnames: DNS:@HOST@
Issuer:   R11

Not valid before: Oct 01 08:12:44 2026 GMT
Not valid after:  @CERTEND@"""

_S_NIKTO = """\
- Nikto v2.5.0
---------------------------------------------------------------------------
+ Target IP:          203.0.113.10
+ Target Hostname:    @HOST@
+ Target Port:        @PORT@
+ Start Time:         2026-12-18 10:02:11 (GMT0)
---------------------------------------------------------------------------
+ Server: Apache/2.4.29 (Ubuntu)
+ /: The X-Content-Type-Options header is not set. This could allow the user agent to render the content of the site in a different fashion to the MIME type.
+ /: The anti-clickjacking X-Frame-Options header is not present.
+ /backup/: Directory indexing found.
+ /phpinfo.php: Output from the phpinfo() function was found.
+ 7962 requests: 0 error(s) and 5 item(s) reported on remote host
+ End Time:           2026-12-18 10:05:40 (GMT0) (209 seconds)
---------------------------------------------------------------------------
+ 1 host(s) tested"""

_S_NMAP = """\
Starting Nmap 7.94 ( https://nmap.org )
Nmap scan report for @HOST@ (203.0.113.10)
Host is up (0.021s latency).

PORT     STATE    SERVICE  VERSION
21/tcp   open     ftp      vsftpd 3.0.3
22/tcp   open     ssh      OpenSSH 7.6p1 Ubuntu
80/tcp   open     http     Apache httpd 2.4.29
443/tcp  open     ssl/http Apache httpd 2.4.29
3306/tcp filtered mysql

Nmap done: 1 IP address (1 host up) scanned in 9.31 seconds"""

_SAMPLES = {"whatweb": _S_WHATWEB, "sslscan": _S_SSLSCAN, "nikto": _S_NIKTO,
            "nmap": _S_NMAP}


def sample_output(tool, t):
    s = _SAMPLES[tool]
    for k, v in (("@URL@", t["url"].rstrip("/")), ("@HOST@", t["host"]),
                 ("@PORT@", str(t["port"])), ("@CERTEND@", _sample_cert_end())):
        s = s.replace(k, v)
    return s


# ---------------------------------------------------------------- parsers
def _split_top(s):
    """Split on commas that are not inside [brackets] (whatweb plugin list)."""
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def parse_whatweb(text):
    """-> {PluginName: [value, ...]} merged over every redirect hop line."""
    plugins = {}
    for line in (text or "").splitlines():
        m = re.match(r"^\S+\s+(?:\[[^\]]*\]\s*)+(.*)$", line.strip())
        if not m:
            continue
        for item in _split_top(m.group(1)):
            name = item.split("[", 1)[0].strip()
            if not name:
                continue
            vals = re.findall(r"\[([^\]]*)\]", item)
            plugins.setdefault(name, []).extend(vals)
    return plugins


_WEAK_CIPHER_RE = re.compile(r"RC4|DES-CBC|3DES|_DES_|NULL|EXPORT|ADH|AECDH|anon|RC2", re.I)


def parse_sslscan(text):
    """-> {protocols:{name:bool}, heartbleed:bool, weak_ciphers:[...],
    sig_alg, days_left, self_signed} or {} when sslscan found no TLS."""
    protos, weak, hb = {}, [], False
    sig = subj = issuer = None
    days = None
    for line in (text or "").splitlines():
        s = line.strip()
        m = re.match(r"^(SSLv2|SSLv3|TLSv1\.[0-3])\s+(enabled|disabled)", s)
        if m:
            protos[m.group(1)] = m.group(2) == "enabled"
            continue
        if re.search(r"vulnerable to heartbleed", s) and "not vulnerable" not in s:
            hb = True
        m = re.match(r"^(?:Accepted|Preferred)\s+\S+\s+\d+ bits\s+(\S+)", s)
        if m and _WEAK_CIPHER_RE.search(m.group(1)) and m.group(1) not in weak:
            weak.append(m.group(1))
        if s.startswith("Signature Algorithm:"):
            sig = s.split(":", 1)[1].strip().lower()
        elif s.startswith("Subject:"):
            subj = s.split(":", 1)[1].strip()
        elif s.startswith("Issuer:"):
            issuer = s.split(":", 1)[1].strip()
        elif s.startswith("Not valid after:"):
            raw = re.sub(r"\s+", " ", s.split(":", 1)[1].strip())
            try:
                end = time.mktime(time.strptime(raw, "%b %d %H:%M:%S %Y GMT")) - time.timezone
                days = int((end - time.time()) // 86400)
            except ValueError:
                pass
    if not protos:
        return {}
    return {"protocols": protos, "heartbleed": hb, "weak_ciphers": weak,
            "sig_alg": sig, "days_left": days,
            "self_signed": bool(subj and issuer and subj == issuer)}


_NIKTO_META = ("Target IP", "Target Hostname", "Target Port", "Start Time",
               "End Time", "SSL Info", "Server:", "Multiple IPs", "Platform",
               "No CGI Directories", "Scan terminated", "Nikto v", "Retrieved",
               "Cipher", "Subject", "Ciphers", "Issuer")


def parse_nikto(text):
    """-> list of finding sentences (nikto's '+ ' lines, minus the bookkeeping)."""
    out = []
    for line in (text or "").splitlines():
        if not line.startswith("+ "):
            continue
        body = line[2:].strip()
        if not body or body.startswith(_NIKTO_META):
            continue
        if re.match(r"^\d+ (requests|host)", body):
            continue
        out.append(body)
    return out


def parse_nmap(text):
    """-> [{port, service, version}] for OPEN tcp ports only."""
    out = []
    for line in (text or "").splitlines():
        m = re.match(r"^(\d+)/tcp\s+open\s+(\S+)\s*(.*)$", line.strip())
        if m:
            out.append({"port": int(m.group(1)), "service": m.group(2),
                        "version": m.group(3).strip()})
    return out


# ---------------------------------------------------------------- assessor
HIGH, MED, LOW = "high", "med", "low"
_WEIGHT = {HIGH: 25, MED: 5, LOW: 2}
_ORDER = {HIGH: 0, MED: 1, LOW: 2}
_SRC_ORDER = {"sslscan": 0, "whatweb": 1, "nmap": 2, "nikto": 3}
_LOW_CAP = 12                       # minor notes can cost at most this much

# port -> (sev, title, detail, fix) for services that should not face the web.
_PORT_RULES = {
    23: (HIGH, "telnet is open",
         "Telnet is a remote login that sends the password in plain text. "
         "Anyone on the path can read it.",
         "Turn it off and use SSH instead."),
    21: (MED, "ftp is open",
         "FTP sends logins and files unencrypted, and old FTP servers get "
         "attacked a lot.",
         "Switch to SFTP, or close the port if nothing needs it."),
    3306: (MED, "mysql reachable",
           "A database port answers from the internet. Databases should only "
           "talk to the app that uses them.",
           "Bind it to localhost or block the port in the firewall."),
    5432: (MED, "postgres reachable",
           "A database port answers from the internet. Databases should only "
           "talk to the app that uses them.",
           "Bind it to localhost or block the port in the firewall."),
    6379: (HIGH, "redis reachable",
           "Redis often runs with no password. Reachable from outside, it "
           "lets anyone read and change its data.",
           "Bind it to localhost and set a password."),
    27017: (MED, "mongodb reachable",
            "A database port answers from the internet.",
            "Bind it to localhost or block the port in the firewall."),
    11211: (MED, "memcached reachable",
            "Memcached has no login and is abused to attack others.",
            "Bind it to localhost or block the port."),
    3389: (MED, "remote desktop open",
           "RDP is attacked all day long on public addresses.",
           "Put it behind a VPN and use a strong password."),
    445: (MED, "file sharing open",
          "SMB file sharing is open to the internet.",
          "Block the port at the firewall. It should never be public."),
    139: (MED, "old file sharing open",
          "Legacy Windows file sharing is reachable.",
          "Block the port at the firewall."),
}

_NIKTO_RISKY = re.compile(
    r"vulnerab|outdated|OSVDB|CVE-|directory index|\.git\b|\.env|phpinfo|backup|"
    r"admin|password|shell|default file|remote code|XSS|traversal|sensitive|"
    r"credentials|\.sql|\.bak", re.I)
_NIKTO_COVERED = re.compile(r"x-frame-options|anti-clickjacking|strict-transport|hsts", re.I)


def _f(sev, title, src, detail, fix):
    return {"sev": sev, "title": title, "src": src, "detail": detail, "fix": fix}


def _short(s, n):
    return s if len(s) <= n else s[:n - 2].rstrip() + ".."


def _banner_versions(web):
    """Server banner strings that carry a version number (Apache/2.4.29 ...)."""
    out = []
    for key in ("HTTPServer", "Apache", "nginx", "Microsoft-IIS", "X-Powered-By", "PHP"):
        for v in web.get(key, []):
            if re.search(r"\d+\.\d+", v):
                out.append((key, v))
    return out


def assess(result):
    """result from run_scan() -> report {grade, score, summary, findings, ...}.
    Pure rules over tool text. Never touches the network."""
    t = result["target"]
    raw = result.get("raw", {})
    ran = result.get("ran", {})
    findings, seen = [], set()

    def add(f):
        k = (f["sev"], f["title"])
        if k not in seen:
            seen.add(k)
            findings.append(f)

    # --- whatweb: fingerprint and headers
    if ran.get("whatweb"):
        web = parse_whatweb(raw.get("whatweb"))
        ver = _banner_versions(web)
        server = [v for k, v in ver if k in ("HTTPServer", "Apache", "nginx", "Microsoft-IIS")]
        if server:
            add(_f(MED, "server reveals version", "whatweb",
                   "The site announces %s. Attackers match that exact version "
                   "against lists of known bugs." % server[0],
                   "Hide the version (Apache: ServerTokens Prod. nginx: "
                   "server_tokens off) and keep the server updated."))
        powered = [v for k, v in ver if k in ("X-Powered-By", "PHP")]
        if powered:
            add(_f(LOW, "language version shown", "whatweb",
                   "The site announces %s in its headers." % powered[0],
                   "Turn the header off (PHP: expose_php = Off) and update "
                   "the runtime."))
        if t["scheme"] == "https" and web and "Strict-Transport-Security" not in web:
            add(_f(MED, "missing HSTS", "whatweb",
                   "The site does not send a Strict-Transport-Security header, "
                   "so a browser can still be tricked onto plain http the "
                   "first time it visits.",
                   "Send 'Strict-Transport-Security: max-age=31536000' once "
                   "you are sure https works everywhere."))
        if web and "X-Frame-Options" not in web:
            add(_f(LOW, "no clickjacking guard", "whatweb",
                   "No X-Frame-Options header, so another site can embed your "
                   "pages in a frame and trick visitors into clicking.",
                   "Send 'X-Frame-Options: SAMEORIGIN' or a CSP "
                   "frame-ancestors rule."))

    # --- sslscan: protocols, ciphers, certificate
    if ran.get("sslscan"):
        tls = parse_sslscan(raw.get("sslscan"))
        if not tls:
            add(_f(MED, "no working HTTPS found", "sslscan",
                   "sslscan could not set up a TLS connection to %s:%d."
                   % (t["host"], t["port"]),
                   "If the site should offer HTTPS, install a certificate "
                   "(Let's Encrypt is free). If you gave the wrong port, "
                   "scan again."))
        else:
            p = tls["protocols"]
            for name in ("SSLv2", "SSLv3"):
                if p.get(name):
                    add(_f(HIGH, "%s still enabled" % name, "sslscan",
                           "%s is broken and can be cracked. Browsers refuse "
                           "it, so only attackers and ancient clients use it."
                           % name,
                           "Disable %s in the server's TLS settings." % name))
            for name, label in (("TLSv1.0", "TLS 1.0"), ("TLSv1.1", "TLS 1.1")):
                if p.get(name):
                    add(_f(MED, "%s still enabled" % label, "sslscan",
                           "%s is retired. Every current browser speaks TLS "
                           "1.2 or newer, so keeping it only helps downgrade "
                           "attacks." % label,
                           "Allow TLS 1.2 and 1.3 only."))
            if p and not p.get("TLSv1.3") and not p.get("TLSv1.2"):
                add(_f(HIGH, "no modern TLS", "sslscan",
                       "The server offers neither TLS 1.2 nor 1.3.",
                       "Update the server software and enable TLS 1.2+."))
            if tls["heartbleed"]:
                add(_f(HIGH, "heartbleed vulnerable", "sslscan",
                       "The server leaks memory to anyone who asks, including "
                       "keys and passwords.",
                       "Update OpenSSL now, then replace the certificate and "
                       "change passwords."))
            if tls["weak_ciphers"]:
                add(_f(MED, "weak ciphers accepted", "sslscan",
                       "The server accepts old ciphers (%s)."
                       % ", ".join(tls["weak_ciphers"][:3]),
                       "Remove RC4, DES, 3DES, NULL and EXPORT from the "
                       "cipher list."))
            d = tls["days_left"]
            if d is not None and d < 0:
                add(_f(HIGH, "certificate expired", "sslscan",
                       "The certificate ran out %d days ago. Browsers show a "
                       "full-page warning." % -d,
                       "Renew it now and check the auto-renew job."))
            elif d is not None and d < 30:
                add(_f(MED, "certificate expires soon", "sslscan",
                       "The certificate runs out in %d days." % d,
                       "Renew it, and check why auto-renew has not."))
            if tls["self_signed"]:
                add(_f(MED, "self-signed certificate", "sslscan",
                       "The certificate vouches for itself, so browsers warn "
                       "visitors and cannot tell it from a fake.",
                       "Use a real certificate. Let's Encrypt is free."))
            if tls["sig_alg"] and ("sha1" in tls["sig_alg"] or "md5" in tls["sig_alg"]):
                add(_f(MED, "old certificate signature", "sslscan",
                       "The certificate is signed with %s, which is weak."
                       % tls["sig_alg"],
                       "Reissue it with a SHA-256 signature."))

    # --- nmap: services that should not face the internet
    if ran.get("nmap"):
        for p in parse_nmap(raw.get("nmap")):
            r = _PORT_RULES.get(p["port"])
            if r:
                add(_f(r[0], "%s (%d)" % (r[1], p["port"]), "nmap", r[2], r[3]))

    # --- nikto: web issues in its own words
    if ran.get("nikto"):
        notes = [n for n in parse_nikto(raw.get("nikto")) if not _NIKTO_COVERED.search(n)]
        for n in notes[:8]:
            sev = MED if _NIKTO_RISKY.search(n) else LOW
            add(_f(sev, "nikto: " + _short(re.sub(r"^/[^ ]*: ", "", n), 18),
                   "nikto", n,
                   "Open the path it names in a browser. If it should not be "
                   "public, remove it or block it in the server config."))
        if len(notes) > 8:
            add(_f(LOW, "nikto: %d more notes" % (len(notes) - 8), "nikto",
                   "nikto reported %d more lines. The raw page (v) lists them "
                   "all." % (len(notes) - 8),
                   "Read them in the raw output."))

    missing = [x for x in TOOLS if not ran.get(x)]
    low_cost = 0
    score = 100
    for f in findings:
        if f["sev"] == LOW:
            low_cost = min(_LOW_CAP, low_cost + _WEIGHT[LOW])
        else:
            score -= _WEIGHT[f["sev"]]
    score = max(0, score - low_cost)
    findings.sort(key=lambda f: (_ORDER[f["sev"]], _SRC_ORDER.get(f["src"], 9), f["title"]))
    nhigh = sum(1 for f in findings if f["sev"] == HIGH)
    nmed = sum(1 for f in findings if f["sev"] == MED)
    nlow = len(findings) - nhigh - nmed

    bits = []
    if nhigh:
        bits.append("%d fix now" % nhigh)
    if nmed:
        bits.append("%d check" % nmed)
    if nlow:
        bits.append("%d minor" % nlow)
    summary = " · ".join(bits) if bits else "nothing risky stood out"
    if missing:
        summary += " (%s did not run)" % ", ".join(missing)
    grade = _grade(score)
    if missing and len(missing) == len(TOOLS):
        grade = "?"
    return {"grade": grade, "score": score, "summary": summary,
            "findings": findings, "nhigh": nhigh, "nmed": nmed,
            "missing": missing, "target": t["show"]}


def _grade(score):
    return ("A" if score >= 90 else "B" if score >= 80 else
            "C" if score >= 70 else "D" if score >= 55 else "F")


def sev_mark(sev):
    return {HIGH: "!! ", MED: "!  ", LOW: "·  "}.get(sev, "   ")


# ---------------------------------------------------------------- the run
def run_scan(t, progress=None, raw=None, cancel=None):
    """Run the four tools against target t. ONLY called after the on-screen
    confirm. Headless/sample mode returns canned output and runs nothing.
    progress(done, total, tool) is called before each step; cancel is an Event.
    Returns {target, mode, raw:{tool:text}, ran:{tool:bool}}."""
    out = {"target": t, "mode": mode(), "raw": {}, "ran": {}}
    for i, tool in enumerate(TOOLS):
        if cancel is not None and cancel.is_set():
            break
        if progress:
            progress(i, len(TOOLS), tool)
        argv = tool_argv(tool, t)
        if FAKE:
            time.sleep(0.35)
            text, ok = sample_output(tool, t), True
        else:
            rc, so, se = _run(_tool_cmd(tool, argv[1:]), TIMEOUTS[tool])
            text = so
            # timeouts still return partial output worth reading
            ok = rc != 127 and (rc in (0, 124) or bool(so.strip()))
            if not ok and se:
                text = "(%s)" % se.strip()[:100]
        out["raw"][tool] = text
        out["ran"][tool] = ok
        if raw is not None:
            raw.append("$ " + " ".join(argv))
            raw.append(text.strip() or "(no output)")
            raw.append("")
    if progress:
        progress(len(TOOLS), len(TOOLS), "")
    return out


def new_cancel():
    return threading.Event()
