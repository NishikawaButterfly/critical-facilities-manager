# 4. Migrations

[← Database setup](03-database-setup.md) · [Guide index](README.md) · [Next: First run and bootstrap →](05-first-run-and-bootstrap.md)

Alembic owns the schema. The application never creates tables; it checks the
database's stamped revision at startup and, by default, refuses to serve a
database that is not at the newest one.

## The chain

Nine revisions, linear, no branches:

```
$ cfm db history
0008 -> 0009 (head), One code for each site.
0007 -> 0008, A declaration of its own for each evidence attachment.
0006 -> 0007, The site that each audit entry concerns, next to the authority behind it.
0005 -> 0006, A site of their own for the records of work.
0004 -> 0005, Refuse, on SQLite, an insert that names the key of an append-only row.
0003 -> 0004, Database-level append-only enforcement for audit and evidence tables.
0002 -> 0003, Verifiable file evidence.
0001 -> 0002, Site-scoped write authority.
<base> -> 0001, Schema baseline.
```

`cfm db` is Alembic's own command line, on the migrations inside the package. It
works from any directory, with or without a checkout, and `cfm db --help` lists all
its commands. `cfm db heads` prints `0009 (head)`.

Every command below reads `CFM_DATABASE_URL` (or `.env`, or the SQLite default)
through the same settings object the application uses, so it always targets the
database the application would serve.

From the root of a checkout, `alembic` in place of `cfm db` does the same, through
`alembic.ini`. Only the commands that write a new revision need that way.

## Migrating a fresh database

```
$ cfm db upgrade head
INFO  [alembic.runtime.migration] Running upgrade  -> 0001, Schema baseline.
INFO  [alembic.runtime.migration] Running upgrade 0001 -> 0002, Site-scoped write authority.
INFO  [alembic.runtime.migration] Running upgrade 0002 -> 0003, Verifiable file evidence.
INFO  [alembic.runtime.migration] Running upgrade 0003 -> 0004, Database-level append-only enforcement for audit and evidence tables.
INFO  [alembic.runtime.migration] Running upgrade 0004 -> 0005, Refuse, on SQLite, an insert that names the key of an append-only row.
INFO  [alembic.runtime.migration] Running upgrade 0005 -> 0006, A site of their own for the records of work.
INFO  [alembic.runtime.migration] Running upgrade 0006 -> 0007, The site that each audit entry concerns, next to the authority behind it.
INFO  [alembic.runtime.migration] Running upgrade 0007 -> 0008, A declaration of its own for each evidence attachment.
INFO  [alembic.runtime.migration] Running upgrade 0008 -> 0009, One code for each site.

$ cfm db current
0009 (head)
```

For SQLite the file is created by this command if it does not exist.

## A failed run changes nothing

Every run of the chain is one transaction, on SQLite as on PostgreSQL. If
anything in it fails, nothing it did is kept: the schema and the stamp are as
they were before the command, and `cfm db current` still prints the revision
the run started from. There is no half-applied revision to repair first; fix
the cause and run the command again. `downgrade` and `stamp` run the same way.

PostgreSQL does this by itself. On SQLite it is the migration environment's
doing. Left to its defaults, Alembic treats SQLite DDL as non-transactional and
commits after each revision, and Python's `sqlite3` driver opens a transaction
only before a statement that changes data, so a `CREATE TABLE` issued earlier
would be permanent at once. The environment declares the run transactional, and
every command that opens the database says so in its second line of output:

```
INFO  [alembic.runtime.migration] Context impl SQLiteImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
```

It also opens its SQLite connection with the driver's own transaction handling
switched off, and starts each transaction with `BEGIN IMMEDIATE`. That
connection belongs to the migrations alone; the application's connections keep
the driver's default.

Verified on SQLite, with a revision added after `0004` that adds a column,
creates a table and then fails. Against a database at `0004`, one written by
the 0.3.0 release among them, the failed upgrade left the file byte-for-byte as
it was, still stamped `0004`. Against an empty database, it left no tables and
no stamp. Up to 0.3.0, the failed upgrade of the database at `0004` kept the
column and the table, and the one from an empty database left it stamped
`0004` with every table in place. The test suite asserts both cases, plus a
failure inside a batch rebuild and one while the stamp is being written, on
SQLite and, in CI, on PostgreSQL 16.

