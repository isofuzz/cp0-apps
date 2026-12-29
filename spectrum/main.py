#!/usr/bin/env python3
"""sdr: a GUI over the RTL-SDR Blog V4L dongle (and a HackRF One, when one is
plugged in) for the CardputerZero.

A home menu picks a mode. Only one mode uses a radio at a time, and its
subprocess is killed on mode change and on exit, so quitting the app leaves
nothing running -- in particular, never a transmitter.

RTL-SDR modes (receive only):

  * spectrum   rtl_power sweeps a band -> a live B/W spectrum line and a
               scrolling waterfall.
  * fm radio   rtl_fm | pw-cat plays broadcast FM; a tuner + a signal meter.
  * 433        rtl_433 decodes ISM-band sensors (weather / TPMS / door) into a
               live list (name, id, reading).
  * planes     one list of aircraft from three bands the dongle takes turns on
               (SLOTS): 1090 MHz ADS-B (rtl_adsb), VDL2 datalink messages
               (dumpvdl2, acars.py) joined to them by ICAO address, and 978 MHz
               UAT (rtl_sdr | dump978 | uat2text, rtlsdr.Planes band 978).
               fisb.py reads the FIS-B weather on 978 for other apps.
  * pagers, balloons, ships, tx check: each in its own module
               (pagers.py, sonde.py, ais.py, txcheck.py) with its own
               notes. balloons tracks weather radiosondes (rs41mod / lms6Xmod);
               ships lists AIS vessels (rtl_ais).
  * scanner    part of radio: on two-way bands (public safety, airband, ham)
               it finds busy channels and scans-and-stops (scanner.py).

HackRF One modes (sdk hackrf.py; 1 MHz - 6 GHz, can TRANSMIT):
  * wide scan  hackrf_sweep over presets the dongle can't reach (2.4 / 5 GHz
               wifi+bt, gps, gsm/lte) and a 50 MHz - 6 GHz survey. r records
               at the peak.
  * record     hackrf_transfer -r: I/Q from a centre frequency to
               ~/captures/<name>.cs8 + a .json sidecar (freq, rate).
  * replay     hackrf_transfer -t: transmit a capture back out. Every key-up
               goes through an explicit confirm naming the frequency and
               gain; enter or esc drops the carrier.

Hardware (device only):
  * RTL-SDR Blog V4L ("V4 Lite": RTL2832U + R820T) on USB, receive only,
    ~0.5-1766 MHz. Below 28.8 MHz the dongle's built-in upconverter is switched
    in by the driver (no direct sampling). It needs the rtl-sdr-blog fork of
    librtlsdr (cardputer repo system/sdr/install-driver.sh); Debian's
    librtlsdr 2.0.2 prints "PLL not locked" and hears only noise. Healthy:
    `rtl_test -t` says "RTL-SDR Blog V4 Lite Detected". The DVB-T kernel module
    is blacklisted. One app owns the dongle at a time.
  * CLI tools used: rtl_test (detect), rtl_power (CSV sweep), rtl_fm (FM demod),
    rtl_433 (ISM decode), rtl_adsb (ADS-B). Audio out via pw-cat (or aplay).
  * These tools are CPU-heavy on the A53, so sweeps use modest bins / integration,
    parsing is incremental in a background thread, and only one runs at a time.

Headless preview: there is no dongle and cp0.HEADLESS is set, so every rtl_*
call goes through a FAKE data layer (a sample sweep, sample 433 decodes and
sample aircraft) and every screen still renders. Each real rtl_* path below is
marked "untested on device".

Preview on a computer (no device):
    tools/cp0-preview apps/sdr
    tools/cp0-preview apps/sdr wait:1 enter wait:2 esc down enter wait:1 esc esc
"""
import json
import math
import os
import queue
import shutil
import subprocess
import sys
import threading
import time

import numpy as np

# The SDK reaches the device through apps/sdk/install.sh (copies into
# site-packages). A module added to sdk/python since the last install would
# crash the import below (hackrf.py did, 2026-12-21), so fall back to the
# repo's copy. Appended, not prepended: installed versions still win.
_SDK = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.append(_SDK)

import cp0
import cp0widgets as w
import hackrf
import rtlsdr

import acars
import ais
import ft8
import pagers
import same
import scanner
import sats
import sonde
import trains
import txcheck
import where as WH

# cp0.HEADLESS is set by the preview harness and on-device `cp0-app test`. There
# is no dongle or rtl_* tooling there, so the app uses FAKE data and never shells
# out. The headless JSON CLI (cp0-sdr) sets CP0_REAL=1 so it can drive
# the real rtl_* tools on the device, and CP0_FAKE=1 forces the sample data
# anywhere (preview, selftest). The on-device GUI is not headless, so FAKE=False.
FAKE = (os.environ.get("CP0_FAKE") == "1"
        or (cp0.HEADLESS and os.environ.get("CP0_REAL") != "1"))

W, Hgt = cp0.W, cp0.H

# ---- spectrum / waterfall geometry
# One shared cp0widgets.Waterfall spans the whole area: a live spectrum bar row
# on top, the scrolling B/W dither waterfall below, a freq/peak axis strip at the
# bottom. SpectrumReader feeds it each finished sweep.
SPEC_X = 8
SPEC_W = W - 16                 # 304
SPEC_Y = 28
WF_BOTTOM = 150                 # waterfall widget bottom (hint sits below)
WF_SPEC_H = 38                  # height of the live spectrum bar row inside it

# bands for the sweep (f0, f1 in Hz). The V4L receives ~0.5-1766 MHz.
BANDS = [
    {"label": "fm 88-108",       "f0": 88.0e6,  "f1": 108.0e6},
    {"label": "airband 118-137", "f0": 118.0e6, "f1": 137.0e6},
    {"label": "433 ism",         "f0": 433.0e6, "f1": 434.8e6},
    {"label": "315 remotes",     "f0": 314.0e6, "f1": 316.0e6},
    {"label": "2m 144-148",      "f0": 144.0e6, "f1": 148.0e6},
    {"label": "survey 400-800",  "f0": 400.0e6, "f1": 800.0e6},
]



def fm_presets():
    """Your stations, from SDR_FM_PRESETS in ~/.config/cp0/settings,
    e.g. `SDR_FM_PRESETS=jazz=88.3,news=93.9`. Bad entries are skipped."""
    out = []
    for item in (cp0.setting("SDR_FM_PRESETS") or "").split(","):
        name, _, mhz = item.rpartition("=")
        try:
            f = float(mhz)
        except ValueError:
            continue
        if name.strip() and 76.0 <= f <= 108.0:
            out.append((name.strip()[:16], f))
    return out


# Radio tuning keys -> (which step, direction). Arrows, plus vim keys.
FM_KEYS = {"left": ("fine", -1), "right": ("fine", 1), "down": ("coarse", -1), "up": ("coarse", 1),
           "h": ("fine", -1), "l": ("fine", 1), "j": ("coarse", -1), "k": ("coarse", 1)}

MODES = [
    ("spectrum",    "waterfall sweep"),
    ("radio",       "fm am air ham, scanner"),
    ("433 sensors", "weather / tpms / door"),
    ("planes",      "aircraft + their messages"),
    (pagers.NAME,   pagers.DESC),
    (sonde.NAME,    sonde.DESC),
    (ais.NAME,      ais.DESC),
    (trains.NAME,   trains.DESC),
    (txcheck.NAME,  txcheck.DESC),
    (ft8.NAME,      ft8.DESC),
    (sats.NAME,     sats.DESC),
    ("wide scan",   "to 6 ghz"),
    ("record",      "i/q to a file"),
    ("replay",      "transmit"),
]
# Modes that run on the HackRF instead of the RTL-SDR dongle.
HACKRF_MODES = ("wide scan", "record", "replay")

# The home menu, grouped so it stays readable as modes are added. A mode not
# named here lands at the end of "decode". The hackrf group shows only while a
# HackRF is on the USB bus (hackrf.present() reads sysfs, so polling is cheap).
GROUPS = [
    ("listen", ["radio", "spectrum"]),
    ("track",  ["planes", "trains", "ships", "balloons", "satellites"]),
    ("decode", ["pagers", "433 sensors", "world (ft8)", "tx check"]),
    ("hackrf", list(HACKRF_MODES)),
]


def home_rows(with_hackrf):
    """[(group, name, desc)] in menu order."""
    desc = dict(MODES)
    named = {n for _, names in GROUPS for n in names}
    out = []
    for g, names in GROUPS:
        if g == "hackrf" and not with_hackrf:
            continue
        names = [n for n in names if n in desc]
        if g == "decode":
            names += [n for n, _ in MODES if n not in named and n not in HACKRF_MODES]
        out += [(g, n, desc[n]) for n in names]
    return out

# record: what the r / s keys cycle through. Sizes add up fast (2 bytes per
# sample: 2 Msps x 2 s = 8 MB), the card is precious, and the A53 drops samples
# writing much past ~8 Msps to the SD card, so the defaults stay small.
REC_RATES = [2_000_000, 4_000_000, 8_000_000, 10_000_000, 20_000_000]
REC_SECS = [1, 2, 5, 10, 30]
TX_GAINS = [0, 10, 20, 30, 40, 47]
# A looped replay stops itself after this long. Gh0st freezes an app you switch
# away from and gives it no warning, so nothing else would end a loop.
LOOP_MAX_S = 60

ABOUT = (
    "A software-defined radio turns raw "
    "radio signals into samples the CardputerZero can decode, so one USB dongle "
    "works as an FM radio, a spectrum scope, a sensor decoder and a plane "
    "tracker.\n\n"
    "Spectrum sweeps a band and draws a waterfall of which frequencies are busy. "
    "FM plays broadcast radio with a signal meter. 433 decodes cheap ISM sensors "
    "nearby (weather stations, tyre pressure, door contacts). Planes lists the "
    "aircraft around you and the text messages they send.\n\n"
    "Pagers decodes POCSAG and FLEX pager messages. Tx check watches a "
    "frequency to confirm one of your own sub-GHz transmitters is on the air.\n\n"
    "Each mode has its own ? help and a v raw view (the actual rtl_* command + "
    "output). Needs an RTL-SDR Blog V4L on USB (receive only, ~0.5-1766 MHz); "
    "without it the receive screens say so. The rtl_* tools are CPU-heavy, so only "
    "one mode owns the dongle at a time and the subprocess is killed on exit.\n\n"
    "With a HackRF One plugged in three more modes open. Wide scan sweeps "
    "up to 6 GHz (2.4 and 5 GHz wifi/bluetooth, gps, cellular). Record saves "
    "raw I/Q from any frequency to ~/captures. Replay transmits a capture back "
    "out: the only mode that sends, and it asks first every time.\n\n"
    "Receiving broadcast, ISM and ADS-B signals is legal in most places. "
    "Retransmitting or decoding private traffic may not be. Transmitting "
    "needs a licence or a band and power you are allowed to use; that is on "
    "you, the app can't check it."
)

