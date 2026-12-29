---
title: Thermal imaging
sub: Seeing heat, emissivity and why shiny metal lies
kit: M5 Thermal Unit (MLX90640) on the Grove port
apps: Adafruit's MLX90640 driver in a terminal script
see: light, image-sensors, distance-presence
facts:
  Band: long-wave infrared, about 8–14 µm
  MLX90640: 32 × 24 thermopile pixels, I2C 0x33
  Field: 55° × 35° or 110° × 75°
  Range: −40 to 300 °C, 0.5–64 frames/s
  USB cams: 256 × 192 microbolometer (e.g. TC001)
---
Every object warmer than absolute zero gives off electromagnetic radiation, and the warmer it is, the more it emits and the shorter the wavelength. The sun's surface glows mostly in visible light. A person, a coffee mug and a wall glow too, at wavelengths about twenty times longer, far into the infrared. A thermal camera is a camera for that light.

## Heat as light

William Herschel found the infrared in 1800 by moving a thermometer through the spectrum from a prism and noticing that it warmed most just beyond the red end, where nothing was visible. The peak wavelength of an object's glow follows Wien's law: 2,898 µm divided by its temperature in kelvin. Skin at about 305 K peaks near 9.5 µm; the sun at 5,800 K, near 0.5 µm.

That puts everyday temperatures in a convenient place. Between about 8 and 14 µm the atmosphere lets infrared through almost untouched, a gap between the absorption bands of water vapour and carbon dioxide, and thermal cameras are built for this window. Ordinary glass is opaque to it. A thermal camera pointed at a window sees the temperature of the glass and, often, a reflection of whoever is holding the camera. Lenses for these cameras are made of germanium or special infrared glasses instead.

## Thermopiles and bolometers

A thermocouple produces a small voltage when its two junctions sit at different temperatures (the Seebeck effect, 1821). A thermopile is many of them in series, with the hot junctions on a thin membrane that absorbs infrared and the cold junctions on the frame around it. The voltage tracks how much warmer the scene has made the membrane. Ear thermometers use a single thermopile.

The Melexis MLX90640 puts 768 of them in a grid 32 wide and 24 high, behind a lens in a metal can about 9 mm across. Each pixel differs slightly, so the chip stores calibration constants for every pixel in its memory, and turning a frame into temperatures takes a few hundred lines of arithmetic. At one frame per second the noise is about 0.1 °C.

Handheld thermal cameras use microbolometers instead: tiny bridges of vanadium oxide or amorphous silicon, suspended over the readout chip, whose electrical resistance changes as they warm. Honeywell developed the technology under classified US defence contracts, and it was made public in 1992. Pocket USB-C thermal cameras such as the Topdon TC001 have 256 × 192 pixels at 12 µm spacing, 64 times as many as the MLX90640. Their periodic click is a shutter dropping in front of the sensor so it can recalibrate against a flat, uniform surface.

## Emissivity

A thermal camera measures radiation and converts it to temperature by assuming how well the surface emits. That property, emissivity, runs from 0 to 1. Skin is about 0.98 and most paints, paper and electrical tape about 0.95, close to a perfect emitter. Polished aluminium is around 0.05.

A low-emissivity surface emits little of its own heat and reflects its surroundings instead, like a mirror. A shiny stainless pan of boiling water can read near room temperature, and a polished table shows a warm ghost of the person standing over it. The usual fix is a patch of matte black tape: once it has reached the surface's temperature, the camera reads the tape correctly. Adafruit's MLX90640 driver, used below, assumes an emissivity of 0.95 for every pixel.

## Finding heat, and leaking it

Thermal imaging is good at finding what is warmer or cooler than it should be. A loose electrical connection runs hot before it fails. A powered device hidden behind a thin plastic cover warms the cover by a few degrees, which makes thermal a useful second look alongside the radio checks in `findcam`. On a cold day, missing insulation and draughts show from inside as cold streaks around window frames and outlets. A camera sees only surfaces, though, and a device that draws little power can look like nothing at all.

Heat also gives away what people did. In 2011 Keaton Mowery, Sarah Meiklejohn and Stefan Savage showed that a thermal image of a plastic PIN pad taken shortly after use reveals which keys were pressed. Metal keypads resisted, because they spread the warmth away within seconds. Resting a palm across several keys after typing blurs the trace on plastic. From outside, a thermal camera shows which rooms of a house are heated and which parked car was driven recently.

## Try it

Plug the Thermal Unit into the Grove port, power the port, and install Adafruit's driver once:

```
cd /sys/class/leds
echo 1 > grove_fun/brightness
echo 1 > grove_5v_out/brightness
pip3 install --user \
  --break-system-packages \
  adafruit-circuitpython-mlx90640 \
  adafruit-extended-bus
```

Save this as `~/tmp/heat.py`. Each run of `python3 ~/tmp/heat.py` prints one frame as 32 × 24 characters, from a space for the coolest pixel to `@` for the hottest, scaled to the frame's own range, then the lowest and highest temperatures in °C.

```
from adafruit_extended_bus import \
    ExtendedI2C
import adafruit_mlx90640 as M
m = M.MLX90640(ExtendedI2C(1))
f = [0.0] * 768
m.getFrame(f)
lo, hi = min(f), max(f)
k = 9.99 / ((hi-lo) or 1)
R = " .:-=+*#%@"
def ch(v):
    return R[int((v-lo)*k)]
for y in range(24):
    r = f[32*y:32*y + 32]
    print("".join(map(ch, r)))
print(round(lo), round(hi))
```

1. Hold a hand about 30 cm away and run it. A block of `@` appears and the maximum lands in the low thirties: skin, not core body temperature.
2. Stand a stainless spoon in a mug of hot water and aim at both. The spoon reads far cooler than the water it is sitting in. Wrap a strip of electrical tape round the spoon, wait a minute, and read again.
3. Aim at a window. The reading is the glass, not the street beyond it.
4. Type a four-digit code on a plastic keypad or calculator you own, then aim at it within ten seconds from about 20 cm. The pressed keys show as warm spots. Repeat after resting a palm across the keys.
5. On a cold evening, run it at intervals along an outside wall. Gaps and draughts pull the minimum down.