### A transaction SQLite ends by itself

After some errors SQLite rolls back the whole transaction rather than the one
statement that failed. Each of these did so when executed: a conflict on
`INSERT OR ROLLBACK`, or on a constraint declared `ON CONFLICT ROLLBACK`;
`RAISE(ROLLBACK, …)` in a trigger; and an `INSERT` stopped by
`sqlite3.Connection.interrupt()`. The error goes back to the revision that
issued the statement, and a revision that caught it and went on would run every
later statement outside any transaction, each one committed on its own, the new
stamp included.

The environment checks that the run's transaction is still open before it lets
a statement through, so the run fails at the first statement after the error,
and what SQLite rolled back stays rolled back. PostgreSQL does the same by
itself: after an error it refuses every statement until the transaction ends.
Executed with a revision added after `0004` that catches the error of an
`INSERT OR ROLLBACK` and then creates a table, on a database that was
byte-for-byte the same afterwards and still at `0004`:

```
$ cfm db upgrade head
INFO  [alembic.runtime.migration] Context impl SQLiteImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.migration] Running upgrade 0004 -> carry_on, Catch a rejected insert and carry on.
ERROR [alembic.util.messaging] Refusing to go on: the migration's transaction ended before the run did, so nothing the run does from here would be part of it. A COMMIT or ROLLBACK statement ends it, and what ran before a COMMIT stays in the database; sqlite3's executescript() can issue a COMMIT of its own. On SQLite some errors roll back the whole transaction as well, a conflict resolved with ROLLBACK or RAISE(ROLLBACK) in a trigger among them: a revision has to let such an error end the run.
FAILED: Refusing to go on: the migration's transaction ended before the run did, so nothing the run does from here would be part of it. A COMMIT or ROLLBACK statement ends it, and what ran before a COMMIT stays in the database; sqlite3's executescript() can issue a COMMIT of its own. On SQLite some errors roll back the whole transaction as well, a conflict resolved with ROLLBACK or RAISE(ROLLBACK) in a trigger among them: a revision has to let such an error end the run.
```

The test suite asserts the same outcome when the caught error comes from an
`INSERT OR ROLLBACK`, with more DDL, the stamp or an `autocommit_block()` after
it, or from `RAISE(ROLLBACK)` in a trigger, on SQLite and, in CI, on PostgreSQL
16, where those statements are syntax errors that abort the transaction. None of
the revisions in the chain catches an error.

### What a revision may do to its transaction

A revision works on the run's own connection, `op.get_bind()`, and could end the
run's transaction through it. SQLAlchemy would begin another one for the next
statement, but Alembic commits only the one it began, so the run could report
success without moving the stamp. The environment therefore holds a run, on both
databases, to the transaction it started in:

| In a revision | What happens |
|---------------|--------------|
| `begin_nested()`, on the connection or on an ORM session | A savepoint. What fails inside it is undone alone, except after the errors above, and a revision that catches the error can carry on. |
| An ORM session bound to the connection, in its default mode | Its `commit()` leaves the transaction to the run. Its `rollback()`, which a flush that fails outside a savepoint calls by itself, rolls the connection back. |
| `rollback()` on the connection | Undoes everything done in the run's transaction. The run fails at its next statement. |
| `commit()` on the connection | Refused before it reaches the database. The run fails, and everything done in its transaction is rolled back. |
| `COMMIT` or `ROLLBACK` as SQL | The run fails at its next statement, or, with PostgreSQL's `AND CHAIN`, at its end. What ran before a `COMMIT` is kept. `sqlite3`'s `executescript()` issues a `COMMIT` of its own before it starts, except in `autocommit=False` mode. |
| `op.get_context().autocommit_block()` | For a statement that cannot run inside a transaction, such as `VACUUM`, or that SQLite ignores inside one, such as `PRAGMA foreign_keys`. The block commits what the run did before it, and each statement in it is committed as it runs. On SQLite the run gives up the write lock meanwhile. What follows is one transaction again. A `commit()` or `rollback()` on the connection does not belong in the block: either makes the block fail, and the run with it. |

With the last two a failed run can leave something behind, because what was
committed before the failure stays. No revision in the chain does any of this.

