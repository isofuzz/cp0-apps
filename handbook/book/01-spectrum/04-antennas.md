---
title: Antennas
sub: Dipoles, gain, polarisation and the SMA mix-up
kit: CC1101 cap with its three antennas, a remote you own
apps: signals, spectrum
see: waves-and-frequency, decibels, propagation
facts:
  Dipole: λ/2 long, 2.15 dBi, about 73 Ω
  Monopole: λ/4 over a ground plane, about 36 Ω
  dBd: dBi minus 2.15
  433 MHz: λ/2 = 34.5 cm, so each leg ≈ 16–17 cm
  Connectors: RTL-SDR SMA; caps and Alfa RP-SMA
---
An antenna is the part of a radio that turns current in a wire into a wave in space, and a passing wave back into current. It works the same in both directions, so its pattern and gain for transmitting are also those for receiving. Its size is set by the wavelength it is meant for.

## The half-wave dipole

The reference design is the half-wave dipole: two straight conductors end to end, fed at the gap between them, with a total length of half a wavelength. At that length the antenna is resonant, and its feed point looks like a plain resistance of about 73 Ω, close enough to the 50 or 75 Ω of common cables. In practice it is cut about 5 % short, because the ends and the thickness of the rods make it act slightly longer than it is. Hertz's transmitter of 1887 was a dipole.

At 433.92 MHz half a wavelength is 34.5 cm, so each leg is a little under 17 cm. For the RTL-SDR kit's telescopic dipole, rtl-sdr.com notes that about 2 cm of each element sits inside the base and counts toward the length. A dipole radiates most strongly broadside, at right angles to the rods, and almost nothing off its ends: seen in three dimensions, its pattern is a doughnut.

Cutting a dipole in half and standing it on a sheet of metal gives the quarter-wave monopole. The metal, called the ground plane, acts as a mirror and supplies the missing half; a car roof or a circuit board's copper will do. Its feed resistance is about half the dipole's, around 36 Ω.

Most small radios use a rubber duck instead: a wire wound into a helix inside a flexible sleeve, which is resonant at a length much shorter than a straight quarter-wave. The three antennas supplied with the CC1101 cap are all 108 mm long, though one is tuned for 315 MHz, where a straight quarter-wave would be 24 cm. The price of the coiling is efficiency and bandwidth.

## Gain is direction

An antenna adds no power. Its gain measures how much it concentrates what it radiates in some directions at the expense of others. Directivity is the peak of the pattern compared with an isotropic radiator; gain is directivity multiplied by the antenna's efficiency, since some power is lost as heat. A dipole has 2.15 dBi. The Alfa adapter's two 5 dBi antennas squash the doughnut flatter, sending more toward the horizon and less up and down.

The best-known directional design is the Yagi–Uda: one driven dipole with a slightly longer rod behind it as a reflector and a row of shorter rods in front as directors. Shintaro Uda built it at Tohoku Imperial University in Sendai in 1926, and his colleague Hidetsugu Yagi described it in English. Allied airborne radar used it widely in the Second World War, and Japanese officers learned of it only from a British radar technician's notes captured at Singapore in 1942.

Because regulators limit radiated power, gain matters legally as well as technically. A transmitter that is legal with a 2 dBi antenna can exceed its limit with a 9 dBi one.

## Polarisation

The electric field of a wave points in a direction, and for a dipole that direction is along the rods. A vertical antenna sends and receives vertically polarised waves best. Turning one end of a link by 90° can cost 20 dB or more on a clean line-of-sight path. Indoors, reflections mix the polarisations and the penalty is usually smaller. Most handheld and mobile radio is vertical. GPS satellites transmit circular polarisation, the field rotating as it travels, so a receiver's orientation stops mattering as satellites move across the sky.

## Connectors

The SMA connector, a small threaded 50 Ω coaxial connector from the 1960s, is the standard on small radio gear. RP-SMA, reverse polarity SMA, has the same threads but swaps the centre contact: the jack with the outside thread gets a pin, and the plug gets a socket. It became common because the FCC's Part 15.203 requires unlicensed transmitters to use an antenna the owner cannot easily swap for an unapproved one, and a nonstandard connector satisfies the rule. Wi-Fi routers adopted it, and it is now as easy to buy as plain SMA.

The two mate mechanically. An SMA plug screws fully onto an RP-SMA jack, but both carry a pin; the reverse pairing leaves two sockets facing each other. Either way the centre conductor carries nothing. The kit has both kinds. The RTL-SDR has an SMA jack, and its dipole base ends in an SMA plug on 60 cm of thin RG174 cable. The CC1101 cap, the LoRa-1262 cap and the Alfa all have RP-SMA jacks. Moving an antenna between them needs an adapter.

## Try it

Switch the Zero off before fitting the CC1101 cap; M5 warns against fitting it while powered. Have the cap's three antennas and a 433 MHz remote you own.

1. Fit the 433 MHz antenna. Open `signals` and choose **frequency analyzer**.
2. Put the remote 2 m away, press it, and note the peak reading on the 433 row. Press `r` to clear the peaks.
3. Swap in the 868/915 MHz antenna and repeat from the same spot. The peak drops by several dB: the antenna is resonant at twice the frequency and passes less of the 433 MHz wave to the radio.
4. Refit the 433 MHz antenna. Press the remote again, then turn the Zero on its side so the antenna lies flat and press once more. The difference is polarisation loss, blurred by reflections from the room.
5. Look at the RTL-SDR's jack and the cap's jack side by side: one has a pin in the middle and the other a socket.

With the RTL-SDR and its dipole, open `spectrum`, choose **radio**, then **fm broadcast**, and tune a weak station. With the audio stopped the signal meter takes a reading. Compare the elements at 75 cm with the elements collapsed.
