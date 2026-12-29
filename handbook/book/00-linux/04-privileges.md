---
title: Privileges and the sandbox
sub: Users, root, capabilities, and the box each app runs in
apps: terminal; the sandbox holds every launched app
see: the-zero, linux-shell, monitor-mode
facts:
  Normal user: user, UID 1000
  Root: UID 0, may do anything
  sudo: run one command as root
  Capability: one slice of root's power
  Sandbox: bubblewrap, per app, per cgroup
---
Linux decides what each program may do by who is running it. Reading a sensor, opening a raw network socket or putting the Wi-Fi adapter into monitor mode are not all allowed to everyone, and the rules that draw those lines are what make the Zero both useful and safe to hand an untrusted app. This chapter is about those rules: the account that can do anything, the narrow powers below it, and the box every app is placed inside.

## Users and root

Every process runs as some user. On the Zero the account is `user`, user ID 1000, an ordinary user who owns a home directory and little else. Above it is *root*, user ID 0, the superuser, for whom the permission checks are simply skipped: root may read any file, kill any process and reconfigure any device.

Most security work needs root for a moment and should not run as root the rest of the time. `sudo` is the bridge: it runs a single command as root after checking that the account is allowed to, then drops back. `sudo whoami` prints `root` because that one command ran as the superuser; the shell around it did not.

Membership in a *group* grants narrower access without root at all. Running `id` shows that `user` belongs to `i2c`, `spi`, `gpio`, `audio`, `video`, `netdev` and others. Those memberships are why an app can read the sensors or drive a cap without being root: the group owns the device node, and the account is in the group.

## Capabilities

Full root is far more power than most tools need. Since Linux 2.2, root's authority has been split into about forty *capabilities*, each a single slice that can be granted on its own. Two matter for this book. *CAP_NET_RAW* allows opening raw and packet sockets, which is what a sniffer or a packet-crafting tool needs. *CAP_NET_ADMIN* allows reconfiguring interfaces, which is what monitor mode needs.

A capability can be attached to a program file so that anyone who runs it gains just that power. On the Zero, `getcap /usr/bin/tcpdump` reports `cap_net_admin,cap_net_raw=eip`: tcpdump can capture packets without `sudo` because it carries exactly those two capabilities and nothing more. If it were ever subverted, an attacker would gain the ability to sniff, not the whole machine. That is the principle of least privilege made concrete.

## The app sandbox

The launcher does not trust an app with the whole system. It starts every app inside a *sandbox* built with bubblewrap, the same tool Flatpak uses, and in a control group of its own. A stock app, a Store app and the device's own apps all get it the same way, without asking. Inside the sandbox the app keeps its user and its device access, but it sees only its own processes, so it cannot trace or read another app's memory; the home directory is writable but the secrets in it (`~/.ssh`, the keyring) are blanked out and the shell start-up files are read-only; and the network, camera and microphone can each be switched off per app.

One effect is central. The sandbox sets a kernel flag, *no_new_privs*, which makes `sudo` unable to raise privileges no matter what: once it is set, a later program can never gain more than the process already has. A sandboxed app therefore cannot become root even if it tries.

## Why radio apps run outside it

That flag is also why an app that genuinely needs root cannot work sandboxed. Putting the Wi-Fi adapter into monitor mode, or capturing raw frames, needs privileges the sandbox forbids. Such apps are listed by name in `/etc/gh0st/unsandboxed` and run with no sandbox at all, where they can gain the root they need. That list is deliberately short: it is the privilege boundary, so the apps on it are only the ones that cannot do their job otherwise. Apps whose tools are ordinary network clients, such as the web scanner, stay sandboxed because they never need root.

There is a middle path. An app can keep its sandbox and still run one approved capture tool through a helper that grants only `CAP_NET_RAW` and `CAP_NET_ADMIN`, after the password, so a single tool gets exactly the two powers it needs and the app gains nothing else. The careful default, on the Zero as anywhere, is to keep that list short and leave full root at the terminal.

## Try it

Open the `terminal` app. These commands show the layers without changing anything.

1. See the two identities: `whoami` prints `user`; `sudo whoami` prints `root`. The same command, run as two different users.
2. List the group memberships that grant device access without root: `id`. Note `spi`, `i2c`, `gpio` and `netdev`.
3. Read the capabilities on the packet sniffer: `getcap /usr/bin/tcpdump`. The `cap_net_raw` there is why it captures as an ordinary user.
4. Print the current shell's own capabilities: `getpcaps $$`. An ordinary shell has none; it asks `sudo` when it needs them.
5. Read the privilege boundary itself: `cat /etc/gh0st/unsandboxed`. Every name on it is an app allowed to run outside the sandbox, and the list is short on purpose.
