---
title: Hardware
sub: Pins, buses and debug ports
---
Every radio, sensor and screen in this book reaches a processor over a few copper traces. Between chips on a board the conversation is nearly always one of a handful of serial buses: a UART for the console, I²C for slow sensors, SPI where speed matters, and USB once a cable leaves the case. Each was designed by one company for one product line, and each has outlived the products it was made for.

The chapters start with a single pin and the voltage that counts as a one, then work up through the buses to the ports that manufacturers leave on their boards for their own use: serial consoles, JTAG and SWD pads, and the flash chip that holds the firmware. The Zero is a good bench for this work. It has I²C, SPI and UART lines on its own connectors, a USB port that can play either end of the cable, and flashrom, OpenOCD, sigrok and can-utils already installed.