HELP = {
    "spectrum": (
        "Spectrum is a waterfall scope. The bar row at the top is the live signal "
        "strength across the band. The stippled image below scrolls downward and "
        "shows history: each row is one past sweep, newest at the top.\n\n"
        "A bright vertical streak is a transmitter on that frequency. The wider "
        "the streak, the wider its signal. The 'pk' label is the loudest spot "
        "in the sweep (frequency + level in dB). The left/right numbers are the "
        "band edges.\n\n"
        "Bands: FM, airband, 433, remotes, 2m, or a wide survey."),
    "radio": (
        "A tuner you listen to. The big number is the frequency. Holding a key "
        "keeps tuning; while audio plays, it follows about half a second after "
        "you stop pressing.\n\n"
        "Opening radio asks what to listen to: FM "
        "broadcast, AM broadcast, airband (aircraft talking to towers), NOAA "
        "weather, and the 2m, 70cm, 40m and 20m ham bands. Each sets the right "
        "demodulator and step for you. FM presets come from your settings file.\n\n"
        "Free tune goes anywhere the dongle reaches (0.5 to 1766 MHz). There "
        "m cycles the demodulator (narrow fm for two-way radio, wide fm "
        "for broadcast, am, usb, lsb) and s the step; up/down move ten "
        "steps. If a signal sounds garbled, it is usually the wrong mode.\n\n"
        "Receive only: the dongle cannot transmit, so listening to ham bands "
        "needs no licence. AM and the 40m/20m bands want a long wire antenna; "
        "the small dipole hears only strong ones.\n\n"
        "Finding stations: opening a band sweeps it once and draws a band map, a "
        "strip with a bar wherever something is transmitting, a tick under each "
        "station it found (drawn bright) and a pointer at your dial. Once it has "
        "found stations, up/down hop between them while "
        "left/right still fine-tune (Fn+l / Fn+m make the big step). "
        "A new sweep pauses the audio for a few seconds, because the dongle "
        "does one job at a time.\n\n"
        "On FM, r switches station names off and on. Off uses the older, "
        "lighter way of playing, in case the sound stutters.\n\n"
        "On FM, e switches which channels count as stations: us channels (odd "
        "tenths only, as in the Americas) or all channels (everywhere else). It "
        "starts on us channels when the device's timezone is in the Americas, "
        "and remembers what you pick.\n\n"
        "Station names: many FM stations send a little text alongside the music "
        "(RDS). While one plays, its name shows beside the frequency and its "
        "radio text (often the song) replaces the line below; a long text "
        "changes a line at a time. It takes a few seconds to arrive, needs a "
        "clean signal, and not every station sends it. It needs the redsea "
        "decoder; without it the title says 'no redsea' and the radio plays "
        "as before.\n\n"
        "Weather alerts: while NOAA weather plays, the alert header stations send "
        "before every warning (and in the weekly test, Wednesdays around noon) is "
        "decoded. A banner names the event, the counties and how long it lasts; "
        "enter clears it. They are also logged to "
        "~/.local/state/cp0/sdr-alerts.log. It needs multimon-ng.\n\n"
        "Scanner: the public safety bands (vhf, uhf, 800, low), airband and "
        "2m/70cm find their own channels: opening one listens across the band "
        "for 40 s and marks what it hears. Scanning stops on a "
        "channel while someone talks and moves on when they stop. Voice plays; digital "
        "(p25, dmr...) is named and plays when it is clear; control channels "
        "and carriers are left out. radioreference.com lists your local "
        "frequencies: you can type any of them.\n\n"
        "Many police agencies encrypt (a whole county sheriff, often): an "
        "encrypted call shows 'encrypted' and stays silent, nothing decodes it. "
        "Fire, EMS, highway patrol and rural agencies are often clear. Listening "
        "is legal in most of the US; using it to evade police is not."),
    "433 sensors": (
        "433 listens on 433.92 MHz, where cheap unlicensed devices transmit in "
        "the clear: weather stations, TPMS tyre sensors, door/window contacts, "
        "doorbells. rtl_433 decodes them.\n\n"
        "Each row is one device: its model + id on the left, its latest reading on "
        "the right (temperature, humidity, psi, open/closed...). Opening a "
        "device shows the full reading and how many times it's been heard.\n\n"
        "The devices broadcast these readings themselves; the app only listens."),
    "planes": (
        "Planes lists the aircraft around you. They broadcast who and where "
        "they are, unencrypted: airliners on 1090 MHz (ADS-B), and in the US "
        "many small aircraft on 978 MHz (UAT). Airliners also send short text "
        "messages to their airline and to air traffic control (ACARS, today "
        "mostly carried over VDL2 near 137 MHz): position and fuel reports, "
        "gate and weather requests, free text.\n\n"
        "One dongle hears one band at a time, so the app takes turns: 45 s on "
        "1090, 90 s on VDL2, 30 s on 978, round and round. The title says which band is listening. Everything heard "
        "stays in the list.\n\n"
        "Each row is one aircraft: its callsign (or flight number, "
        "registration, address), altitude, distance when your GPS has a fix, "
        "and how many messages it sent. Aircraft with messages come first; 978 "
        "marks one heard on UAT. A message joins its aircraft by the ICAO "
        "address VDL2 carries, or by matching flight or registration. Opening "
        "one shows what is known about it, then its messages, newest first.\n\n"
        "b can keep one band on instead of taking turns: 1090, vdl2, 978, or "
        "classic acars on 130 MHz. Many messages are empty acknowledgements "
        "(label _d) or link tests (Q0); that is normal."),
    "wide scan": (
        "Wide scan is the spectrum waterfall on the HackRF One, which reaches "
        "1 MHz to 6 GHz, far past the dongle's 1.7 GHz. Bands: the "
        "433/868/915 ISM bands, gsm and lte downlinks, gps L1, 2.4 GHz wifi "
        "and bluetooth, 5 GHz wifi, a sub-ghz survey, or 50 MHz-6 GHz at "
        "once (slow to refresh: hackrf_sweep steps the whole range).\n\n"
        "Reading it is the same as spectrum: the bar row is now, the stipple "
        "below is history, 'pk' is the loudest spot. Jumping to record tunes it "
        "to that peak, so finding a signal and capturing it is two keys.\n\n"
        "Receive only."),
    "record": (
        "Record saves raw I/Q samples from the HackRF to a file: the radio "
        "signal itself, not audio. Replay can send it back out, and desktop "
        "tools (inspectrum, URH, GNU Radio) can open it.\n\n"
        "The sample rate is the width of spectrum captured. "
        "The line under the frequency says how big "
        "the file will be: 2 bytes per sample, so 2 Msps for 2 s is 8 MB. "
        "Past ~8 Msps the card can't keep up and samples drop.\n\n"
        "Files go to ~/captures as name.cs8 (8-bit signed I/Q) with a "
        "name.json beside it holding the frequency and rate. They are big: "
        "delete what you don't need in replay.\n\n"
        "Receive only."),
    "replay": (
        "Replay transmits a recording back on the air with the HackRF: the "
        "only mode in this app that sends. A "
        "confirm names the frequency and gain before anything keys up. Any "
        "key stops the carrier.\n\n"
        "TX gain runs 0-47 dB, the amp adds 11 dB, and a loop repeats the "
        "file until you stop it (60 s at most). Start at low gain: a bench test "
        "across a room needs almost none.\n\n"
        "Replaying a signal works on things with no rolling code: cheap "
        "remotes, doorbells, ISM sensors you own. Rolling-code fobs (most "
        "cars and garage doors) reject a replayed code by design.\n\n"
        "You are the transmitter's operator. Sending on a frequency you "
        "aren't licensed or allowed to use, or jamming anything, is illegal "
        "almost everywhere."),
}

RAW = {
    "spectrum": (
        "rtl_power -f <f0>:<f1>:<bin> -i 1 -g 30 -\n\n"
        "streams CSV, one row per sub-range of the sweep:\n\n"
        "2024-01-01, 12:00:00, 433000000, 434000000,\n"
        "  5000, 72, -41.2, -43.8, -39.1, -52.0, ...\n\n"
        "the last columns are dB per frequency bin. The app reassembles a full "
        "sweep, normalises it, and scrolls it into the waterfall.\n\n"
        "run it yourself: gh0st kali  (rtl_power / rtl_fm / rtl_433 live there)"),
    "radio": (
        "fm:  rtl_fm -M wbfm -f <hz> -g 30 -s 170000 -r 32000 -E deemp -\n"
        "am:  rtl_fm -M am -f <hz> -g 40 -E dc -s 12000 -\n"
        "ham: rtl_fm -M fm|usb|lsb -f <hz> -g 40 -s 16000 -\n"
        "  | pw-cat --playback --raw --format s16 --rate <rate> -\n\n"
        "fm with station names (when redsea is installed):\n"
        "rtl_fm -M fm -l 0 -A std -s 171000 -g 30 -F 9 -f <hz> -\n"
        "  | redsea -r 171000 -u     (one JSON line per RDS group)\n"
        "  | ffmpeg lowpass 2122 Hz, resample 32000  | pw-cat\n\n"
        "noaa weather alerts (a copy of the audio, resampled 16000 -> 22050):\n"
        "  multimon-ng -q -c -a EAS -t raw -\n"
        "  EAS: ZCZC-WXR-RWT-004013+0030-3551705-KPSR/NWS-\n\n"
        "scanner bands: one rtl_tcp -s 1920000 -g 40, retuned over its socket\n"
        "  (never reopened); a spectrum per window finds channels and opens\n"
        "  the squelch; stopped: mix, /8, 80-tap /5, fm discriminator 48 kHz\n"
        "  | dsd-fme -i - -o - -fa    (p25 / dmr / ysf...; ENC = encrypted)\n\n"
        "rtl_fm demodulates to raw audio samples; the app holds half a second of "
        "them as a cushion and pw-cat plays them. "
        "The meter uses a separate one-shot rtl_power snapshot around the tuned "
        "frequency (only when not playing).\n\n"
        "run it yourself: gh0st kali"),
    "433 sensors": (
        "rtl_433 -F json\n\n"
        "one JSON object per decoded packet, e.g.:\n\n"
        '{\"model\":\"Acurite-Tower\",\"id\":\"0x2f12\",\n'
        '  \"temperature_C\":21.3,\"humidity\":48}\n\n'
        "the app keeps the newest reading per (model,id) and summarises it.\n\n"
        "run it yourself: gh0st kali"),
    "planes": (
        "1090: rtl_adsb\n"
        "  AVR Mode S frames, one per line:\n"
        "  *8D4840D6202CC371C32CE0576098;\n"
        "  DF11/17/18: ICAO address, callsign,\n"
        "  altitude, position.\n\n"
        "vdl2: dumpvdl2 --rtlsdr 0 --gain 40\n"
        "  --output decoded:json:file:path=-\n"
        "  136650000 136700000 136800000\n"
        "  136875000 136975000\n"
        "  one JSON object per frame; the ones\n"
        "  carrying ACARS become messages.\n\n"
        "978: rtl_sdr -f 978000000 -s 2083334\n"
        "  -g 49.6 - | dump978 | uat2text\n"
        "  HDR: Address / SV: Altitude, Latitude\n"
        "  / MS: Callsign blocks per aircraft.\n\n"
        "acars: acarsdec --output json:file:path=-\n"
        "  -g 40 --rtlsdr 0 130.025 ... 131.550\n\n"
        "run it yourself: gh0st kali"),
    "wide scan": (
        "hackrf_sweep -f <lo_mhz>:<hi_mhz> -w <bin_hz> -l 32 -g 20\n\n"
        "streams CSV, one row per FFT segment:\n\n"
        "2024-01-01, 12:00:00.0, 2400000000,\n"
        "  2405000000, 5000.00, 20, -39.6, -41.8, ...\n\n"
        "hz_low, hz_high, bin width, samples, then dB per bin. A sweep ends "
        "when hz_low wraps to the bottom; the app averages bins into columns "
        "and scrolls each sweep into the waterfall. -l/-g are the LNA and VGA "
        "gains.\n\n"
        "run it yourself: hackrf_sweep -f 2400:2483 -1"),
    "record": (
        "hackrf_transfer -r ~/captures/<name>.cs8\n"
        "  -f <hz> -s <rate> -n <samples> -l 32 -g 20\n\n"
        "writes interleaved 8-bit signed I, Q bytes until -n samples. The "
        "sidecar <name>.json holds center_hz and rate_hz so replay and "
        "desktop tools know how to read it.\n\n"
        "run it yourself: hackrf_transfer -r x.cs8 -f 433920000 -s 2000000 -n 4000000"),
    "replay": (
        "hackrf_transfer -t ~/captures/<name>.cs8\n"
        "  -f <hz> -s <rate> -x <gain> [-a 1] [-R]\n\n"
        "-x is the TX VGA gain (0-47 dB), -a 1 the extra RF amplifier, -R "
        "repeats the file. TRANSMITS. The app sends SIGTERM to stop, and "
        "hackrf_transfer drops the carrier on exit."),
}

