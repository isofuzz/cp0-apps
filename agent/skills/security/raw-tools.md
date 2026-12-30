# Raw security tools (read on demand)

Prefer the `cp0-tool` wrappers in `SKILL.md`: they run these with safe limits and
short output. Reach for a raw tool if that doesn't cover the use case. Live list of what's installed: `cp0-tool kali state` (each tool
has a `present` flag). Run most scans with `sudo`. **Own gear only.**

## Network / recon
- See the LAN: `cd /tmp && sudo arp-scan -l`, `nmap -sn <cidr>`, `fping -g <cidr>`.
- Host / ports / services: `nmap -sV <ip>`, deeper `nmap -A <ip>`.
- Watch traffic: `tshark` / `tcpdump` (capture), `termshark` (TUI). Allowed
  without root here (capabilities set).
- MITM own LAN: `bettercap` (modern, Wi-Fi/BLE/net), `ettercap -T`.
- Capture creds on own LAN: `responder -I <iface>`.
- Names / ownership: `dig`, `whois`. OSINT framework: `recon-ng`.

## Wi-Fi
- Monitor mode (USB adapter only, not built-in): `airmon-ng`.
- Capture: `airodump-ng`, `hcxdumptool`. Crack: `aircrack-ng`.
- WPS: `reaver`, `bully`. Raw scan: `iw dev <if> scan`.

## Passwords / hashes (own only)
- `john`, `hashcat` (CPU only here, slow — never `-b` benchmark, it has OOM'd the device).
- Login brute (own services): `hydra`, `ncrack`, `medusa`.
- Make lists: `crunch`, `cewl`. Lists live in `/usr/share/wordlists` (rockyou, seclists).

## Web (own site/app)
- `whatweb`, `sslscan` (TLS), `nikto -h <url>`, `gobuster`/`ffuf` (dirs),
  `sqlmap` (SQLi), `commix` (command injection), `wpscan` if present.
- User-installed in `~/.local/bin` (2026-12-29): `nuclei -u <url> -ni -nc -silent -t
  ~/nuclei-templates/http/<dir>` (always `-ni`; the whole tree is too slow here,
  pick a directory: about 0.1 s per template file), `katana -u <url> -d 2 -c 3 -rl 10
  -silent -nc`, `dalfox scan --no-color -S -f plain -r 20 --skip-mining <url?p=1>`,
  `httpx -u <url> -sc -title -server -td -nc -t 5` (~20 s), `naabu -host <ip> -tp 100
  -no-stdin -Pn`, `subfinder -d <public domain> -silent -nc -max-time 1`. The
  `cp0-tool` wrappers above run these with the safe defaults.

## Exploit lookup
- `searchsploit <term>` (Exploit-DB, offline). `-x <id>` shows the code, `-m <id>`
  copies it out. Real exploit code, for the user's own systems only.

## Radio (needs RTL-SDR dongle)
- `rtl_test` (check it), `rtl_433` (433 MHz sensors/weather/doorbells),
  `rtl_adsb` (aircraft), `rtl_fm` (listen), `rtl_power` (spectrum sweep),
  `multimon-ng` (pager/POCSAG/DTMF). Logic analyzers: `sigrok-cli`.

## Bluetooth / BLE
- `bluetoothctl`, `btscanner`.

## NFC / RFID (own cards)
- `nfc-list`, `mfoc` / `mfcuk` (Mifare Classic key recovery). PN532Killer and
  CC1101 cap: the `cardputer` skill.

## Serial / hardware
- `picocom` / `minicom` (serial console), `esptool` (ESP32), `flashrom` (SPI
  flash), `i2cdetect -y 1` (I2C bus). Tigard / Bitmagic: `cp0-tool tigard|logic`.

## Not installed (heavy or Debian-conflicting) — say so plainly if asked
metasploit, netexec, mitmproxy, kismet, wifite. Suggest the nearest wrapper or
tool above instead.

Decompilers do not fit this device either: jadx was tried on 2026-12-29 and
removed (a 10 MB Android app ran out of memory; the Zero has 414 MB). jadx, Ghidra
and similar reverse-engineering tools belong on a bigger machine: hand the file
over there. Java itself stays only because `patator` needs it.
