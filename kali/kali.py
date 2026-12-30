#!/usr/bin/env python3
"""kali: UI-free catalogue and runner behind the kali launcher app.

A launcher gives each installed command-line tool a plain-language entry and a
one-key shortcut, so you can reach a tool without remembering its flags. Every
entry names what the tool is for and runs it against a target you type. The
tools themselves are the ones already on the device; this only groups them and
explains them.

  categories()   the grouped catalogue (data only, JSON-safe)
  build_argv()   turn a tool entry + one typed argument into an argv list
  run_tool()     run a tool (or return a sample when headless), capture output
  present()      which tool binaries are reachable on this box

Each tool's command is a fixed argv template with "{arg}" slots for one typed
value (dig repeats it once per record type). The typed value fills each slot as
a single argv element and is never passed through
a shell, so a value with spaces or shell characters cannot inject a command.

On the device a tool runs directly if it is on PATH, otherwise inside the Kali
root filesystem as `gh0st kali -- <tool> <args>`. Headless with no CP0_REAL (a
computer, cp0-preview, the selftest) returns a short sample so every screen
renders without running anything. Only use these on your own or authorized
systems.
"""
import importlib.util
import os
import re
import shutil
import subprocess

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()

ETHICS = "Use this only on systems and networks you own or are allowed to test."

# gh0st runs a single command inside the Kali root filesystem as:
#   gh0st kali -- <tool> <args...>
KALI_PREFIX = ["gh0st", "kali", "--"]
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")       # colour codes
USER_BIN = os.path.expanduser("~/.local/bin")


