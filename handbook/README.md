# handbook

A pocket textbook for the CardputerZero (learn folder). Parts cover the device itself, the radio
spectrum, software-defined radio, short-range radio, Wi-Fi, tags and cards (RFID, NFC, iButton,
IR), networks, hardware buses and sensors. Every chapter explains one protocol or effect and ends
with a "Try it" exercise for one of the Zero's apps or peripherals.

## Keys

Lists: `up/down` move, `enter` open, `tab` search every chapter, `?` help, `esc` back.

Reading: `up/down` a line, `space` next page, `del` previous page, `left/right` previous/next
chapter (across parts), `s` see also, `t` text size (15/14/16 px), `tab` search, `esc` back to the
list. The key hint shows until the first key press, then the text uses the full screen.

Your place in every chapter, the chapters read to the end and the text size are kept in
`~/.config/cp0/handbook.json`.

## Layout

- `main.py`: screens (house-style lists, the reader).
- `book.py`: loads `book/` and lays chapters out into screen lines (a small Markdown subset).
- `book/<NN-part>/_part.md` + `<NN-id>.md`: the text. `book/fig/`: figures.
- `figsrc/`: the scripts that draw the figures (`uv run --with pillow python3 figsrc/build.py`).
- `fonts/`: Source Serif 4 (body) and IBM Plex Sans (headings), both SIL OFL (`fonts/OFL.txt`),
  instanced and subset from the Google Fonts sources.
- `WRITING.md`: how chapters are written (voice, format, exercises, figures).
- `tools/lint.py`: checks chapters against WRITING.md. `tools/pages.py ID`: renders a chapter's
  screens as one PNG.

## Preview

```
tools/cp0-preview apps/handbook down enter down enter wait:1 space space esc esc esc
uv run --with pillow python3 apps/handbook/tools/pages.py sub-ghz-remotes /tmp/p.png
```
