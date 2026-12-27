# 12. Restore and disaster recovery

[← Backups](11-backups.md) · [Guide index](README.md) · [Next: Upgrades →](13-upgrades.md)

The procedure below was executed end to end on SQLite, with the results quoted.
The PostgreSQL equivalent differs only in how the database half is moved.

## The procedure

1. **Stop the service.** Nothing should be writing to either half.
2. **Put the database back.** SQLite: copy the file into place. PostgreSQL:
   restore the dump into an empty database.
3. **Put the evidence directory back**, whole. The tree under `objects/` must
   keep its shape — object paths are derived from content hashes, so a
   flattened or re-sorted copy is unusable.
4. **Point the configuration at both.** `CFM_DATABASE_URL` and
   `CFM_EVIDENCE_DIR` are not in the backup ([Backups](11-backups.md)); if the
   restore landed somewhere new, they have to say so.
5. **Start the service and verify** — the five checks below.

## What a verified restore looks like

The source installation held 72 audit entries and 3 evidence objects, one of
them attached moments before the backup. Database and evidence directory were
copied with the service stopped, and the application was started against the
copies.

**The service starts:**

```
$ curl -s $API/health
{"status":"ok","version":"0.3.2","database":"ok","evidence":"ok"}
```

**The record is complete.** `GET /audit-entries` reported `72` on the restored
database, against `72` on the source. The audit trail is the right thing to
count: it grows with every write and never shrinks, so a matching total means
nothing was lost between the last write and the copy. Ask as an administrator
with an installation-wide grant: any other token is told a total that
[leaves entries out](../user-guide/14-audit-trail.md#what-you-see-of-the-trail).

**The evidence is really there.** Downloading the object attached just before
the backup returned `200`, and the bytes were identical to what was uploaded.
That check is the one that distinguishes a real restore from one with an older
copy of the evidence, which reports healthy and fails only on download
([Backups](11-backups.md#why-a-database-backup-alone-is-incoherent)).

**No recorded file is missing.** The download looks at one file, and
[`cfm check-evidence`](07-evidence-storage.md#comparing-the-store-with-the-database) at all of them. On
another copy of a database and its evidence directory, taken together:

```
$ cfm check-evidence --read
2 files recorded: 2 found, 0 missing, 0 damaged, 0 unreadable. 0 files unrecorded, 0 unexpected. The content was read.
```

**The append-only triggers came back with the schema.** They are part of the
schema, created by migrations `0004` to `0008`, so a restore of the database
restores them. On the restored database, at `0009`:

```
$ sqlite3 cfm.db "SELECT name FROM sqlite_master WHERE type='trigger' ORDER BY name"
trg_audit_entries_no_delete
trg_audit_entries_no_replace
trg_audit_entries_no_update
trg_audit_entries_resource_scope_required
trg_commissioning_evidence_no_delete
trg_commissioning_evidence_no_replace
trg_commissioning_evidence_no_update
trg_evidence_attachments_no_delete
trg_evidence_attachments_no_replace
trg_evidence_attachments_no_update
trg_evidence_declarations_no_delete
trg_evidence_declarations_no_replace
trg_evidence_declarations_no_update
trg_evidence_objects_no_delete
trg_evidence_objects_no_replace
trg_evidence_objects_no_update
trg_site_attributions_no_delete
trg_site_attributions_no_replace
trg_site_attributions_no_update
```

Nineteen triggers. Three per protected table: one refuses `UPDATE`, one
`DELETE`, and one an `INSERT` that names a stored key. And one that refuses an
audit entry without the site it concerns. And they fire — every
one of these was attempted against that database on a direct connection, and
every one was refused:

```
UPDATE audit_entries SET actor='someone-else'
  -> IntegrityError: audit_entries is append-only: UPDATE is not allowed
DELETE FROM audit_entries
  -> IntegrityError: audit_entries is append-only: DELETE is not allowed
UPDATE evidence_objects SET sha256=…
  -> IntegrityError: evidence_objects is append-only: UPDATE is not allowed
DELETE FROM evidence_attachments
  -> IntegrityError: evidence_attachments is append-only: DELETE is not allowed
UPDATE commissioning_evidence SET note='rewritten'
  -> IntegrityError: commissioning_evidence is append-only: UPDATE is not allowed
INSERT OR REPLACE INTO audit_entries (id, occurred_at, actor, entity_type, entity_id, action, resource_scope)
     SELECT id, occurred_at, 'someone-else', entity_type, entity_id, action, resource_scope
       FROM audit_entries WHERE id = 68
  -> IntegrityError: audit_entries is append-only: an INSERT colliding with an existing row is not allowed
INSERT INTO audit_entries (occurred_at, actor, entity_type, entity_id, action)
     VALUES ('2026-01-02', 'someone-else', 'asset', 'x', 'updated')
  -> IntegrityError: audit_entries requires a resource scope on every new entry
```

On PostgreSQL the same protection is one statement-level trigger per table over
a `plpgsql` function, and one more trigger, with its own function, for the audit
entry without a site. The statement-level triggers also cover `TRUNCATE`, and an
`INSERT … ON CONFLICT DO UPDATE` or a `MERGE` that updates fires them;
PostgreSQL has no `REPLACE`. That branch is exercised by CI rather than here.

**Run this check after every restore.** Autogenerate cannot see triggers, so
`cfm db check` will report a clean schema whether or not they exist
([Migrations](04-migrations.md#what-cfm-db-check-proves)). The query above is
the only proof.

## The five post-restore checks, as commands

```
$ curl -s $API/health
$ curl -s -H "Authorization: Bearer $TOKEN" "$API/audit-entries?limit=1" | grep -o '"total":[0-9]*'
$ curl -s -o /tmp/probe -w "%{http_code}\n" -H "Authorization: Bearer $TOKEN" \
    $API/evidence-objects/<a known object id>/content
$ sqlite3 cfm.db "SELECT count(*) FROM sqlite_master WHERE type='trigger'"     # expect 19
$ cfm check-evidence --read                                                    # expect exit status 0
```

Keep a known object id with the backup documentation. Hunting for one during a
recovery is time you will not have.

## Partial disasters

**The evidence directory is lost, the database survives.** Restore the
directory from the last backup. Objects written after that backup are gone for
good: the rows referencing them stay, the metadata still answers, and downloads
answer `500 evidence.corrupted` forever. There is no repair and no way to blank
the reference — the rows are append-only. `cfm check-evidence` names each of them
with the records that it was evidence of. Here the database is newer than the
evidence by one file:

```
$ cfm check-evidence
missing d092504b…f0764919: maintenance order 70a0f432-f8bc-4dab-8211-5728d149c9f1
3 files recorded: 2 found, 1 missing, 0 damaged, 0 unreadable. 0 files unrecorded, 0 unexpected. Only sizes were compared: see --read.
```

Keep that list with the record of the incident. Without any backup, the application
starts only once you create the directory `objects/` in the store by hand.

**The database is lost, the evidence survives.** Restore the database. Every
object written after that backup becomes an orphan — present on disk,
referenced by nothing, invisible to the API. Harmless, and reusable: if the same
file is uploaded again it lands on the same path. `cfm check-evidence` lists each
as `unrecorded`.

**One evidence object is corrupt.** Copy that one file back from a backup, to
the same path. Nothing else needs to change, because the path is the hash, and
the download re-verifies. Verified: restoring the original bytes turned a `500
evidence.corrupted` back into a `200` with the correct content, with no restart.

**The database is intact but at the wrong revision.** That is not a restore
problem; see [Migrations](04-migrations.md).

## Recovery expectations, stated plainly

- **Recovery point** = the last backup. There is no write-ahead shipping, no
  replication, and no point-in-time recovery in the application. On PostgreSQL
  you can build one at the database layer; the evidence directory still limits
  you to whenever it was last copied.
- **Recovery time** = copy time plus a start. Minutes for SQLite installations
  of the size this release targets.
- **The audit trail is the source of truth about the gap.** Compare its total
  before and after; the difference is what the incident cost.
- **`cfm check-evidence` compares the two halves, and repairs neither.** It lists
  the recorded files that the store cannot give back and the stored files that no
  row names ([Evidence storage](07-evidence-storage.md#comparing-the-store-with-the-database)).
  Putting a file back is still a copy from a backup.

## After any restore, tell the operators

Two consequences are visible to them and confusing without warning:

- **Records created after the backup are gone.** They will re-enter work that
  they know they did, and the audit trail will show it happening twice at
  different times. That is honest and unavoidable.
- **Evidence that cannot be produced still shows in the record.** The manual's
  advice for `500 evidence.corrupted` is to stop and report it
  ([user manual, chapter 18](../user-guide/18-troubleshooting.md)); after a
  partial recovery you can tell them which objects will do that and why.

---

[← Backups](11-backups.md) · [Guide index](README.md) · [Next: Upgrades →](13-upgrades.md)
