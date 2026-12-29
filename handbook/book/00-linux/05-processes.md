---
title: Processes and memory
sub: PIDs, signals, and what happens when RAM runs out
apps: terminal, status
see: linux-shell, systemd, storage, the-zero
facts:
  PID 1: first process, started by the kernel
  Signals: TERM (15) asks, KILL (9) forces
  Nice: −20 largest share of CPU, 19 smallest
  PSI: /proc/pressure/, since Linux 4.20 (2018)
  Earlyoom: acts at 10% memory and 10% swap free
---
A *process* is a running program together with everything the kernel keeps for it: its memory, its open files, the account it runs as, and a number, the process ID or PID. A new process is made by copying an existing one with the `fork` system call, and the copy then loads a different program with `exec`. So every process has a parent, and the family tree goes back to PID 1, which the kernel starts at the end of boot and which adopts any process whose parent has died.

## Signals

Processes are told things through *signals*, small numbered messages from the kernel or another process. A program can catch most of them and choose what to do.

- `SIGINT` (2) is what Ctrl then C sends to the program in the foreground.
- `SIGTERM` (15) asks a program to finish up and exit. It is what `kill` sends by default.
- `SIGKILL` (9) cannot be caught. The kernel removes the process at once.
- `SIGSTOP` and `SIGCONT` freeze a process and wake it again.

`kill -9` is the last resort rather than the first, because a killed program gets no chance to flush its buffers, delete its lock files or close a database cleanly. `ps` lists processes with whatever columns are asked for, here the nice value and two memory sizes in kilobytes, explained below:

```
$ ps -eo pid,ni,vsz,rss,comm
  PID  NI    VSZ   RSS COMMAND
    1   0  23960 10112 systemd
  232 -20   2716  1920 earlyoom
  812   0  98436 31240 python3
...
```

## Scheduling and nice

The Zero has four cores and many more processes that want one. The kernel's scheduler shares them out, weighting each process by its *nice* value, from −20 (the largest share) to 19 (the smallest), default 0. An ordinary user may only make a process nicer: `nice -n 10 make` starts a build at low priority, and `renice` changes a running one. Lowering it needs root. A memory watchdog such as earlyoom usually runs at −20, so that it still gets the processor on a machine that is struggling.

`top` shows the result live. Its first line carries the *load average* over one, five and fifteen minutes: the number of processes running or waiting to run. On four cores a load of 4 means fully busy. Linux also counts processes stuck waiting for the disk, so a slow SD card raises the load even when the processor is idle.

## Where the memory goes

`ps` reports two sizes for each process. VSZ, the virtual size, counts everything mapped, including shared libraries and memory reserved but never touched. RSS, the resident set, counts the pages actually in RAM. Shared libraries are counted in every process that uses them, so the RSS column adds up to more than the machine has.

```
$ free -m
        total  used  free  avail
Mem:      414   175   176    238
Swap:     206    29   177
```

The kernel fills spare RAM with the *page cache*: copies of recently read files, kept in case they are wanted again and dropped as soon as the space is needed. That is why the figure to watch is `avail`, not `free`. When memory is short, pages that belong to no file can be moved out to *swap*. Swap on an SD card is slow and wears the card, so small systems often use *zram* instead, a swap device inside RAM that compresses what is put in it:

```
$ zramctl -o NAME,DATA,COMPR,TOTAL
NAME        DATA COMPR TOTAL
/dev/zram0 25.4M  4.6M  7.7M
```

Here 25 MB of swapped-out memory costs under 8 MB of real RAM.

## Running out

A 414 MB machine that runs out of memory usually does not crash. It slows almost to a stop, often for minutes, because program code is also page cache: the instructions of every running program are pages of files on the card, and they are clean, so the kernel can drop them to free space. Each program then faults its own code back in from the card the moment it runs, the kernel drops it again for the next one, and the machine spends its time reading the same few megabytes over and over. This is *thrashing*: the screen freezes and SSH times out.

The kernel's *OOM killer* (out of memory) acts only when reclaim fails outright, and while dropping code still frees a few pages, it does not. When the killer does act, it picks the process with the highest `oom_score`, mostly its memory use, adjusted by `oom_score_adj` from −1000 (never) to 1000 (first), and leaves a line in the kernel log:

```
$ sudo dmesg | grep -i killed
Out of memory: Killed process 812
(python3) total-vm:...
```

Pressure Stall Information, added by Johannes Weiner in Linux 4.20, measures the stall directly. It reports the share of time in which tasks were waiting on memory, averaged over 10, 60 and 300 seconds. `some` means at least one task was stalled, `full` means all of them were:

```
$ cat /proc/pressure/memory
some avg10=0.02 avg60=0.61 ...
full avg10=0.02 avg60=0.60 ...
```

Raspberry Pi kernels build PSI in but leave it off; `psi=1` on the kernel command line turns it on (see the chapter on boot).

The fix is to act before the kernel does. *earlyoom*, written by Jakob Unterwurzacher, checks memory several times a second and sends `SIGTERM` to the process with the highest `oom_score` when both available memory and free swap fall below 10%, and `SIGKILL` below 5%. *systemd-oomd* works from PSI instead and kills a whole control group whose pressure stays too high; Fedora and Ubuntu enable it by default. Memory exhaustion is also a denial-of-service attack when someone feeds a program a huge input; a `MemoryMax=` limit on a service (see the chapter on systemd) keeps one program from taking the machine down with it.

## Try it

Open the `terminal` app.

1. Run `top`. Press `M` (Shift and `m`) to sort by memory and `P` to sort by processor. Read the load average on the first line, then quit with `q`.
2. Run `free -m` and `zramctl`. Compare `free` with `avail`, and the DATA and TOTAL columns of zram.
3. Run `cat /proc/pressure/memory`. On an idle machine the averages are near zero. Open a heavy app, come back and read it again.
4. Start a harmless process with `sleep 600 &`. The shell prints its PID. Freeze it with `kill -STOP` and that PID, look at its state with `ps -o pid,stat,comm` (a `T` means stopped), then end it with `kill` and the PID.
5. Run `systemctl status earlyoom` to see the watchdog and its thresholds, then open the `status` app and press `2` for the **compute** page, whose **ram**, **zram** and **swap** bars are the same numbers drawn as meters.
