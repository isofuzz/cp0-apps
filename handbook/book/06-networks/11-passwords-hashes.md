---
title: Passwords and hashes
sub: How passwords are stored, cracked, and made hard to crack
apps: passrecover; hashcat and john in a terminal
see: tls, cracking-wpa, web
facts:
  Store: a one-way hash, never the password
  Fast hashes: MD5, SHA-1, NTLM
  Slow hashes: bcrypt, scrypt, Argon2
  Salt: a unique random value per password
  Zero vs GPU: millions/s vs billions/s
---
A system that checks passwords should never keep them. It keeps a *hash*: the output of a one-way function that is easy to compute forwards and infeasible to reverse. At sign-up the system hashes the password and stores the result; at login it hashes what was typed and compares. The stored value reveals nothing directly, and the point of this chapter is how much work it still takes to get the password back from it, and how a defender makes that work hopeless.

## Hashing is not encryption

Encryption is reversible: with the key, the ciphertext becomes the plaintext again. A hash has no key and no inverse. Nobody, including the system that made it, can turn a hash back into the password. The only way back is to guess: hash a candidate, compare it with the stored hash, and repeat. This is *cracking*, and it is the same move as the offline attack on a Wi-Fi handshake, pointed at a stolen password database.

Cracking works because people choose guessable passwords and because a stolen database gives the attacker unlimited offline attempts with no lockout and no network. Everything a defender does is aimed at making each guess cost more, or making the right guess unlikely to be tried.

## Salts

If two users share a password, a plain hash stores the same value for both, and an attacker who cracks one has cracked both. Worse, an attacker can precompute the hashes of millions of common passwords once, as a lookup table, and match a whole database against it in an instant.

A *salt* defeats this. It is a unique random value stored beside each hash and mixed in before hashing, so the same password hashes differently for every user. The same word with two salts gives two unrelated results:
```
$ openssl passwd -6 -salt aa pass
$6$aa$y8Ql...kGptH0
$ openssl passwd -6 -salt bb pass
$6$bb$Rf9c...mWsN3/
```
The `$6$` names the algorithm, `aa` is the salt, the rest is the hash. Precomputed tables become useless, because the attacker needs a separate table per salt. Salts are not secret; they only have to be unique.

## Fast hashes and slow hashes

The hash's speed is the battleground. MD5, SHA-1 and Windows NTLM were built to be fast, which is a virtue for checksums and a disaster for passwords: fast to verify means fast to guess. A graphics card runs the same hash across thousands of small cores at once. On one RTX 4090, hashcat computes about 164 billion MD5 and about 289 billion NTLM hashes a second.

![Guesses per second, log scale: each gridline is 1000x the one before](passwords-hashes-rates.png)

The defence is a hash designed to be slow. *bcrypt* (1999), *scrypt* (2009) and *Argon2*, which won the Password Hashing Competition in 2015, take a tunable amount of work per guess, and scrypt and Argon2 also take tunable memory, which a GPU cannot parallelise cheaply. In Python, the fast hash is instant and bcrypt is deliberately not:
```
>>> import hashlib, bcrypt
>>> hashlib.sha256(b"pass")\
...   .hexdigest()[:12]
'd74ff0ee8da3'
>>> bcrypt.hashpw(b"pass",
...   bcrypt.gensalt(12))[:16]
b'$2b$12$sQuPQaHL'
```
The `12` is the work factor: each step up doubles the cost. The RTX 4090 that does 164 billion MD5 a second manages about 184 thousand bcrypt at its lowest setting, and real deployments set it higher. OWASP's current guidance is Argon2id with 19 MiB of memory, or bcrypt at work factor 10 or more.

## Guessing strategies

An attacker rarely tries every string. A *dictionary* attack runs a wordlist, such as `rockyou.txt`, the 14,344,391 passwords that leaked in plain text from the 2009 breach of a company called RockYou, sorted so common ones come first. *Rules* mutate each word the way people do: a capital at the front, a digit at the end, letters swapped for lookalikes. A *mask* attack enumerates a known shape, such as every eight-character string of lowercase-then-digits. A targeted list built from words about the victim beats a generic one.

## Why the Zero is slow, and what that teaches

The Zero's four Cortex-A53 cores, with no hardware crypto instructions, hash a few million MD5 candidates a second, comparable to its measured single-core rate of 5.8 million. That is enough to find a weak password near the top of a wordlist as a demonstration, and hopeless against anything more. The sensible split is to try a short list on the Zero and run a long one on a GPU machine.

The same arithmetic is the defence everyone can use. A long, genuinely random passphrase, or several unrelated words, never appears in a wordlist, so the dictionary has nothing to try, and the number of possibilities is too large for even a GPU to exhaust before the sun burns out. Length and unpredictability beat cleverness. On top of that, a unique password per site means one cracked hash opens one account, and multi-factor authentication means a cracked password alone opens none.

## Try it

`passrecover` cracks a file or hash you own and forgot, using the local `hashcat` and `john` against the lists in `~/wordlists`. First make a hash to practise on, in the terminal, so the answer is honest.

1. Hash a word you choose: `echo -n sunshine | md5sum`. Save the hash to a file: `echo <hash> > ~/myhash.txt`.
2. Open `passrecover`, choose **crack a hash**, and pick the file. Choose the mode **MD5 (0)**, then pick **fast.txt**. It cracks in seconds and shows the password.
3. Repeat with a word that is not in any wordlist, such as three random words joined together. Pick **rockyou.txt** this time; the app warns it is slow on this CPU. Let it run, then stop it with `esc`. It reports not found, which is the point: an unpredictable passphrase is not in the list.
4. Compare the cost of a slow hash. In the terminal, make a sha512crypt hash of the same word: `openssl passwd -6 sunshine`. Save it to a file, open `passrecover`, choose **crack a hash**, pick the mode **sha512crypt (1800)** and the same **fast.txt**. It still finds `sunshine`, but visibly slower: the 5000 rounds inside sha512crypt are the cost that MD5 does not charge.

To see the defender's side, pick a genuinely random passphrase for real use and note that nothing short of its full length would ever surface in a wordlist. That length, plus a unique password per site, is the whole defence.
