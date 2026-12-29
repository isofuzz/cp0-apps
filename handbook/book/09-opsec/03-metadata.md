---
title: Metadata
sub: Who, when and where, without a word of content
apps: camera, exiftool and tcpdump in a terminal
see: dns, tls, vpn, packet-capture
facts:
  Quote: Hayden, Johns Hopkins, April 2014
  Past HTTPS: DNS, SNI, IP, size, timing
  EXIF GPS: latitude, longitude, altitude
  Strip: exiftool -all= file.jpg
  Printer dots: date, time, serial number
---
Metadata is the data about a message rather than the message itself: who called whom, at what time, for how long, from which cell tower. A single record says little. A few months of them show where a person sleeps and works, who they see, which doctor they visit and at what hour they wake. Content has to be read and understood; metadata can be counted and sorted by machine, which is why it is collected in bulk.

## The quote

Stewart Baker, a former general counsel of the NSA, once said that metadata "absolutely tells you everything about somebody's life. If you have enough metadata, you don't really need content." In April that year the Georgetown law professor David Cole quoted him in a debate at Johns Hopkins University with Michael Hayden, who had run both the NSA and the CIA. Hayden called the remark "absolutely correct" and added: "We kill people based on metadata." He went on to say that the NSA's records of American phone calls were not used that way.

## On the network

Encryption hides content, and a good deal still shows around it. On an ordinary connection an observer on the local network or at the internet provider sees the following.

- The names looked up in DNS, unless DNS is encrypted.
- The site name in the TLS handshake, the *SNI*, unless both ends support Encrypted Client Hello.
- The IP address of every server, and from it, often, the company that runs it.
- The size and timing of every packet. A video stream, a voice call and a software update each have a recognisable rhythm, and a known page often has a recognisable size.

A *VPN* wraps all of this in one encrypted tunnel to a server elsewhere. The local network and the provider then see only that a VPN is in use, how much data flows, and when. The VPN operator, on the other hand, now sees everything the provider used to, so trust moves rather than disappears. A VPN does nothing about what the far end learns: an account that is logged in, a browser fingerprint, a tracking cookie. It also fails quietly if the system keeps sending DNS queries outside the tunnel.

## In files

A phone photo carries *EXIF* tags: the camera make and model, lens settings, the time to the second and, if location was enabled, latitude, longitude and altitude. On 3 December 2012 the magazine Vice published a photo of John McAfee, then wanted for questioning in Belize, with the headline that its reporters were with him. The image still had its GPS tags, and within hours readers had placed it in Guatemala, near the Belize border. He was arrested there two days later.

Most large social networks remove location tags when a photo is uploaded. Email attachments, cloud shares and photos sent as files usually keep them. Office documents store an author name, an organisation, edit times and sometimes tracked changes, and PDF files record the program that made them.

Paper is not clean either. Many colour laser printers add a faint grid of yellow dots to every page, encoding the printer's serial number and the time of printing; the Electronic Frontier Foundation decoded one maker's pattern in 2005. When The Intercept published a scanned NSA document in June 2017, analysts read from the dots that it was printed on 9 May 2017.

## Defences

For photos, switch off location tagging in the camera, or remove tags before sharing. The command-line tool `exiftool` removes every tag with `-all=`; a screenshot of the photo also drops them, at some cost in quality. For documents, export a fresh PDF and check its properties before sending. On the network, encrypted DNS and a VPN move the view away from the local network and the provider. Timing and volume remain visible to whoever carries the traffic.

The same tags serve investigators. Open-source researchers check whatever metadata survives, alongside shadows and landmarks, when working out where and when a photo was taken.

## Try it

The Zero's `camera` saves plain JPEGs with no tags, named by date and time, which is metadata of its own.

1. Open `camera`, press `space` to take a picture, note the name it shows after `saved`, and quit. In a terminal, run `exiftool` on that file in `~/Pictures`. Only file details appear, and the time sits in the name.
2. Copy it to `~/tmp/t.jpg` and add a location by hand:
```
cd ~/tmp
exiftool -GPSLatitude=51.5007 \
  -GPSLatitudeRef=N \
  -GPSLongitude=0.1246 \
  -GPSLongitudeRef=W t.jpg
exiftool -gps:all t.jpg
```
3. The last line prints the position as a phone would store it. Note that exiftool kept a copy called `t.jpg_original`.
4. Strip it with `exiftool -all= t.jpg` and run the `-gps:all` check again: nothing. Delete both files with `rm t.jpg t.jpg_original`.
5. Run `tcpdump -ni wlan0 -l port 53` in one terminal and `curl -sI https://example.com` in another. The name `example.com` crosses the network in clear before the encrypted connection begins. Stop with `ctrl+c`.
