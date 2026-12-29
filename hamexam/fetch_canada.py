#!/usr/bin/env python3
"""Download the Canadian amateur radio question banks from ISED and build them.

The ISED banks are Crown copyright, free for non-commercial study, so they don't
ship with the app. This fetches the official files on your device and converts
them the same way convert.py does:

    python3 apps/hamexam/fetch_canada.py

Writes data/ca_basic_{en,fr}.json and data/ca_advanced_{en,fr}.json.
"""
import io
import os
import sys
import tempfile
import time
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import convert  # noqa: E402

# Official ISED downloads (Amateur Radio Operator Certificate Services), then a
# verbatim mirror (HamExamTrainer, pinned commit) for when ISED's server is down.
MIRROR = "https://raw.githubusercontent.com/gregweir/HamExamTrainer/f1cae15bf43225d284f8c1acdeb18c03c047d221/data/raw/ca/"
BANKS = {
    "ca_basic": ["https://apc-cap.ic.gc.ca/datafiles/amat_basic_quest.zip",
                 MIRROR + "basic/amat_basic_quest_delim.txt"],
    "ca_advanced": ["https://apc-cap.ic.gc.ca/datafiles/amat_adv_quest.zip",
                    MIRROR + "advanced/amat_adv_quest_delim.txt"],
}
TIMEOUT = 60


def _delim_text(blob):
    """The ';'-delimited question file (inside an ISED zip, or bare), as str."""
    raw = blob
    if blob[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            names = [n for n in z.namelist() if n.lower().endswith("_delim.txt")]
            if not names:
                raise ValueError("no *_delim.txt in the ISED zip")
            raw = z.read(names[0])
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("can't decode the ISED file")


def fetch(progress=None):
    """Download and build both banks. Returns {file name: question count}."""
    os.makedirs(convert.DATA, exist_ok=True)
    counts = {}
    for name, urls in BANKS.items():
        if progress:
            progress("downloading %s" % name.replace("_", " "))
        text, err = None, None
        for url in urls + urls:                     # each source twice: both flake under load
            try:
                with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
                    text = _delim_text(r.read())
                break
            except (OSError, ValueError) as e:      # URLError/HTTPError are OSErrors
                err = e
                time.sleep(2)
        if text is None:
            raise err
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as t:
            t.write(text)
            tmp = t.name
        try:
            rows = convert.ca_rows(tmp)
        finally:
            os.remove(tmp)
        for lang in ("en", "fr"):
            counts["%s_%s" % (name, lang)] = convert.write("%s_%s" % (name, lang), convert.ca_bank(rows, lang))
    return counts


if __name__ == "__main__":
    for k, v in fetch(progress=lambda s: print(s, file=sys.stderr)).items():
        print("%s: %d questions" % (k, v))
