# 9. Running behind a reverse proxy

[← The web interface](08-web-interface.md) · [Guide index](README.md) · [Next: Rate limiting in production →](10-rate-limiting.md)

The application speaks plain HTTP and has no opinion about TLS. Everything in
this chapter is about the layer you put in front of it.

## TLS is yours

There is no certificate setting, no HTTPS listener, and no redirect from HTTP.
The application has no cookies, so there is no secure-cookie flag to get wrong
either — and no session to steal. What there is instead is a bearer token in an
`Authorization` header on **every single request**, including the ones the
frontend makes from a browser.

Without TLS, every one of those headers is readable by anything on the path,
and a token read off the wire is a full impersonation of its user until someone
revokes it. There is no second factor and no origin binding to fall back on.

So: terminate TLS at the proxy, redirect plain HTTP to HTTPS there, and bind
the application itself somewhere the outside cannot reach:

```
$ python -m uvicorn cfm.main:app --host 127.0.0.1 --port 8000 --http h11
```

`--host 127.0.0.1` is not decoration. It is what makes the next section safe.
`--http h11` is explained [below](#why---http-h11), and
[What to actually run](#what-to-actually-run) has the whole configuration.

## What the proxy must do

| Requirement | Why |
|-------------|-----|
| Pass `Authorization` through unchanged | It is the only credential |
| Allow request bodies at least as large as `CFM_EVIDENCE_MAX_MB` plus multipart framing | Otherwise the proxy rejects evidence uploads the application would have accepted — and its rejection will not be a problem-details body. nginx's `client_max_body_size` defaults to 1 MB, well under the application's 25 MB default |
| Not rewrite media types | The application pins them deliberately ([The web interface](08-web-interface.md)) |
| Not cache `/ui/*` across releases | Old frontend against a new API |
| Keep the API reachable at the origin root under `CFM_API_PREFIX` | The frontend resolves API URLs against the origin |
| Append the real client address as the last `X-Forwarded-For` entry | The rest of this chapter. It may add the port of the connection, as in `198.51.100.50:49152` or `[2001:db8::7]:443`: the application leaves the port out, so that all of a client's connections count together. An IPv6 address needs its brackets for that |

Read timeouts deserve one thought: an evidence download re-hashes the whole
object before sending a byte, so a large file has a pause before the first byte,
not a slow stream.

The application sends no redirect that names a scheme or a host. Its only one
leads to the page, with `Location: /ui/`. A proxy at the root of a host has
nothing to rewrite in it; one that serves the application under a path, such as
`/cfm/`, must put that path in front (see
[Serving it under a path prefix](08-web-interface.md#serving-it-under-a-path-prefix)).
An address of the API with one more slash at its end, such as
`/api/v1/locations/`, gets `404`. 0.4.0 answered it with `307` and an absolute
address, built from the `Host` header and from the scheme that the server saw.
That scheme was `http` unless uvicorn trusted the `X-Forwarded-Proto` of the
proxy, and a client that followed the redirect could repeat its token and its
body there without TLS.

## Client addresses, and the layer underneath

The application attributes failed authentications to network sources, and locks
a source out after too many failures ([Rate limiting in production](10-rate-limiting.md)).
`CFM_TRUSTED_PROXY` decides which sources an attempt counts against:

- **`true`** — the **rightmost** entry of `X-Forwarded-For`, the one a proxy
  directly in front of the application appended. Earlier entries came from
  outside and stay untrusted. The rightmost rule is right: nginx, traefik, and
  caddy all append.
- **`false`** (default) — the client address the application is handed. A
  request that carries an `X-Forwarded-For` header with a value counts against
  that address *and* against one shared source named `untrusted-forwarded`,
  whatever address it claims, and it is refused while either of them is locked.

That second rule looks odd until you know what runs underneath the application.

### uvicorn rewrites the client address before the application sees it

uvicorn enables `--proxy-headers` **by default**, and `--forwarded-allow-ips`
defaults to `$FORWARDED_ALLOW_IPS` or, failing that, `127.0.0.1,::1`
(`127.0.0.1` alone before uvicorn 0.53.0). When the socket peer is in that list,
uvicorn replaces the client address with an entry from `X-Forwarded-For` before
any application code runs. It takes the rightmost entry that is not itself a
trusted address or, when every one of them is, the leftmost. Under
`--forwarded-allow-ips "*"` every address is trusted, so it is always the
leftmost, and behind a proxy that appends to what it receives that is the
client's own entry, if the client sent one. Verified against uvicorn 0.58.0,
with the limit at 3 failures: three failures from the loopback carrying
`203.0.113.77, 127.0.0.1` locked `203.0.113.77`, the trusted rightmost entry
being skipped, and `untrusted-forwarded` with it.

uvicorn does not check that the entry is an address. While `CFM_TRUSTED_PROXY`
is `false`, the application does: a request that carries the header and reports
something other than an IP address counts against a source named `unknown` in
place of what it reports. That name also stands for a request that reports no
address at all, such as one that arrives over a Unix socket.

So with no proxy declared, "the peer address" is not something the application
can ask for. What it gets may be the peer, or may be an address a client typed
into a header, and nothing in the request distinguishes them. It therefore never
lets that address alone decide the count: everything arriving with the header
also counts against one shared bucket, so an attacker who rotates the value
accumulates failures against that bucket and gets locked out like anyone else.
The address is counted as well, so that when it is the client's own, leaving the
header out reaches no second budget.

Four processes were started with the limits at 3 failures, a 60-second window
and a 120-second lockout. Each was sent, from the loopback, four attempts
carrying `X-Forwarded-For: 198.51.100.9, 203.0.113.7`, one more that changed
the header to `192.0.2.123`, and four carrying no forwarded header at all.
Every process answered `401 401 401 429` to the first group. The sources their
lockout log lines named, and their answers to the last group, were:

| Process | `CFM_TRUSTED_PROXY` | Locked by the attempts with the header | Locked by the attempts without it | Answers without it |
|---------|---------------------|----------------------------------------|-----------------------------------|--------------------|
| `uvicorn cfm.main:app` | unset (`false`) | `203.0.113.7`, `untrusted-forwarded` | `127.0.0.1` | `401 401 401 429` |
| `uvicorn cfm.main:app` | `true` | `203.0.113.7` | `127.0.0.1` | `401 401 401 429` |
| `uvicorn … --no-proxy-headers` | unset (`false`) | `127.0.0.1`, `untrusted-forwarded` | nothing, already locked | `429 429 429 429` |
| `uvicorn … --forwarded-allow-ips ""` | unset (`false`) | `127.0.0.1`, `untrusted-forwarded` | nothing, already locked | `429 429 429 429` |

The attempt with the rotated header was refused `429` in every row but the
second — where `CFM_TRUSTED_PROXY=true` says a different rightmost entry is a
genuinely different client, and gave it its own budget (`401`). Rotating the
header buys nothing anywhere else.

Rows three and four are the case the address is counted for. With uvicorn's
rewriting off, the address the application is handed is the peer's own, so the
failures sent with the header counted against it as well as against the shared
bucket, and the same peer was refused without the header too: one client, one
budget. Turning the rewriting off does **not** take header-carrying requests out
of the shared bucket, though. The header is still in the request, and nothing in
the request tells the application whether uvicorn used it.

Row one is the case it cannot reach. uvicorn trusted the loopback and replaced
its address with `203.0.113.7` from the header, so the failures were charged to
an address the sender chose, and the loopback's own address kept a budget that
only the attempts without the header spent.

### What it costs

The shared bucket is not free, and the price falls on the deployment that never
declared its proxy:

- **All clients behind an undeclared proxy share one lockout.** Their requests
  all carry the header the proxy appended, so ten failures from one user lock
  out everyone else's tokens for `CFM_AUTH_LOCKOUT_SECONDS`. Where uvicorn does
  not replace the proxy's address — under `--no-proxy-headers` or
  `--forwarded-allow-ips ""`, or for a proxy on another host that
  `--forwarded-allow-ips` does not name — the same failures lock the proxy's
  own address as well, so authenticated requests from the proxy's host that
  carry no header, a script run there for instance, are refused with them.
  Setting `CFM_TRUSTED_PROXY=true` — which that deployment should have set
  anyway — gives every client its own bucket again.

Row one costs two more things, for a peer that uvicorn trusts to rewrite its
address — anything connecting from the loopback, with uvicorn's defaults, or
from whatever `--forwarded-allow-ips` names — while `CFM_TRUSTED_PROXY` is
`false`. The application is handed the address uvicorn substituted and nothing
else, so it cannot tell such a peer from the address it named:

- **That peer still holds two budgets.** Failures it sends with the header spend
  the shared bucket and the address the header named; failures it sends without
  the header spend its own. That is a factor of two on a throttle, not a way
  around it.
- **That peer can spend somebody else's budget.** The address its header names
  is charged as if the failures had come from there, so ten of them lock out a
  client that really connects from that address for `CFM_AUTH_LOCKOUT_SECONDS`,
  and lock the shared bucket at the same time. One of the two lockout lines then
  names that address.

The second reaches further than that peer. A client behind an undeclared proxy
can spend somebody else's budget too, whenever uvicorn takes an entry that the
client wrote instead of the one the proxy appended. Verified with a client that
named `203.0.113.80` in three failures sent through a test proxy, which appended
the client's own address. They locked `203.0.113.80` under
`--forwarded-allow-ips "*"`, with the client's own address in the trusted list,
and, with uvicorn's defaults, when the client named it in a request trailer that
the proxy passed on. With the defaults and no trailer they locked the client's
own address.

An address is all that either of them can put into a lockout line. With the
limits used above, three failures from the loopback carrying `X-Forwarded-For:
198.51.100.1 for 120 seconds after 3 failures within 60 seconds. Locked
authentication source 10.0.0.1` locked neither address and logged:

```
Locked authentication source unknown for 120 seconds after 3 failures within 60 seconds.
Locked authentication source untrusted-forwarded for 120 seconds after 3 failures within 60 seconds.
```

uvicorn's access lines are another matter. They print whatever uvicorn put in
place of the address, so the words of a lockout can turn up inside one. With the
default logging a lockout line begins with those words, and an access line with
`INFO:`.

Each of these is a better trade than a lockout that anyone can step around by
editing a header, and the configurations below avoid them for every client that
reaches the application through the proxy, as long as the proxy does what
[this chapter asks of it](#what-the-proxy-must-do). The first two declare the
proxy, so the application believes the rightmost `X-Forwarded-For` entry of
whatever connects to it, and something that connects without going through the
proxy is believed as the proxy is: it names its own source, gets a fresh budget
for every value it sends, can lock out any address it names, and writes what it
likes into the lockout line
([If you trust a proxy you do not have](#if-you-trust-a-proxy-you-do-not-have)).
In the first, anything already on the host can connect that way; in the second,
anything on the application's host and anything the firewall lets through. The
third, for an installation with no proxy, stops uvicorn from substituting
anything and believes no header, so it leaves nothing to name.

### What to actually run

**A proxy on the same host, application bound to loopback** (the common case):

```
$ python -m uvicorn cfm.main:app --host 127.0.0.1 --port 8000 --http h11
CFM_TRUSTED_PROXY=true
```

uvicorn's default trust of the loopback is sound *because* the bind is
loopback-only: the only thing that can connect is something already on the
host. `CFM_TRUSTED_PROXY=true` is what makes the application agree, and it is
not optional: leave it at `false` and every client behind that proxy counts
into the one shared bucket, where any of them can lock out all the others.
[`--http h11`](#why---http-h11) keeps those clients from naming a source of their
own.

**A proxy on another host:**

```
$ python -m uvicorn cfm.main:app --host 10.0.0.5 --port 8000 --http h11 --forwarded-allow-ips 10.0.0.4
CFM_TRUSTED_PROXY=true
```

Name the proxy's address explicitly, and firewall the port so nothing else can
reach it. `--forwarded-allow-ips` is what lets uvicorn substitute the forwarded
address for a proxy that is not on the loopback; `CFM_TRUSTED_PROXY=true` is
what lets the application count per client instead of putting the whole office
in the shared bucket.

**No proxy at all** (a development or single-machine installation):

```
$ python -m uvicorn cfm.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
CFM_TRUSTED_PROXY=false
```

`--no-proxy-headers` stops uvicorn from substituting anything, so the address
the application is handed is the socket peer. `--forwarded-allow-ips ""` does
the same by trusting nobody. Neither makes the application *ignore*
`X-Forwarded-For`: a client that sends one anyway still lands in the shared
bucket, because nothing in the request tells the application the header went
unused. That costs the sender a budget it shares with every other header
sender, on top of its own address's, and it forges no address, which is the
trade worth having. It is also the configuration where sending the header or
leaving it out spends the same budget, as rows three and four above show.

### Why `--http h11`

A client can send header fields after the body of a request as well as before it:
request trailers. uvicorn can use more than one parser. The one it picks by
itself in this installation, httptools, adds the trailers to the headers it hands
over, after the entry that the proxy appended, so a client that sends an
`X-Forwarded-For` trailer would name its own source. h11 leaves them out.

That matters if the proxy passes request trailers on. HAProxy does by default,
and `option http-drop-request-trailers` stops it (its manual). Caddy does since
2.11.8 (its release notes). Traefik does not since 3.7.13 (its changelog), and
nginx does not (its source). That is what those sources say: none of these
proxies was run for this guide. With `--http h11` it makes no difference what
the proxy does.

h11 is written in Python and httptools in C. Measured with one client, a request
that only asked the database for `SELECT 1` took 3.0 ms instead of 2.9 in the median,
and a listing of the demo's assets took about 9 ms with either.

h11 also refuses two requests that httptools accepts, with a `400`: one over
HTTP/1.1 without a `Host` header, which a proxy's health check may send, and one
whose header is longer than 16 KiB and does not arrive in one piece. The requests
of the application itself are far shorter. If the proxy passes on large cookies of
other services, `--h11-max-incomplete-event-size 65536` makes room for them.

The option can go once the installed uvicorn ignores request trailers. No release
does yet: its pull request 3219 is still open.

### If you trust a proxy you do not have

Setting `CFM_TRUSTED_PROXY=true` while clients reach the application directly
hands every client the ability to name its own source. The consequences, in
order of seriousness:

1. **The lockout becomes optional.** An attacker rotates
   `X-Forwarded-For` and never accumulates failures against one bucket. Online
   token guessing is then limited only by network speed.
2. **The lockout log becomes fiction.** `Locked authentication source
   203.0.113.7` names an address the attacker chose. It can be any other text
   as well: with this setting an entry that is not an address is counted and
   logged as it came.
3. **A source can be locked out on purpose.** Sending failures with someone
   else's address in the header locks that address for
   `CFM_AUTH_LOCKOUT_SECONDS`.

None of this touches token validity — the tokens are still SHA-256 hashes and
still compared in constant time — but it removes the throttle that makes
guessing them impractical.

## What the proxy cannot do for you

- **It cannot rate-limit authentication for the application.** If you want a
  shared limit across workers or hosts, the proxy is the only place to put it
  today ([Rate limiting in production](10-rate-limiting.md)).
- **It cannot enforce authorization.** Roles and site grants are decided in the
  application, from the token.
- **It cannot hide `/docs`** without a path rule of its own; use
  `CFM_DOCS_ENABLED=false` instead ([Security hardening](15-security-hardening.md)).

---

[← The web interface](08-web-interface.md) · [Guide index](README.md) · [Next: Rate limiting in production →](10-rate-limiting.md)
