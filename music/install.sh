#!/bin/sh
# Install jukebox (Navidrome/Subsonic player) on a CardputerZero over ssh.
#
#   HOST=cardputer apps/jukebox/install.sh
#
# Copies the app to ~/apps/jukebox, installs mpv (the audio engine) and runs
# `cp0-app install` to put it in the music folder on the home screen.
# Preview first, without a device:  tools/cp0-preview apps/jukebox --no-net
#
# Why mpv: about 3.8 MB plus a few small libraries, most already present via
# ffmpeg. It streams over HTTP and takes pause/seek/next/queue commands on a
# JSON IPC socket. The app starts it on demand and stops it on exit; there is
# no daemon. mpv buffers a few MB in RAM, so /tmp (a 32 MB tmpfs) and the disk
# stay untouched. Terminal players such as stmp or jellyfin-tui need a wide
# terminal, and mpg123/ffplay are MP3-only or can't be controlled externally.
#
# Needs sudo on the device for apt and the launcher. Set SUDO_PW to skip the
# prompt. The cp0 SDK (apps/sdk) must already be installed on the device.
set -eu
HOST=${HOST:-cardputer}
DIR="$(cd "$(dirname "$0")" && pwd)"

echo ">> installing mpv on $HOST"
if [ -n "${SUDO_PW:-}" ]; then
  printf '%s\n' "$SUDO_PW" | ssh "$HOST" "sudo -S -p '' apt-get install -y mpv"
else
  ssh -t "$HOST" "sudo apt-get install -y mpv"
fi

echo ">> copying app into ~/apps/jukebox"
ssh "$HOST" "mkdir -p ~/apps/jukebox"
scp -q "$DIR/main.py" "$DIR/run" "$DIR/cp0app" "$HOST:apps/jukebox/"
ssh "$HOST" "chmod +x ~/apps/jukebox/run ~/apps/jukebox/main.py"

echo ">> placing it on the home screen (music folder)"
ssh "$HOST" "~/.local/bin/cp0-app install jukebox --folder music -m 'jukebox: Navidrome music player'"

echo
echo ">> done. Now, on the device:"
echo "   add MUSIC_URL=https://your-server to ~/.config/cp0/settings"
echo "   cp0-secret set NAVIDROME_USER"
echo "   cp0-secret set NAVIDROME_PASS"
echo "   then open music/ -> jukebox"
