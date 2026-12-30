#!/usr/bin/env python3
"""UI-free web server check: fingerprint, TLS, known weak spots, open services.

Runs four standard tools against ONE web address the user picked and owns, then
turns their output into a ranked, plain-language findings list and an A-F grade:

  whatweb   what software the site says it runs (one gentle request, -a 1)
  sslscan   how its HTTPS is set up (protocols, ciphers, certificate)
  nikto     known weak spots in the web server
  nmap -sV  which common services answer on the host, and what they are

Three more tools sit apart from those four (EXTRA_TOOLS). cli.py runs them
through its known, crawl and xss commands; the screen app never does:

  nuclei    known issues, from its templates (missing headers, default logins)
  katana    the links a page leads to (a crawl)
  dalfox    cross-site scripting in the parameters of one URL
  httpx     what answers at the address (status code, title, server, CDN)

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
import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections import Counter
from urllib.parse import urlsplit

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

# The extra tools (nuclei, katana, dalfox), user binaries in ~/.local/bin. Kept
# apart from TOOLS on purpose: run_scan() and the screen app still run exactly
# the four tools above. CHECKS (the screen's list) and cli.py run these, behind
# the confirm screen or --yes.
EXTRA_TOOLS = ("nuclei", "katana", "dalfox", "httpx", "gobuster")
# seconds each. These tools end by themselves (nuclei about 40 s for quick and
# 3-4 min for full, httpx under 20 s), so the numbers only cap a hang. The
# nuclei set `all` takes far longer and has its own timeouts (NUCLEI_TIMEOUTS).
EXTRA_TIMEOUTS = {"katana": 90, "dalfox": 150, "httpx": 90, "gobuster": 900}
HIDDEN_WORDS = "/usr/share/wordlists/dirb/common.txt"    # about 4600 common names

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


def normalize_url(text):
    """normalize_target that keeps the path and query, as xss tests a whole
    URL. -> target dict whose "url" is that URL (the # fragment is dropped:
    a browser never sends it). Raises ValueError like normalize_target."""
    s = (text or "").strip()
    if re.search(r"\s", s):
        raise ValueError("the address has a space in it")
    t = normalize_target(s)
    path = re.match(r"^(?:https?://)?[^/?#]*(.*)$", s, re.I).group(1)
    t["url"] = t["url"][:-1] + path.split("#", 1)[0]
    return t


def _xss_param(param):
    """A parameter name as dalfox's --p takes it: None, or a plain name with no
    spaces that does not start with a dash."""
    if not param:
        return None
    if not isinstance(param, str) or not re.fullmatch(r"[^\s\-][^\s]{0,63}", param):
        raise ValueError("--param must be a plain parameter name, like q")
    return param


# ---------------------------------------------------------------- tool runner
def _exe(tool):
    """How to run `tool`: its name when PATH has it, its full path when only
    ~/.local/bin has it (the launcher's PATH leaves that folder out), else None."""
    if shutil.which(tool):
        return tool
    p = os.path.join(os.path.expanduser("~/.local/bin"), tool)
    if os.path.isfile(p) and os.access(p, os.X_OK):
        return p
    return None


def have(tool):
    return _exe(tool) is not None or shutil.which("gh0st") is not None


def _tool_cmd(tool, args):
    exe = _exe(tool)
    if exe:
        return [exe] + args
    if shutil.which("gh0st"):
        return ["gh0st", "kali", "--", tool] + args
    return None


_RUNNING = set()


def _run(argv, timeout, cancel=None):
    """(rc, stdout, stderr); never raises. rc 127 missing, 124 timed out, 130
    cancelled (the `cancel` Event was set). Output up to then is kept."""
    if argv is None:
        return 127, "", "tool not found"
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, errors="replace")
    except FileNotFoundError:
        return 127, "", "tool not found"
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)[:120]
    _RUNNING.add(p)
    end = time.monotonic() + timeout
    try:
        while True:
            try:
                so, se = p.communicate(timeout=0.3)
                return p.returncode, so, se
            except subprocess.TimeoutExpired:
                cancelled = cancel is not None and cancel.is_set()
                if cancelled or time.monotonic() > end:
                    p.kill()
                    so, _ = p.communicate()
                    return (130, so, "cancelled") if cancelled else (124, so, "timeout")
    finally:
        if p.poll() is None:
            p.kill()
        _RUNNING.discard(p)


