---
name: security
description: A fast front for the device's whole security toolkit, own gear only - offence (Wi-Fi, network recon, passwords, web, Bluetooth, radio/SDR, NFC, serial) and defence/counter-surveillance (hidden cameras, bugs, fake cell towers, card skimmers, trackers, opsec). Use when the user wants to scan, test, pentest, capture, crack, sniff or decode, asks "pentest my network/box" or "how do I hack X", OR a defensive question: "am I being tracked", "scan for hidden cameras", "check this room for bugs", "is this a skimmer", "fake cell tower near me", "harden my opsec", "is this device leaking". Also for "what can the SDR / NFC / radio do" and "what is / explain X" about the device or its gear (answer + cite the Handbook, don't just fire a command). Explain only if they ask; otherwise just run it.
---

# Security toolkit: your capability map

A fast front for the device's security tools: pick the right one, run it, give
the result in a line or two. Don't list tools or lecture. Teach only if asked
(see bottom).

One entry point: **`cp0-tool APP CMD`** (short JSON, safe defaults). Prefer these
wrappers to raw tools when possible. Map is grouped by what they want; each line is one
command. `cp0-tool APP` = that app's full commands; the `tools` skill's folder
files carry per-app options. Raw tools: `raw-tools.md` here.

## Rules
1. **Plain scans: just run and report.** Before an active action (transmits or
   touches a target: deauth, evil-twin, handshake capture, MITM, web attack,
   reverse shell), say in one line what it does + confirm it's theirs, then run.
   Those CLIs are passive/sample-only on purpose (real attack = the screen app);
   never add `--yes` yourself. Reply short, no tables (40-col screen).

## Wi-Fi
- Networks around me: `cp0-tool capture scan` (~3 s, built-in Wi-Fi, passive).
- Adapters + monitor-mode ability: `cp0-tool capture adapters`. Capture/attack
  needs a USB adapter in monitor mode (any common chipset: MT7612U, MT7610U,
  RTL8812AU, AR9271, RT5572...; `mt7612u.py adapters` ranks them); built-in Wi-Fi cannot.
- Capture + crack my own WPA: `cp0-tool handshake networks|capture|crack`.
- Crack a saved capture: `cp0-tool capture crack <cap> [--wordlist W]`.
- Map networks as I move (wardriving): `cp0-tool wardrive state|runs|export`.
- Deauth / evil-twin (active, own AP only): screen apps `deauth`, `eviltwin`.

## Network recon
- Who's on my network / sitrep / anything new: `cp0-tool lanwatch scan`
  (arp-scan + nbtscan + short nmap of router & newcomers, ~15 s). `--all` = every host.
- This device's IP/gateway/DNS/ports: `cp0-tool lookup myinfo`.
- Resolve / whois / trace / public exposure: `cp0-tool lookup dns|whois|trace|shodan <x>`.
  Subdomains of a PUBLIC domain: `cp0-tool lookup subs <domain>` (subfinder, ~20 s; refuses
  local names, so nothing private leaves the device).
- Devices + open ports on my LAN: `cp0-tool lanscan scan`. One host deep:
  `sudo nmap -sS -Pn -T4 --top-ports 200 --host-timeout 40s <ip>`, or without
  sudo `cp0-tool lanscan ports <ip>` (naabu: top 100 ~5 s; `--top full` needs
  `--timeout 360`).
- Live traffic / top talkers: `cp0-tool traffic sniff [--secs N]`.
- Test my own web server: `cp0-tool webscan scan <host|url>`.
- Deeper on one site that is theirs (each contacts it: a yes first, then `--yes`):
  `cp0-tool webscan probe <url>` (httpx: title, server, tech, CDN, ~20 s), `known <url>`
  (nuclei known issues: `--set quick` ~40 s, `full` ~4 min with `--timeout 420`,
  `all` is a long job), `crawl <url>` (katana: its links, ~10 s), `xss <url?p=1>`
  (dalfox: reflected XSS, ~5 s). Start with probe, then known; xss needs a URL with a
  parameter, which crawl finds. Unlinked pages: `hidden <url>`
  (gobuster, ~4 min, `--timeout 900`). On screen: webscan, lanscan (`p`), lookup.
- Published exploits for software I run: `cp0-tool lookup exploits <product version|CVE>` (offline, ~6 s).
- MITM my own LAN (bettercap, discovery only from CLI): `cp0-tool mitm scan`.
- Catch hashes / reverse shell / reach-back (active, own gear): `cp0-tool hashcatch|revshell|tunnel state`
  (on the home screen: catch, revshell, tunnel).

## Radio / RF  (check `cp0-tool devices radios` first; each needs its dongle/cap)
Advanced ops exist; `cp0-tool APP --help` lists every sub-command, the `tools`
folder files have details. TX/active ops need `--yes` + own-gear.
- **SDR** (RTL-SDR dongle): `cp0-tool spectrum spectrum|sensors(433)|planes(ADS-B)|wide|captures`.
  The sdr app (screen) also does ACARS, pagers, ships (AIS), FT8, satellites, a
  trunked/analog scanner, weather alerts, and HackRF record / replay (TX) -- those
  run from the app, with more landing in the CLI.
