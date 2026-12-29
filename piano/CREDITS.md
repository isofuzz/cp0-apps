# piano: credits and asset licenses

The piano's code (`src/`, `tools/`, the build scripts) is this repo's own code.
The assets and vendored libraries below are other people's work under their own
licenses, which are not the code's license.

## Piano samples (`assets/piano/*.wav`)

- **Source:** Salamander Grand Piano V3 by Alexander Holm, a sampled Yamaha C5
  grand. Downloaded by `tools/make_piano.py` from
  <https://archive.org/details/SalamanderGrandPianoV3> (OggVorbis set).
- **License:** Creative Commons Attribution (CC BY), as noted in
  `tools/make_piano.py`. The V3 release is published as CC BY 3.0; check the
  version on the source page before redistributing.
- **Changes:** one medium-velocity layer (layer 11 of 16) per pitch, every 3
  semitones from A0 to C8, converted to 48 kHz mono 16-bit, trimmed to the
  onset, capped at about 3.6 s with a short fade, and peak-normalized to -3 dBFS.
- **Attribution line:** "Piano samples: Salamander Grand Piano V3 by Alexander
  Holm, CC BY."

## Fonts (`assets/JetBrainsMono-*.ttf`)

- JetBrains Mono, Copyright 2020 The JetBrains Mono Project Authors
  (<https://github.com/JetBrains/JetBrainsMono>), under the SIL Open Font
  License 1.1 (full text in `assets/OFL.txt`).

## Vendored libraries (`third_party/`)

- `miniaudio.h` by David Reid: public domain or MIT-0, your choice (license
  text at the end of the file).
- `stb_truetype.h` by Sean Barrett: public domain or MIT, your choice
  (license text at the end of the file).
