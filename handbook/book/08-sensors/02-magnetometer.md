---
title: Magnetometers
sub: Compasses, Earth's field and the figure eight
apps: sonify, compass
see: imu, the-zero
facts:
  Chip: Bosch BMM150, three axes
  Sensing: FlipCore on x and y, Hall plate on z
  Range: ±1300 µT (x, y), ±2500 µT (z)
  Resolution: about 0.3 µT
  Earth: 25–65 µT at the surface (NOAA)
---
A magnetometer measures the strength and direction of the magnetic field around it. The needle of a hand compass does this in the simplest way, by turning until it lines up with the field. An electronic compass has no moving parts: it measures the field along three fixed axes and computes the heading from the numbers. The Zero's is a Bosch BMM150, connected to the motion sensor's auxiliary bus and read through Linux IIO.

## The Earth's field

Most of the Earth's field comes from currents in the liquid iron of the outer core. At the surface it is weak, between about 25 and 65 microtesla (µT), weakest over the South Atlantic and strongest near the magnetic poles. For scale, a fridge magnet makes around 5,000 µT at its face. Older literature uses the gauss: 1 gauss is 100 µT, and the Linux driver reports in gauss.

The field is not horizontal. Away from the magnetic equator it dips into the ground, and the angle below the horizontal is called the inclination. In Los Angeles it is about 59°, in Boston about 66°, so the downward part of the field is larger than the part that points north. A compass uses only the horizontal part, about 20 to 24 µT in those cities.

Magnetic north is also not true north. The angle between them, the declination, depends on place and drifts year by year. In 2026 it is about 11° east in Los Angeles, 14° west in Boston and close to zero in London. Navigation systems correct for it with the World Magnetic Model, which NOAA and the British Geological Survey reissue every five years; WMM2025 came out in December 2024.

## Three ways to sense a field

The Hall effect, found by Edwin Hall in 1879, is the simplest. A current flowing through a thin conductor in a magnetic field is pushed to one side, and a small voltage appears across the strip in proportion to the field. Hall sensors are cheap and easy to put on a chip, and many phone compasses use them.

Magnetoresistive sensors use a thin film of a nickel-iron alloy whose resistance changes with the angle between its magnetisation and the current. The effect was described by William Thomson, later Lord Kelvin, in 1856. They are more sensitive than Hall plates.

The third family, the fluxgate, drives a soft magnetic core back and forth between saturation in one direction and the other with a coil. An outside field makes the core flip earlier in one direction than in the other, and a second coil picks up the difference in timing. Bosch's FlipCore is a fluxgate of this kind made small enough for a chip. The BMM150 uses it for the two horizontal axes and a Hall plate for the vertical one.

## Hard iron and soft iron

The sensor measures every field at its location, including the device's own. Magnets in speakers, magnetised screws and the currents on the board add a field that turns with the device. This is called hard-iron error. It adds a fixed offset to each axis, so if the device is rotated through every direction, its readings trace a sphere whose centre sits away from zero.

![Rotating the device flat: readings trace a circle whose centre is shifted by the device's own field](magnetometer-hard-iron.png)

Soft-iron error comes from material that is not a magnet but bends the field near it, such as steel shields and batteries. It stretches the sphere into an ellipsoid. Calibration collects readings in many orientations, fits the ellipsoid, and stores an offset and a scale for each axis. The figure-eight motion a phone asks for is a quick way to sweep the sensor through enough orientations to make that fit. A heading is also wrong whenever the device is tilted, unless the tilt from the accelerometer is used to rotate the reading back to level; this step is called tilt compensation.

On the Zero both corrections are missing. The `compass` app smooths its heading but neither calibrates nor compensates for tilt, and readings at rest have come out above 100 µT, more than the Earth produces anywhere. Most of that is the Zero's own field.

## Magnets and floor plans

The same sensitivity makes a magnetometer a short-range detector. Many GPS trackers hidden on cars sit in cases held on by strong magnets, and a magnet's field falls off with the cube of distance: overwhelming at a couple of centimetres, lost in the Earth's field a hand's width away. A slow sweep close to a surface finds them where a radio check cannot, since many trackers transmit only in short bursts.

Compass data also leaks. The steel in a building bends the Earth's field into a pattern that is stable for years, and indoor positioning services such as IndoorAtlas locate phones from that pattern alone. Phones hand magnetometer readings to any app without a permission prompt, so an app with no access to location can still learn something about where its user walks.

## Try it

1. Open `sonify` and choose **magnetometer**. Press `space` to mute if wanted. The big number is the total field in gauss; multiply by 100 for µT. Compare it with the 25–65 µT range above.
2. Lay the Zero flat on a wooden or plastic table, away from laptops and steel legs. Turn it slowly through one full circle and note the highest and lowest values of x, then of y, in the `x y z` row.
3. For each axis, half the sum of the highest and lowest is the hard-iron offset; half their difference is the horizontal part of the Earth's field. At mid-northern latitudes the second figure lands near 0.2 G (20 µT). If the offsets are larger than that, an uncalibrated heading can barely turn.
4. Bring a pair of steel scissors close without touching. The field changes even though scissors are not magnets: that is soft iron at work.
5. Open `compass` and face a direction known from a map, such as a straight street. The difference between the reading and the map is the sum of declination and the Zero's uncorrected errors. Press `d` and type your area's declination, such as `11e` or `14w`: the title shows it, the heading becomes true, and what is left of the difference is the Zero's own error.

With **magnetometer** open in `sonify`, sweep the Zero slowly along the wheel arches and under the bumpers of your own car, a few centimetres from the metal. A tracker's magnet usually shows as a sharp, local jump, much steeper than the gentle changes along the steel body.
