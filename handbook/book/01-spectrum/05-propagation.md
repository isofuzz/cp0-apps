---
title: Propagation
sub: Line of sight, fading, walls and the ionosphere
kit: Alfa AWUS036ACM for step 4; RTL-SDR for step 5
apps: channels, spectrum
see: decibels, antennas, wifi-basics, amateur-radio
facts:
  Horizon: about 4.12 × √h km, h in metres
  Fresnel: radius 8.66 × √(D / f) m mid-path
  Units: D in km, f in GHz
  Fade gap: about λ/2, 6 cm at 2.4 GHz
  Concrete: ≈13 dB per 20 cm at 2.4 GHz (ITU model)
---
A signal rarely travels between two antennas by a single path. Some of it goes straight, some reflects or bends around edges, some soaks through walls and weakens on the way, and at some frequencies some returns from the ionosphere hundreds of kilometres away. Which paths matter depends mostly on the frequency.

## Line of sight

Above about 30 MHz most useful signals travel in straight lines. The atmosphere bends them slightly downward, so the radio horizon lies a little beyond the visible one; with the usual allowance for this, the horizon in kilometres is about 4.12 times the square root of the antenna height in metres. A handheld at 1.5 m sees about 5 km. A repeater on a mast 100 m above flat ground sees about 41 km, which is why repeaters and mesh nodes go on hills and roofs.

A clear line between the antennas is not quite enough. The energy that arrives fills a cigar-shaped volume around the line, the first Fresnel zone: the set of paths no more than half a wavelength longer than the straight one. Its radius at the midpoint is 8.66 times the square root of the distance in kilometres divided by the frequency in gigahertz, in metres. A 1 km link at 2.44 GHz has a zone 5.5 m in radius; at 433 MHz it is 13 m. Engineers aim to keep at least 60 % of it clear. Two people holding radios at chest height 1 km apart have nearly half of that zone underground.

![The line of sight clears the obstacle, but the zone around it does not](propagation-fresnel.png)

## Reflections and fading

Indoors and in streets, a receiver gets many copies of the same signal, each by a different route. Where two copies arrive half a wavelength out of step, they cancel. Moving the receiver half a wavelength, 6 cm at 2.4 GHz or 35 cm at 433 MHz, can take it from a peak to a null. With many paths and no strong direct one, the signal follows what is called Rayleigh fading, and it spends about 1 % of the time 20 dB or more below its average. On a moving car this turns into a rapid flutter that radio amateurs call picket fencing.

Modern Wi-Fi works with multipath rather than against it. It spreads each transmission over dozens of narrow subcarriers, so a null wipes out only a few, and the Alfa's two antennas form a 2×2 MIMO system that uses separate paths to carry two data streams at once.

## Walls, water and wavelength

The 433 MHz band reaches through a house far better than 2.4 GHz, and three effects add up to the difference. The first is antenna aperture: as the decibels chapter shows, the same distance costs 15 dB more at 2.44 GHz than at 433.92 MHz.

The second is absorption in the wall. The ITU's model for building materials, Recommendation P.2040, gives concrete a conductivity that climbs with frequency. By its figures, 20 cm of concrete absorbs about 6.6 dB at 1 GHz, 13 dB at 2.4 GHz and 25 dB at 5.5 GHz, before counting what reflects off its faces. A 12.5 mm sheet of plasterboard absorbs about a quarter of a decibel at 2.4 GHz. Metal stops all of these frequencies, including foil-backed insulation and the thin metal coatings on energy-saving windows.

The third is diffraction. Waves bend around edges that are not much larger than their wavelength, so a 69 cm wave curls around door frames and corners where a 12 cm wave leaves a sharp shadow.

Water absorbs 2.4 GHz too, which is why bodies and wet leaves weaken Wi-Fi.

## Ground wave and skip

Below a few megahertz, vertically polarised waves follow the curve of the earth as a ground wave, losing less over seawater than over dry land. Medium-wave AM stations cover their regions this way by day. Lower still, the time signals WWVB on 60 kHz from Fort Collins, Colorado, and DCF77 on 77.5 kHz from Mainflingen near Frankfurt set radio-controlled clocks across most of a continent.

In December 1901 Guglielmo Marconi reported receiving the letter S in Morse at St John's, Newfoundland, sent from Poldhu in Cornwall, around a curve of the earth that straight-line waves could not follow. In 1902 Arthur Kennelly and Oliver Heaviside each proposed a conducting layer high in the atmosphere. Edward Appleton measured its height in 1924 and received the 1947 Nobel Prize in Physics; the region, ionised by sunlight, is now called the ionosphere. HF signals between 3 and 30 MHz bend back from its F layer, 150 km and more up, and can reach the other side of the world in several hops. The lower D layer absorbs medium-wave signals by day and fades away after sunset, which is why distant AM stations appear at night.

## Try it

Open a terminal and run:

```
watch -n1 iw dev wlan0 link
```

The `signal` line is the access point's strength in dBm, refreshed every second.

1. Stand in the same room as the access point and note the signal.
2. Slide the Zero along a table 1 cm at a time over about 15 cm, pausing at each step. The reading swings by several dB within a few centimetres: multipath fading, with nulls about 6 cm apart.
3. Carry it through one wall, then two, and average a few readings at each stop. Note what each wall is made of.
4. Plug in the Alfa (the built-in radio has no 5 GHz) and open `channels`. Press `b` to switch between 2.4 and 5 GHz and compare how many neighbouring networks each band shows from the same spot.
5. With the RTL-SDR fitted, open `spectrum` and choose **433 sensors**. Over ten minutes indoors it usually picks up sensors from neighbouring houses and passing cars, through the same walls.

After dark, `spectrum`, **radio**, **am broadcast** often finds distant stations that were absent at midday. The kit dipole hears only the strong ones; a long wire antenna hears more.