# --------------------------------------------------------------- catalogue
# Each tool: id, name, blurb (one line), explain (a few plain sentences),
# cmd (argv template; "{arg}" is the one typed slot), arg (prompt + prefill)
# or None, sample (stand-in output for headless), ref (True = show the example
# command instead of running it, for tools that need hand-built arguments).
_CATALOG = [
    {
        "cat": "recon",
        "about": "find hosts, open ports, and who owns a name",
        "tools": [
            {
                "id": "nmap", "name": "nmap",
                "blurb": "list a host's open ports and services",
                "explain": (
                    "nmap reports which ports a host has open and what service "
                    "answers on each. You give it one address or a range. It is "
                    "the usual way to inventory your own devices and notice "
                    "something listening that you did not expect."),
                "arg": {"prompt": "host or ip", "prefill": "192.168.1.1"},
                "cmd": ["nmap", "-sV", "--version-light", "{arg}"],
                "sample": ("Nmap scan report for 192.168.1.1\n"
                           "PORT    STATE SERVICE VERSION\n"
                           "22/tcp  open  ssh     OpenSSH 9.6\n"
                           "80/tcp  open  http    nginx 1.26\n"
                           "443/tcp open  https   nginx 1.26\n"
                           "MAC Address: A4:2B:B0:11:22:33 (Netgear)\n"),
            },
            {
                "id": "naabu", "name": "naabu",
                "blurb": "a fast list of a host's open ports",
                "explain": (
                    "naabu checks which ports answer on one host, far faster "
                    "than nmap because it only tries the most common ones (the "
                    "top 100 here). You give it an address or a name. Like "
                    "nmap, it contacts the host directly, so only use it on "
                    "your own devices or hosts you are allowed to test."),
                "arg": {"prompt": "host or ip", "prefill": "192.168.1.1"},
                "cmd": ["naabu", "-host", "{arg}", "-tp", "100", "-no-stdin", "-Pn",
                        "-silent"],
                "sample": "192.168.1.1:22\n192.168.1.1:80\n192.168.1.1:443\n",
            },
            {
                "id": "arp-scan", "name": "arp-scan",
                "blurb": "list every device on this LAN",
                "explain": (
                    "arp-scan asks the local network who is there and lists each "
                    "device by address and hardware vendor. It only works on the "
                    "network you are joined to. Use it to see what is connected "
                    "to your own LAN."),
                "arg": None,
                "cmd": ["arp-scan", "--localnet"],
                "sample": ("192.168.1.1   a4:2b:b0:11:22:33  Netgear\n"
                           "192.168.1.5   7c:df:a1:00:11:22  Espressif\n"
                           "192.168.1.42  b8:27:eb:aa:bb:cc  Raspberry Pi\n"
                           "3 packets received by filter\n"),
            },
            {
                "id": "whois", "name": "whois",
                "blurb": "who registered a domain",
                "explain": (
                    "whois looks up the public registration record for a domain: "
                    "who holds it, when it was created, and the registrar. It is "
                    "a read-only lookup over the internet."),
                "arg": {"prompt": "domain", "prefill": "example.com"},
                "cmd": ["whois", "{arg}"],
                "sample": ("Domain Name: EXAMPLE.COM\n"
                           "Registrar: RESERVED-Internet Assigned Numbers "
                           "Authority\n"
                           "Creation Date: 1995-08-14\n"
                           "Registry Expiry Date: 2026-08-13\n"),
            },
            {
                "id": "dig", "name": "dig",
                "blurb": "look up a name's DNS records",
                "explain": (
                    "dig asks DNS what addresses and records a name points to "
                    "(A, MX, TXT and so on). It is the standard way to check how "
                    "a domain is set up or to confirm a record you changed."),
                "arg": {"prompt": "domain", "prefill": "example.com"},
                # one query per type: most resolvers refuse ANY (RFC 8482)
                "cmd": ["dig", "+noall", "+answer", "{arg}", "A", "{arg}", "AAAA",
                        "{arg}", "MX", "{arg}", "NS", "{arg}", "TXT"],
                "sample": ("example.com.  300   IN A     104.20.23.154\n"
                           "example.com.  300   IN AAAA  2606:4700:10::6814:179a\n"
                           "example.com.  300   IN MX    0 .\n"
                           "example.com.  53042 IN NS    hera.ns.cloudflare.com.\n"
                           "example.com.  300   IN TXT   \"v=spf1 -all\"\n"),
            },
            {
                "id": "subfinder", "name": "subfinder",
                "blurb": "list a domain's subdomains from public sources",
                "explain": (
                    "subfinder gathers the subdomains of a domain (hosts such "
                    "as mail. or dev. under it) from public sources: "
                    "certificate logs, DNS records and search engines. It asks "
                    "those sources, not the domain's own servers, so it sends "
                    "nothing to the target. It takes a public domain only: local "
                    "names stay on this device. Look up domains you own or are "
                    "allowed to assess."),
                "arg": {"prompt": "public domain", "prefill": "example.com"},
                "public_only": True,
                "cmd": ["subfinder", "-d", "{arg}", "-silent", "-nc",
                        "-timeout", "15", "-max-time", "1"],
                "sample": ("dev.example.com\nmail.example.com\nwww.example.com\n"),
            },
            {
                "id": "fping", "name": "fping",
                "blurb": "which addresses in a range are alive",
                "explain": (
                    "fping pings a whole range at once and lists the addresses "
                    "that answer. It is a quick way to see which of your own "
                    "hosts are up before looking at any of them closely."),
                "arg": {"prompt": "range (cidr)", "prefill": "192.168.1.0/24"},
                "cmd": ["fping", "-a", "-g", "{arg}"],
                "sample": "192.168.1.1\n192.168.1.5\n192.168.1.42\n",
            },
        ],
    },
    {
        "cat": "web",
        "about": "read how a web server is set up",
        "tools": [
            {
                "id": "whatweb", "name": "whatweb",
                "blurb": "what software a web site runs",
                "explain": (
                    "whatweb fetches a page and reports the server software, "
                    "frameworks and headers it can identify. One gentle request, "
                    "nothing changed on the site."),
                "arg": {"prompt": "url", "prefill": "https://"},
                "cmd": ["whatweb", "-a", "1", "{arg}"],
                "sample": ("https://example.com [200 OK] nginx[1.26], "
                           "HTTPServer[nginx/1.26], Country[US], HTML5, "
                           "HSTS[max-age=63072000]\n"),
            },
            {
                "id": "httpx", "name": "httpx",
                "blurb": "probe a URL: status code, title, server",
                "explain": (
                    "httpx asks a web address for its page and reports the "
                    "status code, the title and the server software. It is a "
                    "quick way to see whether a site is up and what it runs "
                    "before looking closer. It contacts the host you name, so "
                    "only use it on a site you own or are allowed to test."),
                "arg": {"prompt": "url", "prefill": "https://example.com"},
                "cmd": ["httpx", "-u", "{arg}", "-sc", "-title", "-server", "-nc", "-silent",
                        "-t", "5", "-rl", "10"],
                "sample": "https://example.com [200] [Example Domain] [nginx]\n",
            },
            {
                "id": "sslscan", "name": "sslscan",
                "blurb": "check a site's TLS and certificate",
                "explain": (
                    "sslscan lists the TLS versions and ciphers a server accepts "
                    "and reads its certificate. Use it to confirm your own site "
                    "has old protocols off and a valid, current certificate."),
                "arg": {"prompt": "host", "prefill": "example.com"},
                "cmd": ["sslscan", "{arg}"],
                "sample": ("Protocols:\n  TLSv1.0  disabled\n  TLSv1.2  enabled\n"
                           "  TLSv1.3  enabled\n"
                           "Certificate:\n  Subject: example.com\n"
                           "  Not valid after: 2026-10-01\n"),
            },
            {
                "id": "nikto", "name": "nikto",
                "blurb": "check a web server for known issues",
                "explain": (
                    "nikto requests many well-known paths and reports common "
                    "misconfigurations and outdated components. It sends a lot of "
                    "requests, so run it against your own server."),
                "arg": {"prompt": "host or url", "prefill": "https://"},
                "cmd": ["nikto", "-maxtime", "180s", "-h", "{arg}"],
                "sample": ("+ Server: nginx/1.26\n"
                           "+ /: Server leaks inodes via ETags.\n"
                           "+ The X-Content-Type-Options header is not set.\n"
                           "+ No CGI Directories found.\n"),
            },
            {
                "id": "nuclei", "name": "nuclei",
                "blurb": "check a site for known issues with templates (reference)",
                "explain": (
                    "nuclei tests a web site against thousands of "
                    "community-written checks for known vulnerabilities, "
                    "misconfigurations and exposed panels. A full run sends many "
                    "requests and needs more time and memory than the launcher "
                    "gives one tool, so this entry shows the command instead of "
                    "running it: open the webscan app and pick known issues for a "
                    "small, device-sized set of the templates. For the whole "
                    "set, open the kali shell and run nuclei by hand. Only ever "
                    "point it at a site you own or are authorized to test."),
                "arg": None,
                "cmd": ["cp0-tool", "webscan", "known", "<url>", "--yes"],
                "sample": "",
                "ref": True,
            },
            {
                "id": "katana", "name": "katana",
                "blurb": "list the pages and links of a web site",
                "explain": (
                    "katana follows the links on a web site two levels deep "
                    "and lists every page, link and form it finds, which maps "
                    "the layout of a site. It requests pages as a browser does, "
                    "a few per second. It contacts the host you name, so only "
                    "use it on a site you own or are allowed to test."),
                "arg": {"prompt": "url", "prefill": "https://example.com"},
                "cmd": ["katana", "-u", "{arg}", "-d", "2", "-c", "3", "-rl", "10",
                        "-silent", "-nc"],
                "sample": ("https://example.com/\nhttps://example.com/contact/\n"
                           "https://example.com/docs/\nhttps://example.com/login/\n"),
            },
            {
                "id": "dalfox", "name": "dalfox",
                "blurb": "check a URL's parameters for XSS",
                "explain": (
                    "dalfox tests the parameters of a URL for reflected "
                    "cross-site scripting: it sends harmless marker values and "
                    "checks whether the page echoes them back where script could "
                    "run. This command stops after a minute and skips guessing "
                    "more parameters. It contacts the site you name, so only "
                    "ever test a site you own or are authorized to assess."),
                "arg": {"prompt": "url with a parameter", "prefill": "https://example.com/?q=test"},
                "cmd": ["dalfox", "scan", "--no-color", "-S", "-f", "plain", "--workers", "5",
                        "-r", "20", "--scan-timeout", "60", "--skip-mining", "{arg}"],
                "sample": ("[*] Target: https://example.com/?q=test\n"
                           "[*] Parameter q: reflected in the page\n"
                           "[*] 42 payloads tested, none worked\n"
                           "[*] Scan finished in 3.1 s\n"),
            },
            {
                "id": "gobuster", "name": "gobuster",
                "blurb": "find hidden paths on a web site",
                "explain": (
                    "gobuster asks a server for a list of common directory and "
                    "file names and reports the ones that exist. It maps the "
                    "layout of your own site, including pages not linked anywhere."),
                "arg": {"prompt": "url", "prefill": "https://"},
                "cmd": ["gobuster", "dir", "-q", "-u", "{arg}",
                        "-w", "/usr/share/wordlists/dirb/common.txt"],
                "sample": ("/admin                (Status: 301)\n"
                           "/images               (Status: 301)\n"
                           "/login                (Status: 200)\n"
                           "/robots.txt           (Status: 200)\n"),
            },
        ],
    },
    {
        "cat": "wireless",
        "about": "look at the Wi-Fi around you",
        "tools": [
            {
                "id": "iwscan", "name": "iw scan",
                "blurb": "list nearby Wi-Fi networks",
                "explain": (
                    "iw asks an adapter to scan and lists the access points it "
                    "hears, with channel and signal. It needs no monitor mode "
                    "and sends nothing of its own beyond an ordinary scan."),
                "arg": {"prompt": "wifi interface", "prefill": "wlan0"},
                "cmd": ["iw", "dev", "{arg}", "scan"],
                "sample": ("BSS a4:2b:b0:11:22:33\n  SSID: home-wifi\n"
                           "  freq: 2437\n  signal: -42.00 dBm\n"
                           "BSS 7c:df:a1:44:55:66\n  SSID: cafe-guest\n"
                           "  freq: 2462\n  signal: -71.00 dBm\n"),
            },
            {
                "id": "airodump", "name": "airodump-ng",
                "blurb": "watch Wi-Fi access points and clients live",
                "explain": (
                    "airodump-ng shows a live table of access points and the "
                    "devices talking to them. It needs an adapter in monitor "
                    "mode (the capture app sets that up). It listens only. For "
                    "capturing a handshake on your own network, use the handshake "
                    "app, which drives this for you."),
                "arg": {"prompt": "monitor interface", "prefill": "wlan1mon"},
                "cmd": ["airodump-ng", "{arg}"],
                "sample": ("BSSID             PWR  CH  ENC  ESSID\n"
                           "A4:2B:B0:11:22:33 -42   6  WPA2 home-wifi\n"
                           "7C:DF:A1:44:55:66 -71  11  OPN  cafe-guest\n"),
            },
        ],
    },
    {
        "cat": "passwords",
        "about": "test how strong a password or hash is",
        "tools": [
            {
                "id": "hashcat", "name": "hashcat",
                "blurb": "test a captured hash against a wordlist",
                "explain": (
                    "hashcat tries a wordlist against a hash file to see whether "
                    "the password is a common one. Give it a hash file you own "
                    "(for example a Wi-Fi handshake you captured from your own "
                    "network). It reads the file and reports whether a word "
                    "matched. This is the same engine the recover and handshake "
                    "apps use."),
                "arg": {"prompt": "hash file", "prefill": "~/handshake.22000"},
                "cmd": ["hashcat", "-m", "22000", "{arg}",
                        "/usr/share/wordlists/rockyou.txt"],
                "sample": ("Session..........: hashcat\n"
                           "Status...........: Running\n"
                           "Progress.........: 4587520/14344385 (31.98%)\n"
                           "Speed.#1.........:    12345 H/s\n"),
            },
            {
                "id": "john", "name": "john",
                "blurb": "test many hash types against a wordlist",
                "explain": (
                    "John the Ripper reads a file of password hashes you own and "
                    "tries common passwords against them, recognising many hash "
                    "formats on its own. Use it to check whether your own stored "
                    "hashes would fall to an easy guess."),
                "arg": {"prompt": "hash file", "prefill": "~/hashes.txt"},
                "cmd": ["john", "{arg}"],
                "sample": ("Loaded 3 password hashes (bcrypt)\n"
                           "Press 'q' or Ctrl-C to abort\n"
                           "0g 0:00:00:12 3.1% (ETA) 0.000g/s 1200p/s\n"),
            },
            {
                "id": "hydra", "name": "hydra",
                "blurb": "test login guessing against a service (reference)",
                "explain": (
                    "hydra tries a list of usernames and passwords against a "
                    "login service to measure how well it resists guessing. It "
                    "needs several arguments put together by hand, so this entry "
                    "shows the shape of the command to run in the kali shell "
                    "rather than running it from here. Only ever point it at a "
                    "service you own or are authorized to test."),
                "arg": None,
                "cmd": ["hydra", "-l", "<user>", "-P", "<wordlist>",
                        "<service>://<host>"],
                "sample": "",
                "ref": True,
            },
        ],
    },
    {
        "cat": "exploits",
        "about": "search a local database of known bugs",
        "tools": [
            {
                "id": "searchsploit", "name": "searchsploit",
                "blurb": "search Exploit-DB offline for a term",
                "explain": (
                    "searchsploit looks through a local copy of Exploit-DB for "
                    "entries matching a product or version you type, so you can "
                    "find out whether a known weakness has been published for "
                    "software you run. It reads a local database and contacts "
                    "nothing."),
                "arg": {"prompt": "search term", "prefill": "nginx 1.26"},
                "cmd": ["searchsploit", "{arg}"],
                "sample": ("-------------------------------- ----------------\n"
                           " Exploit Title                   Path\n"
                           "-------------------------------- ----------------\n"
                           " nginx - example advisory         multiple/...\n"
                           "Shellcodes: No Results\n"),
            },
        ],
    },
    {
        "cat": "shell",
        "about": "the full Kali root shell for anything not listed",
        "tools": [
            {
                "id": "shell", "name": "kali shell",
                "blurb": "open a root shell in Kali (in Terminal)",
                "explain": (
                    "Everything above is a shortcut to one tool. For anything "
                    "else, open Terminal and run `gh0st kali` for a full root "
                    "shell inside the Kali root filesystem, where you can install "
                    "and run any tool by hand. A graphical app cannot host that "
                    "shell, so this entry just points you to it."),
                "arg": None,
                "cmd": ["gh0st", "kali"],
                "sample": "",
                "ref": True,
            },
        ],
    },
]


