# 13. Upgrades

[← Restore and disaster recovery](12-restore-and-disaster-recovery.md) · [Guide index](README.md) · [Next: Monitoring and health →](14-monitoring-and-health.md)

An upgrade is four steps in one order: **back up, migrate, restart, verify.**
Going to 0.3.1 has [one more step](#upgrading-to-031) before the migration.
The application enforces part of that order for you — it refuses to serve a
database that is not at the revision it expects — but nothing enforces the
backup, and that is the step you will want.

## The procedure

### 1. Back up

Database and evidence directory, together, with the service stopped
([Backups](11-backups.md)). Write down two things with the backup:

- the **version you are upgrading from**, because rolling back means running
  that version again;
- the **revision the database is at**:

  ```
  $ cfm db current
  0004 (head)
  ```

  Releases before 0.4.0 have no `cfm` command. In the checkout of one, run
  `alembic current`.

### 2. Install the new code

```
$ git fetch && git checkout <the new tag>
$ python -m pip install -e .
```

Do not start the service yet. If the new release contains migrations, the old
schema is not one it will serve — and if you start it first, it will simply
refuse with the message in [Migrations](04-migrations.md).

### 3. Migrate

With the service still stopped:

```
$ cfm db upgrade head
```

Run this **once**, from one place. It is a deploy step, not a startup step; that
is the whole reason `CFM_DB_AUTO_UPGRADE` defaults to off
([Migrations](04-migrations.md#why-this-is-the-default)). Then confirm:

```
$ cfm db current
0009 (head)
$ cfm db check
No new upgrade operations detected.
```

If the upgrade fails instead, it has changed nothing: it runs as one
transaction ([Migrations](04-migrations.md#a-failed-run-changes-nothing)), and
`cfm db current` still prints the revision you wrote down in step 1. Fix the
cause and run it again, or reinstall the version you upgraded from, which still
matches the database; there is nothing to restore. On SQLite the upgrade holds
the database's write lock from start to finish, and with the service stopped
nothing else competes for it.

`check` compares the live schema against the models. It cannot see triggers, so
on any release that touches the append-only tables, also confirm they still
exist ([Restore and disaster recovery](12-restore-and-disaster-recovery.md)) —
SQLite's batch mode rebuilds a table by copying it, which drops its triggers,
and a migration that does that without recreating them would leave the audit
trail writable.

### 4. Restart and verify

```
$ curl -s $API/health
{"status":"ok","version":"0.4.0","database":"ok","evidence":"ok"}
```

Then four checks that between them touch every subsystem:

| Check | Command | Proves |
|-------|---------|--------|
| Version | `GET /api/v1/health` | The new code is what is running |
| Authentication | `GET /api/v1/me` with a real token | Tokens survived; the database is readable |
| Evidence | `GET /api/v1/evidence-objects/<known id>/content` | The store is reachable and verifying — this is the one that catches a lost `CFM_EVIDENCE_DIR` |
| Frontend | `GET /ui/config.json` | The page can still configure itself |

An upgrade that moves the working directory or the deployment path changes where a
relative `CFM_EVIDENCE_DIR` points ([Installation](01-installation.md)). If nothing is
there, the application does not start
([Evidence storage](07-evidence-storage.md#when-the-directory-cannot-be-used)). If an
older copy is there, only the evidence check shows it.

## Upgrading to 0.3.1

Until 0.3.0, whoever could read an asset could read all its orders, permits,
incidents, commissioning tests and punch items, so an asset that moved to
another site took its past along. From 0.3.1 each of those records keeps the
site where it was recorded. Migration `0006` gives a site to the ones that exist
already, worked out from the audit trail. If no asset ever moved between two
sites, and no location with punch items was deleted, nobody will see a
difference in them.

Migration `0007` adds to each new audit entry the site that it concerns. A token
limited to some sites then reads the entries about them, whichever grant covered
the work. The entries that exist already did not record their site, and the
migration does not guess it: they get none, and keep the rule of 0.3.0. The
manual says [what is shown of
them](../user-guide/14-audit-trail.md#entries-older-than-release-031). There is
nothing to decide before this one, and it changes no stored row.

Migration `0008` gives each evidence attachment the filename and the content type
that its own uploader declared. Until 0.3.0 they were kept once for identical
bytes, as the first uploader declared them, and that may have been on another
site. For the attachments that exist already they come from the audit trail, and
no stored row changes here either.

### Look before you migrate

After installing the new code, and before `cfm db upgrade head`, run the
preflight from the checkout. It applies the rules of the migration to the
database that `CFM_DATABASE_URL` names and writes nothing. It prints how many
records each rule places, how many more or fewer each site would read, and the
records worth a look:

```
$ python scripts/preflight_upgrade_0_3_1.py
Database at revision 0004. The upgrade gives a site to these records:
  maintenance_orders: 1 by last_write_authority, 3 by last_write_timeline, 5 by open_work
  work_permits: 2 by open_work
  incidents: 1 by last_write_timeline, 2 by open_work
  commissioning_tests: 2 by last_write_timeline
  punch_items: 1 by location_tree, 1 by open_work

Sites that would read more or fewer records than now:
  CAMP-A: 4 more, 0 fewer
  CAMP-B: 0 more, 4 fewer

spans_transfer (1):
  maintenance_orders 590681ae-0eb0-42a9-8aad-ea7f34d677b6: CAMP-B (open_work)

Evidence attachments, by where their declaration comes from:
  none

Nothing is in the way of the upgrade.
```

In this one a generator had moved from CAMP-A to CAMP-B. What had been finished
before the move goes back to CAMP-A. The order that was still open stays with
the generator, which is where it will be done. The people on both sites should
hear about it before they miss something.

The command exits with 1 if the upgrade would stop, or if the database is not
one that it can check. Then try the upgrade itself on a copy:

```
$ cp cfm.db rehearsal.db
$ CFM_DATABASE_URL=sqlite:///./rehearsal.db cfm db upgrade head
```

### Where each record goes

| Rule | Records | Site |
|------|---------|------|
| `open_work` | Unfinished work, the permits it can still use, and any permit still issued | Where the asset is now |
| `last_write_authority` | Finished work whose last write was allowed by a grant on one site | That site |
| `last_write_timeline` | Finished work whose last write was allowed by an installation-wide grant, or whose audit entry names no grant | Where the asset was at that moment, by its own audit entries |
| `location_tree` | Punch items raised on a location | The site above it |
| `location_tree_from_trail` | The same, if the location has been deleted | The site that was above it, by the audit entries of the locations |
| `status_quo` | Whatever the trail does not tell | Where the asset is now, as until 0.3.0 |

Records that are worth a look carry a flag. Both the preflight and the migration
print them:

| Flag | Why |
|------|-----|
| `spans_transfer` | The record was created on one site and goes to another, so part of the work may have been done on the first |
| `near_transfer` | The last write and a move of the asset are at most a minute apart. On PostgreSQL the trail can list two such writes in the wrong order |
| `timeline_disagrees` | The grant that allowed the last write is on one site, and the entries of the asset put it on another; the grant decides |
| `timeline_unverified` | The entries of the asset have a gap, so nothing is concluded from them |
| `history_unrecorded` | The record has no audit entry |
| `site_deleted` | The site it points to has been deleted. The record stays with its asset. A punch item on a location of that site is read, as before, with an installation-wide grant |
| `location_deleted` | The location of the punch item has been deleted, which SQLite allowed until 0.3.0 |

They also name linked records that end up on two sites, such as a permit and its
order. Each is read on its own.

### What each attachment declares

| Origin | Attachments | Filename and content type |
|--------|-------------|---------------------------|
| `audit_entry` | Those whose own audit entry is there | The ones in the entry |
| `first_ingest` | Those without one that came with the first upload of the bytes: the earliest, by the same person, within a minute | The ones stored with the bytes |
| `unrecorded` | The rest | None. The name stored with the bytes may be from another site, so it is not used |

The application writes that entry together with the attachment, so the last two
appear where entries were removed from the database. The preflight and the migration count
all three.

### If it refuses

A record whose asset is missing cannot be placed, nor one on a location that
neither the database nor the audit trail knows. The upgrade then stops before it
changes anything:

```
$ cfm db upgrade head
FAILED: Refusing to upgrade to 0006: the data names no site for some records (3), and nothing has been changed. See 'Upgrading to 0.3.1' in docs/admin-guide/13-upgrades.md.
maintenance_orders 547c60ae-9b1c-462f-a9eb-8a44d6521109: asset 890183ca-e9df-47f7-a3a8-01ed6bea32ee is not there, or not on a site
maintenance_orders 8132d54d-2288-46a6-835a-0c0b11889e8b: asset 890183ca-e9df-47f7-a3a8-01ed6bea32ee is not there, or not on a site
incidents 8e079314-d67c-49bd-84d6-2bf89ca6c64d: asset 890183ca-e9df-47f7-a3a8-01ed6bea32ee is not there, or not on a site
```

The application never deletes an asset, so somebody removed the row by hand. Put
it back from a backup, with the same id, and run the upgrade again.

The upgrade also stops at an attachment if audit entries name it and none of them
agrees with it about the record, the object and the hash:

```
$ cfm db upgrade head
FAILED: Refusing to upgrade to 0008: the audit trail contradicts some evidence attachments (1), and nothing has been changed. See 'Upgrading to 0.3.1' in docs/admin-guide/13-upgrades.md.
evidence_attachments 1: audit entry 66 names it and does not match its record, its object or the form of a declaration
```

The application writes both in one transaction and changes neither. One of them
was changed by hand, so compare them with a backup.

### Afterwards

Each decision is kept in `site_attributions`, one row per record, with the
numbers of the audit entries behind it. No row of it can be changed or deleted.
On SQLite as on PostgreSQL:

```sql
SELECT table_name, method, count(*) FROM site_attributions GROUP BY 1, 2;
SELECT table_name, record_id, method, flags FROM site_attributions
 WHERE CAST(flags AS TEXT) <> '[]';
SELECT origin, count(*) FROM evidence_declarations GROUP BY origin;
```

The last one counts the declarations of the attachments.

The application has no way to change the site of a record. If one of them is on
the wrong site, correct it in the database with the service stopped, and write
down why, because the audit trail will not show it:

```sql
UPDATE maintenance_orders SET site_id = '<id of the site>' WHERE id = '<id of the order>';
```

A script of your own that writes to `audit_entries` has to name the site in
`resource_scope`, as `site:<id>` or `installation`. Without it the database
refuses the row.

## Upgrading from 0.3.1

### Sites that share a code

Migration `0009` lets the database refuse a second site with the same code. The
application refused it too, but not when both were created at the same moment.
If two sites share a code already, the upgrade stops before it changes anything:

```
$ cfm db upgrade head
FAILED: Refusing to upgrade to 0009: some sites share a code (1), and nothing has been changed. See 'Upgrading from 0.3.1' in docs/admin-guide/13-upgrades.md.
CAMP-A: 264100a6-33b5-49aa-b5e1-0a61e9f1e404, 4d58bc0b-e7e1-447e-90ed-54ee706cf572
```

This query finds them before you stop the service, on SQLite as on PostgreSQL:

```sql
SELECT id, code, name, created_at
  FROM locations
 WHERE parent_id IS NULL
   AND code IN (SELECT code FROM locations WHERE parent_id IS NULL
                 GROUP BY code HAVING count(*) > 1)
 ORDER BY code, created_at;
```

Give all but one of them another code while the old version still runs, with
[`PATCH /locations/{id}`](../user-guide/04-sites-and-locations.md#renaming-a-location),
so that the audit trail records it. If the service is stopped already, change it
in the database and write down why, because the audit trail will not show it:

```sql
UPDATE locations SET code = '<another code>' WHERE id = '<id of the site>';
```

Then run the upgrade again. Everything on a site refers to its id, so nothing
else changes with the code.

### A revision of your own after 0008

If you added one, as [Retention and legal
hold](16-retention-and-legal-hold.md) shows, run `alembic merge heads` once
before the upgrade.

### Permits issued on an order that is over

From this version on, a permit is issued only while its
order is `scheduled` or `in_progress`. Until 0.3.1, a permit that had been
requested could still be issued after its order was done or cancelled. This query
finds the permits that are issued on such an order, on SQLite as on PostgreSQL:

```sql
SELECT p.id AS permit_id, p.site_id, o.id AS order_id, o.status AS order_status
  FROM work_permits p
  JOIN maintenance_orders o ON o.id = p.order_id
 WHERE p.status = 'issued' AND o.status IN ('done', 'cancelled')
 ORDER BY p.created_at;
```

The upgrade does not change them. Each one is an authorization for work that is
over, so close it or revoke it through the API. On a cancelled order the permit
may also have been issued before the cancellation, which releases until 0.3.2
allowed.

## Upgrading from 0.3.2

0.4.0 has no migration: the database stays at `0009`. What changes is in the sections
below.

### Names that are no setting

The application now says at start which `CFM_` variables have no effect
([Configuration](02-configuration.md#where-settings-come-from)). Read the log of the
first start: a variable in it may be a setting that never worked because of its
spelling. `CFM_APP_VERSION` is one of them, because the version is no longer a
setting. Remove it.

### The evidence directory is checked

The application no longer starts with an evidence directory that it cannot use, or
with an empty one when the database records stored files
([Evidence storage](07-evidence-storage.md#when-the-directory-cannot-be-used)). It used
to start, and the uploads failed.

`/health` has a new field, `evidence`, and answers `503` while the directory cannot be
used. If something restarts the service when `/health` fails, let it leave a `503`
alone: the process is well, and a restart mounts no volume and frees no space.

### Cancelling an order that has an issued permit

An order with an issued permit can no longer be cancelled.
`POST /maintenance-orders/{id}/cancel` answers 409 with
`maintenance_order.open_permit`, as `/complete` already did. A program that
cancels orders has to close or revoke their issued permits first.

The upgrade does not change a permit that an earlier release left issued on a
cancelled order. [The query above](#permits-issued-on-an-order-that-is-over)
finds them.

### Orders that have no permit

An order starts only while one of its permits is issued. Orders already in
progress go on. A `scheduled` order without an issued permit cannot start after
the upgrade until somebody requests one and somebody else issues it. This query
finds those orders:

```sql
SELECT o.id AS order_id, o.site_id, o.title, o.due_date, a.criticality
  FROM maintenance_orders o
  JOIN assets a ON a.id = o.asset_id
 WHERE o.status = 'scheduled'
   AND NOT EXISTS (
         SELECT 1 FROM work_permits p
          WHERE p.order_id = o.id AND p.status = 'issued')
 ORDER BY o.due_date;
```

`CFM_PERMIT_REQUIRED_FROM` asks for a permit only from a given criticality up,
and with `never` orders start as they did before
([Configuration](02-configuration.md)).

### Two new states of a permit

A permit that is only requested can now end as `withdrawn` or `declined`. A
program that reads the `status` of a permit has to know both. The upgrade changes
no permit, and requests that nobody will issue can be ended with `/withdraw` or
`/decline`, also when their order is over.

### Assets with a blocking punch item

An asset does not become `operational` while a `blocking` punch item on it is not
closed. Assets that are `operational` already stay so. For the others, close the
item first. If its severity was wrong, close it with a note that says so and open
a correct one.

### A token in an access log

From 0.2.0 to 0.3.2 the web interface could put the API token into the address of
the page. Until the page had read its configuration, and for good when it could
not, **Use token** or Enter loaded the page again with `?token=` and the token.
Such an address stays in the history of the browser, and in the access log of the
server and of any proxy in front of it.

Search those logs for `?token=`. What follows it is the secret of a token, and no
listing shows a secret. Ask `GET /api/v1/me` with each token that you find: the answer
names its user, and `401` means that the token no longer works. Revoke the tokens of
that user and mint new ones ([Token lifecycle](06-token-lifecycle.md#revocation)).

The page no longer puts the token into its address: it takes the form as soon as its
script runs, and the token field has no name, so a form that the browser sends itself
carries no token.

## Downtime

There is downtime, and the design assumes it. The service must be stopped while
the database migrates, because the alternative is a running process writing
against a schema that is changing under it. For the single-process deployments
this release targets, that window is the length of `cfm db upgrade head` plus a
restart.

Zero-downtime upgrades are not supported: there is no support for running two
versions against one database, and no expand-and-contract contract for
migrations to follow. Do not try to keep the old process alive through the
migration — it will keep serving with a schema that no longer matches its
models, and the refuse-to-start check only runs at startup.

## Rolling back

**Restore the backup. Do not downgrade.**

Alembic's downgrades are schema operations, and removing a schema removes the
data in it. So `0008` refuses to go back once there is an evidence attachment,
`0007` once an audit entry has recorded its site, and `0006` once the database holds an order, a permit, an incident, a test
or a punch item, because what they added would be lost:

```
$ cfm db downgrade 0006
FAILED: Refusing to downgrade 0007: the site that audit entries concern would be lost (72). Restore the backup taken before the upgrade instead (docs/admin-guide/13-upgrades.md).
```

On a database without any, `cfm db downgrade base` runs, and leaves
`alembic_version` and nothing else.

So the rollback procedure is:

1. Stop the service.
2. Restore the database and the evidence directory from the pre-upgrade backup.
3. Reinstall the previous version of the code.
4. Start, and run the four verification checks above.

Everything written between the upgrade and the rollback is lost — that is what
"restore the backup" means. Keep the upgrade window short and quiet for exactly
this reason, and export or write down anything created in it before rolling
back.

The one case where a downgrade is the right tool is a migration you have just
run on a database that has no data yet, and even then the cost of restoring
instead is a file copy.

## Upgrading the Python interpreter or the dependencies

The package requires Python 3.12 or newer and is tested on 3.12 and 3.13.
Moving between them is a rebuild of the virtual environment, not a data
operation:

```
$ rm -rf .venv && python3.13 -m venv .venv
# Activate .venv with the command for your shell, then:
$ python -m pip install -e .
```

Neither the database nor the evidence store is affected — the store holds bytes
and hash-named paths, and neither depends on the interpreter. Verify with the
same four checks.

## A checklist you can copy

```
[ ] Note the current version and `cfm db current` (before 0.4.0: `alembic current`)
[ ] From 0.3.1 or earlier: look for sites that share a code
[ ] Stop the service
[ ] Back up the database AND the evidence directory
[ ] Install the new code
[ ] Going to 0.3.1: python scripts/preflight_upgrade_0_3_1.py
[ ] cfm db upgrade head        (once, from one host)
[ ] cfm db current             -> expect head
[ ] cfm db check               -> "No new upgrade operations detected."
[ ] Confirm the append-only triggers still exist
[ ] Start the service
[ ] /health, /me, a known evidence download, /ui/config.json
[ ] From 0.3.2 or earlier: search the access logs for ?token=, revoke those users' tokens
[ ] Keep the backup until the new version has run a full working day
```

---

[← Restore and disaster recovery](12-restore-and-disaster-recovery.md) · [Guide index](README.md) · [Next: Monitoring and health →](14-monitoring-and-health.md)
