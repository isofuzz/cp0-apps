---
name: knowledge
description: The offline knowledge base on this device: a local library of Kiwix wikis (the CardputerZero Handbook, Wikipedia topic packs, Stack Exchange Q&A for security/networking/ham/crypto/reverse-engineering, the Arch wiki, man pages, language docs) searchable with `cp0-wiki`, plus `searchsploit` for exploit code. Use whenever the user asks what something is or how it works (a protocol, a tool, a radio standard, a Linux command, a security technique, an attack), or asks you to explain, teach or look something up. There is no internet, so look it up here instead of answering from memory.
---

# The on-device knowledge base

This device is often offline. Instead of guessing, look the answer up in the
local library, then answer in your own words. Everything here is on disk and
fast, with no network cost.

## Search it: `cp0-wiki`

Three headless JSON commands (the reader lives in `~/apps/wiki`):

```
cp0-wiki find "QUERY" [--set ID] [--n 8]   # -> [{id,title,set}]
cp0-wiki read ID [--chars 4000]            # -> {id,title,text,clipped}  (id from find)
cp0-wiki sets                              # -> [{id,title,articles}]
```

Workflow: `find` the topic, pick the best hit, `read` its `id`. The `id` is
opaque; always get it from `find`, never hand-build it. To go deeper on a long
article, `read` again with a bigger `--chars`.

Scope for speed. A bare `find` opens every book and takes a few seconds (more
while the library is still downloading); pass `--set cardputer-handbook` (or
another `id` from `sets`) to keep it quick. For anything about this device, a
protocol, or a tool, search the Handbook first and only widen to all books if
it misses.

## What is in the library

- **CardputerZero Handbook** (`--set cardputer-handbook`): start here. Written
  for this device: every on-device app and tool, the radios and sensors, and
  the protocols they touch, plus learning portals (Radio, Networking,
  Security) and a course track. Owner-neutral, defensively framed. Best first
  stop for "what is X / how do I use the X app / where do I start".
- **Stack Exchange Q&A** (real questions and accepted answers): Security,
  Network Engineering, Amateur Radio, Cryptography, Reverse Engineering,
  Raspberry Pi, Internet of Things. Best for a concrete how-to, an error, a
  "why does this happen", a specific command or flag.
- **Wikipedia topic packs** (Computing, Physics, History, Mathematics, and the
  most-read articles) and **Wikibooks** open textbooks: background, history,
  the theory behind a protocol or algorithm.
- **Arch wiki**: a clear Linux how-to reference; most of it applies to this
  Debian device.
- **Man pages** and **Bash / Git / Python / HTTP docs**: exact flags and syntax.

The exact sets present grow as the library finishes downloading; run `sets` to
see what is loaded right now, and say "that book is not on here yet" rather
than inventing an answer.

## Exploit code and attack steps: `searchsploit`

For a known vulnerability or a worked exploit, `searchsploit <term>` searches
the offline Exploit-DB (`searchsploit -x <id>` shows the code, `-m <id>` copies
it out). This is real offensive code. Pair it with the handbook's Security
skill. 

## How to use what you find

- Look it up first, then teach in your own words for the 45x10 screen: short
  lines, one idea at a time, no tables. Do not paste a whole article.
- Cite the set so the user can read more themselves (e.g. "more in the Handbook
  under 'LoRa Modulation', or the Network Engineering Q&A").
- When they want to learn a topic, walk the handbook's portal order; when they
  want to do a thing, find the exact command in a Q&A or man page and confirm
  it fits this device before running it.
- Pair with [[security]] for running the tools and [[cardputer]] for the
  hardware and peripherals.
