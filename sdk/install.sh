#!/bin/sh
# Deploy the cp0 app toolkit to the CardputerZero: Python module, C header, fonts,
# templates, cp0-app / cp0-secret, the root register helper + its sudoers rule, and
# the cp0-app skill for pi. Needs SUDO_PW.
set -e
HOST=${HOST:-cardputer}
DIR="$(cd "$(dirname "$0")" && pwd)"
SITE=.local/lib/python3.13/site-packages
ssh "$HOST" "mkdir -p ~/$SITE ~/.local/share/cp0/fonts ~/.local/share/cp0/c ~/.local/bin ~/apps ~/.config/cp0 ~/.pi/agent/skills && chmod 700 ~/.config/cp0 && rm -rf ~/.local/share/cp0/templates ~/.pi/agent/skills/cp0-app"
scp -q "$DIR"/python/*.py "$HOST:$SITE/"   # cp0, cp0widgets + shared peripheral drivers (mt7612u, ...)
scp -q "$DIR"/fonts/*.ttf "$HOST:.local/share/cp0/fonts/"
scp -q "$DIR/c/cp0.h" "$DIR/c/cp0_font.h" "$HOST:.local/share/cp0/c/"
scp -qr "$DIR/skill/templates" "$HOST:.local/share/cp0/templates"
scp -q "$DIR/bin/cp0-app" "$DIR/bin/cp0-secret" "$HOST:.local/bin/"
ssh "$HOST" "mkdir -p ~/.pi/agent/skills/cp0-app && chmod +x ~/.local/bin/cp0-app ~/.local/bin/cp0-secret ~/.local/share/cp0/templates/*/run"
scp -q "$DIR/skill/SKILL.md" "$DIR/skill/building.md" "$HOST:.pi/agent/skills/cp0-app/"
# Root files go through private temp dirs (never a fixed /tmp name) and any failure
# stops the script before "installed".
TMP=$(ssh "$HOST" 'mktemp -d')
scp -q "$DIR/root/cp0-app-register" "$HOST:$TMP/cp0-app-register"
printf '%s\n' "$SUDO_PW" | ssh "$HOST" "rc=0; sudo -S -p '' sh -ec '
  t=\$(mktemp -d); trap \"rm -rf \$t\" EXIT
  install -o root -g root -m 755 $TMP/cp0-app-register /usr/local/sbin/cp0-app-register
  echo \"\$SUDO_USER ALL=(root) NOPASSWD: /usr/local/sbin/cp0-app-register\" > \$t/sudoers
  visudo -cf \$t/sudoers
  install -o root -g root -m 440 \$t/sudoers /etc/sudoers.d/cp0-app' || rc=\$?; rm -rf $TMP; exit \$rc"
echo installed
