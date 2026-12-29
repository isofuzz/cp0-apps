---
title: UHF RFID
sub: The long-range tags on pallets and shop labels
apps: uhfrfid
kit: MTools UHF RFID (UCM601)
see: rfid, nfc, lf-125khz, ism-bands
facts:
  Band: 860–960 MHz (US 902–928, EU 865–868)
  Standard: EPC Gen2 / ISO 18000-63
  Coupling: far-field backscatter
  EPC: typically 96 bits
  Range: up to several metres
---
The paper label stuck inside a book cover or sewn into a jacket, the one that sets off the shop alarm, is often a passive UHF RFID tag. Unlike the door card, it is read across a room, and a warehouse portal reads a whole pallet of them as it rolls through. The range comes from the band: at 860 to 960 MHz the tag sits in the reader's far field and answers by reflecting the reader's own wave rather than borrowing power from a coil pressed against it.

## EPC Gen2 and the bands

Almost every modern UHF tag follows *EPC Gen2*, standardised as ISO 18000-63. It was written by GS1's EPCglobal to put a serial number, the Electronic Product Code, on everything in a supply chain, so the tags are cheap, printable and plentiful. The code came out of MIT's Auto-ID Center, a research consortium funded by consumer-goods companies, and differs from a barcode in one way that matters: a barcode names a product, an EPC names one particular item. EPCglobal ratified Gen2 in December 2004. The exact frequency is set by region: the United States uses 902 to 928 MHz, Europe a narrow slice around 865 to 868, and other countries their own portions of the 860 to 960 range. A tag works across the band, but a reader must stay within the local rules on frequency and power.

Because this is the far field, the tag replies by *backscatter*. It has no transmitter; it switches the impedance of its antenna so that it reflects more or less of the incoming wave, and that modulated reflection carries the data back to the reader. The reader is shouting and listening for a change in its own echo.

## Reading a crowd of tags

A pallet might hold hundreds of tags, all powered up and ready to answer at once, which would be noise. EPC Gen2 sorts them with the *Q algorithm*, a form of slotted ALOHA. The reader issues a query with a parameter Q, and each tag picks a random slot from 0 to 2^Q minus 1. The reader steps through the slots; a slot with exactly one tag yields a clean read, a slot with several collides, and an empty slot is skipped. The reader watches how many collisions and empties it sees and adjusts Q up or down to match the crowd, so a dense pallet and a single tag are both read efficiently.

Each tag carries several *memory banks*. The *EPC* bank holds the code the reader usually wants, commonly 96 bits. The *TID* bank holds a factory-written, locked chip identifier that cannot be changed. The *User* bank, when present, holds extra data. The TID matters for trust: a clone can copy a tag's EPC onto a new chip, but it cannot forge the original's TID, so a reader that checks the TID can tell a copy from the real tag. UHF tags run everything from retail stock and library inventory to road tolls and race timing.

## Reading as surveillance

A tag read across a room is a tag read without the holder knowing, and that is the privacy problem. A UHF label left live in a shoe or a library book can be picked out again elsewhere by its unchanging EPC, which turns a tag meant for a warehouse into a way to recognise a person. The standard answer is the *kill* command: EPC Gen2 lets a reader permanently deactivate a tag with a password, and retailers are meant to kill tags at the checkout. Where a tag must survive, a password can lock its memory banks so the EPC cannot be read or rewritten without it, and a short-range reader or lower power keeps casual reads down. A metal-lined sleeve or a foil wrap detunes the tag's antenna and blocks it, the same shielding that stops a shop gate reading stock still in a bag.

## Try it

The `uhfrfid` app drives the MTools UHF cap (the UCM601 module).

1. Open `uhfrfid` and press `space` to start scanning. The radar view plots tags by signal strength, nearer tags brighter. Press `tab` to switch to the table of unique EPCs with their read counts.
2. Move the cursor to a tag and press `enter` to open it, then `r` to read its EPC, TID and User banks. The TID is the factory identifier described above.
3. Go back and press `h` on a tag to **hunt** it: a large meter fills and the clicks speed up as the tag gets closer, a way to find one labelled item in a box.
4. In the menu (`m`), lower the RF power and watch the read range shrink, which shows the far-field link weakening with less energy on the air.

Read tags only where you own them or are allowed to test, and stay within your region's band and power limits. The app's write, lock and kill actions change or destroy tags and are gated behind an advanced mode and a confirmation; leave them alone unless the tag is yours.
