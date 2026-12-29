---
title: Air pressure and humidity
sub: Temperature, dew point and the barometer
kit: M5 ENV Pro Unit (BME688) on the Grove port
apps: sensors, weather
see: air-quality, i2c, imu
facts:
  Chip: Bosch BME688 (M5 ENV Pro), I2C 0x77
  Pressure: 300–1100 hPa, ±0.6 hPa absolute
  Relative: ±0.12 hPa, about 1 m of height
  Humidity: ±3 % RH, responds in about 8 s
  Temperature: ±0.5 °C between 0 and 65 °C
---
The basic readings of any weather station are the temperature of the air, how much water vapour it carries, and how much it weighs. The M5 ENV Pro Unit does all three with one Bosch BME688, a chip 3 mm square with a small opening in its lid. Each number has its own physics and its own way of being wrong.

## Temperature and self-heating

Measuring the temperature of the chip is easy. Making the chip's temperature equal the air's is the hard part. Any current flowing nearby warms the sensor, and a device held in a hand or lying in the sun reports its own temperature, not the room's. The Zero's motion sensor shows the effect plainly: its built-in thermometer reads 45 to 48 °C because it sits beside the processor. The ENV Pro hangs on a cable for this reason, and it reads truest with a few centimetres of air between it and anything warm.

## Humidity and dew point

Most electronic humidity sensors are small capacitors whose insulating layer is a polymer that absorbs water vapour; the capacitance follows the moisture. What they report is relative humidity, the amount of vapour as a percentage of the most the air could hold at its current temperature. That maximum rises steeply with warmth, nearly doubling for every 10 °C. Warming a room therefore lowers its relative humidity although no water has left it.

The dew point avoids that confusion. It is the temperature to which the air would have to cool for its vapour to start condensing, and it only changes when water is added or removed. Air at 20 °C and 50 % relative humidity has a dew point of about 9 °C; a glass of water colder than that will fog on the outside. The US National Weather Service uses it as a measure of how muggy the air feels: a dew point below about 13 °C is comfortable, above about 18 °C oppressive.

## The weight of the air

Air pressure is the weight of the column of air above a surface, divided by its area. At sea level the standard value is 1013.25 hectopascals (hPa), the same number as millibars. Evangelista Torricelli measured it in 1643 with a tube of mercury turned upside down in a dish; the column settled about 76 cm high, held up by the air pressing on the dish. Five years later Florin Périer carried such a tube up the Puy de Dôme at Blaise Pascal's request and found the column several centimetres shorter at the top.

Near sea level the pressure falls by about 12 Pa for every metre of height, which is the density of air (about 1.2 kg/m³) times the pull of gravity. One hectopascal is roughly 8 m of climb. The BME688 resolves pressure changes of about 0.12 hPa, which is why phones and fitness watches use the same kind of sensor to count flights of stairs. In the United States, phones with a barometer pass its readings along with emergency calls, and the FCC's target is a caller's height to within 3 m, about one floor. The same sensor needs no permission on Android, so any app can follow its user up and down a building.

The catch is that the weather moves the pressure too, by 10 to 30 hPa in a few days, which is a few hundred metres of false altitude. Pilots set their altimeters to the sea-level pressure reported by the nearest airport for this reason, and a barometric altimeter on the ground has to be told a known height before it can be trusted.

## Fronts on a barograph

A barograph draws pressure against time. Over days its trace shows the weather systems passing overhead: a slow fall as a low approaches, a trough as its centre or front crosses, a rise behind it. A cold front often has a sharp signature, with the pressure bottoming out and turning upward within an hour while the temperature drops and the wind shifts.

![A typical barograph trace as a cold front passes](atmosphere-front.png)

British shipping forecasts call a fall of 3.6 to 6 hPa in three hours "falling quickly". Meteorologists call a storm whose central pressure drops 24 hPa in 24 hours (scaled for latitude) a bomb, a term from a 1980 paper by Frederick Sanders and John Gyakum. In the tropics the trace has another pattern on calm days: two gentle peaks and two dips every day, swinging by one to two hectopascals. This is an atmospheric tide, driven by sunlight warming the air rather than by the moon.

## Try it

Plug the ENV Pro into the Grove port and open `sensors`. The **ENV** chip fills in and a large temperature appears with humidity and pressure below it.

1. Breathe once onto the sensor from a few centimetres away. Humidity jumps and the temperature line on the sparkline rises, then both settle back over tens of seconds.
2. Work out the dew point from the screen. A rough rule that holds above about 50 % humidity: dew point ≈ temperature − (100 − humidity) / 5. At 22 °C and 60 % that gives 14 °C.
3. Hold the unit near a warm laptop vent, not touching. Temperature rises, relative humidity falls, and the dew point from step 2 stays about the same, since no water was added.
4. Note the pressure, then carry the Zero up several floors. The screen shows whole hectopascals, so the number moves by one for roughly every 8 m of height.
5. Compare the reading with the sea-level pressure in a local weather report. The difference divided by 0.12 is roughly the height above sea level in metres.

Over a week, a pressure reading noted each morning and evening is a hand-drawn barograph. The `weather` app keeps a shorter record itself: with the ENV Pro plugged in, its now page shows the pressure here and how it moved over the last 3 hours, in shipping-forecast words such as falling slowly.
