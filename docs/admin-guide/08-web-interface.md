# 8. The web interface

[← Evidence storage](07-evidence-storage.md) · [Guide index](README.md) · [Next: Running behind a reverse proxy →](09-reverse-proxy.md)

The frontend is served by the API process. There is no second service, no build
step, no Node runtime, and nothing to deploy separately — the HTML, CSS, and ES
modules ship inside the Python package and are served from where pip put them.

What operators see in it is the [User Manual's chapter
15](../user-guide/15-web-interface.md). This chapter is about serving it.

## What is served, and where

With the defaults, verified on a running instance:

| Path | Response |
|------|----------|
| `/`, `/ui` | `307` with `location: /ui/` |
| `/ui/` | `200 text/html` |
| `/ui/config.json` | `200 application/json` |
| `/ui/app.js` | `200 text/javascript; charset=utf-8`, with `x-content-type-options: nosniff` |
| `/ui/locales/en.json` | `200 application/json`, with `x-content-type-options: nosniff` |
| `/docs`, `/redoc`, `/openapi.json` | `200` |
| `/api/v1/health` | `200` |

`HEAD` on any of these gets the same status and headers without the body, so
`curl -I` and a link checker see what a browser gets. 0.4.0, with the packages
of its release, answered `HEAD` with `404` at `/ui/config.json`, and with `405`
at `/` and in the API.

The redirect to `/ui/` names no scheme and no host, so a browser stays on the
ones it used, whatever the server knows of the proxy in front of it. It does not
pass a query on: a link that chooses the language is `/ui/?lang=de`, with the
slash.

`/ui/config.json` is not a file on disk; it is a route, and it is how the page
learns three things it cannot guess:

```
$ curl -s http://localhost:8000/ui/config.json
{"app_name":"Critical Facilities Manager API","app_version":"0.4.0","api_prefix":"/api/v1"}
```

That third field is why a non-default `CFM_API_PREFIX` works end to end without
touching the frontend — verified with `CFM_API_PREFIX=/api/v2`, where the page's
configuration reported `"api_prefix":"/api/v2"` and `/api/v1/health` answered
`404`.

## Turning it off

`CFM_WEB_ENABLED=false` removes the frontend entirely. Verified on a process
started with it:

| Path | With the default | With `CFM_WEB_ENABLED=false` |
|------|------------------|------------------------------|
| `/`, `/ui` | `307` to `/ui/` | `404` |
| `/ui/` | `200` | `404` |
| `/ui/config.json` | `200` | `404` |
| `/docs` | `200` | `200` |
| `/api/v1/health` | `200` | `200` |

Nothing else changes: the API is untouched, and `/docs` is governed separately
by `CFM_DOCS_ENABLED` — which, verified, turns `/docs`, `/redoc`, and
`/openapi.json` into `404` while leaving `/ui/` working.

Turn the frontend off for an installation that only serves machine clients. Do
not turn it off as a security measure: it authenticates with the same tokens
the API takes and exposes nothing the API does not.

## What the frontend needs from you

**Same origin.** The page calls the API at the prefix it was told, on the host
it was loaded from. Served from the application itself, that is automatic, and
`CFM_CORS_ORIGINS` is irrelevant to it — CORS matters only for a *different*
browser application you host elsewhere.

**Correct media types.** The application pins them for the extensions it
serves, because a module script delivered as `text/plain` is refused outright by
browsers, and Python's media-type table can be seeded from the Windows registry
where `.js` is often registered as `text/plain`. Verified on this Windows
machine: `/ui/app.js` came back as `text/javascript; charset=utf-8`. If you put
a proxy or CDN in front that rewrites content types, you can break this from
outside; the browser console reporting a refused module script is what that
looks like.

**No caching layer that outlives a release.** The files are versioned by
nothing but the release. A proxy caching `/ui/app.js` across an upgrade serves
old code against a new API.

**Tokens in the browser.** The page keeps the token in `localStorage` and says
so next to the button that forgets it. That means the token survives closing
the tab, on a machine you do not control. Shared workstations are the risk
case; the answer is per-person tokens and revocation
([Token lifecycle](06-token-lifecycle.md)), not a setting. The page sends the
token in the `Authorization` header alone and never puts it into its address,
so the token stays out of the browser history and out of the access log.

## The languages of the page

