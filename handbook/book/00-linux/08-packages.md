---
title: Packages
sub: apt, signed repositories, holds, and trusting a mirror
apps: terminal, status
see: what-is-linux, systemd, cves, tls
facts:
  Low level: dpkg installs one .deb file
  High level: apt fetches and resolves dependencies
  Trust: OpenPGP-signed Release file per repository
  Debian 13: 69,830 packages in the archive
  Hold: apt-mark hold keeps a version in place
---
Software on a Debian system arrives as *packages*: archives that hold a program's files, a list of other packages it needs, and short scripts to run when it is installed or removed. The package manager keeps a record of every file each package owns, so nothing is copied onto the system that it cannot later remove or upgrade. Debian 13 offers 69,830 packages, and a typical small system has a thousand or two installed.

## dpkg and apt

Two layers do the work. `dpkg` is the low-level tool: it unpacks a single `.deb`, runs its scripts and records its files. `apt` sits above it, downloads packages from repositories, works out the dependencies, and calls `dpkg` in the right order. `dpkg` is also the quickest way to answer what installed a given file:

```
$ dpkg -S /usr/bin/sudo
sudo: /usr/bin/sudo
$ dpkg -L sudo | head -3
/.
/etc
/etc/pam.d
```

`apt update` and `apt upgrade` are different steps and are easy to confuse. `update` downloads the current index of each repository, the list of what exists, and installs nothing. `upgrade` installs newer versions of packages already present, without removing any; `full-upgrade` may also remove packages when dependencies change. A system that runs `upgrade` without `update` installs nothing new, because it is comparing against a stale list.

`dpkg --verify` compares installed files with the checksums recorded when the package was unpacked and prints only the ones that differ. A changed binary in `/usr/bin` is worth investigating. The checksums are stored on the same disk, though, so an intruder with root can rewrite them; the check catches accidents and careless tampering, not a careful attacker.

## Signed repositories

Every repository publishes a `Release` file listing the SHA-256 hash of each package index, and each index lists the hash of every `.deb`. Only the `Release` file is signed, with the repository's OpenPGP key, usually as a combined file called `InRelease`. Because each layer vouches for the next, one signature covers every package in the repository, and apt refuses an index or a package whose hash does not match.

Which key may sign which repository is set in the source definition. Debian 13 uses the multi-line `.sources` format:

```
# /etc/apt/sources.list.d/
#   example.sources
Types: deb
URIs: https://pkgs.example.org/deb
Suites: trixie
Components: main
Signed-By: /etc/apt/keyrings/ex.gpg
```

`Signed-By` ties the key to this one source. The older `apt-key` command put every key in one shared keyring, so a key added for a single third-party repository was trusted to sign packages from any repository, including Debian's own. `apt-key` was removed in Debian 13.

Signatures also make plain HTTP mirrors safe for integrity: a tampered package fails its hash whatever the transport. They do not hide anything. Over HTTP, anyone on the network path can read which package names a machine downloads, and so learn what software and versions it runs. Debian's security archive adds a `Valid-Until` date to its `Release` file, so a mirror cannot keep serving an old, correctly signed index to hide that fixes exist.

## Holds, pins and automatic updates

Sometimes a package must not change. A device may run a kernel or driver built for its own hardware, or a locally patched program that an upstream update would overwrite. `apt-mark hold` freezes a package at its installed version:

```
$ apt-mark showhold
gh0st
gh0st-media
gh0st-term
```

A held package also receives no security fixes, so each hold is something to review rather than forget. *Pinning*, in `/etc/apt/preferences.d`, is finer. Every candidate version gets a priority, 500 by default. A version pinned at 1000 or more is installed even if that means a downgrade. At 100 or below, a source supplies packages that exist nowhere else but loses to the main archive for any package both offer. This file adds a large security-tools repository without letting it replace Debian's own packages:

```
Package: *
Pin: release o=Kali
Pin-Priority: 100
```

`Signed-By` does not do this on its own. A correctly signed third-party repository can still publish a package called `openssh-server` with a higher version number, and without a pin apt would install it.

The `unattended-upgrades` package installs security updates automatically each day from a systemd timer, applying only the origins listed in `/etc/apt/apt.conf.d/50unattended-upgrades` and respecting holds. Debian stable's security updates are small patches to the same version, so the risk of breakage is low, and the risk of a known hole left open for weeks is usually higher.

## What signing does not cover

A signature proves that a package came unchanged from whoever holds the key. It says nothing about whether the code is honest. On 29 March 2024 Andres Freund, a developer at Microsoft, reported that SSH logins on a test machine were taking about half a second longer than they should. The cause was a backdoor in versions 5.6.0 and 5.6.1 of xz-utils, inserted by one of the project's own maintainers after two years of patient contributions, and aimed at the SSH server through the `liblzma` library (CVE-2024-3094). The packages were correctly built and signed. They had reached Debian's testing and unstable branches but not a stable release, whose slow pace was the defence that worked.

Every third-party repository is, in effect, permission to run code as root: package scripts run as root during installation. The usual precautions are few repositories, keys stored under `/etc/apt/keyrings` and bound with `Signed-By`, pins for anything outside the distribution, and no `curl ... | sudo sh` installers, which skip signatures altogether.

## Try it

Open the `terminal` app.

1. Run `ls /etc/apt/sources.list.d` to see which repositories the system trusts besides Debian's, then `cat` one of them and find its `signed-by` key.
2. Run `apt-cache policy openssh-server`. It lists the installed and candidate versions and the priority of each source.
3. Run `dpkg -S $(command -v ssh)` to see which package owns the SSH client, then `dpkg --verify openssh-client`. No output means every file matches.
4. Run `apt-mark showhold` and `ls /etc/apt/preferences.d`. Read one pin file and work out what it allows.
5. Run `sudo apt update`, then `apt list --upgradable`. Nothing is installed by either.
6. Open the `status` app and press `5`. The **holds** row lists held packages, and **updates** gives the count waiting, with security updates in parentheses.
