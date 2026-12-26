# 16. Retention and legal hold

[← Security hardening](15-security-hardening.md) · [Guide index](README.md) · [Next: Troubleshooting →](17-troubleshooting.md)

This release has **no retention mechanism**. Nothing expires, nothing is
deleted, and there is no legal-hold flag. That is a deliberate position rather
than an oversight, and this chapter states it plainly so you can decide whether
it is acceptable to your installation before you put real records in it.

## What is append-only, and how hard

Six tables, protected by database triggers. The last two came with migrations
`0008` and `0006`, and the others are protected since `0004`:

- `audit_entries`
- `commissioning_evidence`
- `evidence_attachments`
- `evidence_objects`
- `evidence_declarations`, with the filename and content type declared for each
  attachment
- `site_attributions`, which says how the [upgrade to
  0.3.1](13-upgrades.md#upgrading-to-031) chose the site of each older record

The API exposes no update or delete path for any of them. Neither does a direct
database connection, and an insert cannot take a stored row's place either.
Verified on a database at `0008`, on an ordinary connection:

```
UPDATE audit_entries SET actor='someone-else'
  -> IntegrityError: audit_entries is append-only: UPDATE is not allowed
DELETE FROM evidence_attachments
  -> IntegrityError: evidence_attachments is append-only: DELETE is not allowed
INSERT OR REPLACE INTO audit_entries (id, occurred_at, actor, entity_type, entity_id, action, resource_scope)
     SELECT id, occurred_at, 'someone-else', entity_type, entity_id, action, resource_scope
       FROM audit_entries WHERE id = 68
  -> IntegrityError: audit_entries is append-only: an INSERT colliding with an existing row is not allowed
```

Eighteen triggers on SQLite, three per table: a guard against an `UPDATE`, one
against a `DELETE`, and one against an `INSERT` that names a stored key, because
`INSERT OR REPLACE` deletes the row it collides with. On PostgreSQL, one
statement-level trigger per table over a `plpgsql` function, which also covers
`TRUNCATE`. One more trigger on each database refuses an audit entry that does
not name the site it concerns. They come back with the schema on a restore —
verified ([Restore and disaster recovery](12-restore-and-disaster-recovery.md)).
What they do not stop is in
[Security hardening](15-security-hardening.md#6-protect-the-database-credentials).

Everything else — assets, orders, permits, procedures, users — is ordinary
data. The append-only rule covers history and evidence, not the operational
record.

The **object files** are not covered by any trigger. They are protected only by
the store's own write-once discipline: an object is never rewritten, but a file
deleted from the directory simply becomes a permanent `500 evidence.corrupted`
on download, with the row still asserting it exists
([Evidence storage](07-evidence-storage.md)).

## The open decision

A facility that keeps commissioning records will eventually meet at least one
of:

- **A retention period.** "Evidence for decommissioned assets is kept seven
  years, then destroyed."
- **A legal hold.** "Nothing relating to this incident is deleted until told
  otherwise" — which requires the ability to delete in the first place, plus a
  way to mark what is exempt.
- **An erasure request.** A person named in an audit entry, or visible in an
  uploaded photograph, asking for their data to be removed.

**None of these has an answer in this release.** There is no retention setting,
no hold flag, no anonymisation, and no delete endpoint. The audit trail records
usernames and cannot be edited by anything short of a migration; an uploaded
file cannot be removed at all through the application.

Do not read the append-only design as a claim that these obligations do not
apply. It is a claim about *how* a deletion should have to happen — visibly,
deliberately, and in a form somebody reviews — not that it never will. Until
that mechanism is designed, the honest statement to a compliance owner is:
this system retains everything, and removing anything is an out-of-band
operation on the database.

## The route that exists today

Exactly one, and it is deliberately expensive: **a migration of your own that
drops the trigger, deletes, and puts the trigger back.** Downgrading is not a
way round: since `0006` it is refused on a database that holds work, since
`0007` on one that has recorded an audit entry, and since `0008` on one that
holds evidence
([Migrations](04-migrations.md#downgrades-and-why-they-are-not-a-rollback)).

This one was executed on a copy of an SQLite database with 69 audit entries, 4
of them about tokens. It goes in `src/cfm/migrations/versions/`:

```python
"""Remove the audit entries about API tokens.

Write here who decided it, when and why: this file is the record.

Revision ID: retention_0001
Revises: 0008
"""

from alembic import op

revision = "retention_0001"
down_revision = "0008"
branch_labels = None
depends_on = None

GUARD = "trg_audit_entries_no_delete"


def upgrade() -> None:
    connection = op.get_bind()
    definition = connection.exec_driver_sql(
        f"SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = '{GUARD}'"
    ).scalar_one()
    connection.exec_driver_sql(f"DROP TRIGGER {GUARD}")
    connection.exec_driver_sql("DELETE FROM audit_entries WHERE entity_type = 'api_token'")
    connection.exec_driver_sql(definition)


def downgrade() -> None:
    raise NotImplementedError("what this revision deleted cannot be brought back")
```

```
$ alembic upgrade head
INFO  [alembic.runtime.migration] Running upgrade 0008 -> retention_0001, Remove the audit entries about API tokens.
```

Afterwards there were 65 audit entries and the same 19 triggers, word for word,
and a `DELETE` by hand was refused again. The run is one transaction, so if a
step fails nothing has been deleted and the trigger was never away
([Migrations](04-migrations.md#a-failed-run-changes-nothing)). On PostgreSQL the
trigger to drop and put back is `trg_<table>_append_only`, the one append-only
trigger of each table; the example was not executed there.

A later release that adds a revision puts it after `0008` as well. The chain then
has two ends, and `alembic upgrade head` stops with `Multiple head revisions are
present`. Run `alembic merge heads` once, when you install that release, and
then the upgrade. That was executed too, with a made-up next revision.

To remove an attachment, delete its row in `evidence_declarations` first, then
the one in `evidence_attachments`: the first refers to the second.

Evidence *files* are a second, separate step: delete the
object at `objects/<first 2>/<next 2>/<hash>` yourself, after the rows that
reference it are gone, or you will have created the `500 evidence.corrupted`
case on purpose.

**The friction is the feature.** A deletion has to arrive as a migration in the
repository's history, which means it is visible, reviewable, and dated — not a
`DELETE` somebody ran against production one afternoon.

### Before you use it

1. **Back up first**, both halves ([Backups](11-backups.md)).
2. **Do it with the service stopped.** Dropping a trigger while requests are
   being served leaves a window in which the application's guarantees are not
   true.
3. **Record what you did and why, outside the system.** The deletion cannot
   audit itself: the audit trail is one of the tables you are unprotecting.
4. **Delete the narrowest thing that satisfies the requirement.** Rows are
   cheap to over-delete and impossible to get back.
5. **Confirm the triggers are back** before restarting — the query is in
   [Restore and disaster recovery](12-restore-and-disaster-recovery.md).

## What to tell a compliance owner

- The system keeps a complete, tamper-evident operational history, enforced by
  the database and not merely by application convention.
- It has no automated retention, no legal hold, and no erasure mechanism.
- Deletion is possible, requires a reviewed schema migration and downtime, and
  is not recorded by the system itself.
- Storage therefore grows without bound; capacity planning is an operational
  task ([Evidence storage](07-evidence-storage.md#sizing-the-disk)).
- If a retention obligation is firm and near, the practical answer today is to
  decide **what you put in** — for example, keeping personal data out of
  uploaded files and notes — because taking it out later is expensive and
  manual.

---

[← Security hardening](15-security-hardening.md) · [Guide index](README.md) · [Next: Troubleshooting →](17-troubleshooting.md)
