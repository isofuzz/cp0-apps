---
title: Decibels
sub: dB, dBm, dBi, RSSI, noise and path loss
kit: CC1101 cap and a remote you own
apps: signals, hamexam
see: waves-and-frequency, antennas, propagation
facts:
  Ratio: dB = 10 · log10(P2 / P1)
  Rules: +3 dB ≈ ×2 power, +10 dB = ×10
  dBm: 0 dBm = 1 mW, 30 dBm = 1 W
  Noise: −174 dBm per Hz at 290 K
  Path loss: 20·log d(km) + 20·log f(MHz) + 32.44
---
Radio signals span an enormous range of power. A Wi-Fi access point transmits around a tenth of a watt, and the same signal reaches a laptop in the next room at around a hundred-millionth of that. Writing such numbers in watts is clumsy, so radio engineering measures almost everything in decibels, a logarithmic unit that turns multiplication into addition.

## A ratio on a log scale

A decibel compares two powers: ten times the base-10 logarithm of their ratio. Doubling a power adds 3 dB (3.01, to be exact), and multiplying it by ten adds 10 dB. Halving subtracts 3 dB. A gain of 20 dB is a factor of 100, and 60 dB is a factor of a million. A chain of amplifiers, cables and antennas, each with its own gain or loss, is then a sum rather than a product.

The unit came out of the telephone network. Until the 1920s, loss on a line was measured in miles of standard cable, the loss over one mile of a reference telephone cable. Bell Telephone Laboratories replaced it with the transmission unit in 1924 and in 1928 renamed that the decibel, a tenth of a bel, after Alexander Graham Bell.

## Absolute levels

A plain decibel figure is only a ratio. Adding a letter fixes the reference. The most common in radio is dBm, decibels relative to one milliwatt: 0 dBm is 1 mW, 10 dBm is 10 mW, 20 dBm is 100 mW and 30 dBm is 1 W. Negative values are fractions of a milliwatt. A received signal of −60 dBm is a millionth of a milliwatt, one nanowatt, and −100 dBm is a tenth of a picowatt.

Antenna gain uses dBi, decibels relative to an imaginary isotropic antenna that radiates equally in every direction. A half-wave dipole has 2.15 dBi, and some datasheets quote gain in dBd, relative to that dipole, which reads 2.15 lower for the same antenna. Combining transmitter power and antenna gain gives the EIRP, the effective isotropic radiated power, which is the figure most radio regulations limit.

Receivers report what they hear as RSSI, the received signal strength indicator. On chips such as the CC1101 it is a register value that converts directly to dBm. Some software scales it to a percentage instead, and that number cannot be compared between devices.

## Noise floor and SNR

Every receiver hears noise even with nothing transmitting. The basic limit is thermal noise from the random motion of electrons, which at room temperature (290 K) amounts to −174 dBm in each hertz of bandwidth. A receiver that listens across 1 MHz therefore starts from −174 + 60 = −114 dBm, before adding the noise of its own electronics. This is the noise floor.

The signal-to-noise ratio, SNR, is the signal level minus the noise floor, in dB. Most digital receivers need a positive SNR to decode, typically several dB. LoRa is an exception: its spreading lets the SX1262 decode packets at an SNR of about −20 dB, a signal a hundred times weaker than the noise around it, which is how it reaches sensitivities near −148 dBm. A narrower bandwidth also lowers the floor, which is why slow, narrow links reach farther than fast, wide ones.

## Free-space path loss

Between two antennas with nothing in the way, received power falls with the square of the distance. Every doubling of distance costs 6 dB, and every tenfold step costs 20 dB. The standard formula, with distance in kilometres and frequency in megahertz, is:

```
FSPL = 20·log10(d) + 20·log10(f)
       + 32.44   (dB)
```

Worked through:

```
433.92 MHz, 100 m:  65.2 dB
2440 MHz,   100 m:  80.2 dB
433.92 MHz, 1 km:   85.2 dB
```

Air absorbs almost none of either frequency. The 15 dB gap between the two bands comes from the receiving antenna: an antenna of the same type is smaller at a shorter wavelength and so collects less of the passing wave. A remote radiating 10 dBm would arrive 1 km away, in free space and through an antenna with no gain, at around −75 dBm. The CC1101's datasheet gives a sensitivity of −116 dBm at 0.6 kBaud on 433 MHz, leaving about 40 dB of margin for walls, trees and a poor antenna.

## Try it

Fit the CC1101 cap with its 433 MHz antenna and have a 433 MHz remote you own at hand, such as a doorbell button or a garage opener.

1. Open `signals` and choose **frequency analyzer**. With nothing transmitting, the number beside each band is the noise floor in dBm as the CC1101 measures it. Note the 433 reading.
2. Lay the Zero on a table. Hold the remote 0.5 m away and press it. The 433 bar jumps and its peak tick stays put. Write the peak reading down, then press `r` to clear the peaks.
3. Repeat at 1 m, 2 m and 4 m, clearing the peaks each time. In free space each doubling would cost 6 dB. Indoors the steps scatter by several dB either way, because reflections from walls and furniture add to and cancel the direct wave; the propagation chapter covers why.
4. Subtract the noise floor from the reading at 4 m. That difference is the SNR the cap had at that distance.

The ham licence pool asks the same arithmetic. In `hamexam`, open **US Technician**, then **Study by section**, and pick **T5B**, where several questions turn watts into decibels.
