---
title: The Linux shell
sub: Files, processes and pipes on a 40-column screen
apps: terminal
see: the-zero, privileges, scanning
facts:
  Shell: a text conversation with the computer
  Screen: about 40 columns, 9 rows of text
  Home: /home/user, written ~
  Pipe: | joins one command's output to the next
  Stop: Ctrl then C ends a running command
---
Under the apps and the launcher, the Zero is a Debian Linux system, and a Linux system is run from a *shell*: a program that reads a typed command, runs it, and prints the result. Nearly every tool in the later parts is a command entered this way. Reading what a command prints and joining commands together is the skill that covers all of them, so it is worth meeting the shell directly.

## The terminal

The `terminal` app opens that shell on the Zero's screen. The screen is small: at a comfortable text size it shows about forty characters across and nine rows down, and output often runs wider. The terminal keeps a *scrollback*, the lines that have rolled off the top, reached with Page Up and Page Down (Fn+L and Fn+M). It can also show a program a larger fixed grid than the screen and pan across it, so a wide table is not mangled, only shown a piece at a time.

The keyboard has no punctuation keys of its own; a symbol such as the pipe `|` or the slash `/` is typed by tapping Sym and then a letter. A command that runs until stopped, like a scanner, is ended with Ctrl then C.

## Files and processes

The filesystem is a single tree that starts at `/`, the root, and branches into directories. The shell is always positioned in one of them, shown by `pwd` and changed with `cd`. The account on the Zero is `user`, and its home directory is `/home/user`, which the shell writes as the shorthand `~`. `ls` lists a directory; adding the flag `-l` makes it list one file per line with its size, owner and date. Flags are the options that change how a command behaves, and almost every command takes some.

Every running program is a *process* with a number, its PID. `ps` lists them and `top` shows them live, sorted by how much processor each uses, which matters on a machine with four slow cores and little memory. A process started in the terminal is stopped with Ctrl then C.

## Pipes

The idea that ties the shell together is the *pipe*, written `|`. It connects the output of one command to the input of the next, so small tools combine into larger ones. Doug McIlroy argued for the mechanism and Ken Thompson added it to Unix in 1973, reworking the standard tools to read from their input and write to their output so they could be chained. The style stuck: a tool that does one thing, joined to another that filters or counts.

A common pair is a command piped into `grep`, which keeps only the lines that match a pattern. `cat /etc/services | grep ssh` reduces a long file of port numbers to the few lines about SSH. Swapping `grep` for `wc -l` counts the lines instead of printing them. Output can also be sent to a file with `>`, which saves a scan or a capture for later, and `>>` adds to a file rather than replacing it.

## Reading output and getting help

Most of the work is reading what a tool prints and acting on it, calmly. Long output is paged with `less`, scrolled with the same Page keys and quit with `q`. Every tool documents its own options: the manual pages that a full Linux desktop reads with `man` are trimmed on the Zero to save card space, but each command still prints a summary when run with `--help`, which is where to look when a later chapter uses a flag like `-sV`.

That same reading is the defender's core skill. The commands that inspect a machine for trouble are the ordinary ones: `ls -l` to spot a file that should not exist, `grep` to find an address in a log, `ps` to notice a process that should not be running. Nothing exotic is needed to audit a system, only the patience to read its own output.

## Try it

Open the `terminal` app. These are the commands the later parts lean on.

1. Find where you are and what is here: `pwd`, then `ls`, then `ls -l`. The last shows the detail the plain list hides.
2. Move around: `cd /etc` then `ls`, and `cd ~` to return home. `cd ..` goes up one level.
3. Filter a file through a pipe: `cat /etc/services | grep ssh`. Ten thousand lines become the two about port 22.
4. Count instead of printing: `cat /etc/services | wc -l`. The same data, reduced to one number.
5. Save output to a file and read it back: `ls -l /etc > ~/etc-listing.txt`, then `less ~/etc-listing.txt`, quitting with `q`.

As an extension, run `ping 127.0.0.1` to ping the machine's own address, watch a few replies, and stop it with Ctrl then C. The replies confirm the network stack works before any real target is involved.
