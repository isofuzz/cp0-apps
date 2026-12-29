#!/usr/bin/env python3
"""SAME header parser for the alerts app's weather radio. Pure Python, no UI,
no radio.

NOAA Weather Radio and the Emergency Alert System precede a warning with a
digital burst carrying a SAME header:

    ZCZC-ORG-EEE-PSSCCC-PSSCCC+TTTT-JJJHHMM-LLLLLLLL-

    ORG       originator (WXR = National Weather Service, CIV, EAS, PEP)
    EEE       event code (TOR = tornado warning, RWT = weekly test, ...)
    PSSCCC    one location each: P part of the county (0 = all of it),
              SS state FIPS code, CCC county FIPS code (000 = whole state)
    TTTT      how long the alert is valid, as HHMM
    JJJHHMM   when it was issued: day of the year + UTC hour and minute
    LLLLLLLL  the station that sent it (e.g. KCLE/NWS)

and ends the message with NNNN. The header has no year, so parse() takes the
year that puts the issue time closest to `now`.

County names are not included (3000+ of them); locations show as state + the
county's FIPS number.

Self-test (no device, no radio):
    python3 same.py
"""
import calendar
import re
import time

EOM = "NNNN"

ORIGINATORS = {
    "WXR": "national weather service",
    "CIV": "civil authorities",
    "EAS": "broadcast station",
    "PEP": "national alert system",
}

# code -> (name, priority). Priority matches ntfy's: 5 urgent, 4 high,
# 3 default, 2 low, 1 min. Tests are 1 so the inbox keeps them quiet.
EVENTS = {
    # life-threatening, act now
    "TOR": ("tornado warning", 5), "EAN": ("national emergency", 5),
    "EVI": ("evacuate immediately", 5), "TSW": ("tsunami warning", 5),
    "EQW": ("earthquake warning", 5), "EWW": ("extreme wind warning", 5),
    "NUW": ("nuclear plant warning", 5), "SPW": ("shelter in place", 5),
    # warnings and emergencies
    "SVR": ("severe thunderstorm warning", 4), "FFW": ("flash flood warning", 4),
    "FLW": ("flood warning", 4), "WSW": ("winter storm warning", 4),
    "BZW": ("blizzard warning", 4), "HUW": ("hurricane warning", 4),
    "TRW": ("tropical storm warning", 4), "SSW": ("storm surge warning", 4),
    "HWW": ("high wind warning", 4), "DSW": ("dust storm warning", 4),
    "SQW": ("snow squall warning", 4), "SMW": ("special marine warning", 4),
    "CFW": ("coastal flood warning", 4), "FRW": ("fire warning", 4),
    "AVW": ("avalanche warning", 4), "VOW": ("volcano warning", 4),
    "CDW": ("civil danger warning", 4), "CEM": ("civil emergency", 4),
    "HMW": ("hazardous materials warning", 4), "RHW": ("radiological hazard warning", 4),
    "LEW": ("law enforcement warning", 4), "LAE": ("local area emergency", 4),
    "CAE": ("child abduction emergency", 4), "BLU": ("blue alert", 4),
    "TOE": ("911 outage", 4),
    # watches and statements
    "TOA": ("tornado watch", 3), "SVA": ("severe thunderstorm watch", 3),
    "FFA": ("flash flood watch", 3), "FLA": ("flood watch", 3),
    "WSA": ("winter storm watch", 3), "HUA": ("hurricane watch", 3),
    "TRA": ("tropical storm watch", 3), "SSA": ("storm surge watch", 3),
    "HWA": ("high wind watch", 3), "TSA": ("tsunami watch", 3),
    "CFA": ("coastal flood watch", 3), "AVA": ("avalanche watch", 3),
    "SVS": ("severe weather statement", 3), "SPS": ("special weather statement", 3),
    "FFS": ("flash flood statement", 3), "FLS": ("flood statement", 3),
    "HLS": ("hurricane statement", 3),
    # administrative
    "ADR": ("administrative message", 2), "NIC": ("national information center", 2),
    "NMN": ("network message", 2),
    # tests
    "RWT": ("weekly test", 1), "RMT": ("monthly test", 1),
    "NPT": ("national test", 1), "DMO": ("practice / demo", 1),
}

