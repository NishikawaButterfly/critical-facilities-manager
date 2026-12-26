# 10. Rate limiting in production

[← Running behind a reverse proxy](09-reverse-proxy.md) · [Guide index](README.md) · [Next: Backups →](11-backups.md)

One throttle exists, and it protects one thing: guessing a token. Nothing else
in the application is rate-limited — not reads, not writes, not uploads.

## How it behaves

`CFM_AUTH_MAX_FAILURES` failed authentications from one source within
`CFM_AUTH_FAILURE_WINDOW_SECONDS` lock that source for
`CFM_AUTH_LOCKOUT_SECONDS`. Verified with the limits set to 3 failures, a
60-second window, and a 10-second lockout:

```
failure 1: HTTP 401 auth.invalid_token
failure 2: HTTP 401 auth.invalid_token
failure 3: HTTP 401 auth.invalid_token
failure 4: HTTP 429 auth.rate_limited  Retry-After=10
```

The lock takes effect *at* the limit: the third failure was the one that
tripped it, and everything after it is refused. The service logged it once,
through the standard logging module:

```
Locked authentication source 127.0.0.1 for 10 seconds after 3 failures within 60 seconds.
```

While a source is locked, four behaviours matter, all verified:

| Request from the locked source | Response |
|--------------------------------|----------|
| A **valid** token | `429 auth.rate_limited`, `Retry-After: 10` |
| An invalid token | `429`, the identical body |
| No credentials at all | `429` |
| `GET /api/v1/health` | `200 {"status":"ok",…}` |

The body is one constant string whatever was presented:

```
{"status":429,"error_code":"auth.rate_limited",
 "detail":"Too many failed authentication attempts from this source; retry after the
 number of seconds given in the Retry-After header."}
```

A locked-out caller therefore learns nothing about any token by continuing to
probe, and legitimate users caught in someone else's lockout see the same thing.
After the lockout elapsed, a good token answered `200` again with nothing to
reset.

Two things deliberately do **not** count toward the limit:

- **Successful authentications.** They cost a dictionary lookup and nothing
  else.
- **Requests with no credentials.** Verified: six credential-less requests, then
  a valid token, still `200`. This is what stops unauthenticated scanning from
  locking out a NAT gateway shared with real users.

Failed attempts write nothing to the audit trail, on purpose: that table is
append-only, and an unauthenticated attacker who could add rows to it would have
an unbounded write primitive.

`CFM_AUTH_MAX_FAILURES=0` disables the limiter entirely. Verified: 20
consecutive bad tokens, all `401`, no `429`, nothing logged.

## The counters live in process memory

This is the fact that governs every production decision below. The limiter is a
dictionary behind a lock inside the process. It is not in the database, not in
a cache, and not shared.

Verified with `CFM_AUTH_MAX_FAILURES=2` and twelve consecutive bad tokens from
one address:

| Workers | Statuses returned | Attempts allowed through |
|---------|-------------------|--------------------------|
| 1 | `401 401 429 429 429 429 429 429 429 429 429 429` | 2 |
| 2 | `401 401 401 429 401 429 429 429 429 429 429 429` | 4 |

With two workers the service logged the lockout twice — once per process, each
against `127.0.0.1`. **The effective limit is the configured one multiplied by
the number of processes.** Four workers with the default 10 means up to 40
attempts, sent one after another, per lockout period, and a rolling restart
resets every counter to zero.

Nothing about this is hidden or accidental: a database-backed limiter would put
a write on the authentication path for every failed request, which is a worse
trade for a system this size. But you have to size the setting for the
deployment you actually run.

## Tuning

Start from what the throttle is for: making online guessing of a 256-bit secret
pointless, without locking out real people who mistyped a token.

| Setting | Default | Raise it when | Lower it when |
|---------|---------|---------------|---------------|
| `CFM_AUTH_MAX_FAILURES` | `10` | Several people share one source — one address, or the `untrusted-forwarded` bucket — and get caught in each other's mistakes | You run several workers and want the *effective* limit near the default |
| `CFM_AUTH_FAILURE_WINDOW_SECONDS` | `60` | Failures are naturally spread out (a polling integration retrying slowly) | You want failures to have to be fast to count |
| `CFM_AUTH_LOCKOUT_SECONDS` | `300` | Under active attack | A locked-out crew cannot wait five minutes |

