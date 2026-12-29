#!/usr/bin/env python3
"""Turn a scan into a plain-English security report card.

Pure and headless-testable: assess(hosts) takes the ranked host list scan.py
already produces ({ip, vendor, open:[{port, service}]}) and returns a report:
    {grade, score, summary, ndev, nhigh, findings:[{sev, title, detail, ip}]}
No network and no tools, only rules over an existing scan result, so the preview
and selftest grade the sample census end-to-end.

It judges a home network the friendly way: it flags the handful of things that
bite people (plain-text logins, exposed remote desktop, wide-open file shares,
reachable cameras) and stays quiet about the normal stuff. Every finding says
what it is and what to do, with no CVE numbers and no jargon.

This is the "report" half of `scan`: scan says who's here and what's open, and
audit says what, of that, is worth fixing. Same data, no second network pass.
"""

HIGH, MED, LOW = "high", "med", "low"

# service name (as nmap/arp report it, lowercased) -> (severity, title, what-to-do).
_RULES = {
    "telnet": (HIGH, "Telnet open",
               "Plain-text remote login. Anyone on the network can read the "
               "password as you type it. Turn it off and use SSH instead."),
    "vnc": (HIGH, "Screen share (VNC)",
            "Remote desktop is reachable on the network, a prime target. "
            "Require a strong password, or only reach it over a VPN."),
    "rdp": (HIGH, "Remote desktop open",
            "RDP is heavily attacked. Keep it off the open network: limit it "
            "to a VPN and use a strong password."),
    "ms-wbt-server": (HIGH, "Remote desktop open",
                      "RDP is heavily attacked. Limit it to a VPN and a strong "
                      "password."),
    "ftp": (MED, "FTP open",
            "File transfer, usually unencrypted. Prefer SFTP (over SSH), or "
            "switch it off if nothing needs it."),
    "smb": (MED, "File sharing open",
            "Windows/NAS shares are reachable here. Make sure they need a "
            "password and nothing is shared to 'everyone'."),
    "microsoft-ds": (MED, "File sharing open",
                     "Windows/NAS shares are reachable here. Make sure they "
                     "need a password and nothing is shared to 'everyone'."),
    "netbios-ssn": (MED, "Old file sharing",
                    "Legacy Windows file sharing is on. If nothing needs it, "
                    "turn it off. It is a classic way in."),
    "rtsp": (MED, "Camera reachable",
             "Confirm the camera needs a password and its firmware is current. "
             "Open cameras get found and watched."),
    "upnp": (LOW, "UPnP on",
             "Lets devices open ports on the router by themselves. Handy, but "
             "it can expose things you didn't mean to. Turn it off if unused."),
    "mysql": (LOW, "Database reachable",
              "A database port is open on the network. It should only listen to "
              "the machines that use it."),
    "postgresql": (LOW, "Database reachable",
                   "A database port is open on the network. It should only "
                   "listen to the machines that use it."),
}

# port-number backstop for services nmap sometimes labels oddly.
_PORT_RULES = {23: "telnet", 3389: "rdp", 5900: "vnc", 445: "microsoft-ds",
               139: "netbios-ssn", 21: "ftp", 554: "rtsp"}

_WEIGHT = {HIGH: 25, MED: 10, LOW: 3}
_ORDER = {HIGH: 0, MED: 1, LOW: 2}


def _grade(score):
    return ("A" if score >= 90 else "B" if score >= 80 else
            "C" if score >= 70 else "D" if score >= 55 else "F")


def assess(hosts):
    """Rules over a scan result -> a report card. Pure; safe on [] (grade A)."""
    findings = []
    seen = set()                      # (sev, title, ip) -> dedup repeats

    def add(sev, title, detail, ip):
        key = (sev, title, ip)
        if key not in seen:
            seen.add(key)
            findings.append({"sev": sev, "title": title, "detail": detail, "ip": ip})

    for h in hosts or []:
        ip = h.get("ip")
        opens = h.get("open") or []
        services = [(p.get("service") or "").lower() for p in opens]
        for p in opens:
            svc = (p.get("service") or "").lower()
            if svc not in _RULES:
                svc = _PORT_RULES.get(p.get("port"), svc)   # backstop by port
            r = _RULES.get(svc)
            if r:
                add(r[0], r[1], r[2], ip)
        # an admin/web page with no encrypted sibling: unencrypted panel
        if "http" in services and "https" not in services:
            add(LOW, "Admin page (http)",
                "A web page here is unencrypted (http, not https). Use https and "
                "a strong password on it.", ip)
        # an unusually busy device is worth a human glance
        if len(opens) >= 6:
            add(LOW, "Many ports open",
                "%d open ports on one device, more than usual. Check it is "
                "meant to offer all of these." % len(opens), ip)

    score = max(0, 100 - sum(_WEIGHT[f["sev"]] for f in findings))
    findings.sort(key=lambda f: (_ORDER[f["sev"]], f.get("ip") or ""))
    nhigh = sum(1 for f in findings if f["sev"] == HIGH)
    nmed = sum(1 for f in findings if f["sev"] == MED)
    ndev = len(hosts or [])

    if not findings:
        summary = "Nothing risky stood out on %d device%s." % (
            ndev, "" if ndev == 1 else "s")
    else:
        bits = []
        if nhigh:
            bits.append("%d fix now" % nhigh)
        if nmed:
            bits.append("%d check" % nmed)
        nlow = len(findings) - nhigh - nmed
        if nlow:
            bits.append("%d minor" % nlow)
        summary = " · ".join(bits) + "  (%d device%s)" % (
            ndev, "" if ndev == 1 else "s")

    return {"grade": _grade(score), "score": score, "summary": summary,
            "findings": findings, "nhigh": nhigh, "ndev": ndev}


def sev_mark(sev):
    """A black-and-white severity marker (no colour needed to read it)."""
    return {HIGH: "!!", MED: "! ", LOW: "· "}.get(sev, "  ")


if __name__ == "__main__":          # quick self-check against scan's sample census
    import scan as S
    rep = assess(S.scan_network())
    print("grade %s (%d): %s" % (rep["grade"], rep["score"], rep["summary"]))
    for f in rep["findings"]:
        print("  %s %-28s %s" % (sev_mark(f["sev"]), f["title"], f["ip"]))
