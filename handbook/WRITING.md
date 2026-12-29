# Writing for the handbook

The handbook is a small textbook that lives on the CardputerZero. Each chapter explains one
protocol, band, bus or physical effect, and ends with an exercise that uses one of the Zero's
apps or peripherals. It is read on a 320x170 screen, about 45 characters and 6 lines at a time.

Read `book/03-short-range/01-sub-ghz-remotes.md` before writing anything. It is the reference
chapter for tone, shape and length.

## Voice

Write the way a good reference book or an encyclopedia written by specialists reads. The model
is a well-edited field guide or the background articles in a science-fiction game's codex:
calm, factual, specific, and quietly interesting. The reader is curious and capable. They like
knowing how things work, where they came from, and the odd true detail.

- Neutral and impersonal in the main text. Describe the thing, not the reader. No "you" outside
  the Try it section, no "we", no "let's".
- Concrete over abstract: numbers, frequencies, dates, names of chips, standards and people,
  what happens physically. "Each press sends 66 bits" beats "the transmission is quite long".
- History and context where it explains something: who designed it, why it looks the way it
  does, what broke it. One or two such details per chapter, never a timeline.
- Short paragraphs, two to five sentences. Vary sentence length. Let a short sentence stand.
- Explain a term the first time it appears, in plain words, then use it.
- No hype and no warmth. No jokes, no exclamation marks, no rhetorical questions, no "fascinating",
  no promises about what the reader will learn.
- End the body on a concrete fact, not a summary or a moral.
- Safety and law: state the rule once, plainly, where it matters (transmitting, attacking a
  network, reading other people's cards). No lectures, no repeated warnings.

## Things that make text read as machine-written (avoid all of them)

- "Not just X, but Y", "It's not X, it's Y", "isn't about X".
- Groups of three by habit (three adjectives, three examples, three parallel clauses).
- Em dashes. Use commas, colons, parentheses or a new sentence. En dashes only in number ranges
  (433–435 MHz).
- Tails like ", highlighting the importance of …", ", making it ideal for …".
- Openers and closers: "Ultimately", "In essence", "At its core", "It's worth noting",
  "Importantly", "In short", "In summary".
- Colon reveals and setup questions: "The result? …", "Here's the thing: …".
- "serves as", "stands as", "boasts", "features" where "is" or "has" works.
- Words that cluster in LLM text: delve, crucial, vital, robust, seamless, intricate, nuanced,
  pivotal, landscape, realm, journey, navigate, leverage, harness, unlock, empower, showcase,
  foster, testament, tapestry, powerful, remarkable, magic.
- Tidy aphorisms at the end of a section. Fragment stacks ("cheap, simple, everywhere.").
- Bold labels inside paragraphs, bullets where a sentence would do.

`python3 tools/lint.py <file>` catches many of these, but read your text back as a skeptical
stranger too. Lint passing does not make prose good.

## Shape of a chapter

```
---
title: Sub-GHz remotes                (short; the list shows ~24 chars)
sub: Garage doors, gates, doorbells and the codes they send   (one line, < 60 chars)
kit: CC1101 cap                       (what the exercise needs; omit if nothing extra)
apps: subghz                          (the app(s) the exercise uses)
see: modulation, ism-bands            (2-4 related chapter ids from the contents below)
facts:
  Bands: 315 MHz, 433.92 MHz
  Modulation: OOK, sometimes 2-FSK
  Range: 20–100 m
---
Opening paragraph: what the thing is and where it is met, in concrete terms.

## A section heading

...

## Try it

The exercise.
```

- **Length:** 550–950 words of body. A screen holds about 40 words, so 900 words is ~25 pages.
- **Facts:** 3–6 rows. Label ≤ 12 characters, value ≤ 45 characters. The numbers a reader would
  want to look up again: band, bit rate, range, standard, year, chip.
- **Headings:** 2–4 `##` sections plus Try it, sentence case, ≤ 26 characters.
- **Markup available:** paragraphs, `##` headings, `- ` bullets, `1. ` numbered steps,
  `> ` an aside (shown in italic grey with a rule; use for a historical note or a caution, at most
  two per chapter), fenced code blocks (≤ 37 characters per line, no wrapping), `*italic*` for a
  term being defined, `**bold**` for an app's menu item, `` `code` `` for commands, keys and file
  names. Tables are not supported; use facts or bullets.
- **Characters:** µ Ω ° ± × ≈ → ² ³ and Greek letters render. Avoid emoji.

## The Try it section

Each chapter ends with something to do on the Zero. It is the one place where "you" or the
imperative is fine ("Open **frequency analyzer**. Hold the remote…").

- Use the real apps. Read the app's `main.py` (its docstring, `KEYS_*` lists, `app.hint` lines,
  menu labels) in this repo before describing it. Name menu items and keys exactly as the app shows
  them. Never invent a feature. If the app can't do the step, use a terminal command instead and
  check it exists on the device (`ssh cardputer 'command -v X'`).
