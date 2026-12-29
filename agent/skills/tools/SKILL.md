---
name: tools
description: This device's ~80 launcher apps - which app does what (apps.md) - and running them headless with `cp0-tool APP CMD` (short JSON). "Which app should I use for X?" (hidden cameras, bugs, trackers, skimmers, Wi-Fi, NFC, radio...). Network sitrep, who's on the LAN, anything new on the Wi-Fi (lanwatch); is this device leaking (opsec); what's plugged in, is X connected, Grove hot-plug, GPS position (gear); compass heading, tilt, temperature, light (sensors); Wi-Fi, Bluetooth, SDR, sub-GHz, NFC, IR scans; device status; homelab glances. Use for "sitrep", "scan my network", "what's on my wifi", "is this device leaking", "what radios do you have", or any job a launcher app already does.
---

# tools: every app's CLI through `cp0-tool`

`cp0-tool APP CMD [ARGS]` runs an app's CLI for real and prints one JSON object
(`"ok": false` + `error` on failure). `cp0-tool` lists the apps; `cp0-tool APP`
prints one app's commands. Prefer these to raw nmap/arp-scan: they run the Kali
tools with safe limits and return short output.

## "Which app should I use for X?" / "is there an app for X?"
Read `apps.md` (next to this file): every app on the home screen, one line each,
by launcher folder. Name the app and its folder (e.g. "radio > wifi > findcam").
Never say there's no app before reading it.

## Security, pentesting and defence / counter-surveillance
"Am I being tracked", "scan for hidden cameras", "check this room for bugs", "is
this a card skimmer", "is there a fake cell tower", "harden my opsec", "pentest
my network", "scan/crack/sniff my own X" -> the `security` skill is the grouped
capability map (Wi-Fi, network recon, radio/RF, and DEFENCE) with the exact
`cp0-tool` command for each and the own-gear rules. The defensive wrappers are
`cp0-tool trackers|findcam|bugsweep|cellwatch|skimmer|opsec|apwatch|pineap` (all passive).

## "What is X / explain / how does it work" (not just run it)
For a question about the device, its radios/sensors, a protocol or a security
idea: answer and cite the source, don't guess. Device/security/radio topics ->
`cp0-wiki find "X" --set cardputer-handbook` then `cp0-wiki read <id>` (the
`knowledge` skill: offline Handbook + Stack Exchange); a chip's datasheet ->
`cp0-tool pdf PART --find "..."`. General facts (not about this device) ->
`cp0-tool search "X"` (web). Stay Cardputer-controller-first; this is on demand.

## Quick answers (run these, then reply in at most 5 short lines)
- **sitrep**, "what's on my network", "use the kali tools to sitrep this network",
  "anything new on my wifi": run `cp0-tool opsec audit --brief`, then
  `cp0-tool lanwatch scan` (about 20 s together; lanwatch runs arp-scan, nbtscan
  and a short nmap of the router and new devices only). Reply: device count and
  anything NEW, each `flags` line in plain words with its fix, then leaks (if any).
  Don't run your own subnet scan, and never `nmap -sV` a whole subnet.
- **"is this device leaking anything?"**: `cp0-tool opsec audit --brief`. Explain
  each LEAK and its fix (from `leak_why`); INFO lines are fine, mention briefly.
- **"what's plugged in?", "is the Alfa connected?"**: `cp0-tool devices` (one call,
  ~1 s). Reply from its `summary`; for "is X connected" check `attached` and
  `not_seen`. Then drive an item with its `use` command.
- **"what radios do you have?"**: `cp0-tool devices radios`. List `present`, then
  say what could be plugged in (`absent`) in one line.
- **"can you use X?" / a `use` action fails**: `cp0-tool devices doctor` runs each
  attached thing's action dry (nothing transmits) and lists `blocked` with the
  exact unblock step (cap mode, SDR claim, Grove battery, meshtasticd, ...).
- "Which way am I facing?", compass, tilted or flat, temperature, humidity, how
  bright: `cp0-tool sensors read` (2 s; bearing + cardinal, pitch/roll, and the
  ENV/light units if plugged in).
- "What Wi-Fi networks are around?": `cp0-tool capture scan` (3 s).
- "Any Bluetooth devices nearby?": `cp0-tool floodwatch list` (12 s, nearest 10 with
  name/vendor and random vs public address). `blewatch check` is only a flood
  detector: its ALERT in a room full of phones means "busy room", not an attack.
- Battery, health: `cp0-tool status all` (or one section).
- Every device on the LAN: `cp0-tool lanwatch scan --all`. One device in depth:
  `sudo nmap -sS -Pn -T4 --top-ports 200 --host-timeout 40s <ip>`.
- `cp0-tool lanwatch trust` marks everything on the LAN as known. Only when the
  user says the devices are all theirs.

## Web (not an app; built into cp0-tool)
- `cp0-tool search "query"`: top 5 results (title, url, snippet) from the
  homelab's SearXNG, 1-2 s. `-n 8` for more. Refuses MACs/private IPs/.vault names.
- `cp0-tool fetch URL`: the page as plain text, ~7 kB, 8 s cap, no JavaScript.
  `--find "words"` keeps only the paragraphs about them (long pages).
- `cp0-tool pdf PART --find "i2c address" --find "chip id"`: a chip's datasheet by part
  name (searches, takes the maker's PDF), the best-matching lines first with pages.
- `cp0-tool pdf PDF_URL|PATH`: any PDF's map (title, pages, SECTIONS with pdf page
  numbers: for datasheets pinout / absolute maximum / electrical / I2C-SPI / register
  map / package). `--find "words"` gives the matching pages' lines with the table rows
  around them, `--pages 12-14` whole pages. First read 3-10 s (download + pdftotext),
  then cached ~0.1 s. (`cp0-tool datasheet` is the same.)

## Everything else: read the file for the app's launcher folder (next to this one)
<!-- groups -->
<!-- /groups -->

## Rules
- `! ACTIVE` apps in those files are attack tools: use them only when the user
  explicitly asks, explain first, and only on the user's own gear (`security`
  skill). Never add `--yes` on your own: it transmits or changes real things.
- Never web-search local identifiers from a scan (SSIDs, MACs, hostnames, IPs):
  it's slow and sends them to a search engine. Answer from the scan itself.
- Measured run times are shown as `~Ns`. Add `--timeout N` for longer jobs;
  never `sleep`.
- The folder files are generated from the apps. After apps change, run
  `cp0-tool --refresh`.
