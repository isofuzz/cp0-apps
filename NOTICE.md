# Third-party notices

The apps and SDK are MIT (see `LICENSE`). These parts come from others and keep their own terms.

| what | where | license | source |
|---|---|---|---|
| JetBrains Mono | `sdk/fonts/`, `piano/assets/`, bitmap in `sdk/c/cp0_font.h` | SIL OFL 1.1 | github.com/JetBrains/JetBrainsMono |
| Source Serif 4, IBM Plex Sans (subset) | `handbook/fonts/` | SIL OFL 1.1 (`handbook/fonts/OFL.txt`) | Adobe, IBM, via Google Fonts |
| miniaudio | `piano/third_party/miniaudio.h` | public domain or MIT-0 (in file) | David Reid, miniaud.io |
| stb_truetype | `piano/third_party/stb_truetype.h` | public domain or MIT (in file) | Sean Barrett, github.com/nothings/stb |
| Salamander Grand Piano V3 samples (resampled) | `piano/assets/piano/*.wav` | CC BY 3.0, Alexander Holm | archive.org/details/SalamanderGrandPianoV3 |
| US amateur radio question pools | `hamexam/data/us_*.json`, `hamexam/data/figures/` | public domain (NCVEC); packaging Apache-2.0 (`hamexam/data/Apache-2.0.txt`) | ncvec.org, HamExamTrainer, ham_radio_question_pool |
| Canadian question banks | not shipped; downloaded on first use | Crown copyright, free non-commercial study | ISED Canada (`hamexam/data/SOURCES.md`) |
| NFC key dictionaries and lookup tables | `tags/data/` | GPLv3 (Proxmark3, Flipper Zero), shipped as separate data files | `tags/data/SOURCES.md` |
| crapto1 / Crypto1 (C and a Python port) | all of `tags/crack/` | GPLv2+ (`tags/crack/LICENSE`) | mfoc, Proxmark3, Flipper Zero |

Everything under `tags/crack/` is GPL, not MIT: the C solver sources and their
compiled binaries, and the GPL-derived Python (`crypto1.py`, `crack_nested.py`,
`bench_nested.py` and the validation scripts). No MIT-licensed file in this repo
imports any of it in-process. The MIT tags app reaches it only by running the
compiled solver binaries as a separate subprocess (`tags/crack_hw.py`), so the
GPL and MIT code never link. See `tags/crack/README.md`.

The JetBrains Mono OFL text is the same as `handbook/fonts/OFL.txt` with the JetBrains copyright line:
"Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono)".
