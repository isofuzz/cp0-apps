---
title: Port scanning
sub: How nmap finds open ports, and what it can tell from them
apps: lanscan, kali, lookup; nmap and Python
see: tcp-udp, arp, cves, discovery
facts:
  Tool: nmap, Gordon Lyon, 1 Sep 1997
  Default: 1,000 most common TCP ports
  SYN scan: -sS, needs raw packets (root)
  States: open, closed, filtered (6 in all)
  Timing: -T0 paranoid to -T5 insane
---
A port scan asks a host, port by port, whether anything is listening. It is how administrators and attackers alike learn what a network exposes. The standard tool is nmap. Gordon Lyon, writing as Fyodor, released it on 1 September 1997 in issue 51 of the magazine Phrack, alongside an article titled "The Art of Port Scanning". In *The Matrix Reloaded* (2003), Trinity runs a real nmap scan to find an SSH server on her way into a power station's network.

## Finding hosts

A scan begins by working out which addresses are in use. With root privileges on the local network nmap sends ARP requests, which a host must answer to communicate at all, even if it ignores pings. Beyond the router it sends an ICMP echo, a SYN to port 443, an ACK to port 80 and an ICMP timestamp request. `-sn` stops after this stage. `-Pn` skips it and treats every address as up.

## The SYN scan

The default scan for a privileged user is the SYN scan, `-sS`. nmap builds a bare SYN for each port and sends it from a raw socket, then reads the reply:

- SYN+ACK: something is listening. The port is *open*.
- RST: the host is reachable but nothing listens. *Closed*.
- No reply after a retransmission, or an ICMP unreachable error: something in between dropped the probe. *Filtered*.

On an open port the handshake is never finished. The scanning machine's own kernel, which never asked for a connection, answers the SYN+ACK with an RST. Because no connection completes, the application behind the port never sees it, which is why the technique was long called half-open or stealth scanning.

Without raw-packet privileges nmap falls back to a connect scan, `-sT`, which asks the operating system to complete each handshake and then closes it. Any program can do the same; in Python the three states map onto three outcomes of `connect`:

```
import socket
def probe(host, port):
    try:
        socket.create_connection(
            (host, port), 1).close()
        return "open"
    except ConnectionRefusedError:
        return "closed"
    except OSError:
        return "filtered"
for p in (22, 80, 443):
    print(p, probe("192.168.1.1", p))
```

A refused connection is the RST; a timeout after one second stands in for silence. nmap knows three further states for scan types that cannot tell some cases apart. UDP scanning, `-sU`, is the slowest of all. An open UDP port often sends nothing back, and Linux by default sends at most one "port unreachable" per second, so nmap has to wait.

By default nmap tries the 1,000 TCP ports it has seen open most often in its own surveys. `-F` cuts this to 100, and `-p-` covers all 65,535.

## Services and systems

A port number only suggests a service. `-sV` connects to each open port and compares what comes back with a database of probes and response patterns, which names the software and often its version:

```
$ sudo nmap -sS -sV \
    -p 22,53,80,443 192.168.1.1
...
PORT    STATE    SERVICE VERSION
22/tcp  closed   ssh
53/tcp  open     domain  dnsmasq 2.90
80/tcp  open     http    lighttpd
443/tcp filtered https
MAC Address: A4:2B:B0:11:22:33 ...
```

Versions matter because published vulnerabilities are listed by product and version, the subject of the chapter on CVEs. `-O` guesses the operating system from quirks in how its stack answers odd probes: initial TTL, window size, the order of TCP options.

## Speed

Timing templates trade speed for subtlety. `-T0` (paranoid) waits five minutes between probes, to slip under intrusion detection; `-T3` is the default, and `-T4` (aggressive) suits a fast home LAN.

On the internet, in 2013, the ZMap project at the University of Michigan showed that a single machine could probe one port on every IPv4 address in under 45 minutes. Search engines such as Shodan, running since 2009, scan the whole address space over and over and publish what they find.

Scanning is legal on one's own network and on networks whose owner has given permission, ideally in writing with a stated scope. Elsewhere an unauthorised scan can breach computer-misuse laws, an ISP's terms or an employer's rules, even when nothing is damaged.

## Defences

The smallest attack surface is a service that is not running. `ss -tlnp` lists every listening TCP socket and its program. One bound to 127.0.0.1 is reachable only from the machine itself; one bound to 0.0.0.0 from every network the machine is on. A host firewall that drops new inbound connections makes the remaining ports report as filtered, and dropping rather than rejecting also slows a scanner, since each probe has to time out. On the router, closing forwarded ports and switching off UPnP keeps the public address quiet.

Scans are noisy to anyone who looks. A SYN scan of 1,000 ports is 1,000 probes from one source within seconds, mostly to ports nothing uses. Firewall logs show it as a burst of drops, and intrusion detection systems such as Snort and Suricata report it as a port scan. Connect scans and `-sV` also leave entries in the logs of the services they touch; sshd, for one, logs a connection closed before authentication. The defender's own scans are the other half: the same scan run on a schedule and compared with the last one catches a new device or a newly opened port soon after it appears.

## Try it

Scan only networks you own or have permission to test.

1. Open `lanscan` and press `space`. It lists devices on the interface's own range with `arp-scan`, then runs `nmap -F` (the 100 most common ports) against each. If the app may run nmap through `sudo` this is a SYN scan; otherwise it runs as an ordinary user and makes connect scans. The scanning screen shows which, next to the range. Results arrive as `ip · vendor`, ranked by how many ports are open; `quiet` means none.
2. Press `enter` on a device for its ports and services, and `?` for a plain explanation of each one.
3. Press `tab` for the report card: a grade from A to F and a list of findings, marked `!!` (fix now), `!` (check) or `·` (minor). `enter` jumps to the device.
4. Press `v` for the raw arp-scan and nmap output behind the screens. Each port line has a STATE column.
5. For versions, open `kali`, choose **recon**, then **nmap**, and enter the router's address. This runs `nmap -sV --version-light` through `sudo`, so it is a SYN scan with service detection.

From a laptop on the same network, run `nmap -p 22` against the Zero's address: `open` means SSH accepts connections from the LAN, `filtered` means a firewall drops them first. Then open `lookup`, choose **shodan** and pick the public IP from the list: it shows what Shodan's own scanners have recorded for the network as seen from the internet.