_STATES = {
    "01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT",
    "10": "DE", "11": "DC", "12": "FL", "13": "GA", "15": "HI", "16": "ID", "17": "IL",
    "18": "IN", "19": "IA", "20": "KS", "21": "KY", "22": "LA", "23": "ME", "24": "MD",
    "25": "MA", "26": "MI", "27": "MN", "28": "MS", "29": "MO", "30": "MT", "31": "NE",
    "32": "NV", "33": "NH", "34": "NJ", "35": "NM", "36": "NY", "37": "NC", "38": "ND",
    "39": "OH", "40": "OK", "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD",
    "47": "TN", "48": "TX", "49": "UT", "50": "VT", "51": "VA", "53": "WA", "54": "WV",
    "55": "WI", "56": "WY", "60": "AS", "66": "GU", "69": "MP", "72": "PR", "78": "VI",
}
_PARTS = ("", "nw ", "n ", "ne ", "w ", "central ", "e ", "sw ", "s ", "se ")

_FIND = re.compile(r"ZCZC-\S*")
_FULL = re.compile(r"^ZCZC-([A-Z]{3})-([A-Z0-9]{3})((?:-\d{6})+)\+(\d{4})-(\d{7})-([^-\s]{1,8})")


def find(line):
    """Every SAME header found anywhere in a line of decoder output."""
    return _FIND.findall(line or "")


def has_eom(line):
    """True if the line carries the end-of-message marker outside a header."""
    return EOM in _FIND.sub("", line or "")


def location(code):
    """'039173' -> 'OH 173'; '039000' -> 'all of OH'; unknown state -> the code."""
    st = _STATES.get(code[1:3])
    if not st:
        return code
    part = _PARTS[int(code[0])]
    if code[3:] == "000":
        return part + st if part else "all of " + st
    return "%s%s %s" % (part, st, code[3:])


def _issued(jjjhhmm, now):
    day, hh, mm = int(jjjhhmm[:3]), int(jjjhhmm[3:5]), int(jjjhhmm[5:])
    if not (1 <= day <= 366 and hh < 24 and mm < 60):
        return None
    year = time.gmtime(now).tm_year
    cands = [calendar.timegm((y, 1, 1, hh, mm, 0)) + (day - 1) * 86400
             for y in (year - 1, year, year + 1)]
    return min(cands, key=lambda t: abs(t - now))


def event(code):
    """(name, priority) for an event code. An unknown code keeps its raw code
    as the name; it counts as high if it is shaped like a warning (..W / ..E)."""
    if code in EVENTS:
        return EVENTS[code]
    return (code, 4 if code[-1:] in ("W", "E") else 3)


def parse(header, now=None):
    """One SAME header -> dict, or None if it is not one.

        {raw, org, org_name, event, name, priority, test, locations: [text],
         fips: [PSSCCC], valid_min, issued, expires, station}

    issued / expires are unix times (None if that part is damaged). A header
    damaged after the event code still parses: the event is what matters."""
    now = time.time() if now is None else now
    header = (header or "").strip()
    m = _FULL.match(header)
    if m:
        org, code, locs, valid, when, station = m.groups()
        fips = locs.strip("-").split("-")
        valid_min = int(valid[:2]) * 60 + int(valid[2:])
        issued = _issued(when, now)
    else:                                   # damaged: keep what can be read
        parts = header.split("-")
        if len(parts) < 3 or parts[0] != "ZCZC" or not re.match(r"^[A-Z0-9]{3}$", parts[2]):
            return None
        org, code = parts[1], parts[2]
        fips = [p[:6] for p in parts[3:] if re.match(r"^\d{6}", p)]
        valid_min = issued = None
        station = ""
    name, prio = event(code)
    return {
        "raw": header, "org": org, "org_name": ORIGINATORS.get(org, org),
        "event": code, "name": name, "priority": prio, "test": prio == 1,
        "fips": fips, "locations": [location(c) for c in fips],
        "valid_min": valid_min, "issued": issued,
        "expires": (issued + valid_min * 60) if issued is not None and valid_min is not None else None,
        "station": station,
    }


