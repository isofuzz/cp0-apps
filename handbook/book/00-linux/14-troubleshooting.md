---
title: Troubleshooting
sub: Logs, pressure, power and heat when a machine misbehaves
apps: terminal, status
see: shell-scripting, storage, systemd, usb
facts:
  Kernel log: dmesg -T, dmesg -w to follow
  Last boot: journalctl -b -1 -p warning
  Pressure: /proc/pressure/cpu, memory, io
  Pi power: vcgencmd get_throttled, 0x0 is clean
  Pi heat: soft throttle 80 °C, hard 85 °C
  Watchdog: /dev/watchdog, petted by systemd
---
On a small Linux board most failures come from a short list of causes: not enough power, too much heat, a worn or corrupt storage card, too little memory, or something that changed recently. The symptoms are less tidy. A brownout looks like a crash, a full memory looks like a slow processor, and a failing card looks like a software bug. A method that checks the causes in order saves hours of guessing:

1. Ask what changed: an update, a new peripheral, an edited config file. `grep -A2 Start-Date /var/log/apt/history.log | tail` lists the most recent package changes with dates.
2. Reproduce the fault, or find the condition that brings it on, such as one USB device or a hot room.
3. Read the logs from the moment it happened, before forming a theory.
4. Isolate: remove half of the suspects (peripherals, services, settings), test, and repeat on the half that still fails.

## Reading the logs

The kernel keeps its own log in a memory ring, read with `dmesg`. `-T` prints human dates and `-w` follows new lines. Hardware faults surface here first.

```
$ dmesg -T | tail -3
usb 1-1.3: USB disconnect,
  device number 6
hwmon hwmon1: Undervoltage detected!
```

Everything else goes to the systemd journal, which keeps previous boots when it is stored on disk. That makes a crash readable after the restart:

```
$ journalctl --list-boots
IDX BOOT ID  FIRST    LAST
 -1 a24cc6.. 18:54:24 18:54:52
  0 393674.. 18:55:13 18:57:51
$ sudo journalctl -b -1 -p warning
```

`-b -1` is the previous boot and `-p warning` hides everything less severe. The end of that boot's log says how it ended. A clean shutdown ends with units stopping one after another; a log that simply stops in mid-activity means the power went or the machine hung. The last minutes may be missing either way, since journald syncs its files to disk every five minutes by default, and at once only after a message of priority `crit` or above.

## Memory and load

`free -m` reports memory in megabytes. The column to read is *available*, not *free*: Linux fills idle memory with file cache and gives it back on demand.

```
$ free -m
     total used free ... available
Mem:   414  172   58 ...       242
Swap:  206   31  175
```

`vmstat 1` prints a line a second. `r` counts tasks waiting for a processor, `b` tasks stuck waiting for disk, `si` and `so` swap traffic and `wa` the share of time spent waiting on I/O. Steady swap traffic and a high `wa` mean memory has run out and the machine is paging to the card.

Pressure stall information, added in Linux 4.20 (2018) by Johannes Weiner, states the same thing as a percentage of time lost:

```
$ cat /proc/pressure/memory
some avg10=0.75 avg60=0.59 ...
full avg10=0.60 avg60=0.55 ...
```

`some` is the share of the last 10, 60 or 300 seconds in which at least one task was stalled waiting for memory, `full` the share in which every runnable task was. Figures under one percent are noise; tens of percent mean thrashing. Some kernels build PSI in but leave it off until `psi=1` is added to the kernel command line. When memory finally runs out, the kernel's OOM killer ends the largest process and says so in `dmesg` as `Out of memory: Killed process`. The load average counts tasks waiting for disk as well as for a processor, so slow storage raises it too.

## Power, heat and the card

A Raspberry Pi watches its own supply and temperature, and the firmware reports what it saw through `vcgencmd`:

```
$ vcgencmd get_throttled
throttled=0x50005
$ vcgencmd measure_temp
temp=49.4'C
$ vcgencmd measure_volts core
volt=1.2688V
```

The low bits describe the present, the high bits everything since boot:

- `0x1` under-voltage now, `0x10000` it has happened
- `0x2` processor frequency capped, `0x20000` it has happened
- `0x4` throttled now, `0x40000` it has happened
- `0x8` soft temperature limit, `0x80000` it has happened

`0x50005` therefore means under-voltage and throttling, now and earlier. The supply warning trips at about 4.63 V. Hungry USB peripherals cause most of it: a Wi-Fi adapter transmitting, an SDR, a hard disk spinning up. Each surge sags the 5 V line; a shallow sag throttles, a deep one resets the board without a word in any log. A powered hub, a shorter and thicker cable or a stronger supply fixes it. Heat is handled the same way, with soft throttling from 80 °C and hard throttling at 85 °C. `measure_volts core` reports the processor's own rail, not the input.

SD cards fail slowly and then all at once. `dmesg` shows `mmc0: timeout`, `I/O error, dev mmcblk0` or `EXT4-fs error` first. A root filesystem mounted with `errors=remount-ro` turns read-only on the first error, so the symptom is `Read-only file system` when anything tries to save. `findmnt /` shows the `ro` flag.

## When it hangs

A *hardware watchdog* is a timer in the SoC that resets the board unless it is reset in time. With `RuntimeWatchdogSec=15s` in systemd's `system.conf`, PID 1 opens `/dev/watchdog` and pets it; if the kernel or systemd locks up, the reset comes 15 seconds later without anyone touching the machine.

A machine that ignores every program may still hear the kernel's *magic SysRq* key, a chord the kernel reads below all of userspace. Alt+SysRq with R, E, I, S, U and B in turn, remembered as "reboot even if system utterly broken", takes the keyboard back, asks processes to end, kills them, syncs and remounts the disks read-only, then reboots: far kinder to an SD card than pulling the power. Root can send the same letters through `/proc/sysrq-trigger`, and `w` there dumps every task stuck in an uninterruptible wait into `dmesg`.

Rebooting wipes the evidence held in memory, so it pays to save it first when the machine still answers:

```
$ dmesg -T > ~/hang-dmesg.txt
$ vcgencmd get_throttled
$ systemctl --failed
$ top -b -n1 | head -15
$ cat /proc/pressure/*
$ echo w | sudo tee \
    /proc/sysrq-trigger
```

## Try it

Open `terminal`.

1. Run `vcgencmd get_throttled`. `0x0` means no under-voltage or throttling since boot; anything else, decode it with the list above.
2. Run `cat /proc/pressure/memory` and `free -m`. Open a heavy app, return to the terminal, and read them again.
3. Run `journalctl --list-boots`, then `sudo journalctl -b -1 -p warning | tail`. Decide whether the previous boot ended in a clean shutdown or simply stopped.
4. Run `dmesg -Tw` and plug in the hungriest USB device available, such as a Wi-Fi adapter. Watch for `Undervoltage` or `USB disconnect`, then stop with Ctrl then C.
5. Open `status`. Press `1` for power, where the draw in watts and milliamps rises with each peripheral, and `2` for compute: temperature, clock, RAM, zram and swap on one page.
