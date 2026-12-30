#!/usr/bin/env python3
"""opsec headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/opsec/opsec.py. Prints one JSON object per
run and exits non-zero on failure. The CLI NEVER applies a fix.

    cp0-opsec state      # mode (real|sample), travel mode on/off, state file
    cp0-opsec audit      # every check, verdict, why, the fixes it would offer,
                         # and the travel-mode plan (read-only)
    cp0-opsec audit --brief   # ~3 s, short: {leaks, travel, summary, checks[]
                         # "VERDICT title: summary", leak_why[]}: "is this device
                         # leaking anything?" and the device half of a sitrep
    cp0-opsec selftest   # parsers on sample text, verdicts, travel->home round
                         # trip on the fake, and proof the fake never shells out

CP0_HEADLESS=1 is forced. Without CP0_REAL=1 the in-memory sample device is
used. With it, `audit` runs the real read-only commands (bluetoothctl show,
nmcli, systemctl show, ss, NetworkManager --print-config).
"""
import json
import os
import subprocess
import sys
import tempfile

os.environ["CP0_HEADLESS"] = "1"

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import opsec as O  # noqa: E402

BTSHOW = """\x1b[0;94m[bluetooth]\x1b[0m# Controller B8:27:EB:12:34:56 (public)
\tManufacturer: 0x000f (15)
\tVersion: 0x09 (9)
\tName: cardputer-zero
\tAlias: cardputer-zero
\tClass: 0x00000000 (0)
\tPowered: yes
\tPowerState: on
\tDiscoverable: yes
\tDiscoverableTimeout: 0x000000b4 (180)
\tPairable: yes
\tUUID: Generic Access Profile    (00001800-0000-1000-8000-00805f9b34fb)
\tModalias: usb:v1D6Bp0246d0548
\tDiscovering: no
\tRoles: central
\tRoles: peripheral
Advertising Features:
\tActiveInstances: 0x00 (0)
"""

NMLIST = """HomeNet:1a2b-0001:802-11-wireless:wlan0
Bob\\:s Phone:1a2b-0002:802-11-wireless:
Wired connection 1:1a2b-0003:802-3-ethernet:
tailscale0:1a2b-0004:tun:tailscale0
"""

NMPROPS = """connection.id:HomeNet
connection.uuid:1a2b-0001
802-11-wireless.ssid:Home\\:Net
802-11-wireless.cloned-mac-address:
802-11-wireless.hidden:no
802-11-wireless-security.psk:
ipv4.dhcp-send-hostname:yes
ipv4.dhcp-hostname:
ipv6.dhcp-send-hostname:yes
GENERAL.STATE:activated
"""

SS = """tcp   LISTEN 0      128          0.0.0.0:22         0.0.0.0:*    users:(("sshd",pid=612,fd=3))
tcp   LISTEN 0      128             [::]:22            [::]:*    users:(("sshd",pid=612,fd=4))
tcp   LISTEN 0      4096       127.0.0.1:631        0.0.0.0:*    users:(("cupsd",pid=700,fd=7))
tcp   LISTEN 0      4096           [::1]:631           [::]:*    users:(("cupsd",pid=700,fd=8))
udp   UNCONN 0      0      0.0.0.0%wlan0:68         0.0.0.0:*    users:(("NetworkManager",pid=501,fd=20))
udp   UNCONN 0      0     [fe80::1%wlan0]:546          [::]:*    users:(("NetworkManager",pid=501,fd=21))
udp   UNCONN 0      0            0.0.0.0:5353       0.0.0.0:*    users:(("avahi-daemon",pid=480,fd=12))
udp   UNCONN 0      0            0.0.0.0:41641      0.0.0.0:*    users:(("tailscaled",pid=520,fd=9))
tcp   LISTEN 0      4096      100.64.0.5:41112      0.0.0.0:*    users:(("tailscaled",pid=520,fd=14))
tcp   LISTEN 0      4096 [fd7a:115c:a1e0::5]:41112     [::]:*    users:(("tailscaled",pid=520,fd=15))
tcp   LISTEN 0      5      192.168.1.50:8080        0.0.0.0:*    users:(("python3",pid=900,fd=3))
tcp   LISTEN 0      5     0.0.0.0%tailscale0:9000   0.0.0.0:*    users:(("pi-rust",pid=901,fd=3))
"""

