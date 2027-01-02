# Changelog

All notable changes to this project are documented in this file. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- The order board sends an action once, and what a card advises is current
  (#114). Before, the buttons of a card stayed on while an action had no answer,
  and two presses sent two requests. After a refused start the card could ask for
  a permit that had been issued meanwhile, and nothing said when a card could not
  be read again. Now the controls of a card are off from the press until the card
  has been read again, and the keyboard focus stays on the card. The advice under
  a refusal follows the order and the permits that this read found. A card that
  could not be read again says that it may be out of date, and its button
  **Read again** reads it. An answer also no longer empties a form that is being
  filled in on another card.
- A card of the order board stays inside its column, whatever it shows (#123).
  Before, the code under a refusal, such as `maintenance_order.permit_required`,
  could not break. It made the card wider, and the next column covered its edge.
  Now a code that is longer than its line breaks after a point or an underscore,
  and a copy of it is still the exact code. A long word in a title, a scope, a
  note or a name breaks too, in every view. In a narrow window the page no longer
  scrolls sideways for a long line in the JSON of an audit entry or for a long
  badge. A user name such as `marco-eng`, a tag or a code of at most 24 characters
  goes to the next line whole, and breaks at its hyphen only when it is longer
  than a line. A longer one, such as the id of a record, wraps with its sentence
  as before.
- A `405` names the methods that the address takes, in its `Allow` header (#128).
  Before, as in 0.4.0, no `405` had that header, although HTTP asks for it, and a
  client could not learn from the answer which method to use. `HEAD` is in the
  list wherever `GET` is. The status and the body of the answer are the same as
  before.
- `HEAD` gets the status and the headers of `GET` without the body, at every
  address that answers `GET`, after the same checks. 0.4.0, with the packages of
  its release, answered `HEAD` with `405` at every address of the API and at `/`,
  and with `404` at `/ui/config.json`, although `GET` answers there. A monitor
  that asks with `HEAD` therefore reported a working service as broken. The files
  of the page and the documentation answered `HEAD` already. A failed
  authentication with `HEAD` now counts toward the lockout, as with `GET`.

### Security

- No redirect names a scheme or a host any more (#127). 0.4.0, with the packages
  of its release, answered an address of the API with one more slash at its end,
  such as `POST /api/v1/locations/`, with `307` and an absolute `Location`, such
  as `http://cfm.example/api/v1/locations`, before it checked the token. It took
  the host from the `Host` header. Behind a proxy that ends TLS it wrote `https`
  only when the server trusted the `X-Forwarded-Proto` of the proxy, and `http`
  otherwise. A client that follows a `307` repeats the method and the body, and
  some clients repeat the `Authorization` header, so an evidence file or a token
  could leave over plain HTTP.
  Such an address now gets the `404` of an unknown address, for every method.
  `/docs/`, `/redoc/` and `/openapi.json/` were redirected in the same way and
  get `404` too. `/ui`, which got `307` to `http://cfm.example/ui/`, now gets
  `307` to `/ui/`, as `/` does. Like `/`, it no longer passes a query on, and it
  answers `405` to a method other than `GET` and `HEAD`.
  When you upgrade: a client that relied on the redirect must ask for the
  address without the slash at its end. A server with a root path, such as
  `/cfm`, put it in the `Location` of `/ui`; now the proxy must put it there, as
  it already had to for `/`.

## [0.4.0] - 2027-01-02

### Added

- The web interface can be read in eleven languages (#107, #113): English,
  Spanish, simplified Chinese, Arabic, German, Hindi, Thai, Polish, French,
  Russian and Japanese. A selector in the header chooses, and the change shows
  at once, without a reload. The page takes the language from `?lang=` in the
  address, then from the choice kept in the browser, then from the language of
  the browser, and English is the last resort. Arabic is laid out from right to
  left. Statuses, roles, steps and the headings of refusals have a name in each
  language; in English they read as before. Data, the sentences of the server,
  the documents and the command line stay as they are, in English or as they
  were entered. Counts keep Latin digits and take the separators of the
  language, so a count of a thousand or more now reads `1,234` in English.
  Nothing changes in the API.
  The translations were written without a review by native speakers of each
  language. If a sentence is wrong or awkward, open an issue with the language,
  the English text and a better wording.
- The order board of the web interface lists the work permits of each order and
  offers their steps (#103). A user who may write requests a permit on a scheduled
  or in-progress order, and issues, declines, withdraws, closes or revokes one.
  Issue and decline are offered to users other than the requester, and withdraw
  to the requester, as the API requires. A start that is refused for want of a
  permit says so on the card. It opens the request form, or says that a
  requested permit waits to be issued. After each action the board reads the
  permits of that order again, and after a refusal the order too, so the card
  shows what another user changed meanwhile. Before, the board offered
  **Start** and the permit had to be requested and issued through the API.
- A request for a work permit can end without being issued (#24). Its requester
  withdraws it with `POST /work-permits/{id}/withdraw`, and anyone else declines
  it with `POST /work-permits/{id}/decline`. Both need a reason, and leave the
  permit in a state of its own, `withdrawn` or `declined`. Before, the only way
  out was to issue the permit and revoke it, which recorded an authorization that
  nobody meant to give.
- The command `cfm`, which the package installs (#42). `cfm db` migrates the
  database, `cfm bootstrap` creates the first administrator, and `cfm seed-demo`
  loads the demo. A host with nothing but the package can now set up and upgrade an
  installation. Before, it needed the source archive as well. The scripts and the
  `alembic` command still work from a checkout.
- `cfm check-evidence` compares what the database records with the files in the
  evidence directory (#44). It names each recorded file that is missing, damaged or
  unreadable, with the records that it is evidence of, and lists the stored files
  that no row names. With `--read` it also compares the content of each file. It
  changes nothing, and its exit status is 1 if a recorded file cannot be given back.

### Changed

- An order starts only while one of its work permits is issued (#22). Before,
  nothing checked it, and an order started with no permit at all. A start without
  one answers 409 with `maintenance_order.permit_required`. The new setting
  `CFM_PERMIT_REQUIRED_FROM` can ask for a permit only from a given criticality
  up, and with `never` orders start as before.
  [Upgrading from 0.3.2](docs/admin-guide/13-upgrades.md#orders-that-have-no-permit)
  says how to find the scheduled orders that have no permit.
- An asset does not become `operational` while a `blocking` punch item on it is
  not closed (#31). Before, `blocking` was a label with no effect. The transition
  answers 409 with `asset.blocking_punch_items`. With the change above, the
  criticality of an asset has an effect too, and the manual says what each one
  does.
- The version that the application reports is always the one of the code that is
  running (#41). `CFM_APP_VERSION` could change it, and is no longer a setting.
- The application does not start with an evidence directory that it cannot use, nor
  with an empty one when the database records stored files (#40). Before, it
  started, `/health` was fine, and the uploads failed or went to the wrong disk.
- `/health` also stores a few bytes in the evidence directory and reads them back
  (#40). It has a new field, `evidence`, and answers 503 with
  `evidence.store_unavailable` while the directory cannot be used or has no room for
  one upload. An upload that cannot be stored gets the same answer in place of a
  bare 500.
  [Upgrading from 0.3.2](docs/admin-guide/13-upgrades.md#the-evidence-directory-is-checked)
  says what to look at in a monitor.

### Fixed

- A misspelled setting no longer goes unnoticed (#41). The application names, when
  it starts, each `CFM_` variable that has no effect, and suggests the setting that
  was probably meant. So does the `alembic` command, which migrated the default
  database when the name of `CFM_DATABASE_URL` was wrong.
- `.env.example` has every setting (#45). `CFM_WEB_ENABLED`, `CFM_API_PREFIX`, and
  `CFM_APP_NAME` were missing.
- An order can no longer be cancelled while one of its permits is issued (#25).
  The permit stayed in force for work that would not happen, and nothing showed
  it. The request now answers 409 with `maintenance_order.open_permit`, as a
  completion does: close or revoke the permit first.
  [Upgrading from 0.3.2](docs/admin-guide/13-upgrades.md#upgrading-from-032)
  says how to find the permits that earlier releases left issued.

### Security

- The web interface no longer puts the API token into the address of the page
  (#108). Until the page had read its configuration, and for good when it could
  not, the browser sent the token form itself. **Use token** or Enter then
  loaded the page again with `?token=` and the token in the address, so the
  token stood in the address bar, in the browser history and in the access log
  of the server. The page now takes the form as soon as its script runs, and the
  token field has no name, so a form that the browser sends itself carries no
  token. Every release from 0.2.0 to 0.3.2 is affected.
  [Upgrading from 0.3.2](docs/admin-guide/13-upgrades.md#a-token-in-an-access-log)
  says what to look for in the access logs.

## [0.3.2] - 2026-12-27

### Added

- A release has files to install it from: the source archive, the package, the
  tested versions of what it needs with their hashes, a list of those packages
  with their licenses, and checksums. A signature shows where they were built.
  [Releases](docs/releases.md) says how to install and check them.

### Changed

- `uv.lock` pins the version and the hashes of every package. CI tests those and
  checks them against known advisories, also once a week. It used to take the
  newest versions on the day of the run.

### Fixed

- Two requests at the same moment for one maintenance order no longer overwrite
  each other. In 0.3.1 a start and a cancellation could both go through, and a
  cancelled order was back in progress. Scheduling, starting, completing,
  cancelling and editing an order now lock it and read it again before they
  check anything. The second request is judged on what the first left, and if it
  is refused it leaves no audit entry. Compatibility: such a request now gets
  `409 maintenance_order.invalid_transition` or `409
  maintenance_order.not_editable` where it used to get a `200`. (#56)
- Of two starts at the same moment on two members of a
  `mutual_exclusive_maintenance` constraint, one goes through and the other gets
  `409 maintenance_order.mutual_exclusion_conflict`. In 0.3.1 both could go
  through. A constraint that is created during a start on one of its members
  waits for it. (#55)
- A permit is issued only while its order is scheduled or in progress and the
  procedure that it names is approved. In 0.3.1 neither was checked again after
  the request, so a done or cancelled order could get an issued permit, and a
  permit could be issued under a retired procedure. A completion, a cancellation
  or a retirement at the same moment cannot slip past the check. A permit that
  is already issued when its procedure is retired stays as it is. Compatibility:
  issuing can answer `409 work_permit.order_no_longer_active` or `409
  work_permit.procedure_no_longer_approved`, and a request that is refused so
  stays `requested`, because there is no way to withdraw it yet. [Upgrading from
  0.3.1](docs/admin-guide/13-upgrades.md#upgrading-from-031) has a query for the
  permits that are issued on an order that is over. (#57)
- Compatibility for the three entries above: on SQLite, changing the status of
  an order, editing one, issuing a permit and retiring a procedure now take the
  database's write lock before they check the status of the order or the
  procedure. One that is refused for that status therefore waits for another
  writer too, as does an edit that changes nothing, and gives up after about
  five seconds. (#55, #56, #57)
- The other records follow the rule of the orders: a change of status is
  decided on the row as it stands, under a lock. This holds for assets, permits,
  incidents, commissioning tests, punch items, procedures, constraints, users
  and tokens. It also holds for what a status allows: editing or versioning a
  procedure, naming one in a new permit or test, adding an evidence note, and
  opening the corrective order of an incident or the punch item of a test. In
  0.3.1 a pass and a fail of one test could both go through, and so could an
  edit and an approval of one procedure. Compatibility: the second request now
  gets the `409` or `422` that it would get if it came later, and leaves no audit
  entry. On SQLite these requests take the database's write lock before they
  check, as described above. (#74)
- Two administrators who deactivate each other at the same moment no longer both
  succeed. The second gets `409 user.last_active_admin`. (#74)
- Two requests at the same moment for one asset tag, location code, username or
  successor of a procedure: the second gets the `409` of the check. It used to
  get a `500` from the unique key behind the check. The same grant asked for
  twice is given once, and a grant deleted twice leaves one audit entry. (#74)
- Two sites cannot share a code. The unique key on the parent and the code did
  not cover sites, because they have no parent. Migration `0009` adds a unique
  index for them. If two sites share a code already the migration stops and
  lists them. [Upgrading from
  0.3.1](docs/admin-guide/13-upgrades.md#sites-that-share-a-code) says what to do
  then. (#74)
- Renaming a location that is deleted at the same moment gets the `404
  location.not_found` of a location that is gone, where it could get a `500`. Of
  two renames at the same moment, the audit entry of the second starts from what
  the first left. (#74)

## [0.3.1] - 2026-12-26

This release is about what a token limited to some sites learns of the others.
It brings four migrations, `0005` to `0008`; `0006` and `0008` work out data
for the records that exist already. Read [Upgrading to
0.3.1](docs/admin-guide/13-upgrades.md#upgrading-to-031) before you run them,
and keep a backup: going back is a restore.

### Security

- A write on a record that the caller's grants do not cover answers like one on
  a record that does not exist: `404`, or `422` when the body names the record.
  In 0.3.0 the refusal was a `403` that printed the id of the record's site, so
  an engineer or an administrator with grants on some sites could tell a hidden
  record from an invented id, and learn where a moved asset had gone. Renaming
  a site now takes an installation-wide grant, as creating or deleting one did,
  because its code is checked against those of all the sites. A punch item that
  names both an asset and a location is refused before either is looked up. A
  punch item that SQLite had left without its location, which any engineer
  could change, takes a grant like the rest. Compatibility: a client that
  looked for `403 auth.scope_forbidden` on these writes gets the `404` or the
  `422`, and a grant on one site no longer lets its holder rename that site.
  (#62)
- Work stays on the site where it was done. An order, permit, incident,
  commissioning test or punch item was read with its asset, so moving an asset
  to another site showed the new site its past work, and the names in it, and
  hid it from the old one. Each of these records now keeps the site where it
  was recorded: who can read, list, count and change it, and the evidence
  attached to it, depends on that site alone. An asset with unfinished work
  cannot leave its site (`409 asset.has_open_work`), a failed test whose asset
  has left opens no punch item (`409 commissioning_test.asset_moved`), and a
  site with such records cannot be deleted (`409 location.has_records`).
  Migration `0006` gives a site to the records that exist already, worked out
  from the audit trail, and keeps the grounds of each decision in a new
  append-only table, `site_attributions`; the upgrade chapter explains the
  rules. Compatibility: finished work on an asset that has moved between sites
  goes back to the site that wrote on it last, and the site where the asset is
  now no longer reads it, while unfinished work stays with the asset. Once a
  database holds one of these records, `0006` refuses to be downgraded. (#66)
- The audit trail records the site that each entry concerns, as
  `resource_scope`, next to the grant that covered the write. A token limited
  to some sites reads the entries about them whoever wrote them; in 0.3.0 it
  missed the work done there under an installation-wide grant. A move between
  two sites used to be one entry with both sites in it. Now it is
  `transferred_out` on the one and `transferred_in` on the other, matched by a
  `transfer_id`, and neither names the other site. Creating or retiring a
  constraint is also recorded on each asset it binds. A write whose site no
  check of the request admitted fails instead of being recorded. Migration
  `0007` adds the column, two indexes for the filter and, on both databases, a
  trigger that refuses a new entry without a site. Existing entries are not
  given one: they keep the rule of 0.3.0, except that an old move is shown to
  the readers of either site without the other's half. Compatibility: tokens
  limited to some sites see more entries than before; a move between sites is
  no longer an `updated` entry; an insert by hand into `audit_entries` has to
  name `resource_scope`; and `0007` refuses to be downgraded once an entry has
  recorded its site. (#51)
- Each evidence attachment keeps the filename and content type declared with
  it. Identical bytes are stored once for the whole installation, and in 0.3.0
  what was declared about them was too: whoever attached them on a second site
  was shown the filename, the user and the time of the first upload, on a site
  they may not read. An attachment, and the evidence object inside it, now show
  that attachment's own. The metadata and the download of an object show those
  of its earliest attachment that the caller may read. New `evidence_attached`
  audit entries no longer carry `content_already_stored`, which told whether
  the bytes existed somewhere in the installation, and a token limited to some
  sites is not shown it in the older ones. Migration `0008` adds the
  append-only table `evidence_declarations` and fills it from the audit trail;
  the upgrade chapter explains the rules, and the preflight counts the results.
  Compatibility: `filename`, `content_type`, `uploaded_by` and `created_at` of
  an evidence object can differ between two readers, and between two
  attachments of the same bytes; `created_at` is the time of the attachment;
  the audit entry has one field less; the upgrade stops if an audit entry
  contradicts its attachment; and `0008` refuses to be downgraded once there is
  an attachment. (#49)
- Audit entries about users, tokens and site grants are readable to the admin
  role alone, as `/users` is, and to an administrator whatever their grants. In
  0.3.0 every installation-wide grant opened them, and a new account gets one
  unless its sites are named, so most tokens could read every username, role
  and grant. For other roles, lists, filters and totals leave them out. The
  witness of a commissioning result has to be an active user whose grants cover
  the test's site. An unknown name, a deactivated account and one without
  access to the site get the same refusal, `422
  commissioning_test.witness_not_active_user`; in 0.3.0 an engineer could find
  out whether any username had an active account, on whatever site.
  Compatibility: other roles no longer see account entries, and a witness
  without a grant on the site, who used to be accepted, is refused. (#63)
- A constraint is readable only to whoever can read at least one of the assets
  it binds. In 0.3.0 every token read the name and description of all of them,
  those of other sites included. The rest now answer like a constraint that
  does not exist, by id and in lists, filters and totals. Compatibility: a
  token limited to some sites no longer lists a constraint between the assets
  of others; installation-wide readers see no change. (#64)
- On SQLite, an insert can no longer take the place of an append-only row.
  `INSERT OR REPLACE` deletes the stored row it collides with, and that
  deletion did not fire the delete trigger. It does now on the application's
  connections, and for every other connection migration `0005` adds a trigger
  that refuses an insert naming a stored id, content hash, or pair of object
  and record. The security-hardening chapter says what that trigger does not
  stop. PostgreSQL already refused `ON CONFLICT DO UPDATE` and a `MERGE` that
  updates; tests now show it. Compatibility: on SQLite, an insert by hand that
  collides with a stored row of those tables fails with the append-only message
  whatever conflict clause it carries, where `INSERT OR IGNORE` and `ON
  CONFLICT DO NOTHING` used to skip the row. (#61)
- With no trusted proxy declared, sending a forwarded header on some attempts
  and not on others no longer buys a second authentication budget, except where
  uvicorn itself rewrites the address: an attempt carrying an `X-Forwarded-For`
  value counts against the shared `untrusted-forwarded` bucket and against the
  address the application was given. A peer that uvicorn trusts to rewrite its
  address, the loopback by default, is seen only under the address its header
  names, so it still holds two budgets, and it can charge that address, which a
  lockout line then names. A client behind a proxy that is not declared can
  charge an address too, where uvicorn takes an entry that client wrote, as it
  does under `--forwarded-allow-ips "*"` if the proxy appends to the header.
  What uvicorn took is charged only if it is an IP address, and as `unknown` if
  it is not. A request is refused while any of its sources is locked, and
  `Retry-After` reports the longest applicable lockout. In every configuration,
  a lockout is no longer extended by failures from attempts that were already
  in flight when it was set. The reverse-proxy chapter describes what remains,
  and what each recommended configuration still allows a peer that connects to
  the application directly. The extra cost is measured in the rate-limiting
  chapter. Compatibility: where the second budget is gone, a client that
  alternated between sending and omitting the header now locks after the same
  number of failures as one that does not; a failure that locks two sources
  logs two lockout lines; and behind a proxy that is not declared and whose
  address uvicorn does not replace, the failures of the proxy's clients lock
  the proxy's own address as well, so requests from the proxy's host that carry
  no header are refused with them. (#47)
- Behind a declared proxy, the port that some proxies add to the client's
  address no longer gives each connection a budget of its own for failed
  authentications: `198.51.100.50:49152` and `[2001:db8::7]:443` count as the
  address alone. So does an IPv6 address in brackets without a port. (#76)
- The reverse-proxy and hardening chapters now start uvicorn with `--http h11`
  behind a proxy. The parser uvicorn picks by itself adds request trailers to
  the headers, so a client whose proxy passes them on could name the address
  its failures counted against. Add the option to the command of an existing
  installation. Compatibility: h11 answers `400` to a request over HTTP/1.1
  without a `Host` header, and to one whose header is longer than 16 KiB and
  does not arrive in one piece; the other parser accepts both. (#75)

### Added

- `scripts/preflight_upgrade_0_3_1.py` shows what migrations `0006` and `0008`
  would do to a database of 0.2.0 or 0.3.0, and writes nothing. (#66, #49)
- The answers for maintenance orders, work permits, incidents, commissioning
  tests and punch items carry the `site_id` of the record. (#66)
- Audit entries carry `resource_scope`, and `withheld`, which lists what an
  answer leaves out of the stored entry. The audit page shows both. (#51)
- `GET /evidence-attachments/{id}` and `GET /evidence-attachments/{id}/content`
  answer for one attachment, and serve its file under the filename and content
  type declared with it. One on a record that the caller may not read answers
  `404 evidence.attachment_not_found`, like a missing one. Attachments carry
  `filename`, `content_type` and `declaration_origin`, which says where the
  other two come from. (#49)

### Changed

- The package declares its license as the SPDX expression `MIT`, with `LICENSE`
  as its license file, as PEP 639 specifies; setuptools deprecates the table
  form it replaces. Built distributions carry `License-Expression: MIT` instead
  of `License: MIT` and no longer carry the `License :: OSI Approved :: MIT
  License` classifier, which setuptools refuses beside a license expression.
  `LICENSE` still ships in the sdist and the wheel. Building from source needs
  setuptools 77 or later, which pip and `build` install by themselves unless
  build isolation is turned off; a build without isolation also needs
  `packaging` 24.2 or later.

### Deprecated

- `filename`, `content_type`, `uploaded_by` and `created_at` of an evidence
  object. Read the first two and `attached_by` and `attached_at` from the
  attachment. They stay in the answers at least until 0.4.0. (#49)

### Fixed

- A failed upgrade leaves an SQLite database exactly at the revision it started
  from; the whole upgrade runs as one transaction, as it already did on
  PostgreSQL. Downgrades run the same way. On both databases, a revision can no
  longer end that transaction and have the run report success all the same. A
  `commit()` from it is refused before it takes effect. Once the transaction
  has ended in another way, a `rollback()` or an error after which SQLite rolls
  everything back among them, the run is stopped at its next statement. And a
  run that has ended up in another transaction, as after PostgreSQL's `COMMIT
  AND CHAIN`, is refused before it is committed, because a savepoint that it
  set at its start is gone. A script printed with `--sql` is wrapped in one
  transaction on both databases; on SQLite, applying it is one transaction only
  if whatever applies it stops at the first error without committing.
  Compatibility: on SQLite, every Alembic command that opens the database holds
  its write lock while it runs, and gives up after five seconds if another
  connection holds that lock or keeps a read transaction open; a connection
  handed to the migrations in `config.attributes["connection"]` is refused
  unless the run can be one transaction on it; and a migration of your own now
  fails if it calls `commit()` or `rollback()` on the connection it is given,
  or if, outside Alembic's `autocommit_block()`, it issues `COMMIT` or
  `ROLLBACK` as SQL or runs `sqlite3`'s `executescript()`, which as a rule
  commits before it starts. On SQLite, what cannot run inside a transaction,
  such as `VACUUM`, has to go in that block too, a `PRAGMA foreign_keys`
  outside it is ignored without an error, and the rows of a statement with
  `RETURNING` that ran in the block have to be read to the end, or its result
  closed, before the block is left. (#60)
- A location that a punch item was raised on can no longer be deleted: the
  request answers `409 location.has_punch_items`. On SQLite it went through and
  left the punch item pointing at nothing; on PostgreSQL it failed with a 500.
  Every guard on deleting a location now also holds against a request that adds
  the child location, asset, punch item or grant at the same moment. One waits
  for the other: the deletion then finds the new record, or the new record
  finds the location gone. Punch items that a deletion on SQLite already left
  behind still name a location that is not there; the upgrade puts them on the
  site it belonged to. Compatibility: on SQLite these requests take the
  database's write lock before they check anything, so one that is going to be
  refused waits for another writer too, and gives up after about five seconds.
  (#65)
- Two moves of one asset at the same time can no longer leave its location on
  one site and its `site_id` on another. A request that edits an asset waits
  for the one before it and works on what that one left, and nobody can create
  work on an asset while it is being moved. Compatibility: on SQLite, these
  requests now take the database's write lock before they check anything. (#81)
- Two first uploads of the same bytes at the same moment both succeed and share
  one stored object, where one of them used to fail with a 500. Two uploads of
  the same bytes to one record leave one attachment, and the other is refused
  as a repeat. An upload no longer attaches to a record that was closed while
  the bytes were arriving. An upload of bytes that the store already has
  flushes their directory too, as the first upload does. (#49)

## [0.3.0] - 2026-09-12

### Changed

- Reads are scoped by site grants. Every list and detail read on locations,
  assets, maintenance orders, work permits, incidents, commissioning tests,
  punch items and the evidence attached to them now returns only what the
  token's grants cover, and the audit trail shows only entries recorded under
  one of the token's grants. An entity outside the caller's grants answers
  exactly the 404 a missing one does, with the same error code and wording,
  and list totals count the filtered set. An installation-wide grant reads
  every site; the role does not widen reads, so an admin whose grants cover
  one site reads that site. Compatibility: a token holding no grants now reads
  no site-owned record, and a site-scoped token receives 404 for another
  site's records. (#28)
- A refusal no longer prints what a read would hide. When starting a
  maintenance order is blocked by a `mutual_exclusive_maintenance` constraint
  whose conflicting order lies outside the caller's read scope, the 409 names
  the constraint and states that another member asset already has an order in
  progress, without the conflicting order's id, title or asset. The status and
  error code are the same in both cases, and when the conflicting work is
  readable the refusal still names the order's id, title and asset. (#50)

### Security

- The authentication lockout can no longer be evaded by sending a
  forwarded-for header. Requests carrying an `X-Forwarded-For` value that no
  trusted proxy vouches for are counted into one shared bucket instead of
  partitioning the limiter by attacker-chosen addresses. (#38)

### Added

- A user manual (`docs/user-guide/`) and an administrator and deployment guide
  (`docs/admin-guide/`), both written by operating the software; the few
  procedures that were reviewed rather than demonstrated are marked as such.
- The three web views run in a headless browser in CI.

## [0.2.0] - 2026-08-13

Seven reviewed pull requests turned an API-first prototype into a platform that
can be deployed, audited and operated by more than one team; every change
arrived with a failing test written first and stated limitations.

### Added

- The schema is under Alembic migrations. The baseline is proven equal to the
  models and autogenerate emptiness is asserted; the application refuses to
  start against an out-of-date database by default, with self-upgrade one flag
  away, because several processes over one PostgreSQL database would otherwise
  race each other. Existing deployments stamp once. (#5)
- Write authority is scoped to sites. A token's role applies where a grant
  covers the object's site, resolved by walking the location tree; grants are
  managed through an admin API and recorded in the audit trail alongside every
  action. Existing users were carried to installation-wide grants by
  migration, so no deployed token changed behaviour. (#6)
- Evidence is verifiable. Files attach to commissioning tests, punch items,
  orders and permits through a content-addressed, write-once store: the path
  is the SHA-256, identical content deduplicates, and downloads verify the
  whole object before serving a byte. The attach is the auditable act,
  recorded with hash, size and the client's declared filename and type,
  labelled as declarations. (#9)
- CI runs against PostgreSQL 16. A service container runs the migration chain
  and the entire suite against a real server, which is where the append-only
  triggers are proven to fire; coverage is gated at 96%. (#13)
- A web interface: the asset tree, the order board with the state actions the
  token can actually perform, and the audit trail as a timeline, in plain
  HTML, CSS and ES modules served by the application itself with no build
  step and no runtime dependency. (#15)

### Changed

- `create_all` at startup is gone from all three places it lived; the schema
  now comes from migrations only. (#5)

### Security

- Authentication resists brute force. Failed bearer lookups are counted per
  source, with a lockout after ten failures in a minute; the source is the
  socket peer, with `X-Forwarded-For` meant to count only behind an
  explicitly trusted proxy, rightmost entry only; a default deployment did not
  enforce this, which 0.3.0 corrects (#38). Refusals are indistinguishable
  whether the token exists or not, successful authentication is never counted,
  and failures never write audit rows. (#7)
- The audit trail cannot be rewritten. Triggers on both SQLite and PostgreSQL
  refuse `UPDATE`, `DELETE` and `TRUNCATE` on the audit and evidence tables for
  whichever role is connected, including the application's own bugs; deletion
  for retention requires a deliberate migration. (#11)

## [0.1.0] - 2026-08-02

### Added

- First public release of a project developed and tested privately: a
  location hierarchy with assets and validated status transitions;
  maintenance orders whose start is gated by mutual-exclusion constraints and
  whose completion is gated by open work permits; versioned MOP/SOP/EOP
  procedures with four-eyes approval; incidents that open corrective orders;
  commissioning tests with witnessed evidence that open punch items on
  failure; bearer-token authentication with viewer, engineer and admin roles;
  and an append-only audit trail behind every write. 237 tests; all sample
  data synthetic. Rate limiting, per-site role scoping and database
  migrations were documented as future work.

[Unreleased]: https://github.com/NishikawaButterfly/critical-facilities-manager/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/NishikawaButterfly/critical-facilities-manager/compare/v0.3.2...v0.4.0
[0.3.2]: https://github.com/NishikawaButterfly/critical-facilities-manager/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/NishikawaButterfly/critical-facilities-manager/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/NishikawaButterfly/critical-facilities-manager/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/NishikawaButterfly/critical-facilities-manager/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/NishikawaButterfly/critical-facilities-manager/releases/tag/v0.1.0
