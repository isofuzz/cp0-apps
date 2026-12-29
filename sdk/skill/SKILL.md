---
name: cp0-app
description: Make, change, test and install apps for the CardputerZero's home screen (games, tools, dashboards, players, emulators). Use whenever the user asks for an app, a tool "on the cardputer", or to change one you made.
---

# Making CardputerZero apps

Apps live in `~/apps/<name>/` and are managed with `cp0-app`. You can do the whole thing yourself: create, write, test, install, fix.

**Building an app for a new peripheral (sensor / radio / tool)?** Read `building.md` next to this file: it has copy-paste app skeletons (backend plus a thin UI, with a FAKE fallback so they preview off-device), the `cp0widgets` visual-component library, and integration recipes for I2C/Grove, SPI caps, USB-serial, IR and RTL-SDR, with the device gotchas.

## Workflow
1. `cp0-app new <name> --kind python --folder <folder> --label "<Label>"`
   - name: lower-case slug. Label: what the home screen shows, 24 chars max.
   - Kinds: `python` (default, use for almost everything), `c` (speed: games, emulators, audio synthesis), `terminal` (plain input()/print() text app).
   - Folders (`cp0-app folders`): `music`, `radio`, `homelab` (talks to your home server), `tools` (default / everything else). Pick the one that fits.
2. Write the code in `~/apps/<name>/main.py` (or `main.c`). Start from the template the command made.
3. Test without the screen: `cp0-app test <name> down down enter wait:2 esc`
   - It prints the text on every frame that changed, with (x,y) positions, plus any traceback.
   - It also saves the last frame to /tmp/cp0-<name>.png.
   - Fix until it runs and quits cleanly. Always test the Esc path.
4. `cp0-app install <name> -m "<what changed>"`: the app appears in its folder within a second or two, and the change is committed and pushed to Gitea.
5. Tell the user where it is (e.g. "tools/ → status") and the keys.

Other commands:
- `cp0-app list`
- `cp0-app remove <name> [--delete]`
- `cp0-app log <name>`: shows its stderr after the user ran it. Read this when they say it crashed.
- `cp0-app shot`: saves the live screen.

Don't run apps for real over the launcher yourself. The user starts them from the home screen.

## Version control
- `~/apps` is a git clone of cp0-apps. With `APPS_GIT_SAVE=1` in `~/.config/cp0/settings`, `cp0-app install`/`remove` commit (and push, if a remote is set) for you; write a real `-m` message. Otherwise commit yourself.
  - To look back, use `git -C ~/apps log --oneline -- <name>`. To undo, use `git -C ~/apps checkout <rev> -- <name>`, then reinstall.
- The toolkit (`~/apps/sdk`) and the agent setup (`~/apps/agents`) are in the same clone. The launcher source isn't on the device; it lives in the doodad repo. Changes to the toolkit or the launcher are made from a computer; tell the user what you'd change.

## The device
- Screen: 320x170. Keep text ≥ 11 px (15 px default, 13 for dense lists); 6 rows of a list fit.
- Base keyboard keys: letters, digits, Del (backspace), Enter, Space, Tab, Esc, Shift, Ctrl, Alt. There are no arrow keys and no punctuation on the base layer.
  - **Arrows** are Fn+f / Fn+z / Fn+x / Fn+c, arriving as `up` / `left` / `down` / `right`. Menus also accept plain `f`/`x` (up/down) when no typing is needed.
  - **Fn+1..0** are F1..F10. Fn+q is `play`, Fn+w/e are `prev`/`next`.
  - **Sym+letter** types punctuation; the toolkit maps it, so `k.ch` is already '-', '/', '?' and so on.