SQLAlchemy and the driver can say that a transaction is open, but not that it
is still the run's. `COMMIT AND CHAIN` ends one and begins another in a single
statement. On SQLite so does an `executescript()` that issues a `BEGIN` and
leaves it open, and in `autocommit=False` mode the driver begins another by
itself after its own `commit()` or `rollback()`. For these the database is the
witness. The run sets a savepoint when it starts and releases it after its last
statement, before anything is committed, and a savepoint is gone once its
transaction has ended. A run whose savepoint is gone is refused: what was done
since is rolled back, and what was committed on the way stays. If the run had
finished a revision before that commit, the stamp stays where that revision left
it. The commit that opens an `autocommit_block()` waits for the same check, and
the transaction that follows the block gets a savepoint of its own. SQLite sets
none while a statement with `RETURNING` is still being read, so the rows of one
that ran in the block have to be read to the end, or the result closed, before
the block is left.

The savepoint tells that the transaction was lost only when the run is about to
be committed, and it brings nothing back. A statement issued on the driver's own
connection still runs unchecked, and if the transaction is over by then, what it
did can stay in the database. What a revision does over a second connection to
the database is not part of the run.

Executed on SQLite with a revision added after `0004` that creates a table,
calls `commit()` and creates another, on a database that was byte-for-byte the
same afterwards and still at `0004`:

```
$ cfm db upgrade head
INFO  [alembic.runtime.migration] Context impl SQLiteImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.migration] Running upgrade 0004 -> part_way, Commit half-way.
ERROR [alembic.util.messaging] Refusing to commit part of a run: a revision tried to commit the run's transaction before the run was over, and everything done in it has been rolled back. A run is committed as a whole, so leave the commit() out. What cannot run inside a transaction goes in op.get_context().autocommit_block(), which commits what ran before it.
FAILED: Refusing to commit part of a run: a revision tried to commit the run's transaction before the run was over, and everything done in it has been rolled back. A run is committed as a whole, so leave the commit() out. What cannot run inside a transaction goes in op.get_context().autocommit_block(), which commits what ran before it.
```

The test suite covers each row of the table and the savepoint on SQLite and, in
CI, on PostgreSQL 16, with `COMMIT AND CHAIN` and `ROLLBACK AND CHAIN` there. An
`executescript()` without a `BEGIN`, a `PRAGMA foreign_keys` in the block and
outside it, and a statement on the driver's own connection once the transaction
was over were executed on SQLite.

### The write lock

`BEGIN IMMEDIATE` takes the database's write lock before the run reads
anything, and the run holds it until it commits. Two upgrades of one file
started at the same moment therefore run one after the other. Executed three
times: each time the first applied all eight revisions and the second found
nothing left to do. Up to 0.3.0, the second failed with
`table audit_entries already exists` all three times.

Every command that opens the database takes the lock, `current` and `check`
included. If another connection holds it, the command waits five seconds, the
`sqlite3` driver's default, and then stops, having changed nothing. Executed
with a second process holding `BEGIN IMMEDIATE` on a database at `0003`, which
was unchanged afterwards:

```
$ cfm db upgrade head
INFO  [alembic.runtime.migration] Context impl SQLiteImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
sqlalchemy.exc.OperationalError: (sqlite3.OperationalError) database is locked
```

The test suite asserts that `current`, `check` and an upgrade with nothing
left to do each stop while another connection holds the lock, and that a run
holds the lock before it has written anything.

A connection that only reads holds a command up as well, at its end rather
than its start. In the rollback-journal mode the database runs in
([Database setup](03-database-setup.md)), a transaction begun with
`BEGIN IMMEDIATE` cannot commit while another connection has a read
transaction open, even if it changed nothing. Executed with a second process
holding a read transaction open: `current`, `check`, `stamp` and `upgrade` each
failed at their commit with `database is locked`, after the same five-second
wait, and the file was unchanged.

With the service stopped, as the [upgrade procedure](13-upgrades.md) has it,
nothing else has the database open. The lock does not make
`CFM_DB_AUTO_UPGRADE` safe for several processes: a process queued behind a
migration that takes longer than five seconds fails to start, and PostgreSQL
runs take no such lock.

### Handing the migrations a connection