- Say what will be seen and what it means: the exercise connects back to the text.
- 3–6 numbered steps, then optionally one open-ended extension.
- The book is a textbook, not a diary. Never mention who owns what, what is ordered, on a
  wishlist, "not yet owned", "at the time of writing", or the reader's own setup. The `kit:`
  line just names the equipment ("Proxmark 3 or later", "HackRF One"), as a textbook's
  equipment list would. Write the steps with the standard tool's real commands (for example
  the Proxmark client's `lf search`). Don't describe software as untested or unfinished either;
  if an app can't do a step, use a tool or command that can.
- Only the reader's own equipment, networks and cards. One plain sentence if the step transmits
  or attacks. No jamming, ever.

## Figures

Add a figure when a picture explains faster than text: a waveform, a frame or packet layout, a
handshake or state flow, a band chart. Most chapters need none; a few need one.

- Write `figsrc/<chapter-id>-<what>.py` using the kit in `figsrc/fig.py` (see `figsrc/ook.py`),
  run `uv run --with pillow python3 figsrc/<file>.py`, look at the PNG, iterate.
- ≤ 294 px wide, 60–120 px tall (taller figures are scaled down to fit one screen), black background, grey strokes, white for the subject, at most
  one accent colour, text ≥ 10 px.
- Reference it on its own line: `![caption in plain words](chapter-id-what.png)`.
- A simple flow or layout can also be an ASCII diagram in a code block (≤ 37 columns).

## Offence and defence

The book exists to teach networks, radio and security from both sides, plus operational security
(opsec): how attacks work, how to detect them, how to defend, and what a device or a person gives
away without meaning to. Every chapter that describes an attack or a weakness also explains the
defence: how it is detected, what fixes it, what a careful person does differently. Give that its
own section (for example `## Defences` or `## Detecting it`) or a full paragraph, with specifics
(settings, standards, tools, apps on the Zero that watch for it). Where a technology leaks
information about its user (probe requests, Bluetooth addresses, tracker beacons, DNS), say what
leaks and how to reduce it.

## Accuracy

Facts must be right. Check every number, date and name you are not certain of against a primary
or well-edited source (standards bodies, datasheets, the project's own docs, Wikipedia for
history). If something can't be confirmed, leave it out. Do not round a number into something
false, and do not attribute an attack or invention to the wrong person or year.

## Checking your work

```
uv run --with pillow python3 tools/lint.py book/<part>/<file>.md
uv run --with pillow python3 tools/pages.py <chapter-id> /tmp/<chapter-id>.png
```

`pages.py` renders every screen of the chapter as the Zero shows it. Look at the sheet: figure
size, code blocks, facts, how the Try it reads on the small screen.

## Contents (chapter ids, for `see:` links)

00-device — The Cardputers (sub: Two pocket machines and what they are made of)
  the-zero · inside-the-zero · cardputer-adv · esp32 · bruce
00-linux — Linux (sub: The system under every app, from boot to hardening)
  what-is-linux · linux-shell · files-and-permissions · privileges · processes · boot ·
  systemd · packages · storage · devices-and-drivers · linux-networking · ssh ·
  shell-scripting · troubleshooting · linux-hardening
01-spectrum — The radio spectrum (Waves, bands, modulation and antennas)
  waves-and-frequency · decibels · modulation · antennas · propagation · ism-bands
02-sdr — Software-defined radio (Listening to the spectrum with a dongle)
  how-sdr-works · broadcast-fm · airband · ads-b · ais · weather-satellites · pagers ·
  rtl-433 · gnss · cellular · amateur-radio · finding-transmitters
03-short-range — Short-range radio (Remotes, LoRa, 2.4 GHz links and Bluetooth)
  sub-ghz-remotes · lora · mesh-networks · nrf24 · zigbee-thread · bluetooth-classic · ble ·
  trackers · drone-remote-id · drone-radios
04-wifi — Wi-Fi (802.11 from the frame up)
  wifi-basics · wifi-frames · monitor-mode · wpa2-handshake · cracking-wpa · deauth-pmf ·
  wpa3 · evil-twins · wardriving · wardriving-privacy · wifi-cameras
05-tags — Tags and cards (RFID, NFC, iButton and infrared)
  rfid · lf-125khz · nfc · ndef · mifare-classic · secure-cards · uhf-rfid · ibutton · infrared
06-networks — Networks (From the Ethernet frame to the web)
  layers · arp · ip-subnets · tcp-udp · dns · discovery · packet-capture · scanning · tls ·
  mitm · passwords-hashes · web · cves · vpn
07-hardware — Hardware (Pins, buses and debug ports)
  logic-levels · uart · i2c · spi · usb · hid-attacks · jtag-swd · flash-chips ·
  logic-analyzers · microcontrollers · can-bus
08-sensors — Sensors (Measuring the world from a pocket)
  imu · magnetometer · atmosphere · air-quality · light · radiation · thermal ·
  distance-presence · image-sensors
09-opsec — Operational security (What a device and its carrier give away)
  threat-models · radio-fingerprints · metadata · counter-surveillance · device-hardening ·
  emissions

Files are `book/<NN-part>/<NN-id>.md` with NN following the order above, plus a `_part.md` per
part (title, sub, and a two-paragraph introduction in the same voice).
