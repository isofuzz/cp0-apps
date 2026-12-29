---
title: Cellular networks
sub: Generations, bands, cell identities and fake towers
kit: RTL-SDR Blog V4
apps: cellwatch, spectrum
see: gnss, finding-transmitters, mitm
facts:
  Firsts: AMPS 1983, GSM 1991, LTE 2009, 5G 2019
  GSM: 200 kHz carriers, 8 time slots
  US GSM: AT&T off 2017, T-Mobile off 3 Aug 2026
  Cell ID: MCC + MNC + area code + cell number
  Dongle: downlinks up to about 1.7 GHz
---
A mobile network divides a region into cells, each served by a base station, and reuses the same frequencies in cells far enough apart not to interfere. Every base station broadcasts continuously so that phones can find it, and every phone measures the cells around it and reports back, so the network can hand a call from one cell to the next as the phone moves. That constant broadcasting is what makes the networks visible to a receiver.

## Generations

The first generation was analogue FM voice; AMPS opened commercially in Chicago in 1983. The second was digital. GSM, developed by a European group under CEPT and later ETSI, carried its first official call on 1 July 1991 in Finland, made by the prime minister, Harri Holkeri. It divides each 200 kHz carrier into eight time slots, one per call. The third generation, UMTS, moved to wideband CDMA in the early 2000s, and the fourth, LTE, to OFDM, with the first commercial networks opening in Stockholm and Oslo in December 2009. 5G NR followed in 2019.

Old generations are switched off to reuse their spectrum. In the United States, AT&T closed its GSM network on 1 January 2017, Verizon never ran GSM, and T-Mobile, the last, retired its GSM network on 3 August 2026. Many other countries still run GSM alongside LTE.

## Bands

Most cellular bands are pairs. Phones transmit in the lower half (the uplink) and towers in the upper half (the downlink), with a fixed gap between. The US 850 MHz band, for example, has its uplink at 824–849 MHz and its downlink at 869–894 MHz. Other American bands sit at 600, 700, 1700/2100 (AWS), 1900 (PCS), 2500 and 3700 MHz.

The dongle reaches up to about 1.7 GHz, which covers the 600, 700 and 850 MHz downlinks but not AWS or PCS. An LTE downlink appears on a spectrum display as a flat-topped block, usually 5, 10 or 20 MHz wide, that never switches off, because the tower keeps sending reference signals whether or not anyone is using it.

## Identities

Each cell announces who it belongs to: a mobile country code (MCC, 310 to 316 for the United States), a mobile network code (MNC) for the operator, an area code, and a cell number. A subscriber has an identity too, the IMSI, a number of up to 15 digits stored on the SIM that begins with the home MCC and MNC. Networks avoid sending the IMSI over the air by issuing a temporary identity instead, but a phone will give up the real one if a network asks for it at the right moment.

## IMSI catchers

An IMSI catcher, often called a Stingray after one commercial model, is a fake base station. It transmits a stronger signal than the real cells, phones nearby move to it, and it asks them to identify themselves.

GSM makes this easy. A GSM network authenticates the phone, but the phone never checks the network, and the network decides whether to encrypt at all. A fake GSM cell can therefore collect identities, track phones and on some equipment intercept calls. UMTS and LTE added mutual authentication, so a modern catcher's usual tactic is a downgrade: it jams or rejects the phone on LTE until the phone falls back to GSM.

## Defences

The phone is the first line. Android 12 added an option to refuse 2G entirely (on Pixel phones, the Allow 2G switch under Network & internet, SIMs), and Android 14, on phones whose modem supports it, can also refuse connections that switch encryption off. On iPhones, Lockdown Mode drops 2G support. 5G in its standalone form encrypts the permanent identity with the home network's public key before sending it, so a catcher that asks receives only a value it cannot read.

Detection is the second. EFF's Rayhunter, released in 2025, runs on a cheap mobile hotspot and watches the control messages between it and the network for the signatures of a catcher: a push towards 2G, or a request for the IMSI where none should come. A plain receiver can also watch from outside the phone.

## What cellwatch measures

`cellwatch` looks for the GSM part of that attack. It runs `kal` (kalibrate-rtl), which scans the GSM 850 or 900 band for the frequency correction burst every GSM cell sends: a pure tone 67.7 kHz above the carrier. For each cell found it reports the channel number (ARFCN), the frequency offset and a power level.

The app then judges the cells. With region `us`, any GSM cell is suspect, since none should exist. Against a baseline saved for a place, it flags a NEW cell, one that BLINKs into existence between scans, one LOUD above the others, a known cell with a BOOST of 15 dB, and a CLOCK offset several kilohertz away from the rest. Real base stations hold their frequency to 0.05 parts per million; an improvised fake built on a cheap SDR often drifts much further.

The app states its limits. It sees GSM only, on 850 and 900 MHz, so LTE and 5G catchers are invisible to it. It does not decode cell identities, so a fake copying a real cell's channel looks like that cell.

## Try it

Open `cellwatch` with the dongle plugged in. The idle screen shows the region, the place and the age of its baseline.

1. Press `s` to scan. A band takes a few minutes on the Zero's processor; the screen shows progress.
2. Read the verdict: CLEAR, SUSPECT or ALERT, then the cells, each with band, channel, frequency, a power bar and any flags.
3. At home, press `b` to save the result as the baseline for this place. Later scans here are compared with it.
4. Press `enter` on a cell for its strength above the floor, its offset and every reason it was flagged. In the US, an empty list on 850 MHz is the expected result.

For comparison, open `spectrum`, **spectrum**, and choose **survey 400-800** with `b`. The flat blocks between 617 and 652 MHz and above 728 MHz are LTE downlinks from the towers around.
