---
title: Light and lux
sub: Lumens, the eye's response and a light meter
kit: M5 DLight Unit (BH1750) on the Grove port
apps: sonify, a short Python script in the terminal
see: image-sensors, thermal, i2c
facts:
  Chip: Rohm BH1750FVI (M5 DLight), I2C 0x23
  Reading: 16-bit count; lux = count ÷ 1.2
  Ceiling: about 54,600 lx at default settings
  Peak: 560 nm, near the eye's 555 nm
  Unit: 1 lux = 1 lumen per square metre
---
A light meter answers a question that sounds simple: how bright is it here? Physics and the eye give two different answers. Physics counts energy, in watts. The eye counts only the energy it can see, and some colours far more than others. The units of everyday lighting, the lumen and the lux, belong to the second camp, and a sensor that reports lux has to imitate a human eye.

## Watts and lumens

Radiometric units measure light as energy: the power falling on a surface is its irradiance, in watts per square metre. Photometric units take the same light and weight each wavelength by how bright it looks to an average person. The weighting curve, the luminosity function, was adopted by the International Commission on Illumination (CIE) in 1924 from experiments in which observers matched the brightness of different colours. It peaks at 555 nm, in the green, and falls to almost nothing by 400 nm in the violet and 700 nm in the deep red.

![The eye's sensitivity by wavelength: daylight vision peaks at 555 nm, night vision at 507 nm](light-eye.png)

The scale is fixed by definition: one watt of light at 555 nm is 683 lumens. One watt of infrared is zero lumens, however warm it feels. This is why an old incandescent bulb gave about 15 lumens per watt of electricity, most of its output being invisible infrared, while a modern LED bulb gives well over 100. A lux is one lumen spread over one square metre, and it describes the light arriving at a surface, such as a desk or a page.

## Day eyes and night eyes

The CIE curve describes the cones, the colour receptors that work in daylight. In dim light the rods take over, and they have their own curve, standardised in 1951, which peaks at 507 nm, further toward blue. Jan Evangelista Purkyně noticed the consequence in 1819: at dusk, red flowers turn dark grey well before blue ones fade. Lux is defined with the daylight curve only, so it understates how bright bluish light looks at night.

## How bright things are

The range the eye handles is enormous, and it judges brightness roughly by ratios, not differences. Typical illuminance:

- moonless night with starlight: about 0.001 lx
- full moon on a clear night: 0.05–0.3 lx
- living room in the evening: around 50 lx
- office lighting: 300–500 lx
- overcast day: about 1,000 lx
- daylight in the shade: 10,000–25,000 lx
- direct sunlight: 32,000–100,000 lx

Direct sun is several hundred thousand times brighter than the full moon, yet both look like ordinary daylight and ordinary moonlight once the eye has adapted.

## A photodiode that sees like an eye

The DLight Unit carries a Rohm BH1750FVI. Inside is a silicon photodiode, which turns photons into a small current, behind a filter that shapes its response to approximate the eye's curve, peaking at 560 nm. Bare silicon responds well into the infrared, out to about 1,100 nm, so without the filter a halogen lamp would read far too bright.

The chip integrates the current for about 120 ms per reading in its high-resolution mode. That window spans several cycles of the 100 or 120 Hz flicker of mains-powered lamps, so the flicker averages out. The result is a 16-bit count, and dividing by 1.2 gives lux. The datasheet allows that factor to range from 0.96 to 1.44 between individual chips, so an uncalibrated reading can be off by about 20 %. At default settings the count tops out at 65,535, which is about 54,600 lx: direct summer sun saturates it. The resolution is 1 lx, too coarse for moonlight.

A light sensor beside a screen also sees the screen. In 2017 Lukasz Olejnik and Artur Janc showed that a web page allowed to read a device's ambient light sensor could tell when a link on screen changed colour, which reveals the sites a person has visited, and could slowly read other content off the display the same way. Browser makers responded by rounding the readings and limiting how often a page may take them.

## Try it

Plug the DLight into the Grove port and open `sensors`: the **DLight** chip fills in and a light bar with the lux value appears at the bottom, with or without the ENV Pro. To watch the raw count line by line instead, close `sensors` and power the Grove port:

```
cd /sys/class/leds
echo 1 > grove_fun/brightness
echo 1 > grove_5v_out/brightness
```

Then save this as `~/tmp/lux.py` and run `python3 ~/tmp/lux.py`:

```
from smbus2 import SMBus, i2c_msg
import time
b = SMBus(1)
b.write_byte(0x23, 0x10)
while True:
    time.sleep(0.5)
    m = i2c_msg.read(0x23, 2)
    b.i2c_rdwr(m)
    hi, lo = list(m)
    n = hi * 256 + lo
    print(round(n / 1.2))
```

1. Point the sensor at the ceiling of a lit room and compare the number with the list above.
2. Hold a phone's torch 20 cm from the sensor, then 40 cm. Doubling the distance cuts the light to roughly a quarter, the inverse-square law.
3. Take the Zero outside on a clear day and move from shade into direct sun. In full sun the reading stops near 54,600 and stays there: the counter is full.
4. On a moonlit night the reading is 0. The light is real but below one count.

To hear the same thing, open `sonify` and choose **light**, then pass a hand over the sensor: the tone drops as the shadow crosses it.
