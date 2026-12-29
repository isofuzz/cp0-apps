---
title: Secure cards
sub: DESFire, bank cards and passports
apps: tags
see: mifare-classic, nfc, ndef
facts:
  DESFire: AES keys, EV1 to EV3
  Bank cards: PAN visible, no CVV
  Passport: ISO 14443 + BAC/PACE
  Per tap: a fresh cryptogram
  Weak point: relay, not the cipher
---
The cards in the last two chapters gave up their contents to anyone with a reader. A second group does not. DESFire access cards, contactless bank cards and electronic passports all answer on 13.56 MHz, but each one makes the reader prove something or hands back a value that cannot be replayed. The attacks that work on them are about range and context, rarely about breaking the mathematics.

## DESFire

NXP's DESFire was the answer to Classic. A DESFire card is a small filesystem of *applications*, each holding files locked by their own keys, and the reader authenticates with a challenge-and-response: the card sends a random number, the reader encrypts it under the shared key, and neither side ever sends the key itself. The original DESFire used 3DES and fell to a side-channel attack in 2011, when David Oswald and Christof Paar recovered its key by measuring the chip's power use. The current parts, DESFire EV1 through EV3, use AES and have no practical break of the cipher. Attacking one means attacking the key management around it, not the card.

## Bank cards

A contactless EMV card is a smartcard that happens to answer over NFC. A reader held to one can see less than people fear and more than they would like. On older cards the *PAN*, the long number on the front, and the expiry date are readable without any authentication, because they sit in a track-equivalent record meant for the terminal. What a reader cannot get is the *CVV*, the printed code on the back, which is never stored in the chip. For each payment the card computes a fresh *cryptogram*, a one-time value signed with a key it never reveals, so a captured tap cannot be replayed as another payment. Newer cards tokenise or hide the PAN as well, closing even the read.

## Passports

An electronic passport carries an ISO 14443 chip holding the data page and a photo. To stop it being read through a bag, the chip refuses to talk until the reader proves it can already see the passport. Under *Basic Access Control*, the reader derives a key from the printed machine-readable zone, the passport number, date of birth and expiry, so only someone holding the open booklet can open the chip. The newer *PACE* protocol does the same job with stronger cryptography. Further checks let the chip prove it is genuine and has not been cloned.

## Relay attacks

When the cipher holds, the weak point is the assumption that a card near the reader is held by its owner. A *relay attack* breaks that: one device reads the real card wherever it is, a second impersonates it at the reader, and the two are linked over a fast network so the card's live answers arrive in time. The card does the real cryptography; the attacker only carries the conversation across a distance. This is the live threat against contactless payment and against keyless car entry, where a relay lets a car be opened and started while its key sits indoors.

The defence is to measure the distance the relay hides. *Distance bounding* times the exchange so tightly that the microseconds a relay adds give it away; Mastercard's Relay Resistance Protocol does this for contactless payment, and newer ultra-wideband car keys time the signal's flight rather than trust its strength. The blunt fixes also hold: a card in a shielded sleeve cannot be read to relay, a car key with a motion sensor sleeps while it sits still overnight, and a per-tap transaction limit caps what one relayed payment can take.

## Try it

Open `tags` and pick **scan** or **read**.

1. Tap a DESFire-based access card or a contactless bank card that is yours. The type line reads as an ISO 14443-4 card, and the app reports an identify-only result: the family, and on DESFire perhaps the application list, with no block dump.
2. Compare that to a MIFARE Classic from the previous chapter, where **scan** pulled real block data. The difference on screen is the difference between a card that hands over its memory and one that refuses.
3. Read the SAK byte in the header. An ISO 14443-4 card reports a SAK of 20, the marker that tells the app not to attempt a key attack it cannot win.

Scan only cards that are yours. There is nothing to recover from these here, which is the point of the chapter.