UNITS_TXT = """Id=avahi-daemon.service
LoadState=loaded
ActiveState=active
UnitFileState=enabled

Id=avahi-daemon.socket
LoadState=masked
ActiveState=inactive
UnitFileState=masked

Id=nope.service
LoadState=not-found
ActiveState=inactive
UnitFileState=
"""

PRINT_CONFIG = """# NetworkManager configuration: /etc/NetworkManager/NetworkManager.conf
[main]
# rc-manager=auto
plugins=ifupdown,keyfile

[device]
# wifi.scan-rand-mac-address=yes
match-device=*

[device-alfa]
match-device=interface-name:wlx*
wifi.scan-rand-mac-address=no

[connection]
wifi.cloned-mac-address=stable
"""


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # ---- parsers on real-looking text
    bt = O.parse_btshow(BTSHOW)
    ck("btshow: controller found through the ANSI prompt", bt["present"] and bt["addr"] == "B8:27:EB:12:34:56")
    ck("btshow: alias/powered/discoverable/pairable",
       (bt["alias"], bt["powered"], bt["discoverable"], bt["pairable"]) ==
       ("cardputer-zero", "yes", "yes", "yes"))
    ck("btshow: no controller", O.parse_btshow("No default controller available\n") == {"present": False})
    ck("terse: escaped colon stays in the field", O.split_terse("Bob\\:s Phone:u:t:") == ["Bob:s Phone", "u", "t", ""])
    lst = O.parse_nm_list(NMLIST)
    ck("nm list: 4 rows, 2 wifi", len(lst) == 4 and sum(c["type"] == "802-11-wireless" for c in lst) == 2)
    ck("nm list: active device + unescaped name", lst[0]["device"] == "wlan0" and lst[1]["name"] == "Bob:s Phone")
    p = O.parse_nm_props(NMPROPS)
    ck("nm props: ssid unescaped, empty mac, booleans",
       p["802-11-wireless.ssid"] == "Home:Net" and p["802-11-wireless.cloned-mac-address"] == ""
       and p["ipv4.dhcp-send-hostname"] == "yes")
    socks = O.parse_ss(SS)
    ck("ss: every line parsed", len(socks) == 12)
    scopes = {(s["proto"], s["local"]): s["scope"] for s in socks}
    ck("ss: wildcard is 'all'", scopes[("tcp", "0.0.0.0:22")] == "all" and scopes[("tcp", "[::]:22")] == "all")
    ck("ss: loopback v4+v6", scopes[("tcp", "127.0.0.1:631")] == "loopback" and scopes[("tcp", "[::1]:631")] == "loopback")
    ck("ss: tailscale v4/v6/iface are mesh",
       scopes[("tcp", "100.64.0.5:41112")] == "mesh" and scopes[("tcp", "[fd7a:115c:a1e0::5]:41112")] == "mesh"
       and scopes[("tcp", "0.0.0.0%tailscale0:9000")] == "mesh")
    ck("ss: specific LAN address is 'lan'", scopes[("tcp", "192.168.1.50:8080")] == "lan")
    exp, mesh = O.exposed_listeners(socks)
    ck("ss: exposed = sshd (v4+v6 once), avahi, python3; no dhcp/loopback/mesh",
       sorted((s["proc"], s["port"]) for s in exp) == [("avahi-daemon", "5353"), ("python3", "8080"), ("sshd", "22")])
    ck("ss: tailscaled wildcard split out as mesh", [s["proc"] for s in mesh] == ["tailscaled"])
    u = O.parse_units(UNITS_TXT, ["avahi-daemon.service", "avahi-daemon.socket", "nope.service"])
    ck("units: active/enabled, masked, not-found",
       u["avahi-daemon.service"] == {"load": "loaded", "active": "active", "file": "enabled"}
       and u["avahi-daemon.socket"]["file"] == "masked" and not O.installed(u["nope.service"]))
    conf = O.parse_ini(PRINT_CONFIG)
    ck("nm conf: commented defaults ignored, explicit 'no' found",
       O.scan_rand_settings(conf) == [("device-alfa", "no")])
    ck("nm conf: global cloned-mac default read", O.conn_default(conf, "wifi.cloned-mac-address") == "stable")
    ck("nm conf: later file wins", O.merge_ini(["[device]\na=1\n", "[device]\na=2\n"]) == {"device": {"a": "2"}})

    # ---- verdict helpers
    ck("mac: unset -> real MAC (trackable)", O.mac_status("")[0] is True)
    ck("mac: unset but global default stable -> fine", O.mac_status("", "stable")[0] is False)
    ck("mac: random/stable fine, permanent/fixed trackable",
       [O.mac_status(v)[0] for v in ("random", "stable", "stable-ssid", "permanent", "preserve", "02:11:22:33:44:55")]
       == [False, False, False, True, True, True])
    ck("hostname: send unless explicitly no", O.sends_hostname("yes") and O.sends_hostname("") and not O.sends_hostname("no"))
    ck("ident: device name flagged, bland names not",
       O.identifying("cardputer-zero") and O.identifying("alice phone", "alice")
       and not O.identifying("BT Device") and not O.identifying("debian") and not O.identifying("pi", "pi"))
    h = O.hosts_rename("127.0.0.1\tlocalhost\n127.0.1.1\tcardputer-zero\n", "cardputer-zero", "debian")
    ck("hosts: 127.0.1.1 renamed, round trips",
       "127.0.1.1\tdebian" in h and
       O.hosts_rename(h, "debian", "cardputer-zero") == "127.0.0.1\tlocalhost\n127.0.1.1\tcardputer-zero\n")
    ck("hosts: appends a 127.0.1.1 line when missing", O.hosts_rename("127.0.0.1 localhost\n", "a", "b").endswith("127.0.1.1\tb\n"))

    # ---- the whole flow on the fake, with subprocess booby-trapped
    real = (subprocess.run, subprocess.Popen, os.system)
    shelled = []

    def trap(*a, **k):
        shelled.append(a[:1])
        raise AssertionError("fake mode shelled out: %r" % (a[:1],))
    subprocess.run = subprocess.Popen = os.system = trap
    tmpdir = tempfile.mkdtemp(prefix="opsec-selftest-")
    try:
        ck("seam: _sudo refuses in fake mode", _raises(lambda: O._sudo("true")))
        ck("seam: _run refuses in fake mode", _raises(lambda: O._run("true")))
        ex = O.FakeExec()
        store = O.Store(os.path.join(tmpdir, "state.json"))
        o = O.Opsec(ex, store)
        checks0 = {c["id"]: c for c in o.run_audit()}
        ck("audit: 11 checks", len(checks0) == 11)
        want = {"bt": "LEAK", "scanrand": "OK", "profiles": "LEAK", "mdns": "LEAK",
                "listen": "INFO", "mesh": "INFO", "hostname": "INFO", "boot": "CHECK",
                "taken": "INFO", "ai": "INFO", "radio": "INFO"}
        ck("audit: sample verdicts %s" % want, {k: v["verdict"] for k, v in checks0.items()} == want)
        ck("audit: 3 leaks", O.leaks(o.checks) == 3)
        ck("audit: ethernet profile ignored, 3 wifi", len(o.snap["wifi"]) == 3)
        ck("audit: hidden network reported", O.hidden_ssids(o.snap) == ["LabNet-hidden"])
        ck("audit: hostname fix offered but not in travel plan",
           checks0["hostname"]["fixes"] and not any(c["kind"] == "hostname" for c in o.plan_travel()))
        ck("audit: listening has no fix (never touches ssh/firewall)", not checks0["listen"]["fixes"])
        ck("audit: BT is never powered off by any fix",
           not any(c["kind"] == "bt" and c["prop"] == "powered" for c in o.plan_travel()))

        before = O.world_values(ex.world)
        plan = o.plan_travel()
        saves = []
        orig_save = store.save

        def spy():
            saves.append((len(ex.writes), json.loads(json.dumps(store.data))))
            return orig_save()
        store.save = spy
        res = o.travel()
        store.save = orig_save
        ck("travel: every planned change applied ok", res and all(r["ok"] for r in res) and len(res) == len(plan))
        ck("travel: prior values saved BEFORE the first write",
           saves and saves[0][0] == 0 and len(saves[0][1]["travel"]["changes"]) == len(plan)
           and all("before" in c for c in saves[0][1]["travel"]["changes"]))
        ck("travel: state file on disk says on", json.load(open(store.path))["travel"]["on"] is True)
        w = ex.world
        ck("travel: BT quiet but still powered",
           w["bt"]["pairable"] == "no" and w["bt"]["discoverable"] == "no"
           and w["bt"]["alias"] == O.generic_alias() and w["bt"]["powered"] == "yes")
        ck("travel: avahi stopped, disabled, socket masked",
           w["units"][O.AVAHI_SVC]["active"] == "inactive" and w["units"][O.AVAHI_SVC]["file"] == "disabled"
           and w["units"][O.AVAHI_SOCK]["file"] == "masked")
        wifi = [c for c in w["conns"] if c["type"] == "802-11-wireless"]
        ck("travel: every wifi profile mac random or stable, hostname off",
           all(c["props"]["802-11-wireless.cloned-mac-address"] in ("stable", "random")
               and c["props"]["ipv4.dhcp-send-hostname"] == "no" for c in wifi))
        ck("travel: hidden flag left alone (reported only)",
           next(c for c in wifi if c["uuid"] == "3c4d-lab")["props"]["802-11-wireless.hidden"] == "yes")
        after = {c["id"]: c["verdict"] for c in o.run_audit()}
        ck("travel: re-audit leaves only the hidden-network leak",
           O.leaks(o.checks) == 1 and after["profiles"] == "LEAK" and after["mdns"] == "OK")
        ck("travel: hostname untouched", w["hostname"] == "cardputer-zero")
        ck("travel: a second travel is refused", o.travel()[0]["ok"] is False)

        res = O.Opsec(ex, O.Store(store.path)).home()       # fresh app reading state.json
        ck("home: every revert ok", res and all(r["ok"] for r in res))
        ck("home: fake world restored to every original value", O.world_values(ex.world) == before)
        ck("home: travel cleared from the state file", json.load(open(store.path))["travel"] is None)

        bad_words = ("tailscale", "ssh", "cp0-firewall", "reapply")
        ck("rules: no write touches tailscale/ssh/firewall",
           not any(any(b in " ".join(x) for b in bad_words) for x in ex.writes))
        ck("rules: nmcli never brings a connection up/down",
           not any(x[0] == "nmcli" and len(x) > 2 and x[1] in ("connection", "con", "c", "device", "dev")
                   and x[2] in ("up", "down", "reapply", "disconnect", "connect") for x in ex.writes))
        ck("rules: every write went through the sudo seam", all(c[0] == "sudo" for c in ex.calls if c[1] in ex.writes))

        # every single fix applies and verifies on a fresh fake
        allok = True
        for c in O.Opsec(O.FakeExec(), O.Store(None)).run_audit():
            for f in c["fixes"]:
                o2 = O.Opsec(O.FakeExec(), O.Store(None))
                o2.run_audit()
                allok &= all(r["ok"] for r in o2.apply_fix(f))
        ck("fixes: each offered fix applies + verifies on the fake", allok)

        # scan-rand leak + its drop-in fix, and the fix's revert
        world = O.sample_world()
        world["files"]["/etc/NetworkManager/conf.d/50-alfa.conf"] = "[device-alfa]\nwifi.scan-rand-mac-address=no\n"
        o3 = O.Opsec(O.FakeExec(world), O.Store(None))
        c3 = {c["id"]: c for c in o3.run_audit()}
        ck("scanrand: a 'no' drop-in is a LEAK", c3["scanrand"]["verdict"] == "LEAK")
        fx = c3["scanrand"]["fixes"][0]
        ok3 = all(r["ok"] for r in o3.apply_fix(fx))
        ck("scanrand: fix writes 99-opsec.conf and re-audit is OK",
           ok3 and {c["id"]: c for c in o3.run_audit()}["scanrand"]["verdict"] == "OK")
        ck("scanrand: fix revert removes the drop-in",
           O.apply_one(o3.ex, fx["changes"][0], reverse=True)["ok"] and O.DROPIN not in o3.ex.world["files"])

        # failures are reported, not raised; home still restores what changed
        ex4 = O.FakeExec()
        ex4.fail.add(("bluetoothctl", "system-alias"))
        o4 = O.Opsec(ex4, O.Store(None))
        o4.run_audit()
        b4 = O.world_values(ex4.world)
        r4 = o4.travel()
        failed = [r for r in r4 if not r["ok"]]
        ck("failure: alias failure reported with an error, rest applied",
           len(failed) == 1 and "alias" in failed[0]["text"] and failed[0]["err"]
           and sum(r["ok"] for r in r4) == len(r4) - 1)
        ck("failure: home skips the never-applied change and restores the rest",
           all(r["ok"] for r in o4.home()) and O.world_values(ex4.world) == b4)

        # persistence is part of travel: a save failing mid-way stops, and the
        # change that was in flight is still reverted by home (pending)
        with tempfile.TemporaryDirectory() as td6:
            ex6 = O.FakeExec()
            st6 = O.Store(os.path.join(td6, "state.json"))
            o6 = O.Opsec(ex6, st6)
            o6.run_audit()
            b6 = O.world_values(ex6.world)
            real6, n6 = st6.save, {"n": 0}

            def flaky():
                n6["n"] += 1
                return real6() if n6["n"] <= 4 else False   # prior, #1 pending+applied, #2 pending; #2 outcome fails
            st6.save = flaky
            r6 = o6.travel()
            st6.save = real6
            ck("persist: failed save stops travel with an error",
               r6 and r6[-1]["ok"] is False and "save state" in r6[-1]["err"])
            disk = json.load(open(st6.path))["travel"]["changes"]
            ck("persist: in-flight change is on disk as pending/applied",
               any(c.get("pending") for c in disk))
            o6b = O.Opsec(ex6, O.Store(st6.path))
            ck("persist: home from disk restores the world",
               all(r["ok"] for r in o6b.home()) and O.world_values(ex6.world) == b6)
            # home whose save fails keeps travel on
            o6c = O.Opsec(ex6, O.Store(None))
            o6c.run_audit()
            o6c.travel()
            o6c.store.save = lambda: False
            r6c = o6c.home()
            ck("persist: home save failure reported, travel stays on",
               o6c.travel_on and r6c[-1]["ok"] is False)
        # malformed travel/history in state.json never crashes
        with tempfile.TemporaryDirectory() as td7:
            p7 = os.path.join(td7, "state.json")
            json.dump({"travel": [1, 2], "history": {"x": 1}}, open(p7, "w"))
            s7 = O.Store(p7)
            ck("state: malformed travel/history ignored",
               s7.travel is None and s7.data["history"] == [] and s7.err)

        # ---- boot files: remember, notice, vouch again
        ck("boot: sha256sum + link lines parsed, junk ignored", O.parse_manifest(
            "%s  /etc/a b\nlink:../x  /etc/l\nfind: nope\n\\%s  /etc/n\n" % ("a" * 64, "b" * 64))
            == {"/etc/a b": "a" * 64, "/etc/l": "link:../x", "/etc/n": "b" * 64})
        ck("boot: diff names changed, new and gone",
           O.manifest_diff({"/a": "1", "/b": "1", "/c": "1"}, {"/a": "1", "/b": "2", "/d": "1"})
           == [("changed", "/b"), ("gone", "/c"), ("new", "/d")])

        def byid(op):
            return {c["id"]: c for c in op.run_audit()}
        exb = O.FakeExec()
        ob = O.Opsec(exb, O.Store(None))
        cb = byid(ob)["boot"]
        ck("boot: an edited login file is a CHECK that names it",
           cb["verdict"] == "CHECK" and "changed /etc/pam.d/sudo" in cb["items"])
        ck("boot: a scan alone never re-remembers", byid(ob)["boot"]["verdict"] == "CHECK")
        ck("boot: vouching saves it and the next audit is OK",
           all(r["ok"] for r in ob.apply_fix(cb["fixes"][0])) and byid(ob)["boot"]["verdict"] == "OK")
        ck("boot: the history keeps digests, not the file list",
           "files" not in ob.store.data["history"][-1])
        stale = O.ch_boot(None, {"/other": "1"})
        ck("boot: won't vouch for files it didn't just read",
           not O.apply_one(exb, stale)["ok"] and byid(ob)["boot"]["verdict"] == "OK")
        exb.world["boot"]["/etc/ld.so.preload"] = "d" * 64
        ck("boot: a new file is noticed", "new /etc/ld.so.preload" in byid(ob)["boot"]["items"])
        exb.world["boot_base"] = None
        ck("boot: first run offers to remember, no alarm", byid(ob)["boot"]["verdict"] == "INFO"
           and byid(ob)["boot"]["fixes"])
        with tempfile.TemporaryDirectory() as td8:
            keep8, O.BOOT_PATH = O.BOOT_PATH, os.path.join(td8, "o", "boot.json")
            rx = O.RealExec()
            ck("boot: real store round trip, private file",
               rx.load_boot() is None and rx.save_boot({"at": "x", "files": {"/a": "1"}}) == ""
               and rx.load_boot()["files"] == {"/a": "1"}
               and os.stat(O.BOOT_PATH).st_mode & 0o777 == 0o600)
            O.BOOT_PATH = keep8

        # ---- if taken: the lock's own words (doodad-lock status)
        def taken(line):
            wt = O.sample_world()
            wt["lock"] = line
            return byid(O.Opsec(O.FakeExec(wt), O.Store(None)))["taken"]
        ck("taken: open folders are info", taken("secret=pin unlocked=1 open=1 pin=set\n")["verdict"] == "INFO")
        ck("taken: sealed folders are ok",
           taken("secret=passphrase unlocked=0 open=0 pin=off window=0\n")["summary"] == "sealed")
        ck("taken: no passphrase is a leak", taken("secret=password unlocked=1 open=0 pin=none\n")["verdict"] == "LEAK")
        ck("taken: no doodad-lock is info, not a claim", taken("")["summary"] == "no folder lock")
        ck("taken: an open agent window is said",
           any("90 more min" in i for i in taken("secret=pin unlocked=0 open=1 pin=set window=5400\n")["items"]))

        # ---- silent mode
        ck("rfkill: any live wlan counts, hard block is off",
           O.parse_rfkill("wlan blocked unblocked\nwlan unblocked unblocked\nbluetooth unblocked blocked\n")
           == {"wifi": "on", "bluetooth": "off"})
        with tempfile.TemporaryDirectory() as td9:
            ex9 = O.FakeExec()
            o9 = O.Opsec(ex9, O.Store(os.path.join(td9, "state.json")))
            o9.run_audit()
            b9 = O.world_values(ex9.world)
            r9 = o9.silent()
            w9 = ex9.world
            ck("silent: every transmitter off", all(r["ok"] for r in r9)
               and w9["radios"] == {"wifi": "off", "bluetooth": "off"}
               and w9["units"][O.MESH_SVC]["active"] == "inactive")
            ck("silent: the wi-fi watchdog is stopped before the radio",
               ex9.writes.index(("systemctl", "stop", O.NET_TIMER))
               < ex9.writes.index(("nmcli", "radio", "wifi", "off")))
            ck("silent: nothing is disabled, so a reboot recovers",
               not any(x[:2] in (("systemctl", "disable"), ("systemctl", "mask")) for x in ex9.writes))
            ck("silent: audit says silent", byid(o9)["radio"]["summary"] == "silent")
            w9["radios"]["wifi"] = "on"
            ck("silent: a radio that came back is a CHECK", byid(o9)["radio"]["verdict"] == "CHECK")
            n9 = len(ex9.writes)
            o9b = O.Opsec(ex9, O.Store(o9.store.path))      # the app was closed in between
            ck("silent: survives closing the app", o9b.silent_on)
            ck("silent: s again restores every original value",
               all(r["ok"] for r in o9b.unsilent()) and O.world_values(ex9.world) == b9)
            ck("silent: wi-fi comes back before its watchdog",
               ex9.writes.index(("nmcli", "radio", "wifi", "on"), n9)
               < ex9.writes.index(("systemctl", "start", O.NET_TIMER), n9))
            o9.store.data["silent"] = None
            o9.run_audit()
            ck("silent + travel: independent, both undone",
               all(r["ok"] for r in o9.travel()) and all(r["ok"] for r in o9.silent())
               and all(r["ok"] for r in o9.home()) and o9.silent_on
               and all(r["ok"] for r in o9.unsilent()) and O.world_values(ex9.world) == b9)
            off9 = O.sample_world()
            off9["radios"] = {"wifi": "off", "bluetooth": "on"}
            o9c = O.Opsec(O.FakeExec(off9), O.Store(None))
            o9c.silent()
            o9c.unsilent()
            ck("silent: a radio that was off stays off afterwards",
               o9c.ex.world["radios"] == {"wifi": "off", "bluetooth": "on"})
            ck("fixes: no fix or travel change ever turns a radio off",
               not any(c["kind"] == "radio" for k in o9.run_audit() for f in k["fixes"] for c in f["changes"])
               and not any(c["kind"] == "radio" for c in o9.plan_travel()))
            ck("power off: goes through the sudo seam", o9.power_off() == "" and w9["power"] == "off")
            ck("fake: silent mode used only known commands", not (ex9.unknown or exb.unknown))

        # BT absent: no crash, OK
        world = O.sample_world()
        world["bt"]["present"] = False
        c5 = {c["id"]: c for c in O.Opsec(O.FakeExec(world), O.Store(None)).run_audit()}
        ck("bt: no controller is OK, no fix", c5["bt"]["verdict"] == "OK" and not c5["bt"]["fixes"])

        # a driver-specific quirk section (Debian's no-mac-addr-change.conf)
        # must not count as a leak on a radio it doesn't match
        quirk = {"device-31-mac-addr-change": {
            "match-device": "driver:eagle_sdio,driver:wl",
            "wifi.scan-rand-mac-address": "no"}}
        onboard = [{"name": "wlan0", "driver": "brcmfmac"}]
        ck("scanrand: Debian driver quirk doesn't apply to brcmfmac",
           O.scan_rand_settings(quirk, onboard) == [])
        ck("scanrand: ...but does apply to a matching driver",
           len(O.scan_rand_settings(quirk, [{"name": "wlan0", "driver": "wl"}])) == 1)
        ck("scanrand: unknown devices -> assume it applies",
           len(O.scan_rand_settings(quirk, None)) == 1)
        ck("scanrand: interface-name glob matches",
           len(O.scan_rand_settings({"device-x": {"match-device": "interface-name:wlx*",
                                                   "wifi.scan-rand-mac-address": "no"}},
                                    [{"name": "wlx00c0ca", "driver": "mt76x2u"}])) == 1)
        nmc = {"kind": "nm"}
        ck("nm ternary: 'no' written reads back as 0", O._matches(nmc, "no", "0"))
        ck("nm ternary: -1 means default", O._matches(nmc, "-1", "default"))
        ck("nm ternary: yes != no", not O._matches(nmc, "yes", "0"))
        ck("fake: no unknown commands", not (ex.unknown or ex4.unknown or o3.ex.unknown))
        ck("fake: never shelled out", not shelled)
    finally:
        subprocess.run, subprocess.Popen, os.system = real
        for n in os.listdir(tmpdir):
            os.remove(os.path.join(tmpdir, n))
        os.rmdir(tmpdir)

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def _raises(fn):
    try:
        fn()
    except RuntimeError:
        return True
    return False


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "state":
            o = O.Opsec()
            t = o.store.travel
            d = {"ok": True, "mode": O.mode(), "state_path": o.store.path,
                 "travel": bool(t), "travel_since": t.get("since") if t else None,
                 "travel_changes": len([c for c in t["changes"] if c.get("applied")]) if t else 0}
        elif cmd == "audit" and "--brief" in sys.argv[2:]:
            o = O.Opsec()
            checks = o.run_audit()
            n = O.leaks(checks)
            m = O.to_check(checks)
            checks = O.worst_first(checks)
            d = {"ok": True, "mode": O.mode(), "leaks": n, "to_check": m, "travel": o.travel_on,
                 "silent": o.silent_on,
                 "summary": "%s%s; travel mode %s" % (("%d leak%s" % (n, "" if n == 1 else "s"))
                                                     if n else "no leaks",
                                                     ", %d to check" % m if m else "",
                                                     "on" if o.travel_on else "off"),
                 "checks": ["%s %s: %s" % (c["verdict"], c["title"], c["summary"]) for c in checks],
                 "leak_why": ["%s: %s" % (c["title"], c["why"]) for c in checks
                              if c["verdict"] in (O.LEAK, O.CHECK)]}
        elif cmd == "audit":
            o = O.Opsec()
            checks = o.run_audit()
            d = {"ok": True, "mode": O.mode(), "leaks": O.leaks(checks),
                 "travel": o.travel_on, "silent": o.silent_on, "checks": checks,
                 "travel_plan": [O.describe(c) for c in o.plan_travel()],
                 "hidden": O.hidden_ssids(o.snap)}
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "usage: cli.py state|audit [--brief]|selftest"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d, ensure_ascii=False))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
