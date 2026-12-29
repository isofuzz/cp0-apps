---
title: CVEs and exploits
sub: How a version number becomes a known, named weakness
apps: kali (exploits); searchsploit in a terminal
see: web, tls, scanning, passwords-hashes
facts:
  CVE: a numbered public vulnerability
  Program: MITRE, 1999; now with CISA
  Scored by: CVSS v4.0, 0.0 to 10.0
  Archive: Exploit-DB, offline via searchsploit
  Disclosure: Project Zero 90 days
---
A network scan returns a service and a version: `OpenSSH 9.6`, `Apache 2.4.58`. The next question is whether that exact version has a published, known weakness. The infrastructure that answers it is a numbering system, a scoring scale and a set of public archives. Knowing a bug exists is research; this chapter is about how the lookup works, and the defence that the same lookup drives.

## CVE identifiers

A *CVE*, Common Vulnerabilities and Exposures, is a public identifier for one specific flaw in one product, so that every tool, advisory and database can refer to it by the same name. The program began at MITRE in 1999; the first list held 321 entries. It is now run by MITRE under the US agency CISA, with hundreds of *CNAs* (CVE Numbering Authorities), organisations such as Microsoft and the Linux kernel project, that assign IDs for their own products.

An ID looks like `CVE-2021-44228`: the year it was reserved and a sequence number. The number was fixed at four digits until 2014, when the format was made variable-length so a year could hold more than 9,999 of them. The *NVD*, the US National Vulnerability Database, adds the affected versions, references and a severity score to each CVE.

## CVSS

The *Common Vulnerability Scoring System* puts a number from 0.0 to 10.0 on a flaw, so defenders can rank what to fix first. The current version is CVSS v4.0, published by FIRST in November 2023. Its *Base* score captures the flaw itself: whether it is reachable over the network, how hard it is to exploit, whether it needs privileges or a user's click, and what it costs in confidentiality, integrity and availability. *Threat* and *Environmental* groups adjust that for whether an exploit is known to exist and for the defender's own setting.

A score is a guide, not a verdict. Heartbleed (CVE-2014-0160), the OpenSSL flaw that leaked server memory, scores 7.5. Log4Shell (CVE-2021-44228), which let a crafted log line run code on the server, scores the full 10.0. The number sorts a queue; it does not say what a bug means in a particular system.

## Exploits and archives

A *proof-of-concept* or *exploit* is code that demonstrates a vulnerability. The best-known public archive is *Exploit-DB*, maintained by OffSec since it rebuilt the old milw0rm collection in 2009. The Zero carries a full copy under `/opt/exploitdb`, searched offline with `searchsploit`: a product and version against tens of thousands of entries, no network.
```
$ searchsploit vsftpd 2.3.4
 Title             | Path
 vsftpd 2.3.4      | unix/
 Backdoor Cmd Exec |  17491.rb
```
The right column is the file inside the archive. Reading an exploit is how the bug is understood; running one against a system is an attack, allowed only on a practice machine or one you are authorised to test.

## Responsible disclosure

When a researcher finds a flaw, the convention is *coordinated disclosure*: tell the vendor privately, give them time to fix it, and publish afterwards so users can patch. Google's Project Zero made a fixed deadline famous, currently publishing 90 days after it reports a bug whether or not a fix has shipped, and sooner if the flaw is already being exploited. The deadline exists because an unfixed, unpublished flaw still protects nobody, and a known one at least lets defenders act. Selling or using a flaw quietly instead is the other path, and the reason a market in unpatched *zero-days* exists.

## The defence is the same lookup

Every exploit `searchsploit` finds points at a version that is out of date. That makes the attacker's lookup the defender's maintenance list. Run `nmap -sV` across your own services, feed each version to `searchsploit` and to the NVD, and patch what comes back before anyone else runs the same query. Reducing the number of services and versions on a machine shrinks the list to track. Patch management, unglamorous as it is, closes more doors than any single clever defence.

## Try it

`kali` groups the device's command-line tools and explains each; its **exploits** category holds `searchsploit`, which reads the local Exploit-DB and contacts nothing.

1. Open `kali`, move to the **exploits** category, and open `searchsploit`. Press `?` first: it shows what the tool does and the exact command it will run.
2. Run it against a version string, such as `vsftpd 2.3.4`. The results table names each matching exploit and its path inside the archive.
3. Search by CVE number instead:
```
$ searchsploit --cve 2021-41773
 Apache 2.4.49 Path Traversal
   | ...webapps/50383.sh
```
Cross-check the ID at the NVD when you have a network.
4. Read one before thinking of anything else: `searchsploit -x <path>` opens the exploit in a pager so the bug itself can be studied. Quit with `q`.

Then take a version from an earlier scan of your own equipment, look it up, and write one line on what the bug is and which update fixes it. That line is the patch list a defender works from.