def stop_all():
    """Kill any tool still running, so nothing outlives the app."""
    for p in list(_RUNNING):
        try:
            p.kill()
        except OSError:
            pass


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


# ---------------------------------------------------------------- extra tool commands
# The commands of the extra tools, built as argv lists (never a shell).
# What known's --set runs: quick and full name their templates and leave out
# the intrusive tags; all is the whole installed tree, web checks only, and
# leaves out only dos.
NUCLEI_SETS = ("quick", "full", "all")
NUCLEI_TEMPLATES = {
    "quick": ("http/misconfiguration/http-missing-security-headers.yaml",
              "http/default-logins"),
    "full": ("http/misconfiguration/http-missing-security-headers.yaml",
             "http/default-logins", "http/exposures", "http/misconfiguration"),
}
NUCLEI_ETAGS = "intrusive,brute-force,dos,fuzz"        # tags quick and full never run
NUCLEI_ETAGS_ALL = "dos"                             # the one tag all never runs
# seconds nuclei may take: quick ends by itself in about 40 s and full in 3-4
# minutes; all is a long job (20 minutes and more on the device)
NUCLEI_TIMEOUTS = {"quick": 480, "full": 480, "all": 5400}
KATANA_SKIP = "png,gif,css,ico,jpg,jpeg,svg,woff,woff2,mp4,webp"   # files, not pages


def nuclei_argv(t, s="quick"):
    """The exact nuclei command for target t and template set s (quick, full
    or all). -ni is always there: it keeps nuclei off its makers' callback
    servers, which would otherwise learn the host names it is asked about."""
    if s not in NUCLEI_SETS:
        raise ValueError("--set must be quick, full or all")
    argv = ["nuclei", "-u", t["url"], "-ni", "-nc", "-silent", "-jsonl", "-ot", "-or",
            "-c", "5", "-rl", "20", "-timeout", "10"]
    if s == "all":
        return argv + ["-pt", "http", "-etags", NUCLEI_ETAGS_ALL]
    return argv + ["-t", ",".join(NUCLEI_TEMPLATES[s]), "-etags", NUCLEI_ETAGS]


def katana_argv(t, depth):
    """The exact katana command: crawl target t to a depth of 1 to 3."""
    return ["katana", "-u", t["url"], "-d", str(depth), "-c", "3", "-rl", "10",
            "-silent", "-nc", "-ef", KATANA_SKIP]


def dalfox_argv(url, param=None):
    """The exact dalfox command: scan one URL, all its parameters or just param."""
    argv = ["dalfox", "scan", "--no-color", "-S", "-f", "json", "--workers", "5",
            "-r", "20", "--timeout", "8", "--scan-timeout", "60", "--skip-mining",
            "--limit", "10"]
    if param:
        argv += ["--p", param]
    return argv + [url]


def httpx_argv(t):
    """The exact httpx command: one request to target t, answered in JSON."""
    return ["httpx", "-u", t["url"], "-sc", "-title", "-server", "-td", "-cdn", "-json",
            "-silent", "-nc", "-t", "5", "-rl", "10"]


def gobuster_argv(t):
    """The exact gobuster command: ask target t for each name in HIDDEN_WORDS,
    at most 25 a second. -k: a home server's own certificate is fine."""
    return ["gobuster", "dir", "-u", t["url"], "-w", HIDDEN_WORDS, "-t", "5", "--delay", "200ms",
            "-q", "-z", "-k", "--no-color", "--no-error"]


def _check_templates(path=None):
    """nuclei needs its templates in ~/nuclei-templates before it can run.
    Raises ValueError when that directory is missing."""
    if not os.path.isdir(path or os.path.expanduser("~/nuclei-templates")):
        raise ValueError("the nuclei templates are not installed (~/nuclei-templates "
                         "is missing). `nuclei -ut` downloads them.")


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