Worked example: four workers, and you want the real limit to stay near ten
attempts per five minutes. Set `CFM_AUTH_MAX_FAILURES=3` — three per process,
twelve in total, close enough to the intent, and still comfortable for a person
who pastes a stale token twice.

Do not raise the lockout to hours. It is per source, so a long lockout punishes
whoever shares that source — everyone behind an undeclared proxy, or everyone
behind a declared one when the failures land on its own address
([Running behind a reverse proxy](09-reverse-proxy.md)).

## Which sources get locked

Whatever the application sees as the client address — which is not always the
client's, because uvicorn's proxy-header handling can replace it before the
application looks — and, for a request carrying a forwarded header that nobody
vouches for, one shared source besides. Three rules follow from that:

- **A request with no `X-Forwarded-For` header, or with a blank one,** counts
  against the address the application is handed, which is the socket peer unless
  something upstream substituted one. uvicorn 0.30 can put the blank itself in the
  address's place, and such a request counts like one with a value.
- **With `CFM_TRUSTED_PROXY=true`, a request carrying that header with a value**
  counts against the header's rightmost entry, without the port that some proxies
  add to it.
- **With `CFM_TRUSTED_PROXY=false`, a request carrying that header with a value**
  counts against two sources: a single shared one named `untrusted-forwarded`,
  whatever address the header claims, and the address the application was
  handed. The shared one keeps an unverifiable address from dividing the
  counters, or rotating the header would buy a fresh budget per value. The
  address keeps a client from reaching a second budget by leaving the header
  out. If what the application was handed is not an address — uvicorn does not
  check what it takes from the header — a source named `unknown` is counted in
  its place, and the text is neither kept nor written to the lockout line.

A request is refused while **any** of its sources is locked, and its
`Retry-After` is the longest of their remaining lockouts, so that after waiting
that long none of the sources it was refused for is still locked. A failure
counts against every source the request had. Each source keeps its own count
and locks on its own, and each lockout logs its own line, so one failure can
lock two sources and log two lines. A failure that reaches a source already
locked, from a request that was checked just before the lock was set, is not
counted: a lockout ends when it was set to end.

Verified against `uvicorn cfm.main:app --no-proxy-headers`, from the loopback,
with the limits at 3 failures, a 60-second window and a 120-second lockout:
three failures carrying `X-Forwarded-For: 198.51.100.9, 203.0.113.7` locked both
of their sources at once,

```
Locked authentication source 127.0.0.1 for 120 seconds after 3 failures within 60 seconds.
Locked authentication source untrusted-forwarded for 120 seconds after 3 failures within 60 seconds.
```

and after that an attempt that changed the header to `192.0.2.123` was refused
`429` rather than starting a new count, and so were four attempts that left the
header out.

The mechanism, the behaviour of each uvicorn variant, and what the shared
bucket costs a deployment that never declared its proxy are in
[Running behind a reverse proxy](09-reverse-proxy.md), together with what
counting the address cannot cover: a peer that uvicorn trusts to rewrite its
address is seen only under the address its header names, so it keeps a second
budget, can spend somebody else's, and chooses the address that the lockout line
beside the shared bucket's names. A client behind an undeclared proxy can do the
last two when uvicorn takes an entry that the client wrote. It is required
reading before tuning anything here — a limiter counting the wrong address is
worse than none, because it looks like it is working.

### What counting two sources costs

`scripts/measure_auth_limiter.py` times three steps of the authentication path
with one source and with two — working out the sources, the lockout check and
the failure path — and then whole failed authentications through the
application: a token that does not exist, sent in process to the ASGI
application on a fresh SQLite database, with and without the header. Its
docstring says how each figure is taken. A run with its defaults, on a laptop
that was doing other work at the same time:

