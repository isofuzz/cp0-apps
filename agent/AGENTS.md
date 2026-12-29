# This device: M5Stack CardputerZero

You're running on a pocket Linux computer, not a workstation. Keep everything small.

## Hardware and limits
- Raspberry Pi CM0 (4x Cortex-A53 at 1 GHz), about 414 MB RAM with zram swap, 32 GB microSD, Debian 13 arm64,
  running on Doodad, an OS fork of Gh0st (github.com/therezor/CardPuterZeroOS).
- Screen 320x170. You usually answer in the agent app's chat (about 38 characters x 6 lines visible; the user
  scrolls with Fn+F / Fn+X); the old text chat `cp0-pi` shows about 40 x 9. Either way, keep output short.
- Keyboard: letters, digits, Space, Enter, Tab, Esc, Del, Shift, Ctrl, Alt, Sym, Fn. There are no punctuation
  keys: punctuation needs Sym, and the arrows are Fn+F/Z/X/C. Fn, Ctrl and Shift are sticky (tap, then the key).
  Apps you make should use plain letter and digit keys only.
- Other built-in hardware: IR, mic and speaker, battery, camera and IMU.
- You already use about 100-130 MB. Don't run builds or servers that need hundreds of MB:
  no Electron, no big npm installs, no Docker. Prefer Python stdlib, shell, or small C.

## Making launcher apps
- The home screen is the Gh0st shell: a 3x3 grid with apps grouped in folders (`cp0-app folders` lists the defaults).
- An app is a `.desktop` file in `/usr/share/APPLaunch/applications/`. Writing there needs sudo; if sudo asks
  for a password, ask the user to run that step and never guess the password.
  ```
  [Desktop Entry]
  Name=myapp
  Exec=/home/<user>/.local/bin/myapp
  Terminal=true      # runs inside the Gh0st terminal
  Type=Application
  ```
  `Exec` needs an absolute path. The app shows up within seconds. Put scripts in `~/.local/bin`. To put it in
  a folder, set `gh0st.app.myapp_desktop.folder` in `~/.config/cardputerzero/config.json` (nested JSON).
- Apps run in a sandbox: no ~/.ssh, no sudo, and ~/.local/bin is read-only. A terminal app (Terminal=true) runs
  inside the terminal, which is not sandboxed.
- Python 3.13 is the easy path for terminal apps. Examples: `~/.local/bin/cp0-wiki`,
  `~/.local/bin/cp0-tailscale`. The C/Python toolkit is `cp0-app` (see its skill).
- Don't restart the shell (`gh0st.service`): it locks the screen. Docs: `/usr/share/doc/gh0st` if present,
  else github.com/therezor/CardPuterZeroOS/tree/main/docs (apps.md, sdk.md).

## Notes
- The device holds no copy of the notes vault. New notes go to a write-only outbox, `~/notes-outbox`
  (vault paths, e.g. `Ideas/x.md`), and `cp0-notes sync` (systemd --user timer) ships it when online.
- Add notes with `cp0-notes new idea|dream|log --title ... --body ...` so the format matches. A file an app
  puts under `~/notes-outbox/<vault path>` lands in the vault as a new note (a name clash becomes
  `name (cardputer).md`; nothing on the vault is ever overwritten).
- Writing to a given note ("add this under Research/x/specs.md"), reading or searching notes: the `notes` skill
  (`cp0-vault`). Local turns reach the whole vault; cloud-model turns only Research/ (enforced on the vault).

## Network and servers
- Server addresses and other plain settings live in `~/.config/cp0/settings` (`NAME=value` lines; apps read
  them with `cp0.setting("NAME")`). Tokens are separate: `cp0-secret`.
- The user's own network, servers and kit, if they described them, are in `~/.pi/agent/AGENTS.md` and the
  `site` skill.
- LLMs run remotely, so the device only runs the agent loop.

## Style
- Make small, self-contained changes and explain them briefly. Ask before deleting anything outside ~/scratch.

<!-- cp0-agents-install: this copy of apps/agents/AGENTS.md is replaced on reinstall; edit the source (cp0-skill edit device) -->
