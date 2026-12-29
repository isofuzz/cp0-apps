---
title: NFC
sub: The 13.56 MHz cards a phone can read
apps: tags
kit: PN532Killer, ST25R cap, or M5 NFC Unit
see: rfid, ndef, mifare-classic, ble
facts:
  Frequency: 13.56 MHz
  Standards: ISO 14443 A/B, ISO 15693
  Wake codes: UID, ATQA, SAK
  Range: up to about 10 cm
  Vicinity: ISO 15693 reaches ~1 m
---
Near-field communication is the 13.56 MHz corner of RFID, the band of transit passes, hotel keys, payment cards, phone-tap stickers and the chips in pet scanners. It is still inductive coupling, still a tag powered by the reader, but at this frequency a card can hold a small filesystem and run real cryptography, so the band carries everything from a dumb sticker to a bank card.

## ISO 14443, type A and type B

Most contactless cards follow ISO 14443, which defines two flavours that differ in how the reader and card modulate the carrier. *Type A* came out of the MIFARE lineage and is the more common; *type B* was designed partly to route around those patents and shows up in some national ID and payment cards. A reader supports both and finds out which one answered.

When a card enters the field it does not begin talking at once. The reader sends a short request and the card replies with its *ATQA*, a two-byte answer-to-request. The reader then runs *anticollision*, a bit-by-bit process that lets it single out one card when several are present, each backing off as its bits stop matching. It selects the winner, which returns its *UID* (a serial number) and a *SAK*, a one-byte code that says what kind of card it is. Those three values, ATQA, SAK and the length of the UID, are enough to name the chip family before any memory is read.

The UID deserves care. On a cheap system the UID is the whole check: the door reads the serial and opens if it is on the list, which copies as easily as a 125 kHz prox card. On a card worth protecting the UID is only a label, and the real secret sits behind keys the reader must prove it knows. A door that matters should authenticate with one of those keys and treat the serial as a hint, never the credential, since a UID copies in seconds.

## Vicinity cards and phones

ISO 15693 is the other 13.56 MHz standard, built for *vicinity* rather than proximity. Its tags answer from up to about a metre, far enough to read a book on a library shelf or a tag inside a wall. The trade for range is a slower, simpler link. Library tags, some ski passes and HID's iCLASS all live here. The Zero's NFC cap and the M5 Unit are ISO 14443 readers and will say so rather than pretend to read a 15693 tag; a Proxmark covers that band.

A modern phone is both a reader and a card. NFC was drawn up to fit the cards already in use: Philips and Sony, the makers of MIFARE and FeliCa, agreed on a common specification in March 2002, and it was approved as an ISO/IEC standard in December 2003. It can scan a tag held to its back, and through *host card emulation* it can pretend to be one, which is how a phone pays at a terminal or opens a hotel room. The terminal cannot tell the phone from a plastic card, because at the protocol level it is running the same ISO 14443 exchange.

## Try it

Open `tags` with a reader attached and pick **read**.

1. Tap a 13.56 MHz card: a transit pass, a hotel key, an office badge. The header shows the UID and, to its right, the ATQA and SAK. The type line names the family the app worked out from those codes.
2. Press `v` for the raw view. It lists the identification handshake in order: the wake request, the ATQA, the anticollision rounds, the SELECT, and the SAK. This is the conversation described above, exactly as the reader ran it.
3. Note the UID. If you have a phone with NFC, open its tag-reader app and scan the same card. The phone shows the same UID, because it is doing the same ISO 14443 read.
4. Tap a few different cards and compare SAK bytes. A SAK of 08 is a MIFARE Classic 1K; 00 is an Ultralight or NTAG; 20 marks an ISO 14443-4 card like DESFire.

A Cardputer ADV running Bruce reads the same cards with a PN532 module. Choose the module under **RFID**, **Config**, **RFID Module**, then pick **Read tag** and tap the card. The UID matches what the Zero showed.

Read only cards that are yours or that you are allowed to test.
