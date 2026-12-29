---
title: JTAG and SWD
sub: Test ports that became the way into a processor
kit: Tigard (FT2232H), a board with JTAG or SWD
apps: tigard
see: uart, flash-chips, microcontrollers
facts:
  JTAG: TCK, TMS, TDI, TDO, optional TRST
  Standard: IEEE 1149.1, 1990
  TAP: 16 states; 5 clocks of TMS=1 reset
  SWD: SWCLK and SWDIO, ARM Cortex
  Software: OpenOCD, first written in 2005
---
By the mid-1980s circuit boards had become too dense to test the old way, with a bed of spring-loaded pins pressed against every connection. Surface-mount chips and multilayer boards hid their joints. In 1985 a group of electronics companies formed the Joint Test Action Group to agree on another approach, and their work became IEEE Standard 1149.1 in 1990. The Intel 80486, released the same year, was the first processor to carry the port.

The idea is called boundary scan. A small shift-register cell sits beside every pin of a chip, and the cells of every chip on the board are chained together. Through four wires a tester can then set any pin and read back any other, and find a broken solder joint without touching it. Chip makers soon noticed that the same port could reach the processor's debug logic, and that use now dominates.

## The TAP

The signals are TCK, a clock; TMS, mode select; TDI, data in; TDO, data out; and an optional reset, TRST. Each chip's test access port, or TAP, is a small state machine with sixteen states, moved from one to the next by the value of TMS at each rising edge of TCK. Five clocks with TMS held high reach the Test-Logic-Reset state from anywhere, so a tester can always find its footing.

From there the controller takes one of two paths. An instruction-register scan selects which data register sits between TDI and TDO; a data-register scan then shifts bits through it. Chips on one board are usually daisy-chained, TDI to the first chip, its TDO to the next chip's TDI, and the last TDO back to the tester, so every scan passes through all of them.

After a reset most chips place their 32-bit IDCODE register in the data path. Shifting out 32 bits per chip identifies everything on the chain:

```
31..28  27..12   11..1          0
version part     maker (JEDEC)  1
```

Bit 0 is always 1. A chip without an ID register presents a one-bit bypass register instead, which reads 0, so the two can be told apart. The 11-bit maker field uses JEDEC's list of manufacturer codes. ARM's code is 0x23B, STMicroelectronics' 0x020.

## SWD

JTAG needs four or five pins, which is a lot on a small microcontroller. ARM's Serial Wire Debug does the same job with two: a clock, SWCLK, and a bidirectional data line, SWDIO. Each exchange is a packet. The host sends an 8-bit request, the target answers with a 3-bit acknowledge, and 32 bits of data plus a parity bit follow in one direction or the other.

Through SWD the debugger reaches the debug port, whose ID register, DPIDR, names its designer, and behind it one or more access ports. A memory access port lets the debugger read and write any address on the chip's internal bus while the processor runs or is halted: RAM, flash and every peripheral register. Nearly every Cortex-M chip has SWD, including the STM32 families, Nordic's nRF52 and the RP2040. On chips that have both, SWDIO shares a pin with TMS and SWCLK with TCK.

## Locking the port

With a debug connection, a processor can be halted, stepped one instruction at a time, and searched. RAM can hold keys and passwords; internal flash holds the whole firmware. Chip makers therefore give designers ways to close the port, and a careful product uses them before it ships.

STM32 parts have readout protection in levels. Level 1 lets a debugger connect but not read flash, and going back to level 0 erases the chip first. Level 2 disables debug for good. Nordic's nRF52 chips have APPROTECT; on recent revisions it is on after every reset, and the firmware has to switch it off on purpose. ESP32 chips can turn JTAG off permanently by burning an eFuse. Several of these locks have been bypassed by glitching the supply voltage at the moment the chip reads its protection setting, so designers who expect a determined attacker keep long-term keys in a secure element built to resist glitching, not in the microcontroller's own flash.

> OpenOCD, the open on-chip debugger, began in 2005 as Dominic Rath's diploma thesis at the University of Applied Sciences in Augsburg, a JTAG debugger for ARM7 and ARM9 cores. It now drives most common debug adapters, the Tigard's FT2232H among them, and a long list of processors.

## Try it

Use a board you own: a Raspberry Pi Pico, an STM32 or nRF52 development board for SWD, a router or FPGA board for JTAG.

1. In `tigard`, open **wiring** and read **swd**. Set the mode switch to SWD/I2C and the voltage switch to VTGT. Connect SWCLK, SWDIO and GND, and VTGT to the target's 3.3 V so the level shifters follow the target.
2. Power the target and choose **swd scan**. The app runs OpenOCD and shows the DPIDR, its designer (ARM on most chips) and the access ports the debug port reports. Some chips answer only with reset held. A protected chip usually still reports its DPIDR; the lock shows when a debugger tries to read memory.
3. For JTAG, set the mode switch to JTAG/SPI, wire TCK, TMS, TDI, TDO and GND from the **jtag** wiring card, and choose **jtag scan**. Each device on the chain is listed with its IDCODE, maker, part number and version.
4. Compare the maker and part with the marking on the chip. One chip can hold more than one TAP: an STM32F4 shows two, ARM's debug port at 0x4ba00477 and ST's boundary-scan port at 0x06413041.

The app identifies and stops there. From a shell, `openocd -f interface/ftdi/tigard.cfg` with a target file such as `target/stm32f1x.cfg` opens a full session that can halt the processor and dump its memory.

A Cardputer ADV running Bruce can do the identification step on a 3.3 V board. Under **Wire Tools**, **JTAG Scanner**, assign four free pins as TCK, TMS, TDI and TDO, wire them with a ground, and choose **Scan IDCODE**. It drives the TAP in software at about 250 kHz, slow enough to work over jumper wires, and prints the 32-bit IDCODE of the first device it finds.
