# jukebox: install and test

A music player for a Navidrome server, or any server with the Subsonic API.
GUI cp0 app.

## 0. Preview without a device
```
tools/cp0-preview apps/jukebox --no-net          # menus and now-playing, with sample data
tools/cp0-preview apps/jukebox --no-net wait:1 down enter wait:1 enter wait:1 enter wait:2 esc esc esc
```
Frames are written to `out/jukebox-*.png` (the last one is `out/jukebox.png`).

## 1. Install on the device
The cp0 SDK (`apps/sdk`) has to be installed first. From a computer that can
ssh to the device:
```
HOST=cardputer SUDO_PW='<device sudo password>' apps/jukebox/install.sh
```
This installs mpv with apt, copies the app into `~/apps/jukebox` and runs
`cp0-app install jukebox --folder music`, which puts it in the `music/` folder.
Nothing else on the device changes.

## 2. Server and login (on the device)
Add the server address to `~/.config/cp0/settings`:
```
MUSIC_URL=https://music.example.com
# only if the server uses a self-signed or private-CA certificate:
MUSIC_VERIFY_TLS=0
```
Then store your Navidrome username and password. Subsonic logs in with the
account password, so there is no separate token to create. Type these in a
terminal on the device; the value is hidden as you type:
```
cp0-secret set NAVIDROME_USER
cp0-secret set NAVIDROME_PASS
```
Keep the password out of the repo.

## 3. Smoke test (on the device)
Home screen → `music/` → **jukebox**:
1. Pick **recently added**, open an album and choose **play all**.
2. You should hear audio from the speaker (or the 3.5 mm jack), and the
   now-playing screen should show the title, a moving progress bar and
   `playing`.
3. `space` pauses and resumes, `n`/`b` skip, `f`/`d` seek, `esc` goes back, and
   `esc` again quits. After quitting, `pgrep -a mpv` should print nothing.

"No music server set" means `MUSIC_URL` is missing. "No Navidrome login set"
means step 2's secrets are missing. If it says "could not reach the server",
try `curl https://<your server>/rest/ping.view` from the device.
