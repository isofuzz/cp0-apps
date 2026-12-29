#!/bin/sh
# Install the tailscale app on a CardputerZero over ssh.
# HOST is the device's ssh host; SUDO_PW is needed to add the launcher entry.
set -e
HOST=${HOST:-cardputer}
DIR="$(cd "$(dirname "$0")" && pwd)"
ssh "$HOST" "mkdir -p ~/.local/bin"
scp -q "$DIR/cp0-tailscale" "$HOST:.local/bin/cp0-tailscale"
scp -q "$DIR/tailscale.desktop" "$HOST:/tmp/tailscale.desktop"
ssh "$HOST" "chmod +x ~/.local/bin/cp0-tailscale"
printf '%s\n' "$SUDO_PW" | ssh "$HOST" "sed -i \"s#@HOME@#\$HOME#g\" /tmp/tailscale.desktop && sudo -S -p '' install -m644 /tmp/tailscale.desktop /usr/share/APPLaunch/applications/tailscale.desktop && rm /tmp/tailscale.desktop"
