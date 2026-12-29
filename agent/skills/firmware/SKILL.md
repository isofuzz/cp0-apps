---
name: firmware
description: Write, build (remotely), flash and debug Arduino-style firmware for a board plugged into the CardputerZero (ESP32, XIAO, RP2040/Pico, nRF52, SAMD, AVR). Use for "make the board do X", "flash this", "read the serial", "what pins does this board have".
---

# Firmware for a plugged-in board

The `flasher` app (hardware folder) has its own firmware agent with this same loop; for
anything bigger than a quick job, suggest the user opens it (projects are shared).
Projects live in `~/firmware/<name>/` (`<name>.ino` + `project.json`); start one with
`cp0-fw new NAME [--fqbn F]`, then `cd` into it (or pass the name to each command).
The Cardputer never compiles: a build server does (gpu-box, a second host as backup).

## Tools: `cp0-fw` (bash, timeout 120 s; plain text out)
- `cp0-fw detect`: what's plugged in (USB id, name, family, port, fqbn_guess, usb_mode).
- `cp0-fw info`: an ESP32's exact chip. `cp0-fw boards`: boards that can be built.
- `cp0-fw set --fqbn F` / `--libs "Lib A,Lib B"` / `--baud N` / `--about "6 words"`.
- `cp0-fw pins`: the board's real pin numbers (read from its core) and board notes.
- `cp0-fw datasheet PART --find "i2c address" --find "chip id"`: a part's datasheet
  (`cp0-tool pdf` finds it); no --find = its section map.
- `cp0-fw lib WORDS|Header.h`: exact Arduino library names for `--libs`.
- `cp0-fw build`: compile; on failure each error with file:line, the code around it,
  a hint, and the tries left. `cp0-fw loop`: the tries so far.
- `cp0-fw run --yes --seconds 6`: build + flash + read serial. `cp0-fw monitor --seconds 6`.

## The loop
1. Board: no fqbn -> `cp0-fw detect` (fqbn_guess, or `cp0-fw info` for ESP32s: assume
   the XIAO with that chip). Nothing plugged in and no board named: ask which.
2. Facts first: `cp0-fw pins`; for a part, `cp0-fw datasheet PART --find ...` (address,
   ID register, the registers needed). Don't guess them.
3. Write the smallest sketch; print a few lines on Serial.
4. `cp0-fw build`; fix the FIRST error (and other obvious ones) with the edit tool;
   build again. "SAME ERRORS AS THE LAST TRY" = change approach (library API, example,
   search the error). "STOP" / "NOT BUILT" = out of tries (5 per request): reply
   "Stuck: ... Tried: ... Next: ...".
5. Builds: with a board plugged in, `cp0-fw run --yes` and check serial; else say it compiles.

## Rules
- `usb_mode` not `host`: "Slide USB-SW (left side) to Host, then reboot."
- Only flash the plugged-in board with this project's firmware; never erase or write
  eFuses / bootloaders unless asked.
- UF2 boards missing after a flash: double-tap reset (nRF52/SAMD), hold BOOT while
  plugging in (RP2040). XIAO nRF52840: `#include <Adafruit_TinyUSB.h>` first.
- XIAO LEDs are active LOW. Ask once which pin a button/sensor/strip is on.
- Reply in at most 3 short lines: Done / Saw / Next (or Stuck / Tried / Next).
