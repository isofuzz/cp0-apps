#!/usr/bin/env python3
"""wardrive headless CLI, following the cp0 JSON convention (one JSON object
per call, non-zero exit on failure).

    cli.py state                 # radios + GPS found, data folder, history,
                                 # unfinished runs, export folder, WiGLE ready
    cli.py runs                  # finished runs (newest first) + unfinished ones
    cli.py recover               # finish every unfinished run (after a crash)
    cli.py export RUN|--all      # write any missing .gpx/.kml/.json for a run,
                                 # and its note + map if WARDRIVE_EXPORT_DIR is set
    cli.py selftest              # a simulated drive in a temp folder: logging,
                                 # crash + resume, history, watchlist, exports

Uploading to WiGLE is left to the app (a keypress, with a confirm).
CP0_HEADLESS=1 is forced. `state`, `runs`, `recover` and `export` use the real
data unless CP0_FAKE=1; `selftest` never touches it.
"""
import json
import os
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

os.environ["CP0_HEADLESS"] = "1"
if os.environ.get("CP0_FAKE") != "1":
    os.environ.setdefault("CP0_REAL", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.append(_SDK)

import wardrive as WD  # noqa: E402


def out(obj, code=0):
    print(json.dumps(obj, default=str))
    sys.exit(code)


def cmd_state():
    hw = WD.hardware()
    hist = WD.History()
    watch = WD.Watch()
    out({"ok": True, "mode": "sample" if WD.FAKE else "real", "version": WD.VERSION,
         "data_dir": WD.data_dir(), "gps": hw["gps"], "gps_port": hw["gps_port"],
         "wifi": hw["wifi"], "bluetooth": hw["ble"], "dongle": hw["dongle"],
         "root": hw["root"], "history": hist.stats(), "runs": len(WD.list_runs()),
         "unfinished": WD.unfinished_runs(),
         "export_dir": WD.setting("EXPORT_DIR") or None,
         "units": "imperial" if WD.imperial() else "metric",
         "wigle_ready": WD.wigle_ready(),
         "watchlist": {"builtin": watch.builtin, "user_rules": len(watch.rules)}})


def cmd_runs():
    out({"ok": True, "runs": WD.list_runs(), "unfinished": WD.unfinished_runs()})


def cmd_recover():
    hist, watch, done = WD.History(), WD.Watch(), []
    for u in WD.unfinished_runs():
        s = WD.Run.resume(u["id"], hist, watch).finish()
        done.append({"id": u["id"], "networks": s["counts"]["total"] if s else 0})
    hist.close()
    out({"ok": True, "recovered": done})


def cmd_export(args):
    hist, watch = WD.History(), WD.Watch()
    ids = [r["id"] for r in WD.list_runs()] if "--all" in args else \
        [a for a in args if not a.startswith("-")]
    if not ids:
        out({"ok": False, "error": "usage: cli.py export RUN|--all"}, 2)
    exp = WD.setting("EXPORT_DIR")
    res = []
    for rid in ids:
        run = WD.Run.load(rid, hist, watch)
        if not run.nets:
            res.append({"id": rid, "error": "no networks"})
            continue
        wrote = []
        for ext, fn in ((".gpx", WD.gpx), (".kml", WD.kml)):
            if not os.path.exists(run.path(ext)):
                WD._atomic_write(run.path(ext), fn(run))
                wrote.append(ext)
        if not os.path.exists(run.path(".json")):    # a run from before history existed
            run.note_history()
            hist.flush(force=True)
            for n in run.nets.values():
                n["new"] = hist.first_run(n["mac"]) == rid
            run.summary = WD.summarize(run)
            WD._atomic_write(run.path(".json"), json.dumps(run.summary, indent=1) + "\n")
            wrote.append(".json")
            hist.add_run(run.summary)
        note = WD.export_note(run, os.path.expanduser(exp)) if exp else None
        res.append({"id": rid, "wrote": wrote, "note": note})
    hist.close()
    out({"ok": True, "exported": res})


# ---------------------------------------------------------------- selftest
def cmd_selftest():
    tmp = tempfile.mkdtemp(prefix="wardrive-test-")
    os.environ["WARDRIVE_DATA"] = os.path.join(tmp, "data")
    WD.FAKE = True
    results = []

    def check(name, cond, detail=""):
        results.append({"name": name, "ok": bool(cond), "detail": str(detail)[:160]})

    try:
        # pure helpers
        check("auth classes", [WD.auth_class({"type": "WIFI", "auth": a}) for a in
                               ("[ESS]", "[WEP][ESS]", "[WPA2-PSK-CCMP][ESS]", "[WPA3-SAE][ESS]")]
              == ["open", "wep", "wpa", "wpa"])
        check("nmcli security -> WiGLE auth",
              WD._nmcli_auth("WPA1 WPA2") == "[WPA-PSK][WPA2-PSK-CCMP][ESS]"
              and WD._nmcli_auth("") == "[ESS]")
        check("csv quoting round trip",
              WD._csv_split(",".join(["a", WD._csv_field('x, "y"'), "z"])) == ["a", 'x, "y"', "z"])
        ll = WD._nmea_latlon("3746.494", "N", "12225.164", "W")
        check("NMEA position", ll and abs(ll[0] - 37.77490) < 1e-4 and abs(ll[1] + 122.41940) < 1e-4,
              ll)
        d = WD.haversine(37.0, -122.0, 37.001, -122.0)
        check("_nomap opt-out", WD.nomap("Home_NoMap") and WD.nomap("x_nomap ")
              and not WD.nomap("nomap_x") and not WD.nomap(""), "")
        check("haversine ~111 m", 110 < d < 112, d)
        pr = WD.Projection([(37.0, -122.0), (37.01, -121.99)], 0, 0, 300, 120)
        a, b = pr(37.0, -122.0), pr(37.01, -121.99)
        check("projection fits the box", all(0 <= v <= 300 for v in (a[0], b[0]))
              and all(0 <= v <= 120 for v in (a[1], b[1])), (a, b))
        g = WD.Gps()
        g._set(1.0, 2.0)
        g._fix["t"] -= 60
        check("stale GPS fix is dropped", g.fix() is None)

        # watchlist
        rules = os.path.join(tmp, "watch.txt")
        with open(rules, "w") as f:
            f.write("# mine\nssid ^MyTracker\nmac aa:bb:cc\n")
        w = WD.Watch(rules)
        fl = w.check({"mac": "b4:1e:52:3a:9f:21", "ssid": "Flock-3A9F21", "type": "WIFI"})
        check("Flock hotspot is an alert", fl and fl["level"] == "alert", fl)
        pg = w.check({"mac": "c8:3f:21:0a:22:7c", "ssid": "Penguin-4821937560", "type": "BLE",
                      "addr_type": "public", "name": "Penguin-4821937560"})
        check("Flock battery pack (BLE) is an alert", pg and pg["level"] == "alert", pg)
        cam = w.check({"mac": "10:00:00:00:00:01", "ssid": "Ring-4c2a", "type": "WIFI"})
        check("camera setup network is flagged", cam and cam["level"] == "flag", cam)
        check("user rules: ssid + mac",
              (w.check({"mac": "00:11:22:33:44:55", "ssid": "MyTracker-1", "type": "WIFI"}) or {})
              .get("label") == "your watchlist"
              and w.check({"mac": "aa:bb:cc:00:00:01", "ssid": "", "type": "BLE"}) is not None)
        check("plain network is not flagged",
              w.check({"mac": "10:00:00:00:00:02", "ssid": "NETGEAR41", "type": "WIFI"}) is None)

        # a simulated drive with the real radio threads (fake air)
        hist = WD.History()
        gps = WD.Gps()
        gps.start()
        time.sleep(0.6)
        run = WD.Run(history=hist, watch=w, gps_label="demo")
        run.open()
        radios = WD.Radios(ble=True)
        radios.start()
        t_end = time.time() + 4.0
        while time.time() < t_end:
            run.ingest(radios.drain(), gps.fix())
            time.sleep(0.2)
        radios.stop()
        c = run.counts()
        check("drive heard Wi-Fi and BLE", c["wifi"] > 5 and c["ble"] > 0, c)
        check("everything placed with GPS", c["located"] == c["total"], c)
        check("first run: everything is new", c["new"] == c["total"], c)
        check("watchlist hit during the drive", any(run.nets[m]["watch"]["level"] == "alert"
                                                    for m in run.hits), run.hits)
        check("route recorded", len(run.track) >= 3 and run.distance > 20,
              (len(run.track), run.distance))
        part = run.path(".csv.part")
        with open(part) as f:
            lines = f.read().splitlines()
        check("crash-safe log is on disk while running",
              lines[0].startswith("WigleWifi-1.4") and lines[1] == WD._CSV_HEADER
              and len(lines) - 2 >= c["total"], len(lines))

        # crash: drop the run without finishing, then resume it
        run._sync(force=True)
        before = dict((m, n["rssi"]) for m, n in run.nets.items())
        rid = run.id
        run._csv = run._trk = None          # the "power cut": files left as they are
        unf = WD.unfinished_runs()
        check("unfinished run is found", [u["id"] for u in unf] == [rid], unf)
        hist2 = WD.History()                # a fresh process
        r2 = WD.Run.resume(rid, hist2, w, gps_label="demo")
        check("resume restores every network", set(r2.nets) == set(before),
              (len(r2.nets), len(before)))
        check("resume keeps new-to-you", r2.counts()["new"] == len(before))
        check("resume restores the route", len(r2.track) >= 3, len(r2.track))
        r2.ingest([{"mac": "02:00:00:00:00:99", "ssid": "after-resume", "auth": "[ESS]",
                    "channel": 1, "rssi": -60, "type": "WIFI"}], gps.fix())
        exp_dir = os.path.join(tmp, "notes")
        s = r2.finish(export_dir=exp_dir)
        files = [r2.path(e) for e in (".csv", ".gpx", ".kml", ".json")]
        check("finished files written", all(os.path.exists(p) for p in files), files)
        check(".part files cleaned up", not os.path.exists(r2.path(".csv.part"))
              and not os.path.exists(r2.path(".track.part")))
        check("summary counts", s and s["counts"]["total"] == len(before) + 1, s and s["counts"])
        try:
            ET.parse(r2.path(".kml"))
            ET.parse(r2.path(".gpx"))
            xml_ok = True
        except ET.ParseError as e:
            xml_ok = e
        check("KML and GPX are valid XML", xml_ok is True, xml_ok)
        note = s.get("note") or ""
        check("note + map exported", note.endswith(".md") and os.path.exists(note)
              and os.path.exists(os.path.join(exp_dir, rid + ".svg"))
              and os.path.exists(os.path.join(exp_dir, rid + ".html")), s.get("note_error"))
        with open(os.path.join(exp_dir, rid + ".html")) as f:
            check("map page carries the data", '"nets":[{' in f.read())

        # read it back
        r3 = WD.Run.load(rid, hist2, w)
        check("finished run loads back", r3.counts()["total"] == s["counts"]["total"],
              r3.counts())
        runs = WD.list_runs()
        check("runs list", runs and runs[0]["id"] == rid and runs[0]["networks"]
              == s["counts"]["total"], runs[:1])

        # history: a second pass over the same air
        st = hist2.stats()
        check("history holds every network", st["networks"] == s["counts"]["total"], st)
        run4 = WD.Run(WD.new_run_id(time.time() + 5), history=hist2, watch=w)
        run4.open()
        run4.ingest([{"mac": m, "ssid": "", "auth": "[ESS]", "channel": 1, "rssi": -70,
                      "type": "WIFI"} for m in list(before)[:5]] +
                    [{"mac": "02:00:00:00:00:aa", "ssid": "brand new", "auth": "[ESS]",
                      "channel": 1, "rssi": -70, "type": "WIFI"}], gps.fix())
        check("second run: only the unseen one is new", run4.counts()["new"] == 1,
              run4.counts())
        run4.finish(export_dir="")
        hist2.flush(force=True)
        runs_n, = hist2.db.execute("SELECT runs FROM nets WHERE mac=?",
                                   (list(before)[0],)).fetchone()
        check("history counts runs per network", runs_n == 2, runs_n)

        # an empty run leaves nothing behind
        r5 = WD.Run(WD.new_run_id(time.time() + 10), history=hist2, watch=w)
        r5.open()
        check("empty run saves nothing", r5.finish(export_dir="") is None
              and not os.path.exists(r5.path(".csv.part")))

        # two runs started in the same second never share (or truncate) files
        t6 = time.time() + 100
        ra = WD.Run(WD.new_run_id(t6), history=None, watch=w)
        ra.open()
        ra.ingest([{"mac": "02:00:00:00:00:b1", "ssid": "first", "auth": "[ESS]",
                    "channel": 1, "rssi": -50, "type": "WIFI"}], gps.fix())
        ra._sync(force=True)
        size_a = os.path.getsize(ra.path(".csv.part"))
        rb = WD.Run(ra.id, history=None, watch=w)        # same id on purpose
        rb.open()
        check("same-second run gets a unique id", rb.id != ra.id and rb.id.startswith(ra.id),
              (ra.id, rb.id))
        check("first run's log untouched", os.path.getsize(ra.path(".csv.part")) == size_a)
        check("suffixed id still parses its start time",
              abs(WD.run_started(rb.id) - WD.run_started(ra.id)) < 1)
        check("new_run_id skips a taken second", WD.new_run_id(t6) not in (ra.id, rb.id))
        rb.finish(export_dir="")
        # FAKE never exports into the configured real export folder
        real_exp = os.path.join(tmp, "real-export")
        os.environ["CP0_WARDRIVE_EXPORT_DIR"] = real_exp
        os.environ["WARDRIVE_EXPORT_DIR"] = real_exp
        try:
            ra.finish()
        finally:
            os.environ.pop("CP0_WARDRIVE_EXPORT_DIR", None)
            os.environ.pop("WARDRIVE_EXPORT_DIR", None)
        check("fake finish ignores EXPORT_DIR", not os.path.exists(real_exp))
        # _nomap rows logged before the name showed are filtered at finish
        rn = WD.Run(WD.new_run_id(t6 + 50), history=None, watch=w)
        rn.open()
        rn.ingest([{"mac": "02:00:00:00:00:c1", "ssid": "keep", "auth": "[ESS]",
                    "channel": 1, "rssi": -50, "type": "WIFI"},
                   {"mac": "02:00:00:00:00:c2", "ssid": "drop", "auth": "[ESS]",
                    "channel": 1, "rssi": -50, "type": "WIFI"}], gps.fix())
        rn.nomap.add("02:00:00:00:00:c2")
        rn.finish(export_dir="")
        with open(rn.path(".csv")) as f:
            body = f.read()
        check("nomap rows filtered, header kept", "02:00:00:00:00:c1" in body
              and "02:00:00:00:00:c2" not in body and body.startswith("WigleWifi"), body[:80])
        # an upload doesn't lead home. A straight drive north, one network per 100 m,
        # plus a thing in your pocket heard all the way, and a row with no fix
        lat0, lon0 = 10.0, 20.0

        def drive(name, start=0.0, n=60):
            rows = ["02:00:00:00:01:%02x,net%d,[ESS],2026-12-20 10:00:00,1,-60,%.6f,%.6f,0,5,WIFI"
                    % (i, i, lat0 + (start + i * 100) / 111320.0, lon0) for i in range(n)]
            rows += ["02:00:00:00:02:01,\"my, watch\",[LE],2026-12-20 10:00:00,0,-40,%.6f,%.6f,0,5,BLE"
                     % (lat0 + m / 111320.0, lon0) for m in (start, 3000)]
            rows.append("02:00:00:00:02:02,nofix,[ESS],2026-12-20 10:00:00,1,-60,,,0,5,WIFI")
            rows.append("02:00:00:00:01:%02x,net%d,[ESS],2026-12-20 10:00:00,1,-60,%.6f,%.6f,0,5,WIFI"
                        % (n - 1, n - 1, lat0 + (start + (n - 1) * 100) / 111320.0, lon0))
            with open(os.path.join(WD.data_dir(), name + ".csv"), "w") as f:
                f.write("WigleWifi-1.4,x\nMAC,SSID\n" + "\n".join(rows) + "\n")

        def kept_m(sp):
            return [(float(WD._csv_split(x)[6]) - lat0) * 111320.0 for x in sp["lines"][2:]]
        loc, WD.cp0.location = WD.cp0.location, lambda *a: None
        try:
            drive("homeward")
            sp = WD.home_split("homeward")
            km = kept_m(sp)
            check("home: nothing kept near the start or the end",
                  km and min(km) >= 230 and max(km) <= 5900 - 230, (min(km), max(km)))
            check("home: the middle of the run is kept", len(km) >= 45 and sp["kept"] == len(km), len(km))
            text = "\n".join(sp["lines"])
            check("home: what you carry and rows with no position go too",
                  "my, watch" not in text and "nofix" not in text)
            check("home: header kept", sp["lines"][0].startswith("WigleWifi") and not sp["home"])
            check("home: the hole is the same every time", WD.home_split("homeward")["lines"] == sp["lines"])
            drive("homeward2", start=60.0)
            z = json.load(open(os.path.join(WD.data_dir(), ".home-zones.json")))
            WD.home_split("homeward2")
            check("home: a start a few doors down reuses the hole",
                  json.load(open(os.path.join(WD.data_dir(), ".home-zones.json"))) == z and len(z) == 2, len(z))
            check("home: the hole isn't centred on the house",
                  all(50 <= WD.haversine(a, b, *WD._zone(a, b, 400.0)) <= 165 for a, b, _, _ in z))
            WD.cp0.location = lambda *a: {"lat": lat0 + 3000 / 111320.0, "lon": lon0, "alt": None}
            check("home: driving past home leaves a gap there too",
                  all(abs(m - 3000) >= 230 for m in kept_m(WD.home_split("homeward"))))
            drive("nearby", n=3)
            check("home: a run that never leaves home sends nothing",
                  WD.wigle_upload("nearby")[0] is False)
            check("home: everything is still there if asked for", WD.wigle_upload("nearby", hide_home=False)[0])
        finally:
            WD.cp0.location = loc
        gps.stop()
        hist.close()
        hist2.close()
    except Exception:  # noqa: BLE001
        import traceback
        check("no exception", False, traceback.format_exc()[-300:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    failed = [r for r in results if not r["ok"]]
    out({"ok": not failed, "passed": len(results) - len(failed), "total": len(results),
         "failures": failed}, 0 if not failed else 1)


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "state"
    if cmd == "state":
        cmd_state()
    elif cmd == "runs":
        cmd_runs()
    elif cmd == "recover":
        cmd_recover()
    elif cmd == "export":
        cmd_export(argv[2:])
    elif cmd == "selftest":
        cmd_selftest()
    else:
        out({"ok": False, "error": "unknown command %r" % cmd}, 2)


if __name__ == "__main__":
    main(sys.argv)