# Hotkeys shown first on each mode's ? page (radio's depend on the band: radio_keys).
KEYS = {
    "spectrum": [("b", "pick a band")],
    "433 sensors": [("up/down", "choose a device"), ("enter", "full reading")],
    "planes": [("up/down", "choose an aircraft"), ("enter", "details and messages"),
               ("b", "listen to one band, or take turns")],
    "wide scan": [("b", "pick a band"), ("r", "record at the peak")],
    "record": [("t", "type the centre frequency"), ("r", "cycle the sample rate"),
               ("s", "cycle the length"), ("enter", "start, or stop early")],
    "replay": [("up/down", "choose a capture"), ("enter", "transmit (asks first)"),
               ("g", "cycle the tx gain"), ("a", "amplifier on/off"), ("l", "loop on/off"),
               ("d", "delete the capture")],
}


def radio_keys(band):
    """The radio's hotkeys for this band: scanner bands, the weather band, fm
    and free tune each have their own."""
    key, scan = band["key"], band.get("scan")
    ks = [("left/right", "fine tune")]
    if scan:
        ks += [("up/down", "next channel found"), ("space", "find channels again"),
               ("s", "scan, stop on voice; again stops"),
               ("enter", "listen, or hold while scanning"), ("d", "skip this channel for good"),
               ("n", "name this channel"), ("g", "list channels, busiest first")]
    else:
        ks += [("up/down", "big step, or next station found"), ("enter", "start or stop audio"),
               ("space", "sweep the band for stations"), ("g", "list stations, strongest first")]
    if key == "free":
        ks += [("m", "cycle the demodulator"), ("s", "cycle the step")]
    if key == "fm":
        ks += [("r", "station names on/off"), ("e", "us channels or all channels")]
    if key == "wx":
        ks += [("a", "list recent weather alerts")]
    return ks + [("b/tab", "pick another band"), ("p", "pick an fm preset"),
                 ("t", "type a frequency in MHz")]


# Modes that live in their own module; each brings its own help, keys and raw text.
EXTRA = {m.NAME: m for m in (pagers, sonde, ais, txcheck, ft8, trains, sats)}
for _m in EXTRA.values():
    HELP[_m.NAME], RAW[_m.NAME] = _m.HELP, _m.RAW
    KEYS[_m.NAME] = getattr(_m, "KEYS", [])


def mhz(hz):
    return "%.2f MHz" % (hz / 1e6)


# ---------------------------------------------------------------- shared radio
# Dongle presence/ownership, process tracking, the band table and the audio
# engine all live in the SDK's rtlsdr module so every SDR app behaves the same.
_spawn, _kill, kill_all = rtlsdr.spawn, rtlsdr.kill, rtlsdr.kill_all
RADIO_BANDS = rtlsdr.BANDS


# What the "can't use the dongle" screens say; set from the last detection.
WHY_NOT = ["checking the dongle..."]


def detect_dongle():
    """(ok, label) for the title status line. Says who has the dongle if it is
    busy, and never opens it in that case (a second open can wedge the V4L)."""
    st = rtlsdr.status()
    if not st["usable"]:
        return (False, "busy: " + st["busy_by"] if st["busy"] else
                ("no dongle" if not st["present"] else "no tools"))
    who = rtlsdr.claim("sdr")
    if who:
        return (False, "busy: " + who)
    ok, label, _hint = rtlsdr.probe()
    return (ok, label)


# Same for the HackRF, which is a separate USB device with its own claim: the
# two radios never contend, so a missing HackRF never blocks the dongle modes.
WHY_NOT_HRF = ["checking the hackrf..."]


def detect_hackrf():
    st = hackrf.status()
    if not st["usable"]:
        return (False, "busy: " + st["busy_by"] if st["busy"] else
                ("no hackrf" if not st["present"] else "no hackrf tools"))
    who = hackrf.claim("sdr")
    if who:
        return (False, "busy: " + who)
    ok, label, _hint = hackrf.probe()
    return (ok, label)


# ---------------------------------------------------------------- spectrum
class SpectrumReader:
    """Sweeps one band with rtl_power, reassembles each full sweep into SPEC_W
    columns, and keeps a normalised spectrum line + a scrolling waterfall.

    Real path (device): `rtl_power -f f0:f1:bin -i 1 -g 30 -` streams CSV to
    stdout; a background thread parses it row-by-row (each row is a sub-range of
    the sweep) and pushes a finished sweep when the frequency wraps back to f0.
    Untested on device: the rtl_power invocation, the ~1 s sweep cost
    on the A53, and the gain / bin settings."""

    def __init__(self, band):
        self.band = band
        self.f0, self.f1 = band["f0"], band["f1"]
        self.cols = None                         # np float32 [SPEC_W], 0..1
        # shared RF waterfall widget (cols are already 0..1, so no dBm mapping)
        self.view = w.Waterfall(SPEC_X, SPEC_Y, SPEC_W, WF_BOTTOM - SPEC_Y,
                                spec_h=WF_SPEC_H, axis_h=11)
        self.lo = self.hi = None                 # running dB window
        self.peak = None                         # (freq_hz, dB)
        self._q = queue.Queue()
        self._proc = None
        self._stop = False
        self._fake_at = 0.0
        # real-sweep accumulator
        self._acc_sum = np.zeros(SPEC_W, np.float64)
        self._acc_cnt = np.zeros(SPEC_W, np.int32)
        self._prev_low = None
        # fake synthesis
        self._rng = np.random.RandomState(0x5D7)
        x = np.arange(SPEC_W)
        self._floor = -44.0 + 3.0 * np.sin(np.linspace(0, 3.3, SPEC_W))
        self._peaks = [(0.09, 30, 2.4), (0.26, 23, 1.8), (0.45, 34, 2.1),
                       (0.61, 19, 1.5), (0.78, 28, 2.6), (0.91, 16, 1.4)]
        self._x = x

    # lifecycle
    def start(self):
        if FAKE:
            for _ in range(100):                 # pre-fill so the waterfall starts full
                self._push(self._fake_sweep())
            return
        span = self.f1 - self.f0
        binhz = int(max(5000, span / 1000))      # ~1000 bins, >=5 kHz
        cmd = ["rtl_power", "-f", "%d:%d:%d" % (int(self.f0), int(self.f1), binhz),
               "-i", "1", "-g", "30", "-"]
        try:
            self._proc = _spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            threading.Thread(target=self._read, daemon=True).start()
        except Exception:  # noqa: BLE001
            self._proc = None

    def stop(self):
        self._stop = True
        _kill(self._proc)
        self._proc = None

    # real parsing (background thread)
    def _read(self):
        for line in self._proc.stdout:
            if self._stop:
                break
            self._parse_row(line)
        # flush whatever we have
        if self._acc_cnt.any():
            self._finish_sweep()

    def _parse_row(self, line):
        p = line.split(",")
        if len(p) <= 6:
            return
        try:
            low, step = float(p[2]), float(p[4])
            vals = [float(x) for x in p[6:] if x.strip()]
        except ValueError:
            return
        if self._prev_low is not None and low < self._prev_low - step:
            self._finish_sweep()                 # frequency wrapped -> new sweep
        self._prev_low = low
        span = self.f1 - self.f0
        for i, v in enumerate(vals):
            c = low + step * (i + 0.5)
            col = int((c - self.f0) / span * SPEC_W)
            if 0 <= col < SPEC_W:
                self._acc_sum[col] += v
                self._acc_cnt[col] += 1

    def _finish_sweep(self):
        cnt = self._acc_cnt
        arr = np.full(SPEC_W, np.nan)
        m = cnt > 0
        arr[m] = self._acc_sum[m] / cnt[m]
        self._acc_sum[:] = 0
        self._acc_cnt[:] = 0
        self._prev_low = None
        self._q.put(arr)

    # called each frame from the UI thread
    def poll(self):
        if FAKE:
            now = time.time()
            if now >= self._fake_at:
                self._fake_at = now + 0.18
                self._push(self._fake_sweep())
            return
        drained = False
        try:
            while True:
                self._push(self._q.get_nowait())
                drained = True
        except queue.Empty:
            pass
        return drained

    def _fake_sweep(self):
        arr = self._floor + self._rng.normal(0, 1.3, SPEC_W)
        for pos, amp, w in self._peaks:
            c = pos * SPEC_W
            a = amp + self._rng.normal(0, 2.0)
            arr += a * np.exp(-((self._x - c) ** 2) / (2.0 * (w * 2.0) ** 2))
        return arr

    def _push(self, arr):
        good = np.isfinite(arr)
        if not good.any():
            return
        if not good.all():                        # fill gaps by interpolation
            idx = np.arange(SPEC_W)
            arr = np.interp(idx, idx[good], arr[good])
        fin = arr
        lo = float(np.percentile(fin, 5))
        hi = float(np.percentile(fin, 95))
        if hi - lo < 6:
            hi = lo + 6
        self.lo = lo if self.lo is None else self.lo * 0.7 + lo * 0.3
        self.hi = hi if self.hi is None else self.hi * 0.7 + hi * 0.3
        norm = np.clip((arr - self.lo) / (self.hi - self.lo), 0.0, 1.0)
        self.cols = norm
        self.view.push(norm)                      # scroll one row into the waterfall
        pk = int(np.argmax(arr))
        self.peak = (self.f0 + (pk + 0.5) / SPEC_W * (self.f1 - self.f0), float(arr[pk]))


