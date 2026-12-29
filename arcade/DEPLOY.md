# arcade: install and test

A RomM browser that launches games in RetroArch. GUI cp0 app. Only NES, Game
Boy and Game Boy Color are enabled for now. Not yet tested on the device.

## 0. Preview without a device
```
tools/cp0-preview apps/arcade --no-net           # platform list -> game -> download -> launch
tools/cp0-preview apps/arcade --no-net wait:1 enter wait:1 enter wait:1 enter wait:2
```
In the preview the launch step prints `cp0: would exec: ... retroarch ...`
instead of starting it. Frames are written to `out/arcade-*.png` (the last one
is `out/arcade.png`).

## 1. Install on the device
The cp0 SDK (`apps/sdk`) has to be installed first. From a computer that can
ssh to the device:
```
HOST=cardputer SUDO_PW='<device sudo password>' apps/arcade/install.sh
```
This installs retroarch, libretro-nestopia (NES), libretro-gambatte (GB/GBC)
and libretro-core-info with apt (about 32 MB), copies the app into
`~/apps/arcade`, copies `arcade.cfg` to `~/.config/retroarch/arcade.cfg`, and
runs `cp0-app install arcade --folder tools`.

To add GBA, SNES, Genesis, SMS or PC Engine later, add the packages to `CORES=`
in install.sh and uncomment the matching slugs in the `HEAVIER` block of
`main.py`.

## 2. Server and login (on the device)
Add the server address to `~/.config/cp0/settings`:
```
ARCADE_URL=https://romm.example.com
# only if the server uses a self-signed or private-CA certificate:
ARCADE_VERIFY_TLS=0
```
Then store the login of a RomM account (RomM has no self-registration, so an
admin has to create it). Type these in a terminal on the device:
```
cp0-secret set ROMM_USER
cp0-secret set ROMM_PASS
```

## 3. First test on the device: video
The internal screen is a `panel-mipi-dbi-spi` panel (fb0) with no GPU scanout,
so check RetroArch's video driver before anything else. Start it with no ROM:
```
retroarch --config ~/.config/retroarch/arcade.cfg
```
- If the RetroArch menu appears on the panel, press Esc to quit and go to step 4.
- If the panel stays black, edit `~/.config/retroarch/arcade.cfg` and change
  `video_driver` from `sdl2` to `gl`, then to `sdl1`, retrying each time.
- If none of them draw to the panel, RetroArch can't be used as is. The
  fallback would be a small libretro frontend that writes to /dev/fb0.

## 4. Smoke test (on the device)
Home screen → `tools/` → **arcade** → **browse & play**:
1. Pick **Game Boy** (the smallest and fastest core), then a game.
2. You should see a download progress bar, then `launching...`, then the game
   fills the screen.
3. Default controls (change them in arcade.cfg): D-pad W/A/S/D, B=K, A=L,
   Start=Enter, Select=Space, L/R=Q/P. Esc quits to the home screen.
4. Open arcade again and choose **downloads / free space**. It shows how much
   space the cached ROMs use and can delete them.

"No RomM server set" means `ARCADE_URL` is missing. "No emulator core" means
the game's platform isn't one of the enabled NES/GB/GBC cores.
