---
title: Waves and frequency
sub: Hertz, wavelength, and the map from ELF to light
apps: spectrum, sonify
kit: RTL-SDR Blog V4 with its dipole kit
see: decibels, antennas, how-sdr-works
facts:
  Speed: c = 299,792,458 m/s (exact, in vacuum)
  Rule: λ = c / f, or 300 / f in MHz → metres
  433.92 MHz: λ ≈ 69 cm
  2.44 GHz: λ ≈ 12.3 cm
  Kit reach: 0.5 MHz to 5.8 GHz
---
A radio wave is a travelling ripple in the electric and magnetic fields. James Clerk Maxwell's equations predicted such waves in 1865, and between 1886 and 1888 Heinrich Hertz produced and detected them in his laboratory in Karlsruhe, using a spark gap to make them and a small loop of wire with a gap to see them arrive. The unit of frequency carries his name.

## Frequency and wavelength

Frequency is how many times per second the field goes through a full cycle, counted in hertz (Hz). A garage remote at 433.92 MHz reverses its field 433,920,000 times a second. The wave moves at the speed of light, which is defined as exactly 299,792,458 m/s in vacuum and is only about 0.03 % slower in air.

Wavelength is the distance the wave covers during one cycle: the speed divided by the frequency, λ = c / f. For radio work the shortcut is 300 divided by the frequency in megahertz, which gives metres. Broadcast FM near 100 MHz has a wavelength of 3 m. The 433.92 MHz band is 69 cm, and 2.44 GHz Wi-Fi and Bluetooth are 12.3 cm.

Wavelength decides most of what a signal does physically. Antennas are cut to fractions of it, which is why a 2.4 GHz antenna fits inside a phone and an AM broadcast mast is a steel tower. Objects much smaller than a wavelength barely disturb a wave, and openings much smaller than a wavelength block it. The door of a microwave oven uses this: the metal mesh has holes a few millimetres across, far smaller than the 12 cm wave inside, so the microwaves stay in while visible light, with a wavelength around half a micrometre, passes straight through.

## From ELF to light

The ITU, the United Nations agency that coordinates radio, divides the spectrum into numbered bands one decade wide. Band N runs from 0.3 to 3 times 10 to the power N hertz, so band 8 is 30 to 300 MHz. Each also has a short name: LF from 30 to 300 kHz, MF to 3 MHz, HF to 30 MHz, VHF to 300 MHz, UHF to 3 GHz, SHF to 30 GHz. In wavelength the same bands are tidy powers of ten, so VHF is also called the metre band (10 m down to 1 m) and UHF the decimetre band.

Bandwidth grows with frequency. The whole AM broadcast band, about 530 to 1700 kHz in the Americas, is under 1.2 MHz wide, which would not fill a single 20 MHz Wi-Fi channel at 2.4 GHz. It is the main reason Wi-Fi added 5 GHz channels, and later 6 GHz.

At the bottom of the scale the wavelengths reach planetary size. The US Navy's Project ELF, which ran from 1989 to 2004 from Clam Lake, Wisconsin, and Republic, Michigan, sent orders to submerged submarines at 76 Hz. That is a wavelength of about 3,900 km, fed into 135 km of overhead wire. Waves this long reach depths of seawater that higher frequencies cannot, but they carry so little information that a single three-letter code group took about fifteen minutes to send. By the ITU's own names 76 Hz falls in SLF, not ELF, though the project kept the older label.

Above 300 GHz the radio bands end and infrared begins. Visible light lies between about 380 and 750 nm, roughly 400 to 790 THz. Past ultraviolet and X-rays come gamma rays: the 662 keV photon from caesium-137 corresponds to about 1.6 × 10^20 Hz. A Geiger tube counts those one photon at a time, as single ionising events.

## Where the Zero listens

![The ITU bands from LF to SHF, and where the kit's radios sit](waves-and-frequency-bands.png)

The RTL-SDR Blog V4 receives from 0.5 MHz to 1.766 GHz; below 28.8 MHz it switches in a built-in upconverter. The CC1101 cap covers the 315, 433, 868 and 915 MHz bands, and the LoRa-1262 cap transmits between 868 and 923 MHz and carries a GPS receiver for 1575.42 MHz. The Zero's own Wi-Fi and Bluetooth chip, a CYW43439, works only at 2.4 GHz, as does the nRF52840 dongle; the Alfa adapter adds 5 GHz. NFC cards sit at 13.56 MHz and the older access tags at 125 kHz. A HackRF One, not yet in the kit, would extend reception from 1 MHz up to 6 GHz and add transmit.

## Try it

1. Fit the dipole kit's long elements, pull each out to about 75 cm, and plug in the dongle. Open `spectrum`, choose **spectrum**, press `b` and pick **fm 88-108**. Each bright vertical streak in the waterfall is a broadcast station, and the `pk` label names the strongest.
2. Work out the wavelength of the `pk` station with 300 / f. A station at 98 MHz gives 3.06 m, four times the length of one dipole element. The antennas chapter explains why that ratio matters.
3. Press `b` and pick **433 ism**. The band is mostly dark, with short streaks from weather sensors and remotes every half-minute or so. The wavelength here is 69 cm.
4. Press `b` and pick **survey 400-800**. Wide, flat-topped blocks between 470 and 700 MHz are digital television channels, 6 MHz wide in the Americas and 8 MHz in most of Europe. Compare their width with the FM streaks from step 1.

To hear a slice of spectrum rather than see it, open `sonify` and choose **sdr (rtl)**. Press `m` to switch to whole mode, which squeezes the full megahertz around the tuned frequency into the audio range, and press `b` to step through the presets from FM broadcast to the 915 MHz band.
