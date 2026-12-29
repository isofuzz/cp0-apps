---
title: Broadcast FM
sub: Wide channels, a stereo pilot and the station's name
kit: RTL-SDR Blog V4, long dipole arms
apps: spectrum
see: modulation, how-sdr-works, airband
facts:
  Band: 87.5–108 MHz (76–95 MHz in Japan)
  Channels: 200 kHz apart in the Americas
  Deviation: ±75 kHz
  Subcarriers: pilot 19 kHz, stereo 38 kHz, RDS 57 kHz
  RDS: 1187.5 bit/s, 8-character name
---
Broadcast FM is the strongest signal most receivers ever see. A city station radiates tens of kilowatts from a tall mast, and a short wire indoors picks it up cleanly from 50 km away. Edwin Armstrong began developing wideband frequency modulation in 1933; in the United States the service moved to its present band, 88–108 MHz, in 1945.

## Wide channels

In frequency modulation the audio moves the carrier's frequency rather than its strength. Broadcast FM allows the carrier to swing up to 75 kHz either side of centre, far more than the audio bandwidth strictly needs. The extra width buys quiet. The receiver ignores the signal's strength and follows only its frequency, so noise that adds to the amplitude does little harm, and the wider the swing, the smaller a given disturbance looks against it.

A full stereo signal with data occupies about 270 kHz. In the Americas and South Korea stations sit only on odd tenths of a megahertz (88.1, 88.3 and so on), so neighbours are 200 kHz apart. Most of Europe also uses even tenths and plans the spacing by geography instead.

FM also has a capture effect. When two stations share a frequency, the receiver locks onto the stronger one and suppresses the other almost completely. Between two cities on the same channel, a car radio flips abruptly from one programme to the other instead of mixing them.

## Pre-emphasis

The noise that comes out of an FM demodulator is not flat. It rises with audio frequency, so hiss collects in the treble. Broadcasters counter this by boosting high frequencies before transmission with a simple filter defined by its time constant, 75 µs in the Americas and South Korea and 50 µs elsewhere. Every receiver applies the opposite curve, called de-emphasis.

A receiver that skips de-emphasis sounds thin and sharp; one using the wrong region's value sounds slightly dull or bright. On the Zero, `rtl_fm` needs the `-E deemp` option for this reason.

## The stereo multiplex

Stereo had to arrive without breaking millions of mono sets. The system the FCC approved in April 1961, from General Electric and Zenith, transmits the sum of left and right (L+R) as ordinary audio up to 15 kHz, which a mono radio plays as before. The difference (L−R) rides above it on a 38 kHz subcarrier whose own carrier is suppressed to save power.

![The FM baseband: mono audio, the 19 kHz pilot, the stereo difference around 38 kHz and RDS at 57 kHz](broadcast-fm-mpx.png)

To rebuild that missing carrier, the station also sends a steady pilot tone at 19 kHz, exactly half of 38. A stereo receiver doubles the pilot, recovers L−R, and adds and subtracts to get the two channels. The pilot also lights the stereo indicator. Only real broadcasts carry it, so counting 19 kHz pilots across the band is a quick way to tell a working receiver, which finds dozens, from one that hears only interference.

The L−R signal sits where FM noise is strongest, so stereo is noticeably noisier than mono. On a weak station, many receivers blend to mono for that reason.

## RDS

The Radio Data System puts a slow data channel at 57 kHz, the third harmonic of the pilot. The European Broadcasting Union published the first specification in 1984; the North American version, RBDS, followed in 1992. Data flows at 1187.5 bits per second, which is 57,000 divided by 48, in groups of four 26-bit blocks, each with 16 data bits and 10 check bits.

A group carries one fragment of something: two letters of the 8-character station name, part of a 64-character radio text, the time, or a programme-type code. The first block of every group is the 16-bit PI code, the station's identifier. Under RBDS, North American stations derive it from their call letters, so a receiver can name a station before the text arrives.

## Try it

Extend both long arms of the dipole and open `spectrum`, then **radio**, then **fm broadcast**.

1. Press `space` to sweep the band. The strip at the bottom becomes a band map: a bar wherever something transmits, with bright ticks under the stations found.
2. Press `up` and `down` to hop between stations and `enter` to start the audio. The found stations sit 200 kHz apart. With `e` set to all channels, weak bars on even tenths beside a strong station are its splatter, not separate stations.
3. Stay on a strong station for a few seconds. Its RDS name appears beside the frequency, and its radio text, often the song title, replaces the line below.
4. Hop to a weak station. The audio still plays, but the name may never arrive: the 57 kHz data needs a cleaner signal than mono audio does.

Press `g` to list the stations strongest first, and compare the strongest and weakest against a station map of the area to see how distance and terrain set the order.
