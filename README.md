# cp0-apps

Seventy-odd apps for the [M5Stack CardputerZero](https://docs.m5stack.com/), plus the small SDK
they're built on. Part of **doodad**, a software suite for the CardputerZero; the apps also run on
the stock M5 OS and on Gh0st OS.

> **Alpha, v0.0.1.** Everything here is alpha: early, moving fast, and it will break. Some of it
> is untested. Many drivers are marked "untested on hardware" because nobody here owns that
> device yet, and some apps have only run against fake data. Expect rough edges and back up
> your SD card.
>
> **Written mostly by AI.** Most of this code and its docs were written by AI coding agents
> (Claude) working under one maintainer's direction, then tested on a real CardputerZero where
> hardware allowed. Read code before you trust it with anything that matters, and please report
> what you find.

What's here that you won't find bundled anywhere else:

- **Counter-surveillance, as one kit.** Find ALPR/Flock cameras and hidden cameras (`findcam`, with a
  guided search by hand for the ones no radio can see), notice a Bluetooth tracker that keeps following
  you as you move, even when it changes address, and walk to it (`trackers`), spot card skimmers
  (`skimmer`), sweep a room for RF bugs against a trusted baseline, or
  keep watching for ones that only send in bursts (`bugsweep`), watch for fake cell
  towers (`cellwatch`), rogue access points and Wi-Fi attacks (`apwatch`, `pineap`, `sentry`), BLE spam
  (`blewatch`), new or spoofing devices on your LAN (`lanwatch`), suspicious USB devices (`usbsee`).
  Every detector gives a plain verdict: clear, suspect or alert.
- **A device that doesn't leak about you.** `opsec` audits what the CardputerZero itself gives away
  (MAC, hostname, Bluetooth name, saved networks, listening services), notices when its startup files
  change, and has a travel mode and a radio-silent mode you can undo exactly. `wardrive` leaves the
  area around home out of what it uploads.
- **Learn while you do.** `handbook` is a 108-chapter offline textbook (Linux, networks, radio,
  hardware, attack and defence, with history) whose exercises use the apps on the device. `hamexam`
  trains for the US and Canadian amateur radio licences.
- **A real SDK.** Python (`cp0.py`) or C (`cp0.h`), house widgets, and a headless mode that renders
  any app to PNG with scripted keys, so every app runs on a laptop with fake hardware. See
  [sdk/skill/SKILL.md](sdk/skill/SKILL.md) and [building.md](sdk/skill/building.md).
- **Lots of peripherals.** RTL-SDR and HackRF, USB Wi-Fi adapters, GPS, LoRa (Meshtastic, MeshCore),
  CC1101 sub-GHz, NFC and UHF RFID, nRF24/nRF52, IR, M5 Grove units and common I2C sensors, logic
  analyzers, Tigard, Geiger counters, USB microscopes. Drivers for hardware we haven't tested are
  labelled "untested on hardware".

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
| sounds | recorder, sonify, piano (mote and tick follow once their sample sets are cleared) |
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
  ([example](agents/agent-providers.example.toml)).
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