def draw_spectrum(app, r, have=True, title="sdr · spectrum", why=WHY_NOT,
                  plug="plug the RTL-SDR dongle into USB", extra=""):
    app.title(title, right=r.band["label"])
    if r.cols is None:
        if not have:
            app.text(0, 74, why[0], size=15, color=cp0.MID, align="center", width=W)
            app.text(0, 98, plug, size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint("b band · ? help · esc back")
            return
        app.text(0, 90, "sweeping...", size=15, color=cp0.MID, align="center", width=W)
        app.hint("b band · ? help · esc back")
        return
    # live spectrum row + scrolling B/W dither waterfall + freq/peak axis strip
    peak = ""
    if r.peak:
        f, db = r.peak
        peak = "pk %.2f  %+.0f dB" % (f / 1e6, db)
    r.view.draw(app, axis=("%.1f" % (r.f0 / 1e6), "%.1f" % (r.f1 / 1e6)), peak=peak)
    app.hint("b band · " + extra + "v raw · ? help · esc back")


# ---------------------------------------------------------------- hackrf: wide scan
class WideReader:
    """hackrf.Sweep wearing SpectrumReader's shape (band, f0, f1, cols, peak,
    view), so draw_spectrum draws both radios the same way."""

    def __init__(self, band):
        self.band = band
        self.sw = hackrf.Sweep(band, width=SPEC_W)
        self.f0, self.f1 = self.sw.f0, self.sw.f1
        self.view = w.Waterfall(SPEC_X, SPEC_Y, SPEC_W, WF_BOTTOM - SPEC_Y,
                                spec_h=WF_SPEC_H, axis_h=11)
        self.cols = None
        self.peak = None

    def start(self):
        self.sw.start()

    def stop(self):
        self.sw.stop()

    def poll(self):
        self.sw.poll()
        frames = self.sw.frames()
        for f in frames:
            self.view.push(f)
        if frames:
            self.cols, self.peak = self.sw.cols, self.sw.peak
        return bool(frames)


# ---------------------------------------------------------------- hackrf: record
def human_bytes(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" if unit == "B" else "%.1f %s") % (n, unit)
        n /= 1024.0


def rec_bytes(rate_hz, secs):
    """File size of a capture: 2 bytes (I, Q) per sample."""
    return int(rate_hz * secs * 2)


def free_bytes(path=os.path.expanduser("~")):
    try:
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize
    except OSError:
        return None


class Recorder:
    """record mode's settings plus the hackrf.Capture in flight, if any."""

    def __init__(self):
        self.freq = 433.92               # MHz
        self.rate_i = 0
        self.secs_i = 1
        self.cap = None                  # hackrf.Capture while recording
        self.last = None                 # status dict from the last poll
        self.saved = None                # name of the last finished capture

    @property
    def rate(self):
        return REC_RATES[self.rate_i]

    @property
    def secs(self):
        return REC_SECS[self.secs_i]

    def size(self):
        return rec_bytes(self.rate, self.secs)

    def recording(self):
        return self.cap is not None and not self.cap.done

    def start(self):
        self.saved = None
        self.cap = hackrf.Capture(self.freq * 1e6, rate_hz=self.rate, seconds=self.secs)
        self.cap.start()
        self.last = self.cap.poll()

    def stop(self):
        if self.cap is not None:
            self.cap.stop()

    def poll(self):
        if self.cap is None:
            return
        self.last = self.cap.poll()
        if self.cap.done and self.saved is None and not self.cap.error:
            self.saved = self.cap.name


def draw_record(app, rec, have=True):
    st = rec.last if rec.cap is not None else None
    right = "rec %.1fs" % st["elapsed"] if rec.recording() and st else "idle"
    app.title("spectrum · record", right=right)
    app.text(0, 34, "%.3f" % rec.freq, size=36, bold=True, align="center", width=W)
    sz = rec.size()
    line = "MHz · %g Msps · %d s · %s" % (rec.rate / 1e6, rec.secs, human_bytes(sz))
    app.text(0, 80, line, size=12, color=cp0.MID, align="center", width=W)
    if not have:
        app.text(0, 112, WHY_NOT_HRF[0], size=13, color=cp0.MID, align="center", width=W)
        app.text(0, 130, "plug in a HackRF One to record", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("t freq · r rate · s secs · ? help · esc")
        return
    free = free_bytes()
    if rec.recording() and st:
        w.meter(app, 30, 112, W - 110, min(1.0, st["elapsed"] / max(0.1, st["seconds"])),
                label="recording", value=human_bytes(st["bytes"]))
        app.hint("enter stop · ? help")
        return
    if rec.saved:
        app.text(0, 108, "saved " + rec.saved, size=13, color=cp0.GOOD, align="center", width=W)
        app.text(0, 126, "~/captures · replay sends it back out", size=11, color=cp0.DIM,
                 align="center", width=W)
    elif rec.cap is not None and rec.cap.error:
        app.text(0, 112, "failed: " + rec.cap.error[:34], size=12, color=cp0.MID,
                 align="center", width=W)
    elif free is not None and sz > free * 0.5:
        app.text(0, 112, "too big: only %s free" % human_bytes(free), size=13,
                 color=cp0.MID, align="center", width=W)
    else:
        app.text(0, 112, "enter records", size=13, color=cp0.DIM, align="center", width=W)
    app.hint("enter rec · t freq · r rate · s secs · v")


# ---------------------------------------------------------------- hackrf: replay
class Replayer:
    """replay mode: the capture list, TX settings, and the hackrf.Transmit in
    flight, if any."""

    def __init__(self):
        self.caps = []
        self.sel = 0
        self.gain_i = 2                  # 20 dB
        self.amp = False
        self.loop = False
        self.tx = None
        self.tx_cap = None

    @property
    def gain(self):
        return TX_GAINS[self.gain_i]

    def refresh(self):
        self.caps = hackrf.captures()
        self.sel = min(self.sel, max(0, len(self.caps) - 1))

    def on_air(self):
        return self.tx is not None and not self.tx.done

    def start(self, cap, center_hz):
        self.tx_cap = dict(cap, center_hz=center_hz)
        self.tx = hackrf.Transmit(cap["path"], center_hz,
                                  rate_hz=cap.get("rate_hz") or hackrf.RATE_DEFAULT,
                                  tx_gain=self.gain, amp=self.amp, repeat=self.loop)
        self.tx.start()

    def stop(self):
        if self.tx is not None:
            self.tx.stop()


def cap_row(c):
    f = "%.3f MHz" % (c["center_hz"] / 1e6) if c.get("center_hz") else "? MHz"
    secs = c["bytes"] / 2.0 / c["rate_hz"] if c.get("rate_hz") else None
    return (c["name"][-15:], f + (" · %.1fs" % secs if secs is not None else ""))


def draw_replay(app, rp, have=True):
    settings = "tx %d dB%s%s" % (rp.gain, " · amp" if rp.amp else "", " · loop" if rp.loop else "")
    if rp.on_air():
        st = rp.tx.poll()
        app.title("spectrum · replay", right="ON AIR")
        app.text(0, 40, "TRANSMITTING", size=26, bold=True, align="center", width=W)
        c = rp.tx_cap
        app.text(0, 80, "%.3f MHz · %s" % (c["center_hz"] / 1e6, settings), size=13,
                 color=cp0.MID, align="center", width=W)
        dur = rp.tx.duration()
        if dur and not rp.loop:
            w.meter(app, 30, 112, W - 110, min(1.0, st["elapsed"] / dur),
                    label=c["name"][:24], value="%.1fs" % st["elapsed"])
        else:
            app.text(0, 112, "%s · %.1fs" % (c["name"][:24], st["elapsed"]), size=12,
                     color=cp0.DIM, align="center", width=W)
        app.hint("any key stops transmitting")
        return
    app.title("spectrum · replay", right=settings)
    if not have:
        app.text(0, 74, WHY_NOT_HRF[0], size=15, color=cp0.MID, align="center", width=W)
        app.text(0, 98, "plug in a HackRF One to transmit", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("g gain · a amp · l loop · ? help · esc")
        return
    if not rp.caps:
        app.text(0, 74, "no captures yet", size=15, color=cp0.MID, align="center", width=W)
        app.text(0, 98, "record makes one (~/captures/*.cs8)", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("g gain · a amp · l loop · ? help · esc")
        return
    app.list([cap_row(c) for c in rp.caps], rp.sel)
    app.hint("enter tx · g gain · a amp · l loop · d del")


# ---------------------------------------------------------------- fm radio
FMPlayer = rtlsdr.Player

# Small choices that should survive a restart (not secrets, not server addresses).
STATE_PATH = os.path.expanduser("~/.config/cp0/sdr.json")


# FAKE (preview/selftest) keeps settings in memory: a preview never edits the
# real ~/.config/cp0/sdr.json.
_FAKE_STATE = {}


def load_state():
    if FAKE:
        return json.loads(json.dumps(_FAKE_STATE))
    try:
        with open(STATE_PATH) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(changes):
    """Merge changes into the settings file, atomically (temp file + rename),
    so an interrupted write can't wipe every saved preference. Returns True
    when it reached disk."""
    d = load_state()
    d.update(changes)
    if FAKE:
        _FAKE_STATE.clear()
        _FAKE_STATE.update(json.loads(json.dumps(d)))
        return True
    tmp = STATE_PATH + ".tmp"
    try:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        with open(tmp, "w") as f:
            json.dump(d, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, STATE_PATH)
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


RT_PAGE_S = 4.0                 # seconds each screenful of a long radio text stays up


def fm_rds_view(app, fm):
    """(station name, radio text cut into screen-wide lines, which line now).
    A text too long for one line is shown a line at a time, changing every
    RT_PAGE_S (the screen repaints once a second anyway; a smooth scroll would
    mean repainting constantly, which costs a lot of CPU here)."""
    rds = fm.rds
    lines = app.wrap(rds.get("rt") or "", W - 16, 12) if rds.get("rt") else []
    page = int(time.time() / RT_PAGE_S) % len(lines) if len(lines) > 1 else 0
    return (rds.get("ps") or "")[:8], lines, page


def draw_fm(app, fm, have=True, wx=None, sc=None):
    if wx is not None and wx.pending is not None:
        draw_alert(app, wx.pending)
        return
    if sc is not None and fm.band.get("scan"):
        draw_scan(app, fm, sc, have)
        return
    on_air = "on air"
    if fm.rds_note():                        # station names unavailable: "no redsea"
        on_air += " · " + fm.rds_note()
    app.title("spectrum · radio", right=on_air if fm.playing else "idle")
    app.text(0, 36, fm.label(), size=44, bold=True, align="center", width=W)
    b = fm.band
    sub = "%s · %s" % (b["unit"], b["label"])
    if b["key"] == "fm":
        sub += " · us channels" if fm.fm_odd else " · all channels"
        if not rtlsdr.RDS:
            sub = "MHz · fm · %s · names off" % ("us channels" if fm.fm_odd else "all channels")
    if b["key"] == "wx" and wx is not None:
        sub += " · " + (wx.note() if fm.playing else "alerts when playing")
    if b["key"] == "free":
        sub = "MHz · %s · step %g" % ({"fm": "narrow fm", "wbfm": "wide fm"}.get(b["mode"], b["mode"]),
                                      b["fine"])
    if fm.note and not fm.playing:           # an HF band on a dongle that can't hear HF
        sub = "this dongle can't hear hf · b band"
    # RDS, when the station sends it: its name beside the frequency, and its
    # radio text (song, show) in place of the band line. Nothing otherwise.
    ps, rt_lines, page = fm_rds_view(app, fm)
    if ps:
        px = W // 2 + app.text_width(fm.label(), 44, bold=True) // 2 + 10
        size = 14 if px + app.text_width(ps, 14, bold=True) <= W - 4 else 11
        app.text(min(px, W - 4 - app.text_width(ps, size, bold=True)), 50, ps, size=size, bold=True)
    if rt_lines:
        app.text(0, 90, rt_lines[page], size=12, color=cp0.WHITE, align="center", width=W)
    else:
        app.text(0, 90, sub, size=12, color=cp0.MID, align="center", width=W)
    if not have:
        app.text(0, 118, WHY_NOT[0], size=13, color=cp0.MID, align="center", width=W)
        app.text(0, 136, "plug in the dongle to tune and listen", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("arrows tune · b band · ? help · esc back")
        return
    bx, by, bw = 40, 122, W - 80
    if b["key"] == "wx":
        hint = "u/d station · enter · a alerts · g list" if fm.found else \
            "arrows tune · enter play · a alerts · b"
    elif fm.found:
        hint = "l/r tune · u/d station · g list · enter"
    elif b["key"] == "free":
        hint = "arrows · enter · m mode · s step · space"
    else:
        hint = "arrows tune · enter play · space scan · b"
    if fm.scanning:
        app.text(0, 118, "scanning the band...", size=13, color=cp0.MID, align="center", width=W)
    elif fm.band_map:
        draw_band_map(app, fm, 10, 106, W - 20, 36)
    else:
        # No scan yet: the single-channel meter. The dongle can't measure while
        # it demodulates audio, so on air it shows the last idle reading.
        sig = fm.signal
        if fm.playing and sig is None:
            app.text(0, 120, "on air", size=13, color=cp0.GOOD, align="center", width=W)
            app.text(0, 138, "space scans the band", size=11, color=cp0.DIM,
                     align="center", width=W)
        elif sig is None:
            w.meter(app, bx, by, bw, 0.0, label="signal", value="…")   # measuring
        else:
            w.meter(app, bx, by, bw, sig, label="signal (on air)" if fm.playing else "signal",
                    value="%d%%" % int(sig * 100))
    app.hint(hint)


def draw_scan(app, fm, sc, have=True):
    """radio on a scanner band (sdr/scanner.py): the channel it is on (or the
    dial), what that channel is, the band map of the channels it found."""
    b = fm.band
    on = sc.scanning()
    f = sc.freq if on and sc.cur is not None else fm.freq
    live = on and sc.state == "stopped"
    right = {"finding": "finding %ds" % sc.find_left(), "stopped": "hold" if sc.held else "on air",
             "scanning": "scanning"}.get(sc.state, "on air" if fm.playing else "idle")
    app.title("spectrum · radio", right=right)
    app.text(0, 36, b["fmt"] % (f * b["scale"]), size=44, bold=True, align="center", width=W,
             color=cp0.WHITE if live or not on else cp0.DIM)
    ch = sc.cur if on else sc.channel(f)
    bits = [x for x in (sc.label(f), scanner.kind_text(ch)) if x]
    if sc.skipped(f):
        bits.append("skipped")
    if sc.state == "error":
        line, col = sc.error, cp0.MID
    elif on and sc.state == "scanning":
        n = sum(1 for c in sc.channels() if not c.get("const") and not sc.skipped(c["f"]))
        line, col = "scanning %d channel%s" % (n, "" if n == 1 else "s"), cp0.MID
    elif live:
        line, col = " · ".join(bits) or "listening...", cp0.WHITE
    else:
        line, col = " · ".join(bits) or "%s · %s" % (b["unit"], b["label"]), cp0.MID
    app.text(0, 90, line, size=12, color=col, align="center", width=W)
    if not have:
        app.text(0, 118, WHY_NOT[0], size=13, color=cp0.MID, align="center", width=W)
        app.text(0, 136, "plug in the dongle to tune and listen", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("arrows tune · b band · ? help · esc back")
        return
    if sc.band is b and sc.band_map is not None:
        view = type("View", (), dict(band=b, band_map=sc.band_map, found=sc.found,
                                     spurs=sc.spurs, freq=f))
        draw_band_map(app, view, 10, 106, W - 20, 36)
    else:
        app.text(0, 120, "finding channels..." if sc.state == "finding" else
                 "space finds the channels", size=13, color=cp0.MID, align="center", width=W)
    if on:
        hint = ("enter go on · u/d next · d skip · n name" if sc.held else
                "enter hold · d skip · n name · s stop")
    elif sc.state == "finding":
        hint = "s scan now · enter listen · b band"
    elif sc.found:
        hint = "s scan · enter listen · u/d · g list"
    else:
        hint = "space find · s scan · enter · b band"
    app.hint(hint)


ALERT_COLORS = {"test": cp0.WHITE, "warning": cp0.BAD, "notice": cp0.WARN}


def draw_alert(app, a):
    """A NOAA weather alert just decoded (same.py): the event big, where, until when."""
    app.title("spectrum · weather alert", right="sample" if a["sample"] else a["who"])
    ev = a["event"]
    size = next(s for s in (24, 20, 16, 13) if app.text_width(ev, s, bold=True) <= W - 16 or s == 13)
    app.text(0, 34, ev, size=size, bold=True, color=ALERT_COLORS[same.severity(a)],
             align="center", width=W)
    y = 70
    for ln in app.wrap(", ".join(a["areas"]), W - 24, 13)[:2]:
        app.text(0, y, ln, size=13, align="center", width=W)
        y += 18
    when = ("until " if a["until"] > time.time() else "ended ") + same.clock(a["until"])
    app.text(0, 112, "%s · from %s" % (when, a["sender"]), size=12, color=cp0.MID,
             align="center", width=W)
    app.hint("enter ok · a all alerts · ? help")


def alerts_list(app, wx):
    """a: the last few weather alerts, newest first; enter opens one."""
    if not wx.history:
        app.message("no alerts heard yet.\n\nwhile the noaa weather band plays, "
                    "alert headers are decoded and shown here. the weekly test is "
                    "wednesdays, around noon.", title="weather alerts")
        return
    while True:
        hist = wx.history
        rows = ["%s %s" % (time.strftime("%a %H:%M", time.localtime(a["received"])), a["event"])
                for a in hist]
        c = app.menu(rows, title="weather alerts")
        if c is None:
            return
        app.message("\n".join(same.describe(hist[c]) + ["", hist[c]["raw"]]), title=hist[c]["code"])


def draw_band_map(app, fm, x, y, wd, h):
    """The last scan as a strip across the band. Every pixel column is a bar
    (the strongest bin in it): dim for noise and weak signals, bright where a
    found station sits, so the bright bars ARE the stations up/down hops
    between. A pointer above the strip marks the dial. Bars and pointer use
    the same frequency->pixel mapping (bin i is centred on lo + i*step)."""
    lo, step, dbs = fm.band_map
    n = len(dbs)
    span = step * n

    def px_of(mhz):
        return x + max(0, min(wd - 1, int(round((mhz - lo) / span * wd))))

    floor = sorted(dbs)[n // 2]
    top = max(max(dbs), floor + 15.0)
    bar_h = h - 16
    base = y + 4 + bar_h
    station_px = {px_of(f) for f, _db in fm.found}
    for col in range(wd):
        a = int(col * n / wd)
        z = max(a + 1, int((col + 1) * n / wd))
        frac = max(0.0, min(1.0, (max(dbs[a:z]) - floor) / (top - floor)))
        hit = any((x + col + d) in station_px for d in (-1, 0, 1))
        if frac > 0.05 or hit:
            app.line(x + col, base, x + col, base - max(2 if hit else 1, int(frac * bar_h)),
                     color=cp0.WHITE if hit else cp0.DIM)
    app.line(x, base + 1, x + wd - 1, base + 1, color=cp0.DIM)
    if lo <= fm.freq <= lo + span:
        cx = px_of(fm.freq)
        for d in range(4):                       # a small downward pointer
            app.line(cx - d, y - d, cx + d, y - d, color=cp0.GOOD)
    scale = fm.band["scale"]
    app.text(x, base + 4, fm.band["fmt"] % (lo * scale), size=10, color=cp0.DIM)
    app.text(x, base + 4, fm.band["fmt"] % ((lo + span) * scale), size=10, color=cp0.DIM,
             align="right", width=wd)
    k = len(fm.found)
    label = "%d station%s" % (k, "" if k == 1 else "s") if k else "nothing stands out"
    if getattr(fm, "spurs", None):
        label = ("%d signal%s" % (k, "" if k == 1 else "s") if k else "no signals") \
            + " · %d noise" % len(fm.spurs)
    app.text(x, base + 4, label,
             size=10, color=cp0.MID, align="center", width=wd)


# ---------------------------------------------------------------- 433 sensors
class SensorReader(rtlsdr.Sensors):
    """rtlsdr.Sensors plus the two-column rows this app lists."""

    sorted_devs = rtlsdr.Sensors.devices

    def rows(self):
        out = []
        for d in self.devices():
            label = d["name"][:18]
            if d["id"]:
                label += " " + d["id"][:8]
            out.append((label, d["reading"]))
        return out


def draw_433(app, sr, sel, have=True):
    rows = sr.rows()
    app.title("spectrum · 433", right="%d dev" % len(rows))
    if not rows:
        if not have:
            app.text(0, 74, WHY_NOT[0], size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 98, "plug in the dongle to decode ISM sensors", size=11,
                     color=cp0.DIM, align="center", width=W)
            app.hint("? help · esc back")
            return
        app.text(0, 84, "listening on 433.92 MHz...", size=13, color=cp0.MID,
                 align="center", width=W)
        app.hint("? help · esc back")
        return
    app.list(rows, min(sel, len(rows) - 1))
    app.hint("enter detail · v raw · ? help · esc")


# ---------------------------------------------------------------- planes
# One dongle cannot hear 1090, 978 and 136.9 MHz at once, so planes takes
# turns: (band, seconds). Every switch closes one tool and opens another and
# pays rtlsdr's close grace + settle; quick close/open cycles have wedged the
# dongle off USB, so no slot is shorter than 30 s. Measured on the device
# (2026-12-22, indoor dipole): 1090 fills the list in well under a minute;
# VDL2 is sparse (3 messages in 4 min, the first after 2 min) and dumpvdl2
# needs ~80% of a core for the 5 channels, so it gets the longest turn; 978
# gave nothing here in 4+ min (no ground station in reach, little night GA
# traffic) but FIS-B repeats every few seconds where there is one, so 30 s
# is enough to catch it.
SLOTS = (("1090", 45), ("vdl2", 90), ("978", 30))
PINS = [("take turns: 1090 · vdl2 · 978", None), ("1090 only · ads-b", "1090"),
        ("vdl2 only · messages", "vdl2"), ("978 only · uat", "978"),
        ("acars only · 130 MHz", "acars")]
PLANE_MSGS = 40                 # messages kept per aircraft


class PlaneReader(rtlsdr.Planes):
    """rtlsdr.Planes (1090 / 978 MHz aircraft) plus acars.Datalink (VDL2 /
    ACARS messages), time-sharing the one dongle by SLOTS, and the join. A
    message goes to the aircraft whose ICAO address it carries (VDL2 does),
    else to the one an earlier message tied its registration or flight to,
    else to the aircraft whose ADS-B callsign equals its flight or
    registration; otherwise it gets a row of its own."""

    sorted_planes = rtlsdr.Planes.aircraft
    pin = [None]                    # b: one band only; remembered while the app runs

    def __init__(self):
        super().__init__(near=(WH.FAKE_FIX["lat"], WH.FAKE_FIX["lon"]))
        self.link = acars.Datalink()
        self.link.on_msg = self._on_msg
        self.where = WH.Where()
        self.on = None              # listening now: "1090" / "978" / "vdl2" / "acars"
        self.slot_end = 0.0
        self.skip = set()           # bands whose decoder is not installed
        self.by_plane = {}          # plane key -> [message, newest first]
        self.ids = {}               # registration / flight -> plane key
        self._gate = threading.Lock()
        self._switch = None
        self._closed = False

    # ---- time-sharing
    def start(self):
        self._closed = False
        self.where.start()
        if rtlsdr.FAKE:             # every band's sample at once for the preview
            self.band = 978
            rtlsdr.Planes.start(self)
            self.link.start("vdl2")
        self._go(self.pin[0] or SLOTS[0][0])

    def stop(self):
        self._closed = True
        with self._gate:
            rtlsdr.Planes.stop(self)
            self.link.stop()
        self.where.stop()

    def _go(self, band):
        """Close whatever listens, open `band`. Blocks for the close grace, so
        tick() runs it on a thread."""
        with self._gate:
            rtlsdr.Planes.stop(self)
            self.link.stop()
            if self._closed:
                return
            self.on = band
            secs = dict(SLOTS).get(band, 60)
            self.slot_end = time.time() + secs
            if band in ("1090", "978"):
                self.band = int(band)
                rtlsdr.Planes.start(self)
                gone = bool(self.missing)
            else:
                self.link.start(band)
                gone = self.link.error == "missing"
            if gone:
                self.skip.add(band)
                self.slot_end = time.time()      # nothing opened: move straight on

    def tick(self):
        """Call every frame: moves to the pinned band, or to the next one when
        the slot is over. The switch itself runs on a thread."""
        if self._closed or (self._switch is not None and self._switch.is_alive()):
            return
        pin = self.pin[0]
        if pin:
            nxt = pin if self.on != pin else None
        elif time.time() < self.slot_end:
            return
        else:
            order = [b for b, _s in SLOTS]
            i = order.index(self.on) if self.on in order else -1
            nxt = next((order[(i + k) % len(order)] for k in range(1, len(order) + 1)
                        if order[(i + k) % len(order)] not in self.skip), None)
            if nxt is None or nxt == self.on:     # nothing else to hear: stay
                self.slot_end = time.time() + 60
                return
        if nxt:
            self._switch = threading.Thread(target=self._go, args=(nxt,), daemon=True)
            self._switch.start()

    def set_pin(self, band):
        """One band only (None = take turns again); tick() does the switch."""
        self.pin[0] = band
        self.slot_end = 0.0

    def why(self):
        """Why the band that should be listening is not, or None."""
        if self.on in ("1090", "978"):
            if self.missing:
                return "%s is not installed" % self.missing
            return self.error
        err = self.link.poll()
        if err == "missing":
            return "%s is not installed" % acars.TOOLS.get(self.on, "the decoder")
        return err

    # ---- messages -> aircraft
    def _on_msg(self, m):
        tail, flight = m["tail"], m["flight"]
        with self.lock:
            key = m["icao"].lower() or self.ids.get(tail) or self.ids.get(flight)
            if not key:
                key = next((k for k, p in self.planes.items()
                            if p.get("call") and p["call"] in (flight, tail.replace("-", ""))), None)
            key = key or "?" + (tail or flight)
            for ident in (tail, flight):
                if ident:
                    self.ids[ident] = key
            lst = self.by_plane.setdefault(key, [])
            lst.insert(0, m)
            del lst[PLANE_MSGS:]

    def sky(self):
        """Aircraft rows: everything heard on 1090/978, each with its messages,
        plus aircraft only heard on datalink. Those with messages first."""
        fix = self.where.fix()
        listed = {p["icao"]: p for p in self.aircraft()}
        with self.lock:
            msgs = {k: list(v) for k, v in self.by_plane.items()}
            for k in msgs:
                if k not in listed:
                    base = self.planes.get(k)
                    listed[k] = dict(base) if base else {
                        "icao": "" if k.startswith("?") else k, "call": None, "count": 0,
                        "alt_ft": None, "lat": None, "lon": None, "pos_at": None,
                        "src": msgs[k][0]["src"], "last": msgs[k][0]["t"]}
        out = []
        for k, p in listed.items():
            p["msgs"] = msgs.get(k, [])
            p["flight"] = next((m["flight"] for m in p["msgs"] if m["flight"]), "")
            p["tail"] = next((m["tail"] for m in p["msgs"] if m["tail"]), "")
            p["km"] = (WH.distance_km(fix["lat"], fix["lon"], p["lat"], p["lon"])
                       if fix and p.get("lat") is not None else None)
            p["away"] = WH.away(fix, p.get("lat"), p.get("lon"))
            out.append(p)
        out.sort(key=lambda p: (not p["msgs"], -p["count"], -len(p["msgs"])))
        return out

    def rows(self):
        out = []
        for p in self.sky():
            right = []
            if p.get("src") == "978":
                right.append("978")
            if p.get("alt_ft") is not None:
                right.append("%d ft" % p["alt_ft"])
            if p["km"] is not None:
                right.append("%d km" % round(p["km"]))
            if p["msgs"]:
                right.append("%d msg" % len(p["msgs"]))
            elif p.get("alt_ft") is None:
                right.append("%d frames" % p["count"])
            out.append((plane_name(p), " · ".join(right)))
        return out


def plane_name(p):
    return (p.get("call") or p.get("flight") or p.get("tail")
            or p["icao"].lstrip("~").upper() or "no aircraft id")


def draw_planes(app, pr, sel, have=True):
    rows = pr.rows() if pr else []
    pin = PlaneReader.pin[0]
    on = pin or (pr.on if pr else None) or SLOTS[0][0]
    app.title("spectrum · planes", right=("%s only · %d ac" if pin else "listening %s · %d ac")
              % (on, len(rows)))
    hint = "enter open · b bands · ? help · esc"
    if not rows:
        if not have:
            app.text(0, 74, WHY_NOT[0], size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 98, "plug in the dongle to hear aircraft", size=11,
                     color=cp0.DIM, align="center", width=W)
            app.hint("? help · esc back")
            return
        why = pr.why()
        why = {"busy": "the dongle is busy", "absent": "the dongle is gone",
               "permission": "can't open the dongle", "stopped": "the decoder stopped",
               "driver": "wrong dongle driver loaded"}.get(why, why)
        app.text(0, 66, why or "listening for aircraft...", size=15 if why else 13,
                 color=cp0.MID, align="center", width=W)
        app.text(0, 92, "one band at a time: 1090 · vdl2 · 978" if not pin else
                 "b takes turns between the bands again", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("b bands · ? help · esc back")
        return
    app.list(rows, min(sel, len(rows) - 1))
    app.hint(hint)


# ---------------------------------------------------------------- detail drill-in
def sensor_detail(app, d):
    """A decoded 433 device, opened: its full latest reading + how often heard."""
    lines = [d["name"]]
    if d["id"]:
        lines.append("id %s" % d["id"])
    lines += ["", "latest reading:",
              "  %s" % (d["reading"] or "(no fields decoded)"),
              "messages heard: %d" % d["count"], "",
              "An ISM device on 433.92 MHz, broadcasting in the clear. The app only "
              "listens; nothing is sent back to it."]
    app.message("\n".join(lines), title=d["name"][:22])


def plane_detail(app, p):
    """One aircraft, opened: who it is, where, then its messages newest first."""
    ids = [x for x in (p.get("call"), p.get("flight"), p.get("tail")) if x]
    head = [" · ".join(dict.fromkeys(ids)) or "(no callsign yet)"]
    bits = []
    if p["icao"]:
        bits.append(("ICAO %s" if not p["icao"].startswith("~") else "address %s")
                    % p["icao"].lstrip("~").upper())
    if p.get("alt_ft") is not None:
        bits.append("%d ft" % p["alt_ft"])
    if p.get("away"):
        bits.append(p["away"])
    if p.get("squawk"):
        bits.append("squawk " + p["squawk"])
    if bits:
        head.append(" · ".join(bits))
    if p["count"]:
        head.append("%d frames on %s MHz%s" % (
            p["count"], "978" if p.get("src") == "978" else "1090",
            " (relayed by a ground station)" if "TIS-B" in p.get("via", "") else ""))
    out = "\n".join(head)
    if not p["msgs"]:
        out += "\n\nno messages from it yet."
    for m in p["msgs"]:
        gloss = acars.LABELS.get(m["label"])
        way = {True: "from it", False: "to it"}.get(m["down"])
        out += "\n\n%s %s · %s%s%s\n%s" % (
            time.strftime("%H:%M:%S", time.localtime(m["t"])), m["src"], m["label"],
            " (%s)" % gloss if gloss else "", " · " + way if way else "",
            m["text"] or "(no text)")
    app.message(out, title=plane_name(p)[:22])


# ---------------------------------------------------------------- home
_home_top = [0]


def draw_home(app, rows, sel, status, hrf_status=""):
    """The grouped mode list: a small dim group name above each group's rows."""
    if hrf_status and not hrf_status.startswith("no hackrf"):
        status = status + " · " + hrf_status.split(" fw ")[0]
    app.title("spectrum", right=status)
    lines, prev = [], None                     # (kind, height, payload)
    for i, (g, name, desc) in enumerate(rows):
        if g != prev:
            lines.append(("group", 12, g))
            prev = g
        lines.append(("row", 19, (i, name, desc)))
    y0, y1 = 27, cp0.H - 20
    tops, y = [], 0
    for kind, h, _ in lines:
        tops.append(y)
        y += h
    at = next(j for j, ln in enumerate(lines) if ln[0] == "row" and ln[2][0] == sel)
    want_lo = tops[at - 1] if at and lines[at - 1][0] == "group" else tops[at]
    top = min(_home_top[0], want_lo)                       # scroll up to show its group
    top = max(top, tops[at] + 19 - (y1 - y0))              # scroll down to show the row
    top = _home_top[0] = max(0, min(top, max(0, y - (y1 - y0))))
    for (kind, h, p), t in zip(lines, tops):
        yy = y0 + t - top
        if yy < y0 - 1 or yy + h > y1 + 1:
            continue
        if kind == "group":
            app.text(10, yy, p, size=10, color=cp0.DIM)
            continue
        i, name, desc = p
        on = i == sel
        if on:
            app.rect(4, yy, cp0.W - 8, h - 1, fill=cp0.WHITE)
        app.text(10, yy + 1, name, size=15, color=cp0.BLACK if on else cp0.WHITE)
        app.text(10, yy + 2, desc, size=13, color=cp0.BLACK if on else cp0.MID,
                 align="right", width=cp0.W - 20)
    app.hint("enter open · ? help · esc quit")


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("spectrum", fps=15)
    mode = "home"
    home_sel = 0
    band_i = 0
    sel433 = selpl = 0

    spec = None
    fm = FMPlayer()
    wx = same.Alerts(fake=FAKE)           # noaa weather alerts, decoded from the radio's audio
    fm.tap = wx.feed
    sc = scanner.Scanner(load=load_state, save=save_state, speaker=True)   # scan bands
    st0 = load_state()                    # one snapshot for startup
    if "rds" in st0:
        rtlsdr.RDS = bool(st0["rds"])
    if "fm_odd" in st0:
        fm.fm_odd = bool(st0["fm_odd"])
    sr = None
    pr = None
    wide = None                           # WideReader while in wide scan
    wide_i = 6                            # 2.4 wifi/bt: the first thing past the dongle
    rec = Recorder()
    rp = Replayer()
    extra = None                          # the open mode from EXTRA, if any
    # CP0_SDR_OPEN=<mode>[:<arg>] opens straight into a mode (e.g. satellites:arm).
    mode, _, open_arg = os.environ.get("CP0_SDR_OPEN", "").partition(":")
    mode = mode if mode in EXTRA else "home"

    dongle_job = app.background(detect_dongle)
    hrf_job = app.background(detect_hackrf)
    hrf_status = "..."
    have_hrf = False
    hrf_plugged, hrf_seen_at = hackrf.present(), time.time() + 2.0
    status = "..."
    have = False                          # dongle is ours to use (false until detect says so:
                                          # nothing may open it while rtl_test has it)
    measure_due = None                    # when to take the next FM signal snapshot
    measure_job = None                    # in-flight background measure (keeps UI responsive)
    fm_drawn, fm_drawn_at = None, 0.0     # last FM screen state painted, and when
    retune_due = None                     # when to restart FM audio after tuning on air
    scan_job = None                       # in-flight band scan (worker thread)

    def leave():
        nonlocal spec, sr, pr, wide
        rp.stop()                         # never leave a transmitter running
        rec.stop()
        if wide:
            wide.stop()
            wide = None
        nonlocal extra
        if spec:
            spec.stop()
            spec = None
        fm.stop()
        if sr:
            sr.stop()
            sr = None
        if pr:
            pr.stop()
            pr = None
        if extra:
            extra.stop()
            extra = None
        sc.stop()

    def scan_key(k):
        """Keys on a scanner band (radio, band with "scan"). True if handled
        here; False lets the radio's own keys run (after stopping the scanner
        where it would be in the way)."""
        n = k.name
        target = sc.cur["f"] if sc.scanning() and sc.cur is not None else fm.freq
        if n == "s":
            if sc.scanning():
                if sc.cur is not None:
                    fm.freq = sc.cur["f"]
                sc.stop()
            elif have:
                fm.stop()
                sc.scan(fm.band)
            return True
        if n == "d":
            sc.skip(target)
            return True
        if n == "n":
            txt = app.input("name for " + fm.band["fmt"] % target, default=sc.label(target))
            if txt is not None:
                sc.name(target, txt.strip())
            return True
        if n == "g":
            cs = sc.channels()
            if not cs:
                app.message("no channels yet.\nspace listens across the band.", title="channels")
                return True
            rows = ["%s  %s" % (fm.band["fmt"] % c["f"],
                                " · ".join(x for x in (sc.label(c["f"])[:12], scanner.list_text(c),
                                                       "skip" if sc.skipped(c["f"]) else "",
                                                       "%d×" % c["calls"] if c["calls"] else "")
                                           if x))
                    for c in cs]
            c = app.menu(rows, title="busiest first")
            if c is not None:
                if sc.scanning():
                    sc.goto(cs[c]["f"])
                else:
                    fm.freq, fm.signal = cs[c]["f"], None
            return True
        if sc.scanning():
            if n == "enter":
                sc.hold()
            elif n in FM_KEYS and FM_KEYS[n][0] == "coarse":
                fs = sorted(c["f"] for c in sc.channels()
                            if not c.get("const") and not sc.skipped(c["f"]))
                if fs:
                    nxt = [x for x in fs if x > target + 1e-6] if FM_KEYS[n][1] > 0 else \
                        [x for x in fs if x < target - 1e-6][::-1]
                    sc.goto(nxt[0] if nxt else (fs[0] if FM_KEYS[n][1] > 0 else fs[-1]))
            elif n in ("b", "tab", "t", "p", "esc", "del"):
                if sc.cur is not None:
                    fm.freq = sc.cur["f"]
                sc.stop()
                return False
            return True                       # fine tuning etc. wait until the scan stops
        if n in ("space", " "):
            if have:
                fm.stop()
                sc.find(fm.band)
            return True
        if n in ("enter", "b", "tab", "t", "p") and sc.active():
            sc.stop()                         # still looking: stop, then do what was asked
        return False

    def enter(m):
        nonlocal spec, sr, pr, sel433, selpl, measure_due, dongle_job, scan_job, wide, hrf_job
        if m in HACKRF_MODES:
            if m == "replay":
                rp.refresh()              # the list shows even without a HackRF
            if not have_hrf:
                if hrf_job is None:
                    WHY_NOT_HRF[0] = "checking the hackrf..."
                    hrf_job = app.background(detect_hackrf)
                return
            if m == "wide scan":
                wide = WideReader(hackrf.WIDE_BANDS[wide_i])
                wide.start()
            return
        nonlocal extra, open_arg
        if not have:                      # not ours (yet): look again, start nothing
            if dongle_job is None:
                WHY_NOT[0] = "checking the dongle..."
                dongle_job = app.background(detect_dongle)
            return
        if m == "spectrum":
            spec = SpectrumReader(BANDS[band_i])
            spec.start()
        elif m == "433 sensors":
            sr = SensorReader()
            sr.start()
            sel433 = 0
        elif m == "planes":
            pr = PlaneReader()
            pr.start()
            selpl = 0
        elif m in EXTRA:
            extra = EXTRA[m].Mode(app)
            extra.start()
            if open_arg and hasattr(extra, "launch"):
                extra.launch(open_arg)
            open_arg = ""
        elif m == "radio" and fm.band.get("scan"):
            if not sc.active() and (sc.band is not fm.band or sc.band_map is None):
                sc.find(fm.band)                      # finds the channels (scanner.py)
        elif m == "radio":
            if fm.band_map is None and scan_job is None and measure_job is None:
                scan_job = app.background(fm.scan)    # show the band map up front
            else:
                measure_due = time.time() + 0.1

    try:
        while app.running:
            if dongle_job is not None and dongle_job["done"]:
                ok, label = dongle_job.get("result") or (False, "no dongle")
                status = label
                have = ok
                dongle_job = None
                WHY_NOT[0] = ("dongle " + label) if label.startswith("busy") else "no RTL-SDR dongle"
                if ok and mode != "home" and mode not in HACKRF_MODES:
                    enter(mode)               # a mode was opened while we were checking

            if hrf_job is not None and hrf_job["done"]:
                ok, label = hrf_job.get("result") or (False, "no hackrf")
                hrf_status, have_hrf, hrf_job = label, ok, None
                WHY_NOT_HRF[0] = ("hackrf " + label) if label.startswith("busy") else label
                if ok and mode in HACKRF_MODES:
                    enter(mode)

            if rp.on_air() and rp.loop and rp.tx.poll()["elapsed"] > LOOP_MAX_S:
                rp.stop()
            # FM signal snapshot runs on a worker thread (rtl_power is a separate
            # process -> its own core), debounced, one at a time. Tuning never waits.
            if measure_job is not None and measure_job["done"]:
                measure_job = None
            if (measure_due is not None and time.time() >= measure_due
                    and measure_job is None and scan_job is None and mode == "radio" and have
                    and not fm.band.get("scan") and not sc.active()):
                measure_due = None
                measure_job = app.background(fm.measure)

            if scan_job is not None and scan_job["done"]:
                scan_job = None
            if retune_due is not None and scan_job is not None:
                retune_due = time.time() + 0.2    # wait: the scan has the dongle
            if retune_due is not None and time.time() >= retune_due:
                retune_due = None
                if mode == "radio":
                    fm.retune()

            app.esc_quits = (mode == "home")
            if mode == "planes" and pr:
                pr.tick()                     # the dongle takes turns between the bands

            for k in app.keys(0.08):
                # On air, every key drops the carrier first, before help or anything
                # else that could open an overlay over a live transmitter.
                if mode == "replay" and rp.on_air():
                    rp.stop()
                    continue
                # ? (help) and v (raw output) work in every mode; both open a
                # scrollable overlay and return to the same screen.
                if k.name in ("?", "help"):
                    ks = radio_keys(fm.band) if mode == "radio" else KEYS.get(mode)
                    if ks and mode in RAW:
                        ks = ks + [("v", "show the raw command")]
                    app.message(HELP.get(mode, ABOUT), keys=ks,
                                title="about sdr" if mode == "home" else "sdr · " + mode)
                    continue
                if k.name == "v" and mode in RAW:
                    app.message(RAW[mode], title="raw output")
                    continue

                if mode == "home":
                    rows = home_rows(hrf_plugged)
                    if k.name in ("down", "x", "j"):
                        home_sel = (home_sel + 1) % len(rows)
                    elif k.name in ("up", "f", "k"):
                        home_sel = (home_sel - 1) % len(rows)
                    elif k.name == "enter":
                        mode = rows[home_sel % len(rows)][1]
                        if mode == "radio":       # pick what to listen to first
                            c = rtlsdr.choose_band(app, fm.band_i)   # HF bands only if the dongle hears HF
                            if c is None:
                                mode = "home"
                                continue
                            fm.set_band(c)
                        enter(mode)

                elif mode == "spectrum":
                    if k.name in ("esc", "del"):
                        leave()
                        mode = "home"
                    elif k.name == "b":
                        choice = app.menu([b["label"] for b in BANDS], title="band", selected=band_i)
                        if choice is not None:
                            band_i = choice
                            if spec:
                                spec.stop()
                            spec = SpectrumReader(BANDS[band_i])
                            spec.start()

                elif mode == "radio":
                    if wx.pending is not None:    # an alert is up: it gets the keys
                        if k.name in ("enter", "esc", "del"):
                            wx.dismiss()
                        elif k.name == "a":
                            alerts_list(app, wx)
                        continue
                    if fm.band.get("scan") and scan_key(k):
                        continue
                    if k.name == "a":
                        alerts_list(app, wx)
                    elif k.name in ("esc", "del"):
                        leave()
                        mode = "home"
                    elif k.name in FM_KEYS or k.name in ("pageup", "pagedown"):
                        which, sign = FM_KEYS.get(k.name) or ("coarse", 1 if k.name == "pageup" else -1)
                        if which == "coarse" and fm.found and k.name in FM_KEYS:
                            fm.jump(sign)       # up/down: next/previous station found
                        else:
                            fm.tune(which, sign)
                        if fm.playing:          # audio follows once the keys go quiet
                            retune_due = time.time() + 0.5
                        else:
                            measure_due = time.time() + 0.3
                    elif k.name == "enter":
                        if fm.playing:
                            fm.stop()
                            measure_due = time.time() + 0.1
                        else:
                            if have:
                                fm.play()
                    elif k.name in ("space", " ") and have and scan_job is None:
                        measure_due = None            # the scan replaces the meter
                        scan_job = app.background(fm.scan)
                    elif k.name == "r" and fm.band["key"] == "fm":
                        # station names on/off: off is the older, lighter audio path
                        rtlsdr.RDS = not rtlsdr.RDS
                        save_state({"rds": rtlsdr.RDS})
                        if fm.playing:
                            retune_due = time.time() + 0.5
                    elif k.name == "e" and fm.band["key"] == "fm":
                        fm.fm_odd = not fm.fm_odd     # Americas raster <-> every tenth
                        save_state({"fm_odd": fm.fm_odd})
                        if have and scan_job is None:
                            measure_due = None
                            scan_job = app.background(fm.scan)
                    elif k.name == "g":
                        if not fm.found:
                            app.message("no stations yet.\nspace scans the band.", title="stations")
                            continue
                        b = fm.band
                        labels = ["%s  +%d dB" % (b["fmt"] % (f * b["scale"]), db) for f, db in fm.found]
                        c = app.menu(labels, title="strongest first")
                        if c is not None:
                            fm.freq = fm.found[c][0]
                            fm.signal = None
                            if fm.playing:
                                retune_due = time.time() + 0.5
                    elif k.name in ("m", "s") and fm.band["key"] == "free":
                        if k.name == "m":
                            fm.cycle_mode()
                        else:
                            fm.cycle_step()
                        if fm.playing:
                            retune_due = time.time() + 0.1
                        else:
                            measure_due = time.time() + 0.1
                    elif k.name in ("b", "tab"):
                        c = rtlsdr.choose_band(app, fm.band_i)
                        if c is not None and c != fm.band_i:
                            was = fm.playing
                            fm.stop()
                            fm.set_band(c)
                            measure_due = time.time() + 0.1
                            if was:
                                if have:
                                    fm.play()
                            elif have and fm.band.get("scan"):
                                sc.find(fm.band)      # a scanner band: find its channels
                    elif k.name == "p":
                        presets = fm_presets()
                        if not presets:
                            app.message("no presets yet. add your stations to\n"
                                        "~/.config/cp0/settings as\n"
                                        "SDR_FM_PRESETS=name=93.9,name=101.1\n\n"
                                        "t tunes to any frequency.",
                                        title="presets")
                            continue
                        labels = ["%s  %.1f" % (n, f) for n, f in presets]
                        c = app.menu(labels, title="presets")
                        if c is not None:
                            was = fm.playing
                            fm.stop()
                            fm.set_freq(presets[c][1])
                            measure_due = time.time() + 0.1
                            if was:
                                if have:
                                    fm.play()
                    elif k.name == "t":
                        txt = app.input("frequency in MHz", default="%g" % fm.freq)
                        if txt:
                            try:
                                want = float(txt)
                            except ValueError:
                                continue
                            was = fm.playing
                            fm.stop()
                            if not fm.set_freq(want):
                                app.message("%g MHz is outside every band here.\n"
                                            "b lists the bands." % want, title="tune")
                            measure_due = time.time() + 0.1
                            if was:
                                if have:
                                    fm.play()

                elif mode == "433 sensors":
                    if k.name in ("esc", "del"):
                        leave()
                        mode = "home"
                    elif k.name in ("down", "x", "j"):
                        sel433 += 1
                    elif k.name in ("up", "f", "k"):
                        sel433 = max(0, sel433 - 1)
                    elif k.name == "enter":
                        devs = sr.sorted_devs() if sr else []
                        if devs:
                            sensor_detail(app, devs[min(sel433, len(devs) - 1)])

                elif mode == "planes":
                    if k.name in ("esc", "del"):
                        leave()
                        mode = "home"
                    elif k.name in ("down", "x", "j"):
                        selpl += 1
                    elif k.name in ("up", "f", "k"):
                        selpl = max(0, selpl - 1)
                    elif k.name == "enter":
                        ps = pr.sky() if pr else []
                        if ps:
                            plane_detail(app, ps[min(selpl, len(ps) - 1)])
                    elif k.name in ("b", "tab"):
                        cur = [i for i, (_n, b) in enumerate(PINS) if b == PlaneReader.pin[0]]
                        c = app.menu([n for n, _b in PINS], title="bands", selected=cur[0] if cur else 0)
                        if c is not None:
                            if pr:
                                pr.set_pin(PINS[c][1])
                            else:
                                PlaneReader.pin[0] = PINS[c][1]

                elif mode == "wide scan":
                    if k.name in ("esc", "del"):
                        leave()
                        mode = "home"
                    elif k.name == "b":
                        c = app.menu([b["label"] for b in hackrf.WIDE_BANDS], title="band",
                                     selected=wide_i)
                        if c is not None:
                            wide_i = c
                            if wide:
                                wide.stop()
                                wide = WideReader(hackrf.WIDE_BANDS[wide_i])
                                wide.start()
                    elif k.name == "r" and wide and wide.peak:
                        rec.freq = round(wide.peak[0] / 1e6, 3)   # record what we just saw
                        rec.saved = None
                        leave()
                        mode = "record"

                elif mode == "record":
                    if rec.recording():
                        if k.name in ("enter", "esc", "del"):
                            rec.stop()        # keeps what it has so far
                        continue
                    if k.name in ("esc", "del"):
                        leave()
                        mode = "home"
                    elif k.name == "t":
                        txt = app.input("centre frequency in MHz", default="%g" % rec.freq)
                        try:
                            f = float(txt) if txt else None
                        except ValueError:
                            f = None
                        if f is not None:
                            if hackrf.F_MIN <= f * 1e6 <= hackrf.F_MAX:
                                rec.freq, rec.saved = f, None
                            else:
                                app.message("the HackRF reaches 1 to 6000 MHz.", title="record")
                    elif k.name == "r":
                        rec.rate_i = (rec.rate_i + 1) % len(REC_RATES)
                        rec.saved = None
                    elif k.name == "s":
                        rec.secs_i = (rec.secs_i + 1) % len(REC_SECS)
                        rec.saved = None
                    elif k.name == "enter" and have_hrf:
                        free = free_bytes()
                        if free is not None and rec.size() > free * 0.5:
                            app.message("%s won't fit: %s free.\nshorter (s) or a lower "
                                        "rate (r)." % (human_bytes(rec.size()), human_bytes(free)),
                                        title="record")
                        else:
                            rec.start()

                elif mode == "replay":
                    if k.name in ("esc", "del"):
                        leave()
                        mode = "home"
                    elif k.name in ("down", "x", "j") and rp.caps:
                        rp.sel = (rp.sel + 1) % len(rp.caps)
                    elif k.name in ("up", "f", "k") and rp.caps:
                        rp.sel = (rp.sel - 1) % len(rp.caps)
                    elif k.name == "g":
                        rp.gain_i = (rp.gain_i + 1) % len(TX_GAINS)
                    elif k.name == "a":
                        rp.amp = not rp.amp
                    elif k.name == "l":
                        rp.loop = not rp.loop
                    elif k.name == "d" and rp.caps:
                        cap = rp.caps[rp.sel]
                        if app.menu(["keep it", "delete " + cap["name"][-18:]],
                                    title="delete capture?") == 1:
                            for path in (cap["path"], cap["path"][:-4] + ".json"):
                                try:
                                    os.remove(path)
                                except OSError:
                                    pass
                            rp.refresh()
                    elif k.name == "enter" and rp.caps and have_hrf:
                        cap = rp.caps[rp.sel]
                        center = cap.get("center_hz")
                        if not center:            # a .cs8 from elsewhere, no sidecar
                            txt = app.input("transmit on MHz", default="433.92")
                            try:
                                center = float(txt) * 1e6 if txt else None
                            except ValueError:
                                center = None
                            if not center or not hackrf.F_MIN <= center <= hackrf.F_MAX:
                                continue
                        # The title names exactly what goes out; cancel is the default.
                        what = "transmit" + (" · amp" if rp.amp else "") + \
                            (" · loop %ds" % LOOP_MAX_S if rp.loop else "")
                        if app.menu(["cancel", what], selected=0,
                                    title="send %.3f MHz · %d dB?" % (center / 1e6, rp.gain)) == 1:
                            rp.start(cap, center)
                            if rp.tx.error:
                                app.message("didn't start: " + rp.tx.error, title="replay")
                elif mode in EXTRA:
                    if extra.key(k) if extra else k.name in ("esc", "del"):
                        leave()
                        mode = "home"

            if not app.running:
                break

            if mode == "spectrum" and spec:
                spec.poll()
            if mode == "wide scan" and wide:
                wide.poll()
            if mode == "record":
                rec.poll()
            if extra:
                extra.poll()
            # noaa weather alerts decode while that band is on air (after the keys,
            # so the screen never shows a stale state for a frame)
            wx.sync(mode == "radio" and fm.playing and fm.band["key"] == "wx", fm.rate)

            if mode == "radio" and fm.band.get("scan") and sc.band is fm.band:
                fm.found = sc.found               # up/down hop what the scanner found
            # The FM screen is static between key presses; repainting it 12x a second
            # cost ~40% of a core and kept the display bus busy while the radio played.
            if mode == "radio":
                state = (rtlsdr.RDS, fm.fm_odd, fm.band_i, fm.freq, fm.playing, fm.signal, have,
                         fm.band["mode"], fm.band["fine"], fm.scanning, id(fm.band_map),
                         fm.rds.get("ps"), fm.rds.get("rt"), wx.version, wx.state,
                         sc.version, sc.find_left())
                if state == fm_drawn and time.time() - fm_drawn_at < 1.0:
                    continue
                fm_drawn, fm_drawn_at = state, time.time()
            else:
                fm_drawn = None

            app.clear()
            if mode == "home":
                if time.time() >= hrf_seen_at:           # plugged in or pulled since?
                    hrf_plugged, hrf_seen_at = hackrf.present(), time.time() + 2.0
                rows = home_rows(hrf_plugged)
                home_sel = min(home_sel, len(rows) - 1)
                draw_home(app, rows, home_sel, status, hrf_status if hrf_plugged else "")
            elif mode == "spectrum":
                draw_spectrum(app, spec, have)
            elif mode == "radio":
                draw_fm(app, fm, have, wx, sc)
            elif mode == "433 sensors":
                draw_433(app, sr, sel433, have)
            elif mode == "planes":
                draw_planes(app, pr, selpl, have)
            elif mode == "wide scan":
                if wide is None:              # no HackRF yet: draw an empty one for the message
                    draw_spectrum(app, WideReader(hackrf.WIDE_BANDS[wide_i]), False,
                                  title="sdr · wide scan", why=WHY_NOT_HRF,
                                  plug="plug in a HackRF One (1 MHz - 6 GHz)")
                else:
                    draw_spectrum(app, wide, True, title="sdr · wide scan", extra="r rec · ")
            elif mode == "record":
                draw_record(app, rec, have_hrf)
            elif mode == "replay":
                draw_replay(app, rp, have_hrf)
            elif mode in EXTRA:
                if extra:
                    extra.draw()
                else:
                    EXTRA[mode].draw_off(app, WHY_NOT[0])
            app.show()

    finally:
        # runs on exceptions too: never leave the receiver, a recording, a
        # HackRF replay or a worker running
        try:
            leave()
        finally:
            try:
                wx.stop()
            finally:
                kill_all()


if __name__ == "__main__":
    main()
