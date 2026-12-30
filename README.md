# cp0-apps

These are the apps I use on my [M5Stack CardputerZero](https://docs.m5stack.com/), around seventy of them,
plus the small SDK they're all built on. They're part of [doodad](https://github.com/isofuzz/doodad), but
they also run on the stock M5 OS and on Gh0st OS.

This is v0.0.1 and all of it is alpha, and some of it is untested (a lot of the drivers are for hardware I
don't own yet, and some apps have only ever run on fake data), so expect it to break and back up your SD
card first. Most of the code and docs were written by AI agents, mostly Claude, while I directed them and
tested on my own Zero, so read the code before you trust it with anything important, and tell me what you
find.

<p>
<img src="docs/screenshots/trackers.png" width="49%" alt="trackers: an AirTag that has been nearby for 39 minutes">
<img src="docs/screenshots/findcam.png" width="49%" alt="findcam: an alert, with Flock cameras and cloud cameras listed">
<img src="docs/screenshots/bugsweep.png" width="49%" alt="bugsweep: four suspects compared with a baseline from 30 hours ago">
<img src="docs/screenshots/opsec.png" width="49%" alt="opsec: what the device itself leaks">
<img src="docs/screenshots/spectrum.png" width="49%" alt="the FM band on an RTL-SDR">
<img src="docs/screenshots/lanscan.png" width="49%" alt="lanscan: devices on the local network and their open ports">
<img src="docs/screenshots/handbook.png" width="49%" alt="handbook: the first chapter">
<img src="docs/screenshots/status.png" width="49%" alt="status: battery, network, hardware and system at a glance">
</p>

Most of them are about noticing things, like a Flock camera on your street, a Bluetooth tag that's been
near you for forty minutes as you move around (even when it keeps changing its address, and then `trackers`
helps you walk to it), a card skimmer at a gas pump, a fake cell tower, a bug in a room that only transmits
in bursts, a new device on your Wi-Fi, or a USB stick pretending to be a keyboard, and every one of them
ends in a plain answer, which is clear, suspect or alert. `opsec` looks the other way, at what the Zero
itself gives away (its MAC, hostname, Bluetooth name, saved networks, open ports), notices when its boot
files change, and has a travel mode and a radio-silent mode that undo exactly. `wardrive` leaves the area
around home out of what it uploads.

`handbook` is a 108-chapter textbook that lives on the device, about Linux, networks, radio and hardware,
attack and defence, with some history in it, and its exercises use the apps. `hamexam` drills you for the
US and Canadian amateur radio licences.

They work with a lot of plug-in hardware, RTL-SDR and HackRF, USB Wi-Fi adapters, GPS, LoRa (Meshtastic and
MeshCore), CC1101 sub-GHz, NFC and UHF RFID, nRF24 and nRF52, IR, M5 Grove units and the usual I2C sensors,
logic analyzers, Tigard, Geiger counters and USB microscopes. Drivers for hardware I haven't tested say
"untested on hardware".

The SDK is Python (`cp0.py`) or C (`cp0.h`), and it has a headless mode that draws any app to a PNG from
scripted keys, which is how the screenshots above were made, on a laptop with fake hardware. See
[sdk/skill/SKILL.md](sdk/skill/SKILL.md) and [building.md](sdk/skill/building.md).

## Apps

| home folder | apps |
|---|---|
| radio/wifi | attackwatch, capture, channels, clonewatch, deauth, eviltwin, findcam, handshake, motion, pinewatch, probes, wardrive |
| radio/bluetooth | badbt, codrone, droneid, floodwatch, nearby, skimmer, trackers |
| radio/sdr | bugsweep, cellwatch, spectrum |
| radio/lora | lora-chat, meshcore, meshtastic |
| radio/sub-ghz, nfc, nrf, ir | signals, subghz-chat, tags, uhfrfid, nrf24, nrf52840, remote, ir-chat |
| radio | morse |
| net | hashcatch, lanscan, lanwatch, lookup, mitm, revshell, traffic, tunnel, webscan |
| hardware | arduino, badusb, devices, diskwriter, gadget, geiger, logic, sensors, tigard, usbcheck, visuals |
| camera | camera, microscope |
| system | opsec, status |
| learn | hamexam, handbook, wiki |
| sounds | recorder, sonify, piano (grains and drums follow once their sample sets are cleared) |
| tools | calc, code, compass, convert, map, passrecover, passwords, qr, saved, weather |
| home services | alerts (ntfy), arcade (RomM), hass (Home Assistant), music (Subsonic), notes, uptime (Grafana), spend (Sure), todo (Vikunja), tv (Android TV) |
| agent | agent: an on-device LLM agent that drives the device's tools, with voice, using your own model server or a cloud model |

Some apps are security testing tools. Use them only on networks and devices you own or have written
permission to test; see the responsible-use notes in each app's help page.

## Install

On the CardputerZero (needs git and Python 3, which every supported OS has):

```sh
git clone --recurse-submodules https://github.com/isofuzz/cp0-apps ~/apps
sh ~/apps/install.sh
cp0-app list
cp0-app install findcam
```

`install.sh` installs the SDK for your user, a starter `~/.config/cp0/settings`, and one small root
helper that adds apps to the launcher menu (it asks for your sudo password once). A few apps need
extra system packages or a one-time setup; their folder has a README or `install.sh`.

## Your setup

Everything personal lives outside the repo, so `git pull` never fights your changes:

- `~/.config/cp0/settings`: server addresses, location, units, which adapter to use. Start from
  [settings.example](settings.example); every key is listed in [docs/settings.md](docs/settings.md).
- `~/.config/cp0/secrets` (`cp0-secret set NAME`) and `~/.config/cp0/tokens/`: API tokens, mode 600.
- `~/.config/cp0/agent-providers.toml`: the agent's models and voice
  ([example](agent/agent-providers.example.toml)).
- Tailscale or your own Headscale: `TAILSCALE_LOGIN_SERVER` in settings.

## Writing an app

```sh
cp0-app new myapp            # from a template
cp0-app test myapp down enter  # headless, scripted keys, prints what it drew
cp0-app install myapp        # onto the home screen
```

Apps are a folder with a `cp0app` file (label, kind, folder) and a `run` entrypoint. Read
[sdk/skill/building.md](sdk/skill/building.md) for the conventions (keys, help pages, fake hardware,
selftests). Want an app that isn't here? Open an issue with the "app request" template.

## License

MIT, see [LICENSE](LICENSE). Third-party fonts, samples and data: [NOTICE.md](NOTICE.md).
