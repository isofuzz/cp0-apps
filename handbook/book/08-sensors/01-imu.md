---
title: Motion sensors
sub: Accelerometers, gyroscopes and the sense of down
apps: sonify, sensors
see: magnetometer, i2c, the-zero
facts:
  Chip: Bosch BMI270, accelerometer + gyroscope
  Accel range: ±2 to ±16 g (the Zero uses ±8 g)
  Gyro range: ±125 to ±2000 °/s (Zero: ±2000)
  Package: 2.5 × 3.0 × 0.83 mm, 14-pin LGA
  On the Zero: I2C-1 at 0x68, read through Linux IIO
---
An inertial measurement unit, or IMU, is the part of a phone or a game controller that knows which way is down and how fast the device is turning. The Zero carries one soldered to its board: a Bosch BMI270, which holds a three-axis accelerometer and a three-axis gyroscope in a package 2.5 by 3 millimetres. Both are MEMS devices (micro-electro-mechanical systems), moving structures etched out of silicon in the same kind of factory that makes chips.

## A mass on springs

A MEMS accelerometer is a small slab of silicon, the proof mass, held by thin silicon springs over a fixed frame. Fingers on the mass interleave with fingers on the frame like the teeth of two combs, a few micrometres apart. When the package accelerates, the mass lags behind and the gaps on one side shrink while those on the other side grow. Each pair of fingers is a capacitor, so the chip reads acceleration as a tiny difference in capacitance, one axis per structure.

![A proof mass on springs; its comb fingers form capacitors with the fixed frame](imu-mems.png)

The sensor measures the push needed to keep the mass moving with the case, which is why a device lying still on a table reads about 9.8 m/s² upward rather than zero. The table is pushing it. In free fall the reading drops to zero on all three axes, and many laptops once used exactly that signal to park their hard-disk heads before landing.

Analog Devices put the idea into mass production in 1991 with the ADXL50, a single-axis accelerometer for car airbags with the sensing structure and its electronics on one chip.

## Gravity as a reference

Because gravity is always present, an accelerometer at rest is a tilt sensor. The direction of the 1 g vector in the chip's own axes gives two angles: pitch, the nose up or down, and roll, the tilt to either side. What gravity cannot give is heading. Turning the device flat on a table leaves the gravity vector exactly where it was, so the third angle, yaw, has to come from somewhere else: the magnetometer, or the gyroscope.

## Coriolis and the gyroscope

A MEMS gyroscope has no spinning wheel. It has a mass that is driven to vibrate back and forth at its resonant frequency, in the kilohertz range. When the chip rotates, the moving mass feels the Coriolis force, described by Gaspard-Gustave de Coriolis in 1835: a sideways push at right angles to both the motion and the axis of rotation, proportional to the rate of turn. The mass begins to wobble sideways in step with its drive, and capacitive fingers pick up that wobble. The output is angular rate in degrees or radians per second, not an angle.

## Drift and fusion

To get an angle from a gyroscope, the rate is added up over time, and any small error is added up with it. The BMI270's datasheet allows a zero-rate offset of ±0.5 °/s at room temperature. Left uncorrected, that alone turns into 30° of error after one minute. The accelerometer has the same problem in a harsher form: position is acceleration integrated twice, and an offset of 20 mg (the datasheet's figure) grows to almost 10 m of false travel in ten seconds.

The two sensors fail in opposite ways. The gyroscope is smooth and quick but wanders over seconds; the accelerometer is noisy and confused by any real motion but has no long-term drift, because gravity does not move. Sensor fusion combines them. The simplest version, a complementary filter, follows the gyroscope from moment to moment and pulls the result slowly toward the tilt the accelerometer reports. Kalman filters and the Madgwick filter (2010), common in hobby flight controllers, do the same job with better weighting and bring in the magnetometer to pin down yaw.

On the Zero the BMI270 sits on the internal I2C bus at address 0x68. The chip also reports its own temperature, which reads 45 to 48 °C because it sits next to the processor, and has a step counter built in for wrist-worn devices.

## What motion gives away

A motion sensor records more than tilt. In 2011 Liang Cai and Hao Chen showed with TouchLogger that the small rotations of a phone as a thumb taps different parts of its screen are enough to guess the digits typed. In 2014 Yan Michalevsky, Dan Boneh and Gabi Nakibly used a phone's gyroscope as a crude microphone and recognised spoken digits from its vibrations. Accelerometer traces of a drive have been matched against road maps to recover the route, and the tiny factory calibration errors of each sensor can tell one phone from another.

None of this needed a permission prompt on the phones studied. Since then Android 12 has capped motion sensors at 200 samples per second for apps without a special permission, and Safari on the iPhone has asked before giving web pages motion data since 2019. On the Zero the kernel's IIO (industrial I/O) driver exposes the IMU as plain files under `/sys/bus/iio/devices/`, readable by every program without asking.

## Try it

1. Lay the Zero flat and open a terminal. Run `grep . /sys/bus/iio/devices/*/name`, `cd` into the directory whose name is `bmi270`, then run `cat in_accel_[xyz]_raw`. The third number, z, is around 4,100 counts. Multiplied by the scale in `in_accel_scale` (0.002394), that is about 9.8 m/s², gravity. Stand the Zero on one edge and read again: the large value moves to another axis.
2. Open `sonify` and choose **tilt**. Press `space` if silence is preferred. Tilt the Zero slowly forward and back and watch pitch run from 0 toward ±90°. Then lay it flat and rotate it on the table: pitch and roll stay put. This is the missing third angle.
3. Press `esc` and choose **motion**. Leave the Zero still on the table. The spin value is small but not zero: that remainder is the gyroscope's offset and noise, the quantity that becomes drift. Twist the Zero and the spin and the tone rise with the rate of turn.

With nothing on the Grove port, `sensors` shows pitch, roll and yaw. It does no fusion: its yaw is the compass heading, so a fridge magnet brought near the Zero moves yaw alone.
