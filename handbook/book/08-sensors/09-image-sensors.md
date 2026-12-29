---
title: Image sensors
sub: Pixels, colour filters, rolling shutters and lens glint
kit: USB microscope for step 5
apps: camera, microscope
see: light, thermal, radiation
facts:
  Sensor: Sony IMX219, 8 MP, 3280 × 2464
  Pixel: 1.12 µm; 1/4-inch optical format
  Colour: RGGB Bayer mosaic, 10-bit readout
  Shutter: rolling; about 21 frames/s at full size
  Exposure: 39 µs to 5.9 s; analogue gain 1 to about 10.7
  Also: any USB (UVC) camera, in the microscope app
---
A digital camera sensor is a grid of millions of tiny light meters, each counting the light that lands on it during an exposure. The Zero's camera is a Sony IMX219, the sensor Raspberry Pi chose for its Camera Module v2 in 2016: 3,280 by 2,464 pixels on an imaging area 4.6 mm across the diagonal. It is mounted upside down in the Zero's case, so every frame is turned 180° in software.

## From photons to numbers

Each pixel is a photodiode. A photon striking the silicon frees an electron, and the electrons collect in the pixel during the exposure. At the end, the charge is converted to a voltage and digitised, 10 bits per pixel on the IMX219. The pixels are 1.12 µm wide, less than twice the wavelength of red light. Pixels that small catch few photons, which is why small sensors grow grainy in dim light.

The first practical image sensor, the charge-coupled device, was invented by Willard Boyle and George Smith at Bell Labs in 1969 and earned them a share of the 2009 Nobel Prize in physics. A CCD shifts every pixel's charge across the chip, bucket-brigade fashion, to a single output. In the early 1990s Eric Fossum's group at NASA's Jet Propulsion Laboratory developed the CMOS active-pixel sensor, which gives each pixel its own amplifier and can be made on ordinary chip production lines. Nearly every camera now uses CMOS.

## Colour from a mosaic

Silicon has no sense of colour. Colour cameras put a filter over each pixel, red, green or blue, in a repeating 2 × 2 pattern patented by Bryce Bayer at Kodak in 1976. Each square has two green filters, one red and one blue: green carries most of the detail the eye perceives, as the luminosity curve in the light chapter shows.

![The Bayer mosaic: each pixel sees one colour; the other two are interpolated](image-sensors-bayer.png)

Every pixel therefore measures only one colour, and the camera estimates the other two from its neighbours, a step called demosaicing. Fine stripes close to the pixel spacing can fool it, which is the source of the false colour fringes on photographed fabrics and screens.

## Infrared and the IR-cut filter

Silicon responds to light out to about 1,100 nm, well past the red end of vision. Left unfiltered, that infrared muddies the colours: foliage, which reflects strongly in the near infrared, turns pink. Most cameras therefore carry an IR-cut filter that blocks wavelengths beyond the visible. Raspberry Pi also sells a NoIR version of the same camera without the filter, for use with infrared lighting at night. Security cameras with night vision light the scene with 850 or 940 nm LEDs, which glow faintly red or not at all to the eye but brightly to a camera without the filter.

## Exposure: shutter and gain

Brightness depends on how long the pixels collect light (the exposure time, or shutter speed), how much the signal is amplified before it is digitised (the gain, labelled in ISO), and how wide the lens opens. The Zero's lens has a fixed aperture, which leaves shutter and gain. Doubling either doubles the brightness, a step called one stop.

The two are not interchangeable. Light arrives in random packets, so a longer exposure, which collects more photons, has relatively less noise: four times the light gives half the grain. Anything that moves during it blurs, though. Gain makes a short exposure usable in dim light, but it amplifies the noise along with the picture. In a dim room, 1/30 s at ISO 100 and 1/500 s at ISO 1600 give about the same brightness, four stops apart each way, and the second is far grainier. The IMX219 takes exposures from about 39 µs to 5.9 s in the binned mode the camera app uses, and analogue gain up to about 10.7; past that the Pi multiplies the numbers digitally, which brightens the picture without adding information.