The environment also accepts an open SQLAlchemy connection in
`config.attributes["connection"]`, for a caller that already holds one. It
cannot reconfigure a connection it did not open, so it checks it before the
first revision, and refuses one on which the run could not be one
transaction: an SQLite connection with no transaction open when the run
begins, which is what a new connection from `cfm.database.build_engine` is,
because the driver opens one only before a statement that changes data; an
SQLite connection opened with `autocommit=True`, whose `commit()` and
`rollback()` do nothing; or a connection in `AUTOCOMMIT`, unless it is an SQLite
one whose engine emits `BEGIN` from its `begin` event, which makes its
transactions real all the same. Executed:

```
$ python -c "
from alembic import command
from cfm.database import build_engine
from cfm.migrate import build_alembic_config
url = 'sqlite:///./handed.db'
with build_engine(url).connect() as connection:
    config = build_alembic_config(url)
    config.attributes['connection'] = connection
    command.upgrade(config, 'head')
"
alembic.util.exc.CommandError: Refusing to migrate over a connection that is not inside a database transaction: each statement would be committed as it ran, and a run that failed part-way would leave the schema half-upgraded. Hand over a connection whose transactions are real (on SQLite, set isolation_level = None on the sqlite3 connection and emit BEGIN from the engine's 'begin' event, or connect with autocommit=False; on any database, do not use AUTOCOMMIT), or pass config.attributes['database_url'] instead and let the migrations open a connection of their own.
```

`handed.db` was left empty. An SQLite connection is accepted when it comes from
an engine that sets `isolation_level = None` on each `sqlite3` connection and
emits `BEGIN` from its `begin` event, the recipe in SQLAlchemy's SQLite
documentation, or from one created with `connect_args={"autocommit": False}`
on Python 3.12 or later. A connection already inside a transaction its caller
began is accepted too, which on SQLite a connection from `build_engine` is
once an `INSERT`, `UPDATE`, `DELETE` or `REPLACE` has run through it, until
the caller commits or rolls back; DDL or reads alone do not open one. The run
then happens inside the caller's transaction, because Alembic leaves a
transaction it did not begin to whoever began it. Executed on SQLite: the run
was kept when the caller committed, and nothing of it was left when the caller
rolled back or closed the connection without committing. If the run fails
there, the caller has to roll back: what the run did before the failure is
still pending in the caller's transaction, and on SQLite a commit would keep
it. A revision that calls `commit()` or `rollback()` ends that transaction as
well, and undoes the caller's work in it along with the run.

Where the run had a transaction of its own, a run that fails leaves nothing
pending on the connection, and the caller can go on using it. That includes a
run whose own `COMMIT` was refused because another connection was reading, and
one that failed in an `autocommit_block()`, which does not leave the connection
in `AUTOCOMMIT`. The exception is a connection whose own `BEGIN` failed, as a
`BEGIN IMMEDIATE` does when another connection has taken the write lock during
the block. SQLAlchemy then begins no transaction by itself on that connection,
and neither `commit()` nor `rollback()` reaches the database. Without a `begin()`
first, what the caller runs there is permanent as it runs or, from its first
data change after a block on, left in a transaction that the driver opened by
itself and that is lost when the connection is closed. Calling `begin()` before
anything else avoids both, and so does a new connection from the same engine.
Both were executed on SQLite.

What `autocommit_block()` can do depends on the connection as well. Inside a
transaction the caller began, Alembic stops at the block with a bare
`AssertionError`. On SQLite a statement like `VACUUM` still fails in the block
if the caller's engine emits `BEGIN` for it too, as the recipe above does, or
if `sqlite3` is in `autocommit=False` mode, which is always inside a
transaction.

The helpers in `cfm.migrate` pass a URL and never need any of this.

### Scripts printed with `--sql`

`cfm db upgrade --sql` prints a run as SQL instead of executing it, wrapped
the same way in one `BEGIN;` and one `COMMIT;`, on SQLite as on PostgreSQL. A
script cannot include `0002` or `0006`, which read what is in the database: the
first the `users` table, the second the records and the audit trail.
`cfm db upgrade 0002:0005 --sql` prints what is between them. A range that
takes in `0006` stops with a message:

```
$ cfm db upgrade 0002:head --sql
FAILED: Revision 0006 works out from the audit trail which site each record belongs to, so it needs the database and cannot be printed with --sql.
```

