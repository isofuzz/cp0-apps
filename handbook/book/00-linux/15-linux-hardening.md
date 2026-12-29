---
title: Hardening Linux
sub: A checklist for shrinking what an attacker can reach
apps: terminal, opsec
see: device-hardening, ssh, linux-networking, privileges
facts:
  Services: systemctl list-unit-files --state=enabled
  Setuid: find / -xdev -perm -4000
  Updates: unattended-upgrades (Debian)
  MAC: AppArmor (aa-status), SELinux
  Scanner: lynis audit system
  Card: LUKS2; Adiantum where AES is slow
---
Hardening a Linux machine rests on four ideas. Every service, account, open port, driver and privileged program is *attack surface*, a place where a bug can be reached, so the first job is to have fewer of them. What remains should run with the least privilege it can work with. Known holes should be closed by updates soon after they are published, because those are the holes attackers try first. And enough should be logged, somewhere the attacker cannot easily edit, that a break-in is noticed at all. The checklist below works through a Debian-style system in that order.

## Fewer services

Each enabled unit is software that starts at boot, often as root:

```
$ systemctl list-unit-files \
    --state=enabled --type=service
avahi-daemon.service  enabled
bluetooth.service     enabled
cups.service          enabled
ssh.service           enabled
...
```

A print server on a machine with no printer has no reason to run: `sudo systemctl disable --now cups.service` stops it and removes it from boot; `mask` goes further and stops anything else from starting it. Sockets and timers start programs too, so `--type=socket` and `--type=timer` deserve the same read. The network side of the same audit, `ss -tulnp` and a firewall with a default drop, is in the networking chapter, and SSH with keys only is in the SSH chapter.

## Accounts and permissions

Accounts with a real login shell are the ones that can be logged into:

```
$ grep -Ev 'nologin|false' \
    /etc/passwd
root:x:0:0:root:/root:/bin/bash
sync:x:4:65534:sync:/bin:/bin/sync
pi:x:1000:1000:,,,:/home/pi:...
```

Default accounts are the oldest weakness on single-board computers. For years every Raspberry Pi image shipped with the account `pi` and the password `raspberry`, and in 2017 the Linux.MulDrop.14 malware spread by logging into exposed Pis with exactly that pair. Raspberry Pi OS dropped the default user in April 2022 and now asks for one at first boot.

`sudo -l` lists what the current account may run as root, and the files in `/etc/sudoers.d/` show it for everyone. `NOPASSWD: ALL` means any program running under that account is one command from root. A narrow-looking rule can be just as wide: one that allows `less`, `vim`, `find` or `tar` as root allows a root shell, because each of those can start one. The GTFOBins project catalogues hundreds of such programs, and `sudo find . -exec /bin/sh \;` is the classic.

A *setuid* program runs as its file's owner, usually root, whoever starts it. The list on a clean system is short and every entry belongs to a package:

```
$ sudo find / -xdev -perm -4000 \
    -type f 2>/dev/null
/usr/bin/sudo
/usr/bin/passwd
/usr/bin/mount
...
$ dpkg -S /usr/bin/passwd
passwd: /usr/bin/passwd
```

A setuid file that `dpkg -S` cannot place is a red flag. Secrets need the opposite check: `~/.ssh` should be mode 700 and the private key 600, and `/etc/shadow` should not be world-readable.

Unix permissions say who may touch a file. *Mandatory access control* says what a given program may do even when it runs as root. AppArmor, begun at Immunix in 1998 and now maintained by Canonical, does this with a per-program profile listing the paths and capabilities it may use; Debian has enabled it by default since Debian 10 in 2019. SELinux, released by the NSA in 2000, takes a label-based approach and is the default on Fedora, Red Hat and Android.

```
$ sudo aa-status
apparmor module is loaded.
28 profiles are loaded.
26 profiles are in enforce mode.
   /usr/sbin/cupsd
...
```

Raspberry Pi kernels build AppArmor in but leave it off; `cat /sys/kernel/security/lsm` lists the security modules actually running, and an `lsm=` parameter on the kernel command line changes the list.

## Updates and logs

Debian publishes security fixes separately from ordinary updates, and the `unattended-upgrades` package installs them daily from a systemd timer:

```
$ sudo apt install \
    unattended-upgrades
$ sudo dpkg-reconfigure \
    -plow unattended-upgrades
```

On a board whose drivers or desktop are patched and held, an automatic upgrade can break hardware, so such systems often patch by hand; `apt list --upgradable` then needs a regular read, and `apt-mark showhold` shows what is being held back. A kernel fix does nothing until the reboot.

auditd, the daemon side of the kernel's audit framework, records system calls that match rules. A watch on the SSH configuration logs every write to it, with the program and account responsible:

```
$ sudo auditctl -w /etc/ssh/ \
    -p wa -k sshcfg
$ sudo ausearch -k sshcfg
```

Logs kept only on the machine can be edited by whoever takes root, so systems that matter forward them elsewhere, with rsyslog or `systemd-journal-upload`.

Lynis, an open-source auditing script from Michael Boelen first released in 2007, runs a few hundred checks across all of the above and ends with a score:

```
$ sudo lynis audit system
...
  Warnings (1):
  ! Found one or more vulnerable
    packages. [PKGS-7392]
...
  Hardening index : 61 [######...]
```

Each finding carries a test ID explained in the Lynis documentation, and the list matters more than the score.

## Physical access

A Raspberry Pi's SD card can be pulled and read on any computer, keys and Wi-Fi passwords included, and adding `init=/bin/sh` to `cmdline.txt` boots straight into a root shell with no password asked. The Pi 4 and later can be locked to signed boot images; earlier models cannot.

LUKS encrypts the root filesystem, opened with a passphrase typed into an initramfs at each boot. The cost on a Pi is speed: the Cortex-A53 and A72 in the Pi Zero 2, 3 and 4 lack the ARM instructions that accelerate AES. Adiantum, a construction Google designed in 2019 for phones without AES hardware, runs several times faster there (`cryptsetup luksFormat -c xchacha12,aes-adiantum-plain64`). A headless machine also needs someone, or a small SSH server in the initramfs such as dropbear, to type the passphrase after every power cut. The cheaper middle path is to keep few secrets, encrypt the private keys with passphrases and prefer tokens that are easy to revoke.

## Try it

Open `terminal`. These commands only inspect the system.

1. `systemctl list-unit-files --state=enabled --type=service`. For each entry, name what it is for; anything without an answer is a candidate for `disable`.
2. `grep -Ev 'nologin|false' /etc/passwd`, then `sudo -l`. Note whether `sudo` asks for a password.
3. `sudo find / -xdev -perm -4000 -type f 2>/dev/null`. It takes a minute on an SD card. Check one unfamiliar entry with `dpkg -S`.
4. `cat /sys/kernel/security/lsm`. If `apparmor` is missing, mandatory access control is off and only ordinary permissions and the app sandbox stand between programs.
5. `sudo lynis audit system --quick`. It takes a few minutes; scroll back through the warnings and suggestions and pick one to look up by its test ID.

Then open `opsec`, which covers the other half: what the machine announces over the air and on each network it joins.
