#!/bin/sh
# Install arcade (RomM browser and RetroArch launcher) on a CardputerZero over ssh.
#
#   HOST=cardputer apps/arcade/install.sh
#
# Copies the app to ~/apps/arcade, installs RetroArch with a small set of
# libretro cores and the RetroArch config, and runs `cp0-app install` to put it
# in the tools folder on the home screen.
# Preview first, without a device:  tools/cp0-preview apps/arcade --no-net
#
# Disk use (on the rootfs, not /tmp): retroarch ~26 MB, nestopia (NES) ~5.4 MB,
# gambatte (GB/GBC) ~0.35 MB, core-info ~0.5 MB. About 32 MB in total.
#
# To add more systems, append their packages to CORES below and uncomment the
# matching slugs in main.py (the HEAVIER block):
#   GBA  libretro-mgba ~3.0    SNES libretro-snes9x ~2.3
#   Genesis/SMS/GG libretro-genesisplusgx ~5.8    PCE libretro-beetle-pce-fast ~0.4
# PSX, N64 and PSP are not offered: too heavy for a 1 GHz A53 with no GPU scanout.
#
# Needs sudo. Set SUDO_PW to skip the prompt. The cp0 SDK must already be on
# the device.
set -eu
HOST=${HOST:-cardputer}
DIR="$(cd "$(dirname "$0")" && pwd)"
CORES="retroarch libretro-core-info libretro-nestopia libretro-gambatte"

echo ">> installing RetroArch + cores on $HOST"
if [ -n "${SUDO_PW:-}" ]; then
  printf '%s\n' "$SUDO_PW" | ssh "$HOST" "sudo -S -p '' apt-get install -y $CORES"
else
  ssh -t "$HOST" "sudo apt-get install -y $CORES"
fi

echo ">> copying app into ~/apps/arcade + RetroArch config"
ssh "$HOST" "mkdir -p ~/apps/arcade ~/.config/retroarch"
scp -q "$DIR/main.py" "$DIR/run" "$DIR/cp0app" "$DIR/.gitignore" "$HOST:apps/arcade/"
scp -q "$DIR/arcade.cfg" "$HOST:.config/retroarch/arcade.cfg"
ssh "$HOST" "chmod +x ~/apps/arcade/run ~/apps/arcade/main.py"

echo ">> placing it on the home screen (tools folder)"
ssh "$HOST" "~/.local/bin/cp0-app install arcade --folder tools -m 'arcade: RomM browser + RetroArch launcher'"

echo
echo ">> done. Now, on the device:"
echo "   add ARCADE_URL=https://your-romm-server to ~/.config/cp0/settings"
echo "   cp0-secret set ROMM_USER"
echo "   cp0-secret set ROMM_PASS"
echo "   then test the video path (see the top of arcade.cfg):"
echo "   retroarch --config ~/.config/retroarch/arcade.cfg   # does the panel show a picture?"
echo "   if it stays black, change video_driver in arcade.cfg (sdl2, then gl, then sdl1)"
echo "   then open tools/ -> arcade and try a GB or NES game first"
