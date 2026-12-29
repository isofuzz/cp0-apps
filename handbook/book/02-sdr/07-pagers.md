---
title: Pagers
sub: POCSAG, FLEX and the one-way networks that outlived them
kit: RTL-SDR Blog V4
apps: spectrum
see: modulation, cellular, rtl-433
facts:
  Protocols: POCSAG (CCIR, 1981), Motorola FLEX
  POCSAG: 512, 1200, 2400 bit/s; 2-FSK ±4.5 kHz
  FLEX: 1600–6400 bit/s; 2- or 4-level FSK
  US ranges: 152–159 MHz, 929–932 MHz
  Encryption: none in the protocols
---
A pager is a receiver and nothing else. It never transmits, so the network does not know where it is and has no need to; the same page goes out from every tower at once. That simplicity is why paging survives in hospitals, fire services and utilities long after the general public moved to phones. A pager runs for weeks on one cell, receives inside concrete buildings where phones fail, and keeps working when a disaster overloads the mobile networks.

## POCSAG

The older protocol takes its name from the British Post Office Code Standardisation Advisory Group. The CCIR adopted it in 1981 as Radio-paging Code No. 1. It is two-level frequency-shift keying, the carrier stepping 4.5 kHz up or down, at 512 bits per second in its original form and 1200 or 2400 in the faster versions that replaced it.

A transmission starts with a preamble of at least 576 alternating bits, long enough for every sleeping pager to wake and lock on. Then come batches. Each batch is a sync word followed by sixteen 32-bit codewords, arranged as eight frames of two.

```
sync | f0 | f1 | f2 | ... | f7
      each frame: 2 codewords
```

Every pager has a 21-bit address, called its capcode. The lowest three bits pick one of the eight frames, and the pager listens only during its own frame. The other eighteen bits are sent in an address codeword, with two function bits that choose the alert style. Message codewords follow, each carrying 20 bits of text: four-bit digits for a numeric page, seven-bit ASCII characters for an alphanumeric one, packed across codeword boundaries.

Each codeword also holds 10 check bits from a BCH code and one parity bit. Together they let a receiver correct up to two wrong bits in every 32, which is why POCSAG decodes well on a weak signal.

## FLEX

Motorola's FLEX, from the 1990s, trades simplicity for capacity. It runs on a clock: time is divided into a four-minute cycle of 128 frames, each 1.875 seconds long, and every pager is assigned frames in that cycle. Between them it can switch its receiver off completely, knowing exactly when to wake. Each frame opens with a sync pattern that announces its speed, 1600, 3200 or 6400 bits per second, using four frequency levels instead of two at the higher rates. The speed can differ from one frame to the next.

A decoder names the mode it found, such as `1600/2` or `3200/4`: the bit rate, then the number of frequency levels.

## Reach and privacy

Paging transmitters run at high power from tall sites, and a large network keeps many of them in step so that the same page leaves every tower at the same instant. One channel can cover a whole metropolitan area.

Neither POCSAG nor FLEX has any encryption. Some providers send scrambled text over the top for compatible pagers, and a decoder shows those as unreadable pages, but most traffic is plain. Hospital pages can include names and room numbers. In the United States the Electronic Communications Privacy Act of 1986 makes it an offence to intercept the content of display pages (tone-only paging is exempt), and many other countries have comparable laws.

Hospitals keep paging anyway, for the reasons it survived at all: coverage deep inside buildings, batteries that last, and a network that stays up when phones fail. The protocols cannot be fixed in place, so the defence is to send less. A careful page says only who to call back and on which extension, and the details follow by telephone or through an encrypted messaging app. In the United States, patient details in a page count as protected health information under HIPAA, which pushes in the same direction. For the person carrying it, a one-way pager has an advantage over a phone: it never transmits, so it cannot be located by its radio.

## Try it

The protocol itself is the subject here: the speeds, the addresses and the timing. Open `spectrum`, then **pagers**.

1. The app sweeps 152–159 MHz and 929–932 MHz and lists the strongest signals with their level above the noise. Paging transmitters are on air in bursts, so `space` sweeps again and keeps the strongest reading of each channel.
2. Choose a signal and press `enter` to listen. If nothing decodes after a few minutes, it is not a pager channel; go back with `s` and try the next.
3. When pages arrive, open one with `enter`. The line below the text gives the capcode, the kind (numeric, alpha or tone) and the protocol and mode, for example `POCSAG1200` or `FLEX 3200/4`.
4. If text comes out garbled, press `left` or `right` to nudge the tuning by 2.5 kHz. A FLEX signal decodes cleanly only within a couple of kilohertz of its centre.

Note the mode of each channel found and how often its pages arrive. On a FLEX channel, pages come in bursts tied to the 1.875-second frame clock. The title also counts `other` pages: tone-only, binary or encrypted traffic that carries no readable text.