def categories():
    """The catalogue, data only (safe to serialize)."""
    return _CATALOG


def all_tools():
    for grp in _CATALOG:
        for t in grp["tools"]:
            yield grp["cat"], t


def build_argv(tool, arg=None):
    """Turn a tool entry and one typed value into an argv list. The value fills
    every '{arg}' slot as one element and is never split or shelled."""
    out = []
    for tok in tool["cmd"]:
        if tok == "{arg}":
            out.append(os.path.expanduser(arg if arg is not None else ""))
        else:
            out.append(tok)
    return out


def present(tool):
    """Is the tool's binary reachable directly on PATH? (It may still run via
    gh0st kali even when this is False.)"""
    return _exe(tool["cmd"][0]) is not None


def _exe(name):
    """Full path of a tool on PATH or in ~/.local/bin (the launcher's PATH
    leaves that folder out), else None."""
    p = os.path.join(USER_BIN, name)
    return shutil.which(name) or (p if os.access(p, os.X_OK) else None)


def host_argv(argv):
    """How to run argv here. System tools go through sudo -n, so the ones that
    need root (nmap SYN/OS, arp-scan) work. User-installed ones run as the user:
    they need no root, and sudo's own PATH would not find them. A tool that is
    not on the host runs in the Kali container."""
    path = _exe(argv[0])
    if path is None:
        return KALI_PREFIX + argv
    if path.startswith(USER_BIN + os.sep):
        return [path] + argv[1:]
    return ["sudo", "-n"] + argv


