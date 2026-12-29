# Operating this device: Gh0st OS, apps, radios, servers

Hardware, pins and buses are in `hardware.md`; add-ons are in `gear.md`. This file is
the operator layer: how the launcher and apps work, how to reach the radios and any
servers, and what will bite you. You run as the device's login user. If sudo is
passwordless here you can change any of this (see APPEND_SYSTEM.md for the
self-modification rules).

## The Gh0st OS home screen: `.desktop` files and a small config
The launcher is Gh0st OS (a patch on CardPuterZeroOS). An app on the home screen is
a `.desktop` file in `/usr/share/APPLaunch/applications/` (writing there needs sudo):
- Built-in apps: `<name>.desktop` (e.g. `mote.desktop`, `nfc.desktop`).
- Apps you build with `cp0-app`: `user-<slug>.desktop`, written from a fixed template by
  the sudo helper `cp0-app-register`. Use `cp0-app install`; don't write these by hand.

Three pieces of state in `~/.config/cardputerzero/config.json`, plus one order file:
- **Visibility:** `"app_desktop_<name>_desktop": 1|0`. 1 shows the app, 0 hides it.
- **Folder:** `gh0st.app.<key>.folder`, where `<key>` is the desktop file's basename
  with dots turned into underscores, e.g. `pi_desktop`, `user_arcade_desktop`. For your
  own apps, use `cp0-app install <name> --folder <F>` (it records the choice and the
  launcher applies it). Edit the JSON directly only for built-ins.
- **Sorting any app** (M5 store apps and Caps too, not only cp0 apps):
  `cp0-place "<label>" <folder>` finds the app by its home-screen label and sets its
  folder in the JSON. Use it when the user installs something new and wants it filed
  (e.g. `cp0-place "Some Tool" tools`). Reboot to see the change.
- **Folder order:** `~/.local/state/gh0st/pinned`, one `folder:<name>` per line.

Other changes show within a second or two. Never restart `gh0st.service`: it locks the
screen. `cp0-app folders` lists the default folders; any folder name works, so pick the
closest match or move the app in the JSON afterwards.

**Terminal apps (`Terminal=true`) must print line by line, not draw a full screen.** The
Gh0st terminal is small (about 40 cols x 9 rows) and behaves like a scrolling console.
Clear (`\x1b[2J`), SGR colours and raw mode work. Fixed-height screens and absolute
cursor addressing (`\x1b[r;cH`) don't: a layout that assumes N rows runs off the bottom
or crashes, and the user sees nothing. Print top-down after a clear and only slice lists
to the height. Never index a `[""]*(rows-k)` buffer: with about 9 rows it raises
`IndexError` at launch. `pi` and `cp0-wiki` are the pattern to copy; a full-screen TUI
is what broke an early version of notes (now a cp0 screen app). For multi-line input, use a cooked `input()`
loop that ends on a sentinel line (`.` saves), not an arrow-key editor.

## The apps (built with cp0, sources in ~/src/cardputer/apps)
- **Radios and tools:** `beam` (direct LoRa/CC1101 chat), `mesh` (Meshtastic/MeshCore),
  `wifi` (radar and scan), `sensors` (Grove/IMU dashboard), `ir` (learn and replay
  remotes), `nfc` (PN532Killer), `subghz` (CC1101 OOK capture and replay), `sdr` (RTL-SDR).
- **Server apps** such as `jukebox` (shown as music) and `arcade` read their server address from
  `~/.config/cp0/settings`. **Sound:** mote, tick, piano, media, recorder. Plus the stock
  radio, hack and tools apps, and `pi` (you).
- Each app lives in `~/apps/<name>/` (a git repo). To build or change one, use the
  `cp0-app` skill; for a new peripheral app, read `building.md` in that skill.
- **Headless JSON CLIs:** about 50 apps have a `cli.py` that drives the app without the
  GUI and prints one JSON object. Run them as `cp0-tool APP CMD` (real mode); the
  `tools` skill lists every command by launcher folder. The convention for writing
  one is in `tools.md`, next to this file.

## Reaching the peripherals (details in hardware.md and gear.md)
- **Grove I2C sensors** (ENV Pro 0x77, DLight 0x23): `cp0-tool sensors read`, or
  `cp0-tool devices grove live` first for anything else. Never write `grove_fun` by hand:
  at 1 it puts the Grove pins on the keyboard's I2C bus, and a bad Unit there freezes it.
- **Caps on the EXT header** (one at a time, power off to swap): LoRa-1262 (SX1262 and
  GPS) and CC1101 (sub-GHz and NFC), on `/dev/spidev0.1`. Don't transmit without the antenna.
- **PN532Killer NFC** and a **Cardputer ADV**: USB serial on `/dev/ttyACM0` at 115200.
- **RTL-SDR** (rtl_* tools) and USB Wi-Fi adapters such as the Alfa AWUS036ACM draw a lot
  of power, so use a powered USB-C hub. Only one program can own the dongle at a time.
- **Built-in:** IMU and compass (IIO), IR (`/dev/lirc0` tx, `/dev/lirc1` rx), camera
  (`rpicam-*`), audio (PipeWire). `/tmp` is a 32 MB tmpfs, so stage big files under `~`.

## Meshtastic (LoRa mesh)
- If `meshtasticd` is set up, the device is a node on the LoRa Cap, configured for the
  user's region. Check it live with `meshtastic --host localhost` (TCP API on
  localhost:4403).
- A Cardputer ADV can run Meshtastic firmware as a second node. Flash it from a computer
  with `tools/adv-flash meshtastic` in the project repo (dry run by default).
- **SPI contention:** while `meshtasticd` runs it owns `/dev/spidev0.1`, so the `beam`
  app and the sub-GHz and LoRa Caps can't use the bus. Free it with
  `sudo systemctl stop meshtasticd` and start it again afterwards.

## Servers and secrets
- Server addresses and other plain settings: `~/.config/cp0/settings` (`NAME=value`),
  read in code with `cp0.setting("NAME")`. The user's own servers, if any, are described
  in `~/.pi/agent/AGENTS.md` and the `site` or `homelab` skills; look there before
  guessing a URL.
- Tokens: the user stores them by typing `/secret NAME` in your chat. Read them with
  `cp0.secret("NAME")`; `cp0-secret list` shows the names. Never print a secret or put
  one in code or a skill, and keep server secrets off the disk.

## Syncs (automatic, leave them alone)
- If `cp0-sync` is set up (systemd --user timer, about every 3 min), it uploads photos from
  `~/Pictures` and field recordings from `~/sounds/field/` to the user's servers. A ledger
  stops re-uploads after a server-side delete, so don't re-copy files by hand.
