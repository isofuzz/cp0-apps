---
title: NDEF tags
sub: The data a phone acts on when you tap
apps: tags
kit: NTAG21x sticker; any 13.56 MHz reader
see: nfc, mifare-classic, rfid
facts:
  Tag types: NFC Forum 1 to 5
  Common chips: NTAG213/215/216
  Record kinds: URI, Text, Wi-Fi
  NTAG216: 888 bytes of user memory
  On tap: phone reads and acts
---
When a phone opens a web page because a sticker was held to it, the sticker is not doing anything clever. It is a cheap NFC tag holding a short block of bytes in a format every phone agrees on: *NDEF*, the NFC Data Exchange Format. The phone reads the bytes, recognises the format, and acts on the first thing it finds. The tag never knew what a phone was.

## Tag types and the NTAG chips

The NFC Forum, the industry group that sets these rules, sorts tags into five *types* by the chip underneath. Type 1 and 2 are small, cheap and built on simple memory chips. Type 3 comes from Sony's FeliCa. Type 4 sits on a smartcard like DESFire. Type 5 is the ISO 15693 vicinity family. The one met most often is Type 2, and the chip that fills it is NXP's *NTAG21x* series.

The three common parts differ only in how much they hold. An NTAG213 has 144 bytes of user memory, an NTAG215 has 504, and an NTAG216 has 888. The 215 is the chip inside Nintendo's Amiibo figures, which is why blank 215 stickers sell by the reel. All three are page-organised, four bytes to a page, with no sectors and no keys by default, though they can be locked with a password.

## Inside an NDEF message

An NDEF *message* is one or more *records* laid end to end. Each record has a short header that gives the type of its payload and the payload's length, then the payload itself. A handful of record types cover most tags. A *URI record* holds a web address, with the common prefixes like `https://www.` compressed to a single byte to save room. A *Text record* holds plain text with a language tag. A *Wi-Fi handover* record carries a network name and password so a phone can join a network by tapping a tag or a router, handing the connection off to the Wi-Fi radio once the credentials are read.

When a phone enters the field it reads the tag, finds the NDEF message, and looks at the first record. A URI sends it to the browser; a Wi-Fi record offers to join the network; a contact record offers to save the contact. The phone decides the action from the record type, so the same tap means different things depending on what was written.

> A URI record is why a stray sticker is worth a moment's suspicion. A tag can hold a link to anything, and a phone that opens it automatically has followed a stranger's instruction. The bytes on a tag are data, not a command to trust. A tag written for a purpose can be locked read-only so it cannot be re-pointed later, and a phone set to show a tag's contents before acting is harder to lead somewhere by a tap.

## Try it

Open `tags`, pick **read**, and have an NTAG sticker or an Amiibo to hand.

1. Tap the tag. The type line reads as Ultralight or NTAG, and the UID appears. Because these chips have no keys, the app reads their pages straight away.
2. On the detail screen, scroll the hex dump with `f` and `x`. The right-hand column shows the bytes as text. In a tag that holds a URL, the address is readable there in the clear, next to the one-byte prefix code that stood in for `https://`.
3. If you have a phone, use a tag-writing app to store a short text string or a URL on a fresh NTAG, then read it again in `tags`. Watch the new bytes appear in the dump where the old ones were.
4. Count the pages. An NTAG213 fills far fewer than a 216, which is the 144-versus-888-byte difference showing up as rows on the screen.

Write only to tags that are yours.