def build(org, code, fips, valid_min, issued, station):
    """The header text for these fields (sample data and the self-test)."""
    t = time.gmtime(issued)
    return "ZCZC-%s-%s-%s+%02d%02d-%03d%02d%02d-%s-" % (
        org, code, "-".join(fips), valid_min // 60, valid_min % 60,
        t.tm_yday, t.tm_hour, t.tm_min, station)


# ---------------------------------------------------------------- self-test
def selftest():
    utc = calendar.timegm
    now = utc((2020, 6, 7, 18, 40, 0))

    a = parse("ZCZC-WXR-TOR-039173-039051+0030-1591829-KCLE/NWS-", now)
    assert a["org"] == "WXR" and a["org_name"] == "national weather service", a
    assert a["event"] == "TOR" and a["name"] == "tornado warning", a
    assert a["priority"] == 5 and not a["test"], a
    assert a["fips"] == ["039173", "039051"], a
    assert a["locations"] == ["OH 173", "OH 051"], a
    assert a["valid_min"] == 30, a
    assert a["issued"] == utc((2020, 6, 7, 18, 29, 0)), a      # day 159 of leap 2020
    assert a["expires"] == a["issued"] + 1800, a
    assert a["station"] == "KCLE/NWS", a

    b = parse("ZCZC-WXR-FFW-039173-039051-039095-026115-039000+0145-1591845-KCLE/NWS-", now)
    assert b["name"] == "flash flood warning" and b["priority"] == 4, b
    assert b["locations"] == ["OH 173", "OH 051", "OH 095", "MI 115", "all of OH"], b
    assert b["valid_min"] == 105 and b["expires"] - b["issued"] == 105 * 60, b

    t = parse("ZCZC-WXR-RWT-039173+0015-1591600-KCLE/NWS-", now)
    assert t["test"] and t["priority"] == 1 and t["name"] == "weekly test", t

    u = parse("ZCZC-CIV-XYW-506071+0100-1591829-WXYZ/FM-", now)
    assert u["name"] == "XYW" and u["priority"] == 4, u         # unknown code, raw
    assert u["org_name"] == "civil authorities" and u["locations"] == ["central CA 071"], u

    # the year comes from `now`: a Dec 31 header heard just after New Year
    y = parse("ZCZC-WXR-WSW-039173+0600-3652350-KCLE/NWS-", utc((2027, 1, 1, 0, 5, 0)))
    assert y["issued"] == utc((2026, 12, 31, 23, 50, 0)), y

    # damaged after the event code: still an alert, times unknown
    d = parse("ZCZC-WXR-TOR-0391", now)
    assert d["event"] == "TOR" and d["issued"] is None and d["expires"] is None, d
    for junk in ("", "NNNN", "ZCZC-", "ZCZC-WXR", "hello ZCZC", "ZCZC-WXR-to-"):
        assert parse(junk, now) is None, junk

    # decoder output lines (the "EAS: " prefix is multimon-ng's, as far as known)
    line = "EAS: ZCZC-WXR-TOR-039173-039051+0030-1591829-KCLE/NWS-"
    assert find(line) == [line[5:]] and not has_eom(line)
    assert has_eom("EAS: NNNN") and find("EAS: NNNN") == []
    assert find("noise") == [] and not has_eom("noise")

    hdr = build("WXR", "TOR", ["039173", "039051"], 30, utc((2020, 6, 7, 18, 29, 0)), "KCLE/NWS")
    assert hdr == "ZCZC-WXR-TOR-039173-039051+0030-1591829-KCLE/NWS-", hdr
    return 0


if __name__ == "__main__":
    selftest()
    print("same.py self-test ok")
