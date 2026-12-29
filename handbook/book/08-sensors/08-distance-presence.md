---
title: Distance and presence
sub: Laser rangers, PIR and presence radar
kit: M5 Unit ToF (VL53L0X) on the Grove port
apps: a short Python script in the terminal
see: thermal, light, radiation
facts:
  Unit ToF: VL53L0X, up to about 2 m, I2C 0x29
  ToF4M: VL53L1X, 4–400 cm, 27° field
  Laser: 940 nm VCSEL, Class 1 (eye-safe)
  PIR: pyroelectric, sees change, not presence
  TMOS: ST STHS34PF80, still people, 80° field
---
A hallway light switches on when someone walks past. An office ceiling sensor has a harder job: telling whether anyone is still at a desk after the movement stops. A camera focusing in the dark needs a number instead, the distance to the nearest surface. Each job falls to a different kind of sensor.

## Timing light

Light covers about 30 cm in a nanosecond. A target 1 m away returns a reflection after 6.7 ns, and resolving a millimetre means resolving 6.7 picoseconds. Time-of-flight rangers such as ST's VL53L0X and VL53L1X manage this by brute repetition. A VCSEL (vertical-cavity surface-emitting laser, the same kind of laser as in a computer mouse) fires short pulses of infrared at 940 nm, and the receiver is an array of SPADs, single-photon avalanche diodes. Each SPAD works on the same principle as a Geiger tube: one photon triggers an avalanche and a full-size pulse. The chip times the returning photons over many pulses and reports the distance in millimetres.

The 940 nm wavelength sits in a dip in sunlight caused by water vapour in the air, which keeps background photons down. Sunlight still reduces the range outdoors, and so does a dark target, since fewer photons come back. The laser is Class 1, safe for the eye under all normal use. The VL53L0X reaches about 2 m in good conditions; the VL53L1X in M5's ToF4M Unit reaches 4 m and can narrow its 27° field of view to a smaller patch. Both report one distance for the whole cone. Phones use multi-zone versions of the same chip, with up to 8 × 8 zones, to help their cameras focus in the dark.

## Passive infrared

The motion sensor in a security light measures nothing at all in a still room. Its element is a pyroelectric crystal, such as lithium tantalate, which produces a surface charge only while its temperature is changing. Steady warmth, however strong, gives no signal. The detector holds two such elements wired against each other, so a change that reaches both at once, like the room warming or a cloud passing, cancels out.

In front sits a plastic Fresnel lens divided into facets, each projecting a different slice of the room onto the elements. Augustin Fresnel designed the stepped lens for French lighthouses, the first lit at Cordouan in 1823, because it bends light like a thick lens with a fraction of the glass. A person walking across the room moves their 9 µm glow from one slice to the next, and each crossing produces a pulse. A person sitting still produces none, which is why office lights switch off on someone reading. The M5 PIR Unit uses an AS312 detector: its output goes high on motion and holds for about two seconds after the last pulse.

ST's STHS34PF80, in M5's TMOS PIR Unit, takes a different approach. It is a small array of thermal MOS transistors that measure the infrared level itself, from 5 to 20 µm, rather than its change. It can report a person who is present but still, up to about 4 m away across an 80° field.

## Presence radar

Millimetre-wave presence sensors, usually at 24 or 60 GHz, send out a chirp, a signal that sweeps steadily in frequency. The echo comes back slightly late, so at any instant it differs in frequency from the outgoing chirp by an amount proportional to the distance. The phase of the echo shows much smaller movements. At 60 GHz the wavelength is 5 mm, and a movement of 2.5 mm toward the sensor turns the phase of the echo through a full cycle. That is enough to see a sleeping person's chest rise and fall. Radar also passes through thin plastic and fabric, so such sensors can be hidden in a ceiling fitting. Seeed and DFRobot sell such modules for hobby use.

## Being sensed

Presence sensors watch quietly. Offices use ceiling PIR and radar units to log which desks and meeting rooms are in use, and the data often feeds a building-management system rather than only switching the lights. A PIR transmits nothing, so no radio scanner finds it. The giveaway is its window: a faceted white dome or a small dark lens, often with an LED that blinks when it triggers. Alarm sensors labelled dual-technology pair the PIR with a microwave Doppler detector, usually near 10.5 GHz. A 24 or 60 GHz presence radar transmits continuously but far above what hobby receivers cover (the HackRF stops at 6 GHz), so it too is found by looking, often as a plain plastic panel facing the room.

PIR detectors respond best to movement across their field, which crosses many lens zones, and worst to movement straight toward them. Installers therefore aim them across the likely path through a room, not along it.

## Try it

Plug the ToF Unit into the Grove port, power the port and install Adafruit's driver once:

```
cd /sys/class/leds
echo 1 > grove_fun/brightness
echo 1 > grove_5v_out/brightness
pip3 install --user \
  --break-system-packages \
  adafruit-circuitpython-vl53l0x \
  adafruit-extended-bus
```

Save this as `~/tmp/tof.py` and run `python3 ~/tmp/tof.py` (ctrl-c stops it). It prints the distance in millimetres three times a second.

```
from adafruit_extended_bus import \
    ExtendedI2C
import adafruit_vl53l0x, time
t = adafruit_vl53l0x.VL53L0X(
    ExtendedI2C(1))
while True:
    print(t.range, "mm")
    time.sleep(0.3)
```

1. Aim at a wall and compare the reading with a tape measure.
2. Hold a sheet of white paper and then a black sweater at the same distance. The dark target gives noisier readings and drops out sooner as it moves away.
3. Aim through a window at something outside. The reading jumps between the glass and the far side, or fails.
4. Find a motion-sensing light in your own home. Walk across its view at a steady pace from about 4 m, then walk slowly straight toward it from the same spot. The first triggers it early; the second usually gets much closer before it does.
5. Stand still in its view until the light goes out, then wave from the far side of a closed window. Nothing happens: glass blocks the 9 µm infrared a body gives off.
