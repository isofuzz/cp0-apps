---
title: GNSS
sub: GPS and its cousins, received from below the noise
kit: LoRa-1262 cap (GPS); RTL-SDR Blog V4 for step 5
apps: spectrum, map
see: decibels, ads-b, finding-transmitters
facts:
  GPS L1 C/A: 1575.42 MHz
  Code: 1023 chips per millisecond
  Data: 50 bit/s navigation message
  Signal: about −128.5 dBm at the ground
  Orbits: 20,200 km, about 12 hours
---
A satellite navigation receiver never transmits. It listens to satellites that broadcast the time, each from a precisely known place, and works out its own position from how late each signal arrives. Light covers 30 cm in a nanosecond, so the whole system depends on atomic clocks in orbit and on measuring arrival times to a few billionths of a second. With four satellites in view a receiver can solve for latitude, longitude, height and the error of its own cheap clock.

The American GPS was the first. Its first satellite went up in 1978 and the system was declared fully operational in 1995. Until 2 May 2000 the civil signal was deliberately degraded, a policy called Selective Availability; switching it off made ordinary receivers about ten times more accurate overnight.

## Below the noise

GPS satellites orbit at about 20,200 km, and by the time their signal reaches the ground it is very weak. The specification guarantees only −158.5 dBW for the civil signal on L1, which is −128.5 dBm. The thermal noise in the 2 MHz the signal occupies is around −111 dBm. The signal arrives about 17 dB below the noise, roughly fifty times weaker than the hiss around it.

A spectrum display tuned to 1575.42 MHz therefore shows nothing at all. The signal is there, and still recoverable, because of how it is built.

## Spreading codes

Every GPS satellite transmits on the same frequency. Each one is told apart by its own pseudo-random noise code, a sequence of 1023 bits called chips, sent at 1.023 million chips a second so that it repeats every millisecond. The navigation data, at a slow 50 bits a second, flips the whole code upside down for a 1 and leaves it for a 0. Sharing one channel by code instead of by frequency or time is called CDMA.

A receiver makes its own copy of a satellite's code and multiplies the incoming signal by it, sliding the copy in time and in frequency to allow for Doppler shifts of a few kilohertz. When copy and signal line up, the satellite's energy adds up over every chip while the noise and the other satellites' codes average out. Over one data bit that gain is about 43 dB, enough to lift the signal well clear of the noise. The amount of slide needed to line up is the measurement: one chip is about 300 m of travel, and receivers interpolate to a small fraction of that.

The data itself is slow. A full set of orbit parameters takes 30 seconds to send, which is why a receiver with no stored information can take a minute or more for its first fix.

## Other constellations

GPS is now one of four global systems. Russia's GLONASS separates its satellites by frequency instead of code, on channels 0.5625 MHz apart around 1602 MHz. Europe's Galileo and China's BeiDou both put a civil signal on 1575.42 MHz alongside GPS, with their own codes. Japan's QZSS and India's NavIC add regional coverage. A modern receiver tracks several systems at once and reports in NMEA sentences, where a `$GP` prefix marks GPS alone and `$GN` a combined solution.

## Jamming and spoofing

A signal this faint is easy to drown. Small jammers sold to defeat vehicle trackers reach well beyond the vehicle they sit in. In 2012 one in a pickup truck repeatedly disrupted a GPS landing system under test at Newark airport until an FCC agent traced it by direction finding; the FCC proposed a fine the following year. Operating a jammer is illegal in most countries.

Spoofing is subtler: a transmitter sends counterfeit satellite signals slightly stronger than the real ones, captures the receiver's tracking loops, then slowly walks the computed position away. In June 2013 a team led by Todd Humphreys of the University of Texas at Austin, invited aboard the 65-metre yacht White Rose of Drachs, used it to steer the ship hundreds of metres off its intended track with no alarm on the bridge.

## Detecting interference

Jamming is the easier attack to notice. Every satellite's signal-to-noise ratio falls at once, the receiver's automatic gain control turns down to cope with the extra energy, and the fix degrades or disappears. Many receivers report both values.

Spoofing leaves subtler marks. Real satellites arrive at different strengths, depending on their elevation and what lies in the way; counterfeit signals from one transmitter often arrive all at the same, unusually high strength. A position or clock that jumps, a fix that disagrees with the motion sensors, or a pair of antennas showing every satellite arriving from the same direction are other warnings. Receivers that track several constellations and frequencies are harder to fool, because the spoofer has to fake all of them consistently. Since 24 July 2025 Galileo also signs its navigation data with OSNMA, so a receiver can check that the orbit and clock data really came from Galileo.

## Try it

The LoRa-1262 cap has a multi-system GNSS receiver that talks NMEA at 115200 baud on `/dev/ttyS0`, and the Zero runs `gpsd` on it. Fit the cap and put the Zero at a window or outdoors.

1. In a terminal, run `cgps`. The left panel shows time, latitude, longitude and altitude once there is a fix; the right lists the satellites in view with elevation, azimuth and signal strength (SNR, in dB-Hz).
2. Watch the first fix arrive. Satellites appear before they are used, while the receiver waits for their orbit data.
3. Note the SNR values, typically 30 to 45 dB-Hz, and how they spread: high satellites are usually stronger than low ones. A list where every satellite showed the same high value would be a spoofing sign. Cover the cap with a hand and watch them all drop together, the pattern jamming produces.
4. Quit with `q` and run `gpspipe -r` for the raw sentences. `$GNGGA` lines carry the fix, number of satellites used and the dilution of precision.
5. With the RTL-SDR plugged in, open `spectrum`, **radio**, **free tune**, press `t` and enter `1575.42`. The signal meter shows nothing above the noise: the satellites are there, just under it.

The `map` app draws the same fix as a dot with a trail as the Zero moves.