On SQLite, applying such a script is one transaction only if whatever applies
it stops at the first error without committing. Executed with a script whose
last revision held a statement that failed when applied, each time on a copy of
a database at `0002`. Fed to `python -m sqlite3` on its standard input, the
script's error was reported and the shell went on, exiting with status 0, and
the closing `COMMIT;` kept every other statement, the new stamp included.
`sqlite3.Connection.executescript()` raised at the error; closing the
connection then, without a commit, left the file byte-for-byte as it was,
while a commit kept everything that had run before the error.

## The refuse-to-start policy

With `CFM_DB_AUTO_UPGRADE` unset or `false` — the default — the application
compares the stamped revision against head during startup and stops if they
differ. All three refusals below are real startup output.

**An empty database:**

```
cfm.migrate.SchemaOutOfDateError: The configured database is empty. Run 'cfm db upgrade head' before starting the application, or set CFM_DB_AUTO_UPGRADE=true to let the application migrate at startup.
ERROR:    Application startup failed. Exiting.
```

**A database behind head** (this one was stamped `0003`):

```
cfm.migrate.SchemaOutOfDateError: The database schema is at revision 0003 but the application expects 0009. Run 'cfm db upgrade head' before starting the application, or set CFM_DB_AUTO_UPGRADE=true to let the application migrate at startup.
```

**A database with tables but no Alembic stamp:**

```
cfm.migrate.SchemaOutOfDateError: The configured database has tables but no Alembic revision stamp. If this database was created by a release that predates migrations (tables built at startup), verify that its schema matches the current models, adopt it with 'cfm db stamp 0001', and then run 'cfm db upgrade head'.
```

In every case the process exits non-zero without binding a port. A supervisor
that restarts on failure will loop; that is the intended shape of the failure,
because the alternative is a process serving a schema it does not understand.

### Why this is the default

With one process, migrating at startup is harmless. With several — uvicorn
workers, a rolling deploy, two hosts behind a load balancer — every process
starts at once and every one of them would try to migrate the same database
concurrently. Alembic has no coordination for that. Making the upgrade an
explicit deploy step, run once, before any process starts, removes the race
instead of hoping to win it.

The refusal also catches the other direction: an old binary pointed at a
database that a newer release already migrated. It stops rather than writing
rows a schema it does not know about.

### The `CFM_DB_AUTO_UPGRADE` opt-in

`CFM_DB_AUTO_UPGRADE=true` makes the application run `upgrade head` itself
during startup. Verified: pointed at a database stamped `0003`, the process
started and answered `{"status":"ok","version":"0.4.0","database":"ok","evidence":"ok"}`, with
the database at `0009` afterwards.

Safe when **all** of these hold:

- exactly one process starts against the database (one worker, no replicas,
  no rolling restart overlap);
- you have a current backup, because the migration runs unattended;
- a failed migration taking the service down with it is acceptable.

That is the SQLite single-process shape and little else. For anything larger,
leave it off and run the upgrade as a deploy step ([Upgrades](13-upgrades.md)).

## Adopting a database that predates migrations

For a database whose tables were built by an old release's `create_all`, with
no `alembic_version` table. The procedure — and the trap in it — were both
executed.

The procedure works when the schema really is the `0001` schema:

```
$ cfm db stamp 0001
INFO  [alembic.runtime.migration] Running stamp_revision  -> 0001

$ cfm db upgrade head
INFO  [alembic.runtime.migration] Running upgrade 0001 -> 0002, Site-scoped write authority.
INFO  [alembic.runtime.migration] Running upgrade 0002 -> 0003, Verifiable file evidence.
INFO  [alembic.runtime.migration] Running upgrade 0003 -> 0004, Database-level append-only enforcement for audit and evidence tables.
INFO  [alembic.runtime.migration] Running upgrade 0004 -> 0005, Refuse, on SQLite, an insert that names the key of an append-only row.
INFO  [alembic.runtime.migration] Running upgrade 0005 -> 0006, A site of their own for the records of work.
INFO  [alembic.runtime.migration] Running upgrade 0006 -> 0007, The site that each audit entry concerns, next to the authority behind it.
INFO  [alembic.runtime.migration] Running upgrade 0007 -> 0008, A declaration of its own for each evidence attachment.
INFO  [alembic.runtime.migration] Running upgrade 0008 -> 0009, One code for each site.

$ cfm db current
0009 (head)
$ cfm db check
No new upgrade operations detected.
```