# One nuclei -jsonl line and one httpx -json line from real runs, for the
# made-up site the other samples describe. The katana and dalfox samples are
# those tools' whole output for it.
_S_HTTPX = json.dumps({
    "timestamp": "2026-12-29T23:45:11.288965382-08:00", "port": "@PORT@", "url": "@ORIGIN@",
    "input": "@ORIGIN@", "title": "cp0 lab", "scheme": "@SCHEME@",
    "webserver": "BaseHTTP/0.6 Python/3.13.5", "content_type": "text/html", "method": "GET",
    "host": "@HOST@", "host_ip": "203.0.113.10", "path": "/", "time": "485.339076ms",
    "a": ["203.0.113.10"], "tech": ["Python:3.13.5"], "words": 9, "lines": 4,
    "status_code": 200, "content_length": 231, "failed": False,
    "knowledgebase": {"pHash": 0},
}) + "\n"

_S_NUCLEI = json.dumps({
    "template": "http/misconfiguration/http-missing-security-headers.yaml",
    "template-url": "https://cloud.projectdiscovery.io/public/http-missing-security-headers",
    "template-id": "http-missing-security-headers",
    "info": {"name": "HTTP Missing Security Headers",
              "tags": ["misconfig", "headers", "generic", "vuln"], "severity": "info",
              "classification": {"cve-id": None, "cwe-id": ["cwe-693"]}},
    "matcher-name": "x-content-type-options", "type": "http", "host": "@HOST@",
    "port": "@PORT@", "scheme": "@SCHEME@", "url": "@ORIGIN@",
    "matched-at": "@ORIGIN@", "ip": "203.0.113.10",
    "timestamp": "2026-12-29T23:37:29.833135711-08:00",
    "curl-command": "curl -X 'GET' -d '' -H 'Accept: */*' -H 'Accept-Language: en' "
                    "-H 'User-Agent: Moz111a/5.0 (1Pad; CPU 0S 17_2 like Mac OS X) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 "
                    "Safari/604.1' '@ORIGIN@'",
    "matcher-status": True,
}) + "\n"

_S_KATANA = """\
@ORIGIN@
@ORIGIN@/search?q=a
@ORIGIN@/page2.html"""

# A raw string: the filter list holds an escaped quote and an escaped
# backslash, and the JSON must see both as they are.
_S_DALFOX = r"""
{
  "findings": [
    {
      "confidence": "high",
      "confidence_reason": "payload reached an executable position in the parsed response",
      "cwe": "CWE-79",
      "data": "@ORIGIN@/search?q=%3Csvg%20onload%3Dalert%281%29%20class%3Ddlx92c15fcc%3E",
      "detection_method": "reflection",
      "evidence": "DOM verification successful for param q (DOM marker)",
      "filter": {
        "allowed": [
          "\"",
          "$",
          "'",
          "(",
          ")",
          "+",
          ",",
          "-",
          ".",
          "/",
          ":",
          ";",
          "<",
          "=",
          ">",
          "[",
          "\\",
          "]",
          "`",
          "{",
          "|",
          "}"
        ],
        "blocked": []
      },
      "inject_type": "inHTML",
      "location": "Query",
      "message_id": 606,
      "message_str": "Triggered XSS Payload (DOM marker): q=<svg onload=alert(1) class=dlx92c15fcc>",
      "method": "GET",
      "param": "q",
      "payload": "<svg onload=alert(1) class=dlx92c15fcc>",
      "severity": "High",
      "type": "V",
      "type_description": "Vulnerable - dalfox asserts this input is exploitable; act on it"
    }
  ],
  "meta": {
    "credentials": false,
    "custom_headers": [],
    "dalfox_version": "3.4.0",
    "dedup_mode": "exact",
    "failed_requests": 0,
    "findings_count": 1,
    "incomplete": false,
    "scan_duration_ms": 986,
    "target_summary": [
      {
        "findings_count": 1,
        "method": "GET",
        "status": "findings",
        "target": "@ORIGIN@/search?q=cp0lab"
      }
    ],
    "targets": [
      "@ORIGIN@/search?q=cp0lab"
    ],
    "targets_deduplicated": 0,
    "total_requests": 13
  }
}"""

_S_GOBUSTER = """\
/admin                (Status: 301) [Size: 169] [--> @ORIGIN@/admin/]
/backup               (Status: 403) [Size: 153]
/index.html           (Status: 200) [Size: 231]
/robots.txt           (Status: 200) [Size: 42]"""

_SAMPLES = {"gobuster": _S_GOBUSTER, "whatweb": _S_WHATWEB, "sslscan": _S_SSLSCAN, "nikto": _S_NIKTO,
            "nmap": _S_NMAP, "nuclei": _S_NUCLEI, "katana": _S_KATANA, "dalfox": _S_DALFOX,
            "httpx": _S_HTTPX}


