---
title: TLS
sub: The handshake behind HTTPS, and what it still gives away
apps: openssl in a terminal; webscan for a server you run
see: mitm, web, dns, vpn
facts:
  Standard: TLS 1.3, RFC 8446 (August 2018)
  Handshake: one round trip; 0-RTT optional
  Ciphers: AES-GCM, ChaCha20-Poly1305
  Port: 443 for HTTPS
  Cert life: at most 200 days from March 2026
---
Transport Layer Security is the protocol that turns HTTP into HTTPS, and it also protects mail between servers, DNS over TLS and most app traffic on a phone. It runs on top of TCP and promises two things: nobody on the path can read or alter the bytes, and the server at the far end holds the private key for the name the client asked for.

TLS began as SSL at Netscape in the mid-1990s and became TLS 1.0 at the IETF in 1999. TLS 1.3, published in 2018, removed most of the options that two decades of attacks had exploited.

## The handshake

A TLS 1.3 connection starts with the client's *ClientHello*. It lists the cipher suites the client supports, carries a random value, and includes a *key share*: a fresh public key on an elliptic curve, usually X25519. The server answers with a *ServerHello* and its own key share. Each side now combines its private key with the other's public key and arrives at the same secret, which never crossed the wire.

![TLS 1.3: one round trip, then everything is encrypted](tls-handshake.png)

From that point the handshake itself is encrypted. The server sends its certificate, a signature over everything said so far made with the certificate's private key, and a *Finished* message that authenticates the whole exchange. The client checks all three and sends its own Finished. Application data can follow after a single round trip.

The key shares are thrown away after each connection. Someone who records the traffic and steals the server's private key years later still cannot decrypt it, a property called *forward secrecy*. TLS 1.2 allowed the client to encrypt the session key directly to the server's RSA key, which gave no such protection; 1.3 removed that option, along with RC4, CBC-mode ciphers and static Diffie-Hellman. Only five cipher suites remain.

The Zero has a reason to care which one is chosen. Its Cortex-A53 cores were built without the ARMv8 cryptography extensions, so AES runs in plain software. On one core OpenSSL encrypts about 25 MB/s with AES-128-GCM and about 155 MB/s with ChaCha20-Poly1305, a cipher made only of additions, rotations and XORs, designed to be fast on exactly this kind of processor.

## Certificates and CAs

A certificate binds a name to a public key. The binding is signed by a *certificate authority*, whose own certificate is signed by another, ending at a root that ships in the operating system's trust store. Debian keeps about 150 roots in `/etc/ssl/certs`. A client walks the chain from the server's certificate to one of those roots and checks the name, the dates and every signature.

Most certificates are issued after an automated check that the requester controls the domain, the method Let’s Encrypt made free in 2015. Since RFC 6962 (2013), publicly trusted certificates are also written to *Certificate Transparency* logs, public append-only records that anyone can search for certificates issued in their name. Lifetimes keep shrinking: a 2025 CA/Browser Forum vote set the maximum to 200 days from March 2026, falling to 47 days by 2029.

> In July 2011 an intruder inside the Dutch CA DigiNotar issued a certificate for every Google domain. It was used to intercept Gmail users in Iran, and it was caught because Chrome carried a built-in list of the keys Google actually used. DigiNotar was removed from every trust store and declared bankrupt that September.

## What still leaks

TLS hides content, not the fact of the conversation. The server's IP address is in every packet. The name of the site travels in plain text in the ClientHello, in the *Server Name Indication* field, because a server hosting thousands of sites needs to know which certificate to present before any keys exist. The DNS lookup that came before it is usually plain text too, and the size and timing of the packets show the shape of the traffic.

*Encrypted Client Hello*, published as RFC 9849 in March 2026, closes the SNI gap by encrypting the real ClientHello under a key the server publishes in DNS. An observer then sees only the name of the hosting provider. It works only where both browser and server support it.

## Pinning

Any of the 150 roots may sign a certificate for any name, so a single careless or compromised CA can impersonate any site. *Pinning* narrows that: a client accepts only a specific key, or keys from a specific CA, for a given server. Browsers tried letting websites declare pins through the HPKP header, then removed it (Chrome 72, Firefox 72) because one wrong pin locked a site's visitors out for months. A pinned app refuses a TLS-intercepting proxy even when the proxy's root certificate has been installed and trusted, which is how many app tests stall.

## Try it

Open the terminal. Each command makes one ordinary HTTPS connection, the same as loading a page. Lines after a `$` command are sample output.

1. Run one handshake and print a summary:
```
$ openssl s_client -brief \
    -connect example.org:443 \
    </dev/null
CONNECTION ESTABLISHED
Protocol version: TLSv1.3
Ciphersuite: TLS_AES_256_GCM_SHA384
Peer certificate: CN=example.org
Verification: OK
Negotiated ... group: X25519MLKEM768
```
2. Read it against the text. `Verification: OK` means the chain reached a root in the trust store. The group `X25519MLKEM768` is a hybrid of X25519 and the post-quantum ML-KEM, which OpenSSL 3.5 offers by default.
3. Print the chain, one subject (`s:`) and issuer (`i:`) per certificate:
```
$ openssl s_client -showcerts \
    -connect example.org:443 \
    </dev/null 2>/dev/null \
    | grep -E '^ *[0-9] s:|^ *i:'
 0 s:CN=example.org
   i:...Issuing ECC CA 3
 1 s:...Issuing ECC CA 3
   i:...Transit ECC CA R2
...
```
Each issuer is the next certificate's subject. Count the steps to the root.
4. Watch TLS and HTTP in one exchange. curl marks its notes `*`, what it sent `>` and what came back `<`:
```
$ curl -sv -o /dev/null \
    https://example.org 2>&1 \
    | grep -E 'SSL|^> GET|^< HTTP'
* SSL connection using TLSv1.3 / ...
> GET / HTTP/2
< HTTP/2 200
```
The HTTP request travels only after the TLS line: by then it is encrypted, and only the name in the SNI went out in the clear.

Adding `-ciphersuites TLS_CHACHA20_POLY1305_SHA256` to step 1 forces the cipher this chip runs fastest. On a web server you run, `webscan` checks the same ground from the other side.