def _public_domain(name):
    """lookup's check that a name is a public domain: local names never leave."""
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location(
        "lookup_backend", os.path.join(here, "..", "lookup", "lookup.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.public_domain(name)


def example_command(tool, arg=None):
    """A readable example command line for a reference tool."""
    argv = build_argv(tool, arg)
    return " ".join(argv)


def run_tool(tool, arg=None, timeout=90):
    """Run a tool and return its combined output as text. Headless/sample mode
    returns the stand-in sample and runs nothing. Reference tools never run."""
    if tool.get("ref"):
        return example_command(tool, arg)
    if FAKE:
        return tool.get("sample") or "(sample output, not run)"
    argv = build_argv(tool, arg)
    exe = argv[0]
    if tool.get("public_only"):
        try:
            _public_domain(arg)
        except (ValueError, OSError) as e:
            return "not run: %s" % e
    full = host_argv(argv)
    try:
        p = subprocess.run(full, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=timeout)
        out = (p.stdout or "") + (p.stderr or "")
        return _ANSI.sub("", out).strip() or "(no output)"
    except subprocess.TimeoutExpired:
        return "stopped after %d seconds (still running would need the shell)" % timeout
    except FileNotFoundError:
        return "tool not found: %s" % exe
    except OSError as e:
        return "could not run %s: %s" % (exe, e)


def mode():
    return "sample" if FAKE else "real"
