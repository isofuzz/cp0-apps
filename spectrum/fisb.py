"""FIS-B text weather from 978 MHz: the METARs and TAFs FAA ground stations
broadcast to aircraft over UAT, turned from uat2text output into reports.

    import rtlsdr, fisb
    wx = fisb.Weather()
    pl = rtlsdr.Planes(band=978)
    pl.on_uat_line = wx.feed          # every uat2text line goes through here
    pl.start()
    ...
    for r in wx.latest():             # newest report first, one per airport+kind
        r["where"], r["kind"], r["type"], r["time"], r["text"]

    reports = fisb.parse(text)        # all reports in a block of uat2text output

uat2text (github.com/mutability/dump978, installed by install-dump978.sh)
prints the generic text product (FIS-B product 413, DLAC-coded) as one or more
reports, each like this (uat_decode.c, uat_display_fisb_frame):

     Report type:       METAR
     Report location:   KVCV
     Report time:       240355Z
     Text:
    AUTO 20004KT 10SM CLR 07/M08 A3027 RMK AO2=

TAFs run over more lines (FM / BECMG / TEMPO groups indented). A report ends
at a blank line, a section header ("INFORMATION FRAME:" ...) or the next
" Report type:". Only METAR/SPECI and TAF/TAF.AMD are kept; WINDS, PIREP and
the graphical products (NEXRAD, NOTAM/TFR shapes) are not decoded here.

SAMPLE is uat2text's real output for frames of dump978's sample-data.txt.gz
(rtlsdr.SAMPLE_UAT; recorded in California, January 2015). `python3 fisb.py`
checks the parser against it; `... | uat2text | python3 fisb.py -` prints
the latest reports from live output.
"""
import threading
import time

import rtlsdr

SAMPLE = rtlsdr.SAMPLE_UAT
KINDS = {"METAR": "METAR", "SPECI": "METAR", "TAF": "TAF", "TAF.AMD": "TAF"}
_HEADERS = ("HDR:", "SV:", "MS:", "AUXSV:", "UPLINK:", "INFORMATION FRAME:", "FIS-B:")


def _report(rep, now):
    """Parser state -> report dict, or None for kinds not kept."""
    kind = KINDS.get(rep["type"])
    where, when = rep.get("location", ""), rep.get("time", "")
    if not kind or not where:
        return None
    lines = [ln.strip() for ln in rep["text"] if ln.strip()]
    if kind == "METAR":                        # one line, as METARs are usually written
        body = " ".join(" ".join(lines).split())
    else:                                      # keep the FM / BECMG / TEMPO lines
        body = "\n  ".join(lines)
    return {"type": rep["type"], "kind": kind, "where": where, "time": when, "heard": now,
            "text": " ".join(x for x in (rep["type"], where, when, body) if x)}


class Parser:
    """Line-at-a-time uat2text reader. feed(line) returns the report it just
    completed (a dict) or None."""

    def __init__(self):
        self._rep = None
        self._text = False

    def feed(self, line, now=None):
        line = line.rstrip("\n")
        done = None
        if self._rep is not None and self._text:
            if line and line not in _HEADERS and not line.startswith(" Report type:"):
                self._rep["text"].append(line.rstrip())
                return None
            done = _report(self._rep, time.time() if now is None else now)
            self._rep, self._text = None, False
        elif self._rep is not None and (not line or line in _HEADERS):
            self._rep = None                    # a report with no text
        key, _, val = line.strip().partition(":")
        val = val.strip()
        if key == "Report type" and line.startswith(" "):
            self._rep, self._text = {"type": val, "text": []}, False
        elif self._rep is not None and key in ("Report location", "Report time"):
            self._rep[key.split()[1]] = val
        elif self._rep is not None and key == "Text":
            self._text = True
        return done


def parse(text):
    """Every kept report in a block of uat2text output, in order."""
    p, out = Parser(), []
    for line in text.splitlines() + [""]:
        r = p.feed(line)
        if r:
            out.append(r)
    return out


def _newness(r, today):
    """Sort key: the report's own day+time (240355Z -> 240355, TAF period
    2402/2508 -> 240200), a day far ahead of today taken as last month;
    receive time breaks ties."""
    d = ""
    for c in r["time"][:6]:
        if not c.isdigit():
            break
        d += c
    if len(d) < 4:
        return (0, r["heard"])
    k = int(d.ljust(6, "0"))
    if k // 10000 > today + 1:
        k -= 1000000
    return (k, r["heard"])


class Weather:
    """The latest METAR and TAF per airport, fed line by line (thread-safe)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.by = {}                            # (airport, "METAR"|"TAF") -> report
        self._p = Parser()

    def feed(self, line):
        r = self._p.feed(line)
        if r:
            with self.lock:
                self.by[(r["where"], r["kind"])] = r
        return r

    def latest(self):
        """Newest report first (by the report's own time)."""
        with self.lock:
            items = [dict(r) for r in self.by.values()]
        today = time.gmtime().tm_mday
        items.sort(key=lambda r: _newness(r, today), reverse=True)
        return items


def _selftest():
    reps = parse(SAMPLE)
    assert [(r["where"], r["type"]) for r in reps] == [
        ("KE16", "METAR"), ("KVCV", "METAR"), ("KWJF", "METAR"), ("KDAG", "TAF")], reps
    vcv = reps[1]["text"]
    assert vcv == "METAR KVCV 240355Z AUTO 20004KT 10SM CLR 07/M08 A3027 RMK AO2=", vcv
    assert reps[2]["text"].endswith("A3028 RMK AO2 SLP270 T00391028="), reps[2]   # joined line
    assert reps[3]["text"].count("\n") == 3 and reps[3]["text"].endswith("05009KT P6SM SKC="), reps[3]
    w = Weather()
    for line in SAMPLE.splitlines() + [""]:
        w.feed(line)
    assert len(w.latest()) == 4
    assert [r["where"] for r in sorted(w.latest(), key=lambda r: _newness(r, 25), reverse=True)] == [
        "KWJF", "KVCV", "KE16", "KDAG"]
    print("fisb selftest OK")


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["-"]:
        w = Weather()
        for ln in sys.stdin:
            w.feed(ln)
        w.feed("")
        for r in w.latest():
            print(r["text"])
    else:
        _selftest()
