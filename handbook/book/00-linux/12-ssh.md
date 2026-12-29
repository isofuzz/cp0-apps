---
title: SSH
sub: Keys, tunnels and a login port that bots never stop trying
apps: terminal
see: linux-networking, passwords-hashes, mitm, vpn
facts:
  Port: TCP 22
  Protocol: SSH-2, RFC 4251–4254 (2006)
  Key type: Ed25519, ssh-keygen's default since 9.5
  Client: ~/.ssh/config, ~/.ssh/known_hosts
  Server: /etc/ssh/sshd_config.d/*.conf
  Origin: Tatu Ylönen, Helsinki, 1995
---
SSH, the Secure Shell, is how one Unix machine is driven from another: a remote terminal, a file copier and a general-purpose encrypted tunnel on one TCP port. Tatu Ylönen, a researcher at the Helsinki University of Technology, wrote the first version in 1995 after a password sniffer was found on the university network. It replaced telnet and rlogin, which sent every password across the wire in clear text. The implementation on nearly every Linux machine today is OpenSSH, begun by the OpenBSD developers in 1999 from the last freely licensed release.

## Two kinds of key

Every server has a *host key*, generated on first boot and kept in `/etc/ssh/`. At the first connection the client has no way to check it, so it shows a fingerprint and asks; this is called *trust on first use*. The answer is stored in `~/.ssh/known_hosts`, and from then on a different key produces a loud `REMOTE HOST IDENTIFICATION HAS CHANGED` and a refusal to continue. That warning means either a man in the middle or a reinstalled server; a freshly flashed SD card generates new host keys, so the second is common. The fingerprint is checked on the server's own screen:

```
$ ssh-keygen -lf /etc/ssh/\
ssh_host_ed25519_key.pub
256 SHA256:Qm3fT0...x9c root@zero
  (ED25519)
```

A key pair identifies the person logging in. The private key stays on the client; the public key is appended to `~/.ssh/authorized_keys` on the server. To log in, the client signs data unique to the session, so a recorded login cannot be replayed and the private key never crosses the network. A password, by contrast, is sent (encrypted) to the server, so a server that is compromised or fake learns it.

```
$ ssh-keygen -t ed25519 -C laptop
Generating public/private ed25519
  key pair.
Enter passphrase (empty for no
  passphrase):
$ ssh-copy-id zero
```

Ed25519, designed by Daniel J. Bernstein and colleagues in 2011, has 32-byte keys and fast, deterministic signatures; OpenSSH made it the default type in version 9.5 (2023) and removed DSA entirely in 10.0. The passphrase encrypts the private key file, which matters the day the disk or card holding it is lost.

## Config and the agent

`~/.ssh/config` turns long command lines into short names:

```
Host zero
  HostName 100.64.0.5
  User user
  IdentityFile ~/.ssh/id_ed25519
  IdentitiesOnly yes

Host lab-*
  ProxyJump zero
```

`ssh zero` now does the right thing, and any host named `lab-…` is reached by hopping through it. `IdentitiesOnly` stops the client from offering every key it holds, which is also a privacy setting: in 2015 Filippo Valsorda ran a demonstration server that greeted visitors by their GitHub username, matched from the public keys their clients offered unasked.

`ssh-agent` holds decrypted keys in memory so the passphrase is typed once. *Agent forwarding* (`ssh -A`) extends that agent to the remote machine, and anyone with root there can use the forwarded socket to log in elsewhere under the same identity for as long as the session lasts. `ProxyJump` reaches the same inner hosts without lending the agent to the middle one.

## Tunnels

SSH can carry other connections inside its encryption.

```
-L 8080:localhost:80 zero
  this:8080 ==ssh==> zero → :80
-R 9000:localhost:22 vps
  vps:9000 ==ssh==> this → :22
-D 1080 zero
  SOCKS proxy, exits from zero
```

`-L` reaches a web interface that listens only on the far machine's loopback. `-R` opens a port on the server that leads back to the client, which is how a box behind NAT is reached from outside. `-D` turns the server into a SOCKS proxy, so a browser's traffic leaves from the server's address.

The same features are an attacker's. A firewall that allows outbound SSH allows anything wrapped in it, and a planted device that dials out with `-R` gives its owner a way in past every inbound rule. Servers that only need shells set `AllowTcpForwarding no` and `AllowAgentForwarding no`, and outbound SSH from a network that has no use for it is worth blocking or at least logging.

## Hardening the server

Debian's `sshd_config` reads `/etc/ssh/sshd_config.d/*.conf` at its top, and sshd keeps the first value it sees for each keyword, so a drop-in file beats the main file and survives package upgrades:

```
# sshd_config.d/10-keys-only.conf
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers user
```

`sudo sshd -t` checks the syntax and `sudo sshd -T` prints the effective settings. Since OpenSSH 7.0 the default for `PermitRootLogin` has been `prohibit-password`: root may log in, but only with a key. Reloading with `sudo systemctl reload ssh` keeps open sessions alive, and an open session is the way back in if the new file is wrong.

Any SSH port on the internet is found by scanners within minutes and tried with common names and passwords around the clock. On a key-only server the guesses cannot succeed, but they fill the log:

```
$ sudo journalctl -u ssh \
  | grep -oP 'user \S+ from \K\S+' \
  | sort | uniq -c | sort -rn
    412 203.0.113.7
     38 198.51.100.23
```

fail2ban reads the same log and bans a source address in the firewall after a set number of failures; on systems that log only to the journal it needs `backend = systemd`. Since 9.8, sshd has a smaller version built in, `PerSourcePenalties`, on by default, which refuses connections from addresses that keep failing. Neither replaces patching: CVE-2024-6387, named regreSSHion by Qualys, let an unauthenticated attacker run code as root on glibc-based Linux through a race in sshd's login timeout, and affected OpenSSH 8.5p1 to 9.7p1. The strongest measure is not to expose port 22 to the internet at all and reach the machine over a VPN.

## Try it

Open `terminal` on the Zero.

1. Print the host key fingerprint with `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.
2. Run `ssh localhost`. The client has never seen this host, so it shows an ED25519 fingerprint and asks. Compare it with step 1, then answer `yes`.
3. Unless a key of this account is in `~/.ssh/authorized_keys`, the login ends with `Permission denied (publickey)`. The server never offered a password prompt: that is the drop-in at work.
4. Run `cat /etc/ssh/sshd_config.d/*.conf`, then `sudo sshd -T | grep -E 'passwordauth|permitroot|persourcepen'` to see the effective values, including the defaults nobody wrote down.
5. Run `sudo journalctl -u ssh -n 20`. Real logins appear as `Accepted publickey for …` with the key's fingerprint; the attempt from step 2 is the `Connection closed by authenticating user` line.

As an extension, from a laptop that can reach the Zero, run `ssh -D 1080 zero`, point a browser's SOCKS proxy at `localhost:1080`, and look up the browser's public address: websites now see the Zero's network.
