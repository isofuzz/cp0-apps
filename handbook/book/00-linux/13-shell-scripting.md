---
title: Shell scripting
sub: Turning a typed command into a tool that runs itself
apps: terminal, status
see: linux-shell, systemd, processes, troubleshooting
facts:
  Shebang: first line, names the interpreter
  /bin/sh: dash on Debian; bash is /bin/bash
  Exit code: 0 success, 1–255 failure, in $?
  Strict mode: set -euo pipefail
  Schedule: systemd timer or a crontab line
---
A shell script is a text file of commands that the shell runs in order, exactly as if they had been typed. The language grew out of the Bourne shell, written by Stephen Bourne at Bell Labs for Version 7 Unix in 1979, and today usually means bash, the GNU project's rewrite from 1989. A script is the cheapest way to make a machine do something regularly and the same way every time, and its mistakes tend to be small, quiet and destructive, which is why the rules below are worth knowing.

## A script file

```
#!/bin/bash
# hello: who and how long up
echo "hello from $(hostname)"
uptime -p
```

The first line is the *shebang*. When the file is executed, the kernel reads its first two bytes, sees `#!`, and runs the program named after them with the file as its argument; Dennis Ritchie added the mechanism to Unix in 1980. On Debian `/bin/sh` is dash, a small fast shell that implements only the POSIX language, so a script that uses bash features has to name `/bin/bash`. `chmod +x hello` marks the file executable and `./hello` runs it. The `$( )` is *command substitution*: the command inside runs and its output is pasted into the line.

## Variables and quoting

A variable is set with no spaces around the `=` and read with a `$`:

```
dir="field logs"
ls $dir      # two arguments
ls "$dir"    # one argument
```

An unquoted expansion is split on spaces and then expanded as a filename pattern, so a value with a space or a `*` in it becomes several words. The usual rule is to put double quotes around every expansion. An empty variable is the other trap. In 2015 the Steam client for Linux shipped a script containing `rm -rf "$STEAMROOT/"*`; when `STEAMROOT` came out empty, the line became `rm -rf /*` and deleted users' files. Writing `"${STEAMROOT:?}"` aborts the script when the variable is empty or unset.

## Exit codes and control

Every command ends with an *exit code*, 0 for success and 1 to 255 for kinds of failure, left in `$?`. `if` runs a command and branches on that code; `[[ … ]]` is itself a command that succeeds when its test is true.

```
if ping -c1 -W2 9.9.9.9 \
     > /dev/null; then
  echo online
else
  echo offline
fi

for f in ~/logs/*.csv; do
  wc -l "$f"
done

while read -r line; do
  echo "got: $line"
done < /etc/hostname
```

A function groups commands under a name. Inside it, `$1` and `$2` are its arguments and `$*` is all of them joined into one string:

```
log() { echo "$(date +%T) $*" >&2; }
log "starting"
```

By default a script carries on after a failed command, which turns one error into many. Three options change that. `set -e` stops at the first command that fails, `set -u` treats an unset variable as an error, and `set -o pipefail` makes a pipeline fail if any stage fails, rather than just the last. Together, `set -euo pipefail` is a common first line after the shebang. It has gaps: `-e` is ignored inside an `if` test and to the left of `&&` or `||`, so it narrows the damage without removing the need to check results.

## A health logger

A script that appends a line every minute with battery charge, temperature, free memory and load turns the question "what was the machine doing before it froze" into a file. Each value comes from the kernel's own files:

```
#!/bin/bash
# health: append one CSV line
set -euo pipefail

out=~/logs/health.csv
ps=/sys/class/power_supply
tz=/sys/class/thermal/thermal_zone0
hdr=time,batt,temp_c,mem_mb,load

mkdir -p "$(dirname "$out")"
[[ -s $out ]] || echo "$hdr" > "$out"

batt=$(cat "$ps"/*/capacity \
       2> /dev/null || echo NA)
temp=$(( $(< "$tz/temp") / 1000 ))
mem=$(free -m |
      awk 'NR==2 {print $7}')
read -r load _ < /proc/loadavg
now=$(date '+%F %T')

echo "$now,$batt,$temp,$mem,$load" \
  >> "$out"
```

The `|| echo NA` keeps the script working on a board with no battery, where the pattern matches nothing and `cat` fails. `$(< file)` reads a file without starting `cat`, and `read -r load _` keeps the first field of `/proc/loadavg` and throws the rest away. Each run writes about 35 bytes, a negligible load on an SD card, whose flash wears with every write.

```
$ ~/bin/health
$ tail -2 ~/logs/health.csv
time,batt,temp_c,mem_mb,load
2026-12-22 19:04:01,87,49,242,0.41
```

## Running it on a schedule

The classic scheduler is cron, which reads one line per job: minute, hour, day, month, weekday, command. `* * * * * $HOME/bin/health`, added with `crontab -e`, runs every minute. Minimal images often leave cron out. On a systemd machine, timers are always present and log each run to the journal. A user's own units live in `~/.config/systemd/user/`:

```
# health.service
[Unit]
Description=Log battery, heat, RAM

[Service]
Type=oneshot
ExecStart=%h/bin/health
```

```
# health.timer
[Timer]
OnCalendar=minutely
AccuracySec=1s

[Install]
WantedBy=timers.target
```

`%h` expands to the home directory. Systemd normally fires a timer anywhere within a one-minute window so that wake-ups can be batched; `AccuracySec=1s` asks for the exact minute. User units run while the account's service manager does, which on a server means after `loginctl enable-linger`.

Scheduled scripts are also a classic privilege escalation. A job that root runs from a file an ordinary user can edit hands that user root at the next tick, so root's scripts belong in directories only root can write, such as `/usr/local/sbin`, with mode 755. ShellCheck, a static analyser for shell, catches most of the quoting mistakes above before they run.

## Try it

Open `terminal`.

1. Run `mkdir -p ~/bin ~/.config/systemd/user`, then `nano ~/bin/health` and type the script above. Save with Ctrl then O, quit with Ctrl then X.
2. Run `chmod +x ~/bin/health`, then `~/bin/health` and `cat ~/logs/health.csv`. One header line and one line of readings appear.
3. Trace it: `bash -x ~/bin/health` prints every line as it executes, with variables already expanded.
4. Create the two unit files with `nano`, then run `systemctl --user daemon-reload` and `systemctl --user enable --now health.timer`.
5. Run `systemctl --user list-timers` to see the next run, wait two minutes, and `tail ~/logs/health.csv`. If a run fails, `journalctl --user -u health` shows why, and `status` lists the failed unit on its system page (press `5`).

When finished, `systemctl --user disable --now health.timer` stops the logging.