Automatic exposure meters the frame and picks both. Exposure compensation, in EV, asks it for a result some stops brighter or darker, for snow, backlight or a dark stage.

White light varies too: tungsten bulbs glow orange at around 2,700 kelvin, daylight is near 5,500 K and shade is bluer. The eye adapts; a camera scales its red and blue channels against green so that white stays white. Automatic white balance estimates those two colour gains from the scene, and a preset such as daylight fixes them.

## Rolling shutter

A CMOS sensor is usually read one row at a time, top to bottom, and each row starts and ends its exposure a little later than the one above. A full frame takes tens of milliseconds to read. Anything that moves or changes during that time is recorded differently in different rows: a fast pan makes vertical edges lean, a spinning propeller bends into curves, and a lamp flickering at 100 or 120 Hz paints dark horizontal bands across the picture. Global-shutter sensors, which expose every pixel at once, exist for machine vision, at higher cost.

## Lenses look back

A camera lens focuses incoming light onto the sensor, and the sensor and the filter in front of it reflect a little of that light straight back. Optics run both ways, so the reflection returns along the same path it came in on. This is retroreflection, the effect that makes a cat's eyes shine in headlights. With a light held close beside the eye, any lens pointed back toward the observer glints as a bright point, even a pinhole lens a millimetre wide. Hidden-camera finders are built around this: a ring of red LEDs around a small viewing window. The method finds powered-off and wired cameras too, which radio checks such as `findcam` cannot see.

## What a photo carries

A photo says more than its subject. Phones write EXIF metadata into each file: the time, the camera model and often GPS coordinates. Most social networks strip it on upload, but a file sent as a document or attachment usually keeps it. The `camera` and `microscope` apps on the Zero save plain JPEGs with no EXIF block.

The sensor leaves its own mark. Every pixel's sensitivity differs very slightly from its neighbours', and averaging the noise of many photos gives a pattern, called photo-response non-uniformity, unique to one sensor. Jan Lukáš, Jessica Fridrich and Miroslav Goljan showed in 2006 that it can match a photo to the camera that took it. Forensic labs use the method, and removing metadata does nothing against it.

## Try it

1. Open `camera`. Point a TV remote at the lens and press a button. A flickering light in the viewfinder is the remote's infrared LED leaking past the filter; a dark remote means the filter is blocking it.
2. Aim at a lamp on a dimmer, or a computer screen at low brightness. Dark bands drifting across the picture are the rolling shutter catching the flicker. Press `e`, move down to `shutter` and press `right` until it reads 1/1000: the bands sharpen, because each row now samples a thinner slice of the flicker. Then pan quickly across a door frame while watching the viewfinder: its upright edge leans while the camera moves. Press `a` to return everything to auto.
3. In a dim room, press `e`; the grey values after `auto` are what automatic exposure chose. Set `iso` to 100 and `shutter` to 1/30 and take a photo with `space`, then set `iso` 1600 and `shutter` 1/500 and take another. The brightness matches, but the second is grainier, and a waved hand freezes in it instead of smearing. Rest the Zero on a table and try `iso` 100 at `shutter` 2s: the room comes out clean and bright, and anything that moved is a blur. Press `a` when done.
4. In a dim room, hold a phone torch right beside one eye and look across the room at a laptop webcam or another phone's camera. Each lens shows a sharp glint. Move the torch half a metre from the eye and the glint disappears.
5. Plug in the USB microscope and open `microscope`. Look at a phone or laptop screen showing white, and press `i` to zoom. White turns out to be separate red, green and blue elements: a display mixes colour from the same three primaries that the Bayer mosaic separates.

Photos are saved in `~/Pictures`, as `cam-…` from the camera and `scope-…` from the microscope.