```
$ python scripts/measure_auth_limiter.py
Python 3.13.3, SQLite 3.49.1
Steps on the authentication path, best of 2000 runs of 500 calls, microseconds per call:
                            one source  two sources  difference
  working out the sources         2.73         8.37       +5.63
  lockout check                   0.88         1.01       +0.13
  failure path                    2.75         4.28       +1.53
Failed authentication through the ASGI application, median of 2000 requests each, microseconds:
  without the header (one source)     3121.7
  with the header (two sources)       3156.5
```

The sources are worked out, and looked up for a lockout, before every
authentication, and the failure path runs after every failed one. A successful
attempt carrying the header therefore costs about 5.7 µs more than one without
it, nearly all of it in checking that what the request reports is an address,
and a failed one about 7.3 µs more. Two more runs gave the same figures to within
0.2 µs. These figures are for an IPv4 address. An IPv6 one takes longer to check:
about twice as long for `2001:db8::7`, and up to about five and a half times as
long for the longest form an address has. A request without the header is not
checked. With `CFM_TRUSTED_PROXY=true`, the entry that counts is checked only if
it has a port or brackets.

The failed authentication itself — the token hashed and looked up, the refusal
written — took a median of 3.1 to 3.3 ms over the three runs. The median with
the header came out 35, 18 and 28 µs above the one without it. The bookkeeping
is about 7 µs of that, under 0.25% of the attempt; medians of separate requests
are not precise to a few microseconds, so the steps above are the figures to go
by.

## What this does not defend against

- **Attacks from many addresses.** Per-source accounting sees each one
  separately. A hundred sources get a hundred budgets.
- **Attempts that arrive together.** The lockout is checked before a token is
  looked up and the failure is counted after it, so attempts that pass the check
  at the same moment are all looked up. Verified with one process and the default
  limit of 10: 120 bad tokens sent at once got between 35 and 43 answers of `401`
  in eight runs, and 120 sent one after another got 10.
- **Anything after authentication succeeds.** A valid token can call every
  endpoint as fast as the server answers. There is no request quota, no
  concurrency limit, and no protection against a client that lists everything
  in a loop.
- **Offline attacks.** There is nothing to take: only SHA-256 hashes of the
  secrets are stored.
- **Upload floods.** `CFM_EVIDENCE_MAX_MB` bounds one file, not a rate. A valid
  engineer token can fill the evidence volume.

If any of those matter to your installation, they belong at the proxy: request
rate limits per address, connection limits, and a body-size ceiling. That is
also the only place a limit shared across workers can live today.

## What to watch

The lockout log line is the one signal this subsystem emits. It is a
`WARNING` on the `cfm.ratelimit` logger and contains the source, the duration,
the failure count, and the window. With the default logging the line begins with
`Locked authentication source`. Match those words there and not anywhere in a
line: uvicorn's access lines repeat whatever text uvicorn took from a header as
the client address, so they can turn up inside one of those. Alert on:

- **Repeated lockouts of the same source** — something is retrying a dead
  token, or someone is guessing.
- **Lockouts of many different sources** — a distributed attempt, or a proxy
  misconfiguration attributing every request to a different address.
- **Any lockout naming `untrusted-forwarded`** — requests are arriving with an
  `X-Forwarded-For` header while `CFM_TRUSTED_PROXY` is `false`. The throttle
  is doing its job, but every client sending that header is sharing one bucket
  and can lock the others out. The failure that locks it can lock the address
  the application was handed as well, and then logs another line naming that
  address, which for a peer that uvicorn trusts to rewrite its address is the
  one its header named, or naming `unknown` if what it was handed is not an
  address. Declare the proxy, or stop the header from reaching the application
  ([Running behind a reverse proxy](09-reverse-proxy.md)).
- **No lockouts ever, on an internet-facing installation** — plausible, but
  worth confirming the limiter is not disabled.

---

[← Running behind a reverse proxy](09-reverse-proxy.md) · [Guide index](README.md) · [Next: Backups →](11-backups.md)