def sample_output(tool, t):
    s = _SAMPLES[tool]
    for k, v in (("@URL@", t["url"].rstrip("/")), ("@HOST@", t["host"]),
                 ("@PORT@", str(t["port"])), ("@CERTEND@", _sample_cert_end()),
                 ("@SCHEME@", t["scheme"]), ("@ORIGIN@", "%s://%s" % (t["scheme"], t["show"]))):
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
            rc, so, se = _run(_tool_cmd(tool, argv[1:]), TIMEOUTS[tool], cancel)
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


# ---------------------------------------------------------------- extra tool runs
# What nuclei, katana and dalfox print, as plain dicts, and the three runs over
# them. Like run_scan(), a run serves the sample in sample mode and runs
# nothing. Only cli.py calls them, after its --yes gate.
_NUCLEI_SEV = {"critical": HIGH, "high": HIGH, "medium": MED}    # everything else is low
_DALFOX_SEV = {"V": HIGH, "R": MED}                              # A, I and the rest are low
_XSS_FIX = ("Escape the value as HTML before the page prints it (template "
            "auto-escaping does this), and allow only expected characters in "
            "%s. A Content-Security-Policy limits any hole that is left.")
_DALFOX_KEYS = ("type", "type_description", "severity", "param", "location",
                "inject_type", "payload", "evidence", "data")


def _strs(v):
    """A tool field that may be a string, a list or missing -> list of strings."""
    if not v:
        return []
    return [str(x) for x in (v if isinstance(v, list) else [v])]


def _json_lines(text):
    """The JSON objects in a tool's output, one per line. Anything else (its
    progress, errors, broken lines) is passed over."""
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            yield d


def _nuclei_finding(d):
    """One nuclei JSON line -> a finding in the app's shape (sev, title, detail,
    fix) that also keeps what nuclei said: id, severity as it reports it, tags,
    matched_at, matcher and reference (info.reference, then cve and cwe ids)."""
    info = d.get("info") or {}
    cls = info.get("classification") or {}
    tid = str(d.get("template-id") or "")
    name = str(info.get("name") or tid or "finding")
    matcher = str(d.get("matcher-name") or "")
    raw = str(info.get("severity") or "unknown").lower()
    at = str(d.get("matched-at") or d.get("url") or d.get("host") or "")
    refs = _strs(info.get("reference")) + _strs(cls.get("cve-id")) + _strs(cls.get("cwe-id"))
    fix = ("See " + ", ".join(refs) + " for the fix.") if refs else \
        "Look up the template %s in the nuclei templates for the fix." % tid
    return {"sev": _NUCLEI_SEV.get(raw, LOW), "src": "nuclei",
            "title": "nuclei: " + name + (" (%s)" % matcher if matcher else ""),
            "detail": "%s matched %s%s. nuclei rates it %s."
                      % (name, matcher or "its pattern", " at " + at if at else "", raw),
            "fix": fix, "id": tid, "severity": raw, "tags": _strs(info.get("tags")),
            "matched_at": at, "matcher": matcher, "reference": refs}


def parse_nuclei(text):
    """nuclei -jsonl output -> ranked findings, one per issue (the same
    template, matcher and place counts once). Lines that are not JSON objects,
    its progress and errors, are skipped."""
    out, seen = [], set()
    for d in _json_lines(text):
        f = _nuclei_finding(d)
        key = (f["id"], f["matcher"], f["matched_at"])
        if key not in seen:
            seen.add(key)
            out.append(f)
    out.sort(key=lambda f: (_ORDER[f["sev"]], f["title"]))
    return out


def parse_katana(text, cap=300):
    """katana's URL lines -> {urls, total, with_query, top_paths}. urls is
    every address it found, unique and sorted, keeping at most cap. total and
    with_query count all of them. top_paths is the ten most common first path
    segments as {segment: count}, with "/" for the site's root."""
    urls = sorted({l.strip() for l in (text or "").splitlines()
                   if re.match(r"^https?://\S+$", l.strip())})
    segs, nq = Counter(), 0
    for u in urls:
        p = urlsplit(u)
        nq += bool(p.query)
        segs[p.path.lstrip("/").split("/", 1)[0] or "/"] += 1
    return {"urls": urls[:cap], "total": len(urls), "with_query": nq,
            "top_paths": dict(segs.most_common(10))}


