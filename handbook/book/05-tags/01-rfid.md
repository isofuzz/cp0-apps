---
title: RFID
sub: How a card with no battery answers a reader
apps: tags
see: lf-125khz, nfc, uhf-rfid, waves-and-frequency
facts:
  LF band: 125 kHz and 134 kHz
  HF band: 13.56 MHz
  UHF band: 860–960 MHz
  Power: taken from the reader's field
  Range: a few cm (LF/HF) to several m (UHF)
---
Radio-frequency identification covers any scheme where a reader interrogates a tag over the air and the tag answers with at least an identity. Most tags are passive: they carry no battery and do nothing until a reader's field reaches them. The reader supplies both the question and the energy to answer it, which is why a lost access card still works years later and a tag can be sealed inside a plastic disc with no way to charge it.

The band a tag uses decides almost everything else about it: how it draws power, how far it can be read, and how much data it can hold. Three bands dominate. Low frequency sits at 125 or 134 kHz, high frequency at 13.56 MHz, and ultra-high frequency spreads across 860 to 960 MHz depending on the country.

## Near field and far field

Low and high frequency tags work by *inductive coupling*. The reader runs an alternating current through a coil, which raises a magnetic field around it. A coil in the tag sits inside that field and has a voltage induced in it, the same effect as a transformer with an air gap. This only works when the tag is within about one wavelength of the coil, so the usable range is centimetres. The tag is sitting in the reader's *near field*, where the magnetic part of the wave dominates.

The tag talks back by *load modulation*. It switches a load across its own coil on and off, which changes how much current the reader's coil draws, the way pressing on a spinning flywheel is felt back at the motor. The reader senses that tiny change and reads it as data. No separate transmitter is involved; the tag only steals energy in a pattern.

UHF tags are different. At 900 MHz the wavelength is about 33 cm, so a reader a metre away is in the tag's *far field*, where the signal behaves as a travelling radio wave. The tag harvests energy from that wave, then replies by *backscatter*: it changes the impedance of its antenna so that it reflects more or less of the incoming wave, like a mirror that can be dulled on command. That reflected flicker carries the data back. Harry Stockman described the principle in 1948, in a paper titled "Communication by Means of Reflected Power". Backscatter reaches several metres where load modulation reaches a few centimetres, which is the whole reason UHF is used on pallets and HF on door cards.

## Passive, active, and in between

A passive tag has no power of its own. A *battery-assisted passive* tag adds a small cell that runs the chip but still replies by backscatter, which stretches the range. A fully *active* tag has a battery and its own transmitter, so it can beacon on its own; toll transponders and some asset trackers work this way. The trade is cost and lifetime. A passive card costs cents and never dies; an active tag costs more and runs down.

The range figures that result are worth keeping straight. A 125 kHz fob is read at two or three centimetres. A 13.56 MHz card reaches up to about ten. A UHF label is read across a room, and a long-range reader with a good antenna can reach well past that. The same word, RFID, covers a tap-to-enter badge and a tag scanned from the far side of a warehouse.

## Try it

Open `tags` with a reader attached (the PN532Killer over USB, the ST25R cap, or the M5 NFC Unit). Pick **read** from the menu.

1. Hold a 13.56 MHz card flat against the reader. The pulsing circle settles and the screen shows the card's UID with a success chirp. The card has no battery; it is running on the reader's field for the fraction of a second it is in range.
2. Slowly draw the card away and tap again at each distance. Find the point where it stops reading. For a HF card this is usually under a centimetre or two past the reader face.
3. Press `v` on the read screen. The raw view lists the exchange the reader ran to wake the card and pick it out. The card answered every step with power it took from the reader.

For contrast, the far-field case lives in the UHF chapter: a tag of that kind reads across the room because it reflects a wave rather than sitting inside a coil's field.
