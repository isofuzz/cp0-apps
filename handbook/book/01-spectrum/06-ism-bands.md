---
title: Who may transmit where
sub: ITU regions, ISM and SRD bands, licences, duty cycle
kit: RTL-SDR for steps 3 and 4
apps: spectrum, hamexam
see: sub-ghz-remotes, lora, amateur-radio, decibels
facts:
  Treaty: ITU Radio Regulations
  Regions: 1 Europe/Africa, 2 Americas, 3 Asia
  ISM: 13.56 MHz, 2.45 GHz, 5.8 GHz, more
  Regional ISM: 433.92 MHz (R1), 902–928 MHz (R2)
  US rules: Part 15 unlicensed, Part 97 ham
  EU 868: 25 mW ERP, 1 % duty (868.0–868.6)
---
Radio waves cross borders, so the spectrum is divided by treaty. The ITU Radio Regulations allocate every band to one or more services, such as broadcasting, aeronautical, maritime, mobile, amateur or radio astronomy, and are revised at a World Radiocommunication Conference every few years. Each country then writes its own rules within that frame and enforces them.

## The ITU and its regions

For allocation purposes the world is split into three regions. Region 1 is Europe, Africa, the Middle East west of the Persian Gulf, the former Soviet Union and Mongolia. Region 2 is the Americas, including Greenland. Region 3 is the rest of Asia and Oceania. Many allocations differ between them, which is why a weather station bought in Europe sends on 433.92 or 868 MHz and its American cousin on 915 MHz.

National regulators turn the allocations into law. In the United States it is the FCC, under Title 47 of the Code of Federal Regulations; in Canada, ISED; in the United Kingdom, Ofcom. In the European Union, the CEPT harmonises bands among its member administrations and ETSI writes the technical standards that equipment must meet.

## ISM, SRD and Part 15

The ISM bands, for industrial, scientific and medical use, were set up at the ITU conference in Atlantic City in 1947. They were meant for machines that use radio energy without communicating: diathermy, industrial heating, later microwave ovens. Radio services in most of these bands must accept whatever interference such machines cause. The worldwide ones include 13.56 MHz, used by NFC, 2.4–2.5 GHz and 5.725–5.875 GHz. Others are regional: 433.05–434.79 MHz in Region 1 and 902–928 MHz in Region 2.

Communication moved in later, into spectrum that other services found too noisy to want. On 9 May 1985 the FCC adopted rules, proposed by its engineer Michael Marcus in 1980, allowing unlicensed spread-spectrum transmitters in three ISM bands. Wi-Fi and Bluetooth grew out of that decision.

In the US such devices fall under Part 15. No licence is needed, but the equipment must be certified, and it may cause no harmful interference while having to accept any it receives. Section 15.247 allows digital and hopping systems in those bands up to 1 W into an antenna of up to 6 dBi, so 4 W EIRP. Section 15.231 covers remote controls: a transmitter worked by a button must stop within 5 seconds of release, and periodic senders are held to one second on air with a silence at least 30 times as long, and never under 10 seconds. In the US 433.92 MHz is not an ISM band at all; remotes use it under 15.231, inside the 420–450 MHz amateur band.

Europe calls the equivalent short range devices, SRDs, and lists their bands in ERC Recommendation 70-03, first agreed at Tromsø in 1997 and amended many times since. Its limits are in ERP, radiated power relative to a dipole, which is 2.15 dB less than the same figure in EIRP.

## Duty cycle

Most European SRD bands below 1 GHz limit the duty cycle, the share of time a single device may transmit, measured over one hour. At 433.05–434.79 MHz a device may use 10 mW ERP at no more than 10 %, or 1 mW with no limit. Between 868.0 and 868.6 MHz the limit is 25 mW at 1 %, which is 36 seconds an hour. Between 869.4 and 869.65 MHz it is 500 mW at 10 %.

The limit shapes protocol design. A 20-byte LoRa packet at SF12 in a 125 kHz channel stays on the air for about 1.3 s, so a node on a 1 % sub-band may send about 27 of them an hour.

## Licences and jamming

Most other services hold individual licences, and mobile networks buy theirs at auction. Amateur radio is licensed by examination instead. In the US, Part 97 gives hams wide bands and up to 1,500 W, in exchange for identifying with a call sign, no business use, and no messages encoded to hide their meaning.

Interference is the one rule that applies everywhere. Article 45 of the ITU Constitution requires every station to avoid harmful interference to others. In the US, 47 U.S.C. § 333 forbids willful or malicious interference, and the FCC bans selling or using jammers outright. In 2013 it proposed a fine of $31,875 against a New Jersey driver whose GPS jammer, meant to hide his work truck from his employer's tracker, disrupted the satellite landing system being installed at Newark airport.

## Try it

Nothing in this exercise transmits.

1. In a terminal run `iw reg get`. The `global` block names the country the kernel enforces and lists each band: its frequency range and widest channel, then the maximum antenna gain and the maximum EIRP in dBm. On a US or Canadian setting the 2.4 GHz line ends in 36, meaning 36 dBm EIRP: the 4 W of Part 15.247. Under a European country code the same band reads 20 dBm, 100 mW.
2. Find the 5 GHz lines marked `DFS`. A device there must listen for radar and leave the channel if it hears one.
3. Fit the RTL-SDR, open `spectrum`, choose **spectrum**, press `b` and pick **433 ism**. Each sensor shows as a short streak. If a burst lasts a tenth of a second and repeats every 30 s, its duty cycle is about 0.3 %.
4. Go back and choose **433 sensors**. Opening a device shows how many times it has been heard; divide by the minutes elapsed to get its reporting rate.
5. In `hamexam`, open **US Technician**, then **Study by section**, and work through **T1A** and **T1D**, which cover interference and encoded messages.

A Cardputer ADV running Bruce with a CC1101 module draws the same band from a second receiver. **RF**, then **Spectrum**, plots signal strength around the frequency set under **Config**, **RF Frequency**. Like the SDR, it only listens.
