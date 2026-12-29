---
title: Modulation
sub: Putting voices and bits onto a carrier
kit: RTL-SDR Blog V4 with its dipole kit
apps: spectrum
see: waves-and-frequency, sub-ghz-remotes, lora, broadcast-fm
facts:
  Analogue: AM, FM, SSB
  Keying: ASK/OOK, FSK/GFSK, PSK, QAM
  Spreading: DSSS, FHSS, chirp (LoRa)
  FM bcast: ±75 kHz deviation, about 200 kHz wide
  Bits/symbol: log2 of the states; 256-QAM = 8
---
A steady carrier, a sine wave at one frequency, says nothing except that a transmitter is on. To carry a message, something about the wave has to change in step with it. A sine wave has three properties that can be varied: its amplitude, its frequency and its phase. Every scheme in this book varies one of them, or a combination.

## Amplitude and frequency

In amplitude modulation, AM, the strength of the carrier follows the sound wave. It is still used for medium-wave broadcasting, in channels 10 kHz apart in the Americas and 9 kHz elsewhere. An AM signal is a carrier with two mirror-image sidebands, one on each side. Single sideband, SSB, removes the carrier and one sideband, which halves the bandwidth and puts all the power into the part that carries information. Amateurs use it for voice on the HF bands.

Aircraft still talk in AM between 118 and 137 MHz. One reason given is that when two aircraft transmit at once, an AM receiver plays both, often with a whistle at their difference frequency, so the collision is noticed. An FM receiver tends to lock onto the stronger signal and suppress the weaker completely, a behaviour called the capture effect.

Frequency modulation, FM, holds the amplitude constant and moves the frequency instead. Edwin Howard Armstrong was granted the basic FM patents on 26 December 1933. His aim was to beat static: most natural and electrical noise changes a signal's amplitude, which an FM receiver ignores. Broadcast FM swings up to 75 kHz either side of its centre and occupies about 200 kHz. Two-way radios use narrow FM, with a swing of a few kilohertz in channels 12.5 or 25 kHz wide.

## Keying bits

Digital modulation changes the same three properties, but between a fixed set of states. The word keying is left over from the telegraph key. Amplitude-shift keying, ASK, uses levels of amplitude; its simplest form, on-off keying, switches the carrier on and off and is what most garage remotes send. Frequency-shift keying, FSK, moves between two or more frequencies. Gaussian FSK, GFSK, rounds off each change so the signal spreads less into neighbouring channels, and is used by Bluetooth, the nRF24 and many sub-GHz sensors.

Phase-shift keying, PSK, jumps the phase of the carrier. Binary PSK has two phases, half a cycle apart, and carries one bit per change; QPSK has four phases and carries two. Quadrature amplitude modulation, QAM, varies amplitude and phase together, so each state is a point on a grid. 16-QAM has 16 points and carries 4 bits, 256-QAM carries 8, and Wi-Fi 6 uses 1024-QAM for 10.

![The same bits as on-off, frequency and phase keying](modulation-keying.png)

## Symbols and bandwidth

Each state held for its fixed time is a symbol. The symbol rate is measured in baud, after the French telegraph engineer Émile Baudot, and the bit rate is the symbol rate multiplied by the bits each symbol carries. The bandwidth a signal occupies depends mainly on its symbol rate, not its bit rate, so packing more bits into each symbol raises throughput without widening the channel.

The cost is noise. The points of a 256-QAM grid lie close together, and a little noise moves a received symbol onto its neighbour. Claude Shannon worked out the limit in 1948: the capacity of a channel depends on its bandwidth and on its signal-to-noise ratio, and nothing can beat it. Wi-Fi follows this in practice, falling back from dense QAM to QPSK and BPSK as the signal weakens.

## Spreading the signal

Spread spectrum deliberately uses far more bandwidth than the data needs. In return it tolerates narrowband interference and can be recovered from below the noise.

Direct-sequence spread spectrum, DSSS, multiplies each bit by a fast pseudo-random sequence of chips. The original 802.11 Wi-Fi rates of 1 and 2 Mbit/s use an 11-chip Barker code. GPS uses a 1023-chip code repeated every millisecond. Its specified minimum at the ground is −128.5 dBm, some 17 dB under the thermal noise in its 2 MHz bandwidth, and the receiver finds it only by correlating against a copy of the code.

Frequency hopping, FHSS, moves the carrier among many channels on a schedule both ends know. In 1942 the actress Hedy Lamarr and the composer George Antheil received US patent 2,292,387 for a hopping scheme to guide torpedoes, synchronised like a player piano across 88 frequencies. Bluetooth Classic hops 1,600 times a second over 79 channels, each 1 MHz wide.

Chirp spread spectrum sweeps the carrier across the whole channel; LoRa encodes data in where each sweep starts. Each step of its spreading factor, from SF7 to SF12, doubles the length of a chirp. In a 125 kHz channel that takes the bit rate from about 5.5 kbit/s at SF7 down to about 290 bit/s at SF12.

## Try it

Fit the dipole kit's long elements and pull each out to about 75 cm.

1. Open `spectrum`, choose **radio**, then **fm broadcast**. Press `space` to sweep the band, `up`/`down` to hop between the stations found, and `enter` to play one. Note its frequency.
2. Press `b` and choose **free tune**, then `t` and type that frequency. Press `m` to cycle the demodulator through fm, wbfm, am, usb and lsb. Only wbfm sounds right: narrow fm is far too narrow for a 75 kHz swing, and am hears little because the station's amplitude barely changes.
3. Press `b` and choose **airband (am)**. The app listens across the band for 40 seconds and marks the channels it hears; `s` scans and stops on voice. Near an airport, listen for two transmissions overlapping: both stay audible.
4. Press `esc` back to the menu, choose **spectrum**, and with `b` pick **fm 88-108** and then **airband 118-137**. A broadcast station draws a broad streak about 200 kHz wide. An airband channel is a hairline.
