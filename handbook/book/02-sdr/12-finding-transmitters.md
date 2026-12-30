---
title: Finding transmitters
sub: Bug sweeps, near and far fields, and their limits
kit: RTL-SDR Blog V4, a low-power FM transmitter
apps: bugsweep, spectrum
see: antennas, propagation, cellular, wifi-cameras
facts:
  Sweep range: 24–1766 MHz (dongle 0.5–1766)
  Near field: within about λ/2π of the source
  At 433 MHz: λ = 69 cm, near field ≈ 11 cm
  Far field: power falls with distance squared
  Method: baseline, sweep, compare, locate
---
A radio bug is a microphone, a battery and a small transmitter, sometimes no bigger than a coin. Professional sweeps for them are called TSCM, technical surveillance countermeasures, and their core method is old and simple: find a signal that is stronger inside the room than outside it, then follow it to its source. The cheapest bugs transmit FM in or near the broadcast band, where an ordinary radio can listen. Others use VHF and UHF, the ISM bands, the mobile networks, or analogue video senders at 1.2, 2.4 or 5.8 GHz.

## The Thing

The most famous bug transmitted nothing at all. In August 1945 a delegation of Soviet schoolchildren presented the American ambassador in Moscow, Averell Harriman, with a carved wooden Great Seal of the United States. It hung in the ambassador's study for seven years. Inside was a device designed by Léon Theremin: a small metal cavity with a thin membrane and a short antenna, no battery and no electronics. When a transmitter outside the building beamed a radio signal at it, the cavity re-radiated that signal, modulated by the sound striking the membrane.

A passive device like that is invisible to a sweep unless someone happens to be illuminating it at the time. Passive RFID tags work the same way, answering only when a reader's field reaches them.

## Near and far fields

Close to an antenna the field is dominated by energy stored around it rather than radiated away. This reactive near field extends to roughly λ/2π, about a sixth of a wavelength: 11 cm at 433 MHz, 30 cm at 160 MHz. Inside it, the field strength falls very steeply with distance, as the cube or faster. Beyond a few wavelengths is the far field, where the wave has detached and its power falls with the square of distance: half the distance, four times the power, 6 dB.

For a search this means two different regimes. Across a room the signal changes slowly, so a reading a metre further on barely differs, and reflections from walls and furniture add peaks and nulls half a wavelength apart. In the last few tens of centimetres the level rises sharply. A sweeper moves slowly, trusts the trend rather than single readings, and reduces the receiver gain as the signal grows so that the meter keeps responding instead of sitting at its limit.

## What bugsweep does

`bugsweep` follows the TSCM method with the dongle. It sweeps a preset list of bands with `rtl_power`: **bugs** covers the broadcast FM band, 130–180 MHz, 300–500 MHz, the 850 and 900 MHz cellular and ISM range, 1.2 GHz video and the top of the dongle's range; **ism** checks only the 315, 433, 868 and 915 MHz bands, quickly; **full** sweeps everything from 24 to 1766 MHz, slowly.

The first sweep is a baseline, taken somewhere trusted such as a hallway or outdoors. It records everything that is everywhere: broadcast and TV towers, mobile networks, pagers, aircraft, and the Zero's own electrical noise. The second sweep is taken in the room. The app subtracts one from the other, bin by bin. A carrier at least 10 dB above the baseline and 8 dB above the room's local noise floor is a suspect; in bands full of legitimate towers, which swing with walls and windows, it needs 6 dB more. A carrier 20 dB or more above the baseline, in a band bugs use, raises an ALERT.

Picking a suspect opens a locator. The app streams raw samples around that frequency with `rtl_sdr`, measures the level about eight times a second, and turns it into a meter, a warmer-or-colder trend and a beep that rises in pitch.

## What a sweep proves

The dongle cannot hear 2.4 or 5.8 GHz, where most Wi-Fi cameras and many video bugs live (the `findcam` app covers those). Wired microphones, recorders that store audio for later and bugs that are switched off send nothing to find. A device that transmits in short bursts may fall between sweeps, which is why a second sweep helps, and why the watch mode (`w`) keeps sweeping and counts how many passes heard each suspect: a real bug is there both times, while weather sensors and key fobs come and go. A phone in the room shows up on its own uplink, so it belongs in another room or in airplane mode during a sweep.

A CLEAR result therefore means only that nothing in the covered bands was louder in the room than outside, at the moment of the sweep. Professional sweeps add a slow physical search, thermal imaging for warm electronics, inspection of wiring and the network, and a non-linear junction detector, which finds semiconductors whether or not they are powered. A SUSPECT is a lead, not proof: most turn out to be a neighbour's device or a reflection.

The law draws two lines. Sweeping premises one controls is legal almost everywhere, but jamming a suspected bug is not; in the United States the FCC forbids operating any jammer. A device that is found is evidence, best photographed and left in place for the police or a lawyer, since removing it can destroy fingerprints and the chance to learn who placed it.

## Try it

A test bug of your own makes the exercise concrete. A small FM transmitter of the kind used to play a phone through a car radio is ideal: it sends a steady carrier in the broadcast band at very low power.

1. Open `bugsweep`. Use `left` and `right` to choose the **bugs** preset. In the hallway or outside, press `b` to take the baseline.
2. Switch on the test transmitter, hide it somewhere in the room, put your phone away, and press `s` in the room.
3. The result is CLEAR, SUSPECT or ALERT, followed by the suspects: frequency, decibels above the baseline and a hint such as `FM bcast or FM bug`. The test transmitter's frequency should be near the top.
4. Press `enter` on it to locate. Walk slowly and follow the meter and beep. Press `g` to step the gain down when the meter pegs. The sharp rise in the last half metre is the near field.
5. Switch the transmitter off and press `s` again. The suspect disappears, as a bug that is turned off would.

Only sweep rooms you own or have permission to search.
