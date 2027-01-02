# 14. Monitoring and health

[← Upgrades](13-upgrades.md) · [Guide index](README.md) · [Next: Security hardening →](15-security-hardening.md)

There is one endpoint and there are three log lines. This chapter says exactly what
each of them means, because the gap between "health is green" and "the system works" is
wide enough to matter.

## The health endpoint

```
$ curl -s http://localhost:8000/api/v1/health
{"status":"ok","version":"0.4.0","database":"ok","evidence":"ok"}
```

It lives **under the API prefix** — `/api/v1/health`, not `/health` — so a
non-default `CFM_API_PREFIX` moves it. Verified: with
`CFM_API_PREFIX=/api/v2`, `/api/v2/health` answered `200` and `/api/v1/health`
answered `404`. Point your monitor at the prefix you configured.

It takes no token, and it keeps answering when everything else refuses.
Verified from a source in the middle of an authentication lockout: every
authenticated route returned `429`, and `/api/v1/health` returned `200`.

A monitor may send `HEAD` instead of `GET`. It gets the same status after the
same checks, without the body. 0.4.0, with the packages of its release, answered
`HEAD` with `405`.

## What it proves

The handler runs `SELECT 1` on a pooled connection, stores a few bytes in the
evidence directory, reads them back and removes them, and reports the version of the
code. So a `200` proves:

- **The process is alive** and accepting connections.
- **The database is reachable** and answering queries — a real round trip, not a
  cached flag.
- **The evidence directory takes a file and gives it back**, and its volume has
  room for one upload of the size that `CFM_EVIDENCE_MAX_MB` allows.
- **The schema was at head when the process started.** The startup check
  refuses to serve otherwise ([Migrations](04-migrations.md)), so a process
  that is answering at all got past it.

That last one is worth understanding precisely: it is a statement about
*startup*, not about now. If someone migrates the database under a running
process, health stays green.

## What it does not prove

Each of these was verified against a running instance that reported
`{"status":"ok",…}` at the time:

| Green health, and yet | Evidence |
|-----------------------|----------|
| **Stored evidence is missing or corrupt** | Health does not look at the files that are already stored. A lost file shows on its download, as `500 evidence.corrupted`, or in [`cfm check-evidence`](07-evidence-storage.md#comparing-the-store-with-the-database) |
| **The disk will be full soon** | Health only looks for room for one more upload |
| **The frontend is broken** | `/ui` is not touched by this check |
| **A source is locked out** | The limiter is invisible here |

The honest summary: **health says that the service can work now.** It does not say
that what is already stored is intact.

## When the evidence directory cannot be used

```
$ curl -s -w "\nHTTP %{http_code}\n" http://localhost:8000/api/v1/health
{"type":"https://github.com/NishikawaButterfly/critical-facilities-manager#problem-details","title":"Evidence store unavailable","status":503,"detail":"The evidence directory cannot take a file and give it back. The log of the service says why.","instance":"/api/v1/health","error_code":"evidence.store_unavailable"}
HTTP 503
```

with this in the service log:

```
The evidence directory …/evidence (CFM_EVIDENCE_DIR) cannot be used: …/evidence/objects was there when the application started and is gone now. Its volume may not be mounted.
```

A `503` comes from a process that is alive. Use it to warn a person or to send the
traffic elsewhere, and not to restart the service, which mounts no volume and frees no
space. Everything but the evidence goes on working.

## When the database is not reachable

Verified by holding an exclusive lock on the SQLite file from another process, while
four other requests waited for it:

```
$ curl -s -w "\nHTTP %{http_code} in %{time_total}s\n" http://localhost:8000/api/v1/health
Internal Server Error
HTTP 500 in 7.817643s
```

with this in the service log:

```
sqlalchemy.exc.OperationalError: (sqlite3.OperationalError) database is locked
```

Two things to configure around that:

- **The response is `500` with the plain body `Internal Server Error`**, not
  problem-details JSON. A monitor that parses the body will not find an
  `error_code`; check the status.
- **It can take seconds to fail.** 7.8 s here. Set the monitor's timeout above
  that, or a slow database will look like a dead process.

After the lock was released, the same request answered `200` in 15 ms.

The process opens a connection when it starts, and keeps it. With no other request
waiting, `/health` used that one and answered `200` in 15 ms under the same lock,
because `SELECT 1` reads nothing from the file, while `/me` failed with a `500`. A
locked SQLite database can therefore leave health green.

## What to alert on

There is no metrics endpoint — verified: nothing in the source references
Prometheus, OpenTelemetry, statsd, or any instrumentation library, and the only
system route is `/health`. Everything below is built from that endpoint, the
process, the logs, and the filesystem.

| Alert | Signal | Why it matters |
|-------|--------|----------------|
| Service down | `/api/v1/health` answers neither `200` nor `503` for two consecutive checks | The only liveness signal there is |
| **Evidence directory unusable** | `/api/v1/health` answers `503` | Uploads fail until somebody acts ([above](#when-the-evidence-directory-cannot-be-used)) |
| Health slow | Response time above ~2 s | Database contention; on SQLite, a second writer ([Database setup](03-database-setup.md)) |
| Process restarting | Supervisor restart count | A migration mismatch makes startup fail in a loop, with `SchemaOutOfDateError` in the log |
| **Evidence volume free space** | Filesystem, below a threshold you set | Health turns to `503` only when there is no room for one more upload, which is late |
| `500 evidence.corrupted` in access logs | Any occurrence | Storage fault, wrong directory, or a partial restore — never routine |
| **Recorded evidence lost** | `cfm check-evidence` ends with exit status 1 | The store cannot give back a file that the record names. The output says which, and for which records |
| Authentication lockouts | `Locked authentication source …` at the start of a log line | Someone is guessing, or a dead token is being retried ([Rate limiting in production](10-rate-limiting.md)) |
| Unhandled tracebacks | `Traceback` in the log | Every one of the storage failures in this guide arrives this way |
| Database size and audit growth | Row count or file size trend | The audit trail never shrinks; capacity planning is yours |

The two in bold are the ones that distinguish a monitored installation from one
that only looks monitored.

## Logs

The application configures no logging of its own beyond three named loggers.

- **`cfm.config`** emits a `WARNING` at start for each `CFM_` name that is no
  setting ([Configuration](02-configuration.md#where-settings-come-from)).
- **`cfm.ratelimit`** emits a `WARNING` per lockout, with the source, duration,
  failure count, and window.
- **`cfm.problems`** emits an `ERROR` with the reason for each `503` that the
  evidence directory causes.
- **Everything else** comes from uvicorn: access lines, startup and shutdown,
  and tracebacks for unhandled exceptions.
- **Nothing is structured.** There is no JSON log format, no request id, and no
  correlation between an access line and a traceback beyond timing.

Two log-related cautions:

- **Tokens do not appear in the application's own logs**, and they must not
  reach anyone else's. A proxy configured to log request headers will capture
  `Authorization` on every request, which turns the log into a credential
  store.
- **Startup failures name the database, but did not leak its password** in any
  of the failures produced for this guide: the messages named the dialect
  (`Can't load plugin: sqlalchemy.dialects:postgres`) or the host
  (`failed to resolve host 'db.invalid'`) and no more. Treat that as an
  observation rather than a guarantee across every failure path, and keep
  service logs restricted ([Security hardening](15-security-hardening.md)).

## A minimal monitoring setup

1. HTTP check on `/api/v1/health` every 30 s, timeout 10 s, alert after two
   failures, with the `503` of the evidence directory told apart.
2. Free-space check on the evidence volume and on the database volume.
3. Log matches for `Locked authentication source` at the start of a line, and for
   `is not a setting`, `evidence.corrupted`, `SchemaOutOfDateError`,
   `The evidence directory`, and `Traceback`.
4. A daily download of a file that was attached long ago, alerting on anything but
   `200`.
5. `cfm check-evidence` once a day, and with `--read` as often as reading the whole
   store allows, alerting on exit status 1.
6. A record of the expected `version` string, compared against what `/health`
   reports after each deployment.

---

[← Upgrades](13-upgrades.md) · [Guide index](README.md) · [Next: Security hardening →](15-security-hardening.md)