The page can be read in eleven languages: English, Spanish, simplified Chinese,
Arabic, German, Hindi, Thai, Polish, French, Russian and Japanese. Each one is a
file of the package,
`web/locales/<code>.json`, served at `/ui/locales/<code>.json`. `en.json` holds
every sentence of the page but one, the sentence that a script shows when
`en.json` itself cannot be read, and the others hold the same keys, with the
plural forms of their own language.

There is nothing to configure. The reader chooses in the header of the page, and
the browser keeps the choice
([User Manual, chapter 15](../user-guide/15-web-interface.md#the-language-of-the-page)).
The application stores no language, reads no `Accept-Language` header, and its
API answers in English whatever the page shows.

What reaches the server is the request for the file of the chosen language, and
`?lang=<code>` when an address carries it. Both appear in an access log like any
other request.

A proxy has to pass `/ui/locales/` as it passes the rest of `/ui/`. A language
whose file cannot be read changes nothing: the page stays in the language that it
shows, says next to the selector that the language could not be loaded, and does
not keep the choice. As the page starts, that language is English. The file is
asked for again at the next choice. A file counts as one that cannot be read
also when the answer is not a language file, such as `{}` or the error object of
a proxy. No control of the page can be used until `en.json` has arrived: the
markup itself leaves the controls off, and a script switches them on. If
`en.json` itself cannot be read, the page shows one English sentence that asks
for a reload, with its controls switched off.

**A content security policy.** The application sends no
`Content-Security-Policy` header. The page has no inline script and no inline
style, loads nothing from another origin and evaluates no string as code. If
you add a policy at a proxy for `/ui/`, this one gives the page all it uses:

```
default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'
```

`form-action 'none'` fits because the browser never sends a form of the page: a
script takes each one, and the policy also stops a form that is sent before the
scripts have loaded.

The browser tests of the project load every view under this policy, in
report-only mode, and fail on a report. They add `'unsafe-eval'` for the test
driver alone; the page needs none, and another test holds its scripts to that.
The policy does not suit `/docs` and `/redoc`, which load their scripts from
elsewhere.

## What it does not need

- A separate process, port, or supervisor entry.
- Node, npm, or any build artefact. The files in the package are the files
  served.
- A writable directory. It is static content and never writes.
- Its own certificate, virtual host, or path rewriting — see
  [Running behind a reverse proxy](09-reverse-proxy.md).

## Serving it under a path prefix

There is no setting for mounting the frontend somewhere other than `/ui`, and a
proxy that exposes the application under a path — `https://ops.example.com/cfm/`,
say — only half works.

The page's own assets are fetched relatively (`./app.css`, `./app.js`,
`./config.json`), so they follow a prefix without complaint. **The API base does
not.** The client builds each request as the API prefix resolved against the
window's *origin*, so a page served at `/cfm/ui/` still calls
`https://ops.example.com/api/v1/…`, not `/cfm/api/v1/…`.

The consequence is a rule, not a prohibition: if you serve the application under
a path, the proxy must also expose the API at the origin root under its
unchanged prefix. Serving the application at a host root, or on its own
subdomain, avoids the question entirely and is what this guide assumes.

The redirect to the page does not follow a prefix either. `/` and `/ui` answer
`location: /ui/`, which leads a browser to `https://ops.example.com/ui/`, outside
the prefix. The proxy must make it `/cfm/ui/`, or people must open `/cfm/ui/`
themselves.

## Confirming it after a deployment

```
$ curl -s -o /dev/null -w "%{http_code}\n" http://localhost:8000/ui/
200
$ curl -s http://localhost:8000/ui/config.json
{"app_name":"Critical Facilities Manager API","app_version":"0.4.0","api_prefix":"/api/v1"}
$ curl -s -D - -o /dev/null http://localhost:8000/ui/app.js | grep -i "content-type\|nosniff"
content-type: text/javascript; charset=utf-8
x-content-type-options: nosniff
```

Three checks: the page is served, its configuration is reachable, and its
scripts arrive with a media type a browser will execute. A browser is the only
thing that proves the fourth — that the page actually runs — and the project's
CI does that with a headless Chromium against a seeded database.

---

[← Evidence storage](07-evidence-storage.md) · [Guide index](README.md) · [Next: Running behind a reverse proxy →](09-reverse-proxy.md)
