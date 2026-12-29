---
title: How SDR works
sub: A TV stick, a tuner, an ADC and a stream of I/Q samples
kit: RTL-SDR Blog V4 and its dipole kit
apps: spectrum
see: waves-and-frequency, modulation, antennas, broadcast-fm
facts:
  Chips: Realtek RTL2832U + Rafael R828D tuner
  Range: 0.5–1766 MHz, receive only
  Samples: 8-bit I/Q, 2.56 MS/s without drops
  Clock: 1 ppm TCXO
  Step up: HackRF One, 1 MHz–6 GHz, transmits
---
The cheapest serious radio receiver in common use began as a television accessory. The Realtek RTL2832U is a demodulator chip for DVB-T, the European digital TV standard, and in the late 2000s it went into millions of USB sticks sold for watching television on a laptop. Paired with a tuner chip and a short antenna, its job was to turn an 8 MHz television channel into a video stream.

## From TV stick to receiver

The RTL2832U had a second mode. For DAB and FM radio, the Windows software expected the chip to hand over raw samples of the radio signal and did the demodulation itself on the PC. Between 2010 and 2012, a hardware hacker, Eric Fry, a Linux driver developer, Antti Palosaari, and the Osmocom project worked out how to switch that mode on and tune the stick freely. Steve Markgraf wrote the first driver, librtlsdr, in 2012.

The result was a general-purpose receiver for the price of a TV stick, then often under ten dollars. Decoders for aircraft, pagers, sensors and satellites followed. The `rtl_` tools on the Zero (`rtl_fm`, `rtl_power`, `rtl_433`, `rtl_adsb`) all descend from that driver, and so does every app in this part.

## Tuner, mixer and converter

The signal path has two halves. The tuner chip is the analogue front end: an amplifier, filters, and a mixer that shifts the chosen frequency down to a low intermediate frequency. The RTL2832U then digitises that with an 8-bit analogue-to-digital converter, filters it digitally and shifts it again, this time to zero.

What comes out over USB is a stream of numbers describing a slice of spectrum centred on the tuned frequency. Nothing in the stick knows whether the slice holds an FM station, a weather sensor or an aircraft transponder. That decision belongs to the program reading the stream.

## I and Q

Each moment of the signal is described by two samples, called I (in-phase) and Q (quadrature). They are the same signal measured against two copies of a reference oscillator a quarter of a cycle apart. One number alone cannot tell a signal 100 kHz above the centre from one 100 kHz below it; the pair can, because the sign of the rotation between them gives the direction.

With complex samples the usable bandwidth equals the sample rate. At 2.4 million samples a second the program sees a 2.4 MHz-wide window, slightly less after filtering at the edges. That is wide enough for about a dozen FM stations at once. At two bytes per sample pair, it is also 4.8 MB of data every second, which is why the CPU on a small board, not the radio, often sets the limit.

A sweep wider than the window is done by hopping. `rtl_power` tunes to one slice, measures it, steps to the next and stitches the results together, so a 400 MHz survey takes many retunings and refreshes far more slowly than a single slice.

## The V4

The RTL-SDR Blog V4, launched in August 2023, keeps the RTL2832U but uses a Rafael R828D tuner with three inputs. A triplexer splits the antenna into HF (below 28 MHz), VHF (28–250 MHz) and UHF bands, so strong FM stations do less damage to the others. Earlier dongles reached shortwave by sampling the antenna directly; the V4 has a built-in upconverter that mixes HF up by 28.8 MHz into the tuner's range. A temperature-compensated crystal holds the frequency to about 1 part per million, and a 4.5 V bias tee can power an amplifier at the antenna.

The R828D went out of production, and later units, sold as the V4L, use the two-input R828S. The V4L needs the RTL-SDR Blog fork of the driver, as the V4 did until its support reached the main Osmocom code. With an older copy of librtlsdr the dongle enumerates and looks healthy, but the tuner never locks: `rtl_test` reports `PLL not locked` and every frequency shows only noise. The cure is to install the fork where the dynamic loader finds it before the distribution's own copy.

> The HackRF One, designed by Michael Ossmann of Great Scott Gadgets and funded on Kickstarter in 2013, is the usual next step. It covers 1 MHz to 6 GHz at up to 20 million samples a second and can transmit as well as receive. With one plugged in, the `spectrum` app adds three modes: **wide scan**, **record** and **replay**.

## Try it

Plug the V4 into USB, extend the long arms of the dipole fully, and open `spectrum`. The right side of the title line says whether the dongle was found, or which app is holding it.

1. Open **spectrum**. The bar row at the top is the current sweep; the stippled waterfall below scrolls downward, one row per past sweep.
2. Press `b` and choose **fm 88-108**. Bright vertical streaks are broadcast stations. The `pk` label gives the frequency and level of the loudest one.
3. Press `b` again and choose **survey 400-800**. The sweep now hops across 400 MHz and updates slowly. Look for wide flat-topped blocks: digital TV channels and mobile-network downlinks, each several MHz across.
4. Press `v` to see the `rtl_power` command behind the screen and the bin width it chose for the band.

In a terminal, `rtl_test -t` names the tuner and exits on its own after a second or two. Bare `rtl_test` runs an endless benchmark that can hang holding the dongle, so it is best avoided.