- Shift+letter gives a capital (`k.ch`).
- Esc quits every app; holding Esc for half a second force-quits. Fn volume and brightness keys are handled for you.
- A quit app must be fully gone: no background processes or servers, nothing left running.
- 350 MB RAM total and a slow 4-core A53. Keep apps small, and redraw only after keys or changed data (`app.keys()` waits for you).
- Python 3.13 has PIL, numpy and requests. gcc/make are installed, along with the libpulse, alsa, curl and evdev headers. There's no sudo, so no apt. If something is missing, `python3 -m pip install --user <pkg>` (the venv module works too); ask the user before big downloads.

## Python toolkit: `import cp0` (source: ~/.local/lib/python3.13/site-packages/cp0.py)
```python
app = cp0.App("name", fps=20)
while app.running:                    # becomes False on Esc / SIGTERM
    for k in app.keys():              # k.name: 'a' '5' 'enter' 'del' 'space' 'tab' 'up' 'f3' 'play' '?'..., k.ch, k.shift
        ...
    app.clear(); app.title("Name", right="status"); app.text(x, y, s, size=15, color=cp0.WHITE, bold=False, align="left|center|right", width=None)
    app.rect(x, y, w, h, color, fill=None); app.line(...); app.image(pil_or_path, x, y); app.draw  # raw PIL ImageDraw
    app.hint("enter open  esc quit"); app.show()
```
- **Arrows without Fn:** bare `f` `x` `z` `c` arrive as `up` `down` `left` `right`, as on the home screen, so handle only the arrow names. Don't give those four letters other jobs; pick other keys. Only an app whose letters are typed or played (a calculator, a piano) sets `cp0.App("name", letter_arrows=False)`, and then all four stay letters and Fn gives the arrows. A screen that takes typed text reads `app.keys(raw=True)`; `app.input()` already does.
- **Ready-made screens** (blocking, they return values):
  - `app.menu(items, title)` → index or None
  - `app.input(prompt, default, secret=False)` → str or None
  - `app.message(long_text, title, keys=[(key, what), ...])`: also the **? help page**. House rule (the user, 2026-12-21): every app with hotkeys shows them FIRST on its ? page via `keys=`, in the same order as the hint line, then the explanation as `long_text`. Key names: `enter`, `space`, `del`, `tab`, `up/down`, `left/right`, or the letter; lowercase verbs for what it does ("scan and stop on voice"). Don't list `?` and `esc` unless they do something special, and don't repeat the key list in the prose. Screens with their own keys get their own list (a dict of mode -> keys works well).
  - `app.busy("loading...")`
- **Helpers:**
  - `app.wrap(text, width, size)` → lines
  - `app.text_width(s, size)`
- **Network without freezing the UI:** `job = app.background(fn, *args)`, then check `job["done"]`, `job.get("result")` and `job.get("error")` in the loop.
- **HTTP:**
  - `cp0.fetch(url, token="NAME", method="GET", json=None)` → requests.Response
  - `cp0.fetch_json(url, token=...)`
  - The token is sent as `Authorization: Bearer <secret>`; change it with `auth_header=` / `auth_scheme=`.
- **Sound:** `cp0.play(path)`, `cp0.tone(freq, ms)`, `cp0.stop_sounds()`. For streams, run `pw-play`/`pw-cat` via subprocess and kill it on exit.
- **A player whose sound goes on behind other apps** and with the screen dark: the shell freezes every app it sends behind, children included, unless the app speaks the shell link and its `cp0app` says `background=true` (copy `news/link.py` and its `NewsApp`). Register with `sudo cp0-app-register add <name>`.
- **Colours:** `cp0.BLACK WHITE DIM MID ACCENT GOOD BAD WARN`.
- **House style:** black background, white text, dim grey hints, lower-case labels, one accent colour at most, no decorations.

