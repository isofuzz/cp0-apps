---
title: Air quality
sub: Gas sensors, VOCs and what CO2 really says
kit: M5 ENV Pro Unit (BME688)
apps: a short Python script in the terminal
see: atmosphere, i2c, linux-shell
facts:
  Gas sensor: BME688 metal-oxide hotplate
  Heater: 200–400 °C; about 12 mA at 320 °C
  Raw output: resistance in ohms, not ppm
  Real CO2: NDIR, e.g. Sensirion SCD41
  Outdoors: about 425 ppm CO2 (NOAA, 2025)
---
The BME688 in the ENV Pro has a fourth sensor next to its thermometer, hygrometer and barometer: a gas sensor. Unlike the other three, it does not measure one physical quantity. It reports a single electrical resistance that responds to hundreds of different gases at once, and turning that number into anything with units takes software, assumptions or a second instrument.

## Metal oxide on a hotplate

The gas sensor is a thin film of metal oxide laid over a heater on a suspended membrane, small enough to reach several hundred degrees within a fraction of a second on about 12 mA. The design goes back to Naoyoshi Taguchi, who developed tin dioxide sensors in Japan in the 1960s after a series of gas explosions there, and sold them as household gas-leak alarms.

At 200 to 400 °C, oxygen from the air sticks to the oxide surface and captures free electrons from the film, so in clean air the film resists current strongly. Gases that react with that oxygen, such as alcohol, acetone, carbon monoxide and the many volatile organic compounds (VOCs) that come off paint, cooking, cleaning products and people, use it up and hand the electrons back. The resistance falls. More reactive gas means lower resistance, but the sensor has no way to say which gas did it.

Water vapour also lowers the resistance, as does a change in heater temperature. The temperature can be turned to advantage: different gases react best at different temperatures, and the BME688 can step its heater through a profile of up to ten temperatures, recording a resistance at each. The resulting pattern is a crude fingerprint, and Bosch offers free software, BME AI-Studio, for training a classifier on it.

## Indices and estimates

Bosch's closed library, BSEC, turns the resistance into an index of air quality (IAQ) from 0 to 500. The index is relative. Over a history of up to four days the library adjusts itself so that about 25 means the best air this particular sensor has usually seen and about 250 means typical polluted air. Two sensors in different homes can show the same IAQ in very different air.

BSEC also reports a "CO2 equivalent" in parts per million. Bosch's own datasheet says the sensor does not measure carbon dioxide; carbon dioxide is one of the few gases that barely affects it. The figure is derived from the average link between CO2 and the VOCs people exhale. In a room where breathing is the only source of both, it moves in the right direction. A bottle of hand sanitiser or a felt marker sends it soaring with no extra CO2 at all.

## Measuring CO2 properly

Carbon dioxide absorbs infrared light strongly near 4.26 µm. A non-dispersive infrared (NDIR) sensor shines infrared through a chamber and measures how much of that band goes missing. The Sensirion SCD41, inside M5's CO2L Unit, uses a photoacoustic variant: pulsed infrared heats the CO2 molecules in a tiny chamber, they expand in step with the pulses, and a microphone hears the pressure wave. It reads 400 to 5,000 ppm, within ±(50 ppm + 2.5 %) up to 1,000 ppm.

Outdoor air held about 425 ppm of CO2 in 2025 by NOAA's global average. Each exhaled breath carries about 4 %, or 40,000 ppm, so indoor CO2 above the outdoor level is a direct measure of how much of the air has already been breathed. At 1,000 ppm indoors, roughly one and a half percent of each breath has passed through someone else's lungs. Levels above about 1,000 ppm are widely read as a sign of poor ventilation.

## Try it

The `sensors` app shows the gas resistance in kilohms under the temperature graph, as `gas --` until the heater has reached temperature. To log it next to the humidity, use the `bme680` Python library already on the Zero. Close `sensors` first, plug in the ENV Pro and power the Grove port:

```
cd /sys/class/leds
echo 1 > grove_fun/brightness
echo 1 > grove_5v_out/brightness
```

Save this as `~/tmp/gas.py` and run `python3 ~/tmp/gas.py` (ctrl-c stops it). Each line is the resistance in ohms and the relative humidity.

```
from bme680 import *
import time
s = BME680(0x77)
s.set_gas_heater_temperature(320)
s.set_gas_heater_duration(150)
s.select_gas_heater_profile(0)
s.set_gas_status(ENABLE_GAS_MEAS)
while True:
    s.get_sensor_data()
    d = s.data
    if d.heat_stable:
        g = int(d.gas_resistance)
        print(g, round(d.humidity))
    time.sleep(2)
```

1. Watch the first few minutes. The resistance creeps upward as the hotplate burns off what settled on it while cold. Wait until it levels off.
2. Breathe gently on the sensor. Humidity climbs and the resistance drops, from both the water and the VOCs in breath.
3. Open a felt marker or a bottle of hand sanitiser a hand's width away. The resistance falls by a large factor within seconds, then recovers over minutes once the source is removed.
4. Try a cut onion, coffee or a closed cupboard. Each moves the number; none of them can be told apart from it.

With an SCD41 in the room as well, step 3 would leave the CO2 reading untouched, while two people talking in a closed room would push it up steadily.
