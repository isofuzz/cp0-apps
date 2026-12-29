---
title: The web
sub: HTTP, cookies, and the classes of flaw that break sites
apps: webscan; curl in a terminal
see: tls, passwords-hashes, dns, cves
facts:
  Protocol: HTTP/1.1, /2, /3; text verbs over TLS
  Methods: GET, POST, PUT, DELETE
  State: cookies (HTTP is stateless)
  Top risks: OWASP Top 10 (2025)
  Practice: DVWA, OWASP Juice Shop
---
The web runs on one request-and-reply protocol. A client opens a connection, sends a request naming a method and a path, and the server sends back a status and a document.HTTP began at CERN in 1991 to fetch linked documents; it now carries whole applications, almost all inside TLS as HTTPS. The protocol stayed simple, which is part of why it is studied so often from the attacker's side.

## Requests and responses

A request has a first line, some headers and an optional body. Typed by hand into `nc`, the whole exchange is readable text. Type the first two lines and a blank line; the server replies:
```
$ nc example.com 80
GET / HTTP/1.1
Host: example.com

HTTP/1.1 200 OK
Content-Type: text/html
...
```
`GET` with a path and `Host:` names the page; the reply opens with a status code (200 success, 301 redirect, 404 missing, 500 error), then headers, then the document. `POST` carries form data in a body.

The methods have meanings. GET is meant to read without changing anything, POST to submit, PUT to replace, DELETE to remove. A site that changes data on a GET, or that trusts the method to enforce who may do what, is already in trouble.

## Cookies and sessions

HTTP is *stateless*: the server treats each request on its own and remembers nothing between them. A site that needs to know you are logged in from one page to the next adds that memory with a *cookie*. On login the server sends `Set-Cookie:` with a long random *session ID*; the browser returns it on every later request, and the server looks up who that ID belongs to. The ID is the login for the rest of the visit, so stealing it is as good as stealing the password.

That is why the flags on a cookie matter. `Secure` sends it only over HTTPS, `HttpOnly` hides it from page scripts, and `SameSite` stops other sites from causing the browser to send it. A session cookie without these is a cookie an attacker can lift or abuse.

## Classes of flaw

Most web bugs fall into a handful of families. OWASP, a security non-profit, ranks them in its *Top 10*, revised every few years; the 2025 edition keeps three classes at the centre of practice.

*Broken access control* is first on that list. It is the site letting someone reach data or actions that should not be theirs: changing the account number in a URL and seeing another user's order, or calling an admin action with an ordinary login. The fix is to check permission on the server for every request, never to rely on a hidden link or a disabled button.

*Injection* is input that the server treats as code. A login that builds its query by pasting text together:
```
SELECT * FROM users WHERE
  name = '$input'
```
is broken by typing `' OR '1'='1` as the name, so the test always passes. The cure is a *parameterised query*, which hands the input to the database as data that can never become a command. Command injection is the same flaw aimed at the system shell.

*Cross-site scripting*, or XSS, is injection aimed at other visitors: an attacker stores script in a comment or a profile, and it runs in the browser of everyone who views the page, able to read their cookies and act as them. OWASP's 2025 list folds XSS into the injection class. It is stopped by escaping or encoding everything the page echoes back, and by the cookie flags above.

## Practising safely

Real sites must not be tested without written permission, and "just looking" with these tools can itself be a crime. Deliberately vulnerable applications exist for practice. *DVWA* (Damn Vulnerable Web Application) and *OWASP Juice Shop* each ship every classic bug on purpose. They run on a separate machine with Docker, since the Zero has too little memory for it, and the Zero plays the attacker against that machine's address.

## Defences

For a site's owner the defences are concrete. Validate and parameterise every input, so injection has nothing to break out of. Check authorisation on the server for every object and every action. Set `Secure`, `HttpOnly` and `SameSite` on session cookies, and send a Content-Security-Policy header, which tells the browser which scripts may run and blocks injected ones. Keep the server and its frameworks current, since many breaks are old versions with known holes. A scanner run against your own site finds the obvious misses before anyone else does.

## Try it

`webscan` gives a web server you run a plain-language security read: it runs whatweb, sslscan, nikto and nmap against one address and grades the result. Point it only at a server you own.

1. On a separate machine, start a practice target: `docker run -d -p 8080:80 vulnerables/web-dvwa`. Note that machine's IP.
2. Open `webscan`, press `space`, and type the address (`http://<ip>:8080`). The confirm screen lists the four tools and warns that the scan sends real requests. Press `space` to run it.
3. Read the ranked findings: `!!` fix now, `!` check, `·` minor. Press `enter` on one to see what it means and how to fix it. Press `tab` for the A-to-F grade.
4. In a terminal, read just the headers:
```
$ curl -I http://<ip>:8080
HTTP/1.1 200 OK
Server: Apache/2.4.x
Set-Cookie: PHPSESSID=...; path=/
```
Note whether `Set-Cookie` carries `HttpOnly` (this one does not, a finding) and whether `Server:` names a version a lookup could match.

For the injection classes themselves, work through DVWA's own lessons from a browser on the other machine, raising its security level and watching the same input stop working once the queries are parameterised.