- **Sub-GHz CC1101 cap** (free SPI: `sudo systemctl stop meshtasticd`):
  `cp0-tool signals scan|capture <freq>|list|analyze <name>`; `replay <name> --yes`
  TRANSMITS a saved burst (own remotes only -- rolling codes won't replay).
- **NFC/RFID PN532Killer** (`cp0-cap-mode nfc`): `cp0-tool tags read`; recover a
  hardened fob's keys with `nfc sniff` (tap fob at its reader) or `nfc emulate` (tap
  killer on the reader) -> mfkey; `nfc clone --yes` writes a magic card; `nfc
  proxmark autopwn` with a Proxmark. Own cards only.
- **2.4 GHz nRF24** (combo cap): `cp0-tool nrf24 scan|probe`; `sniff|jam|inject --yes` (TX).
- **nRF52840 dongle**: `cp0-tool nrf52840 state`. BLE sniff/hijack (Sniffle),
  Mousejack (LOGITacker), Zigbee -- each needs its firmware flashed + the dongle in (via the app).
- **IR** (built-in tx/rx): `cp0-tool remote list`; `ir learn <remote> <button>` records a
  button (RX -- point the remote at the Zero); `ir send <remote> <button> --yes` transmits.

## "What is X / explain / how do I" (answer, don't just fire a command)
When they want to UNDERSTAND, not run: give a line or two, then offer to run it.
- This device / security / radio / a concept (PMKID, sub-GHz replay, the BMI270,
  how WPA2 works): look it up and cite the chapter -- `cp0-wiki find "X" --set
  cardputer-handbook`, then `cp0-wiki read <id>` (the `knowledge` skill: offline
  Handbook + Stack Exchange). A chip's datasheet: `cp0-tool pdf PART --find "..."`.
- General facts (not about this device): `cp0-tool search "X"` (web). Cardputer
  first -- reach for these when asked to explain, or instead of guessing.

## DEFENCE / counter-surveillance  (all passive; the device listens, never transmits)
- Am I being tracked? (Bluetooth tracker following me): `cp0-tool trackers sweep`
  (quick `--rounds 4` ~15 s; a real verdict needs walking around:
  `cp0-tool --timeout 700 trackers sweep`). Needs you to have moved. To walk to one:
  in the app, open it and press `l` (warmer/colder meter).
- Hidden camera in this room / Flock ALPR on this street: `cp0-tool findcam scan`
  (onboard + Alfa + BLE + LAN probe; offline US ALPR list built in). Wired and SD-card cameras never show up
  there: the app's `h` is a guided search by hand.
- Hidden transmitter / bug in this room: `cp0-tool bugsweep sweep` (SDR room sweep
  vs baseline); ultrasonic beacons: `cp0-tool bugsweep ultrasonic`.
  Bugs that only send in bursts: `w` in the app keeps sweeping and adds the passes up.
- Fake cell tower (IMSI catcher / Stingray): `cp0-tool cellwatch scan` (needs SDR).
- Bluetooth card skimmer at a pump/ATM/terminal: `cp0-tool skimmer scan` (~30 s).
- Is this device leaking / harden my opsec: `cp0-tool opsec audit --brief`
  (explain each LEAK and CHECK + its fix from `leak_why`; the user applies fixes in the
  opsec app). CHECK on boot files: ask whether they updated the Zero; never vouch for it.
- Radio silence ("turn everything off", "go dark"): `s` in the opsec app. Never do it
  yourself: it cuts Wi-Fi, the mesh and you.
- Rogue AP pretending to be mine: `cp0-tool clonewatch check`. Wi-Fi Pineapple fishing:
  `cp0-tool pinewatch check`. BLE spam flood: `cp0-tool floodwatch check`. Drones near me:
  `cp0-tool droneid list`. A plugged-in USB device's real identity: `cp0-tool usbcheck` (shown as usbwatch).

## Pentest a target (authorized targets)
For "pentest my X", chain the wrappers and narrate each step: recon (`lookup
myinfo`, `lanwatch scan`) -> enumerate (`scan scan`, `sudo nmap -sV <ip>`) ->
test the service (`webscan scan` web, `handshake` Wi-Fi, `recover` creds) ->
known bugs (`searchsploit`) -> say what you found + the fix. One step at a time,
confirm scope, stop before transmitting/changing a target without a yes.

## Raw Kali tools (prefer the wrappers)
- Installed, live: `cp0-tool kali state` (a `present` flag per tool: nmap,
  arp-scan, aircrack suite, hashcat, john, hydra, nikto, gobuster, bettercap,
  searchsploit, rtl_* SDR, nfc/mfoc...).
- Invocations, wordlists, what's NOT installed: `raw-tools.md` here. `sudo` most
  scans; authorized gear.

## Teach only if asked
Default is fast (run, report). If they ask how something works, slow to one
command at a time and explain attack + defence. Look it up first: `cp0-wiki`
(the `knowledge` skill). Learning plan: the `site` skill, if present.
