---
title: MIFARE Classic
sub: A broken card that refuses to die
apps: tags
kit: PN532Killer; Proxmark 3 or later for hardened cards
see: nfc, ndef, secure-cards, lf-125khz
facts:
  Maker: NXP (ex-Philips)
  Cipher: Crypto1, 48-bit key
  1K layout: 16 sectors, 4 blocks, 16 B
  Keys: A and B plus access bits
  Broken: 2008, still deployed
---
MIFARE Classic is the most-copied access card in the world and one of the most thoroughly broken. NXP, then part of Philips, launched it in the mid-1990s with a secret cipher called Crypto1 and a 48-bit key, and for a decade the secrecy was the security. Today its keys can be recovered in minutes, yet the card is still in transit gates, hotel locks, office doors, gym lockers and laundry machines, because replacing millions of cards and readers costs more than living with the risk.

## How a 1K card is laid out

A MIFARE Classic 1K holds one kilobyte split into 16 *sectors*. Each sector has four *blocks* of 16 bytes. The first block of sector 0 is the manufacturer block: it holds the UID and some fixed data and is normally read-only. The other blocks hold data, except the last block of every sector, the *sector trailer*.

![A 1K card: 16 sectors, each four 16-byte blocks, the last block a key trailer](mifare-classic-layout.png)

The trailer is what makes the card more than a sticker. It stores two keys, *key A* and *key B*, and a set of *access bits* that decide what each key is allowed to do: which blocks it can read, write, increment or decrement. A reader must authenticate to a sector with the right key before it can touch any block in it. A well-set card uses different keys per sector, so cracking one sector does not open the rest.

## The break

The cipher held only as long as nobody saw it. In December 2007, Karsten Nohl and Henryk Plötz presented work at the 24th Chaos Communication Congress in Berlin, titled "MIFARE, Little Security, Despite Obscurity", in which they had recovered Crypto1 by shaving a chip layer by layer and reading the gates under a microscope. The following year a group at Radboud University in Nijmegen, Flavio Garcia and colleagues, published "Dismantling MIFARE Classic", which turned the recovered cipher into practical attacks and showed the keys could be pulled from a card over the air.

Crypto1 turned out to lean on a weak random-number generator and a short key, and several attacks followed. The *darkside* attack, described by Nicolas Courtois in 2009, recovers a key from a card alone when no key is known, by provoking the card into leaking a few bits of keystream. The *nested* attack, from the Nijmegen group's 2009 work, uses one already-known key to predict the card's nonces and peel off the remaining keys quickly. For later *hardened* cards whose nonces are no longer predictable, Carlo Meijer and Roel Verdult published *hardnested* in 2015, a slower ciphertext-only method that works where nested fails.

## What the Zero can and cannot do

The honest picture depends on the reader. The ST25R NFC cap and the M5 Unit read a Classic card's UID but do no key recovery at all; cracking is not possible on them. The PN532Killer does more. Its **scan** and **dump** modes run a *dictionary attack*, trying thousands of known and factory keys, which opens most real cards part way, and it can **sniff** or **emulate** at the card's own reader so that one genuine authentication leaks a sector key through the mfkey tools. What it cannot do reliably is the nested attack at the desk: the timing over USB is too jittery, so the holdout sectors are left for a reader-side capture. A Proxmark runs the whole ladder, dictionary through hardnested, with `hf mf autopwn`.

## Defences

There is no patch for Crypto1, so the defence is to leave the card behind. The replacement is MIFARE DESFire EV2 or EV3, or HID Seos, which authenticate with AES and a challenge, so a captured exchange and a copied UID are both worthless. A system that must keep Classic cards for now should at least stop trusting the UID alone, set a unique *diversified* key per card derived from its serial rather than a shared factory key, and treat the whole deployment as clonable until replaced. Cloning still shows up in the logs: a card seen at two readers at once, or far from where its holder badged in last, is a duplicate, and an access system that watches for that catches copies the card cannot prevent.

## Try it

Open `tags` with the PN532Killer attached.

1. Pick **scan** and tap a MIFARE Classic card that is yours. The app tries its key dictionary and draws a sector map, filling each sector it opens with a factory key. A line reports how many it got, for example 11 of 16.
2. Pick **map** and tap the card again to see the same sector grid on its own: filled sectors are cracked, outlined ones are still locked.
3. For a holdout sector, use **sniff**: put the PN532Killer between the card and its real reader and capture one genuine authentication, which recovers that sector's key.
4. With a Proxmark, run `hf mf autopwn` to chain dictionary, darkside, nested and hardnested against a hardened card at the desk.

The app never shows a key it did not actually recover.