def parse_dalfox(text):
    """dalfox -f json report -> {findings, count, requests, scan_ms,
    incomplete}. Each finding keeps what dalfox said about it (type,
    severity, param, location, inject_type, payload, evidence, data) and gets
    the app's sev, title, detail and fix. Raises ValueError when the report
    is not one JSON object with a "findings" list."""
    s = (text or "").strip()
    try:
        rep = json.loads(s[s.find("{"):s.rfind("}") + 1])
    except ValueError:
        rep = None
    if not isinstance(rep, dict) or not isinstance(rep.get("findings"), list):
        raise ValueError("dalfox printed no JSON report (%s)"
                         % (_short(" ".join(s.split()), 60) or "nothing"))
    out = []
    for d in rep.get("findings") or []:
        if not isinstance(d, dict):
            continue
        word = str(d.get("type_description") or "finding").split(" - ")[0].strip().lower()
        param = str(d.get("param") or "")
        f = {k: d.get(k) for k in _DALFOX_KEYS}
        f.update(sev=_DALFOX_SEV.get(str(d.get("type") or ""), LOW), src="dalfox",
                 title="dalfox: %s in %s" % (word, param or "the page"),
                 detail="%s (%s, %s: %s)" % (d.get("evidence") or "", d.get("location") or "",
                                           d.get("inject_type") or "", d.get("payload") or ""),
                 fix=_XSS_FIX % (param or "the input"))
        out.append(f)
    meta = rep.get("meta") or {}
    return {"findings": out, "count": len(out),
            "requests": meta.get("total_requests"),
            "scan_ms": meta.get("scan_duration_ms"),
            "incomplete": bool(meta.get("incomplete"))}


_HTTPX_KEYS = ("url", "status_code", "title", "webserver", "tech", "content_type",
               "content_length", "scheme", "host", "host_ip", "failed")


def parse_httpx(text):
    """httpx -json output -> {url, status_code, title, webserver, tech,
    content_type, content_length, scheme, host, host_ip, failed}, plus cdn_name
    and cdn_type when httpx recognised a CDN (left out otherwise). The first
    JSON line is the answer. Raises ValueError when there is none: the
    target did not answer."""
    for d in _json_lines(text):
        out = {k: d.get(k) for k in _HTTPX_KEYS}
        out["tech"] = _strs(d.get("tech"))
        for k in ("cdn_name", "cdn_type"):      # httpx writes these as cdn-name
            v = d.get(k, d.get(k.replace("_", "-")))
            if v:
                out[k] = v
        return out
    raise ValueError("the target did not answer")


def _run_extra(tool, argv, t, timeout=None, raw=None, cancel=None):
    """One extra tool against target t -> (output, rc, stderr); timeout is
    the tool's own unless given. Sample mode returns the sample and runs
    nothing. A tool that is missing raises ValueError; anything else is for
    the caller to judge."""
    if FAKE:
        time.sleep(0.35)
        so = sample_output(tool, t)
        if raw is not None:
            raw += ["$ " + " ".join(argv), so.strip()]
        return so, 0, ""
    rc, so, se = _run(_tool_cmd(tool, argv[1:]), timeout or EXTRA_TIMEOUTS[tool], cancel)
    if raw is not None:
        raw += ["$ " + " ".join(argv), so.strip() or se.strip() or "(no output)"]
    if rc == 127:
        raise ValueError("%s is not installed" % tool)
    return so, rc, se


def _failed(tool, rc, err, out="", timeout=None):
    """Why an extra tool gave nothing to read: a timeout, its own last words
    (stderr, else stdout) or its exit code."""
    if rc == 124:
        return "%s timed out after %d s with nothing to read" % (
            tool, timeout or EXTRA_TIMEOUTS[tool])
    said = " ".join((err or "").split()) or " ".join((out or "").split())
    return "%s did not run (%s)" % (tool, _short(said, 100) if said else "exit %d" % rc)


