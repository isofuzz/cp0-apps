#!/bin/sh
# Install cp0-notes on a CardputerZero over ssh.
#   apps/notes/install.sh     install or update the app, the outbox sync timer, the
#                             launcher entry, the device's notes drop key, and the
#                             vault reader's key and helper
# HOST is the ssh host (default: cardputer). The launcher entry goes in
# /usr/share/APPLaunch/applications and needs sudo: set SUDO_PW in the
# environment, or you'll be prompted on the device.
#
# The device keeps no copy of the vault: notes go to ~/notes-outbox and are
# shipped to the vault's write-only drop (`cardputer-drop`, homelab repo
# server side: docs/notes-server.md). Registering the device key there
# Optional: VAULT=user@host of a notes server plus DROP_CMD / READ_CMD, the commands that
# install the device's keys there as forced commands. Without them notes stay on the device.
#
# Reading goes the other way through `cardputer-read` (same folder), a forced
# command that can only list, read and search. Its key is ~/.ssh/cardputer-read
# on the device; the launcher's sandbox hides ~/.ssh, so the app asks the
# cp0-vault-read helper (a user socket in ~/.local/lib/cp0-vault-read, read-only
# to sandboxed apps), which holds the key. Nothing read is stored on the card.
set -e
HOST=${HOST:-cardputer}
VAULT=${VAULT:-}
DIR="$(cd "$(dirname "$0")" && pwd)"
DEST=.local/share/cp0-notes

ssh "$HOST" "mkdir -p $DEST/fonts ~/.local/bin ~/.config/systemd/user ~/notes-outbox && chmod 700 ~/notes-outbox"
scp -q "$DIR/cp0-notes" "$DIR/ui.py" "$DIR/reader.py" "$DIR/vaultread.py" "$DIR/cp0-notes-sync" \
  "$DIR/setup-drop" "$DIR/setup-read" "$DIR/types.json" "$HOST:$DEST/"
# The writing font is the handbook's Source Serif (OFL); without it the app uses the house mono.
F="$DIR/../handbook/fonts"
scp -q "$F/Serif-Regular.ttf" "$F/Serif-Semibold.ttf" "$F/Serif-Italic.ttf" "$F/Sans-Regular.ttf" \
  "$F/Sans-Bold.ttf" "$F/OFL.txt" "$HOST:$DEST/fonts/"
# The reader's helper lives where sandboxed apps can't change it (~/.local/lib is
# read-only in the launcher's sandbox), with its own copy of vaultread.py.
ssh "$HOST" "mkdir -p ~/.local/lib/cp0-vault-read && chmod 700 ~/.local/lib/cp0-vault-read"
scp -q "$DIR/cp0-vault-read" "$DIR/vaultread.py" "$HOST:.local/lib/cp0-vault-read/"
scp -q "$DIR/systemd/cp0-notes-sync.service" "$DIR/systemd/cp0-notes-sync.timer" \
  "$DIR/systemd/cp0-notes-sync.path" "$DIR/systemd/cp0-vault-read.socket" \
  "$DIR/systemd/cp0-vault-read@.service" "$HOST:.config/systemd/user/"
scp -q "$DIR/notes.desktop" "$HOST:/tmp/notes.desktop"
ssh "$HOST" "chmod +x $DEST/cp0-notes $DEST/cp0-notes-sync $DEST/setup-drop $DEST/setup-read \
    ~/.local/lib/cp0-vault-read/cp0-vault-read &&
  rm -f $DEST/setup-remote ~/.local/bin/cp0-notes-setup-remote &&
  ln -sf ~/$DEST/cp0-notes ~/.local/bin/cp0-notes &&
  ln -sf ~/$DEST/setup-drop ~/.local/bin/cp0-notes-setup-drop &&
  ln -sf ~/$DEST/setup-read ~/.local/bin/cp0-notes-setup-read &&
  systemctl --user daemon-reload &&
  systemctl --user enable --now cp0-notes-sync.timer cp0-notes-sync.path cp0-vault-read.socket >/dev/null"

if [ -n "$SUDO_PW" ]; then
  printf '%s\n' "$SUDO_PW" | ssh "$HOST" "sed -i \"s#@HOME@#\$HOME#g\" /tmp/notes.desktop && sudo -S -p '' install -m644 /tmp/notes.desktop /usr/share/APPLaunch/applications/notes.desktop && rm /tmp/notes.desktop"
else
  ssh -t "$HOST" "sed -i \"s#@HOME@#\$HOME#g\" /tmp/notes.desktop && sudo install -m644 /tmp/notes.desktop /usr/share/APPLaunch/applications/notes.desktop && rm /tmp/notes.desktop"
fi

# The device key may only run the server's write-only drop; the read key only its reader.
if [ -n "$VAULT" ] && [ -n "${DROP_CMD:-}" ]; then
  ssh "$HOST" "~/$DEST/setup-drop" | ssh -o BatchMode=yes -o ConnectTimeout=8 "$VAULT" "$DROP_CMD" \
    || echo "note: couldn't register the notes drop key on $VAULT; notes wait in ~/notes-outbox until it is"
fi
if [ -n "$VAULT" ] && [ -n "${READ_CMD:-}" ]; then
  ssh "$HOST" "~/$DEST/setup-read" | ssh -o BatchMode=yes -o ConnectTimeout=8 "$VAULT" "$READ_CMD" \
    || echo "note: couldn't register the read key on $VAULT; read says so until it is"
fi
ssh "$HOST" "~/.local/bin/cp0-notes status"