## Visual components: `import cp0widgets` (source: ~/.local/lib/python3.13/site-packages/cp0widgets.py)
Ready-made house-style (pure B/W) widgets, each taking the `cp0.App` first. Use instead of hand-drawing charts. Full details + skeletons in `building.md`.
- `big_number(app, x, y, value, unit=, label=)` · `meter(app, x, y, w, frac, label=, value=)` · `sparkline(app, pts, x, y, w, h)`
- `compass(app, cx, cy, r, bearing)` · `radar(app, points, sweep=, sel=)` · `chips(app, [(label, present)...])`
- `log_view(app, entries, scroll)` (scrolling message/log list) · `ctext(app, cx, cy, s)` (centred text)
- Preview them all: `CP0_HEADLESS=1 python3 -c "import cp0widgets; cp0widgets._demo()"`.

## C toolkit: `cp0.h` (made by `--kind c`, read the header comment)
- Draw into `cp0_fb[y][x]` (RGB565), then call `cp0_present()`.
- Input: call `cp0_key()` in a loop every frame; `cp0_held(CP0_LEFT)` gives held keys for games.
- Text: `cp0_text(x, y, s, color, scale)` uses an 8x15 font.
- Images: `cp0_blit_fit(src, w, h)` scales an emulator frame to fit.
- Audio: build with `-DCP0_AUDIO -lpulse-simple -lpulse`, then call `cp0_audio_open/write`. Write audio from a thread, or pace the main loop by it.
- Same headless test: `cp0-app test` builds with make first.
- To port existing C code (e.g. an emulator core), vendor its source into the app folder, replace its video/input/audio layer with cp0.h calls and keep the Makefile simple. Build it with `make` on the device: it's slow, so use `make -j2`.

## Talking to a server
- `cp0.fetch` checks TLS certificates against the system CA store, so a private CA installed there is trusted.

### Settings: per-person values (server URLs, not secrets)
- Never hardcode anyone's host or address in an app. Read it with `cp0.setting("NAME", default=None)`, which checks the env var `CP0_NAME` first, then `NAME=value` lines in `~/.config/cp0/settings`.
- Use UPPER_SNAKE names prefixed by the app: `TODO_URL`, `SPEND_URL`, `MUSIC_URL`.
  ```python
  url = cp0.setting("TODO_URL")
  if not url:
      app.message("set TODO_URL in\n~/.config/cp0/settings", title="todo")
      return
  ```
- When a setting is unset, show a short screen like `set TODO_URL in ~/.config/cp0/settings` and don't crash. A CLI should exit 2 with that message on stderr.
- Never hardcode a home place or coordinates either (not in code, comments, help or sample data). Position = the gpsd fix, else `cp0.location()` (the `LOCATION=lat,lon[,alt_m]` setting) -> `{lat, lon, alt}` or None; with neither, say "no location". Sample/FAKE data uses a neutral or public place.

### Secrets: tokens
- Many APIs need a token. The device has none until the user adds one:
  1. Tell them exactly which token to create and where (the service's settings page), and the name to store it under, e.g. `romm`.
  2. They store it with `cp0-secret set romm` (typed on the device, hidden, never shown to you).
  3. In code: `cp0.fetch_json(url, token="romm")` or `cp0.secret("romm")`.
- Never print a secret, put one in code, or ask the user to paste one into the chat.
- Default to read-only. An app that changes or deletes server data must confirm on screen first.
- An active security app (one that transmits, injects, spoofs, jams, or cracks) calls `app.authorize("what happens", pair="its defensive twin")` before the first active step, puts `cp0.AUTHORIZED_USE` in its `?` help, keeps the real action behind the driver's `cp0.HEADLESS` guard, and names its defensive twin. See `docs/responsible-use.md`.
- Downloads (ROMs, music): store them under `~/apps/<name>/data/` and show progress. The SD card has about 20 GB free.

## Checklist before you say it's done
- `cp0-app test` passes. Its output shows the screens you expect, and Esc exits with code 0.
- Network errors show a message on screen; they don't crash the app or leave it blank.
- The keys are listed on the hint line, and they're keys that exist (see above).
- `cp0-app install` succeeded. Tell the user the folder, the label and the keys in 2-3 short lines.
