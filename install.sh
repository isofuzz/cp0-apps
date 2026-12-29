#!/bin/sh
# Install the cp0 apps + SDK. Run it ON the CardputerZero (stock M5 OS, Gh0st or doodad):
#
#   git clone --recurse-submodules https://github.com/isofuzz/cp0-apps ~/apps && sh ~/apps/install.sh
#
# It installs the SDK for your user, a small root helper that adds apps to the
# launcher menu (it asks for your sudo password once), and a starter settings file.
# Nothing else is changed. Then: `cp0-app list` and `cp0-app install <name>`.
#
# Re-run it after `git -C ~/apps pull` to update the SDK. Safe to run twice.
set -eu

APPS=${APPS:-$HOME/apps}
REPO=${REPO:-https://github.com/isofuzz/cp0-apps.git}
CFG=$HOME/.config/cp0

say() { printf '\n== %s\n' "$1"; }

if [ ! -d "$APPS/.git" ]; then
  say "cloning the apps into $APPS"
  git clone --recurse-submodules "$REPO" "$APPS"
fi
cd "$APPS"

say "SDK (python module, C header, fonts, cp0-app)"
SITE=$(python3 -c 'import site; print(site.getusersitepackages())')
mkdir -p "$SITE" "$HOME/.local/bin" "$HOME/.local/share/cp0/fonts" "$HOME/.local/share/cp0/c" "$CFG"
chmod 700 "$CFG"
cp sdk/python/*.py "$SITE/"
cp sdk/fonts/*.ttf "$HOME/.local/share/cp0/fonts/"
cp sdk/c/cp0.h sdk/c/cp0_font.h "$HOME/.local/share/cp0/c/"
rm -rf "$HOME/.local/share/cp0/templates"
cp -r sdk/skill/templates "$HOME/.local/share/cp0/templates"
chmod +x "$HOME"/.local/share/cp0/templates/*/run
install -m 755 sdk/bin/cp0-app sdk/bin/cp0-secret "$HOME/.local/bin/"
cp sdk/settings.toml "$HOME/.local/share/cp0/settings.toml" 2>/dev/null || true

say "settings"
if [ ! -e "$CFG/settings" ]; then
  cp settings.example "$CFG/settings"
  echo "wrote $CFG/settings (all optional; edit what you use)"
else
  echo "kept your $CFG/settings"
fi
mkdir -p "$CFG/tokens" "$CFG/settings.d" && chmod 700 "$CFG/tokens"
echo "see what an app can use: cp0-app settings <name>; change one: cp0-app set NAME value"

say "launcher helper (needs sudo once)"
# cp0-app-register only writes one validated .desktop file into the launcher's menu.
# The sudoers rule allows exactly that helper, nothing else.
TMP=$(mktemp)
echo "$(id -un) ALL=(root) NOPASSWD: /usr/local/sbin/cp0-app-register" > "$TMP"
sudo sh -c "install -o root -g root -m 755 sdk/root/cp0-app-register /usr/local/sbin/cp0-app-register &&
  visudo -cf '$TMP' >/dev/null && install -o root -g root -m 440 '$TMP' /etc/sudoers.d/cp0-app"
rm -f "$TMP"

case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *)
  echo; echo "add ~/.local/bin to your PATH (e.g. in ~/.profile) to use cp0-app";; esac
say "done"
echo "next: cp0-app list            # every app and whether it's on your home screen"
echo "      cp0-app install <name>  # put one on the home screen"
