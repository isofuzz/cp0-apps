---
title: What Linux is
sub: A kernel, a distribution, and two version numbers
apps: terminal, status
see: linux-shell, boot, packages, the-zero
facts:
  Kernel: Linux, first released 17 September 1991
  Author: Linus Torvalds, University of Helsinki
  Userland: GNU tools; GNU project announced 1983
  Debian: founded 1993; 13 "trixie" August 2025
  Pi OS: Debian derivative, called Raspbian until 2020
---
The word Linux names two different things. Strictly it is a *kernel*: the program the boot firmware starts, which owns the hardware and decides which program runs on which core, how much memory each one gets and which files and devices it may touch. In everyday speech it names a whole operating system built around that kernel, with a shell, libraries, a package manager and thousands of programs. Keeping the two apart explains a good deal about how a Linux machine is updated, and why it reports two version numbers.

## The kernel

On 25 August 1991 Linus Torvalds, a 21-year-old student at the University of Helsinki, posted to the Usenet group comp.os.minix that he was writing a free operating system for 386 PCs, "just a hobby, won't be big and professional like gnu". Version 0.01 followed on 17 September. In 1992 he moved it to the GNU General Public License, which requires anyone who distributes a changed version to publish the changes, and outside developers began sending patches in large numbers.

The kernel is the only code that touches the hardware directly. A program that wants to read a file, open a socket or talk to an I²C sensor asks the kernel through a *system call*, and the kernel checks permissions, runs the right driver and hands back the result. Drivers live inside the kernel or are loaded into it as modules. A new mainline version appears every nine or ten weeks, and one release a year is picked as a long-term branch that receives fixes for several years.

## GNU and the distribution

The commands used at a Linux prompt mostly did not come from Torvalds. Richard Stallman announced the GNU project on 27 September 1983 to write a free Unix-like system, and by 1991 it had a compiler (GCC), a shell (Bash), a C library and the core utilities such as `ls`, `cp` and `cat`. Its own kernel, the Hurd, was unfinished. Linux filled that gap, which is why Debian calls its system Debian GNU/Linux.

A *distribution* gathers a kernel, the GNU tools and everything else into one tested set, with an installer, a package manager, default settings and a security team that ships fixes. Ian Murdock announced Debian on 16 August 1993; the name joins his own with that of his then girlfriend, Debra. Debian makes a stable release about every two years, each named after a character from Toy Story. Debian 13 "trixie" came out on 9 August 2025, with full security support until August 2028 and long-term support until June 2030. The development branch is always called sid.

Raspberry Pi OS began in July 2012 as Raspbian, built by Mike Thompson and Peter Green, who recompiled all of Debian for the original Pi's ARMv6 processor because Debian's own ARM port needed a newer chip. The official image was renamed Raspberry Pi OS in May 2020. The 64-bit edition uses Debian's arm64 packages unchanged and adds a Raspberry Pi repository on top for the kernel, the boot firmware and Pi-specific tools such as `vcgencmd`. A system like this, Debian underneath with another project's packages layered over it, is called a *derivative*.

## Two version numbers

`uname` reports on the running kernel:

```
$ uname -a
Linux cardputer-zero 6.18.60+rpt-
rpi-v8 #1 SMP PREEMPT Debian
1:6.18.60-1+rpt1 (2026-11-03)
aarch64 GNU/Linux
```

The fields are the kernel name, the hostname, the release (`6.18.60`, with `rpt-rpi-v8` marking Raspberry Pi's 64-bit build), the build string and date, and the processor architecture, `aarch64` for 64-bit Arm. The distribution is described in a text file:

```
$ cat /etc/os-release
PRETTY_NAME="Debian GNU/Linux 13
 (trixie)"
NAME="Debian GNU/Linux"
VERSION_ID="13"
VERSION_CODENAME=trixie
ID=debian
...
```

The two numbers move separately. Debian 13 ships kernel 6.12, but a Pi runs whatever kernel the Raspberry Pi repository provides, here 6.18. The kernel number says which drivers and kernel fixes are present; the distribution number says which libraries and tools are installed and which security team looks after them. A security advisory belongs to one side or the other. A flaw in a network driver is fixed by a new kernel package, and a flaw in OpenSSL by a library update, whatever kernel is running.

There is one trap. A new kernel package is only a file on disk until the machine reboots, and until then the old kernel keeps running with its old bugs. Several kernels can be installed at once, each with its own directory of modules:

```
$ ls /lib/modules
6.12.119+rpt-rpi-v8
6.18.60+rpt-rpi-v8
$ uname -r
6.18.60+rpt-rpi-v8
```

Comparing the newest directory with `uname -r` is a quick check that a kernel update has actually taken effect.

## Try it

Open the `terminal` app.

1. Run `uname -a`, then `uname -r` and `uname -m`. The last two pick out the kernel release and the architecture.
2. Run `cat /etc/os-release`, then `cat /etc/debian_version`. The second gives the point release, such as `13.8`, which changes every couple of months as fixes accumulate.
3. Run `cat /proc/version`. It shows the same kernel string plus the compiler that built it, read straight from the running kernel rather than from a file on the card.
4. Run `ls /lib/modules` and compare with `uname -r`. If the newest directory is not the running one, a reboot is pending.
5. Open the `status` app and press `5` for the **system** page. Its **kernel** and **os** rows are the same two version numbers, side by side.
