#!/bin/sh
# Deploy piano to the CardputerZero: ~/.local/share/piano/{piano,assets,data}
# plus a launcher entry (needs sudo: set SUDO_PW or you'll be prompted).
# Replaces the stock piano.desktop with ours. Only copies files; no restart.
set -e
APP=piano
HOST=${HOST:-cardputer}
DEST=.local/share/$APP
DIR="$(cd "$(dirname "$0")" && pwd)"
test -s "$DIR/build/$APP" || { echo "no build/$APP; run build-cp0.sh" >&2; exit 1; }
ssh "$HOST" "mkdir -p ~/$DEST/assets ~/$DEST/data"
scp -q "$DIR/build/$APP" "$HOST:$DEST/$APP.new"
COPYFILE_DISABLE=1 tar --no-mac-metadata -C "$DIR/assets" -cf - . | ssh "$HOST" "tar -C ~/$DEST/assets -xf -"
ssh "$HOST" "mv ~/$DEST/$APP.new ~/$DEST/$APP"
TMP=$(mktemp)
cat > "$TMP" <<DESK
[Desktop Entry]
Name=piano
Exec=@HOME@/$DEST/$APP
Terminal=false
Type=Application
DESK
scp -q "$TMP" "$HOST:/tmp/$APP.desktop"; rm -f "$TMP"
if [ -n "$SUDO_PW" ]; then
  printf '%s\n' "$SUDO_PW" | ssh "$HOST" "sed -i \"s#@HOME@#\$HOME#g\" /tmp/$APP.desktop && sudo -S -p '' install -m644 /tmp/$APP.desktop /usr/share/APPLaunch/applications/$APP.desktop && rm /tmp/$APP.desktop"
else
  ssh -t "$HOST" "sed -i \"s#@HOME@#\$HOME#g\" /tmp/$APP.desktop && sudo install -m644 /tmp/$APP.desktop /usr/share/APPLaunch/applications/$APP.desktop && rm /tmp/$APP.desktop"
fi
echo "installed"
