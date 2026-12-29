---
title: Weather satellites
sub: Pictures from orbit, after the end of APT
kit: RTL-SDR Blog V4, dipole in a flat V, outdoors
apps: spectrum
see: antennas, propagation, amateur-radio
facts:
  Meteor-M: LRPT on 137.9 MHz (137.1 alternate)
  Signal: QPSK, 72,000 symbols a second
  Picture: strip about 2800 km wide, ~1 km pixels
  NOAA APT: ended 2025 (last, NOAA-15, 19 Aug)
  GOES: HRIT on 1694.1 MHz, needs a dish
---
Weather satellites in low, polar orbits photograph the strip of Earth beneath them and send the picture straight down as they go. Any station under the satellite can receive it, with no account, schedule or permission. A pass lasts ten to fifteen minutes from horizon to horizon, and a receiver that stays with it collects a strip of cloud and coastline thousands of kilometres long.

## The end of APT

For six decades the signal that hobbyists knew was APT, Automatic Picture Transmission. It first flew on TIROS-8 in December 1963, and the NOAA polar satellites carried a later form of it until 2025. APT was analogue: the brightness of each point of the image set the amplitude of a 2400 Hz tone, the tone was sent as FM on a channel near 137 MHz, and a picture built up two lines a second like a fax. A dongle, a home-made antenna and a sound-card decoder were enough.

The last three APT satellites were retired in 2025. NOAA-18 was shut down on 6 June after a transmitter failure, NOAA-19 on 13 August after a battery cell failed, and NOAA-15, launched in 1998, on 19 August. With NOAA-15 the last APT signal left the air. NOAA's current polar satellites downlink only at much higher rates.

## Meteor-M and LRPT

The pictures still within reach of a dipole come from Russia's Meteor-M series. Meteor-M N2-3, launched on 27 June 2023, and N2-4, launched on 29 February 2024, both send LRPT, Low Rate Picture Transmission, near 137 MHz. LRPT is digital: QPSK at 72,000 symbols a second, protected by convolutional coding and Reed-Solomon blocks. The satellite's MSU-MR radiometer has six channels in visible and infrared light; the downlink carries three of them at a time, at about 1 km per pixel across a swath of roughly 2800 km.

Because the signal is digital, a weak pass does not give a noisy picture. It gives a clean picture with missing lines where the decoder lost lock, typically at the start and end of a pass when the satellite is low.

The operators move the satellites between 137.9 and 137.1 MHz, and between symbol rates, with little notice. Current settings are tracked by the amateur community rather than published in advance.

## Following a pass

A satellite at about 800 km crosses the sky in minutes, and its frequency shifts as it goes. Approaching, it arrives up to about 3 kHz high; receding, about 3 kHz low. LRPT decoders follow the drift automatically.

The orbit is predicted from a two-line element set, or TLE, a compact description of the orbit published for every tracked object. Programs use the SGP4 model to turn a TLE into the times and elevations of passes over a given place. Elevation matters most: at 90° the satellite is straight overhead and closest, while a pass that peaks below about 25° spends most of its time behind buildings and terrain.

The signal is circularly polarised, so a plain dipole loses some of it whatever its angle. Laid flat in a V, it hears reasonably well in most directions above the horizon.

> Geostationary satellites never set. GOES-19, the GOES-East satellite since April 2025, and GOES-18 in the west broadcast full-disk images and weather bulletins as HRIT/EMWIN on 1694.1 MHz. The frequency is inside the dongle's range, but at 36,000 km the signal is so faint that a dish of around a metre and a filtered preamplifier are needed.

## Try it

Set the dipole's long arms to 53 cm each, spread into a V about 120° apart, lying flat, one arm pointing north and one south. Outdoors with open sky works far better than indoors. Open `spectrum`, then **satellites**.

1. The list shows the next 36 hours of passes for Meteor-M2-3, M2-4 and the ISS: time, highest elevation and direction of travel. Passes of 25° or more are marked good.
2. Press `a` to arm the next good Meteor pass, or choose one and press `enter`. When the satellite rises the receiver starts by itself.
3. Keep the screen open for the whole pass. Switching to another app freezes this one and stops the capture.
4. After the pass the picture is saved. Press `g` to open saved pictures, `enter` to zoom and the arrows to pan. Gaps across the image are the moments the decoder lost the signal.
5. Press `w` for a waterfall of the pass, frequency across and time down. LRPT shows as a bright band over 100 kHz wide that appears as the satellite rises, leans as the Doppler shift changes, and fades as it sets. A pass with no picture and no band was never heard at all.

Compare a high pass with a low one. Coastlines and the edges of cloud bands are the easiest features to check against a map.
