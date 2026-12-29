---
title: Emissions
sub: TEMPEST, side channels, and shielding a phone
kit: a Faraday bag or pouch
apps: nearby, channels
see: finding-transmitters, sub-ghz-remotes, radio-fingerprints
facts:
  First found: Bell 131-B2 mixer, 1943
  Screens: van Eck, 1985
  Keyboards: 95% of keys at 20 m (PS/2, 2009)
  Test a bag: the signal must vanish, not dip
---
Every electronic device leaks some of what it is doing. Fast-switching signals radiate radio energy, keys make sounds, status lights flicker in step with data, and power use rises and falls with each calculation. A *side channel* is any such path by which information escapes other than the intended output. *TEMPEST* is the US government's code name for the study of these compromising emanations and for the standards that limit them.

## The first leak

In 1943 a Bell Telephone engineer testing the 131-B2, a mixer the US Army used to encrypt teleprinter traffic, noticed a spike on an oscilloscope across the laboratory each time the machine stepped. The spikes carried the plaintext. To convince the Signal Corps, Bell engineers recorded the emissions of a 131-B2 in a building across the street, about 80 feet away, and recovered around 75 percent of the plaintext. The story was told in an internal NSA paper of 1972, *TEMPEST: A Signal Problem*, released in 2007.

## Screens

The problem reached the public in 1985, when Wim van Eck, a Dutch engineer at the PTT's Dr Neher Laboratories, published a paper showing that the picture on a video terminal could be rebuilt at a distance. His receiver was a television set whose sync circuits had been replaced by oscillators tuned by hand, and he demonstrated it on the BBC programme *Tomorrow's World*. The technique is still called *van Eck phreaking*.

Flat panels did not end it. Markus Kuhn at Cambridge received the video signal of a notebook computer from 10 m away, through three plasterboard walls, because the cable through the hinge radiated the pixel data. Light leaks too: Kuhn reconstructed a CRT image in 2002 from its glow reflected off a wall, and a group at Saarland University read screens in 2008 from their reflections in a teapot, a pair of glasses and a human eye.

## Keys, lights and power

In 2004 Dmitri Asonov and Rakesh Agrawal at IBM showed that each key on a keyboard makes a slightly different sound, and that a neural network trained on recordings could recognise about 80 percent of the keys pressed. In 2009 Martin Vuagnoux and Sylvain Pasini at EPFL went after electromagnetic emissions instead. All twelve keyboards they tested leaked; the best attack recovered 95 percent of keystrokes from a PS/2 keyboard at up to 20 m, through walls.

Status lights can carry the data they indicate. Joe Loughry and David Umphress showed in 2002 that the activity LEDs on modems and routers flicker in exact step with the serial data, and recovered a 9600 bit/s signal optically from 5 m. Power draw is the other classic channel: measuring a chip's current while it encrypts is how the KeeLoq keys in garage remotes were extracted in 2008.

## Defences

Government TEMPEST practice relies on distance, shielded equipment and filtered power, and on zoning that keeps sensitive machines away from outer walls. For an individual the measures are simpler. A privacy filter narrows a screen's viewing angle, and a screen with its back to a wall shows nothing to a window or a passer-by.

Radio emissions are best handled by discipline. A phone that should not be located stays switched off, left behind, or in a *Faraday bag*, a pouch lined with layers of conductive fabric that stops radio waves in both directions. The protection depends on the bag closing fully: an open seam or worn lining lets signal through, and a bag that cuts a signal by 20 dB may still pass enough of it for a strong network. A tracker inside a bag keeps recording, and reports what it saved as soon as it is taken out.

## Try it

Test a bag the way it will be used, with your own phone inside.

1. Switch on the phone's Bluetooth. Open `nearby`, find the phone, and press `enter` for its card. The title shows its signal in dBm, updating live.
2. Seal the phone in the bag beside the Zero. Within a few seconds a good bag turns the card to `gone out of range`. A reading that only falls by 10 or 20 dB means the bag leaks.
3. Turn on the phone's personal hotspot, take it out, and open `channels`. Press `tab` for the list; the hotspot's name and signal appear.
4. Seal it again and press `r` to rescan. The hotspot should vanish from the list.
5. Finally, with the phone sealed, call it from another phone. A good bag sends the call straight to voicemail.

Repeat the test every few months, since folding and wear open gaps in the lining.