def run_known(t, s="quick", raw=None, cancel=None):
    """nuclei against target t with template set s (quick, full or all; all is
    a long job). -> {mode, target, set, findings, count, sev: {high, med,
    low}}, or a ValueError when nuclei is missing, its templates are not
    installed or it reported nothing."""
    argv = nuclei_argv(t, s)
    if not FAKE:
        _check_templates()
    text, rc, err = _run_extra("nuclei", argv, t, NUCLEI_TIMEOUTS[s], raw, cancel)
    findings = parse_nuclei(text)
    if not findings and rc != 0:
        raise ValueError(_failed("nuclei", rc, err, text, NUCLEI_TIMEOUTS[s]))
    return {"mode": mode(), "target": t["show"], "set": s, "findings": findings,
            "partial": rc == 124, "count": len(findings),
            "sev": {k: sum(1 for f in findings if f["sev"] == k) for k in (HIGH, MED, LOW)}}


def run_crawl(t, depth=2, raw=None, cancel=None):
    """katana against target t, following links 1 to 3 pages deep. -> {mode,
    target, depth, urls, total, with_query, top_paths}, or a ValueError when
    the depth is out of range or katana reported nothing."""
    if not isinstance(depth, int) or not 1 <= depth <= 3:
        raise ValueError("--depth must be 1 to 3")
    text, rc, err = _run_extra("katana", katana_argv(t, depth), t, None, raw, cancel)
    res = parse_katana(text)
    if not res["total"] and rc != 0:
        raise ValueError(_failed("katana", rc, err, text))
    res.update(mode=mode(), target=t["show"], depth=depth)
    return res


def run_xss(url, param=None, raw=None, cancel=None):
    """dalfox scan of the parameters in one URL (or only param). The URL needs
    a query string (?q=1) unless param is given. -> {mode, target, param,
    findings, count, requests, scan_ms, incomplete}, or a ValueError for a bad
    URL or param, or when dalfox printed no report."""
    t = normalize_url(url)
    param = _xss_param(param)
    if param is None and not urlsplit(t["url"]).query:
        raise ValueError("the URL has no parameter to test. Give a URL with one "
                         "(like https://host/search?q=1) or pass --param NAME.")
    text, rc, err = _run_extra("dalfox", dalfox_argv(t["url"], param), t, None, raw, cancel)
    try:
        res = parse_dalfox(text)
    except ValueError:
        raise ValueError(_failed("dalfox", rc, err, text)) from None
    res.update(mode=mode(), target=t["url"], param=param or "")
    return res


def run_probe(t, raw=None, cancel=None):
    """httpx against target t: what answers at that address. ONLY after the
    --yes gate. -> parse_httpx's dict plus mode and target. Raises ValueError
    when the target did not answer or httpx could not run."""
    text, rc, err = _run_extra("httpx", httpx_argv(t), t, None, raw, cancel)
    try:
        res = parse_httpx(text)
    except ValueError:
        if rc != 0:
            raise ValueError(_failed("httpx", rc, err, text)) from None
        raise            # httpx ran and heard nothing back
    res.update(mode=mode(), target=t["show"])
    return res


_GOBUSTER_RE = re.compile(r"^(/?\S+)\s+\(Status: (\d+)\)(?:\s+\[Size: (\d+)\])?(?:\s+\[--> (\S+)\])?")


