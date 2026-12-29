---
title: UART
sub: Serial consoles, baud rates and the four pads on a board
kit: Tigard (FT2232H), jumper wires, multimeter
apps: tigard
see: logic-levels, logic-analyzers, flash-chips
facts:
  Wires: TX, RX and ground, TX to RX
  Frame: start bit, 5–9 data bits, stop bit
  Common: 115200 8N1 for consoles
  On boards: 3.3 V or 1.8 V logic
  RS-232: ±3 to ±15 V, inverted
---
A UART, a universal asynchronous receiver-transmitter, turns bytes into a stream of bits on one wire and back again. It is the oldest serial interface still in common use, and the one makers most often leave on a finished board. Routers, IP cameras, printers, smart plugs and set-top boxes print their boot messages to a UART console whether or not anyone is listening.

## No clock wire

The two ends share no clock. They agree in advance on a bit rate, the baud rate, and each byte carries its own timing. The line rests high, a state called mark, a term inherited from telegraphy. To send a byte the transmitter pulls the line low for one bit time: the start bit. The receiver, which has been waiting for that falling edge, counts half a bit to reach the middle of the start bit and then samples once per bit period. Data bits follow, least significant first, then an optional parity bit, then a stop bit at the idle level.

![One 8N1 frame: the letter A, least significant bit first](uart-frame.png)

Because the receiver resynchronises on every start bit, the two clocks only need to agree to within a few percent over the ten or so bits of a frame. The usual setting is written 8N1: eight data bits, no parity, one stop bit, so each byte costs ten bit times. At 115200 baud a bit lasts 8.68 µs and the line moves 11,520 bytes per second. A receiver set to the wrong rate still sees start bits, so it prints characters, just the wrong ones.

> Gordon Bell built the first UART at DEC in the early 1960s, as a full circuit board, to connect a Teletype to a PDP-1. Around 1971 Western Digital put the function on a single chip, the WD1402A.

## Wiring and voltage

Each side's TX goes to the other side's RX, and the grounds are joined. Crossing the data lines is the step most often forgotten; leaving out the ground is second. A fourth pin, VCC, is usually left unconnected, since the target has its own supply.

On a circuit board a UART runs at the board's logic level, most often 3.3 V and on newer chips 1.8 V. The serial port of an old PC or a lab instrument is RS-232, the same framing at ±3 to ±15 V with the polarity inverted. RS-232 connected straight to a logic-level pin will damage it.

## Finding a console

Engineers bring the console out during development, and on most consumer boards it stays: four pads or pins in a row near the processor, sometimes labelled TX, RX, GND and VCC, often not. A multimeter sorts them out.

- Ground has continuity to a known ground, such as the shield of a USB or Ethernet socket.
- VCC sits at a steady 3.3 V (or 1.8 V) as soon as the board is powered.
- TX flickers during boot. Each byte pulls it low for a few bit times, so a meter shows a voltage that dips and wanders, then settles at the supply once the board stops printing.
- RX is the pin left over. It usually rests near the supply, held there by a pull-up.

A logic analyzer settles it: TX shows bursts of regular bit widths, and the narrowest pulse gives the baud rate.

On an embedded Linux device the console usually shows the bootloader first, often U-Boot, then the kernel log, then a prompt. U-Boot commonly prints `Hit any key to stop autoboot` and waits one to three seconds; a key pressed in that window leaves a bootloader shell that can read memory and flash and change the kernel's command line. After the kernel starts, many devices run a BusyBox shell on the console as root with no password, on the reasoning that anyone at the console already holds the hardware.

## Closing the console

A careful manufacturer treats the console as an open door and closes it in production firmware. U-Boot can be built with the autoboot delay at zero and its console silenced, or set to stop only on a secret string, stored as a SHA-256 hash. Linux can be configured to start no shell on the serial port, or to ask for a real password before giving one. Secure boot, in which each stage checks the signature of the next, stops a changed kernel command line or a modified image from running even if someone reaches the bootloader prompt. Removing the header does little: the traces usually still run to the processor's UART pins, and a fine wire soldered to them restores the console.

## Try it

Any board with a serial console will do; an old router is the classic target. Only open hardware you own.

1. Find GND, TX and RX with the multimeter as described above, then switch the target off. Set the Tigard's voltage switch to the level the VCC pad showed, usually 3V3. Wire GND to GND, Tigard TX to target RX, and Tigard RX to target TX. The app's **wiring** screen, under **uart**, has the header pin numbers.
2. Plug the Tigard into the Zero and open `tigard`. The chips at the top of the home screen fill in for `tigard` and `ttyUSB0` once the board is found.
3. Choose **uart console**, then **auto-detect baud**. Press `enter` at the prompt and power the target on. The app listens at twelve common rates in turn, under a second each, and scores how much of what arrives looks like text. Pick the top entry in the list, usually 115200.
4. The console opens and the boot log scrolls. When `Hit any key to stop autoboot` appears, press `enter` within the countdown (or `ctrl+c`, which the app sends as ^C). A U-Boot prompt answers; `printenv` lists the boot settings, including `bootargs`, the kernel command line.
5. Type `boot` to continue. Everything received is logged under `~/apps/tigard/data/` as `uart-*.log`.

If the scores are all low, check the ground first, then the TX and RX crossover, then the voltage switch.

A Cardputer ADV running Bruce can stand in for the Tigard on 3.3 V targets. Wire the target to two free pins on its Grove port or EXT header, choose **Wire Tools**, then **UART Terminal**, set the RX and TX pins and the baud rate, and pick **Start Terminal**. Its pins have no level shifter and are not 5 V tolerant, so it suits 3.3 V boards only.