The trap: `stamp` writes a revision number and inspects nothing. Stamping
`0001` on a database that already has the later tables makes Alembic replay
migrations that have nothing to do. Executed against a database built from the
current models:

```
$ cfm db stamp 0001
$ cfm db upgrade head
sqlalchemy.exc.OperationalError: (sqlite3.OperationalError) table site_grants already exists
```

The database is now stamped `0001` while its schema is not `0001`. The upgrade
stopped at the first statement of `0002`; being one transaction, it changed
nothing (the file was byte-for-byte what the stamp had left), but it fails the
same way every time it is run. **Verify before you stamp**, as the error message
itself says: compare the tables against the schema the target revision builds,
and stamp the revision that matches what is actually there — not always `0001`.
Take a backup first; recovering from a wrong stamp means restoring.

## What `cfm db check` proves

`check` autogenerates a migration against the live database and reports whether
it would contain anything:

```
$ cfm db check
No new upgrade operations detected.
```

That means: **the tables, columns, indexes, and constraints in the database
match the models.** Run against a database that is behind head it fails
differently, before comparing anything:

```
$ cfm db check
ERROR [alembic.util.messaging] Target database is not up to date.
FAILED: Target database is not up to date.
```

What `check` does **not** prove is as important. Alembic's autogenerate cannot
see triggers, so the ones installed by `0004` to `0008` are invisible to it. A green `check` says nothing about whether they
exist. The project's test suite asserts them separately; on a live database,
look for yourself
([Restore and disaster recovery](12-restore-and-disaster-recovery.md)
shows the query).

## Downgrades, and why they are not a rollback

Every migration has a `downgrade`. On a database with no orders, permits,
incidents, tests or punch items, no evidence and no audit entry made since
`0007`, the whole chain reverses cleanly:

```
$ cfm db downgrade base
INFO  [alembic.runtime.migration] Running downgrade 0009 -> 0008, …
INFO  [alembic.runtime.migration] Running downgrade 0008 -> 0007, …
INFO  [alembic.runtime.migration] Running downgrade 0007 -> 0006, …
INFO  [alembic.runtime.migration] Running downgrade 0006 -> 0005, …
INFO  [alembic.runtime.migration] Running downgrade 0005 -> 0004, …
INFO  [alembic.runtime.migration] Running downgrade 0004 -> 0003, …
INFO  [alembic.runtime.migration] Running downgrade 0003 -> 0002, …
INFO  [alembic.runtime.migration] Running downgrade 0002 -> 0001, …
INFO  [alembic.runtime.migration] Running downgrade 0001 -> , Schema baseline.
```

After which the only table left is `alembic_version` — verified. `downgrade
base` is not a rollback, it is a delete of everything.

With one such audit entry in it, `0007` refuses, because the site it concerns
would be lost. Executed on a database with 72:

```
$ cfm db downgrade 0006
FAILED: Refusing to downgrade 0007: the site that audit entries concern would be lost (72). Restore the backup taken before the upgrade instead (docs/admin-guide/13-upgrades.md).
```

`0008` refuses in the same way if there is one evidence attachment, because what
was declared with it would be lost, and `0006` if there is one record of work.
Each time the database stays as it was. Executed on a database at `0006` with 14 of them:

```
$ cfm db downgrade 0005
FAILED: Refusing to downgrade 0006: the site of every record (14) would be lost. Restore the backup taken before the upgrade instead (docs/admin-guide/13-upgrades.md).
```

The revisions below `0006` do not ask. On a database that is at `0005` or earlier,
`cfm db downgrade 0002` drops the evidence tables with every row in them, and
upgrading again brings back empty ones. The files stay on disk, and nothing says
any more what they are.

**The rollback for this system is a restore, not a downgrade.** See
[Upgrades](13-upgrades.md).

## Adding a migration

For development, not deployment: change the models, then

```
$ alembic revision --autogenerate -m "describe the change"
```

and read the generated script before committing it. Autogenerate does not see
triggers, server defaults it cannot introspect, or data changes. The test suite
fails a model change that has no matching migration, which is what keeps the
chain honest. What a script may do to the transaction it runs in is
[above](#what-a-revision-may-do-to-its-transaction).

---

[← Database setup](03-database-setup.md) · [Guide index](README.md) · [Next: First run and bootstrap →](05-first-run-and-bootstrap.md)