def parse_gobuster(text):
    """gobuster's lines -> [{path, status, size, to}] sorted by path; `to` is
    where a redirect points. Anything else it prints is skipped."""
    out = {}
    for ln in (text or "").splitlines():
        m = _GOBUSTER_RE.match(re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", ln).strip())   # -z still sends erase codes
        if m:
            path = "/" + m.group(1).lstrip("/")
            out[path] = {"path": path, "status": int(m.group(2)),
                         "size": int(m.group(3)) if m.group(3) else None, "to": m.group(4) or ""}
    return [out[k] for k in sorted(out)]


def run_hidden(t, raw=None, cancel=None):
    """gobuster against target t: which common page names exist there. ONLY after
    the confirm or --yes. -> {mode, target, pages, count, partial}, or a
    ValueError when gobuster is missing or could not run."""
    text, rc, err = _run_extra("gobuster", gobuster_argv(t), t, None, raw, cancel)
    pages = parse_gobuster(text)
    if not pages and rc != 0:
        raise ValueError(_failed("gobuster", rc, err, text))
    return {"mode": mode(), "target": t["show"], "pages": pages, "count": len(pages),
            "partial": rc != 0}


def _page_note(p):
    s = p["status"]
    what = ("It opens for anyone." if s == 200 else
            "It sends visitors to %s." % (p["to"] or "another address") if 300 <= s < 400 else
            "It exists but needs a login." if s == 401 else
            "It exists but refuses visitors." if s == 403 else
            "The server failed while answering." if s >= 500 else "The server answered.")
    return ("%s\n\nstatus %d. %s\n\nA page is not a problem by itself. Check that you know this one "
            "and meant it to be reachable." % (p["path"], s, what))


# ---------------------------------------------------------------- the screen's checks
# What main.py offers once a target is typed. Add a check here and it shows up
# there. (id, name, about how long, tool, what it does)
CHECKS = (
    ("scan", "full check", "4-9 min", "4 tools", "Runs whatweb, sslscan, nikto and nmap, "
     "then grades the site. nikto sends thousands of requests."),
    ("probe", "what answers", "20 s", "httpx", "Asks for the page once: status, title, "
     "server software, CDN."),
    ("known", "known issues", "45 s", "nuclei", "Missing security headers and default "
     "logins, which it tries on the site."),
    ("known-full", "known issues, more", "4 min", "nuclei", "Adds exposed files and "
     "misconfigurations. Hundreds of requests."),
    ("crawl", "pages and links", "10 s", "katana", "Follows the site's links two levels "
     "deep and lists the pages."),
    ("hidden", "hidden pages", "4 min", "gobuster", "Asks for 4600 common page names, "
     "25 a second, and lists the ones that exist."),
    ("xss", "script injection", "5-60 s", "dalfox", "Sends test scripts in an address's "
     "?name=value parts to see if the page runs them."),
)
CHECK = {c[0]: c for c in CHECKS}


def run_check(cid, t, raw=None, cancel=None):
    """One of CHECKS except "scan" (that is run_scan) against target t. ONLY
    called after the on-screen confirm. Raises ValueError as the runs do."""
    if cid == "probe":
        return run_probe(t, raw, cancel)
    if cid in ("known", "known-full"):
        return run_known(t, "full" if cid == "known-full" else "quick", raw, cancel)
    if cid == "crawl":
        return run_crawl(t, 2, raw, cancel)
    if cid == "hidden":
        return run_hidden(t, raw, cancel)
    if cid == "xss":
        return run_xss(t["url"], None, raw, cancel)
    raise ValueError("unknown check")


def check_rows(cid, res):
    """A run_check() result as list rows: [{left, right, note, url}]. `note` is
    what enter shows; `url` is set on a crawled page that has parameters."""
    if cid == "probe":
        rows = [("status", res.get("status_code")), ("title", res.get("title")),
                ("server", res.get("webserver")), ("runs", ", ".join(res.get("tech") or [])),
                ("cdn", res.get("cdn_name")), ("address", res.get("host_ip")),
                ("type", res.get("content_type")), ("bytes", res.get("content_length"))]
        return [{"left": k, "right": _short(str(v), 26), "note": "%s: %s" % (k, v), "url": None}
                for k, v in rows if v not in (None, "")]
    if cid == "crawl":
        out = []
        for u in res["urls"]:
            p = urlsplit(u)
            path = (p.path or "/") + ("?" + p.query if p.query else "")
            out.append({"left": _short(path, 34), "right": "", "note": u,
                        "url": u if p.query else None})
        return out
    if cid == "hidden":
        return [{"left": _short(p["path"], 32), "right": str(p["status"]), "note": _page_note(p),
                 "url": None} for p in res["pages"]]

    def head(f):                 # the matcher first: it is what tells nuclei's rows apart
        name = f["title"].split(": ", 1)[-1]
        m = f.get("matcher")
        return _short("%s: %s" % (m, name.replace(" (%s)" % m, "")) if m else name, 36)
    return [{"left": sev_mark(f["sev"]) + head(f), "right": "",
             "note": "%s\n\n%s\n\nWhat to do: %s" % (f["title"], f["detail"], f["fix"]),
             "url": None} for f in res["findings"]]


def check_summary(cid, res):
    """(short count for the title, what an empty list means)."""
    if cid == "probe":
        return "up", "no details came back"
    if cid == "crawl":
        return "%d pages" % res["total"], "no pages found"
    cut = res.get("partial") or res.get("incomplete")
    return ("%d found%s" % (res["count"], ", cut short" if cut else ""),
            "cut short: nothing found so far" if cut else "nothing found by this check")
