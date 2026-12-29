---
title: systemd
sub: Services, timers, the journal and the watchdog
apps: terminal, status
see: boot, processes, storage, privileges
facts:
  Role: PID 1, starts and supervises everything
  Origin: Lennart Poettering, Kay Sievers, 2010
  Debian: default init since 8 "jessie" (2015)
  Units: /usr/lib/systemd/system, /etc overrides
  Logs: journald, read with journalctl
---
The first process the kernel starts is the *init system*, and on Debian, Raspberry Pi OS and most other distributions that is systemd. It mounts the filesystems, brings up the network, starts every background service, restarts the ones that crash, collects their logs, and at shutdown stops them in the right order. Lennart Poettering and Kay Sievers began it in 2010 to replace the shell scripts of the older SysV init. The change was fought over for years; Debian chose systemd after a vote of its technical committee in 2014, and it became the default in Debian 8 the year after.

## Units and targets

Everything systemd manages is a *unit*, described by a small text file. A `.service` is a program to run, a `.timer` starts something on a schedule, a `.mount` is a filesystem, a `.socket` is a listening socket that starts its service on the first connection, and a `.target` is a named group of units, such as `multi-user.target` for a normal system without a desktop. Packages install units in `/usr/lib/systemd/system`; files of the same name in `/etc/systemd/system` take precedence, so local changes survive upgrades.

```
$ systemctl status ssh
  Loaded: loaded (/usr/lib/syste...
  Active: active (running) since...
Main PID: 611 (sshd)
  Memory: 2.4M
```

`start` and `stop` act now; `enable` and `disable` decide whether the unit starts at boot. `mask` goes further and links the unit to `/dev/null`, so nothing can start it, not even another unit that depends on it. Masking is the reliable way to keep an unwanted network service off. `systemctl --failed` lists units that tried to start and failed, the first place to look after a bad boot.

## Writing a service

A service needs only a few lines. This one serves a folder over HTTP with Python's built-in web server:

```
# /etc/systemd/system/share.service
[Unit]
Description=Serve /srv/pub on HTTP
After=network.target

[Service]
ExecStart=/usr/bin/python3 -m \
  http.server 8000 -d /srv/pub
DynamicUser=yes
ProtectHome=yes
MemoryMax=64M
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

`DynamicUser=yes` runs it as a throwaway account created for the occasion, with the rest of the filesystem read-only and no way to gain privileges. `ProtectHome=yes` hides the home directories, `MemoryMax=` caps its memory, and `Restart=` brings it back after a crash. `sudo systemctl daemon-reload` makes systemd read the new file, and `sudo systemctl enable --now share` starts it and keeps it across reboots. `systemd-analyze security share` scores how exposed the finished unit is and lists the protections it still lacks.

Jobs that run on a schedule were traditionally lines in a crontab, a format that goes back to Unix in the 1970s. A systemd *timer* does the same job as a unit of its own, paired with a `.service` of the same name:

```
[Timer]
OnCalendar=*-*-* 03:00
RandomizedDelaySec=15min
Persistent=true

[Install]
WantedBy=timers.target
```

The timer has advantages on a small device. `Persistent=true` runs a job that was missed because the machine was off at 3 a.m., the output goes to the journal instead of a mail nobody reads, and a run that is still going is never started twice. `systemctl list-timers` shows when each timer last ran and when it runs next.

## The journal

systemd's logging service, *journald*, collects the output of every service, the kernel log and syslog messages into one indexed store, read with `journalctl`. The flags worth remembering are `-u` for one unit, `-b` for this boot (`-b -1` for the one before), `-p err` for errors only, and `-f` to follow new lines as they arrive:

```
$ journalctl -u ssh -b -o cat
Server listening on 0.0.0.0 port 22.
Accepted publickey for user ...
```

Where the journal is kept is a trade-off. With `Storage=volatile` it lives in `/run/log/journal`, in RAM: it costs the SD card no writes at all, but every log vanishes at power-off, including the ones that would explain a crash. With `Storage=persistent` it goes to `/var/log/journal` and survives reboots. A small flash-based system can have both benefits by keeping the journal persistent but small and flushing it to the card less often:

```
# /etc/systemd/journald.conf.d/
#   small.conf
[Journal]
Storage=persistent
SystemMaxUse=16M
MaxRetentionSec=7day
SyncIntervalSec=2min
```

Logs are also evidence. An intruder with root can delete them, so a careful setup forwards them to another machine, and `journalctl --setup-keys` enables Forward Secure Sealing, which makes later tampering with stored logs detectable. Reading the full system journal needs root or membership of the `adm` or `systemd-journal` group.

## A watchdog

The processor in a Raspberry Pi contains a hardware *watchdog*, a timer that resets the board unless software writes to it regularly. systemd can drive it:

```
# /etc/systemd/system.conf.d/
#   watchdog.conf
[Manager]
RuntimeWatchdogSec=15s
RebootWatchdogSec=2min
```

With this, PID 1 writes to `/dev/watchdog` every few seconds. If the kernel or systemd itself locks up, the writes stop and the board resets 15 seconds later; 15 seconds is the longest the Pi's watchdog can count. `RebootWatchdogSec` covers a shutdown that hangs halfway. A single service can be watched as well: with `WatchdogSec=` in its unit, systemd restarts it if it stops sending a keep-alive.

## Try it

Open the `terminal` app.

1. Run `systemctl status ssh` and find the unit file path, the state and the main PID.
2. Run `systemctl --failed`. An empty list is a healthy system. The `status` app shows the same list as the **failed** row on its **system** page (press `5`).
3. Run `systemctl list-timers` and note what runs regularly in the background.
4. Run `sudo journalctl -b -p warning` to read this boot's warnings and errors, and `sudo journalctl --disk-usage` to see how much space the journal takes.
5. Run `systemctl show -p RuntimeWatchdogUSec` to confirm the hardware watchdog is armed, and `ls /dev/watchdog*` to see the device it uses.
6. Run `sudo journalctl -f`, then unplug and replug a USB device. The kernel's messages about it appear as they happen. End it with Ctrl then C.
