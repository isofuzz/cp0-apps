---
title: Files and permissions
sub: One tree, nine bits, and the programs that run as root
apps: terminal
see: linux-shell, privileges, storage, device-hardening
facts:
  Root: /, one tree for every disk
  Bits: r=4 w=2 x=1, for owner, group, other
  Special: setuid 4000, setgid 2000, sticky 1000
  umask: bits taken away from every new file
  Standard: Filesystem Hierarchy Standard 3.0 (2015)
---
A Linux system keeps everything in a single tree of directories that starts at `/`. A second disk or a USB stick gets no drive letter; it is *mounted* on a directory and its files appear there. Each file in the tree carries an owner, a group and a short row of permission bits, and those few bits decide most of who may read, change or run what.

## One tree

The layout follows the Filesystem Hierarchy Standard, published in its version 3.0 by the Linux Foundation in 2015:

- `/etc` holds system configuration, almost all of it plain text.
- `/home` holds each user's files.
- `/usr` holds installed programs and libraries, `/usr/bin` the commands.
- `/var` holds data that changes, such as logs and caches.
- `/tmp` is scratch space that anyone may write to.
- `/boot/firmware` on a Raspberry Pi is the small FAT partition with the firmware, `config.txt` and the kernel.

Three more are not on the card at all. `/proc` and `/sys` are views of the running kernel, generated as they are read, and `/dev` holds *device nodes*, files that stand for hardware.

## Everything is a file

Unix treated devices as files from its first versions, and Linux extends the idea to the state of the kernel, so the same tools that read text also read hardware. The temperature sensor in the processor is a one-line file, in thousandths of a degree:

```
$ cat /sys/class/thermal/\
thermal_zone0/temp
47236
```

An I²C bus is a device node whose permissions say who may use it:

```
$ ls -l /dev/i2c-1
crw-rw---- 1 root i2c 89, 1 ...
```

The `c` marks a character device, and `89, 1` are the major and minor numbers the kernel uses to find the driver. Members of the group `i2c` may read and write it, which is how an ordinary account talks to sensors without root.

A file may have several names. A *hard link*, made with `ln`, is a second name for the same data, which survives until the last name is removed. A *symbolic link*, made with `ln -s`, is a tiny file holding a path, shown by `ls -l` as `name -> target`.

## Permission bits

`ls -l` prints the bits as ten characters:

```
-rwxr-xr-x
|\_/\_/\_/
| |  |  other users
| |  group
| owner
file type
```

The first character is the type: `-` for an ordinary file, `d` for a directory, `l` for a symbolic link. For a file, `r` allows reading, `w` writing and `x` running it as a program. For a directory, `r` allows listing names, `w` creating and deleting entries, and `x` entering it at all. Each group of three is also a digit, adding 4 for `r`, 2 for `w` and 1 for `x`, so `chmod 640 notes.txt` gives the owner read and write, the group read, and everyone else nothing. The account database shows the idea at work:

```
$ stat -c '%a %U:%G %n' \
    /etc/passwd /etc/shadow
644 root:root /etc/passwd
640 root:shadow /etc/shadow
```

Anyone may read the list of accounts, but only root and the `shadow` group may read the password hashes. OpenSSH enforces the same care on its own: it refuses to use a private key that other users can read, so keys live at mode 600 in a directory at 700.

A program creating a file asks for 666 (777 for a directory) and the *umask* takes bits away. The traditional umask 022 removes write for group and others, giving 644 files. Debian gives each user a private group of the same name, so the gentler 002 is common, and 077 keeps a directory of secrets private to its owner:

```
$ umask
0002
$ umask 077; touch key.txt
$ ls -l key.txt
-rw------- 1 user user 0 ...
```

## Setuid and the audit

Three more bits sit above the nine. *Setuid* (4000) makes a program run as the file's owner instead of the person who started it. That is how `passwd` lets an ordinary user change their own password: the program runs as root for long enough to write `/etc/shadow`. Dennis Ritchie filed a patent on the mechanism at Bell Labs in 1973; it was granted in 1979. *Setgid* (2000) does the same with the group, and on a directory makes new files inherit the directory's group. The *sticky* bit (1000) on a directory lets only a file's owner delete it, which is what makes the shared `/tmp` safe:

```
$ ls -ld /tmp
drwxrwxrwt 11 root root ... /tmp
$ ls -l /usr/bin/passwd
-rwsr-xr-x 1 root root 142424
  Nov 17 05:10 /usr/bin/passwd
```

Every setuid-root program is root code that any user may start with arguments of their choosing, and so a possible way up. In January 2022 Qualys disclosed PwnKit (CVE-2021-4034), a memory bug in the setuid `pkexec` that had been present since 2009 and gave any local user a root shell. Listing these programs is one of the first steps in auditing a machine:

```
$ find / -xdev -perm -4000 \
    -type f 2>/dev/null
/usr/bin/su
/usr/bin/sudo
/usr/bin/passwd
/usr/bin/mount
/usr/bin/pkexec
...
```

`-perm -4000` matches files with at least the setuid bit; `-perm -2000` finds setgid and `-perm -0002` world-writable files. A list saved after installation and compared with `diff` after each update makes a new entry stand out. Programs that are not needed can lose the bit with `chmod u-s`, and partitions that hold only data can be mounted `nosuid`, which makes the kernel ignore the bit there (see the chapter on storage). The kernel guards shared directories as well. With `fs.protected_symlinks` on (added in Linux 3.6, enabled by systemd's defaults), a root program will not follow a symbolic link that another user planted in `/tmp`, which ends the old trick of a link there pointing at `/etc/passwd`.

## Try it

Open the `terminal` app.

1. Run `ls -ld / /tmp ~`. `/tmp` ends in `t`, the sticky bit, and the home directory belongs to the account.
2. Run `stat -c '%a %n' /etc/passwd /etc/shadow`. Then try `cat /etc/shadow` and note the `Permission denied`.
3. Run `umask`, create a file with `touch test.txt`, and check its mode with `ls -l test.txt`. Work out how 666 and the umask produced it, then `rm test.txt`.
4. Run the audit and save it: `find / -xdev -perm -4000 -type f 2>/dev/null > ~/suid.txt`, then `wc -l ~/suid.txt`. For an unfamiliar name, `dpkg -S` and its path names the package that installed it.

After the next system update, run the same `find` into `~/suid2.txt` and compare the two files with `diff ~/suid.txt ~/suid2.txt`.
