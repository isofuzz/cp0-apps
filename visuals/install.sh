#!/bin/sh
# screen app deps: pygame (SDL2, already on the system) drives both the offscreen
# render and the HDMI/KMSDRM output. Idempotent; safe to re-run.
set -e
if ! python3 -c "import pygame" 2>/dev/null; then
    sudo apt-get install -y python3-pygame
fi
echo "screen: deps ok ($(python3 -c 'import pygame; print("pygame", pygame.version.ver)'))"
